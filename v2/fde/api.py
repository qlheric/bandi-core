"""Read-only FDE API projections for the v0.1 workspace.

TASK-073：客户 AC 批准 + Go-Live 双签的唯一权威 = Portal 审批记录（锚定当前已发布快照），
由 v2.portal.readiness.client_readiness 只读派生。列表 / 详情都带 ``readiness``；
``packet_status`` 与 ``next_action`` 只消费 readiness，raw ``GoLivePacket.status == "signed"``
（FDE 手工签）不再冒充客户已签。本模块只读，不回写 packet / 不发布 / 不改审批。

TASK-089：列表 / 详情新增派生字段 ``lifecycle``（D-043 客户四步 / 内部五段投影），
唯一映射源是 v2.fde.lifecycle.lifecycle_for；仅投影旧 stage，不改存储 / 校验。

TASK-094：``lifecycle`` 改为经 ``_engagement_lifecycle`` 派生：该 Engagement 存在非空合法
事件账（v2.fde.events.load_events）时，用事件账投影的内部段（``lifecycle_for_phase``，
``source="event_log"``）；无事件账（events.jsonl 不存在）时回退旧 stage 映射
（``lifecycle_for``，``source="legacy_stage_mapping"``，旧行为零变化）。事件账损坏 /
校验失败时 ``EventLogError`` 原样上抛（fail-closed，不静默回退 legacy）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from v2.portal.readiness import client_readiness

from . import events as fde_events
from . import store
from .lifecycle import SOURCE_EVENT_LOG, lifecycle_for, lifecycle_for_phase


def _engagement_root(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "engagements"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _engagement_lifecycle(
    data_dir: Path,
    engagement: dict[str, Any],
    engagement_id: str | None = None,
) -> dict[str, Any]:
    """TASK-094：按事件账是否存在非空合法事件，派生该 Engagement 的 lifecycle 投影。

    - 无 events.jsonl（文件不存在）→ 旧 stage 映射 ``lifecycle_for(stage)``
      （source=legacy_stage_mapping，旧行为不变；且不调用 load_events，避免读路径创建 events.lock）；
    - events.jsonl 存在 → ``load_events`` 完整校验并读取：
      为空/损坏/校验失败（含 0 字节文件）→ ``EventLogError`` 原样上抛，不静默回退 legacy；
    - 非空合法事件账 → ``project_events`` 得内部段 key → ``lifecycle_for_phase(key,
      source="event_log")``；旧 ``engagement.stage`` 字段不自动改。
    """
    eid = engagement_id or engagement.get("engagement_id")
    if not isinstance(eid, str) or not eid.strip():
        return lifecycle_for(engagement.get("stage"))
    log_path = fde_events.event_log_path(Path(data_dir), eid)
    if not log_path.exists():
        return lifecycle_for(engagement.get("stage"))
    records = fde_events.load_events(Path(data_dir), eid)
    if not records:
        return lifecycle_for(engagement.get("stage"))
    proj = fde_events.project_events(eid, records)
    return lifecycle_for_phase(proj["internal_phase"]["key"], source=SOURCE_EVENT_LOG)


def _latest_ard(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    root = store.engagement_dir(data_dir, engagement_id)
    candidates: list[tuple[int, Path]] = []
    for path in root.glob("ard-v*.json"):
        try:
            version = int(path.stem.split("-v", 1)[1])
        except (IndexError, ValueError):
            continue
        candidates.append((version, path))
    if not candidates:
        return None
    _version, path = max(candidates, key=lambda item: item[0])
    return _read_json(path)


def _evidence(data_dir: Path, engagement_id: str) -> list[dict[str, Any]]:
    root = store.engagement_dir(data_dir, engagement_id) / "evidence"
    items: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        payload = _read_json(path)
        if payload:
            items.append(payload)
    return items


def _packet(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    return _read_json(store.engagement_dir(data_dir, engagement_id) / "go-live-packet.json")


def _packet_status(packet: dict[str, Any] | None, readiness: dict[str, Any]) -> str:
    """派生有效 packet 状态（TASK-073）：
    无 packet → missing；客户双签完成（readiness.ready）→ signed；
    raw signed 但客户未双签 → 降级 ready（手工签不冒充已签）；其余 raw 状态照旧。"""
    if packet is None:
        return "missing"
    if readiness.get("ready"):
        return "signed"
    raw = str(packet.get("status") or "missing")
    return "ready" if raw == "signed" else raw


def _next_action(
    *,
    ard: dict[str, Any] | None,
    packet: dict[str, Any] | None,
    covered: int,
    total: int,
    readiness: dict[str, Any],
) -> str:
    """下一步动作；进入运营只看 readiness（Portal 双签），绝不看 raw packet.status。"""
    if ard is None:
        return "补 ARD 与 AC"
    if str(ard.get("status") or "") != "locked":
        return "锁定 AC/DoD"
    if total and covered < total:
        return f"补证据（{covered}/{total} AC）"
    if packet is None:
        return "生成 GoLivePacket"
    if not readiness.get("published"):
        return "发布客户版本"
    if not readiness.get("ac_ready") or readiness.get("go_live_state") != "approved":
        return "等待客户验收签字"
    if readiness.get("emergency_overdue"):
        return "补紧急变更复盘（逾期）"
    if readiness.get("ready"):
        return "进入运营复查"
    return "等待客户验收签字"   # 兜底：理论不可达（ready ⇔ ac_ready ∧ approved）


def list_engagements(data_dir: Path) -> list[dict[str, Any]]:
    root = _engagement_root(data_dir)
    items: list[dict[str, Any]] = []
    if not root.is_dir():
        return items
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        if not folder.is_dir():
            continue
        engagement = _read_json(folder / "engagement.json")
        if not engagement:
            continue
        engagement_id = str(engagement.get("engagement_id") or folder.name)
        ard = _latest_ard(data_dir, engagement_id)
        evidence = _evidence(data_dir, engagement_id)
        packet = _packet(data_dir, engagement_id)
        readiness = client_readiness(data_dir, engagement_id)
        acs = list((ard or {}).get("acceptance") or [])
        valid_ac: set[str] = set()
        for item in evidence:
            if item.get("invalidated_by"):
                continue
            valid_ac.update(str(ac) for ac in (item.get("ac_ids") or []))
        covered = sum(1 for ac in acs if str(ac.get("ac_id") or "") in valid_ac)
        items.append(
            {
                **engagement,
                "latest_ard_version": int(ard.get("version") or 0) if ard else 0,
                "ac_total": len(acs),
                "ac_covered": covered,
                "packet_status": _packet_status(packet, readiness),
                "next_action": _next_action(
                    ard=ard, packet=packet, covered=covered, total=len(acs), readiness=readiness,
                ),
                "readiness": readiness,
                # TASK-089/TASK-094：D-043 生命周期投影（派生字段，不改 raw engagement 字段）；
                # 存在非空合法事件账时用 event_log 投影，否则回退 legacy stage 映射
                "lifecycle": _engagement_lifecycle(data_dir, engagement, engagement_id),
            }
        )
    return items


def engagement_detail(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    root = store.engagement_dir(data_dir, engagement_id)
    engagement = _read_json(root / "engagement.json")
    if not engagement:
        raise KeyError(engagement_id)
    ard = _latest_ard(data_dir, engagement_id)
    evidence = _evidence(data_dir, engagement_id)
    packet = _packet(data_dir, engagement_id)
    valid_ac: dict[str, list[str]] = {}
    for item in evidence:
        if item.get("invalidated_by"):
            continue
        for ac in item.get("ac_ids") or []:
            valid_ac.setdefault(str(ac), []).append(str(item.get("evidence_id") or ""))
    ac_status = []
    for ac in (ard or {}).get("acceptance") or []:
        ac_id = str(ac.get("ac_id") or "")
        ac_status.append({**ac, "evidence_ids": valid_ac.get(ac_id, []), "covered": bool(valid_ac.get(ac_id))})
    return {
        "engagement": engagement,
        "ard": ard,
        "acceptance": ac_status,
        "evidence": evidence,
        # raw packet 仅是 FDE 准备材料；客户签认结论只在 readiness（TASK-073）
        "packet": packet,
        "readiness": client_readiness(data_dir, engagement_id),
        # TASK-089/TASK-094：顶层派生投影；内部 engagement raw dict 键集合不动
        "lifecycle": _engagement_lifecycle(data_dir, engagement, engagement_id),
    }
