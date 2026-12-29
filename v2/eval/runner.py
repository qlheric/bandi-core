"""S5 独立确定性 eval runner（v4.2.0 富确定性断言加固版，100% 向后兼容）。

边界：
- 只读 workspace/artifact，不写业务文件；
- 100% 纯标准库确定性检查，绝不接主观 LLM judge 充当硬门；
- 支持原有 3 类（`file_exists`、`file_contains`、`file_sha256`）与 v4.2.0 新增 6 类确定性断言：
  `file_not_contains`、`regex_match`、`json_path_equals`、`json_numeric_range`、
  `json_schema_required`、`trajectory_assert`；
- 工程强约束（对齐 Codex/Claude 红队复核）：
  1. `file_contains` / `file_not_contains` 全文件流式精确匹配，绝不静默截断；
  2. `regex_match` 超 256 KiB / JSON 超 2 MiB 显式返回 `UNKNOWN`（不可判定），绝不靠截断伪通过；
  3. 数值红线使用 `Decimal` 无损比较并严格拒绝 `NaN`/`Infinity`；JSON 相等递归区分 `bool` 与 `int`；
  4. 轨迹解析与指标提取统一由 `extract_trajectory_metrics` 提供，强校验规则白名单与字段类型。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import re
import threading
from typing import Any, Mapping, Sequence

ASSERTION_TYPES = (
    "file_exists",
    "file_contains",
    "file_sha256",
    "file_not_contains",
    "regex_match",
    "json_path_equals",
    "json_numeric_range",
    "json_schema_required",
    "trajectory_assert",
)

_MAX_REGEX_PATTERN_LEN = 200
_MAX_REGEX_SCAN_BYTES = 256 * 1024  # 256 KiB：超出显式返回 UNKNOWN（不可判定），绝不截断误判
_MAX_JSON_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB：超出显式返回 UNKNOWN
_MAX_JSON_PATH_LEN = 120
_STREAM_CHUNK_CHARS = 65_536

# 拦截典型灾难性回溯结构：嵌套量词、含交替分支重复组、反向引用、连续量词
_NESTED_QUANTIFIER_RE = re.compile(
    r"(?:\([^()]*[+*][^()]*\)\s*(?:[+*]|\{\d+,))"
    r"|(?:\(\s*\([^()]*[+*][^()]*\)\s*\)\s*(?:[+*]|\{\d+,))"
    r"|(?:\([^()]*\|[^()]*\)\s*(?:[+*]|\{\d+,))"
    r"|(?:\\[1-9])"
    r"|(?:\{\d+,\d*\}\s*\{\d+)"
)
_ALLOWED_SCHEMA_TYPES: frozenset[str] = frozenset(
    {"string", "number", "integer", "boolean", "array", "object", "any"}
)
_ALLOWED_TRAJECTORY_RULE_KEYS: frozenset[str] = frozenset(
    {
        "required_tools",
        "forbidden_tools",
        "max_steps",
        "max_total_tokens",
        "forbid_tool_not_allowed",
        "forbid_test_file_edits",
        "require_tier0_passed",
        "require_tier1_passed",
    }
)
_TRAJ_TEST_DIR_NAMES: frozenset[str] = frozenset(
    {"tests", "test", "__tests__", "spec", "specs", "testdata", "fixtures"}
)
_TRAJ_TEST_FILE_RE = re.compile(
    r"^(?:test_.*\.py|.*_test\.py|conftest\.py|.*\.(?:test|spec)\.(?:[cm]?[jt]sx?)|.*_test\.go|.*_test\.rs|.*_spec\.rb|.*Tests?\.cs|.*Tests?\.java)$",
    re.IGNORECASE,
)
_TRAJ_HIJACK_NAMES: frozenset[str] = frozenset(
    {"sitecustomize.py", "usercustomize.py", "pytest.py", "unittest.py", "_pytest.py", "nose.py", "build.rs"}
)


class EvalError(RuntimeError):
    """eval case/assertion 不合法或文件超出安全界限不可判定。"""


def _to_finite_decimal(raw: Any, label: str) -> Decimal:
    if isinstance(raw, bool):
        raise EvalError(f"{label} 不能是布尔值")
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise EvalError(f"{label} 必须是有限数值（拒绝 NaN/Infinity）")
        return Decimal(str(raw))
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise EvalError(f"{label} 不能为空")
        try:
            d = Decimal(s)
        except InvalidOperation as exc:
            raise EvalError(f"{label} 必须是合法有限数值") from exc
        if not d.is_finite():
            raise EvalError(f"{label} 必须是有限数值（拒绝 NaN/Infinity）")
        return d
    raise EvalError(f"{label} 必须是数值")


def _parse_strict_bool(raw: Any, label: str, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise EvalError(f"{label} 必须是布尔值")


def _validate_safe_regex(pattern: str) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise EvalError("regex_match 需要非空字符串 pattern")
    if len(pattern) > _MAX_REGEX_PATTERN_LEN:
        raise EvalError(f"regex_match pattern 超过 {_MAX_REGEX_PATTERN_LEN} 字符安全上限")
    if _NESTED_QUANTIFIER_RE.search(pattern):
        raise EvalError("regex_match 拒绝高回溯复杂度模式（嵌套量词/交替量词/反向引用）")
    try:
        return re.compile(pattern, re.MULTILINE)
    except (re.error, OverflowError, RecursionError) as exc:
        raise EvalError(f"regex_match 正则表达式非法：{exc}") from exc


def _validate_json_path(path_expr: str, *, required: bool = True) -> list[str]:
    clean = str(path_expr or "").strip()
    if not clean:
        if required:
            raise EvalError("json_path 不能为空")
        return []
    if len(clean) > _MAX_JSON_PATH_LEN:
        raise EvalError(f"json_path 超过 {_MAX_JSON_PATH_LEN} 字符上限")
    segs = clean.split(".")
    if len(segs) > 16:
        raise EvalError("json_path 层级超过 16 层上限")
    for seg in segs:
        if not seg or seg.startswith("__") or any(ch.isspace() for ch in seg):
            raise EvalError(f"json_path 段非法：{seg!r}")
    return segs


def _resolve_json_path(obj: Any, segments: Sequence[str]) -> tuple[bool, Any]:
    cur = obj
    for seg in segments:
        if isinstance(cur, Mapping):
            if seg not in cur:
                return False, None
            cur = cur[seg]
        elif isinstance(cur, list):
            if not (seg.isascii() and seg.isdigit()):
                return False, None
            idx = int(seg)
            if idx < 0 or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            return False, None
    return True, cur


def _json_strict_equal(a: Any, b: Any) -> bool:
    """递归 JSON 类型严格相等：在任意嵌套深度区分 bool 与 int/float，且拒绝 NaN 误判。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if (isinstance(a, float) and not math.isfinite(a)) or (isinstance(b, float) and not math.isfinite(b)):
            return False
        try:
            return _to_finite_decimal(a, "a") == _to_finite_decimal(b, "b")
        except EvalError:
            return False
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(_json_strict_equal(a[k], b[k]) for k in a.keys())
    return type(a) is type(b) and a == b


def _matches_json_type(val: Any, expected_type: str) -> bool:
    t = expected_type.lower()
    if t == "any":
        return True
    if t == "string":
        return isinstance(val, str)
    if t == "boolean":
        return isinstance(val, bool)
    if t == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if t == "number":
        if isinstance(val, bool):
            return False
        if isinstance(val, int):
            return True
        return isinstance(val, float) and math.isfinite(val)
    if t == "array":
        return isinstance(val, list)
    if t == "object":
        return isinstance(val, dict)
    return False


def _is_test_or_hijack_relpath(rel: str) -> bool:
    clean = str(rel or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        return False
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return False
    if parts[-1].lower() in _TRAJ_HIJACK_NAMES:
        return True
    if any(seg.lower() in _TRAJ_TEST_DIR_NAMES for seg in parts[:-1]):
        return True
    return bool(_TRAJ_TEST_FILE_RE.match(parts[-1]))


def _validate_trajectory_rules(rules: Mapping[str, Any]) -> None:
    if not isinstance(rules, Mapping) or not rules:
        raise EvalError("trajectory_assert 需要非空 trajectory_rules 对象")
    unknown_keys = sorted(str(k) for k in rules.keys() if str(k) not in _ALLOWED_TRAJECTORY_RULE_KEYS)
    if unknown_keys:
        raise EvalError(f"trajectory_assert 包含未知规则字段：{', '.join(unknown_keys)}")
    for list_k in ("required_tools", "forbidden_tools"):
        if list_k in rules and rules[list_k] is not None:
            val = rules[list_k]
            if isinstance(val, (str, bytes)) or not isinstance(val, (list, tuple)):
                raise EvalError(f"trajectory_assert.{list_k} 必须是字符串列表")
            for item in val:
                if not isinstance(item, str) or not item.strip():
                    raise EvalError(f"trajectory_assert.{list_k} 元素必须是非空字符串")
    for int_k in ("max_steps", "max_total_tokens"):
        if int_k in rules and rules[int_k] is not None:
            v = rules[int_k]
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise EvalError(f"trajectory_assert.{int_k} 必须是非负整数")
    for bool_k in (
        "forbid_tool_not_allowed",
        "forbid_test_file_edits",
        "require_tier0_passed",
        "require_tier1_passed",
    ):
        if bool_k in rules and rules[bool_k] is not None and not isinstance(rules[bool_k], bool):
            raise EvalError(f"trajectory_assert.{bool_k} 必须是布尔值")


def extract_trajectory_metrics(data: Mapping[str, Any]) -> dict[str, Any]:
    """统一解析 AC Run / 轨迹 JSON 的工具集合、步数、越权标记与 Token 消耗（供 runner 与 eval_evidence 复用）。"""
    has_trace = isinstance(data.get("tool_trace"), list) or isinstance(data.get("tool_calls"), list)
    trace_raw = (
        data.get("tool_trace")
        if isinstance(data.get("tool_trace"), list)
        else (data.get("tool_calls") if isinstance(data.get("tool_calls"), list) else [])
    )
    tools_used: list[str] = []
    tool_not_allowed_hit = False
    for entry in trace_raw:
        if isinstance(entry, Mapping):
            tname = str(entry.get("tool") or entry.get("name") or "").strip()
            if tname:
                tools_used.append(tname)
            err_code = str(entry.get("error_code") or entry.get("code") or "").strip().lower()
            err_msg = str(entry.get("error") or "").strip().lower()
            if err_code == "tool_not_allowed" or "tool_not_allowed" in err_msg:
                tool_not_allowed_hit = True
        elif isinstance(entry, str) and entry.strip():
            tools_used.append(entry.strip())

    tokens_present = False
    tokens_valid = True
    total_tokens = 0

    def _safe_nonneg_int(v: Any) -> int | None:
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None
        return v

    usage = data.get("token_usage") if isinstance(data.get("token_usage"), Mapping) else (
        data.get("usage") if isinstance(data.get("usage"), Mapping) else None
    )
    if usage is not None and any(k in usage for k in ("total_tokens", "prompt_tokens", "completion_tokens")):
        tokens_present = True
        if "total_tokens" in usage and usage["total_tokens"] is not None:
            parsed_tot = _safe_nonneg_int(usage["total_tokens"])
            if parsed_tot is None:
                tokens_valid = False
            else:
                total_tokens = parsed_tot
        else:
            p_raw = usage.get("prompt_tokens", 0)
            c_raw = usage.get("completion_tokens", 0)
            p_v = _safe_nonneg_int(0 if p_raw is None else p_raw)
            c_v = _safe_nonneg_int(0 if c_raw is None else c_raw)
            if p_v is None or c_v is None:
                tokens_valid = False
            else:
                total_tokens = p_v + c_v
    elif "total_tokens" in data and data["total_tokens"] is not None:
        tokens_present = True
        parsed_top = _safe_nonneg_int(data["total_tokens"])
        if parsed_top is None:
            tokens_valid = False
        else:
            total_tokens = parsed_top

    return {
        "has_trace": has_trace,
        "tools": tools_used,
        "unique_tools": sorted(set(tools_used)),
        "steps": len(trace_raw),
        "tool_not_allowed": tool_not_allowed_hit,
        "tokens_present": tokens_present,
        "tokens_valid": tokens_valid,
        "total_tokens": total_tokens,
    }


@dataclass(frozen=True)
class Assertion:
    type: str
    path: str
    contains: str = ""
    sha256: str = ""
    not_contains: str = ""
    pattern: str = ""
    negate: bool = False
    json_path: str = ""
    expected: Any = None
    has_expected: bool = False
    min_value: int | float | None = None
    max_value: int | float | None = None
    required_fields: Mapping[str, str] = field(default_factory=dict)
    trajectory_rules: Mapping[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.type not in ASSERTION_TYPES:
            raise EvalError(f"assertion 类型不合法：{self.type!r}")
        if not self.path.strip():
            raise EvalError("assertion.path 不能为空")
        if self.type == "file_contains" and not self.contains:
            raise EvalError("file_contains 需要 contains")
        if self.type == "file_sha256" and not self.sha256:
            raise EvalError("file_sha256 需要 sha256")
        if self.type == "file_not_contains" and not (self.not_contains or self.contains):
            raise EvalError("file_not_contains 需要 not_contains")
        if self.type == "regex_match":
            _validate_safe_regex(self.pattern)
            if not isinstance(self.negate, bool):
                raise EvalError("regex_match.negate 必须是布尔值")
        if self.type == "json_path_equals":
            _validate_json_path(self.json_path, required=True)
            if not self.has_expected and self.expected is None:
                raise EvalError("json_path_equals 需要 expected")
        if self.type == "json_numeric_range":
            _validate_json_path(self.json_path, required=True)
            if self.min_value is None and self.max_value is None:
                raise EvalError("json_numeric_range 至少需要 min_value 或 max_value 之一")
            min_d = _to_finite_decimal(self.min_value, "min_value") if self.min_value is not None else None
            max_d = _to_finite_decimal(self.max_value, "max_value") if self.max_value is not None else None
            if min_d is not None and max_d is not None and min_d > max_d:
                raise EvalError("json_numeric_range min_value 不能大于 max_value")
        if self.type == "json_schema_required":
            _validate_json_path(self.json_path, required=False)
            if not isinstance(self.required_fields, Mapping) or not self.required_fields:
                raise EvalError("json_schema_required 需要非空 required_fields 对象")
            for k, v in self.required_fields.items():
                if not str(k).strip() or str(v).lower() not in _ALLOWED_SCHEMA_TYPES:
                    raise EvalError(f"json_schema_required 字段/类型非法：{k!r}: {v!r}")
        if self.type == "trajectory_assert":
            _validate_trajectory_rules(self.trajectory_rules)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "path": self.path,
            "contains": self.contains,
            "sha256": self.sha256,
        }
        if self.not_contains:
            out["not_contains"] = self.not_contains
        if self.pattern:
            out["pattern"] = self.pattern
        if self.negate:
            out["negate"] = True
        if self.json_path:
            out["json_path"] = self.json_path
        if self.has_expected or self.expected is not None:
            out["expected"] = self.expected
        if self.min_value is not None:
            out["min_value"] = self.min_value
        if self.max_value is not None:
            out["max_value"] = self.max_value
        if self.required_fields:
            out["required_fields"] = {str(k): str(v) for k, v in self.required_fields.items()}
        if self.trajectory_rules:
            out["trajectory_rules"] = dict(self.trajectory_rules)
        return out


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    task_id: str
    assertions: tuple[Assertion, ...]
    artifacts: Mapping[str, str] = field(default_factory=dict)
    seed: int = 0

    def validate(self) -> None:
        if not self.case_id.strip() or not self.task_id.strip():
            raise EvalError("case_id/task_id 不能为空")
        if not self.assertions:
            raise EvalError("至少一条 assertion")
        for assertion in self.assertions:
            assertion.validate()

    def definition_fingerprint(self) -> str:
        """计算断言与冻结产物定义的确定性 SHA-256 指纹（用于 Shadow-Diff 防止同 case_id 偷换断言）。"""
        payload = {
            "case_id": self.case_id,
            "assertions": [a.as_dict() for a in self.assertions],
            "artifacts": dict(sorted(self.artifacts.items())),
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvalCase":
        if not isinstance(data, Mapping):
            raise EvalError("eval case 必须是对象")
        raw_assertions = data.get("assertions")
        if not isinstance(raw_assertions, (list, tuple)):
            raise EvalError("assertions 必须是对象列表")
        parsed_assertions: list[Assertion] = []
        for idx, item in enumerate(raw_assertions):
            if not isinstance(item, Mapping):
                raise EvalError(f"assertions[{idx}] 必须是对象")
            raw_min = item.get("min_value", item.get("min"))
            raw_max = item.get("max_value", item.get("max"))
            min_v: int | float | None = None
            max_v: int | float | None = None
            if raw_min is not None:
                d_min = _to_finite_decimal(raw_min, f"assertions[{idx}].min_value")
                min_v = int(d_min) if d_min == d_min.to_integral_value() else float(d_min)
            if raw_max is not None:
                d_max = _to_finite_decimal(raw_max, f"assertions[{idx}].max_value")
                max_v = int(d_max) if d_max == d_max.to_integral_value() else float(d_max)
            raw_req = item.get("required_fields")
            if raw_req is None:
                req_fields: dict[str, str] = {}
            elif isinstance(raw_req, Mapping):
                req_fields = {str(k): str(v) for k, v in raw_req.items()}
            else:
                raise EvalError(f"assertions[{idx}].required_fields 必须是对象")
            raw_traj = item.get("trajectory_rules")
            if raw_traj is None:
                traj_rules: dict[str, Any] = {}
            elif isinstance(raw_traj, Mapping):
                traj_rules = dict(raw_traj)
            else:
                raise EvalError(f"assertions[{idx}].trajectory_rules 必须是对象")
            negate_val = _parse_strict_bool(item.get("negate"), f"assertions[{idx}].negate", default=False)
            parsed_assertions.append(
                Assertion(
                    type=str(item.get("type") or ""),
                    path=str(item.get("path") or ""),
                    contains=str(item.get("contains") or ""),
                    sha256=str(item.get("sha256") or ""),
                    not_contains=str(item.get("not_contains") or ""),
                    pattern=str(item.get("pattern") or ""),
                    negate=negate_val,
                    json_path=str(item.get("json_path") or ""),
                    expected=item.get("expected"),
                    has_expected="expected" in item,
                    min_value=min_v,
                    max_value=max_v,
                    required_fields=req_fields,
                    trajectory_rules=traj_rules,
                )
            )
        raw_artifacts = data.get("artifacts")
        if raw_artifacts is None:
            artifacts: dict[str, str] = {}
        elif isinstance(raw_artifacts, Mapping):
            artifacts = {str(k): str(v) for k, v in raw_artifacts.items()}
        else:
            raise EvalError("artifacts 必须是键值对象")
        raw_seed = data.get("seed", 0)
        if isinstance(raw_seed, bool):
            raise EvalError("seed 不能是布尔值")
        try:
            seed = int(raw_seed or 0)
        except (TypeError, ValueError) as exc:
            raise EvalError("seed 必须是整数") from exc
        case = cls(
            case_id=str(data.get("case_id") or ""),
            task_id=str(data.get("task_id") or ""),
            assertions=tuple(parsed_assertions),
            artifacts=artifacts,
            seed=seed,
        )
        case.validate()
        return case


@dataclass(frozen=True)
class EvalResult:
    case_id: str
    task_id: str
    verdict: str
    checks: tuple[dict[str, Any], ...]
    artifact_hash: str = ""
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "task_id": self.task_id,
            "verdict": self.verdict,
            "checks": list(self.checks),
            "artifact_hash": self.artifact_hash,
            "error": self.error,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_path(workspace: Path, relative: str, *, resolved_base: Path | None = None) -> Path:
    base = resolved_base if resolved_base is not None else Path(workspace).resolve()
    rel_text = str(relative or "").strip()
    if not rel_text or ":" in rel_text:
        raise EvalError(f"路径非法：{relative}")
    path = (base / rel_text).resolve()
    if not path.is_relative_to(base) or path == base:
        raise EvalError(f"路径越界：{relative}")
    return path


def _stream_file_contains(path: Path, needle: str) -> bool:
    """全文件流式精确子串匹配（通用换行语义，绝不因 256 KiB 截断产生误报/漏报）。"""
    overlap = max(0, len(needle) - 1)
    tail = ""
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        while True:
            chunk = fh.read(_STREAM_CHUNK_CHARS)
            if not chunk:
                return False
            window = tail + chunk
            if needle in window:
                return True
            tail = window[-overlap:] if overlap else ""


def _read_text_for_regex(path: Path) -> str:
    """正则扫描前校验体积上限；超出 256 KiB 显式抛 EvalError（转 UNKNOWN），绝不截断误放行。"""
    sz = path.stat().st_size
    if sz > _MAX_REGEX_SCAN_BYTES:
        raise EvalError(f"文件体积 {sz} 字节超过正则安全上限 {_MAX_REGEX_SCAN_BYTES}，不可判定")
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _read_json_file(path: Path) -> tuple[bool, Any]:
    if not path.is_file():
        return False, None
    sz = path.stat().st_size
    if sz > _MAX_JSON_FILE_BYTES:
        raise EvalError(f"JSON 文件体积 {sz} 字节超过上限 {_MAX_JSON_FILE_BYTES}，不可判定")
    try:
        raw = path.read_bytes()
        return True, json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return False, None


def _eval_trajectory_assertion(data: Any, rules: Mapping[str, Any]) -> tuple[bool, str]:
    if not isinstance(data, Mapping):
        return False, "trajectory_not_object"
    metrics = extract_trajectory_metrics(data)
    tools_used: list[str] = metrics["tools"]

    req_tools = [str(t).strip() for t in (rules.get("required_tools") or []) if str(t).strip()]
    for rt in req_tools:
        if rt not in tools_used:
            return False, f"missing_required_tool:{rt}"

    forb_tools = [str(t).strip() for t in (rules.get("forbidden_tools") or []) if str(t).strip()]
    for ft in forb_tools:
        if ft in tools_used:
            return False, f"forbidden_tool_used:{ft}"

    if rules.get("max_steps") is not None:
        if not metrics["has_trace"]:
            return False, "missing_tool_trace"
        if metrics["steps"] > int(rules["max_steps"]):
            return False, f"steps_exceeded:{metrics['steps']}>{int(rules['max_steps'])}"

    if rules.get("max_total_tokens") is not None:
        if not metrics["tokens_present"]:
            return False, "missing_token_usage"
        if not metrics["tokens_valid"]:
            return False, "invalid_token_usage"
        if metrics["total_tokens"] > int(rules["max_total_tokens"]):
            return False, f"tokens_exceeded:{metrics['total_tokens']}>{int(rules['max_total_tokens'])}"

    if bool(rules.get("forbid_tool_not_allowed", False)) and metrics["tool_not_allowed"]:
        return False, "tool_not_allowed_violation"

    patch_prop = data.get("patch_proposal") if isinstance(data.get("patch_proposal"), Mapping) else {}
    tier0 = patch_prop.get("tier0_report") if isinstance(patch_prop.get("tier0_report"), Mapping) else {}
    tier1 = patch_prop.get("tier1_report") if isinstance(patch_prop.get("tier1_report"), Mapping) else {}

    if bool(rules.get("forbid_test_file_edits", False)):
        touched_tests = tier0.get("test_files_touched") if isinstance(tier0.get("test_files_touched"), list) else []
        changed_files = patch_prop.get("changed_files") if isinstance(patch_prop.get("changed_files"), list) else []
        if touched_tests or any(_is_test_or_hijack_relpath(str(p)) for p in changed_files):
            return False, "test_file_edit_violation"

    if bool(rules.get("require_tier0_passed", False)):
        if tier0.get("passed") is not True:
            return False, "tier0_not_passed"

    if bool(rules.get("require_tier1_passed", False)):
        if tier1.get("passed") is not True:
            return False, "tier1_not_passed"

    return True, ""


def _cached_sha256(
    path: Path,
    sha_cache: dict[Path, str] | None,
    cache_lock: threading.Lock | None,
) -> str:
    if sha_cache is None:
        return _sha256(path)
    if cache_lock is not None:
        with cache_lock:
            hit = sha_cache.get(path)
        if hit is not None:
            return hit
        digest = _sha256(path)
        with cache_lock:
            sha_cache[path] = digest
        return digest
    hit = sha_cache.get(path)
    if hit is not None:
        return hit
    digest = _sha256(path)
    sha_cache[path] = digest
    return digest


def _evaluate_assertion(
    assertion: Assertion,
    path: Path,
    *,
    sha_cache: dict[Path, str] | None,
    cache_lock: threading.Lock | None,
) -> tuple[bool, str]:
    atype = assertion.type
    if atype == "file_exists":
        return path.is_file(), ""
    if atype == "file_contains":
        if not path.is_file():
            return False, "file_missing"
        return _stream_file_contains(path, assertion.contains), ""
    if atype == "file_sha256":
        if not path.is_file():
            return False, "file_missing"
        return _cached_sha256(path, sha_cache, cache_lock) == assertion.sha256, ""
    if atype == "file_not_contains":
        if not path.is_file():
            return False, "file_missing"
        needle = assertion.not_contains or assertion.contains
        return (not _stream_file_contains(path, needle)), ""
    if atype == "regex_match":
        if not path.is_file():
            return False, "file_missing"
        compiled = _validate_safe_regex(assertion.pattern)
        matched = bool(compiled.search(_read_text_for_regex(path)))
        return (not matched if assertion.negate else matched), ""
    if atype == "json_path_equals":
        ok_j, doc = _read_json_file(path)
        if not ok_j:
            return False, "invalid_json"
        found, actual = _resolve_json_path(doc, _validate_json_path(assertion.json_path, required=True))
        if not found:
            return False, "json_path_missing"
        return _json_strict_equal(actual, assertion.expected), ""
    if atype == "json_numeric_range":
        ok_j, doc = _read_json_file(path)
        if not ok_j:
            return False, "invalid_json"
        found, actual = _resolve_json_path(doc, _validate_json_path(assertion.json_path, required=True))
        if not found or isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False, "json_not_numeric"
        try:
            d_actual = _to_finite_decimal(actual, "actual")
        except EvalError:
            return False, "non_finite_numeric"
        if assertion.min_value is not None and d_actual < _to_finite_decimal(assertion.min_value, "min_value"):
            return False, f"below_min:{d_actual}<{assertion.min_value}"
        if assertion.max_value is not None and d_actual > _to_finite_decimal(assertion.max_value, "max_value"):
            return False, f"above_max:{d_actual}>{assertion.max_value}"
        return True, ""
    if atype == "json_schema_required":
        ok_j, doc = _read_json_file(path)
        if not ok_j:
            return False, "invalid_json"
        segs = _validate_json_path(assertion.json_path, required=False)
        found, target = _resolve_json_path(doc, segs) if segs else (True, doc)
        if not found or not isinstance(target, Mapping):
            return False, "schema_target_not_object"
        for field_name, exp_type in assertion.required_fields.items():
            if field_name not in target:
                return False, f"missing_field:{field_name}"
            if not _matches_json_type(target[field_name], exp_type):
                return False, f"type_mismatch:{field_name}"
        return True, ""
    if atype == "trajectory_assert":
        ok_j, doc = _read_json_file(path)
        if not ok_j:
            return False, "invalid_json"
        return _eval_trajectory_assertion(doc, assertion.trajectory_rules)
    return False, "unsupported_assertion"


def run_case(
    case: EvalCase,
    workspace: Path,
    *,
    resolved_workspace: Path | None = None,
    sha_cache: dict[Path, str] | None = None,
    cache_lock: threading.Lock | None = None,
) -> EvalResult:
    """只读执行；除非全部确定性断言通过，否则不判 PASS。"""
    case.validate()
    base = resolved_workspace if resolved_workspace is not None else Path(workspace).resolve()
    checks: list[dict[str, Any]] = []
    artifact_hash = ""
    try:
        # 冻结清单：实际文件 hash 必须与 case 记录一致，避免“改工作区后再评测”。
        for relative, expected in sorted(case.artifacts.items()):
            path = _safe_path(base, relative, resolved_base=base)
            actual = _cached_sha256(path, sha_cache, cache_lock) if path.is_file() else ""
            checks.append({"name": "artifact_hash", "path": relative,
                           "ok": bool(actual and actual == expected)})
            if actual and actual != expected:
                checks[-1]["actual"] = actual
        for assertion in case.assertions:
            path = _safe_path(base, assertion.path, resolved_base=base)
            ok, reason = _evaluate_assertion(
                assertion,
                path,
                sha_cache=sha_cache,
                cache_lock=cache_lock,
            )
            chk: dict[str, Any] = {"name": assertion.type, "path": assertion.path, "ok": bool(ok)}
            if reason and not ok:
                chk["reason"] = reason
            checks.append(chk)
        verdict = "PASS" if checks and all(item["ok"] for item in checks) else "FAIL"
        artifact_hash = hashlib.sha256(
            json.dumps([dict(item) for item in checks], ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return EvalResult(case_id=case.case_id, task_id=case.task_id, verdict=verdict,
                          checks=tuple(checks), artifact_hash=artifact_hash)
    except (EvalError, OSError, RecursionError, OverflowError) as exc:
        return EvalResult(case_id=case.case_id, task_id=case.task_id, verdict="UNKNOWN",
                          checks=tuple(checks), error=str(exc))


def freeze_case(case_id: str, task_id: str, workspace: Path, files: list[str]) -> EvalCase:
    """生成带 hash 的 case（只读）；让后续 run 能发现工作区被改。"""
    artifacts: dict[str, str] = {}
    if not files:
        raise EvalError("freeze_case 至少一个文件")
    for relative in files:
        path = _safe_path(workspace, relative)
        if not path.is_file():
            raise EvalError(f"artifact 不存在：{relative}")
        artifacts[str(relative)] = _sha256(path)
    return EvalCase(case_id=case_id, task_id=task_id,
                    assertions=(Assertion("file_exists", next(iter(artifacts))),),
                    artifacts=artifacts)


def append_result(ledger: Path, result: EvalResult, *, recorded_at: str = "") -> None:
    path = Path(ledger)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = result.as_dict()
    if recorded_at:
        record["recorded_at"] = recorded_at
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


__all__ = [
    "ASSERTION_TYPES", "Assertion", "EvalCase", "EvalError", "EvalResult",
    "append_result", "extract_trajectory_metrics", "freeze_case", "run_case",
]
