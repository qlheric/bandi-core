"""S5 独立 eval runner：只读冻结 artifact + 确定性 assertion。

边界：
- 只读 workspace/artifact，不写业务文件；
- 只做确定性检查（存在/内容/hash），不接 LLM judge；
- 结果可 JSONL 落账，但不参与 `dev_gate` 的硬 PASS/FAIL。
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

ASSERTION_TYPES = ("file_exists", "file_contains", "file_sha256")


class EvalError(RuntimeError):
    """eval case/assertion 不合法。"""


@dataclass(frozen=True)
class Assertion:
    type: str
    path: str
    contains: str = ""
    sha256: str = ""

    def validate(self) -> None:
        if self.type not in ASSERTION_TYPES:
            raise EvalError(f"assertion 类型不合法：{self.type!r}")
        if not self.path.strip():
            raise EvalError("assertion.path 不能为空")
        if self.type == "file_contains" and not self.contains:
            raise EvalError("file_contains 需要 contains")
        if self.type == "file_sha256" and not self.sha256:
            raise EvalError("file_sha256 需要 sha256")

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, "path": self.path,
                "contains": self.contains, "sha256": self.sha256}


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
            parsed_assertions.append(
                Assertion(
                    type=str(item.get("type") or ""),
                    path=str(item.get("path") or ""),
                    contains=str(item.get("contains") or ""),
                    sha256=str(item.get("sha256") or ""),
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
            if assertion.type == "file_exists":
                ok = path.is_file()
            elif assertion.type == "file_contains":
                ok = path.is_file() and assertion.contains in path.read_text(encoding="utf-8", errors="replace")
            else:
                ok = path.is_file() and _cached_sha256(path, sha_cache, cache_lock) == assertion.sha256
            checks.append({"name": assertion.type, "path": assertion.path, "ok": bool(ok)})
        verdict = "PASS" if checks and all(item["ok"] for item in checks) else "FAIL"
        artifact_hash = hashlib.sha256(
            json.dumps([dict(item) for item in checks], ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return EvalResult(case_id=case.case_id, task_id=case.task_id, verdict=verdict,
                          checks=tuple(checks), artifact_hash=artifact_hash)
    except (EvalError, OSError) as exc:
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
    "append_result", "freeze_case", "run_case",
]
