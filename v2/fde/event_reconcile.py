"""事件账只读对账与迁移预检（TASK-095）。

把某个 Engagement 的**旧域对象**（``Engagement.stage`` 与 ``evidence/*.json``）与
**事件账投影**（``v2.fde.events``）做只读比较，输出稳定 JSON 报告，供后续迁移 /
Portal 写入前人工确认。本模块**绝不写入/迁移/修复任何文件**：

- 无 ``events.jsonl`` 时不调用 ``events.load_events``（避免创建 ``events.lock``），
  也不创建 ``events.jsonl`` / ``events.lock``；
- 有 ``events.jsonl`` 时调 ``events.load_events`` 完整校验；0 字节 / 损坏 / 篡改
  抛 ``EventLogError`` **原样上抛**（不吞、不 fallback、不返回假报告）；
- 旧 Evidence 坏文件（坏 JSON / 非对象 / 字段非法 / 文件名与 id 不一致 / 重复 id）
  不抛异常，收集到 ``legacy_errors``（每项 ``{"file", "error"}``），其余合法项照常对账；
- 只读：不调用 save/write，不建目录，不写报告文件（报告只返回给调用方）。

状态规则（``status`` / ``clean`` / ``migration_required``）：
- 无事件账 → ``no_event_log`` / ``clean=False`` / ``migration_required=True``；
- 有事件账且无 ``legacy_errors``、无 ``phase_mismatch``、无 ``only_in_*``、
  无 ``field_mismatches`` → ``consistent`` / ``clean=True`` / ``migration_required=False``；
- 其余 → ``mismatch`` / ``clean=False`` / ``migration_required=True``。

证据比较规则（共有 evidence_id 才比较）：
- ``ac_ids`` 按 list 顺序逐项比较；``kind`` / ``ref`` / ``sha256`` / ``visibility`` /
  ``valid`` 比较值；``invalidated_by`` 比较两边原始字符串（旧数据缺省 ""，
  事件投影有效项为 ""、失效项为事件里的 ``invalidated_by``）——两边都空一致，
  都失效且作废人相同一致，否则不一致。
- 差异字段名按字母排序后放进 ``field_mismatches[evidence_id]``；无差异不出现。

旧 Evidence 归一化规则：
- 必填：``evidence_id``（非空 str）、``engagement_id``、``ac_ids``（非空 list[str]，元素非空）、
  ``kind``、``ref``；可选：``sha256``（缺省 ""）、``invalidated_by``（缺省 ""）、
  ``visibility``（缺省 ``internal``）、``created_at``；未知字段 → ``invalid_evidence``。
- 文件名必须等于 ``<evidence_id>.json``（不符 → ``filename_mismatch``）；
  ``engagement_id`` 必须等于目标 Engagement（不符 → ``engagement_mismatch``）。
- 重复 evidence_id：按文件名排序先出现者保留，后者 → ``duplicate_id``。
  注：文件名必须等于 id 时正常目录扫描下不会出现两个同名 id；该分支为防御性保留
  （由内部 ``_scan_evidence_paths`` 传入不同子目录同名文件测试固定）。

使用说明：
    from pathlib import Path
    from v2.fde import event_reconcile
    report = event_reconcile.reconcile_engagement(Path("var"), "e1")
    report["status"]        # "no_event_log" | "consistent" | "mismatch"
    report["clean"]         # True 仅当 status == "consistent"
    evidence, errors = event_reconcile.scan_legacy_evidence(Path("var"), "e1")
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import events
from . import models
from . import store as fde_store
from .lifecycle import lifecycle_for

__all__ = [
    "EventReconcileError",
    "scan_legacy_evidence",
    "reconcile_engagement",
]

#: 报告顶层字段固定集合（顺序即输出顺序；测试的阴性对照按此断言）
REPORT_FIELDS: tuple[str, ...] = (
    "engagement_id",
    "event_log_present",
    "event_count",
    "legacy_stage",
    "legacy_phase",
    "event_phase",
    "phase_comparable",
    "phase_mismatch",
    "legacy_evidence_count",
    "event_evidence_count",
    "only_in_legacy",
    "only_in_events",
    "field_mismatches",
    "legacy_errors",
    "status",
    "clean",
    "migration_required",
    "summary",
)

#: 旧 Evidence 允许字段（与 models.Evidence 字段对齐；v0.7 含 ard_version / ac_digests；v4.4 含 fidelity）
_LEGACY_REQUIRED = frozenset({"evidence_id", "engagement_id", "ac_ids", "kind", "ref"})
_LEGACY_OPTIONAL = frozenset({"sha256", "invalidated_by", "visibility", "created_at", "ard_version", "ac_digests", "fidelity"})
_LEGACY_ALLOWED = _LEGACY_REQUIRED | _LEGACY_OPTIONAL
_VISIBILITIES = ("internal", "client")

#: 共有证据比较字段（顺序固定；field_mismatches 里的字段名会再排序）
_COMPARED_FIELDS = ("ac_ids", "kind", "ref", "sha256", "visibility", "valid", "invalidated_by")


# ================================================================ 错误类型


class EventReconcileError(Exception):
    """对账统一异常（如 Engagement 不存在/非法）；``code`` 为机器可读错误码，不吐敏感内容。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


# ================================================================ 内部 helper


def _resolve_engagement(data_dir: Path, engagement_id: Any) -> tuple[str, models.Engagement, Path]:
    """校验 Engagement 存在且合法；返回 (干净 id, Engagement, engagement 目录)。不建任何目录/文件。"""
    try:
        directory = fde_store.engagement_dir(Path(data_dir), engagement_id)
    except (ValueError, TypeError):
        raise EventReconcileError("not_found", "engagement 不存在或 engagement_id 非法") from None
    clean = directory.name
    try:
        engagement = fde_store.load_engagement(Path(data_dir), clean)
    except (ValueError, TypeError, OSError):
        raise EventReconcileError("not_found", "engagement 不存在或数据非法") from None
    return clean, engagement, directory


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """拒绝 JSON 对象内重复键。"""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("invalid json constant")


def _validate_legacy(payload: dict[str, Any], engagement_id: str) -> str | None:
    """校验旧 Evidence JSON 对象；合法返回 None，否则返回错误类别。"""
    keys = set(payload)
    if not _LEGACY_REQUIRED <= keys:
        return "invalid_evidence"
    if keys - _LEGACY_ALLOWED:
        return "invalid_evidence"
    evidence_id = payload.get("evidence_id")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        return "invalid_evidence"
    if payload.get("engagement_id") != engagement_id:
        return "engagement_mismatch"
    ac_ids = payload.get("ac_ids")
    if not isinstance(ac_ids, list) or not ac_ids:
        return "invalid_evidence"
    for item in ac_ids:
        if not isinstance(item, str) or not item.strip():
            return "invalid_evidence"
    for field in ("kind", "ref"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            return "invalid_evidence"
    for field in ("sha256", "invalidated_by"):
        value = payload.get(field, "")
        if not isinstance(value, str):
            return "invalid_evidence"
    visibility = payload.get("visibility", "internal")
    if visibility not in _VISIBILITIES:
        return "invalid_evidence"
    created_at = payload.get("created_at")
    if created_at is not None and not isinstance(created_at, str):
        return "invalid_evidence"
    ard_version = payload.get("ard_version", 0)
    if isinstance(ard_version, bool) or not isinstance(ard_version, int) or ard_version < 0:
        return "invalid_evidence"
    ac_digests = payload.get("ac_digests", {})
    if not isinstance(ac_digests, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in ac_digests.items()
    ):
        return "invalid_evidence"
    fidelity = payload.get("fidelity", {})
    if not isinstance(fidelity, dict):
        return "invalid_evidence"
    # 等价校验：走 models.Evidence 构造，与旧域对象口径对齐（不落盘）
    try:
        models.Evidence(
            evidence_id=evidence_id,
            engagement_id=engagement_id,
            ac_ids=tuple(ac_ids),
            kind=payload["kind"],
            ref=payload["ref"],
            sha256=payload.get("sha256", ""),
            invalidated_by=payload.get("invalidated_by", ""),
            visibility=visibility,
            fidelity=dict(fidelity),
            **({"created_at": created_at} if created_at is not None else {}),
        )
    except (TypeError, ValueError, AttributeError):
        return "invalid_evidence"
    return None


def _normalize_legacy(payload: dict[str, Any]) -> dict[str, Any]:
    """把已校验的旧 Evidence 归一化为对账用形状（只读副本）。"""
    invalidated_by = payload.get("invalidated_by", "")
    return {
        "ac_ids": list(payload["ac_ids"]),
        "kind": payload["kind"],
        "ref": payload["ref"],
        "sha256": payload.get("sha256", ""),
        "visibility": payload.get("visibility", "internal"),
        "valid": not bool(invalidated_by),
        "invalidated_by": invalidated_by,
    }


def _scan_evidence_paths(
    paths: list[Path], engagement_id: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """扫描给定 evidence 文件路径列表；返回 (合法归一化 dict, legacy_errors)。不修改文件。"""
    evidence: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []
    for path in paths:
        name = path.name
        try:
            raw = path.read_bytes()
        except OSError:
            errors.append({"file": name, "error": "io_error"})
            continue
        try:
            payload = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except (UnicodeDecodeError, ValueError):
            errors.append({"file": name, "error": "bad_json"})
            continue
        if not isinstance(payload, dict):
            errors.append({"file": name, "error": "not_object"})
            continue
        problem = _validate_legacy(payload, engagement_id)
        if problem is not None:
            errors.append({"file": name, "error": problem})
            continue
        evidence_id = payload["evidence_id"]
        if path.stem != evidence_id:
            errors.append({"file": name, "error": "filename_mismatch"})
            continue
        if evidence_id in evidence:
            errors.append({"file": name, "error": "duplicate_id"})
            continue
        evidence[evidence_id] = _normalize_legacy(payload)
    return evidence, errors


def _scan_legacy_in_dir(
    engagement_dir: Path, engagement_id: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """扫描 <engagement_dir>/evidence/*.json（不存在目录 → 空）。"""
    evidence_dir = engagement_dir / "evidence"
    if not evidence_dir.is_dir():
        return {}, []
    paths = sorted((p for p in evidence_dir.glob("*.json") if p.is_file()), key=lambda p: p.name)
    return _scan_evidence_paths(paths, engagement_id)


def _compare_evidence(
    legacy: dict[str, dict[str, Any]], event_evidence: dict[str, dict[str, Any]]
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """比较旧证据与事件投影证据；返回 (only_in_legacy, only_in_events, field_mismatches)。"""
    legacy_ids = set(legacy)
    event_ids = set(event_evidence)
    only_in_legacy = sorted(legacy_ids - event_ids)
    only_in_events = sorted(event_ids - legacy_ids)
    field_mismatches: dict[str, list[str]] = {}
    for evidence_id in sorted(legacy_ids & event_ids):
        old = legacy[evidence_id]
        new = event_evidence[evidence_id]
        diffs: list[str] = []
        for field in _COMPARED_FIELDS:
            old_value = old.get(field)
            new_value = new.get(field)
            if field == "invalidated_by":
                old_value = "" if old_value is None else old_value
                new_value = "" if new_value is None else new_value
            if old_value != new_value:
                diffs.append(field)
        if diffs:
            field_mismatches[evidence_id] = sorted(diffs)
    return only_in_legacy, only_in_events, field_mismatches


# ================================================================ 公共 API


def scan_legacy_evidence(
    data_dir: Path, engagement_id: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """只读扫描旧 Evidence：返回 (按 evidence_id 索引的归一化 dict, legacy_errors 列表)。

    - 先校验 Engagement 存在/合法（不存在/非法 → EventReconcileError("not_found")）；
    - ``<data_dir>/fde/engagements/<eid>/evidence/*.json`` 不存在 → ({}, [])；
    - 坏文件收集到 legacy_errors（不抛、不崩），合法项归一化为
      ``{"ac_ids", "kind", "ref", "sha256", "visibility", "valid", "invalidated_by"}``；
    - 不写任何文件。
    """
    clean, _engagement, directory = _resolve_engagement(data_dir, engagement_id)
    return _scan_legacy_in_dir(directory, clean)


def reconcile_engagement(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """只读对账：旧 stage/Evidence vs 事件账投影；返回 JSON 可序列化报告（不写任何文件）。

    - 无 events.jsonl → 不调用 events.load_events（不创建 events.lock）；
    - 有 events.jsonl → events.load_events 完整校验；损坏抛 EventLogError 原样上抛；
    - 重复调用同输入结果一致。
    """
    data_root = Path(data_dir)
    clean, engagement, directory = _resolve_engagement(data_root, engagement_id)

    legacy_stage = engagement.stage
    legacy_lifecycle = lifecycle_for(legacy_stage)
    legacy_phase = (
        legacy_lifecycle["internal_phase"]["key"]
        if legacy_lifecycle.get("internal_phase") is not None
        else None
    )

    # 事件账：文件不存在时不调用 load_events（避免创建 events.lock）
    log_path = events.event_log_path(data_root, clean)
    event_log_present = log_path.exists()
    event_phase: str | None = None
    phase_comparable = False
    phase_mismatch: bool | None = None
    event_evidence: dict[str, dict[str, Any]] = {}
    event_count = 0
    if event_log_present:
        records = events.load_events(data_root, clean)  # 损坏 → EventLogError 原样上抛
        event_count = len(records)
        projection = events.project_events(clean, records)
        event_phase = projection["internal_phase"]["key"]
        phase_comparable = True
        phase_mismatch = legacy_phase != event_phase
        event_evidence = projection.get("evidence") or {}

    legacy_evidence, legacy_errors = _scan_legacy_in_dir(directory, clean)
    only_in_legacy, only_in_events, field_mismatches = _compare_evidence(legacy_evidence, event_evidence)

    if not event_log_present:
        status = "no_event_log"
        clean_flag = False
        migration_required = True
    else:
        has_diff = bool(
            phase_mismatch or only_in_legacy or only_in_events or field_mismatches or legacy_errors
        )
        if has_diff:
            status = "mismatch"
            clean_flag = False
            migration_required = True
        else:
            status = "consistent"
            clean_flag = True
            migration_required = False

    report: dict[str, Any] = {
        "engagement_id": clean,
        "event_log_present": event_log_present,
        "event_count": event_count,
        "legacy_stage": legacy_stage,
        "legacy_phase": legacy_phase,
        "event_phase": event_phase,
        "phase_comparable": phase_comparable,
        "phase_mismatch": phase_mismatch,
        "legacy_evidence_count": len(legacy_evidence),
        "event_evidence_count": len(event_evidence),
        "only_in_legacy": only_in_legacy,
        "only_in_events": only_in_events,
        "field_mismatches": field_mismatches,
        "legacy_errors": legacy_errors,
        "status": status,
        "clean": clean_flag,
        "migration_required": migration_required,
        "summary": {
            "only_in_legacy": len(only_in_legacy),
            "only_in_events": len(only_in_events),
            "field_mismatches": len(field_mismatches),
            "legacy_errors": len(legacy_errors),
        },
    }
    return report
