"""Portal 签认 → FDE 事件账桥接 + 生命周期双投影安全选源（TASK-118）。

范围（只做 AC / Go-Live 签认的新写入；不补录存量、不迁移旧数据）：
1. ``record_approval_signoff(data_dir, rec)``：把 Portal 新写入的 ApprovalRecord 追加为一条
   ``signoff.recorded`` 事件（只经 ``events.append_event``，不改事件内核 schema/hash/错误语义）。
   - 映射：scope=ac→target=ac_id；scope=go_live→target=rec.step（business/risk）；
   - ``evidence_ref = "portal-approval:<approval_id>"`` 作为幂等/追溯键；
   - 写前只读扫描同一 evidence_ref：已存在且内容一致 → 视为已同步（不追加）；
     已存在但内容不一致 → 抛 ``PortalEventError("event_log_error")``（不静默覆盖）；
   - 任何事件账错误（损坏 / IO / EventError）统一转成 ``PortalEventError("event_log_error")``，
     消息不含路径 / 正文 / token；调用方（approvals）负责回滚新 ApprovalRecord 并转成 ApprovalError。
2. ``select_lifecycle(data_dir, engagement_id, legacy_stage)``：纯读双投影选源 helper。
   - 无 events.jsonl → legacy（status=no_event_log），**不调用 load_events**（不建 events.lock）；
   - 有 events.jsonl 但 0 事件 → legacy（status=empty）；
   - 损坏/校验失败 → legacy 兜底（status=corrupt，shadow.error=安全错误码），不抛穿客户视图；
   - 合法非空 → 比较事件投影阶段与 legacy 阶段：一致选 event_log（event_log_selected），
     不一致选 legacy（mismatch，shadow.event_log 仍保留供内部对照）；
   - 只比较 lifecycle 阶段，不比较证据/其它投影字段；不写任何文件。

未接入范围：CR 决定 / 证据 / 交接 / phase 推进 / 旧 histories 均不写事件账（保留 legacy 兜底/后续单）。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

from . import events as fde_events
from .lifecycle import (
    SOURCE_EVENT_LOG,
    SOURCE_LEGACY_MAPPING,
    lifecycle_for,
    lifecycle_for_phase,
)

__all__ = [
    "PortalEventError",
    "EVENT_ACTOR",
    "approval_event_payload",
    "record_approval_signoff",
    "select_lifecycle",
    "clear_lifecycle_cache",
]

# v0.2-c：按 (norm_abs_path, mtime_ns, size) 缓存已校验合法事件账的 event_phase，
# 消除 list_engagements/detail 重复全量重算 SHA-256 链的 O(N) 开销；
# 只缓存合法非空账本，任何写入改变 mtime_ns 或 size 立即穿透重验，纯内存零落盘。
_LIFECYCLE_CACHE_LOCK = threading.Lock()
_LIFECYCLE_CACHE: dict[str, tuple[int, int, str]] = {}
_HA_LIFECYCLE_CACHE: dict[str, tuple[str, str]] = {}
_LIFECYCLE_CACHE_MAX = 256


def clear_lifecycle_cache() -> None:
    """清空进程内事件账生命周期投影缓存（纯内存，供测试或手动刷新使用）。"""
    with _LIFECYCLE_CACHE_LOCK:
        _LIFECYCLE_CACHE.clear()
        _HA_LIFECYCLE_CACHE.clear()

#: Portal 写入事件的 actor 固定值
EVENT_ACTOR = "portal"
#: evidence_ref 前缀（幂等/追溯键）
EVIDENCE_REF_PREFIX = "portal-approval:"


class PortalEventError(Exception):
    """桥接/选源统一异常；``code`` 机器可读，message 不含路径/正文/token/OTP。"""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        super().__init__(message or self.code)


# ================================================================ 事件桥接


def _approval_field(rec: Any, name: str) -> Any:
    """同时支持 ApprovalRecord dataclass 与同形 dict（测试/外部调用方便）。"""
    if isinstance(rec, dict):
        return rec.get(name)
    return getattr(rec, name)


def approval_event_payload(rec: Any) -> dict[str, Any]:
    """ApprovalRecord → signoff.recorded payload（字段严格，不写 raw token/OTP/密码）。"""
    kind = _approval_field(rec, "kind")
    if kind == "ac":
        scope = "ac"
        target = _approval_field(rec, "subject_id")
    elif kind == "go_live":
        scope = "go_live"
        target = _approval_field(rec, "step")
    else:
        raise PortalEventError("event_log_error", "未知的审批类型，无法写入事件账")
    approval_id = _approval_field(rec, "approval_id")
    decision = _approval_field(rec, "decision")
    email = _approval_field(rec, "email")
    comment = _approval_field(rec, "comment")
    if not isinstance(target, str) or not target.strip():
        raise PortalEventError("event_log_error", "签认目标非法")
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise PortalEventError("event_log_error", "签认 id 非法")
    if decision not in ("approved", "rejected"):
        raise PortalEventError("event_log_error", "签认结论非法")
    if not isinstance(email, str) or not email.strip():
        raise PortalEventError("event_log_error", "签认人非法")
    payload: dict[str, Any] = {
        "scope": scope,
        "target": target,
        "decision": decision,
        "actor_email": email,
        "comment": comment if isinstance(comment, str) else str(comment or ""),
        "evidence_ref": f"{EVIDENCE_REF_PREFIX}{approval_id}",
    }
    sig_meaning = str(_approval_field(rec, "signature_meaning") or "").strip() if (
        isinstance(rec, dict) or hasattr(rec, "signature_meaning")
    ) else ""
    signer_name = str(_approval_field(rec, "signer_display_name") or "").strip() if (
        isinstance(rec, dict) or hasattr(rec, "signer_display_name")
    ) else ""
    if sig_meaning:
        payload["signature_meaning"] = sig_meaning
    if signer_name:
        payload["signer_display_name"] = signer_name
    return payload


def _find_synced(records: list[dict[str, Any]], evidence_ref: str) -> dict[str, Any] | None:
    """在已校验事件列表中查找同一 evidence_ref 的 signoff.recorded。"""
    for record in records:
        if record.get("event_type") != "signoff.recorded":
            continue
        payload = record.get("payload")
        if isinstance(payload, dict) and payload.get("evidence_ref") == evidence_ref:
            return record
    return None


def record_approval_signoff(data_dir: Path, rec: Any) -> dict[str, Any] | None:
    """把一条新 ApprovalRecord 同步进事件账；已存在同一签认 → 返回 None（幂等，不追加）。

    - 先 ``load_events`` 只读校验并扫描（损坏 → event_log_error，不写）；
    - 已存在且内容一致 → None；内容不同 → event_log_error（ApprovalRecord append-only，不应出现）；
    - 不存在 → ``append_event(..., actor="portal", occurred_at=rec.created_at)`` 返回新事件。
    只在调用方确认“新写入记录”时调用；绝不扫描旧 ApprovalRecord 做补录。
    """
    payload = approval_event_payload(rec)
    engagement_id = _approval_field(rec, "engagement_id")
    occurred_at = _approval_field(rec, "created_at")
    evidence_ref = payload["evidence_ref"]
    try:
        existing = fde_events.load_events(Path(data_dir), engagement_id)
    except (fde_events.EventLogError, OSError, ValueError, TypeError):
        raise PortalEventError("event_log_error", "事件账不可用，签认未写入") from None
    found = _find_synced(existing, evidence_ref)
    if found is not None:
        if found.get("payload") == payload:
            return None
        raise PortalEventError("event_log_error", "事件账中同一签认内容不一致")
    try:
        return fde_events.append_event(
            Path(data_dir), engagement_id, "signoff.recorded", payload,
            actor=EVENT_ACTOR, occurred_at=occurred_at,
        )
    except (fde_events.EventLogError, OSError, ValueError, TypeError):
        raise PortalEventError("event_log_error", "事件账写入失败，签认未生效") from None


# ================================================================ 双投影安全选源


def _phase_key(lifecycle: dict[str, Any]) -> str:
    phase = lifecycle.get("internal_phase")
    return str(phase.get("key") or "") if isinstance(phase, dict) else ""


def select_lifecycle(data_dir: Path, engagement_id: Any, legacy_stage: Any) -> dict[str, Any]:
    """纯读双投影选源：返回 ``{"selected", "source", "shadow"}``（只读，不写任何文件）。

    shadow 字段固定：legacy / event_log / event_log_present / status / phase_match /
    event_phase / legacy_phase / error。
    status：event_log_selected | mismatch | corrupt | empty | no_event_log | legacy_fallback。
    """
    stage = legacy_stage if isinstance(legacy_stage, str) else None
    legacy = lifecycle_for(stage)
    legacy_phase = _phase_key(legacy)
    shadow: dict[str, Any] = {
        "legacy": legacy,
        "event_log": None,
        "event_log_present": False,
        "status": "no_event_log",
        "phase_match": False,
        "event_phase": "",
        "legacy_phase": legacy_phase,
        "error": "",
    }

    def _fallback(status: str, error: str = "") -> dict[str, Any]:
        shadow["status"] = status
        shadow["error"] = error
        return {"selected": legacy, "source": legacy["source"], "shadow": shadow}

    if not isinstance(engagement_id, str) or not engagement_id.strip():
        return _fallback("legacy_fallback", "invalid_engagement_id")
    from . import repository as fde_repo

    ha_repo = fde_repo.active_ha_repository(Path(data_dir))
    if ha_repo is not None:
        clean_eid = engagement_id.strip()
        try:
            if ha_repo.get_document("engagement", clean_eid) is None:
                return _fallback("corrupt", "not_found")
            records = ha_repo.load_event_chain(clean_eid)
        except fde_events.EventLogError as exc:
            return _fallback("corrupt", str(getattr(exc, "code", "") or "event_log_error"))
        except (OSError, ValueError, TypeError):
            return _fallback("corrupt", "event_log_error")
        if not records:
            return _fallback("no_event_log")
        shadow["event_log_present"] = True
        # 锚定整链内容摘要（OpenSSL SHA-256）：既消除双重 _validate_events，又保证任意单字节 SQL 篡改立刻穿透重验
        try:
            chain_fp = hashlib.sha256(
                json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError):
            chain_fp = ""
        ha_cache_key = f"{id(ha_repo)}:{clean_eid}"
        event_phase = ""
        if chain_fp:
            with _LIFECYCLE_CACHE_LOCK:
                hit = _HA_LIFECYCLE_CACHE.get(ha_cache_key)
                if hit is not None and hit[0] == chain_fp:
                    event_phase = hit[1]
        if not event_phase:
            try:
                projection = fde_events.project_events(clean_eid, records)
            except fde_events.EventLogError as exc:
                return _fallback("corrupt", str(getattr(exc, "code", "") or "event_log_error"))
            except (OSError, ValueError, TypeError):
                return _fallback("corrupt", "event_log_error")
            event_phase = _phase_key(projection)
            if not event_phase:
                return _fallback("corrupt", "invalid_projection")
            if chain_fp:
                with _LIFECYCLE_CACHE_LOCK:
                    if len(_HA_LIFECYCLE_CACHE) >= _LIFECYCLE_CACHE_MAX:
                        _HA_LIFECYCLE_CACHE.clear()
                    _HA_LIFECYCLE_CACHE[ha_cache_key] = (chain_fp, event_phase)
        event_lifecycle = lifecycle_for_phase(event_phase, source=SOURCE_EVENT_LOG)
        shadow["event_log"] = event_lifecycle
        shadow["event_phase"] = event_phase
        shadow["phase_match"] = event_phase == legacy_phase
        if shadow["phase_match"]:
            shadow["status"] = "event_log_selected"
            return {"selected": event_lifecycle, "source": SOURCE_EVENT_LOG, "shadow": shadow}
        shadow["status"] = "mismatch"
        return {"selected": legacy, "source": SOURCE_LEGACY_MAPPING, "shadow": shadow}

    try:
        log_path = fde_events.event_log_path(Path(data_dir), engagement_id)
    except (ValueError, TypeError):
        return _fallback("legacy_fallback", "invalid_engagement_id")
    if not log_path.exists():
        return _fallback("no_event_log")

    shadow["event_log_present"] = True
    try:
        if not log_path.is_file():
            return _fallback("corrupt", "event_log_error")
        st = log_path.stat()
        if st.st_size == 0:
            # 0 字节文件：按契约视为“存在但空账”，不选 event_log，不改写文件
            return _fallback("empty")
        cache_key = os.path.normcase(os.path.abspath(log_path))
        file_mtime_ns = st.st_mtime_ns
        file_size = st.st_size
    except OSError:
        return _fallback("corrupt", "event_log_error")

    event_phase = ""
    with _LIFECYCLE_CACHE_LOCK:
        cached = _LIFECYCLE_CACHE.get(cache_key)
        if cached is not None and cached[0] == file_mtime_ns and cached[1] == file_size:
            event_phase = cached[2]

    if not event_phase:
        try:
            records = fde_events.load_events(Path(data_dir), engagement_id)
        except fde_events.EventLogError as exc:
            return _fallback("corrupt", str(getattr(exc, "code", "") or "event_log_error"))
        except (OSError, ValueError, TypeError):
            return _fallback("corrupt", "event_log_error")
        if not records:
            return _fallback("empty")
        try:
            projection = fde_events.project_events(engagement_id.strip(), records)
        except fde_events.EventLogError as exc:
            return _fallback("corrupt", str(getattr(exc, "code", "") or "event_log_error"))
        except (OSError, ValueError, TypeError):
            return _fallback("corrupt", "event_log_error")

        event_phase = _phase_key(projection)
        if not event_phase:
            return _fallback("corrupt", "invalid_projection")
        with _LIFECYCLE_CACHE_LOCK:
            if len(_LIFECYCLE_CACHE) >= _LIFECYCLE_CACHE_MAX:
                _LIFECYCLE_CACHE.clear()
            _LIFECYCLE_CACHE[cache_key] = (file_mtime_ns, file_size, event_phase)
    event_lifecycle = lifecycle_for_phase(event_phase, source=SOURCE_EVENT_LOG)
    shadow["event_log"] = event_lifecycle
    shadow["event_phase"] = event_phase
    shadow["phase_match"] = event_phase == legacy_phase
    if shadow["phase_match"]:
        shadow["status"] = "event_log_selected"
        return {"selected": event_lifecycle, "source": SOURCE_EVENT_LOG, "shadow": shadow}
    shadow["status"] = "mismatch"
    return {"selected": legacy, "source": SOURCE_LEGACY_MAPPING, "shadow": shadow}
