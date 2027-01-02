"""无状态可恢复执行大脑环（4 项硬熔断 + PEP 暂停续跑 + 全新洁净影子树零信任重验）。"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

from v2.fde import context_ledger, noncode_eval, patch_sandbox, store as fde_store

from .abi import ARTIFACT_TRACKS, EngineSession, HarnessError, HarnessEvent, HarnessLimits, TurnEndReason, utc_now_iso
from .providers import invoke_model_turn
from .sandbox_pep import prepare_isolated_sandbox
from .session_store import compact_messages, load_session_header, load_session_transcript, save_session_state
from .tools import canonical_tool_signature, execute_tool_primitive, tool_schemas_anthropic, tool_schemas_openai

_SYSTEM_PROMPT = (
    "你是班底 Layer 2 受控交付执行核。你只能在隔离沙箱内使用已注册的 6 个最小工具原语完成目标 AC 交付。"
    "不得假设探索期测试通过即代表最终通过；最终变更将在全新洁净影子树独立重验并提交独立四眼复核。"
)


def _extract_sandbox_changes(sandbox_dir: Path, baseline: Mapping[str, str]) -> list[dict[str, Any]]:
    current = patch_sandbox.snapshot_safe_workspace_tree(sandbox_dir)
    out: list[dict[str, Any]] = []
    for rel, new_hash in sorted(current.items()):
        old_hash = baseline.get(rel)
        if old_hash == new_hash:
            continue
        new_text = (sandbox_dir / rel).read_text(encoding="utf-8", errors="replace")
        out.append({"path": rel, "created": old_hash is None, "new_text": new_text})
    return out


def _verify_in_fresh_shadow(
    *, data_dir: Path, engagement_id: str, artifact_track: str, source_workspace: Path | None,
    sandbox_dir: Path, baseline: Mapping[str, str], allow_test_file_edits: bool = False,
    run_docker_tests: bool = False, docker_runner: str = "unittest", noncode_suite_rel: str = "",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """丢弃探索期信用，在全新洁净影子树中重跑 L1 确定性验真（patch_sandbox / noncode_eval）。"""
    changes = _extract_sandbox_changes(sandbox_dir, baseline)
    if artifact_track == "noncode_eval":
        if noncode_suite_rel:
            # 反作弊：优先从只读原工作区读取 .bandi/noncode-suite.json，防沙箱内篡改评测套件并兼容影子树忽略隐藏目录
            suite_root = Path(source_workspace).resolve() if source_workspace is not None else sandbox_dir.resolve()
            suite_file = (suite_root / noncode_suite_rel).resolve()
            if not (suite_file.is_relative_to(suite_root) and suite_file.is_file()):
                suite_root = sandbox_dir.resolve()
                suite_file = (suite_root / noncode_suite_rel).resolve()
            if suite_file.is_relative_to(suite_root) and suite_file.is_file():
                suite_doc = json.loads(suite_file.read_text(encoding="utf-8"))
                tmp_nc = Path(tempfile.mkdtemp(prefix="bandi-noncode-shadow-"))
                try:
                    fresh_ws = tmp_nc / "ws"
                    patch_sandbox.create_clean_shadow_copy(sandbox_dir, fresh_ws)
                    rep = noncode_eval.evaluate_noncode_pilot_suite(
                        Path(data_dir), engagement_id, run_id=f"harness-{uuid.uuid4().hex[:10]}",
                        workspace=fresh_ws, suite_doc=suite_doc, actor="harness@local",
                    )
                finally:
                    shutil.rmtree(tmp_nc, ignore_errors=True)
                return {
                    "track": "noncode_eval", "passed": bool(rep.get("release_gate_passed")),
                    "verdict": str(rep.get("verdict") or "FAIL"), "pass_rate": float(rep.get("pass_rate") or 0.0),
                    "suite_id": str(rep.get("suite_id") or ""), "domain": str(rep.get("domain") or ""),
                    "total_cases": int(rep.get("total_cases") or 0), "eval_run_id": str(rep.get("run_id") or ""),
                    "eval_artifact_sha256": str(rep.get("artifact_sha256") or ""),
                    "redline_violations": int(rep.get("redline_violations") or 0),
                    "failed_redline_cases": list(rep.get("failed_redline_cases") or [])[:12],
                    "failed_abstention_cases": list(rep.get("failed_abstention_cases") or [])[:12],
                    "failed_core_cases": list(rep.get("failed_core_cases") or [])[:12],
                    "changed_files": [c["path"] for c in changes],
                    "zero_trust_reverified": True, "auto_promoted": False, "auto_approved": False,
                }
        return {
            "track": "noncode_eval", "passed": False, "reason": "noncode_suite_required",
            "changed_files": [c["path"] for c in changes],
            "zero_trust_reverified": True, "auto_promoted": False, "auto_approved": False,
        }

    if not changes or source_workspace is None:
        return {
            "track": "code_patch", "passed": False, "reason": "no_code_changes", "changed_files": [],
            "zero_trust_reverified": True, "auto_promoted": False, "auto_approved": False,
        }

    norm_edits: list[dict[str, str]] = []
    src_root = Path(source_workspace).resolve()
    for ch in changes:
        rel = ch["path"]
        if ch["created"]:
            norm_edits.append({"path": rel, "search": "", "replace": ch["new_text"]})
        else:
            orig_file = (src_root / rel).resolve()
            if orig_file.is_relative_to(src_root) and orig_file.is_file():
                norm_edits.append({"path": rel, "search": orig_file.read_text(encoding="utf-8", errors="replace"), "replace": ch["new_text"]})

    pipe_env = dict(env) if env is not None else None
    if run_docker_tests:
        import os as _os
        pipe_env = dict(_os.environ) if pipe_env is None else dict(pipe_env)
        pipe_env[patch_sandbox.DOCKER_VERIFIER_ENV] = "1"
    pipe = patch_sandbox.run_patch_proposal_pipeline(
        src_root, norm_edits, allow_test_file_edits=bool(allow_test_file_edits),
        run_docker_tests=bool(run_docker_tests), docker_runner=docker_runner, env=pipe_env,
    )
    t0 = pipe.get("tier0_report") if isinstance(pipe.get("tier0_report"), Mapping) else {}
    t1 = pipe.get("tier1_report") if isinstance(pipe.get("tier1_report"), Mapping) else {}
    return {
        "track": "code_patch", "passed": bool(pipe.get("passed")), "changed_files": list(pipe.get("changed_files") or []),
        "patch_sha256": str(pipe.get("patch_sha256") or ""), "tier0_passed": bool(t0.get("passed")),
        "tier0_blockers": int(t0.get("blocker_count") or 0), "tier1_executed": bool(t1.get("executed")),
        "tier1_passed": bool(t1.get("passed")), "tier1_status": str(t1.get("status") or ""),
        "zero_trust_reverified": True, "auto_promoted": False, "auto_approved": False,
        "_unified_diff": str(pipe.get("unified_diff") or "")[:32000],
        "_file_hashes": dict(pipe.get("file_hashes") or {}), "_diff_stats": dict(pipe.get("diff_stats") or {}),
        "_tier0_report": dict(t0), "_tier1_report": dict(t1) if t1 else None,
    }


def _append_ev(events: list[dict[str, Any]], kind: str, turn_id: str, data: Mapping[str, Any]) -> None:
    events.append(HarnessEvent(seq=len(events) + 1, ts=utc_now_iso(), kind=kind, turn_id=turn_id, data=dict(data)).as_dict())


def _finish_turn(data_dir: Path, session: EngineSession, events: list[dict[str, Any]], turn_id: str, reason: TurnEndReason, *, phase: str) -> dict[str, Any]:
    session.phase, session.turn_end_reason = phase, reason.as_dict()
    _append_ev(events, "turn_end", turn_id, {"reason": reason.as_dict(), "phase": phase})
    return {"session": save_session_state(data_dir, session, events), "events": events}


def _build_pinned_context(data_dir: Path, engagement_id: str, ac_id: str) -> str:
    """构造免疫压缩的 Pin 区：仅含 ARD 目标 AC、已确认事实与六红线（零循环导入）。"""
    lines = ["## PINNED_CONTRACT (IMMUTABLE)", f"- Engagement: {engagement_id} / AC: {ac_id}"]
    try:
        eng = fde_store.load_engagement(Path(data_dir), engagement_id)
        if eng.active_ard_version > 0:
            ard = fde_store.load_ard(Path(data_dir), engagement_id, eng.active_ard_version)
            for ac in ard.acceptance:
                if ac.ac_id == ac_id:
                    lines.append(f"- Statement: {ac.statement}")
                    lines.append(f"- Verification: {ac.verification}")
                    break
    except Exception:
        pass
    try:
        ledger = context_ledger.load_ledger(Path(data_dir), engagement_id)
        for f in list(ledger.get("business_facts") or [])[:8]:
            if isinstance(f, Mapping) and f.get("statement"):
                lines.append(f"- ConfirmedFact: {str(f['statement'])[:200]}")
    except Exception:
        pass
    lines.append("- Redlines: R1无第二状态机 / R3危险动作走PEP / R4 outcome_unknown零自动重试 / 严禁自批晋升")
    return "\n".join(lines)


def start_harness_session(
    data_dir: Path, engagement_id: str, *, ac_id: str, goal: str, actor: str = "fde@local",
    artifact_track: str = "code_patch", provider_kind: str = "openai_compat", base_url: str, model: str,
    api_key_env: str = "", workspace: str | Path | None = None, limits: Mapping[str, Any] | None = None,
    allow_test_file_edits: bool = False, run_docker_tests: bool = False, docker_runner: str = "unittest",
    noncode_suite_rel: str = "", env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None, on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """启动并运行受控 Harness 会话（自动建隔离沙箱 + 熔断 + 洁净影子树重验）。"""
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    clean_ac = fde_store.validate_safe_id(ac_id, "ac_id")
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        raise HarnessError("invalid", "goal 不能为空")
    track = str(artifact_track or "code_patch").strip().lower()
    if track not in ARTIFACT_TRACKS:
        raise HarnessError("invalid", f"artifact_track 必须是 {ARTIFACT_TRACKS}")

    lim, sid = HarnessLimits.from_mapping(limits), f"hses_{uuid.uuid4().hex[:12]}"
    src_ws = Path(workspace).resolve() if workspace else None
    sb_pack = prepare_isolated_sandbox(data_dir=Path(data_dir), engagement_id=eid, session_id=sid, source_workspace=src_ws, base_url=base_url, env=env)
    session = EngineSession(
        session_id=sid, engagement_id=eid, ac_id=clean_ac, goal=clean_goal, actor=str(actor or "fde@local"),
        artifact_track=track, provider_kind=str(provider_kind or "openai_compat"), model=str(model or ""),
        phase="running", workspace_mode=sb_pack["workspace_mode"], sandbox_dir=sb_pack["sandbox_dir"],
        source_workspace=str(src_ws) if src_ws else "", limits=lim.as_dict(),
    )
    events: list[dict[str, Any]] = []
    if sb_pack.get("clone_manifest"):
        _append_ev(events, "artifact_delta", "init", {"sandbox_isolation": sb_pack["clone_manifest"]})
    return run_harness_turn(
        Path(data_dir), session, events, baseline_snapshot=sb_pack["baseline_snapshot"], base_url=base_url,
        api_key_env=api_key_env, allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
        docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, env=env, opener=opener, on_event=on_event,
    )


def run_harness_turn(
    data_dir: Path, session: EngineSession, events: list[dict[str, Any]], *, baseline_snapshot: Mapping[str, str],
    base_url: str, api_key_env: str = "", initial_messages: Sequence[Mapping[str, Any]] | None = None,
    approved_command: str = "", allow_test_file_edits: bool = False, run_docker_tests: bool = False,
    docker_runner: str = "unittest", noncode_suite_rel: str = "", env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None, on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """执行无状态可恢复单轮脑循环，支持 4 项硬熔断与 PEP 暂停续跑。"""
    lim = HarnessLimits.from_mapping(session.limits)
    sb_dir = Path(session.sandbox_dir).resolve()
    src_ws = Path(session.source_workspace).resolve() if session.source_workspace else None
    pinned = _build_pinned_context(data_dir, session.engagement_id, session.ac_id)
    turn_id, started = f"turn_{session.step_count + 1}", time.monotonic()
    messages = [dict(m) for m in initial_messages] if initial_messages else [{"role": "user", "content": f"目标 AC：{session.ac_id}\n交付目标：{session.goal}"}]
    oai_tools, anth_tools = tool_schemas_openai(), tool_schemas_anthropic()
    last_sig, repeat_cnt, cleanup_sandbox = "", 0, True

    try:
        while True:
            latest_hdr = load_session_header(data_dir, session.engagement_id, session.session_id)
            if (latest_hdr and latest_hdr.get("cancel_requested")) or session.cancel_requested:
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("cancelled", "用户请求中止会话"), phase="cancelled")
            if session.step_count >= lim.max_steps:
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("max_steps_reached", f"达到步数上限 {lim.max_steps}"), phase="stopped")
            if time.monotonic() - started >= lim.max_wall_seconds:
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("wall_time_exceeded", f"达到墙钟上限 {lim.max_wall_seconds:.0f}s"), phase="stopped")

            messages, comp_ev = compact_messages(messages, pinned, threshold_chars=lim.compaction_char_threshold)
            if comp_ev:
                _append_ev(events, "compaction_event", turn_id, comp_ev)
                if on_event:
                    on_event(events[-1])

            session.step_count += 1
            try:
                resp = invoke_model_turn(
                    data_dir=data_dir, engagement_id=session.engagement_id, provider_kind=session.provider_kind,
                    base_url=base_url, model=session.model, system_prompt=_SYSTEM_PROMPT, pinned_prefix=pinned,
                    messages=messages, tools_openai=oai_tools, tools_anthropic=anth_tools,
                    api_key_env=api_key_env, env=env, opener=opener,
                )
            except HarnessError as exc:
                rk = exc.code if exc.code in ("egress_blocked", "provider_error", "outcome_unknown") else "provider_error"
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason(rk, str(exc), retryable=False), phase="failed")

            session.total_tokens += max(0, int((resp.get("usage") or {}).get("total_tokens") or 0))
            if not session.token_warned and session.total_tokens >= int(lim.max_session_tokens * lim.warn_token_ratio):
                session.token_warned = True
                _append_ev(events, "token_warning", turn_id, {"total_tokens": session.total_tokens, "limit": lim.max_session_tokens, "ratio": lim.warn_token_ratio})
            if session.total_tokens >= lim.max_session_tokens:
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("token_limit_exceeded", f"累计 Token {session.total_tokens} 触达上限 {lim.max_session_tokens}"), phase="stopped")

            text_out = str(resp.get("text") or "").strip()
            if text_out:
                _append_ev(events, "thought_chunk", turn_id, {"text": text_out[:4000]})
                if on_event:
                    on_event(events[-1])

            calls = list(resp.get("tool_calls") or [])
            if not calls:
                ver = _verify_in_fresh_shadow(
                    data_dir=data_dir, engagement_id=session.engagement_id, artifact_track=session.artifact_track,
                    source_workspace=src_ws, sandbox_dir=sb_dir, baseline=baseline_snapshot,
                    allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
                    docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, env=env,
                )
                diff_blob = str(ver.pop("_unified_diff", "") or "")
                file_hashes = ver.pop("_file_hashes", None) or {}
                diff_stats = ver.pop("_diff_stats", None) or {}
                t0_rep, t1_rep = ver.pop("_tier0_report", None) or {}, ver.pop("_tier1_report", None)
                if diff_blob:
                    _append_ev(events, "artifact_delta", turn_id, {
                        "patch_sha256": ver.get("patch_sha256", ""), "changed_files": ver.get("changed_files", []),
                        "unified_diff": diff_blob, "file_hashes": file_hashes, "diff_stats": diff_stats,
                        "tier0_report": t0_rep, "tier1_report": t1_rep, "allow_test_file_edits": bool(allow_test_file_edits),
                    })
                session.verification_summary = ver
                _append_ev(events, "verification_summary", turn_id, ver)
                if on_event:
                    on_event(events[-1])
                return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("completed", "已完成并在全新洁净影子树重验，待独立四眼复核"), phase="awaiting_review")

            oai_tc_list = [
                {
                    "id": str(c.get("id") or f"call_{session.step_count}_{i}"),
                    "type": "function",
                    "function": {"name": str(c.get("name") or ""), "arguments": json.dumps(dict(c.get("arguments") or {}), ensure_ascii=False)},
                }
                for i, c in enumerate(calls)
            ]
            messages.append({"role": "assistant", "content": text_out or None, "tool_calls": oai_tc_list})
            for i, call in enumerate(calls):
                tname = str(call.get("name") or "")
                targs = call.get("arguments") if isinstance(call.get("arguments"), Mapping) else {}
                tc_id = oai_tc_list[i]["id"]
                sig = canonical_tool_signature(tname, targs)
                repeat_cnt = repeat_cnt + 1 if sig == last_sig else 1
                last_sig = sig
                if repeat_cnt >= lim.repeat_tool_call_stop:
                    return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("repeat_tool_call_stop", f"连续 {repeat_cnt} 次重复调用同一工具与参数：{tname}"), phase="stopped")

                _append_ev(events, "tool_call", turn_id, {"tool": tname, "arguments": dict(targs)})
                is_ok_cmd = bool(approved_command and tname == "sandbox_shell" and str(targs.get("command") or "").strip() == approved_command)
                try:
                    result = execute_tool_primitive(tname, targs, sandbox_dir=sb_dir, approved_command=is_ok_cmd)
                except HarnessError as exc:
                    result = {"ok": False, "error": str(exc), "code": exc.code}

                if tname == "sandbox_shell" and result.get("decision") == "prompt_user":
                    cleanup_sandbox = False
                    pid = f"perm_{uuid.uuid4().hex[:10]}"
                    session.pending_permission = {"permission_id": pid, "tool": tname, "command": str(result.get("command") or "")[:300], "reason": str(result.get("reason") or "")[:240], "status": "pending"}
                    _append_ev(events, "permission_request", turn_id, {**session.pending_permission, "messages_tail": messages[-6:]})
                    return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("awaiting_permission", str(result.get("reason") or "")), phase="awaiting_permission")

                if tname == "sandbox_shell" and result.get("timed_out"):
                    _append_ev(events, "tool_result", turn_id, {"tool": tname, "result": result})
                    return _finish_turn(data_dir, session, events, turn_id, TurnEndReason("outcome_unknown", "沙箱命令超时，按 R4 禁止自动重试"), phase="failed")

                _append_ev(events, "tool_result", turn_id, {"tool": tname, "result": result})
                messages.append({"role": "tool", "tool_call_id": tc_id, "name": tname, "content": json.dumps(result, ensure_ascii=False)[:6000]})
    finally:
        if cleanup_sandbox and sb_dir.exists():
            root = sb_dir.parent if sb_dir.parent.name.startswith("bandi-harness-") else (sb_dir if sb_dir.name.startswith("bandi-harness-") else None)
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)


def resume_after_permission(
    data_dir: Path, engagement_id: str, session_id: str, *, permission_id: str, decision: str, actor: str,
    note: str = "", base_url: str = "", api_key_env: str = "", env: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """人类现时裁决 PEP permission_request（批准后仅放行本次命令并续跑；拒绝则中止）。"""
    header = load_session_header(data_dir, engagement_id, session_id)
    if header is None:
        raise HarnessError("not_found", f"会话不存在：{session_id}")
    pending = header.get("pending_permission")
    if not isinstance(pending, dict) or pending.get("permission_id") != permission_id:
        raise HarnessError("invalid_state", "待审批 PEP 请求不存在或已处理")
    clean_dec = str(decision or "").strip().lower()
    if clean_dec not in ("approved", "denied"):
        raise HarnessError("invalid", "decision 必须是 approved 或 denied")

    events = load_session_transcript(data_dir, engagement_id, session_id)
    session = EngineSession.from_header(header, phase="running", pending_permission=None)
    cmd = str(pending.get("command") or "")
    _append_ev(events, "permission_resolved", f"perm_{permission_id}", {"permission_id": permission_id, "decision": clean_dec, "actor": actor, "note": str(note or "")[:300]})
    if clean_dec == "denied":
        return _finish_turn(data_dir, session, events, f"perm_{permission_id}", TurnEndReason("cancelled", f"人类拒绝高危命令：{cmd}"), phase="cancelled")

    sb_dir = Path(session.sandbox_dir).resolve()
    cmd_res = execute_tool_primitive("sandbox_shell", {"command": cmd}, sandbox_dir=sb_dir, approved_command=True)
    _append_ev(events, "tool_result", f"perm_{permission_id}", {"tool": "sandbox_shell", "result": cmd_res, "pep_approved_by": actor})
    if not base_url:
        return {"session": save_session_state(data_dir, session, events), "events": events, "command_result": cmd_res}

    src_ws = Path(session.source_workspace).resolve() if session.source_workspace else None
    baseline = patch_sandbox.snapshot_safe_workspace_tree(src_ws) if (src_ws and src_ws.is_dir()) else {}
    return run_harness_turn(
        data_dir, session, events, baseline_snapshot=baseline, base_url=base_url, api_key_env=api_key_env,
        initial_messages=[
            {"role": "user", "content": f"目标 AC：{session.ac_id}\n交付目标：{session.goal}"},
            {"role": "user", "content": f"[pep_approved_tool_result:sandbox_shell] {json.dumps(cmd_res, ensure_ascii=False)[:6000]}"},
        ],
        approved_command=cmd, env=env, opener=opener,
    )


def request_cancel(data_dir: Path, engagement_id: str, session_id: str, *, actor: str) -> dict[str, Any]:
    header = load_session_header(data_dir, engagement_id, session_id)
    if header is None:
        raise HarnessError("not_found", f"会话不存在：{session_id}")
    events = load_session_transcript(data_dir, engagement_id, session_id)
    next_phase = "cancelling" if header.get("phase") in ("running", "awaiting_permission") else str(header.get("phase") or "cancelled")
    session = EngineSession.from_header(header, phase=next_phase, cancel_requested=True)
    _append_ev(events, "artifact_delta", "cancel", {"cancel_requested_by": actor, "message": "正在申请取消，等待执行环安全停机"})
    return {"session": save_session_state(data_dir, session, events), "status_text": "正在申请取消"}
