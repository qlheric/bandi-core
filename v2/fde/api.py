"""Read-only FDE API projections for the v0.1 workspace.

TASK-073：客户 AC 批准 + Go-Live 双签的唯一权威 = Portal 审批记录（锚定当前已发布快照），
由 v2.portal.readiness.client_readiness 只读派生。列表 / 详情都带 ``readiness``；
``packet_status`` 与 ``next_action`` 只消费 readiness，raw ``GoLivePacket.status == "signed"``
（FDE 手工签）不再冒充客户已签。本模块只读，不回写 packet / 不发布 / 不改审批。

TASK-089：列表 / 详情新增派生字段 ``lifecycle``（D-043 客户四步 / 内部五段投影），
唯一映射源是 v2.fde.lifecycle.lifecycle_for；仅投影旧 stage，不改存储 / 校验。

TASK-094 / TASK-118：``lifecycle`` 经 ``v2.fde.portal_events.select_lifecycle`` 双投影安全选源：
无事件账 / 空账 / 损坏 / 事件阶段与 legacy 阶段不一致 → 回退旧 stage 映射
（``source="legacy_stage_mapping"``）；仅当事件账合法非空且阶段一致时才选 event_log。
详情顶层固定附 ``lifecycle_shadow``（legacy / event_log / status / phase_match / error），
损坏不再 500，但 shadow 显式暴露 corrupt，不静默掩盖。

TASK-102：列表每项 / 详情顶层新增派生字段 ``gates`` —— Discovery Brief、岗位能力矩阵、
交接恢复演练三份**门禁文件的只读摘要**（最新版本 + evaluate 结果 + 计数/ID 列表）：
- 无对应文件/没有任何版本 → 该块为 ``None``（旧 API 行为与 next_action 不变）；
- 有版本 → 读最新版本并跑对应 ``evaluate_*``，``status`` 为 ready / blocked；
- 文件损坏 / 形状非法（内核各 DomainError）→ fail-closed 的 corrupt 摘要，不抛穿列表/详情；
- ``next_action`` 先看 Discovery 门禁、在旧 readiness 分支之后再看能力/交接门禁。
本模块仍只读：gates 派生不写任何文件（不建目录、不建锁、不写事件账），不改内核校验/存储。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from v2.portal import snapshots as portal_snapshots
from v2.portal.readiness import client_ac_feedback, client_readiness

from . import ac_worker as fde_ac_worker
from . import plugin_mount as fde_plugin_mount
from . import capability_matrix, discovery, handover_drill
from . import change_quota_realism as fde_quota_realism
from . import context_ledger as fde_context_ledger
from . import data_opportunity as fde_data_opp
from . import eval_evidence as fde_eval_evidence
from . import evidence_fidelity as fde_fidelity
from . import events as fde_events
from . import external_receipts as fde_ext_receipts
from . import operate_patrol as fde_operate_patrol
from . import poc_shadow as fde_poc_shadow
from . import portal_events
from . import solution_manifest as fde_manifest
from . import store
from . import trace as fde_trace
from . import value_operate as fde_value_op
from . import vendor_governance as fde_vendor_gov
from . import writer as fde_writer
from .lifecycle import lifecycle_for
from .models import ac_content_digest


def _engagement_root(data_dir: Path) -> Path:
    return Path(data_dir) / "fde" / "engagements"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _engagement_lifecycle_selection(
    data_dir: Path,
    engagement: dict[str, Any],
    engagement_id: str | None = None,
) -> dict[str, Any]:
    """TASK-118：双投影安全选源（legacy stage 映射 vs 事件账投影）。

    - 无 events.jsonl → legacy（status=no_event_log，不建 events.lock）；
    - 0 字节 / 0 事件 → legacy（status=empty）；
    - 损坏/校验失败 → legacy 兜底（status=corrupt，shadow.error 为安全错误码），不再 500；
    - 合法非空且事件阶段与 legacy 阶段一致 → event_log；不一致 → legacy（status=mismatch）。
    返回 ``{"selected", "source", "shadow"}``；纯读，不写任何文件。
    """
    eid = engagement_id or engagement.get("engagement_id")
    stage = engagement.get("stage")
    return portal_events.select_lifecycle(Path(data_dir), eid, stage)


def _engagement_lifecycle(
    data_dir: Path,
    engagement: dict[str, Any],
    engagement_id: str | None = None,
) -> dict[str, Any]:
    """TASK-118：返回双投影安全选源后的 lifecycle（selected）。"""
    return _engagement_lifecycle_selection(data_dir, engagement, engagement_id)["selected"]


def _ha_repo(data_dir: Path) -> Any:
    from . import repository as fde_repo

    return fde_repo.active_ha_repository(Path(data_dir))


def _latest_ard(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    repo = _ha_repo(data_dir)
    if repo is not None:
        docs = repo.list_documents("ard", engagement_id=engagement_id)
        if not docs:
            return None
        best = max(docs, key=lambda kv: int(kv[1].get("version") or 0))
        return dict(best[1])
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
    repo = _ha_repo(data_dir)
    if repo is not None:
        return [dict(doc) for _k, doc in repo.list_documents("evidence", engagement_id=engagement_id)]
    root = store.engagement_dir(data_dir, engagement_id) / "evidence"
    items: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        payload = _read_json(path)
        if payload:
            items.append(payload)
    return items


def _packet(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    repo = _ha_repo(data_dir)
    if repo is not None:
        doc = repo.get_document("packet", engagement_id)
        return dict(doc) if doc is not None else None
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


# ---------------------------------------------------------------------------
# TASK-102：三份门禁文件的派生摘要（只读；不改内核校验/存储）
# ---------------------------------------------------------------------------


def _corrupt_gate() -> dict[str, Any]:
    """门禁文件损坏 / 形状非法的统一 fail-closed 摘要（三类共用）。

    **不含**内部文件名 / 路径 / 正文；``latest_version`` 置 None；``ready`` 恒 False，
    绝不把损坏文件当成 ready。每次返回新 dict，避免调用方互相污染。
    """
    return {
        "present": True,
        "latest_version": None,
        "status": "corrupt",
        "ready": False,
        "blocked_reasons": ["gate_file_corrupt"],
    }


def _discovery_gate(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """Discovery Brief 门禁摘要；无任何版本 → None（旧行为不变）。

    - 读取最新版本（``discovery.latest_brief``）并跑 ``evaluate_brief_gate``；
    - ``ready`` 映射自 ``ready_for_ard``；blocked_reasons / missing_required_roles /
      outcome_metrics_count 直接取自门禁报告（不含 Brief 正文）；
    - 最新版本文件损坏 / 形状非法（``DiscoveryError``）→ corrupt 摘要，不抛穿列表/详情；
    - 其它未预期异常不吞（继续上抛，保持代码 bug 可见）。
    """
    try:
        latest = discovery.latest_brief(data_dir, engagement_id)
        if latest is None:
            return None
        version, brief = latest
        report = discovery.evaluate_brief_gate(brief)
    except discovery.DiscoveryError:
        return _corrupt_gate()
    ready = bool(report["ready_for_ard"])
    return {
        "present": True,
        "latest_version": int(version),
        "status": "ready" if ready else "blocked",
        "ready": ready,
        "blocked_reasons": list(report["blocked_reasons"]),
        "missing_required_roles": list(report["missing_required_roles"]),
        "outcome_metrics_count": int(report["outcome_metrics_count"]),
    }


def _capability_gate(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """岗位能力矩阵门禁摘要；无任何版本 → None（旧行为不变）。

    映射同 ``_discovery_gate``：``ready`` ← ``evaluate_matrix()["ready"]``；
    附 role_count / capability_count / passed_count / roles_without_passing（不含矩阵正文）；
    损坏 / 形状非法（``CapabilityError``）→ corrupt 摘要。
    """
    try:
        latest = capability_matrix.latest_capability_matrix(data_dir, engagement_id)
        if latest is None:
            return None
        version, matrix = latest
        report = capability_matrix.evaluate_matrix(matrix)
    except capability_matrix.CapabilityError:
        return _corrupt_gate()
    ready = bool(report["ready"])
    return {
        "present": True,
        "latest_version": int(version),
        "status": "ready" if ready else "blocked",
        "ready": ready,
        "blocked_reasons": list(report["blocked_reasons"]),
        "role_count": int(report["role_count"]),
        "capability_count": int(report["capability_count"]),
        "passed_count": int(report["passed_count"]),
        "roles_without_passing": list(report["roles_without_passing"]),
    }


def _handover_gate(data_dir: Path, engagement_id: str) -> dict[str, Any] | None:
    """交接恢复演练门禁摘要；无任何版本 → None（旧行为不变）。

    映射同 ``_discovery_gate``：``ready`` ← ``ready_for_handover``；
    附 missing_actions / evidence_count（不含演练正文与证据内容）；
    损坏 / 形状非法（``HandoverError``）→ corrupt 摘要。
    """
    try:
        latest = handover_drill.latest_handover_drill(data_dir, engagement_id)
        if latest is None:
            return None
        version, drill = latest
        report = handover_drill.evaluate_handover_drill(drill)
    except handover_drill.HandoverError:
        return _corrupt_gate()
    ready = bool(report["ready_for_handover"])
    return {
        "present": True,
        "latest_version": int(version),
        "status": "ready" if ready else "blocked",
        "ready": ready,
        "blocked_reasons": list(report["blocked_reasons"]),
        "missing_actions": list(report["missing_actions"]),
        "evidence_count": int(report["evidence_count"]),
    }


def _derive_gates(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    """TASK-102：一个 Engagement 的 gates 摘要（固定三键，顺序固定）。

    只读派生：不创建目录 / 锁 / 事件账，不写任何文件；三类各自 fail-closed，
    互不影响（一处损坏不拖垮其它两块，也不拖垮列表/详情）。
    """
    return {
        "discovery": _discovery_gate(data_dir, engagement_id),
        "capability": _capability_gate(data_dir, engagement_id),
        "handover": _handover_gate(data_dir, engagement_id),
    }


def _is_evidence_stale_for_ac(ev: dict[str, Any], ac_id: str, current_ac_digests: dict[str, str]) -> bool:
    """v0.7 P0-5：当证据登记时锚定了 AC 内容摘要，且最新 ARD 改动了该条 AC 文本/验收方式时判为过时。"""
    raw_digests = ev.get("ac_digests")
    if not isinstance(raw_digests, dict) or not raw_digests:
        return False
    recorded = raw_digests.get(ac_id)
    current = current_ac_digests.get(ac_id)
    if not recorded or not current:
        return False
    return str(recorded) != str(current)


def _ard_revision_ahead_of_published(
    data_dir: Path,
    engagement_id: str,
    latest_ard: dict[str, Any] | None,
) -> bool:
    """v0.7 P0-5：检测最新 ARD 是否领先于已发布 Portal 快照（含更高版本号或 AC 内容变更）。"""
    if latest_ard is None:
        return False
    try:
        snap = portal_snapshots.published_snapshot(Path(data_dir), engagement_id)
    except (portal_snapshots.SnapshotError, ValueError, OSError):
        return False
    if snap is None:
        return False
    pub_ard = snap.payload.get("ard") if isinstance(snap.payload, dict) else None
    if not isinstance(pub_ard, dict):
        return True
    try:
        latest_ver = int(latest_ard.get("version") or 0)
        pub_ver = int(pub_ard.get("version") or 0)
    except (TypeError, ValueError):
        return True
    if latest_ver > pub_ver:
        return True
    pub_acs = {
        str(ac.get("ac_id") or ""): ac_content_digest(ac)
        for ac in (pub_ard.get("acceptance") or [])
        if isinstance(ac, dict)
    }
    latest_acs = {
        str(ac.get("ac_id") or ""): ac_content_digest(ac)
        for ac in (latest_ard.get("acceptance") or [])
        if isinstance(ac, dict)
    }
    return latest_acs != pub_acs


def _derive_delivery_gates(
    *,
    ard: dict[str, Any] | None,
    packet: dict[str, Any] | None,
    covered: int,
    total: int,
    readiness: dict[str, Any],
    gates: dict[str, Any],
    shadow_summary: dict[str, Any] | None,
    value_operate: dict[str, Any] | None,
    ard_revision_ahead_of_published: bool,
    vendor_gate: dict[str, Any] | None = None,
    external_receipts_summary: dict[str, Any] | None = None,
    plugin_mount_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """v0.7 P0-6 + v1.8.0：三段交付门禁真相（client_approved / release_ready / operate_ready）与可选独立 vendor_gate。"""
    client_approved = bool(readiness.get("client_approved"))
    release_blockers: list[str] = []
    if gates.get("discovery") and not gates["discovery"].get("ready"):
        release_blockers.append("discovery_gate_blocked")
    if ard is None:
        release_blockers.append("ard_missing")
    elif str(ard.get("status") or "") != "locked":
        release_blockers.append("ard_not_locked")
    if total > 0 and covered < total:
        release_blockers.append("ac_uncovered")
    if ard_revision_ahead_of_published:
        release_blockers.append("ard_revision_ahead_of_published")
    if packet is None:
        release_blockers.append("packet_missing")
    if not readiness.get("published"):
        release_blockers.append("release_unpublished")
    if int(readiness.get("ac_rejected") or 0) > 0:
        release_blockers.append("client_ac_rejected")
    if not client_approved:
        release_blockers.append("client_signoff_pending")
    if readiness.get("emergency_overdue"):
        release_blockers.append("emergency_post_review_overdue")
    if not bool((shadow_summary or {}).get("shadow_gate_ready")):
        release_blockers.append("shadow_gate_unmet")
    if gates.get("capability") and not gates["capability"].get("ready"):
        release_blockers.append("capability_gate_blocked")
    handover_gate = gates.get("handover")
    if not (handover_gate and handover_gate.get("ready")):
        release_blockers.append("handover_gate_unmet")

    # v1.8.0 P0-5：仅当显式开启 vendor_gate_required 或治理数据损坏时才追加 vendor_blockers，确保旧项目零回归
    vg = vendor_gate or {}
    vendor_gate_required = bool(vg.get("vendor_gate_required", False))
    vendor_admitted = bool(vg.get("vendor_admitted", False))
    vendor_blockers = list(vg.get("blockers") or [])
    if vendor_gate_required or vg.get("status") == "corrupt":
        for blk in vendor_blockers:
            if blk not in release_blockers:
                release_blockers.append(blk)

    # v2.2：插件挂载损坏、非生产 untrusted_dev 插件或存在 BLOCK 工具回执时阻断发布（旧项目零影响）
    pm = plugin_mount_summary or {}
    if pm.get("status") == "corrupt":
        release_blockers.append("plugin_mount_corrupt")
    elif pm.get("status") == "active" and pm.get("trust_tier") == "untrusted_dev":
        release_blockers.append("plugin_untrusted_dev_mounted")
    ext_sum = external_receipts_summary or {}
    if ext_sum.get("status") == "corrupt":
        if "external_receipts_corrupt" not in release_blockers:
            release_blockers.append("external_receipts_corrupt")
    elif int(ext_sum.get("tool_run_blocking_count") or 0) > 0:
        release_blockers.append("tool_run_receipt_blocked")

    release_ready = len(release_blockers) == 0
    operate_config_ready = bool(value_operate and value_operate.get("operate_readiness"))
    operate_blockers = list(release_blockers)
    if not operate_config_ready:
        operate_blockers.append("operate_config_incomplete")
    operate_ready = release_ready and operate_config_ready
    return {
        "client_approved": client_approved,
        "release_ready": release_ready,
        "release_blockers": release_blockers,
        "operate_ready": operate_ready,
        "operate_blockers": operate_blockers,
        "vendor_gate_required": vendor_gate_required,
        "vendor_admitted": vendor_admitted,
        "vendor_blockers": vendor_blockers,
    }


def _next_action(
    *,
    ard: dict[str, Any] | None,
    packet: dict[str, Any] | None,
    covered: int,
    total: int,
    readiness: dict[str, Any],
    gates: dict[str, Any] | None = None,
    ard_revision_ahead_of_published: bool = False,
    shadow_summary: dict[str, Any] | None = None,
    value_operate: dict[str, Any] | None = None,
) -> str:
    """下一步动作；进入运营只看 readiness（Portal 双签），绝不看 raw packet.status。

    TASK-102 门禁顺序（``gates=None`` / 空 dict 且无 shadow/scorecard 配置时行为与旧版完全一致）：
    1. 最前：Discovery 门禁非空且 ``not ready``（blocked / corrupt）→ ``补齐 Discovery 门禁``，
       优先于旧的 ARD / AC / 证据 / packet / 发布 / 双签分支；
    2. 中间：旧顺序原样（含 ARD 修订领先已发布快照时先提醒重新发布，emergency overdue 优先于能力/交接门禁）；
    3. readiness 分支走完后：capability 未 ready → ``补齐岗位能力验收``；
       再 handover 未 ready → ``补齐交接恢复演练``；
       若已配置 ShadowRun 且未通过 → ``补齐 ShadowRun 门禁``；
       若已配置 Scorecard 且 Operate 未就绪 → ``补齐 Operate 监控与回归底线``；
    4. 最后旧收尾：ready → ``进入运营复查`` / 兜底 ``等待客户验收签字``。
    """
    gate_map = gates or {}
    discovery_gate = gate_map.get("discovery")
    if discovery_gate and not discovery_gate.get("ready"):
        return "补齐 Discovery 门禁"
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
    if ard_revision_ahead_of_published:
        return "发布客户版本（ARD 已修订）"
    rejected_cnt = int(readiness.get("ac_rejected") or 0)
    if rejected_cnt > 0:
        return f"处理客户驳回（{rejected_cnt} 条 AC）"
    if not readiness.get("ac_ready") or readiness.get("go_live_state") != "approved":
        return "等待客户验收签字"
    if readiness.get("emergency_overdue"):
        return "补紧急变更复盘（逾期）"
    capability_gate = gate_map.get("capability")
    if capability_gate and not capability_gate.get("ready"):
        return "补齐岗位能力验收"
    handover_gate = gate_map.get("handover")
    if handover_gate and not handover_gate.get("ready"):
        return "补齐交接恢复演练"
    if shadow_summary and shadow_summary.get("present") and not shadow_summary.get("shadow_gate_ready"):
        return "补齐 ShadowRun 门禁"
    if value_operate and value_operate.get("scorecard") is not None and not value_operate.get("operate_readiness"):
        return "补齐 Operate 监控与回归底线"
    if readiness.get("ready"):
        return "进入运营复查"
    return "等待客户验收签字"   # 兜底：理论不可达（ready ⇔ ac_ready ∧ approved）


def _build_engagement_list_item_from_dict(
    data_dir: Path,
    engagement: dict[str, Any],
    fallback_id: str = "",
) -> dict[str, Any]:
    engagement_id = str(engagement.get("engagement_id") or fallback_id)
    ard = _latest_ard(data_dir, engagement_id)
    evidence = _evidence(data_dir, engagement_id)
    packet = _packet(data_dir, engagement_id)
    readiness = client_readiness(data_dir, engagement_id)
    # TASK-102：三份门禁文件的只读摘要（无文件 → 三块 None，旧行为不变）
    gates = _derive_gates(data_dir, engagement_id)
    acs = list((ard or {}).get("acceptance") or [])
    current_ac_digests = {
        str(ac.get("ac_id") or ""): ac_content_digest(ac)
        for ac in acs
        if isinstance(ac, dict) and ac.get("ac_id")
    }
    valid_ac: set[str] = set()
    for item in evidence:
        if item.get("invalidated_by"):
            continue
        for ac in item.get("ac_ids") or []:
            ac_key = str(ac)
            if not _is_evidence_stale_for_ac(item, ac_key, current_ac_digests):
                valid_ac.add(ac_key)
    covered = sum(1 for ac in acs if str(ac.get("ac_id") or "") in valid_ac)
    ard_ahead = _ard_revision_ahead_of_published(data_dir, engagement_id, ard)
    shadow_summary = fde_poc_shadow.summarize_shadow_readiness(data_dir, engagement_id)
    value_operate = fde_value_op.summarize_value_operate(data_dir, engagement_id)
    vendor_gate = fde_vendor_gov.evaluate_vendor_gate(data_dir, engagement_id)
    delivery_gates = _derive_delivery_gates(
        ard=ard,
        packet=packet,
        covered=covered,
        total=len(acs),
        readiness=readiness,
        gates=gates,
        shadow_summary=shadow_summary,
        value_operate=value_operate,
        ard_revision_ahead_of_published=ard_ahead,
        vendor_gate=vendor_gate,
    )
    return {
        **engagement,
        "latest_ard_version": int(ard.get("version") or 0) if ard else 0,
        "ac_total": len(acs),
        "ac_covered": covered,
        "packet_status": _packet_status(packet, readiness),
        "next_action": _next_action(
            ard=ard, packet=packet, covered=covered, total=len(acs),
            readiness=readiness, gates=gates,
            ard_revision_ahead_of_published=ard_ahead,
            shadow_summary=shadow_summary,
            value_operate=value_operate,
        ),
        "readiness": readiness,
        "delivery_gates": delivery_gates,
        "ard_revision_ahead_of_published": ard_ahead,
        # TASK-089/TASK-094：D-043 生命周期投影（派生字段，不改 raw engagement 字段）；
        # 存在非空合法事件账时用 event_log 投影，否则回退 legacy stage 映射
        "lifecycle": _engagement_lifecycle(data_dir, engagement, engagement_id),
        # TASK-102：派生门禁摘要（只读；不写文件；损坏 fail-closed）
        "gates": gates,
    }


def _build_engagement_list_item(data_dir: Path, folder: Path) -> dict[str, Any] | None:
    """构造单项目列表投影对象（供全量文件直读与 D-031 单行增量索引复用）。"""
    engagement = _read_json(folder / "engagement.json")
    if not engagement:
        return None
    return _build_engagement_list_item_from_dict(data_dir, engagement, fallback_id=folder.name)


def _list_engagements_from_files(data_dir: Path) -> list[dict[str, Any]]:
    """文件优先真源直读（D-031 SSOT）：始终直接遍历 `<data_dir>/fde/engagements/`。"""
    root = _engagement_root(data_dir)
    items: list[dict[str, Any]] = []
    if not root.is_dir():
        return items
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        if not folder.is_dir():
            continue
        item = _build_engagement_list_item(data_dir, folder)
        if item is not None:
            items.append(item)
    return items


def list_engagements(
    data_dir: Path,
    *,
    tenant_id: str = "",
    stage: str = "",
    data_level: str = "",
    customer: str = "",
    q: str = "",
) -> list[dict[str, Any]]:
    """列出 Engagement 投影（HA 模式 3 表批量预取 <= 3 SQL 旁路本地缓存；文件模式走 D-031 索引/直读）。"""
    repo = _ha_repo(data_dir)
    if repo is not None:
        with repo.scoped_read_batch(all_engagements=True):
            raw_docs = repo.list_engagements(
                tenant_id=tenant_id,
                stage=stage,
                data_level=data_level,
                customer=customer,
                q=q,
            )
            return [
                _build_engagement_list_item_from_dict(
                    Path(data_dir),
                    {k: v for k, v in doc.items() if k not in ("storage_version", "updated_at")},
                    fallback_id=str(doc.get("engagement_id") or ""),
                )
                for doc in raw_docs
            ]

    from . import index_cache

    cached = index_cache.query_engagements_index(
        Path(data_dir),
        tenant_id=tenant_id,
        stage=stage,
        data_level=data_level,
        customer=customer,
        q=q,
    )
    if cached is not None:
        return cached

    rows = _list_engagements_from_files(Path(data_dir))
    if not any((tenant_id.strip(), stage.strip(), data_level.strip(), customer.strip(), q.strip())):
        return rows
    t_f = tenant_id.strip()
    s_f = stage.strip()
    l_f = data_level.strip().upper()
    c_f = customer.strip()
    q_f = q.strip().lower()
    out: list[dict[str, Any]] = []
    for row in rows:
        if t_f and str(row.get("tenant_id") or "") != t_f:
            continue
        if s_f and str(row.get("stage") or "") != s_f:
            continue
        if l_f and str(row.get("data_level") or "").upper() != l_f:
            continue
        if c_f and str(row.get("customer") or "") != c_f:
            continue
        if q_f:
            hay = " ".join(
                str(row.get(k) or "") for k in ("engagement_id", "customer", "title", "tenant_id")
            ).lower()
            if q_f not in hay:
                continue
        out.append(row)
    return out


def engagement_detail(data_dir: Path, engagement_id: str) -> dict[str, Any]:
    repo = _ha_repo(data_dir)
    if repo is not None:
        eid = store.validate_safe_id(engagement_id, "engagement_id")
        with repo.scoped_read_batch(engagement_id=eid):
            engagement = repo.get_document("engagement", eid)
            if not engagement:
                raise KeyError(engagement_id)
            return _engagement_detail_body(data_dir, eid, engagement)
    root = store.engagement_dir(data_dir, engagement_id)
    engagement = _read_json(root / "engagement.json")
    if not engagement:
        raise KeyError(engagement_id)
    return _engagement_detail_body(data_dir, engagement_id, engagement)


def _engagement_detail_body(
    data_dir: Path,
    engagement_id: str,
    engagement: dict[str, Any],
) -> dict[str, Any]:
    ard = _latest_ard(data_dir, engagement_id)
    evidence = _evidence(data_dir, engagement_id)
    packet = _packet(data_dir, engagement_id)
    current_ac_digests = {
        str(ac.get("ac_id") or ""): ac_content_digest(ac)
        for ac in ((ard or {}).get("acceptance") or [])
        if isinstance(ac, dict) and ac.get("ac_id")
    }
    valid_ac: dict[str, list[str]] = {}
    annotated_evidence: list[dict[str, Any]] = []
    for item in evidence:
        stale_ac_ids: list[str] = []
        if not item.get("invalidated_by"):
            for ac in item.get("ac_ids") or []:
                ac_key = str(ac)
                if _is_evidence_stale_for_ac(item, ac_key, current_ac_digests):
                    stale_ac_ids.append(ac_key)
                else:
                    valid_ac.setdefault(ac_key, []).append(str(item.get("evidence_id") or ""))
        unanchored_legacy = bool(
            not item.get("invalidated_by")
            and not item.get("ac_digests")
            and ard is not None
            and int(ard.get("version") or 0) > 1
        )
        annotated_evidence.append(
            {
                **item,
                "stale_after_ard_revision": bool(stale_ac_ids),
                "stale_ac_ids": stale_ac_ids,
                "unanchored_legacy_evidence": unanchored_legacy,
            }
        )
    _detail_lifecycle = _engagement_lifecycle_selection(data_dir, engagement, engagement_id)
    readiness = client_readiness(data_dir, engagement_id)
    ac_feedback = client_ac_feedback(data_dir, engagement_id)
    ac_status = []
    for ac in (ard or {}).get("acceptance") or []:
        ac_id = str(ac.get("ac_id") or "")
        fb = ac_feedback.get(ac_id) or {}
        row = {**ac, "evidence_ids": valid_ac.get(ac_id, []), "covered": bool(valid_ac.get(ac_id))}
        if fb:
            row["client_state"] = str(fb.get("state") or "")
            row["client_comment"] = str(fb.get("comment") or "")
            row["client_approver"] = str(fb.get("approver") or "")
            row["client_decided_at"] = str(fb.get("at") or "")
            row["client_inherited"] = bool(fb.get("inherited"))
        ac_status.append(row)
    linked_tasks = fde_trace.engagement_tasks(data_dir, engagement_id)
    ac_trace = fde_trace.build_ac_trace(ac_status, annotated_evidence, linked_tasks)
    gates = _derive_gates(data_dir, engagement_id)
    shadow_summary = fde_poc_shadow.summarize_shadow_readiness(data_dir, engagement_id)
    data_opportunity = fde_data_opp.load_data_opportunity_map(data_dir, engagement_id)
    dq_by_source = fde_ext_receipts.data_quality_receipts_by_source(data_dir, engagement_id)
    if isinstance(data_opportunity, dict) and dq_by_source:
        data_opportunity = {
            **data_opportunity,
            "data_quality_receipts_by_source": dq_by_source,
            "data_quality_blocking": any(
                bool(rec.get("blocking"))
                for rows in dq_by_source.values()
                for rec in rows
            ),
        }
    value_operate = fde_value_op.summarize_value_operate(data_dir, engagement_id)
    operating_profile = fde_vendor_gov.load_operating_profile(data_dir, engagement_id)
    external_receipts_summary = fde_ext_receipts.summarize_external_receipts(data_dir, engagement_id)
    plugin_mount_summary = fde_plugin_mount.summarize_plugin_mount(data_dir, engagement_id)
    vendor_governance = fde_vendor_gov.summarize_vendor_governance(data_dir, engagement_id)
    ard_ahead = _ard_revision_ahead_of_published(data_dir, engagement_id, ard)
    covered_count = sum(1 for item in ac_status if item.get("covered"))
    delivery_gates = _derive_delivery_gates(
        ard=ard,
        packet=packet,
        covered=covered_count,
        total=len(ac_status),
        readiness=readiness,
        gates=gates,
        shadow_summary=shadow_summary,
        value_operate=value_operate,
        ard_revision_ahead_of_published=ard_ahead,
        vendor_gate=vendor_governance.get("vendor_gate"),
        external_receipts_summary=external_receipts_summary,
        plugin_mount_summary=plugin_mount_summary,
    )
    change_quota = fde_quota_realism.evaluate_change_quota(
        data_dir, engagement_id, ac_total=len(ac_status),
    )
    realism_ladder = fde_quota_realism.derive_realism_ladder(
        data_dir,
        engagement_id,
        ard=ard,
        evidence=annotated_evidence,
        gates=gates,
        readiness=readiness,
        shadow_summary=shadow_summary,
        data_opportunity=data_opportunity,
        value_operate=value_operate,
    )
    return {
        "engagement": engagement,
        "intake": fde_writer.load_intake(data_dir, engagement_id),
        "ard": ard,
        "acceptance": ac_status,
        "evidence": annotated_evidence,
        # raw packet 仅是 FDE 准备材料；客户签认结论只在 readiness（TASK-073）
        "packet": packet,
        "readiness": readiness,
        # D-039：客户门户逐条 AC 审批状态与驳回原文只读投影（供 FDE 控制台展示与一键整改）
        "client_ac_feedback": ac_feedback,
        # v0.7 P0-5 / P0-6：三段交付门禁真相与 ARD 修订领先检测
        "delivery_gates": delivery_gates,
        "ard_revision_ahead_of_published": ard_ahead,
        # TASK-089/TASK-094/TASK-118：顶层派生投影（双投影安全选源后的 selected）；
        # 内部 engagement raw dict 键集合不动
        "lifecycle": _detail_lifecycle["selected"],
        # TASK-118：双投影对照 shadow（仅内部 detail 暴露；含 legacy/event_log/status/error）
        "lifecycle_shadow": _detail_lifecycle["shadow"],
        # TASK-102：顶层派生门禁摘要（只读；无文件时三块 None）
        "gates": gates,
        # v0.2：班底任务与 AC 追溯投影（只读；不改 engagement raw dict）
        "linked_tasks": linked_tasks,
        "ac_trace": ac_trace,
        # v0.2-b：SolutionManifest 只读投影（D-014/D-015/D-038；无文件为 None，损坏 fail-closed）
        "solution_manifest": fde_manifest.load_solution_manifest(data_dir, engagement_id),
        # v0.3：POC Contract（D-043/D-044）与 ShadowRun 门禁摘要（D-006/D-046）
        "poc_contract": fde_poc_shadow.load_poc_contract(data_dir, engagement_id),
        "shadow_summary": shadow_summary,
        # v0.4：Data Opportunity Map（D-029）与七维记分卡 / Operate 复盘（D-035/D-033/D-037）
        "data_opportunity": data_opportunity,
        "value_operate": value_operate,
        # v0.4-b：D-004 10% 变更配额与 D-019 真实度阶梯（L0→L6）
        "change_quota": change_quota,
        "realism_ladder": realism_ladder,
        # v0.8：版本化 EvalRun 账本与基线回归/失败聚类投影（只读）
        "eval_summary": fde_eval_evidence.summarize_eval_runs(data_dir, engagement_id),
        # v0.9：Operate 自动回归巡检与漂移状态投影（只读）
        "patrol_summary": fde_operate_patrol.summarize_patrol(data_dir, engagement_id),
        # v1.8.0：独立双视角配置、外部只读回执汇总与轻量供应商治理（可选追加，零破坏旧契约）
        "operating_profile": operating_profile,
        "external_receipts_summary": external_receipts_summary,
        "vendor_governance": vendor_governance,
        # v2.0.0：结构化业务上下文四层台账与 AC 级 AI 员工执行复核汇总（可选追加，零破坏旧契约，严格隔离于 Portal）
        "context_ledger": fde_context_ledger.summarize_context_ledger(data_dir, engagement_id),
        "ac_runs_summary": fde_ac_worker.summarize_ac_runs(data_dir, engagement_id),
        # v2.2：受控 Agent Plugin 挂载摘要（只读，未挂载时 status="none"，零破坏旧契约）
        "plugin_mount": plugin_mount_summary,
        # v4.4 D-076/D-079：环境真伪缺口只读汇总（可选追加，严禁暴露给 Portal）
        "fidelity_summary": fde_fidelity.summarize_fidelity_gaps(annotated_evidence),
    }
