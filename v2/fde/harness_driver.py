"""主动式 Bandi Harness 纯派生交付状态机驱动器与领域级 AC 驳回重修准备（v4.4）。

设计红线：
- **严守 R1（零第二状态机）**：`derive_next_action` 100% 只读派生自既有真实账本（Engagement /
  ARD / Evidence / AC Runs / Portal Readiness / Delivery Gates / Context Ledger / Fidelity），
  不落盘额外状态机文件、不新增数据库表；
- **CLI / HTTP / MCP 三端同源**：`bandi next`、`GET /api/fde/engagements/{eid}/next` 与只读 MCP
  工具 `bandi_next_action` 共享同一输出契约；
- **诚实披露原则（D-076 / D-079）**：任何未验证环境维度（全量数据、冷开首屏、依赖锁、仅人工自述）
  必显性暴露于 `fidelity_gaps` 与 `honesty_banner_required`，绝不省略缺口盲报全绿；
- **严守 R2 / R6**：本模块不含违禁命名标识符与 stderr 判成败模式。
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from . import api as fde_api
from . import evidence_fidelity as fde_fidelity
from . import store as fde_store
from . import writer as fde_writer

HARNESS_SCHEMA_VERSION = "bandi-harness-next/1.0"
_UNSAFE_SHELL_RE = re.compile(r'[;|&$`\n\r<>()"\']')
HARNESS_PHASES: tuple[str, ...] = (
    "intake_gate",
    "client_rework",
    "impact_backcheck",
    "discovery_and_ard",
    "independent_review",
    "pack_and_apply",
    "ac_delivery",
    "fidelity_and_packet",
    "portal_publish_and_signoff",
    "cutover_and_handover",
)


class HarnessDriverError(ValueError):
    """主动式交付驱动器领域异常。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def prepare_ac_rework(
    data_dir: Path,
    engagement_id: str,
    ac_id: str,
    *,
    actor: str = "fde@local",
    reason: str = "",
) -> dict[str, Any]:
    """领域级 AC 驳回重修准备（D-040）：作废指定 AC 下所有未作废关联证据，并附客户驳回原文生成重修指令。"""
    from v2.portal import readiness as portal_readiness_mod

    root = Path(data_dir)
    try:
        clean_eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
        clean_ac = fde_store.validate_safe_id(ac_id, "ac_id")
    except ValueError as exc:
        raise fde_writer.FdeWriteError("invalid", str(exc)) from exc
    clean_actor = str(actor or "fde@local").strip()[:200] or "fde@local"

    try:
        detail = fde_api.engagement_detail(root, clean_eid)
    except (KeyError, ValueError, TypeError) as exc:
        raise fde_writer.FdeWriteError("not_found", f"Engagement 不存在：{clean_eid}") from exc

    ac_rows = [row for row in (detail.get("acceptance") or []) if str(row.get("ac_id") or "") == clean_ac]
    if not ac_rows:
        raise fde_writer.FdeWriteError("not_found", f"AC 不存在于当前 ARD：{clean_ac}")

    fb_map = portal_readiness_mod.client_ac_feedback(root, clean_eid)
    fb = fb_map.get(clean_ac) or {}
    client_comment = str(reason or fb.get("comment") or "").strip()
    approver = str(fb.get("approver") or "客户签署人").strip()
    decided_at = str(fb.get("at") or "").strip()

    inv_reason = f"客户驳回重修（{clean_ac}）" + (f"：{client_comment[:200]}" if client_comment else "")
    invalidated_ids: list[str] = []
    for ev in detail.get("evidence") or []:
        if not isinstance(ev, Mapping) or ev.get("invalidated_by"):
            continue
        ev_acs = [str(x) for x in (ev.get("ac_ids") or []) if x]
        if clean_ac not in ev_acs:
            continue
        ev_id = str(ev.get("evidence_id") or "")
        if not ev_id:
            continue
        fde_writer.invalidate_evidence(
            root,
            clean_eid,
            ev_id,
            invalidated_by=clean_actor,
            reason=inv_reason,
        )
        invalidated_ids.append(ev_id)

    ac_stmt = str(ac_rows[0].get("statement") or "").strip()
    parts_txt = [f"【客户门户驳回整改 · {clean_ac}】"]
    if approver or decided_at:
        parts_txt.append(f"驳回人：{approver}" + (f"（{decided_at}）" if decided_at else ""))
    if client_comment:
        parts_txt.append(f"客户驳回原因：{client_comment}")
    if ac_stmt:
        parts_txt.append(f"验收标准：{ac_stmt}")
    parts_txt.append("请先补充先红后绿回归用例复现上述问题，再完成根治修复并通过全量测试与四眼独立复核。")
    return {
        "engagement_id": clean_eid,
        "ac_id": clean_ac,
        "invalidated_evidence_ids": invalidated_ids,
        "client_comment": client_comment,
        "client_approver": approver,
        "client_decided_at": decided_at,
        "suggested_instruction": "\n".join(parts_txt),
    }


def _safe_shell_arg(value: str, fallback: str) -> str:
    clean = str(value or "").strip()
    if not clean or _UNSAFE_SHELL_RE.search(clean):
        return fallback
    if any(ch.isspace() for ch in clean):
        return f'"{clean}"'
    return clean


def _ws_placeholder(workspace: str) -> str:
    return _safe_shell_arg(workspace, "<workspace>")


def derive_next_action(
    data_dir: Path,
    engagement_id: str,
    *,
    workspace: str = "",
) -> dict[str, Any]:
    """纯只读派生当前项目的权威下一步交付行动计划（零写操作、零第二状态机）。"""
    from v2.portal import snapshots as portal_snapshots

    root = Path(data_dir)
    try:
        eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    except ValueError as exc:
        raise HarnessDriverError("invalid", str(exc)) from exc
    try:
        detail = fde_api.engagement_detail(root, eid)
    except (KeyError, ValueError, TypeError) as exc:
        raise HarnessDriverError("not_found", f"Engagement 不存在：{eid}") from exc

    eng = detail.get("engagement") or {}
    stage = str(eng.get("stage") or "draft")
    data_level = str(eng.get("data_level") or "L3")
    ard_obj = detail.get("ard") if isinstance(detail.get("ard"), Mapping) else {}
    ard_version = int(ard_obj.get("version") or 0)
    ard_created_at = str(ard_obj.get("created_at") or "")
    packet_obj = detail.get("packet") if isinstance(detail.get("packet"), Mapping) else {}
    packet_ev_ids = {str(x) for x in (packet_obj.get("evidence_ids") or []) if x}
    dg = detail.get("delivery_gates") or {}
    blockers = [str(b) for b in (dg.get("release_blockers") or []) if b]
    op_blockers = [str(b) for b in (dg.get("operate_blockers") or []) if b]
    readiness = detail.get("readiness") or {}
    ac_feedback = detail.get("client_ac_feedback") or {}
    ctx = detail.get("context_ledger") or {}
    runs = [r for r in ((detail.get("ac_runs_summary") or {}).get("runs") or []) if isinstance(r, Mapping)]
    acceptance = [a for a in (detail.get("acceptance") or []) if isinstance(a, Mapping)]
    evidence = [e for e in (detail.get("evidence") or []) if isinstance(e, Mapping)]
    fidelity_gaps = detail.get("fidelity_summary") or fde_fidelity.summarize_fidelity_gaps(evidence)
    honesty_required = bool(fidelity_gaps.get("honesty_banner_required", True))
    missing_dims = [str(x) for x in (fidelity_gaps.get("missing_dimensions") or [])]
    explicit_gaps = [str(x) for x in (fidelity_gaps.get("explicit_unverified_gaps") or [])]

    dd_arg = _safe_shell_arg(str(root), "<data_dir>")
    ws_arg = _ws_placeholder(workspace)
    active_ac_ids = {str(a.get("ac_id") or "") for a in acceptance if a.get("ac_id")}
    uncovered_ac_ids = [str(a.get("ac_id") or "") for a in acceptance if not a.get("covered") and a.get("ac_id")]
    valid_evidence = [
        ev
        for ev in evidence
        if not ev.get("invalidated_by") and not ev.get("stale_after_ard_revision") and ev.get("evidence_id")
    ]
    valid_ev_ids = [str(ev["evidence_id"]) for ev in valid_evidence]

    client_rejections: list[dict[str, str]] = []
    for fb_key, fb_val in sorted(ac_feedback.items()):
        if isinstance(fb_val, Mapping) and str(fb_val.get("state") or "") == "rejected":
            client_rejections.append(
                {
                    "ac_id": str(fb_val.get("ac_id") or fb_key),
                    "approver": str(fb_val.get("approver") or ""),
                    "comment": str(fb_val.get("comment") or ""),
                    "at": str(fb_val.get("at") or ""),
                }
            )
    ac_rejected_count = max(int(readiness.get("ac_rejected") or 0), len(client_rejections))

    # 区分“尚未作废旧证据的驳回项” vs “已 rework 推进中的重修项” vs “已产出新证据待重新发布快照项”，
    # 彻底消除旧已发布快照未刷新前重修死循环。
    pub_ev_ids: set[str] = set()
    try:
        pub_snap = portal_snapshots.published_snapshot(root, eid)
        if pub_snap is not None and isinstance(pub_snap.payload, Mapping):
            for pev in pub_snap.payload.get("evidence") or []:
                if isinstance(pev, Mapping) and pev.get("evidence_id"):
                    pub_ev_ids.add(str(pev["evidence_id"]))
    except (portal_snapshots.SnapshotError, ValueError, OSError):
        pub_ev_ids = set()

    unreworked_rejected_ac_ids: list[str] = []
    rework_in_progress_ac_ids: list[str] = []
    fresh_rework_ev_ids: list[str] = []
    fresh_rework_internal_ev_ids: list[str] = []
    for rej in client_rejections:
        r_ac = rej["ac_id"]
        r_at = rej.get("at") or ""
        evs_for_ac = [ev for ev in valid_evidence if r_ac in [str(x) for x in (ev.get("ac_ids") or [])]]
        has_old_ev = any(
            str(ev.get("evidence_id") or "") in pub_ev_ids
            or (bool(r_at) and bool(ev.get("created_at")) and str(ev.get("created_at")) < r_at)
            for ev in evs_for_ac
        )
        if has_old_ev:
            unreworked_rejected_ac_ids.append(r_ac)
        elif not evs_for_ac:
            rework_in_progress_ac_ids.append(r_ac)
        else:
            for ev in evs_for_ac:
                eid_val = str(ev.get("evidence_id") or "")
                if eid_val and eid_val not in fresh_rework_ev_ids:
                    fresh_rework_ev_ids.append(eid_val)
                if str(ev.get("visibility") or "internal") != "client" and eid_val not in fresh_rework_internal_ev_ids:
                    fresh_rework_internal_ev_ids.append(eid_val)

    reworked_ready_to_republish = bool(
        client_rejections
        and not unreworked_rejected_ac_ids
        and not rework_in_progress_ac_ids
        and not uncovered_ac_ids
    )
    packet_stale_after_rework = bool(
        reworked_ready_to_republish and fresh_rework_ev_ids and any(ev_id not in packet_ev_ids for ev_id in fresh_rework_ev_ids)
    )

    def _is_active_run(run_rec: Mapping[str, Any]) -> bool:
        r_ac = str(run_rec.get("ac_id") or "")
        if active_ac_ids and r_ac not in active_ac_ids:
            return False
        if ard_version > 1 and ard_created_at:
            r_ts = str(run_rec.get("dispatched_at") or run_rec.get("created_at") or "")
            if r_ts and r_ts < ard_created_at:
                return False
        return True

    pending_review_runs = [
        r
        for r in runs
        if str(r.get("status") or "") == "completed"
        and not r.get("promoted_evidence_id")
        and r.get("review") is None
        and _is_active_run(r)
    ]
    approved_unpromoted_runs = [
        r
        for r in runs
        if str(r.get("status") or "") == "completed"
        and not r.get("promoted_evidence_id")
        and isinstance(r.get("review"), Mapping)
        and str(r["review"].get("decision") or "") == "approved"
        and _is_active_run(r)
    ]
    failed_patch_runs = [
        r
        for r in runs
        if str(r.get("status") or "") == "failed"
        and isinstance(r.get("patch_proposal"), Mapping)
        and _is_active_run(r)
    ]

    def _packet_save_cmd() -> str:
        ev_flags = " ".join(f"--evidence {ev_id}" for ev_id in valid_ev_ids[:8])
        if not ev_flags:
            ev_flags = "--evidence <ev_id>"
        return f"bandi fde packet-save {eid} --data-dir {dd_arg} {ev_flags} --status ready"

    phase = "cutover_and_handover"
    priority = "normal"
    headline = "交付放行与运营接管门禁均已就位"
    why = "所有门禁与环境真伪维度均已满足，可导出离线交接报告并按窗口执行移交。"
    target_ac_ids: list[str] = []
    pending_run_ids: list[str] = []
    required_artifacts: list[dict[str, Any]] = []
    recommended_commands: list[str] = []
    warnings: list[str] = []

    if stage == "draft":
        phase = "intake_gate"
        priority = "blocker"
        headline = "补齐四项准入材料并激活项目"
        why = "项目处于草稿隔离态（D-003 准入门禁），必须补齐 NDA / SOW / 客户 DRI / 合规路径后才能进入摸底与派单。"
        required_artifacts = [
            {"artifact": "intake_gate", "description": "四项准入凭证（nda_ref / sow_ref / client_dri / compliance_path）", "required": True},
        ]
        recommended_commands = [
            f"bandi fde activate {eid} --data-dir {dd_arg} --nda <nda_ref> --sow <sow_ref> --dri <email> --compliance <path>",
        ]
    elif unreworked_rejected_ac_ids or (ac_rejected_count > 0 and not client_rejections):
        phase = "client_rework"
        priority = "critical"
        target_ac_ids = list(unreworked_rejected_ac_ids) or [item["ac_id"] for item in client_rejections if item.get("ac_id")]
        first_ac = target_ac_ids[0] if target_ac_ids else (acceptance[0].get("ac_id") if acceptance else "AC-1")
        first_reason = next(
            (item["comment"] for item in client_rejections if item["ac_id"] == first_ac and item.get("comment")),
            next((item["comment"] for item in client_rejections if item.get("comment")), ""),
        )
        headline = f"客户已驳回 {len(target_ac_ids) or ac_rejected_count} 条验收标准（{', '.join(target_ac_ids) or first_ac}）"
        why = (
            f"客户驳回意见：「{first_reason[:160]}」—— 必须先作废旧证据并按驳回原因补充先红后绿修复，绝不跳过重修。"
            if first_reason
            else "客户门户存在已驳回验收项，必须先执行 rework 作废旧证据并按驳回原因整改重发。"
        )
        required_artifacts = [
            {"artifact": "rework_invalidation", "description": "作废被驳回 AC 的旧证据并记录重修事件", "required": True},
            {"artifact": "regression_patch", "description": "针对驳回原因的先红后绿补丁与四眼复核证据", "required": True},
        ]
        recommended_commands = [
            f"bandi rework --data-dir {dd_arg} --engagement {eid} --ac {first_ac} --json",
            f"bandi deliver --data-dir {dd_arg} --engagement {eid} --ac {first_ac} --mode local_patch_proposal --patch-file <patch.json> --workspace {ws_arg} --docker --docker-runner pytest --json",
        ]
    elif int(ctx.get("open_impact_alerts_count") or 0) > 0:
        phase = "impact_backcheck"
        priority = "high"
        cnt = int(ctx.get("open_impact_alerts_count") or 0)
        headline = f"先核对并消解 {cnt} 条业务口径订正影响回查"
        why = "上下文台账中有已订正业务事实波及现有 AC，继续施工可能导致基于旧口径返工。"
        required_artifacts = [
            {"artifact": "impact_alert_resolution", "description": "确认或更新受波及的 AC 与上下文台账", "required": True},
        ]
        recommended_commands = [f"bandi fde context-show {eid} --data-dir {dd_arg} --json"]
    elif "ard_missing" in blockers or "ard_not_locked" in blockers or "discovery_gate_blocked" in blockers:
        phase = "discovery_and_ard"
        priority = "high"
        has_sources = int(ctx.get("raw_sources_count") or 0) > 0
        if "discovery_gate_blocked" in blockers:
            headline = "补齐 Discovery Brief 门禁缺失项"
            why = "Discovery Brief 门禁未通过，请补齐必需干系人角色与业务结果指标后再锁 ARD。"
        elif "ard_missing" in blockers:
            headline = "完成只读摸底并起草/锁定首版 ARD 需求契约"
            why = "尚无 ARD 需求契约；请先只读摸底目标仓（如尚未入账）并起草带可机测 AC 的 ARD 后锁版。"
        else:
            headline = "锁定当前 ARD 需求契约基线"
            why = "草稿态 ARD 不可作为验收覆盖统计与客户门户发布基线。"
        required_artifacts = [
            {"artifact": "field_discovery", "description": "目标仓只读摸底与风险热图入账", "required": not has_sources},
            {"artifact": "locked_ard", "description": "已锁定且含可验证验收标准的 ARD 契约", "required": True},
        ]
        if not has_sources:
            recommended_commands.append(f"bandi discover --data-dir {dd_arg} --workspace {ws_arg} --engagement {eid} --apply --json")
        if "ard_not_locked" in blockers:
            recommended_commands.append(f"bandi fde ard-lock {eid} --data-dir {dd_arg}")
        elif "ard_missing" in blockers:
            recommended_commands.append(f"bandi fde ard-create {eid} --data-dir {dd_arg} --input <ard.json>")
        else:
            recommended_commands.append(f"bandi fde preflight --data-dir {dd_arg} --engagement {eid} --json")
    elif pending_review_runs:
        phase = "independent_review"
        priority = "high"
        pending_run_ids = [str(r.get("run_id") or "") for r in pending_review_runs if r.get("run_id")]
        target_ac_ids = sorted({str(r.get("ac_id") or "") for r in pending_review_runs if r.get("ac_id")})
        first_run = pending_run_ids[0]
        headline = f"完成 {len(pending_run_ids)} 项 AC 执行的跨家族实审与四眼独立复核"
        why = "存在已完成待审的沙箱执行记录，须经跨模型家族只读 AI 实审及不同复核人四眼签认后才可晋升证据或打包落地。"
        required_artifacts = [
            {"artifact": "cross_family_ai_review", "description": "跨模型家族只读 AI 实审报告", "required": False},
            {"artifact": "four_eyes_human_review", "description": "独立复核人（≠派单人且≠补丁作者）四眼批准记录", "required": True},
        ]
        recommended_commands = [
            f"bandi fde ac-ai-review {eid} {first_run} --data-dir {dd_arg} --json",
            f"bandi fde ac-review {eid} {first_run} --data-dir {dd_arg} --decision approved --note <独立复核结论> --reviewer <independent-reviewer@local> --json",
        ]
    elif approved_unpromoted_runs:
        phase = "pack_and_apply"
        priority = "high"
        pending_run_ids = [str(r.get("run_id") or "") for r in approved_unpromoted_runs if r.get("run_id")]
        target_ac_ids = sorted({str(r.get("ac_id") or "") for r in approved_unpromoted_runs if r.get("ac_id")})
        first_obj = approved_unpromoted_runs[0]
        first_run = str(first_obj.get("run_id") or "")
        first_ac = str(first_obj.get("ac_id") or "ac")
        has_patch = isinstance(first_obj.get("patch_proposal"), Mapping)
        headline = f"将已四眼批准的 {len(pending_run_ids)} 项执行晋升为证据并导出/落地补丁包"
        why = "已通过四眼复核的产物需晋升为不可篡改内部 Evidence，补丁类产物建议先导出离线验签交接包并做 --dry-run 预检落地。"
        required_artifacts = [
            {"artifact": "promoted_evidence", "description": "经哈希复验晋升的 AC 绑定内部证据（含环境真伪标签）", "required": True},
        ]
        recommended_commands = [
            f"bandi fde ac-promote {eid} {first_run} --data-dir {dd_arg} --kind report --json",
        ]
        if has_patch:
            required_artifacts.append(
                {"artifact": "patch_handoff_pack", "description": "SoD 门控离线补丁交接包 ZIP 与安全分支预检", "required": False}
            )
            recommended_commands.extend(
                [
                    f"bandi pack-export --data-dir {dd_arg} --engagement {eid} --run-id {first_run} --out {first_run}.zip --verify --json",
                    f"bandi apply-pack {first_run}.zip --target-repo {ws_arg} --git-branch feat/{eid}-{first_ac.lower()} --dry-run --json",
                ]
            )
    elif "ac_uncovered" in blockers or rework_in_progress_ac_ids:
        phase = "ac_delivery"
        # 若包含客户驳回后正在重修的 AC，将其置顶并提升优先级
        ordered_targets = [ac for ac in rework_in_progress_ac_ids if ac in uncovered_ac_ids or ac in active_ac_ids]
        for ac in uncovered_ac_ids:
            if ac not in ordered_targets:
                ordered_targets.append(ac)
        target_ac_ids = ordered_targets
        first_ac = target_ac_ids[0] if target_ac_ids else "AC-1"
        is_rework_target = first_ac in rework_in_progress_ac_ids
        priority = "critical" if is_rework_target else "high"
        failed_for_ac = [r for r in failed_patch_runs if str(r.get("ac_id") or "") == first_ac]
        if failed_for_ac:
            failed_rid = str(failed_for_ac[0].get("run_id") or "")
            pending_run_ids = [failed_rid]
            headline = f"接管修复失败补丁 {failed_rid} 并补齐剩余 {len(target_ac_ids)} 条未覆盖 AC"
            why = f"{first_ac} 存在沙箱验证失败的父补丁运行 {failed_rid}，应通过原生 takeover 派生子运行重走完整验真（零信用继承）。"
            recommended_commands = [
                f"bandi takeover --data-dir {dd_arg} --engagement {eid} --run-id {failed_rid} --workspace {ws_arg} --patch-file <patch.json> --docker --docker-runner pytest --json",
            ]
        elif is_rework_target:
            rej_note = next((item["comment"] for item in client_rejections if item["ac_id"] == first_ac and item.get("comment")), "")
            headline = f"提交客户驳回项 {first_ac} 的重修补丁并送入沙箱验真"
            why = (
                f"旧证据已作废，请按客户驳回意见（「{rej_note[:140]}」）先补先红后绿回归用例再通过原生 bandi deliver 投递修复。"
                if rej_note
                else f"旧证据已作废，请通过原生 bandi deliver 投递 {first_ac} 的重修补丁并通过沙箱验真。"
            )
            recommended_commands = [
                f"bandi deliver --data-dir {dd_arg} --engagement {eid} --ac {first_ac} --mode local_patch_proposal --patch-file <patch.json> --workspace {ws_arg} --docker --docker-runner pytest --json",
            ]
        else:
            headline = f"推进剩余 {len(target_ac_ids)} 条未覆盖 AC 交付（优先 {first_ac}）"
            why = "存在尚未关联有效证据的验收标准，须通过原生 bandi deliver 将补丁或确定性检查送入隔离沙箱验真。"
            recommended_commands = [
                f"bandi deliver --data-dir {dd_arg} --engagement {eid} --ac {first_ac} --mode local_patch_proposal --patch-file <patch.json> --workspace {ws_arg} --docker --docker-runner pytest --json",
            ]
        required_artifacts = [
            {"artifact": "sandbox_ac_run", "description": f"覆盖 {first_ac} 的沙箱验真执行记录（通过 Tier-0 与可选 Tier-1）", "required": True},
        ]
    elif "packet_missing" in blockers or packet_stale_after_rework or (honesty_required and not readiness.get("published")):
        phase = "fidelity_and_packet"
        priority = "high"
        if "packet_missing" in blockers or packet_stale_after_rework:
            headline = "核对环境真伪缺口并更新上线交付包（GoLivePacket）"
            why = (
                "AC 已全覆盖但上线交付包尚未组装或未包含最新重修证据"
                + (f"，且当前缺失关键生产环境验证维度：{', '.join(missing_dims)}。" if missing_dims else "。")
            )
            required_artifacts.append(
                {"artifact": "go_live_packet", "description": "关联最新有效证据的 GoLivePacket（status=ready）", "required": True}
            )
            recommended_commands.append(_packet_save_cmd())
        elif missing_dims:
            headline = f"尚有 {len(missing_dims)} 项环境真伪维度未验证，发布前请补跑真环境或显式披露"
            why = (
                f"所有 AC 已覆盖，但当前证据未覆盖生产真实度维度（{', '.join(missing_dims)}），"
                "按诚实披露原则不得盲报生产全量已验。"
            )
        else:
            headline = f"尚有 {len(explicit_gaps)} 条显式未验证缺口待补证或带缺口披露发布"
            why = (
                f"所有 AC 与基础真伪维度已登记，但仍声明显式未验证缺口（{'; '.join(explicit_gaps[:3])}），"
                "请在发布前补证或确认带缺口披露。"
            )
        if missing_dims or explicit_gaps:
            gap_desc = ", ".join(missing_dims) if missing_dims else "; ".join(explicit_gaps[:3])
            required_artifacts.append(
                {
                    "artifact": "high_fidelity_evidence",
                    "description": f"补齐未验证维度/缺口（{gap_desc}）或在发布快照前如实记录 unverified_gaps",
                    "required": False,
                }
            )
            recommended_commands.append(
                f"python scripts/fde_portal_admin.py --data-dir {dd_arg} release publish {eid} --published-by <fde@local>  # 若确认带缺口披露发布"
            )
    elif reworked_ready_to_republish or any(
        b in blockers
        for b in (
            "release_unpublished",
            "ard_revision_ahead_of_published",
            "client_signoff_pending",
            "emergency_post_review_overdue",
        )
    ):
        phase = "portal_publish_and_signoff"
        if "emergency_post_review_overdue" in blockers:
            priority = "blocker"
            headline = "补录逾期紧急变更 24 小时复盘以解封发布通道"
            why = "存在已逾期的紧急变更复盘任务，门户发布通道处于 fail-closed 锁定状态。"
            recommended_commands = [
                f"python scripts/fde_portal_admin.py --data-dir {dd_arg} cr post-review {eid} <cr_id> --summary <复盘结论> --evidence-ref <ref>"
            ]
        elif reworked_ready_to_republish:
            priority = "high"
            headline = "客户驳回项已完成重修补证，请发布新不可变快照刷新客户签认"
            why = "所有被驳回 AC 均已产出新有效证据；须将新证据设为客户可见并显式发布新不可变快照以覆盖旧驳回版本。"
            for ev_id in fresh_rework_internal_ev_ids[:4]:
                recommended_commands.append(
                    f"python scripts/fde_portal_admin.py --data-dir {dd_arg} evidence set-visibility {eid} {ev_id} --visibility client"
                )
            recommended_commands.append(
                f"python scripts/fde_portal_admin.py --data-dir {dd_arg} release publish {eid} --published-by <fde@local>"
            )
        elif "release_unpublished" in blockers or "ard_revision_ahead_of_published" in blockers:
            priority = "high"
            headline = "核对客户可见证据白名单并发布最新不可变快照"
            why = "当前内容尚未发布至客户门户或 ARD 修订领先已发快照，需显式切可见性并发布不可变快照。"
            recommended_commands = [
                f"python scripts/fde_portal_admin.py --data-dir {dd_arg} release publish {eid} --published-by <fde@local>"
            ]
        else:
            priority = "normal"
            headline = "跟进客户门户逐条 AC 审批与 Go-Live 双签"
            why = "不可变快照已发布，等待客户批准人完成 AC 审阅与 Go-Live 签认。"
            recommended_commands = [
                f"python scripts/fde_portal_admin.py --data-dir {dd_arg} invite issue {eid} --email <client@corp> --name <姓名> --role client_approver"
            ]
        required_artifacts = [
            {"artifact": "published_snapshot", "description": "绑定客户可见证据的不可变门户快照与签认闭环", "required": True},
        ]
    elif blockers:
        if any(b in blockers for b in ("plugin_mount_corrupt", "plugin_untrusted_dev_mounted")):
            phase = "fidelity_and_packet"
            priority = "blocker"
            headline = "修复或卸载不合规/损坏的 Agent Plugin 挂载"
            why = f"插件挂载门禁未通过（{', '.join(blockers[:4])}），生产发布处于 fail-closed 阻断状态。"
            required_artifacts = [
                {"artifact": "trusted_plugin_mount", "description": "四眼签认的受信任插件快照或显式卸载", "required": True},
            ]
            recommended_commands = [f"bandi fde plugins-show {eid} --data-dir {dd_arg} --json"]
        elif any(b.startswith("vendor_") or b == "external_receipts_corrupt" for b in blockers):
            phase = "fidelity_and_packet"
            priority = "blocker"
            headline = "清零外部回执/供应商准入门禁阻塞"
            why = f"存在未满足的供应商准入或外部回执门禁：{', '.join(blockers[:5])}。"
            required_artifacts = [
                {"artifact": "vendor_gate_adjudication", "description": "完成外部回执修复或供应商准入独立裁决", "required": True},
            ]
            recommended_commands = [f"bandi fde vendor-status {eid} --data-dir {dd_arg} --json"]
        elif "shadow_gate_unmet" in blockers:
            phase = "cutover_and_handover"
            priority = "high"
            headline = "完成 Shadow/灰度运行验证以通过切服门禁"
            why = "四段灰度门禁（shadow_gate_unmet）尚未通过，须记录真样本影子/金丝雀运行且确认无严重偏差。"
            required_artifacts = [
                {"artifact": "shadow_run_record", "description": "含样本数、偏差数与回滚演练的 ShadowRun 记录", "required": True},
            ]
            recommended_commands = [
                f"bandi fde shadow-record {eid} --data-dir {dd_arg} --run-id sh-1 --stage shadow --samples 100 --divergences 0 --rollback-tested --verdict pass --evidence-ref <ref>",
            ]
        elif "handover_gate_unmet" in blockers or "capability_gate_blocked" in blockers:
            phase = "cutover_and_handover"
            priority = "high"
            headline = "完成交接恢复演练与岗位能力矩阵门禁"
            why = f"放行前尚余交接/能力门禁阻塞：{', '.join(blockers[:4])}。"
            required_artifacts = [
                {"artifact": "handover_drill_and_matrix", "description": "经验证的交接恢复演练记录与岗位能力矩阵", "required": True},
            ]
            recommended_commands = [
                f"bandi fde preflight --data-dir {dd_arg} --engagement {eid} --json",
                f"bandi fde handover-export {eid} --data-dir {dd_arg} --out handover-{eid}.zip",
            ]
        else:
            phase = "fidelity_and_packet"
            priority = "blocker"
            headline = f"清零剩余 {len(blockers)} 项交付放行阻塞"
            why = f"当前存在未清零交付放行阻塞项：{', '.join(blockers[:5])}。"
            required_artifacts = [
                {"artifact": "blocker_resolution", "description": f"逐项消解阻塞：{', '.join(blockers[:5])}", "required": True},
            ]
            recommended_commands = [f"bandi fde preflight --data-dir {dd_arg} --engagement {eid} --json"]
    else:
        phase = "cutover_and_handover"
        if op_blockers or honesty_required:
            priority = "warn"
            headline = "交付放行已就绪 · 请补齐交接演练/运营门禁并核对未验证环境披露"
            why = (
                (f"运营接管尚余阻塞：{', '.join(op_blockers[:4])}。" if op_blockers else "")
                + (
                    f"环境真伪存在未验证维度：{', '.join(missing_dims)}，绝不可宣称全量无缺口。"
                    if missing_dims
                    else (
                        f"存在显式未验证缺口：{'; '.join(explicit_gaps[:3])}，绝不可宣称全量无缺口。"
                        if explicit_gaps
                        else ""
                    )
                )
            ).strip()
            required_artifacts = [
                {"artifact": "handover_bundle", "description": "脱敏离线验收报告与交接恢复演练记录", "required": True},
            ]
            recommended_commands = [f"bandi fde handover-export {eid} --data-dir {dd_arg} --out handover-{eid}.zip"]
        else:
            priority = "ready"
            headline = "交付放行、运营接管与环境真伪校验均已就绪"
            why = "全部放行门禁、运营门禁与生产环境真伪维度均已满足。"
            recommended_commands = [f"bandi fde handover-export {eid} --data-dir {dd_arg} --out handover-{eid}.zip"]

    if honesty_required:
        warnings.append(
            f"环境真伪诚实披露提醒：缺失维度 [{', '.join(missing_dims) or 'explicit_unverified_gaps'}]，不得盲报全量生产已验。"
        )

    return {
        "schema_version": HARNESS_SCHEMA_VERSION,
        "engagement_id": eid,
        "stage": stage,
        "data_level": data_level,
        "phase": phase,
        "priority": priority,
        "headline": headline,
        "why": why,
        "blockers": blockers,
        "operate_blockers": op_blockers,
        "target_ac_ids": target_ac_ids,
        "pending_run_ids": pending_run_ids,
        "client_rejections": client_rejections,
        "required_artifacts": required_artifacts,
        "recommended_commands": recommended_commands,
        "fidelity_gaps": fidelity_gaps,
        "honesty_banner_required": honesty_required,
        "warnings": warnings,
        "ready_for_full_production": bool(
            dg.get("release_ready") and dg.get("operate_ready") and not honesty_required
        ),
        "read_only_derived": True,
    }


__all__ = [
    "HARNESS_SCHEMA_VERSION",
    "HARNESS_PHASES",
    "HarnessDriverError",
    "prepare_ac_rework",
    "derive_next_action",
]
