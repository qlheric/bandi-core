"""FDE L3/DBA 回放入场包校验与导入器（本地文件、纯标准库、不连 DB、不执行 SQL/DDL）。

边界说明（TASK-108，D-027/D-031 file-first）：
- 回放包是本地只读目录包：固定读取 ``meta.json`` + ``tables.json`` + ``queries.jsonl``
  + ``ground_truth.jsonl`` + ``manifest.json`` 五个直接子文件；
- 本模块只做入场包完整性 / schema / 声明校验，并复用 ``v2.fde.index_review`` 校验
  meta/tables/queries、复用 ``v2.fde.index_advisor.evaluate_cases`` 计算
  ``metrics`` / ``negative_controls``（不直接使用其 ``non_claims`` / ``l3_acceptance``）；
- 不连接任何数据库、不执行 SQL/DDL/反事实、不联网、不调用子进程、不写盘、不修改输入；
- manifest 是自声明：``validated=True`` / ``dba_reviewed=True`` 仅表示 manifest 声明通过
  schema 校验，``l3_acceptance`` 恒为 False；仍需独立 DBA/人复核评估报告后才可升级 L3 口径；
- 错误信息只包含错误码、字段路径与安全短语，不输出包正文或大段原文。
"""
from __future__ import annotations

import hashlib
import json
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from . import index_advisor as ia
from . import index_review as ir

# ---- 常量（改动需同步文档与测试）----
L3_REPLAY_FORMAT_VERSION = 1
REPLAY_SOURCE = "desensitized_replay"
MANIFEST_FILE = "manifest.json"
DATA_FILES = ("meta.json", "tables.json", "queries.jsonl", "ground_truth.jsonl")
# 单个包文件（含 manifest.json）大小上限：防误喂超大文件（20MB）
MAX_REPLAY_FILE_BYTES = 20 * 1024 * 1024
VALID_EXPECTED_ACTIONS = ia.VALID_EXPECTED_ACTIONS
L3_ACCEPTANCE_NOTE = "入场包完整性与声明已校验；仍需独立 DBA/人复核评估报告后才可升级 L3 口径"

_HEX_CHARS = frozenset("0123456789abcdef")
_MAX_DETAIL_CHARS = 200


class ReplayPackageError(ValueError):
    """回放包校验错误。

    ``code`` 为稳定错误码：``invalid``（目录/manifest/schema/meta/tables/queries/
    ground_truth 不合法）或 ``integrity_error``（四个数据文件缺失/非普通文件/
    符号链接/超限/字节数或 sha256 不匹配）。``message`` 只含字段路径与安全短语，
    不回显包内正文。
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message or "")
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)


def _invalid(message: str) -> ReplayPackageError:
    return ReplayPackageError("invalid", message)


def _integrity(message: str) -> ReplayPackageError:
    return ReplayPackageError("integrity_error", message)


def _safe_detail(message: str, limit: int = _MAX_DETAIL_CHARS) -> str:
    """把外部错误消息压成单行并限长，避免错误信息带出大段原文。"""
    text = " ".join(str(message).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_lower_hex(value: Any, length: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == length
        and all(c in _HEX_CHARS for c in value)
    )


def _parse_iso_datetime(value: Any, field: str) -> datetime:
    """解析 ISO 日期时间（stdlib datetime.fromisoformat）；失败抛 invalid。"""
    if not _is_nonempty_str(value):
        raise _invalid(f"{field} 必须是非空 ISO 日期时间字符串")
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        raise _invalid(f"{field} 不是合法的 ISO 日期时间") from None


def _require_nonempty_str(container: dict[str, Any], key: str, path: str) -> str:
    value = container.get(key)
    if not _is_nonempty_str(value):
        raise _invalid(f"{path} 必须是非空字符串")
    return value


# ---------------------------------------------------------------------------
# manifest 校验（可单独公开调用）
# ---------------------------------------------------------------------------
def validate_manifest(manifest: Any) -> dict[str, Any]:
    """校验 manifest 结构与声明字段；合法时原样返回，非法抛 ReplayPackageError("invalid")。

    规则：
    - format_version == 1；source_kind == "desensitized_replay"；
    - package_id / source_system / owner 非空 str；
    - window.start / end 为可解析 ISO 日期时间且 end > start（两端时区状态须一致）；
    - anonymization.method / reviewed_by 非空、reviewed_at ISO；
    - dba_review.reviewer / role 非空、reviewed_at ISO、decision == "approved"；
    - contains_raw_customer_data 必须显式为 False；
    - files 恰好包含四个固定数据文件键，每项 sha256 为 64 位小写 hex、bytes 为非负 int；
    - 未知顶层字段忽略；files 内额外文件键拒绝（strict）。
    """
    if not isinstance(manifest, dict):
        raise _invalid("manifest 必须是 JSON 对象")

    format_version = manifest.get("format_version")
    if (
        isinstance(format_version, bool)
        or not isinstance(format_version, int)
        or format_version != L3_REPLAY_FORMAT_VERSION
    ):
        raise _invalid(
            f"manifest.format_version 必须是 {L3_REPLAY_FORMAT_VERSION}"
        )

    _require_nonempty_str(manifest, "package_id", "manifest.package_id")

    if manifest.get("source_kind") != REPLAY_SOURCE:
        raise _invalid(f"manifest.source_kind 必须是 {REPLAY_SOURCE}")
    _require_nonempty_str(manifest, "source_system", "manifest.source_system")
    _require_nonempty_str(manifest, "owner", "manifest.owner")

    window = manifest.get("window")
    if not isinstance(window, dict):
        raise _invalid("manifest.window 必须是对象")
    start_dt = _parse_iso_datetime(window.get("start"), "manifest.window.start")
    end_dt = _parse_iso_datetime(window.get("end"), "manifest.window.end")
    if (start_dt.tzinfo is None) != (end_dt.tzinfo is None):
        raise _invalid(
            "manifest.window.start 与 manifest.window.end 的时区状态必须一致"
        )
    if not end_dt > start_dt:
        raise _invalid("manifest.window.end 必须晚于 manifest.window.start")

    anonymization = manifest.get("anonymization")
    if not isinstance(anonymization, dict):
        raise _invalid("manifest.anonymization 必须是对象")
    _require_nonempty_str(anonymization, "method", "manifest.anonymization.method")
    _require_nonempty_str(
        anonymization, "reviewed_by", "manifest.anonymization.reviewed_by"
    )
    _parse_iso_datetime(
        anonymization.get("reviewed_at"), "manifest.anonymization.reviewed_at"
    )

    dba_review = manifest.get("dba_review")
    if not isinstance(dba_review, dict):
        raise _invalid("manifest.dba_review 必须是对象")
    _require_nonempty_str(dba_review, "reviewer", "manifest.dba_review.reviewer")
    _require_nonempty_str(dba_review, "role", "manifest.dba_review.role")
    _parse_iso_datetime(
        dba_review.get("reviewed_at"), "manifest.dba_review.reviewed_at"
    )
    if dba_review.get("decision") != "approved":
        raise _invalid("manifest.dba_review.decision 必须是 approved")

    if manifest.get("contains_raw_customer_data") is not False:
        raise _invalid("manifest.contains_raw_customer_data 必须显式为 false")

    files = manifest.get("files")
    if not isinstance(files, dict):
        raise _invalid("manifest.files 必须是对象")
    expected_keys = set(DATA_FILES)
    present_keys = set(files.keys())
    missing = sorted(expected_keys - present_keys)
    if missing:
        raise _invalid(
            "manifest.files 缺少必需文件键: " + ", ".join(missing)
        )
    if present_keys - expected_keys:
        raise _invalid("manifest.files 含未知文件键（只接受四个固定数据文件）")
    for name in DATA_FILES:
        entry = files.get(name)
        path = f"manifest.files.{name}"
        if not isinstance(entry, dict):
            raise _invalid(f"{path} 必须是对象")
        if not _is_lower_hex(entry.get("sha256"), 64):
            raise _invalid(f"{path}.sha256 必须是 64 位小写十六进制字符串")
        size = entry.get("bytes")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise _invalid(f"{path}.bytes 必须是非负整数")

    return manifest


# ---------------------------------------------------------------------------
# 只读文件访问（固定文件名、拒绝 symlink/路径逃逸、限制大小）
# ---------------------------------------------------------------------------
def _resolve_package_dir(package_dir: Any) -> Path:
    if isinstance(package_dir, str) and not package_dir.strip():
        raise _invalid("package_dir 必须是非空目录路径")
    try:
        path = Path(package_dir)
    except (TypeError, ValueError):
        raise _invalid("package_dir 必须是目录路径") from None
    try:
        if not path.exists():
            raise _invalid("package_dir 不存在或不是目录")
        resolved = path.resolve(strict=True)
    except ReplayPackageError:
        raise
    except OSError as exc:
        raise _invalid(f"无法解析 package_dir: {type(exc).__name__}") from None
    if not resolved.is_dir():
        raise _invalid("package_dir 必须是目录")
    return resolved


def _read_member_bytes(pkg_resolved: Path, name: str, error_code: str) -> bytes:
    """读取包目录下一个固定直接子文件（只读、拒绝 symlink/非普通文件/逃逸/超限）。"""
    child = pkg_resolved / name
    if not child.exists() and not child.is_symlink():
        raise ReplayPackageError(error_code, f"缺少必需文件 {name}")
    if child.is_symlink():
        raise ReplayPackageError(error_code, f"{name} 不允许是符号链接")
    try:
        st = child.lstat()
        resolved = child.resolve(strict=True)
    except OSError as exc:
        raise ReplayPackageError(
            error_code, f"无法读取 {name}: {type(exc).__name__}"
        ) from None
    if not stat.S_ISREG(st.st_mode):
        raise ReplayPackageError(error_code, f"{name} 必须是常规文件")
    if not resolved.is_relative_to(pkg_resolved) or resolved.parent != pkg_resolved:
        raise ReplayPackageError(error_code, f"{name} 路径不允许逃逸出包目录")
    if st.st_size > MAX_REPLAY_FILE_BYTES:
        raise ReplayPackageError(
            error_code, f"{name} 大小超过上限 {MAX_REPLAY_FILE_BYTES} 字节"
        )
    try:
        raw = child.read_bytes()
    except OSError as exc:
        raise ReplayPackageError(
            error_code, f"无法读取 {name}: {type(exc).__name__}"
        ) from None
    if len(raw) > MAX_REPLAY_FILE_BYTES:
        raise ReplayPackageError(
            error_code, f"{name} 大小超过上限 {MAX_REPLAY_FILE_BYTES} 字节"
        )
    return raw


def _parse_json_object(raw: bytes, name: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid(f"{name} 不是合法 UTF-8") from None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _invalid(
            f"{name} 非法 JSON（第 {exc.lineno} 行第 {exc.colno} 列）"
        ) from None
    except RecursionError:
        raise _invalid(f"{name} 非法 JSON（嵌套过深）") from None
    if not isinstance(obj, dict):
        raise _invalid(f"{name} 必须是 JSON 对象")
    return obj


def _verify_data_files(
    pkg_resolved: Path, manifest: dict[str, Any]
) -> tuple[dict[str, bytes], dict[str, dict[str, Any]]]:
    """读取四个数据文件并核对 manifest 登记的字节数与 sha256。"""
    raw_files: dict[str, bytes] = {}
    file_stats: dict[str, dict[str, Any]] = {}
    for name in DATA_FILES:
        raw = _read_member_bytes(pkg_resolved, name, "integrity_error")
        expected = manifest["files"][name]
        if len(raw) != expected["bytes"]:
            raise _integrity(f"{name} 字节数与 manifest.files 不一致")
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected["sha256"]:
            raise _integrity(f"{name} sha256 与 manifest.files 不一致")
        raw_files[name] = raw
        file_stats[name] = {"sha256": digest, "bytes": len(raw)}
    return raw_files, file_stats


# ---------------------------------------------------------------------------
# ground truth 校验 / case 构造
# ---------------------------------------------------------------------------
def _validate_expected_recommendation(rec: Any, lineno: int, rec_i: int) -> None:
    prefix = f"ground_truth.jsonl 第 {lineno} 行 expected_recommendations[{rec_i}]"
    if not isinstance(rec, dict):
        raise _invalid(f"{prefix} 必须是对象")
    if not _is_nonempty_str(rec.get("table")):
        raise _invalid(f"{prefix}.table 必须是非空字符串")
    columns = rec.get("columns")
    if not isinstance(columns, list) or not columns:
        raise _invalid(f"{prefix}.columns 必须是非空 list")
    for col_i, col in enumerate(columns):
        if not _is_nonempty_str(col):
            raise _invalid(f"{prefix}.columns[{col_i}] 必须是非空字符串")


def _load_ground_truth(
    raw: bytes, queries: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """解析并校验 ground_truth.jsonl：格式/动作/推荐列/唯一 query_id/与 queries 一一对应。"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid("ground_truth.jsonl 不是合法 UTF-8") from None

    ground_truth: dict[str, dict[str, Any]] = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行非法 JSON（第 {exc.colno} 列）"
            ) from None
        except RecursionError:
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行非法 JSON（嵌套过深）"
            ) from None
        if not isinstance(obj, dict):
            raise _invalid(f"ground_truth.jsonl 第 {lineno} 行必须是 JSON 对象")

        query_id = obj.get("query_id")
        if not _is_nonempty_str(query_id):
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行 query_id 必须是非空字符串"
            )
        if query_id in ground_truth:
            raise _invalid(f"ground_truth.jsonl 第 {lineno} 行重复 query_id")

        action = obj.get("expected_action")
        if action not in VALID_EXPECTED_ACTIONS:
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行 expected_action 非法"
                f"（允许 {'/'.join(VALID_EXPECTED_ACTIONS)}）"
            )

        recs = obj.get("expected_recommendations")
        if not isinstance(recs, list):
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行 expected_recommendations 必须是 list"
            )
        for rec_i, rec in enumerate(recs):
            _validate_expected_recommendation(rec, lineno, rec_i)

        if action == "recommend" and not recs:
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行 expected_action=recommend 时"
                " expected_recommendations 不能为空"
            )
        if action in ("no_action", "reject_readonly") and recs:
            raise _invalid(
                f"ground_truth.jsonl 第 {lineno} 行 expected_action={action} 时"
                " expected_recommendations 必须为空 list"
            )

        ground_truth[query_id] = obj

    query_ids = [query["query_id"] for query in queries]
    query_id_set = set(query_ids)
    gt_id_set = set(ground_truth)
    missing_count = sum(1 for qid in query_ids if qid not in gt_id_set)
    if missing_count:
        raise _invalid(
            f"ground_truth.jsonl 缺少 query 标注（缺少 {missing_count} 条）"
        )
    extra_count = sum(1 for qid in gt_id_set if qid not in query_id_set)
    if extra_count:
        raise _invalid(
            f"ground_truth.jsonl 含多余 query 标注（多出 {extra_count} 条）"
        )
    return ground_truth


def _build_cases(
    input_data: dict[str, Any], ground_truth: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """把每个 query 与对应 ground truth 合并为 index_advisor 可评估的 case。"""
    tables = input_data["tables"]
    cases: list[dict[str, Any]] = []
    for query in input_data["queries"]:
        query_id = query["query_id"]
        gt = ground_truth[query_id]
        cases.append(
            {
                "case_id": query_id,
                "source": REPLAY_SOURCE,
                "sql": query.get("sql", ""),
                "statement_type": query["statement_type"],
                "tables": tables,
                "plan": query["plan"],
                "ground_truth": {
                    "expected_action": gt["expected_action"],
                    "expected_recommendations": gt["expected_recommendations"],
                },
            }
        )
    return cases


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------
def load_replay_package(package_dir: str | Path) -> dict[str, Any]:
    """只读加载并校验回放入场包，返回 manifest/input/ground_truth/cases/metrics 等。

    顺序：目录检查 → manifest.json 读取+schema 校验 → 四个数据文件存在/非 symlink/
    字节数/sha256 核对 → 复用 index_review 校验 meta/tables/queries → meta.source
    必须 desensitized_replay → ground truth 校验与 coverage → 构造 cases 并复用
    index_advisor.evaluate_cases 仅取 metrics/negative_controls。
    """
    pkg = _resolve_package_dir(package_dir)

    manifest_raw = _read_member_bytes(pkg, MANIFEST_FILE, "invalid")
    manifest_sha256 = hashlib.sha256(manifest_raw).hexdigest()
    manifest_obj = _parse_json_object(manifest_raw, MANIFEST_FILE)
    manifest = validate_manifest(manifest_obj)

    raw_files, file_stats = _verify_data_files(pkg, manifest)

    try:
        input_data = ir.load_review_input(pkg)
    except ir.IndexReviewError as exc:
        raise _invalid(
            _safe_detail(f"meta/tables/queries 校验失败：{exc}")
        ) from None
    except RecursionError:
        raise _invalid("meta/tables/queries 校验失败：JSON 嵌套过深") from None
    if input_data.get("source") != REPLAY_SOURCE:
        raise _invalid(f"meta.source 必须是 {REPLAY_SOURCE}")

    ground_truth = _load_ground_truth(
        raw_files["ground_truth.jsonl"], input_data["queries"]
    )
    cases = _build_cases(input_data, ground_truth)
    try:
        evaluation = ia.evaluate_cases(cases)
    except ia.IndexExperimentError as exc:
        raise _invalid(_safe_detail(f"cases 评估输入非法：{exc}")) from None
    except RecursionError:
        raise _invalid("cases 评估输入非法：嵌套过深") from None

    return {
        "manifest": manifest,
        "manifest_sha256": manifest_sha256,
        "files": file_stats,
        "input": input_data,
        "ground_truth": ground_truth,
        "cases": cases,
        "metrics": evaluation["metrics"],
        "negative_controls": evaluation["negative_controls"],
    }


def validate_replay_package(package_dir: str | Path) -> dict[str, Any]:
    """回放包入场校验摘要；坏包抛 ReplayPackageError（不返回 invalid 摘要）。"""
    loaded = load_replay_package(package_dir)
    manifest = loaded["manifest"]
    return {
        "validated": True,
        "package_id": manifest["package_id"],
        "dba_reviewed": True,
        "contains_raw_customer_data": False,
        "file_count": len(loaded["files"]),
        "query_count": len(loaded["input"]["queries"]),
        "ground_truth_count": len(loaded["ground_truth"]),
        "errors": [],
    }


def evaluate_replay_package(package_dir: str | Path) -> dict[str, Any]:
    """回放包入场校验 + 确定性规则评估；``l3_acceptance`` 恒为 False。"""
    loaded = load_replay_package(package_dir)
    manifest = loaded["manifest"]
    dba_review = manifest["dba_review"]
    return {
        "format_version": L3_REPLAY_FORMAT_VERSION,
        "package_id": manifest["package_id"],
        "validated": True,
        "source": REPLAY_SOURCE,
        "dba_reviewed": True,
        "dba_review": {
            "reviewer": dba_review["reviewer"],
            "role": dba_review["role"],
            "reviewed_at": dba_review["reviewed_at"],
            "decision": dba_review["decision"],
        },
        "contains_raw_customer_data": False,
        "l3_acceptance": False,
        "l3_acceptance_note": L3_ACCEPTANCE_NOTE,
        "metrics": loaded["metrics"],
        "negative_controls": loaded["negative_controls"],
        "case_count": len(loaded["cases"]),
        "manifest_sha256": loaded["manifest_sha256"],
        "files": loaded["files"],
    }


__all__ = [
    "ReplayPackageError",
    "validate_manifest",
    "load_replay_package",
    "validate_replay_package",
    "evaluate_replay_package",
]
