"""FDE Harness 交付闭环桥接（v4.8.0）：四眼晋升正式 Evidence、离线防篡改补丁交接包与非代码试点脚手架。

设计边界：
- 位于 `v2/fde/` 侧，单向读取 `v2/harness/session_store` 并复用既有 `events` / `writer` / `patch_handoff_pack` / `noncode_eval`，
  严守 `v2/harness/ <= 1,500` 行与 `v2/harness_track2/ <= 1,000` 行宪法限高；
- 双人四眼（SoD）：`reviewer_actor` 经 `_same_identity` 归一化后 MUST 异于 `session.actor`，绝不允许同人自批或跳过洁净重验；
- 诚实保真度：仅当 Tier-1 容器实测通过或非代码确定性试点零红线通过时 `verified_by_runner=True`，仅过 Tier-0 绝不刷假绿；
- 补丁交接包 100% 复用 `bandi-patch-handoff-pack/1.0` 格式，直连 `verify_patch_handoff_pack` 与 `bandi apply-pack`。
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any, Mapping
import zipfile

from v2.harness.abi import EngineSession, HarnessError, HarnessEvent, utc_now_iso
from v2.harness.session_store import load_session_header, load_session_transcript, save_session_state

from . import (
    change_quota_realism,
    events as fde_events,
    evidence_fidelity,
    noncode_eval,
    patch_handoff_pack,
    security_primitives,
    store as fde_store,
    writer as fde_writer,
)


def _latest_event_field(events: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    for ev in reversed(events):
        data = ev.get("data")
        if isinstance(data, Mapping) and key in data:
            return dict(data)
    return None


def _latest_blind_review(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for ev in reversed(events):
        br = (ev.get("data") or {}).get("blind_review") if isinstance(ev.get("data"), Mapping) else None
        if isinstance(br, Mapping):
            return dict(br)
    return None


def _build_honest_fidelity(track: str, ver: Mapping[str, Any]) -> tuple[dict[str, Any], bool, str]:
    """按客观验真事实派生 evidence_fidelity、verified_by_runner 与 verification_source，绝不假绿。"""
    if track == "noncode_eval":
        passed = bool(ver.get("passed")) and int(ver.get("redline_violations") or 0) == 0
        fid = evidence_fidelity.derive_fidelity_from_gate_report(
            {
                "noncode_eval": {
                    "executed": True,
                    "release_gate_passed": passed,
                    "redline_violations": int(ver.get("redline_violations") or 0),
                    "surface": "api",
                    "data_scale": "partial_sample",
                }
            }
        )
        return fid, passed, ("bandi_docker_runner" if passed else "self_declared")

    tier1_ok = bool(ver.get("tier1_executed")) and bool(ver.get("tier1_passed"))
    fid = evidence_fidelity.derive_fidelity_from_gate_report(
        {
            "tier0_report": {"passed": bool(ver.get("tier0_passed")), "blocker_count": int(ver.get("tier0_blockers") or 0)},
            "tier1_report": {
                "executed": bool(ver.get("tier1_executed")),
                "passed": bool(ver.get("tier1_passed")),
                "status": str(ver.get("tier1_status") or ("passed" if tier1_ok else "not_requested")),
            },
        }
    )
    return fid, tier1_ok, ("bandi_docker_runner" if tier1_ok else "self_declared")


def promote_harness_session_to_evidence(
    data_dir: Path,
    engagement_id: str,
    session_id: str,
    *,
    reviewer_actor: str,
    comment: str = "",
    evidence_id: str = "",
    visibility: str = "internal",
) -> dict[str, Any]:
    """受双人四眼（SoD）与 events.jsonl 哈希链门控，将验真通过的 Harness 会话晋升为正式 Evidence。"""
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    sid = fde_store.validate_safe_id(session_id, "session_id")
    reviewer = str(reviewer_actor or "").strip()
    if not reviewer:
        raise HarnessError("sod_violation", "独立复核人身份不能为空")

    header = load_session_header(Path(data_dir), eid, sid)
    if header is None:
        raise HarnessError("not_found", f"Harness 会话不存在：{sid}")
    events = load_session_transcript(Path(data_dir), eid, sid)

    phase = str(header.get("phase") or "")
    if phase == "promoted" and isinstance(header.get("promotion"), Mapping):
        raise HarnessError("already_promoted", f"会话 {sid} 已晋升为证据 {header['promotion'].get('evidence_id')}")
    if phase != "awaiting_review":
        raise HarnessError("invalid_state", f"仅处于 awaiting_review 阶段的会话允许晋升（当前：{phase}）")

    ver = header.get("verification_summary")
    if not isinstance(ver, Mapping) or not bool(ver.get("passed")):
        raise HarnessError("verification_not_passed", "会话未通过洁净影子树确定性重验，禁止晋升为正式证据")

    author = str(header.get("actor") or "").strip()
    if author and change_quota_realism._same_identity(reviewer, author):
        raise HarnessError("sod_violation", "双人四眼（SoD）拦截：独立复核人不得与会话发起人相同（含别名归一化）")

    blind_rev = _latest_blind_review(events)
    if blind_rev is not None and str(blind_rev.get("verdict") or "").strip().lower() == "changes_requested":
        raise HarnessError("blind_review_not_approved", "最新跨家族盲审结论为 changes_requested，禁止晋升")

    track = str(header.get("artifact_track") or "code_patch").strip().lower()
    ac_id = str(header.get("ac_id") or "").strip()
    if not ac_id:
        raise HarnessError("invalid", "会话缺少关联 ac_id")

    if track == "code_patch":
        diff_ev = _latest_event_field(events, "unified_diff")
        if not diff_ev or not str(diff_ev.get("unified_diff") or "").strip():
            raise HarnessError("missing_artifact", "会话缺少洁净影子树 unified_diff 产物，禁止晋升")
        artifact_sha = str(diff_ev.get("patch_sha256") or ver.get("patch_sha256") or "").strip().lower()
        ev_kind = "code_patch"
        ev_ref = f"harness-sessions/{sid}.patch.diff"
    else:
        artifact_sha = str(ver.get("eval_artifact_sha256") or header.get("blob_sha256") or "").strip().lower()
        ev_kind = "noncode_eval"
        ev_ref = f"harness-sessions/{sid}.noncode-eval.json"

    ev_id = str(evidence_id or "").strip() or f"ev-{sid.replace('_', '-')}"
    ev_id = fde_store.validate_safe_id(ev_id, "evidence_id")
    fidelity, runner_verified, ver_src = _build_honest_fidelity(track, ver)

    # 先写入权威 events.jsonl 哈希链 signoff.recorded 锚点，再登记正式 Evidence
    signoff_payload: dict[str, Any] = {
        "scope": "deliverable",
        "target": f"harness_session:{sid}",
        "decision": "approved",
        "actor_email": reviewer,
        "comment": str(comment or f"独立四眼复核通过并晋升 {sid} -> {ev_id}")[:500],
        "evidence_ref": ev_ref,
        "signature_meaning": "four_eyes_harness_promotion",
    }
    try:
        signoff_ev = fde_events.append_event(Path(data_dir), eid, "signoff.recorded", signoff_payload)
    except (fde_events.EventLogError, OSError, ValueError) as exc:
        raise HarnessError("integrity_error", f"写入四眼签认事件链失败：{exc}") from exc

    signoff_event_id = str(signoff_ev.get("event_id") or "")
    try:
        evidence = fde_writer.record_evidence(
            Path(data_dir),
            eid,
            evidence_id=ev_id,
            ac_ids=[ac_id],
            kind=ev_kind,
            ref=ev_ref,
            sha256=artifact_sha,
            visibility=str(visibility or "internal"),
            actor=reviewer,
            fidelity=fidelity,
            _runner_verified=runner_verified,
            _verification_source=ver_src,
        )
    except fde_writer.FdeWriteError as exc:
        raise HarnessError(exc.code, str(exc)) from exc

    reviewed_at = utc_now_iso()
    promo_meta: dict[str, Any] = {
        "evidence_id": evidence.evidence_id,
        "reviewed_by": reviewer,
        "reviewed_at": reviewed_at,
        "signoff_event_id": signoff_event_id,
        "verified_by_runner": runner_verified,
        "cross_family_verified": bool(blind_rev and blind_rev.get("cross_family_verified")),
        "comment": str(comment or "")[:240],
    }
    events.append(
        HarnessEvent(
            seq=len(events) + 1,
            ts=reviewed_at,
            kind="verification_summary",
            turn_id="promotion",
            data={"promotion": promo_meta},
        ).as_dict()
    )
    session = EngineSession.from_header(header, phase="promoted", promotion=promo_meta)
    saved_hdr = save_session_state(Path(data_dir), session, events)
    return {
        "session": saved_hdr,
        "promotion": promo_meta,
        "evidence": evidence.as_dict(),
        "signoff_event_id": signoff_event_id,
        "events": events,
    }


def export_harness_session_patch_pack(
    data_dir: Path,
    engagement_id: str,
    session_id: str,
    *,
    out_zip: Path | None = None,
) -> dict[str, Any]:
    """从已四眼晋升的 code_patch 会话导出 `bandi-patch-handoff-pack/1.0` 离线防篡改补丁包。"""
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    sid = fde_store.validate_safe_id(session_id, "session_id")
    header = load_session_header(Path(data_dir), eid, sid)
    if header is None:
        raise HarnessError("not_found", f"Harness 会话不存在：{sid}")
    if str(header.get("artifact_track") or "code_patch") != "code_patch":
        raise HarnessError("invalid_track", "仅 code_patch 轨道会话支持导出离线补丁交接包")

    promo = header.get("promotion")
    if str(header.get("phase") or "") != "promoted" or not isinstance(promo, Mapping):
        raise HarnessError("sod_approval_required", "R3 门禁拦截：必须先通过独立四眼晋升（promote）才允许导出离线补丁交接包")

    reviewed_by = str(promo.get("reviewed_by") or "").strip()
    dispatched_by = str(header.get("actor") or "").strip()
    rev_event_id = str(promo.get("signoff_event_id") or "").strip()
    if not reviewed_by or (dispatched_by and change_quota_realism._same_identity(reviewed_by, dispatched_by)):
        raise HarnessError("sod_violation", "双人四眼（SoD）拦截：签收人与构建发起人相同或缺失，禁止导出")
    if not rev_event_id:
        raise HarnessError("integrity_error", "晋升记录缺少权威事件账 signoff_event_id，禁止导出")

    # 权威事件账交叉核验（严防篡改 header JSON 绕过四眼）
    try:
        ev_list = fde_events.load_events(Path(data_dir), eid)
    except (fde_events.EventLogError, OSError, ValueError) as exc:
        raise HarnessError("integrity_error", f"事件账校验失败：{exc}") from exc
    expected_target = f"harness_session:{sid}"
    signoffs = [
        ev
        for ev in ev_list
        if ev.get("event_type") == "signoff.recorded"
        and isinstance(ev.get("payload"), Mapping)
        and ev["payload"].get("scope") == "deliverable"
        and ev["payload"].get("target") == expected_target
    ]
    if not signoffs:
        raise HarnessError("integrity_error", f"事件账未找到 {expected_target} 的权威四眼签认事件")
    latest = signoffs[-1]
    if (
        str(latest.get("event_id") or "") != rev_event_id
        or str(latest["payload"].get("decision") or "") != "approved"
        or not change_quota_realism._same_identity(str(latest["payload"].get("actor_email") or ""), reviewed_by)
    ):
        raise HarnessError("integrity_error", "事件账最新四眼签认事件与会话晋升锚点不一致")

    events = load_session_transcript(Path(data_dir), eid, sid)
    diff_ev = _latest_event_field(events, "unified_diff")
    if not diff_ev:
        raise HarnessError("missing_artifact", "会话缺少 unified_diff 产物")
    diff_text = str(diff_ev.get("unified_diff") or "")
    patch_bytes = diff_text.encode("utf-8")
    actual_sha = hashlib.sha256(patch_bytes).hexdigest()
    declared_sha = str(diff_ev.get("patch_sha256") or "").strip().lower()
    if not declared_sha or actual_sha != declared_sha:
        raise HarnessError("integrity_error", "补丁正文 SHA-256 与元信息不匹配")

    diff_ok, diff_paths, diff_err = patch_handoff_pack.extract_unified_diff_paths(diff_text)
    if not diff_ok:
        raise HarnessError("integrity_error", f"补丁路径解析失败：{diff_err}")
    changed_files = [str(p) for p in (diff_ev.get("changed_files") or []) if str(p).strip()]
    if not changed_files or set(changed_files) != set(diff_paths):
        raise HarnessError("integrity_error", "patch.diff 改动路径集合与 changed_files 不一致")

    raw_fh = diff_ev.get("file_hashes") if isinstance(diff_ev.get("file_hashes"), Mapping) else {}
    clean_fh: dict[str, dict[str, str]] = {}
    for rel in sorted(changed_files):
        ent = raw_fh.get(rel)
        if not isinstance(ent, Mapping):
            raise HarnessError("missing_file_hashes", f"缺少 {rel} 的应用前后 SHA-256 指纹，请使用 v4.8.0 重新重验后再导出")
        bsha = str(ent.get("base_sha256") or "").strip().lower()
        asha = str(ent.get("expected_after_sha256") or "").strip().lower()
        if (not bsha and not asha) or (bsha and len(bsha) != 64) or (asha and len(asha) != 64):
            raise HarnessError("missing_file_hashes", f"{rel} 缺少合法 64 位 SHA-256 指纹")
        clean_fh[rel] = {"base_sha256": bsha, "expected_after_sha256": asha}

    ver = header.get("verification_summary") if isinstance(header.get("verification_summary"), Mapping) else {}
    tier0 = dict(diff_ev.get("tier0_report") or {"passed": bool(ver.get("tier0_passed")), "blocker_count": int(ver.get("tier0_blockers") or 0)})
    tier1 = dict(diff_ev["tier1_report"]) if isinstance(diff_ev.get("tier1_report"), Mapping) else None
    if isinstance(tier1, dict) and tier1.get("output_excerpt"):
        tier1["output_excerpt"] = security_primitives.scrub_text_pii_and_secrets(str(tier1["output_excerpt"]))

    blind_rev = _latest_blind_review(events) or {}
    proof_doc: dict[str, Any] = {
        "schema_version": "bandi-patch-proof/1.0",
        "engagement_id": eid,
        "run_id": sid,
        "ac_id": str(header.get("ac_id") or ""),
        "patch_sha256": actual_sha,
        "readonly_original_workspace": True,
        "auto_applied": False,
        "allow_test_file_edits": bool(diff_ev.get("allow_test_file_edits", False)),
        "changed_files": sorted(changed_files),
        "diff_stats": dict(diff_ev.get("diff_stats") or {}),
        "tier0_report": tier0,
        "tier1_report": tier1,
    }
    sod_doc: dict[str, Any] = {
        "schema_version": "bandi-patch-sod-anchor/1.0",
        "engagement_id": eid,
        "run_id": sid,
        "ac_id": str(header.get("ac_id") or ""),
        "patch_sha256": actual_sha,
        "decision": "approved",
        "reviewed_by": reviewed_by,
        "reviewed_at": str(promo.get("reviewed_at") or ""),
        "review_mode": "harness_four_eyes_promotion",
        "review_event_id": rev_event_id,
        "dispatched_by": dispatched_by,
        "patch_author_actor": "",
        "builder_agent_id": str(header.get("provider_kind") or ""),
        "builder_model_family": str(diff_ev.get("builder_family") or ""),
        "ai_review_verdict": str(blind_rev.get("verdict") or ""),
        "cross_family_verified": bool(blind_rev.get("cross_family_verified", False)),
    }
    members: dict[str, bytes] = {
        "patch.diff": patch_bytes,
        "tier0-tier1-proof.json": patch_handoff_pack._canonical_json_bytes(proof_doc),
        "sod-approval-anchor.json": patch_handoff_pack._canonical_json_bytes(sod_doc),
        "apply-safe.sh": patch_handoff_pack._render_apply_safe_sh(),
        "apply-safe.ps1": patch_handoff_pack._render_apply_safe_ps1(),
    }
    manifest_doc: dict[str, Any] = {
        "schema_version": patch_handoff_pack.PATCH_HANDOFF_SCHEMA_VERSION,
        "engagement_id": eid,
        "run_id": sid,
        "ac_id": str(header.get("ac_id") or ""),
        "patch_sha256": actual_sha,
        "changed_files": sorted(changed_files),
        "file_hashes": clean_fh,
        "tier0_passed": bool(tier0.get("passed")),
        "tier1_status": str(tier1.get("status") or "not_requested") if isinstance(tier1, dict) else "not_requested",
        "sod_approval_verified": True,
        "files": {name: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} for name, raw in sorted(members.items())},
    }
    members["patch-manifest.json"] = patch_handoff_pack._canonical_json_bytes(manifest_doc)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(members.keys()):
            zi = zipfile.ZipInfo(filename=name, date_time=patch_handoff_pack._FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, members[name])
    zip_bytes = buf.getvalue()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()

    if out_zip is not None:
        out_p = Path(out_zip)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(zip_bytes)

    return {
        "schema_version": patch_handoff_pack.PATCH_HANDOFF_SCHEMA_VERSION,
        "filename": f"bandi-patch-handoff-{eid}-{sid}.zip",
        "zip_sha256": zip_sha,
        "zip_bytes_len": len(zip_bytes),
        "zip_bytes": zip_bytes,
        "patch_sha256": actual_sha,
        "changed_files": sorted(changed_files),
        "manifest": manifest_doc,
    }


def scaffold_noncode_pilot_suite(
    workspace: Path,
    *,
    domain: str = "agent_report",
    suite_id: str = "",
    case_count: int = 24,
    rel_out: str = ".bandi/noncode-suite.json",
    overwrite: bool = False,
) -> dict[str, Any]:
    """在目标工作区生成非代码多行业 20–50 条确定性试点套件（`.bandi/noncode-suite.json`）。"""
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise HarnessError("invalid_workspace", f"工作区目录不存在：{ws}")
    clean_rel = str(rel_out or ".bandi/noncode-suite.json").strip().replace("\\", "/")
    if clean_rel.startswith("/") or ":" in clean_rel or ".." in clean_rel.split("/"):
        raise HarnessError("invalid", f"非法的输出相对路径：{rel_out}")
    target = (ws / clean_rel).resolve()
    if not target.is_relative_to(ws):
        raise HarnessError("invalid", "输出路径越出工作区边界")
    if target.exists() and not overwrite:
        raise HarnessError("already_exists", f"套件文件已存在：{clean_rel}（如需覆盖请显式传 overwrite=True）")

    clean_domain = str(domain or "agent_report").strip().lower()
    sid = str(suite_id or "").strip() or f"pilot-{clean_domain.replace('_', '-')}"
    try:
        tpl = noncode_eval.build_noncode_pilot_template(domain=clean_domain, suite_id=sid, case_count=int(case_count))
        validated = noncode_eval.validate_noncode_pilot_suite(tpl)
    except noncode_eval.NonCodeEvalError as exc:
        raise HarnessError(exc.code, str(exc)) from exc

    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(tpl, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    target.write_bytes(raw)
    return {
        "ok": True,
        "workspace": str(ws),
        "suite_rel_path": target.relative_to(ws).as_posix(),
        "suite_path": str(target),
        "suite_id": validated["suite_id"],
        "domain": validated["domain"],
        "total_cases": validated["total_cases"],
        "category_counts": validated["category_counts"],
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


__all__ = [
    "promote_harness_session_to_evidence",
    "export_harness_session_patch_pack",
    "scaffold_noncode_pilot_suite",
]
