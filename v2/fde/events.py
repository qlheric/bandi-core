"""append-only 事件账 + 阶段/证据/决策/签认/采用/交接投影内核（TASK-093 / TASK-099 / D-002 / D-039）。

设计要点：
- 每个 Engagement 一条 JSONL 事件账：<data_dir>/fde/engagements/<eid>/events.jsonl
  （复用 ``fde_store.engagement_dir`` 的安全 id 规则，不把 id 直接拼未校验路径）。
- 只追加：``append_event`` 绝不重写/截断/删除旧行；损坏日志拒绝写入（fail-closed）。
- 哈希链：``hash = sha256(canonical_json(record_without_hash))``，``prev_hash`` 指向上一条
  ``hash``，第一条用 64 个 ``"0"``。
- 并发：模块级 ``threading.RLock`` + 跨进程文件锁 ``<engagement_dir>/events.lock``
  （标准库：Windows ``msvcrt`` / 其它平台 ``fcntl``，与 Portal 审计锁同一写法）。
- 投影：``project_events`` 为纯函数，从事件确定性推导内部段 / 客户步 / 证据状态，
  以及 TASK-099 新增的决策 / 交付物签认 / 采用记录 / 交接演练记录，
  ``source="event_log"``（与 TASK-089 的 ``legacy_stage_mapping`` 区分）。
- 边界：独立内核；不改 ``models.Engagement.stage``，不接入旧 store / Portal / API / 前端，
  不做旧数据迁移；不改写其它 Engagement 文件。日志/投影/错误不写敏感正文。

TASK-099 新增事件（旧 3 种事件语义/格式/投影字段保持不变）：
- ``decision.recorded``：决策 continue/adjust/pause/stop；stop 为终态（之后任何决策被拒），
  pause/stop 阻断 phase approved（rejected 仍可记录）；决策本身不改变 internal_phase。
- ``signoff.recorded`` 新增 ``scope="deliverable"``：按交付物 target 记录人工确认/驳回，
  投影 ``deliverables`` 取每个 target 的最新状态；不推进阶段。
- ``adoption.recorded``：记录结果指标观测（不自动判定是否达标，不提供 adoption_met）。
- ``handover.recorded``：记录客户操作者亲手完成的演练动作；``handover_completed`` 仅在
  某一条记录的 performed 包含全部四个动作时为 True。

使用说明：
    from v2.fde import events
    events.append_event(data_dir, "e1", "evidence.recorded", {
        "evidence_id": "ev-1", "ac_ids": ["AC-1"], "kind": "report", "ref": "reports/ev-1.md",
    })
    events.append_event(data_dir, "e1", "signoff.recorded", {
        "scope": "phase", "target": "phase1", "decision": "approved",
    })
    proj = events.project_engagement(data_dir, "e1")
    # proj["internal_phase"]["key"] == "phase1"，proj["customer_step"]["key"] == "requirements"
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

if os.name == "nt":  # 跨进程锁：标准库实现（Windows msvcrt / 其它平台 fcntl），不引入新依赖
    import msvcrt
else:
    import fcntl

from . import fs_lock as fde_fs_lock
from . import lifecycle
from . import store as fde_store

__all__ = [
    "EventLogError",
    "EventError",
    "EVENT_VERIFY_MODE_ENV",
    "ZERO_HASH",
    "MAX_PAYLOAD_BYTES",
    "EVENT_TYPES",
    "SIGNOFF_SCOPES",
    "DECISION_VALUES",
    "HANDOVER_ACTIONS",
    "clear_event_checkpoint_cache",
    "event_verify_mode",
    "event_log_path",
    "append_event",
    "load_events",
    "verify_events",
    "project_events",
    "project_engagement",
]

EVENT_VERIFY_MODE_ENV = "BANDI_EVENT_VERIFY_MODE"
_EVENT_VERIFY_MODES = frozenset({"auto", "strict", "trigger_verified"})
_FILE_EVENT_CACHE_LOCK = threading.Lock()
# norm_abs_path -> (raw_file_sha256, validated_state)
_FILE_EVENT_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_FILE_EVENT_CACHE_MAX = 256


def event_verify_mode() -> str:
    """读取事件链校验模式（auto|strict|trigger_verified；非法值回退 auto）。"""
    raw = str(os.environ.get(EVENT_VERIFY_MODE_ENV, "auto") or "auto").strip().lower()
    return raw if raw in _EVENT_VERIFY_MODES else "auto"


def clear_event_checkpoint_cache() -> None:
    """清空进程内基于全文件 SHA-256 锚定的事件状态检查点缓存（纯内存，零落盘）。"""
    with _FILE_EVENT_CACHE_LOCK:
        _FILE_EVENT_CACHE.clear()


def _clone_state(state: dict[str, Any]) -> dict[str, Any]:
    """O(1) 写时复制状态浅拷贝（单条 evidence 作废时原地替换该条目副本，避免 2,000+ 条目 O(E) 深拷贝）。"""
    return {
        "engagement_id": state["engagement_id"],
        "phase_idx": int(state["phase_idx"]),
        "evidence": dict(state["evidence"]),
        "signoff_count": int(state["signoff_count"]),
        "last_sequence": int(state["last_sequence"]),
        "last_hash": str(state["last_hash"]),
        "decisions": list(state["decisions"]),
        "deliverables": dict(state["deliverables"]),
        "adoption_records": list(state["adoption_records"]),
        "handover_records": list(state["handover_records"]),
    }


# ================================================================ 错误类型


class EventLogError(Exception):
    """事件账内核统一异常基类；``code`` 为机器可读错误码，message 不写敏感内容。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


class EventError(EventLogError):
    """事件写入/语义校验失败：未知类型、payload 非法、阶段乱序、重复证据、not_found 等。"""


# ================================================================ 常量


#: 首条事件的 prev_hash（64 个 "0"）
ZERO_HASH = "0" * 64
#: 单条事件 payload 规范化 JSON 的 UTF-8 字节上限（超长异常 payload 拒绝）
MAX_PAYLOAD_BYTES = 64 * 1024
#: 事件类型集合：保留 TASK-093 的 3 种及原顺序，TASK-099 追加 3 种
EVENT_TYPES = (
    "signoff.recorded",
    "evidence.recorded",
    "evidence.invalidated",
    "decision.recorded",
    "adoption.recorded",
    "handover.recorded",
)
#: 合法签认 scope；TASK-099 追加 deliverable
SIGNOFF_SCOPES = ("phase", "ac", "go_live", "handover", "deliverable")
SIGNOFF_DECISIONS = ("approved", "rejected")
EVIDENCE_VISIBILITIES = ("internal", "client")
#: 决策取值：continue/adjust/pause/stop（stop 为终态）
DECISION_VALUES = ("continue", "adjust", "pause", "stop")
#: 交接演练必须由客户操作者亲手完成的四个动作（顺序固定，也用于投影 handover_required_actions）
HANDOVER_ACTIONS = ("use", "troubleshoot", "restore", "train")

#: phase → customer step 映射（D-043 口径）
PHASE_TO_CUSTOMER: dict[str, str] = {
    "phase0": "requirements",
    "phase1": "requirements",
    "phase2": "poc",
    "phase3": "privatization",
    "phase4": "handover",
}

_PHASE_KEYS: tuple[str, ...] = tuple(item["key"] for item in lifecycle.INTERNAL_PHASES)
_PHASE_BY_KEY: dict[str, dict[str, str]] = {item["key"]: item for item in lifecycle.INTERNAL_PHASES}
_STEP_BY_KEY: dict[str, dict[str, str]] = {item["key"]: item for item in lifecycle.CUSTOMER_STEPS}

_RECORD_KEYS = frozenset(
    {"sequence", "event_id", "engagement_id", "event_type", "actor", "occurred_at", "payload", "prev_hash", "hash"}
)
_SIGNOFF_KEYS = frozenset(
    {"scope", "target", "decision", "actor_email", "comment", "evidence_ref", "signature_meaning", "signer_display_name"}
)
_EVIDENCE_RECORDED_KEYS = frozenset({"evidence_id", "ac_ids", "kind", "ref", "sha256", "visibility"})
_EVIDENCE_INVALIDATED_KEYS = frozenset({"evidence_id", "reason", "invalidated_by"})
_DECISION_KEYS = frozenset({"decision", "reason", "owner", "evidence_ref", "resume_condition"})
_ADOPTION_KEYS = frozenset(
    {"metric", "baseline", "target", "observed", "window", "source", "decision_owner", "evidence_ref", "note"}
)
_ADOPTION_REQUIRED_KEYS = _ADOPTION_KEYS - {"note"}
_HANDOVER_KEYS = frozenset({"operator", "performed", "evidence_ref", "note"})
_HANDOVER_REQUIRED_KEYS = _HANDOVER_KEYS - {"note"}

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_EVENT_ID_RE = re.compile(r"^evt_[0-9a-f]{8,64}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


# ================================================================ 锁（线程 + 跨进程）


#: 模块级可重入锁：所有「读 → 校验 → 追加」都在它下面完成
_LOCK = threading.RLock()
#: 本进程已持有的锁文件：规范化路径 -> [重入深度, fd]；只在持 _LOCK 时读写
_PROCESS_LOCKS: dict[str, list[int]] = {}


def _os_lock(fd: int) -> None:
    """阻塞获取 fd 第 0 字节排它锁（Windows LK_LOCK 超时抛 OSError，循环重试直到拿到）。"""
    if os.name == "nt":
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                continue  # 另一进程仍持锁：继续等待（持锁进程退出时 OS 自动释放）
    fcntl.flock(fd, fcntl.LOCK_EX)


def _os_unlock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _ledger_lock(lock_path: Path) -> Iterator[None]:
    """跨进程互斥：复用统一 fde_store.process_file_lock 对 <engagement_dir>/events.lock 加锁（同线程可重入）。"""
    with fde_store.process_file_lock(lock_path):
        yield


# ================================================================ 规范化 JSON / 哈希


def _canonical_json(value: Any) -> str:
    """稳定规范化 JSON：sort_keys + ensure_ascii=False + 无空格分隔 + 拒绝 NaN。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _event_hash(body: dict[str, Any]) -> str:
    """事件哈希：sha256(canonical_json(record_without_hash)) 的 hex。"""
    return hashlib.sha256(_canonical_json(body).encode("utf-8")).hexdigest()


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """拒绝 JSON 对象内重复键（防止同名字段后值覆盖前值）。"""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("invalid json constant")


def _parse_json_line(line: str, index: int) -> Any:
    try:
        return json.loads(line, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except ValueError:
        raise EventLogError("corrupt_log", f"第 {index} 行不是合法 JSON") from None


def _is_iso_timestamp(value: Any) -> bool:
    """occurred_at 必须是非空字符串且能被 datetime.fromisoformat 解析。"""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


# ================================================================ 状态机（校验 + 投影）


def _new_state(engagement_id: str) -> dict[str, Any]:
    return {
        "engagement_id": engagement_id,
        "phase_idx": 0,
        "evidence": {},
        "signoff_count": 0,
        "last_sequence": 0,
        "last_hash": ZERO_HASH,
        # ---- TASK-099 新增状态 ----
        "decisions": [],
        "deliverables": {},
        "adoption_records": [],
        "handover_records": [],
    }


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EventError("invalid_payload", f"{field} 必须是非空字符串")
    return value


def _last_decision(state: dict[str, Any]) -> str:
    """最新一条 decision.recorded 的取值；无决策记录 → ""。"""
    decisions = state["decisions"]
    return decisions[-1]["decision"] if decisions else ""


def _is_finite_number(value: Any) -> bool:
    """有限数字：int/float 且非 bool，排除 NaN / ±inf（不引入 math 导入，保持标准库白名单不变）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if value != value:  # NaN
        return False
    return value != float("inf") and value != float("-inf")


def _require_str_or_finite_number(value: Any, field: str) -> Any:
    """指标值：非空字符串或有限数字（bool 不算数字）。"""
    if isinstance(value, str):
        if not value.strip():
            raise EventError("invalid_payload", f"{field} 必须是非空字符串或有限数字")
        return value
    if _is_finite_number(value):
        return value
    raise EventError("invalid_payload", f"{field} 必须是非空字符串或有限数字")


def _apply_signoff(state: dict[str, Any], payload: dict[str, Any], *, sequence: int,
                   occurred_at: str) -> dict[str, Any]:
    """校验 signoff.recorded payload；仅 scope=phase & decision=approved 推进一段。

    TASK-099：新增 scope=deliverable（记录交付物人工确认/驳回，不改阶段）；
    pause 时 phase approved → ``phase_advance_blocked``；stop 后 phase approved → ``project_stopped``；
    phase rejected 只记签认历史，任何状态下仍允许记录。
    """
    if set(payload) - _SIGNOFF_KEYS:
        raise EventError("invalid_payload", "signoff.recorded 含有未知字段")
    if not {"scope", "target", "decision"} <= set(payload):
        raise EventError("invalid_payload", "signoff.recorded 缺少必填字段")
    scope = payload["scope"]
    if not isinstance(scope, str) or scope not in SIGNOFF_SCOPES:
        raise EventError("invalid_payload", "scope 非法")
    target = _require_non_empty_str(payload["target"], "target")
    decision = payload["decision"]
    if not isinstance(decision, str) or decision not in SIGNOFF_DECISIONS:
        raise EventError("invalid_payload", "decision 非法")
    if "actor_email" in payload:
        _require_non_empty_str(payload["actor_email"], "actor_email")
    if "comment" in payload and not isinstance(payload["comment"], str):
        raise EventError("invalid_payload", "comment 必须是字符串")
    if "evidence_ref" in payload and not isinstance(payload["evidence_ref"], str):
        raise EventError("invalid_payload", "evidence_ref 必须是字符串")
    if "signature_meaning" in payload and not isinstance(payload["signature_meaning"], str):
        raise EventError("invalid_payload", "signature_meaning 必须是字符串")
    if "signer_display_name" in payload and not isinstance(payload["signer_display_name"], str):
        raise EventError("invalid_payload", "signer_display_name 必须是字符串")
    if scope == "phase":
        if decision == "approved":
            # 决策阻断：stop 终态优先于 pause 阻断；二者都不改变 internal_phase
            last_decision = _last_decision(state)
            if last_decision == "stop":
                raise EventError("project_stopped", "项目已 stop（终态），拒绝 phase approved")
            if last_decision == "pause":
                raise EventError("phase_advance_blocked", "决策为 pause，阶段推进被阻断")
            # 只允许前进一步：target 必须等于当前段的下一个；跳过/回退/重复/未知/已末段都算 out_of_order
            next_idx = state["phase_idx"] + 1
            if next_idx >= len(_PHASE_KEYS) or _PHASE_KEYS[next_idx] != target:
                raise EventError("phase_out_of_order", "阶段只能按 INTERNAL_PHASES 顺序前进一步")
            state["phase_idx"] = next_idx
        else:
            # rejected 记录签认历史，不推进阶段；target 仍须为合法 phase key
            if target not in _PHASE_BY_KEY:
                raise EventError("invalid_payload", "phase target 不是合法内部段")
    elif scope == "deliverable":
        # 交付物签认：按 target 取最新状态（历史保留在事件日志），不影响阶段推进
        state["deliverables"][target] = {
            "status": decision,
            "actor_email": payload.get("actor_email", ""),
            "sequence": sequence,
            "comment": payload.get("comment", ""),
            "occurred_at": occurred_at,
        }
    state["signoff_count"] += 1
    return dict(payload)


def _apply_decision(state: dict[str, Any], payload: dict[str, Any], *, sequence: int,
                    occurred_at: str) -> dict[str, Any]:
    """校验 decision.recorded payload 并记录决策；stop 为终态，不改变 internal_phase。"""
    if _last_decision(state) == "stop":
        # 终态：stop 之后任何后续 decision.recorded（含 stop/continue/adjust/pause）一律拒绝
        raise EventError("project_stopped", "项目已 stop（终态），拒绝后续决策")
    if set(payload) - _DECISION_KEYS:
        raise EventError("invalid_payload", "decision.recorded 含有未知字段")
    if not {"decision", "reason", "owner"} <= set(payload):
        raise EventError("invalid_payload", "decision.recorded 缺少必填字段")
    decision = payload["decision"]
    if not isinstance(decision, str) or decision not in DECISION_VALUES:
        raise EventError("invalid_payload", "decision 非法")
    reason = _require_non_empty_str(payload["reason"], "reason")
    owner = _require_non_empty_str(payload["owner"], "owner")
    evidence_ref = ""
    if "evidence_ref" in payload:
        evidence_ref = _require_non_empty_str(payload["evidence_ref"], "evidence_ref")
    resume_condition = ""
    if "resume_condition" in payload:
        resume_condition = _require_non_empty_str(payload["resume_condition"], "resume_condition")
    elif decision == "pause":
        raise EventError("invalid_payload", "decision=pause 时 resume_condition 必填且非空")
    state["decisions"].append({
        "sequence": sequence,
        "decision": decision,
        "reason": reason,
        "owner": owner,
        "evidence_ref": evidence_ref,
        "resume_condition": resume_condition,
        "occurred_at": occurred_at,
    })
    return dict(payload)


def _apply_adoption(state: dict[str, Any], payload: dict[str, Any], *, sequence: int,
                    occurred_at: str) -> dict[str, Any]:
    """校验 adoption.recorded payload 并记录采用观测；不自动判定达标（无 adoption_met）。"""
    if set(payload) - _ADOPTION_KEYS:
        raise EventError("invalid_payload", "adoption.recorded 含有未知字段")
    if not _ADOPTION_REQUIRED_KEYS <= set(payload):
        raise EventError("invalid_payload", "adoption.recorded 缺少必填字段")
    metric = _require_non_empty_str(payload["metric"], "metric")
    baseline = _require_str_or_finite_number(payload["baseline"], "baseline")
    target = _require_str_or_finite_number(payload["target"], "target")
    observed = _require_str_or_finite_number(payload["observed"], "observed")
    window = _require_non_empty_str(payload["window"], "window")
    source = _require_non_empty_str(payload["source"], "source")
    decision_owner = _require_non_empty_str(payload["decision_owner"], "decision_owner")
    evidence_ref = _require_non_empty_str(payload["evidence_ref"], "evidence_ref")
    note = ""
    if "note" in payload:
        if not isinstance(payload["note"], str):
            raise EventError("invalid_payload", "note 必须是字符串")
        note = payload["note"]
    record: dict[str, Any] = {
        "sequence": sequence,
        "metric": metric,
        "baseline": baseline,
        "target": target,
        "observed": observed,
        "window": window,
        "source": source,
        "decision_owner": decision_owner,
        "evidence_ref": evidence_ref,
        "note": note,
        "occurred_at": occurred_at,
    }
    state["adoption_records"].append(record)
    normalized: dict[str, Any] = {
        "metric": metric,
        "baseline": baseline,
        "target": target,
        "observed": observed,
        "window": window,
        "source": source,
        "decision_owner": decision_owner,
        "evidence_ref": evidence_ref,
    }
    if "note" in payload:
        normalized["note"] = note
    return normalized


def _apply_handover(state: dict[str, Any], payload: dict[str, Any], *, sequence: int,
                    occurred_at: str) -> dict[str, Any]:
    """校验 handover.recorded payload 并记录演练；performed 去重保序，元素须属于 HANDOVER_ACTIONS。"""
    if set(payload) - _HANDOVER_KEYS:
        raise EventError("invalid_payload", "handover.recorded 含有未知字段")
    if not _HANDOVER_REQUIRED_KEYS <= set(payload):
        raise EventError("invalid_payload", "handover.recorded 缺少必填字段")
    operator = _require_non_empty_str(payload["operator"], "operator")
    raw_performed = payload["performed"]
    if not isinstance(raw_performed, (list, tuple)) or not raw_performed:
        raise EventError("invalid_payload", "performed 必须是非空 list[str]")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_performed:
        if not isinstance(item, str) or not item.strip():
            raise EventError("invalid_payload", "performed 元素必须是非空字符串")
        if item not in HANDOVER_ACTIONS:
            raise EventError("invalid_payload", "performed 含未知交接动作")
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    evidence_ref = _require_non_empty_str(payload["evidence_ref"], "evidence_ref")
    note = ""
    if "note" in payload:
        if not isinstance(payload["note"], str):
            raise EventError("invalid_payload", "note 必须是字符串")
        note = payload["note"]
    state["handover_records"].append({
        "sequence": sequence,
        "operator": operator,
        "performed": list(cleaned),
        "evidence_ref": evidence_ref,
        "note": note,
        "occurred_at": occurred_at,
    })
    normalized: dict[str, Any] = {
        "operator": operator,
        "performed": list(cleaned),
        "evidence_ref": evidence_ref,
    }
    if "note" in payload:
        normalized["note"] = note
    return normalized


def _apply_evidence_recorded(state: dict[str, Any], payload: dict[str, Any], *, sequence: int) -> dict[str, Any]:
    """校验 evidence.recorded payload；ac_ids 去重保序；visibility 缺省 internal。"""
    if set(payload) - _EVIDENCE_RECORDED_KEYS:
        raise EventError("invalid_payload", "evidence.recorded 含有未知字段")
    if not {"evidence_id", "ac_ids", "kind", "ref"} <= set(payload):
        raise EventError("invalid_payload", "evidence.recorded 缺少必填字段")
    evidence_id = payload["evidence_id"]
    if not isinstance(evidence_id, str):
        raise EventError("invalid_payload", "evidence_id 必须是非空安全 id")
    try:
        evidence_id = fde_store.validate_safe_id(evidence_id, "evidence_id")
    except ValueError:
        raise EventError("invalid_payload", "evidence_id 必须是非空安全 id（字母数字开头、不含 ../: 与保留设备名）") from None
    if evidence_id in state["evidence"]:
        # 重复 evidence_id（无论是否已 invalidated）一律拒绝
        raise EventError("duplicate_evidence", "evidence_id 已存在")
    ac_ids = payload["ac_ids"]
    if not isinstance(ac_ids, (list, tuple)) or not ac_ids:
        raise EventError("invalid_payload", "ac_ids 必须是非空 list[str]")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in ac_ids:
        if not isinstance(item, str) or not item.strip():
            raise EventError("invalid_payload", "ac_ids 元素必须是非空字符串")
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    kind = _require_non_empty_str(payload["kind"], "kind")
    ref = _require_non_empty_str(payload["ref"], "ref")
    sha256 = payload.get("sha256", "")
    if not isinstance(sha256, str):
        raise EventError("invalid_payload", "sha256 必须是字符串")
    visibility = payload.get("visibility", "internal")
    if not isinstance(visibility, str) or visibility not in EVIDENCE_VISIBILITIES:
        raise EventError("invalid_payload", "visibility 必须是 internal 或 client")
    normalized: dict[str, Any] = {
        "evidence_id": evidence_id,
        "ac_ids": cleaned,
        "kind": kind,
        "ref": ref,
        "visibility": visibility,
    }
    if "sha256" in payload:
        normalized["sha256"] = sha256
    state["evidence"][evidence_id] = {
        "evidence_id": evidence_id,
        "ac_ids": list(cleaned),
        "kind": kind,
        "ref": ref,
        "sha256": sha256,
        "visibility": visibility,
        "valid": True,
        "recorded_sequence": sequence,
        "invalidated_by": "",
        "invalidated_at": "",
        "invalidation_reason": "",
    }
    return normalized


def _apply_evidence_invalidated(state: dict[str, Any], payload: dict[str, Any], *, occurred_at: str) -> dict[str, Any]:
    """校验 evidence.invalidated payload；只标记失效，保留原记录。"""
    if set(payload) != _EVIDENCE_INVALIDATED_KEYS:
        raise EventError("invalid_payload", "evidence.invalidated 字段集合不符")
    evidence_id = _require_non_empty_str(payload["evidence_id"], "evidence_id")
    _require_non_empty_str(payload["reason"], "reason")
    _require_non_empty_str(payload["invalidated_by"], "invalidated_by")
    entry = state["evidence"].get(evidence_id)
    if entry is None:
        raise EventError("unknown_evidence", "evidence_id 尚未记录")
    if not entry["valid"]:
        raise EventError("already_invalidated", "该证据已失效")
    # Copy-on-write 替换条目，避免原地修改污染只读缓存快照
    updated = dict(entry)
    updated["valid"] = False
    updated["invalidated_by"] = payload["invalidated_by"]
    updated["invalidated_at"] = occurred_at
    updated["invalidation_reason"] = payload["reason"]
    state["evidence"][evidence_id] = updated
    return dict(payload)


def _apply_event(
    state: dict[str, Any],
    event_type: Any,
    payload: Any,
    *,
    sequence: int,
    occurred_at: str,
) -> dict[str, Any]:
    """校验单条事件语义并更新 state；返回规范化后的 payload（写入账本用）。"""
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise EventError("unknown_event_type", "未知事件类型")
    if not isinstance(payload, dict):
        raise EventError("invalid_payload", "payload 必须是 JSON 对象")
    if event_type == "signoff.recorded":
        normalized = _apply_signoff(state, payload, sequence=sequence, occurred_at=occurred_at)
    elif event_type == "evidence.recorded":
        normalized = _apply_evidence_recorded(state, payload, sequence=sequence)
    elif event_type == "evidence.invalidated":
        normalized = _apply_evidence_invalidated(state, payload, occurred_at=occurred_at)
    elif event_type == "decision.recorded":
        normalized = _apply_decision(state, payload, sequence=sequence, occurred_at=occurred_at)
    elif event_type == "adoption.recorded":
        normalized = _apply_adoption(state, payload, sequence=sequence, occurred_at=occurred_at)
    else:  # handover.recorded（EVENT_TYPES 已校验，此处为最后一种已知类型）
        normalized = _apply_handover(state, payload, sequence=sequence, occurred_at=occurred_at)
    try:
        encoded = _canonical_json(normalized)
    except (TypeError, ValueError):
        raise EventError("invalid_payload", "payload 必须是 JSON 可序列化对象") from None
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise EventError("payload_too_large", "payload 超过长度上限")
    return normalized


def _validate_events(engagement_id: str, records: Any) -> dict[str, Any]:
    """逐条校验事件记录结构、哈希链、序号、event_id、engagement_id 与语义，返回最终状态。"""
    if not isinstance(records, (list, tuple)):
        raise EventLogError("corrupt_log", "事件列表必须是 list")
    state = _new_state(engagement_id)
    prev_hash = ZERO_HASH
    seen_ids: set[str] = set()
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise EventLogError("corrupt_log", f"第 {index} 条事件不是 JSON 对象")
        if set(record) != _RECORD_KEYS:
            raise EventLogError("corrupt_log", f"第 {index} 条事件字段集合不符")
        seq = record["sequence"]
        if type(seq) is not int or seq != index:
            raise EventLogError("corrupt_log", f"第 {index} 条事件 sequence 不连续")
        event_id = record["event_id"]
        if not isinstance(event_id, str) or not _EVENT_ID_RE.match(event_id):
            raise EventLogError("corrupt_log", f"第 {index} 条事件 event_id 格式非法")
        if event_id in seen_ids:
            raise EventLogError("corrupt_log", f"第 {index} 条事件 event_id 重复")
        seen_ids.add(event_id)
        if record["engagement_id"] != engagement_id:
            raise EventLogError("corrupt_log", f"第 {index} 条事件 engagement_id 不匹配")
        actor = record["actor"]
        if not isinstance(actor, str) or not actor.strip():
            raise EventLogError("corrupt_log", f"第 {index} 条事件 actor 非法")
        occurred_at = record["occurred_at"]
        if not _is_iso_timestamp(occurred_at):
            raise EventLogError("corrupt_log", f"第 {index} 条事件 occurred_at 非法")
        if record["prev_hash"] != prev_hash:
            raise EventLogError("corrupt_log", f"第 {index} 条事件 prev_hash 与上一条不衔接")
        stored_hash = record["hash"]
        if not isinstance(stored_hash, str) or not _HASH_RE.match(stored_hash):
            raise EventLogError("corrupt_log", f"第 {index} 条事件 hash 格式非法")
        body = {key: value for key, value in record.items() if key != "hash"}
        try:
            expected_hash = _event_hash(body)
        except (TypeError, ValueError):
            raise EventLogError("corrupt_log", f"第 {index} 条事件无法计算哈希") from None
        if stored_hash != expected_hash:
            raise EventLogError("corrupt_log", f"第 {index} 条事件哈希不匹配")
        # 语义 / payload 校验：未知类型、阶段乱序、重复证据、决策阻断等抛 EventError（EventLogError 子类）
        _apply_event(state, record["event_type"], record["payload"], sequence=seq, occurred_at=occurred_at)
        prev_hash = stored_hash
    state["last_sequence"] = len(records)
    state["last_hash"] = prev_hash
    return state


def _projection_from_state(state: dict[str, Any]) -> dict[str, Any]:
    """把已校验状态转成 JSON 可序列化的投影输出（全新副本）。"""
    phase = _PHASE_BY_KEY[_PHASE_KEYS[state["phase_idx"]]]
    step = _STEP_BY_KEY[PHASE_TO_CUSTOMER[phase["key"]]]
    evidence: dict[str, dict[str, Any]] = {}
    valid_count = 0
    for evidence_id, entry in state["evidence"].items():
        if entry["valid"]:
            valid_count += 1
        evidence[evidence_id] = {
            "evidence_id": entry["evidence_id"],
            "ac_ids": list(entry["ac_ids"]),
            "kind": entry["kind"],
            "ref": entry["ref"],
            "sha256": entry["sha256"],
            "visibility": entry["visibility"],
            "valid": entry["valid"],
            "recorded_sequence": entry["recorded_sequence"],
            "invalidated_by": entry["invalidated_by"],
            "invalidated_at": entry["invalidated_at"],
            "invalidation_reason": entry["invalidation_reason"],
        }
    # ---- TASK-099 投影（旧日志/无新事件也有默认值）----
    decisions = [dict(item) for item in state["decisions"]]
    last_decision = decisions[-1]["decision"] if decisions else ""
    stopped = last_decision == "stop"
    phase_advance_blocked = last_decision in ("pause", "stop")
    deliverables = {target: dict(entry) for target, entry in state["deliverables"].items()}
    adoption_records = [dict(record) for record in state["adoption_records"]]
    handover_records = [
        dict(record, performed=list(record["performed"])) for record in state["handover_records"]
    ]
    required = list(HANDOVER_ACTIONS)
    handover_completed = any(set(record["performed"]) >= set(HANDOVER_ACTIONS) for record in handover_records)
    return {
        "engagement_id": state["engagement_id"],
        "source": "event_log",
        "internal_phase": dict(phase),
        "customer_step": dict(step),
        "phase_index": state["phase_idx"],
        "evidence": evidence,
        "evidence_count": len(evidence),
        "valid_evidence_count": valid_count,
        "signoff_count": state["signoff_count"],
        "last_sequence": state["last_sequence"],
        "last_hash": state["last_hash"],
        # TASK-099：决策
        "decisions": decisions,
        "last_decision": last_decision,
        "stopped": stopped,
        "phase_advance_blocked": phase_advance_blocked,
        # TASK-099：交付物签认（每个 target 取最新状态）
        "deliverables": deliverables,
        # TASK-099：采用观测（不自动判定是否达标，不提供 adoption_met）
        "adoption_records": adoption_records,
        "adoption_count": len(adoption_records),
        # TASK-099：交接演练（至少一条 record 四动作齐全才算 completed）
        "handover_records": handover_records,
        "handover_count": len(handover_records),
        "handover_completed": handover_completed,
        "handover_required_actions": required,
    }


# ================================================================ 路径 / Engagement 解析


def event_log_path(data_dir: Path, engagement_id: str) -> Path:
    """事件账路径：<data_dir>/fde/engagements/<eid>/events.jsonl。

    复用 ``fde_store.engagement_dir`` 的安全 id 规则；非法 id 抛 ValueError。
    """
    return fde_store.engagement_dir(data_dir, engagement_id) / "events.jsonl"


def _resolve_engagement(data_dir: Path, engagement_id: Any,
                        exc_cls: type[EventLogError] = EventLogError) -> tuple[str, Path]:
    """校验 Engagement 存在且合法；返回 (干净 id, 目录)。不建任何目录/文件。"""
    try:
        directory = fde_store.engagement_dir(data_dir, engagement_id)
    except ValueError:
        raise exc_cls("not_found", "engagement 不存在或 engagement_id 非法") from None
    clean = directory.name
    try:
        fde_store.load_engagement(data_dir, clean)
    except (ValueError, TypeError, OSError):
        raise exc_cls("not_found", "engagement 不存在或数据非法") from None
    return clean, directory


# ================================================================ 读账本（调用方需持锁）


def _parse_and_validate_raw(raw: bytes, engagement_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not raw:
        raise EventLogError("corrupt_log", "事件账为空文件（可能被截断）")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise EventLogError("corrupt_log", "事件账不是合法 UTF-8") from None
    if not text.endswith("\n"):
        raise EventLogError("corrupt_log", "事件账末行未换行（可能被截断）")
    lines = text[:-1].split("\n")
    records: list[dict[str, Any]] = []
    for index, line in enumerate(lines, start=1):
        if line == "":
            raise EventLogError("corrupt_log", f"第 {index} 行为空行")
        parsed = _parse_json_line(line, index)
        if not isinstance(parsed, dict):
            raise EventLogError("corrupt_log", f"第 {index} 行不是 JSON 对象")
        records.append(parsed)
    state = _validate_events(engagement_id, records)
    return records, state


def _cache_put(cache_key: str, raw_sha: str, state: dict[str, Any]) -> None:
    with _FILE_EVENT_CACHE_LOCK:
        if len(_FILE_EVENT_CACHE) >= _FILE_EVENT_CACHE_MAX and cache_key not in _FILE_EVENT_CACHE:
            _FILE_EVENT_CACHE.clear()
        _FILE_EVENT_CACHE[cache_key] = (raw_sha, _clone_state(state))


def _cache_get(cache_key: str, raw_sha: str, *, clone: bool = True) -> dict[str, Any] | None:
    if event_verify_mode() == "strict":
        return None
    with _FILE_EVENT_CACHE_LOCK:
        hit = _FILE_EVENT_CACHE.get(cache_key)
        if hit is not None and hit[0] == raw_sha:
            return _clone_state(hit[1]) if clone else hit[1]
    return None


def _read_raw_for_log(path: Path) -> bytes | None:
    if not path.exists():
        return None
    if not path.is_file():
        raise EventLogError("corrupt_log", "events.jsonl 不是普通文件")
    try:
        raw = path.read_bytes()
    except OSError:
        raise EventLogError("io_error", "读取事件账失败") from None
    if not raw:
        raise EventLogError("corrupt_log", "事件账为空文件（可能被截断）")
    return raw


def _read_state_unlocked(directory: Path, engagement_id: str, *, for_read_only: bool = False) -> tuple[bytes, Any, dict[str, Any]]:
    """读取事件账状态（优先 OpenSSL 全文件 SHA-256 锚定 O(1) 检查点；任意 1 字节篡改立刻回落全链重验）。"""
    path = directory / "events.jsonl"
    raw = _read_raw_for_log(path)
    if raw is None:
        return b"", hashlib.sha256(), _new_state(engagement_id)
    h = hashlib.sha256(raw)
    raw_sha = h.hexdigest()
    cache_key = os.path.normcase(os.path.abspath(path))
    cached = _cache_get(cache_key, raw_sha, clone=not for_read_only)
    if cached is not None:
        return raw, h, cached
    _records, state = _parse_and_validate_raw(raw, engagement_id)
    _cache_put(cache_key, raw_sha, state)
    return raw, h, (state if for_read_only else _clone_state(state))


def _read_log_unlocked(directory: Path, engagement_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """读取并完整校验事件账；文件缺失视为合法空账。损坏一律抛 EventLogError。"""
    path = directory / "events.jsonl"
    raw = _read_raw_for_log(path)
    if raw is None:
        return [], _new_state(engagement_id)
    raw_sha = hashlib.sha256(raw).hexdigest()
    cache_key = os.path.normcase(os.path.abspath(path))
    cached = _cache_get(cache_key, raw_sha)
    if cached is not None:
        # 整文件 SHA-256 逐比特命中已验检查点：跳过 O(E) 规范序列化重算，仍返回完整记录副本
        lines = raw[:-1].decode("utf-8").split("\n")
        records = [json.loads(line) for line in lines]
        return records, cached
    records, state = _parse_and_validate_raw(raw, engagement_id)
    _cache_put(cache_key, raw_sha, state)
    return records, state


# ================================================================ 公共 API


def _ha_repo(data_dir: Path) -> Any:
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def build_validated_event_record(
    existing: list[dict[str, Any]],
    engagement_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    actor: str = "fde@local",
    occurred_at: str | None = None,
    prevalidated_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在内存已加载的完整事件链基础上做语义校验并构造下一条哈希链记录（供单事务原子写入复用）。"""
    clean = fde_store.validate_safe_id(engagement_id, "engagement_id")
    if not isinstance(actor, str) or not actor.strip():
        raise EventError("invalid_actor", "actor 必须是非空字符串")
    if occurred_at is None:
        occurred_value = datetime.now(timezone.utc).isoformat()
    else:
        if not _is_iso_timestamp(occurred_at):
            raise EventError("invalid_occurred_at", "occurred_at 必须是可解析的 ISO 时间字符串")
        occurred_value = occurred_at
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise EventError("unknown_event_type", "未知事件类型")
    if not isinstance(payload, dict):
        raise EventError("invalid_payload", "payload 必须是 JSON 对象")

    state = prevalidated_state if prevalidated_state is not None else _validate_events(clean, existing)
    if prevalidated_state is not None and not existing and int(state.get("last_sequence") or 0) > 0:
        sequence = int(state["last_sequence"]) + 1
        prev_hash = str(state["last_hash"])
    else:
        sequence = len(existing) + 1
        prev_hash = existing[-1]["hash"] if existing else ZERO_HASH
    normalized = _apply_event(state, event_type, payload, sequence=sequence, occurred_at=occurred_value)
    body: dict[str, Any] = {
        "sequence": sequence,
        "event_id": "evt_" + uuid.uuid4().hex,
        "engagement_id": clean,
        "event_type": event_type,
        "actor": actor,
        "occurred_at": occurred_value,
        "payload": normalized,
        "prev_hash": prev_hash,
    }
    try:
        record_hash = _event_hash(body)
        rec = dict(body)
        rec["hash"] = record_hash
        _canonical_json(rec)
    except (TypeError, ValueError):
        raise EventError("invalid_payload", "事件记录无法序列化") from None
    state["last_sequence"] = sequence
    state["last_hash"] = record_hash
    return rec


def append_event(
    data_dir: Path,
    engagement_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    actor: str = "fde@local",
    occurred_at: str | None = None,
) -> dict[str, Any]:
    """追加一条事件：锁内 读校验（或全文件 SHA-256 锚定 O(1) 检查点）→ 语义校验 → 计算哈希 → 只 append 新行。

    - Engagement 不存在/非法 → EventError("not_found")，不建目录/文件；
    - 现有账本损坏（含第 0 行任意 1 字节篡改）→ EventLogError（拒绝写入，不覆盖/不修复）；
    - 事件非法（未知类型 / payload 非法 / 阶段乱序 / 重复证据 / 决策阻断等）→ EventError，不写。
    返回新写入的事件 dict。
    """
    clean, directory = _resolve_engagement(data_dir, engagement_id, EventError)

    def _build_next(existing: list[dict[str, Any]], pre_state: dict[str, Any] | None = None) -> dict[str, Any]:
        return build_validated_event_record(
            existing,
            clean,
            event_type,
            payload,
            actor=actor,
            occurred_at=occurred_at,
            prevalidated_state=pre_state,
        )

    repo = _ha_repo(data_dir)
    if repo is not None:
        return repo.append_validated_event(clean, _build_next)

    path = directory / "events.jsonl"
    with _ledger_lock(directory / "events.lock"):
        _raw, hasher, pre_state = _read_state_unlocked(directory, clean)  # 损坏 → EventLogError，拒绝写入
        record = build_validated_event_record(
            [],
            clean,
            event_type,
            payload,
            actor=actor,
            occurred_at=occurred_at,
            prevalidated_state=pre_state,
        )
        out_line = _canonical_json(record) + "\n"
        out_bytes = out_line.encode("utf-8")
        try:
            with open(path, "ab") as handle:
                handle.write(out_bytes)
                handle.flush()
                if not fde_fs_lock._should_skip_test_fsync():
                    os.fsync(handle.fileno())
        except OSError:
            raise EventLogError("io_error", "写入事件账失败") from None
        hasher.update(out_bytes)
        cache_key = os.path.normcase(os.path.abspath(path))
        _cache_put(cache_key, hasher.hexdigest(), pre_state)
        return record


def load_events(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    """加载并完整校验事件账；文件缺失 → []；任何损坏/篡改 → EventLogError。"""
    clean, directory = _resolve_engagement(data_dir, engagement_id)
    repo = _ha_repo(data_dir)
    if repo is not None:
        records = repo.load_event_chain(clean)
        _validate_events(clean, records)
        return records
    with _ledger_lock(directory / "events.lock"):
        records, _state = _read_log_unlocked(directory, clean)
        return records


def verify_events(events: Any, engagement_id: str | None = None) -> bool:
    """对事件列表做完整校验（结构/哈希链/序号/语义）；合法返回 True，否则 False。"""
    try:
        if not isinstance(events, (list, tuple)):
            return False
        if engagement_id is None:
            if len(events) == 0:
                return True
            first = events[0]
            if not isinstance(first, dict) or not isinstance(first.get("engagement_id"), str):
                return False
            engagement_id = first["engagement_id"]
        _validate_events(engagement_id, events)
        return True
    except (EventLogError, TypeError, ValueError):
        return False


def project_events(engagement_id: str, events: Any) -> dict[str, Any]:
    """纯函数投影：校验事件顺序/类型/payload（不信任外部 list），输出阶段/客户步/证据/决策/签认/采用/交接。

    初始：internal_phase=phase0、customer_step=requirements；不修改入参、不读写盘。
    """
    if not isinstance(engagement_id, str) or not engagement_id.strip():
        raise EventError("invalid_engagement_id", "engagement_id 必须是非空字符串")
    clean = engagement_id.strip()
    state = _validate_events(clean, events)
    return _projection_from_state(state)


def project_engagement(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """= load_events + project_events（只读投影，不修改日志文件；全文件 SHA-256 锚定 O(1) 检查点）。"""
    clean, directory = _resolve_engagement(data_dir, engagement_id)
    repo = _ha_repo(data_dir)
    if repo is not None:
        records = repo.load_event_chain(clean)
        return project_events(clean, records)
    with _ledger_lock(directory / "events.lock"):
        _raw, _hasher, state = _read_state_unlocked(directory, clean, for_read_only=True)
    return _projection_from_state(state)
