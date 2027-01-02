"""原生 FastAPI Bandi Harness 路由（v4.6.0 · 轨道 1 主权执行核 HTTP/SSE 接口）。

设计边界：
- 仅在 `portal_only=False` 时由 `v2/fde/asgi_app.py` 挂载（零改动 `http_app.py` / `fde_routes.py`）；
- 工作区参数 100% 经 `fde_routes_v20._resolve_http_jailed_dir` 路径囚禁，绝不信任任意宿主机绝对路径；
- 操作员身份强制绑定 `deps.authenticated_actor_identity(actor)`，绝不信任请求体伪造；
- SSE 端点 `.../stream` 仅读取 BlobStore 验真事件流并随终态/draining 立即退出，零热 KV 膨胀。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from typing import Any, AsyncIterator
import uuid

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from v2.console import fde_routes_common as common_mod
from v2.console import fde_routes_v20 as fde_v20
from v2.fde import store as fde_store_mod
from v2.fde import team_auth as team_auth_mod
from v2.harness import (
    DEFAULT_LIMITS,
    HARNESS_TOOL_PRIMITIVES,
    EngineSession,
    HarnessError,
    HarnessLimits,
    bandi_sense,
    fork_session_checkpoint,
    list_session_headers,
    load_session_header,
    load_session_transcript,
    request_cancel,
    resume_after_permission,
    run_harness_turn,
    start_harness_session,
)
from v2.harness.sandbox_pep import prepare_isolated_sandbox
from v2.harness.session_store import save_session_state

from . import deps

router = APIRouter(prefix="/api/fde", tags=["fde-harness"])

_HARNESS_HTTP_STATUS: dict[str, int] = {
    "invalid": 400,
    "invalid_track": 400,
    "unknown_engine": 400,
    "invalid_workspace": 400,
    "invalid_state": 409,
    "already_promoted": 409,
    "already_exists": 409,
    "acp_session_unavailable": 409,
    "acp_closed": 409,
    "verification_not_passed": 409,
    "blind_review_not_approved": 409,
    "missing_artifact": 409,
    "missing_file_hashes": 409,
    "recursion_depth_exceeded": 409,
    "same_family_forbidden": 409,
    "no_artifact_to_review": 409,
    "unsafe_workspace": 403,
    "egress_blocked": 403,
    "pep_denied": 403,
    "sod_violation": 403,
    "sod_approval_required": 403,
    "not_found": 404,
    "integrity_error": 409,
    "header_too_large": 413,
    "provider_error": 502,
    "outcome_unknown": 504,
}
_TERMINAL_PHASES: frozenset[str] = frozenset(
    {"awaiting_review", "awaiting_permission", "promoted", "stopped", "cancelled", "failed"}
)


def _harness_status(code: str) -> int:
    return _HARNESS_HTTP_STATUS.get(code, common_mod.FDE_WRITE_HTTP_STATUS.get(code, 400))


def _load_consistent_session(
    data_dir: Path, engagement_id: str, session_id: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """容忍运行期 transcript Blob 与 header JSON 间的毫秒级落盘窗口（真篡改经重试后仍 100% fail-closed）。"""
    for attempt in range(4):
        hdr = load_session_header(data_dir, engagement_id, session_id)
        if hdr is None:
            return None, []
        try:
            evs = load_session_transcript(data_dir, engagement_id, session_id)
            fresh_hdr = load_session_header(data_dir, engagement_id, session_id) or hdr
            return fresh_hdr, evs
        except HarnessError as exc:
            if exc.code != "integrity_error" or attempt >= 3:
                raise
            time.sleep(0.03 * (attempt + 1))
    raise HarnessError("integrity_error", "会话事件流快照一致性校验失败")


def _resolve_workspace_opt(data_dir: Path, engagement_id: str, raw_workspace: Any) -> Path | None:
    return fde_v20._resolve_http_jailed_dir(
        Path(data_dir),
        engagement_id,
        raw_workspace,
        allow_empty=True,
        err_cls=HarnessError,
    )


@router.get(
    "/engagements/{engagement_id}/harness/sense",
    summary="只读探测目标工作区的语言栈、非代码套件与推荐验证范围（bandi_sense）",
)
async def harness_sense_route(
    engagement_id: str,
    request: Request,
    workspace: str = Query(default="", description="白名单工作区标识或项目相对子目录"),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)

    def _run() -> dict[str, Any]:
        ws = _resolve_workspace_opt(Path(app.data_dir), engagement_id, workspace)
        return {
            "engagement_id": engagement_id,
            "workspace_ref": str(workspace or ""),
            "sense": bandi_sense(ws),
            "default_limits": DEFAULT_LIMITS.as_dict(),
            "tool_primitives": list(HARNESS_TOOL_PRIMITIVES),
        }

    try:
        payload = await anyio.to_thread.run_sync(_run)
    except HarnessError as exc:
        return deps.fde_error_response(request, _harness_status(exc.code), exc.code, str(exc))
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/engagements/{engagement_id}/harness/engines",
    summary="探测本机已安装的轨道 1/2 执行引擎并按项目密级与出口策略返回逐项可用性",
)
async def list_harness_engines_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    from v2.harness_track2 import probe_track2_engines

    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        engines = await anyio.to_thread.run_sync(lambda: probe_track2_engines(Path(app.data_dir), engagement_id))
    except (HarnessError, ValueError) as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        return deps.fde_error_response(request, _harness_status(code), code, str(exc))
    return deps.fde_json_response(request, 200, {"engagement_id": engagement_id, "engines": engines})


@router.get(
    "/engagements/{engagement_id}/harness/sessions",
    summary="列出项目下的全部 Harness 会话紧凑头（单条严格 < 4 KiB）",
)
async def list_harness_sessions_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    try:
        sessions = await anyio.to_thread.run_sync(lambda: list_session_headers(Path(app.data_dir), engagement_id))
    except (HarnessError, ValueError) as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        return deps.fde_error_response(request, _harness_status(code), code, str(exc))
    return deps.fde_json_response(request, 200, {"sessions": sessions, "count": len(sessions)})


@router.get(
    "/engagements/{engagement_id}/harness/sessions/{session_id}",
    summary="查看单个 Harness 会话详情与 BlobStore SHA-256 验真事件流",
)
async def get_harness_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)

    def _load() -> dict[str, Any]:
        from v2.harness_track2 import has_active_acp_session

        hdr, events = _load_consistent_session(Path(app.data_dir), engagement_id, session_id)
        if hdr is None:
            raise HarnessError("not_found", f"Harness 会话不存在：{session_id}")
        return {"session": hdr, "events": events, "acp_active": has_active_acp_session(session_id)}

    try:
        payload = await anyio.to_thread.run_sync(_load)
    except (HarnessError, ValueError) as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        return deps.fde_error_response(request, _harness_status(code), code, str(exc))
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/stream",
    summary="实时 SSE 订阅 Harness 会话事件流（支持 after_seq 断点续传与终态自动关闭）",
)
async def stream_harness_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    once: bool = Query(default=False),
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    rt = deps.get_runtime_state(request)

    hdr = await anyio.to_thread.run_sync(lambda: load_session_header(Path(app.data_dir), engagement_id, session_id))
    if hdr is None:
        return deps.fde_error_response(request, 404, "not_found", f"Harness 会话不存在：{session_id}")

    async def _gen() -> AsyncIterator[bytes]:
        cursor = int(after_seq)
        ticks = 0
        while True:
            if await request.is_disconnected() or getattr(rt, "draining", False):
                return
            try:
                cur_hdr, evs = await anyio.to_thread.run_sync(
                    lambda: _load_consistent_session(Path(app.data_dir), engagement_id, session_id)
                )
            except (HarnessError, ValueError):
                yield b'event: error\ndata: {"code":"stream_read_error"}\n\n'
                return
            if cur_hdr is None:
                return
            for ev in evs:
                seq = int(ev.get("seq") or 0)
                if seq > cursor:
                    cursor = seq
                    kind = str(ev.get("kind") or "event")
                    body = json.dumps(ev, ensure_ascii=False)
                    yield f"id: {seq}\nevent: {kind}\ndata: {body}\n\n".encode("utf-8")
            phase = str(cur_hdr.get("phase") or "")
            if once or phase in _TERMINAL_PHASES:
                snap = json.dumps({"phase": phase, "session_id": session_id, "turn_end_reason": cur_hdr.get("turn_end_reason")}, ensure_ascii=False)
                yield f"event: session_state\ndata: {snap}\n\n".encode("utf-8")
                return
            ticks += 1
            if ticks % 20 == 0:
                yield b": keepalive\n\n"
            await asyncio.sleep(0.2)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store, no-cache",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/engagements/{engagement_id}/harness/sessions",
    summary="启动受控 Bandi Harness 会话（支持同步验真或后台异步流式运行）",
)
async def start_harness_session_route(
    engagement_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=256 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.start"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)
    run_sync = fde_v20._parse_bool(data.get("run_sync"), default=False)

    def _start() -> tuple[int, dict[str, Any]]:
        wlog = app.get_write_log()
        entry_id = wlog.append(
            action,
            actor=actor.actor_label,
            target={"engagement_id": engagement_id[:120], "ac_id": str(data.get("ac_id") or "")[:64]},
            result=deps._WRITE_LOG_MODULE.RESULT_STARTED,
        )
        try:
            ac_id = str(data.get("ac_id") or "").strip()
            goal = str(data.get("goal") or "").strip()
            engine = str(data.get("engine") or "builtin").strip().lower() or "builtin"
            base_url = str(data.get("base_url") or "").strip()
            model = str(data.get("model") or "").strip()
            if not ac_id or not goal:
                raise HarnessError("invalid", "ac_id 与 goal 不能为空")
            ws = _resolve_workspace_opt(Path(app.data_dir), engagement_id, data.get("workspace"))
            track = str(data.get("artifact_track") or "code_patch").strip().lower()
            provider_kind = str(data.get("provider_kind") or "openai_compat").strip().lower()
            api_key_env = str(data.get("api_key_env") or "").strip()
            limits = data.get("limits") if isinstance(data.get("limits"), dict) else None
            allow_tests = fde_v20._parse_bool(data.get("allow_test_file_edits"), default=False)
            run_docker = fde_v20._parse_bool(data.get("run_docker_tests"), default=False)
            docker_runner = str(data.get("docker_runner") or "unittest").strip() or "unittest"
            noncode_suite = str(data.get("noncode_suite_rel") or "").strip()

            if engine != "builtin":
                from v2.fde import egress_guard as fde_egress
                from v2.harness_track2 import check_recursion_depth, get_engine_spec, run_track2_session

                spec = get_engine_spec(engine)
                transport = str(data.get("transport") or "stream_cli").strip().lower() or "stream_cli"
                if transport not in ("stream_cli", "acp_stdio"):
                    raise HarnessError("invalid", f"不支持的 transport：{transport!r}")
                if transport == "acp_stdio" and spec.engine_id != "agy":
                    raise HarnessError("invalid", f"引擎 {spec.engine_id} 仅支持 stream_cli，不支持 acp_stdio")
                check_recursion_depth()
                if spec.requires_cloud_egress:
                    try:
                        fde_egress.enforce_egress(Path(app.data_dir), engagement_id, channel="external_llm", target_url=spec.cloud_probe_url)
                    except fde_egress.EgressGuardError as exc:
                        raise HarnessError("egress_blocked", f"轨道 2 引擎 {spec.engine_id} 被出口策略阻断：{exc}") from exc
                timeout_s = float((limits or {}).get("max_wall_seconds") or 240.0)
                if run_sync:
                    res = run_track2_session(
                        Path(app.data_dir), engagement_id, engine_id=spec.engine_id, ac_id=ac_id, goal=goal,
                        actor=actor_id, artifact_track=track, model=model, workspace=ws, timeout_s=timeout_s,
                        allow_key_env=api_key_env, allow_test_file_edits=allow_tests,
                        run_docker_tests=run_docker, docker_runner=docker_runner, noncode_suite_rel=noncode_suite,
                        transport=transport,
                    )
                    deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"session_id": res["session"]["session_id"], "engine": spec.engine_id, "transport": transport, "phase": res["session"]["phase"]})
                    return 201, res

                eid = fde_store_mod.validate_safe_id(engagement_id, "engagement_id")
                clean_ac = fde_store_mod.validate_safe_id(ac_id, "ac_id")
                sid = f"hses_{uuid.uuid4().hex[:12]}"
                lim_t2 = HarnessLimits(max_wall_seconds=max(15.0, min(900.0, timeout_s)))
                init_sess = EngineSession(
                    session_id=sid, engagement_id=eid, ac_id=clean_ac, goal=goal, actor=actor_id,
                    artifact_track=track, provider_kind=f"track2:{spec.engine_id}", model=str(model or (f"{spec.engine_id}:{transport}" if transport == "acp_stdio" else spec.engine_id)),
                    phase="running", workspace_mode="sanitized_clone", sandbox_dir="",
                    source_workspace=str(ws) if ws else "", limits=lim_t2.as_dict(),
                )
                init_events: list[dict[str, Any]] = []
                hdr = save_session_state(Path(app.data_dir), init_sess, init_events)

                def _bg_t2() -> None:
                    try:
                        run_track2_session(
                            Path(app.data_dir), engagement_id, engine_id=spec.engine_id, ac_id=ac_id, goal=goal,
                            actor=actor_id, artifact_track=track, model=model, workspace=ws, timeout_s=timeout_s,
                            allow_key_env=api_key_env, allow_test_file_edits=allow_tests,
                            run_docker_tests=run_docker, docker_runner=docker_runner, noncode_suite_rel=noncode_suite,
                            session_id=sid, transport=transport,
                        )
                    except Exception:
                        pass

                threading.Thread(target=_bg_t2, name=f"bandi-track2-{sid}", daemon=True).start()
                deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"session_id": sid, "engine": spec.engine_id, "transport": transport, "phase": "running"})
                return 202, {"session": hdr, "events": init_events}

            if not base_url or not model:
                raise HarnessError("invalid", "内置轨道 1 引擎必须提供 base_url 与 model")

            if run_sync:
                res = start_harness_session(
                    Path(app.data_dir),
                    engagement_id,
                    ac_id=ac_id,
                    goal=goal,
                    actor=actor_id,
                    artifact_track=track,
                    provider_kind=provider_kind,
                    base_url=base_url,
                    model=model,
                    api_key_env=api_key_env,
                    workspace=ws,
                    limits=limits,
                    allow_test_file_edits=allow_tests,
                    run_docker_tests=run_docker,
                    docker_runner=docker_runner,
                    noncode_suite_rel=noncode_suite,
                )
                deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"session_id": res["session"]["session_id"], "phase": res["session"]["phase"]})
                return 201, res

            # 异步后台执行：先同步建隔离沙箱并落盘 running 初始头，立返 202 供前端挂 SSE
            eid = fde_store_mod.validate_safe_id(engagement_id, "engagement_id")
            clean_ac = fde_store_mod.validate_safe_id(ac_id, "ac_id")
            sid = f"hses_{uuid.uuid4().hex[:12]}"
            lim = HarnessLimits.from_mapping(limits)
            sb_pack = prepare_isolated_sandbox(data_dir=Path(app.data_dir), engagement_id=eid, session_id=sid, source_workspace=ws, base_url=base_url)
            session = EngineSession(
                session_id=sid, engagement_id=eid, ac_id=clean_ac, goal=goal, actor=actor_id,
                artifact_track=track, provider_kind=provider_kind, model=model, phase="running",
                workspace_mode=sb_pack["workspace_mode"], sandbox_dir=sb_pack["sandbox_dir"],
                source_workspace=str(ws) if ws else "", limits=lim.as_dict(),
            )
            init_events: list[dict[str, Any]] = []
            hdr = save_session_state(Path(app.data_dir), session, init_events)

            def _bg() -> None:
                try:
                    run_harness_turn(
                        Path(app.data_dir), session, init_events,
                        baseline_snapshot=sb_pack["baseline_snapshot"], base_url=base_url,
                        api_key_env=api_key_env, allow_test_file_edits=allow_tests,
                        run_docker_tests=run_docker, docker_runner=docker_runner,
                        noncode_suite_rel=noncode_suite,
                    )
                except Exception:
                    pass

            threading.Thread(target=_bg, name=f"bandi-harness-{sid}", daemon=True).start()
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"session_id": sid, "phase": "running"})
            return 202, {"session": hdr, "events": init_events}
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    status_code, payload = await anyio.to_thread.run_sync(_start)
    return deps.fde_json_response(request, status_code, payload)


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/permission",
    summary="人类现时审批或拒绝待决的 PEP 命令执行请求",
)
async def resolve_harness_permission_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=64 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.permission"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)

    def _resolve() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            from v2.harness_track2 import has_pending_acp_permission, resolve_acp_permission

            pid = str(data.get("permission_id") or "").strip()
            if has_pending_acp_permission(pid):
                res = resolve_acp_permission(
                    Path(app.data_dir),
                    engagement_id,
                    session_id,
                    permission_id=pid,
                    decision=str(data.get("decision") or "").strip(),
                    actor=actor_id,
                    note=str(data.get("note") or ""),
                )
            else:
                res = resume_after_permission(
                    Path(app.data_dir),
                    engagement_id,
                    session_id,
                    permission_id=pid,
                    decision=str(data.get("decision") or "").strip(),
                    actor=actor_id,
                    note=str(data.get("note") or ""),
                    base_url=str(data.get("base_url") or "").strip(),
                    api_key_env=str(data.get("api_key_env") or "").strip(),
                )
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"phase": (res.get("session") or {}).get("phase")})
            return res
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    payload = await anyio.to_thread.run_sync(_resolve)
    return deps.fde_json_response(request, 200, payload)


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/checkpoint-fork",
    summary="从指定事件序号 Append-Only 派生新 Harness 检查点会话（禁止破坏性原地回滚）",
)
async def fork_harness_checkpoint_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=32 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.checkpoint_fork"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)

    def _fork() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            seq = fde_v20._parse_int(data.get("checkpoint_seq"), "checkpoint_seq", default=0, low=0, high=100_000, err_cls=HarnessError)
            res = fork_session_checkpoint(Path(app.data_dir), engagement_id, session_id, seq, actor=actor_id, note=str(data.get("note") or ""))
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"child_session_id": res["session"]["session_id"]})
            return res
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    payload = await anyio.to_thread.run_sync(_fork)
    return deps.fde_json_response(request, 201, payload)


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/cancel",
    summary="申请中止正在运行的 Harness 会话（诚实返回正在申请取消）",
)
async def cancel_harness_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)
    action = "fde.harness.cancel"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)

    def _cancel() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            res = request_cancel(Path(app.data_dir), engagement_id, session_id, actor=actor_id)
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"phase": res["session"]["phase"]})
            return res
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    payload = await anyio.to_thread.run_sync(_cancel)
    return deps.fde_json_response(request, 200, payload)


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/blind-review",
    summary="调用异构只读轨道 2 引擎对洁净影子树 Diff 执行跨家族真盲审（同家族自审硬拒）",
)
async def blind_review_harness_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.harness_track2 import run_track2_blind_review

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=32 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.blind_review"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)

    def _review() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            res = run_track2_blind_review(
                Path(app.data_dir),
                engagement_id,
                session_id,
                reviewer_engine=str(data.get("reviewer_engine") or "").strip(),
                actor=actor_id,
                model=str(data.get("model") or "").strip(),
                timeout_s=float(data.get("timeout_s") or 180.0),
                allow_key_env=str(data.get("api_key_env") or "").strip(),
            )
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"reviewer_engine": res["blind_review"]["reviewer_engine"], "verdict": res["blind_review"]["verdict"]})
            return res
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    payload = await anyio.to_thread.run_sync(_review)
    return deps.fde_json_response(request, 200, payload)


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/promote",
    summary="独立四眼复核人将已验真 Harness 会话晋升为正式 Evidence（严禁同人自批）",
)
async def promote_harness_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.fde import harness_bridge

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=32 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.promote"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)

    def _promote() -> dict[str, Any]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            res = harness_bridge.promote_harness_session_to_evidence(
                Path(app.data_dir),
                engagement_id,
                session_id,
                reviewer_actor=actor_id,
                comment=str(data.get("comment") or ""),
                evidence_id=str(data.get("evidence_id") or ""),
                visibility=str(data.get("visibility") or "internal"),
            )
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"evidence_id": res["evidence"]["evidence_id"], "signoff_event_id": res["signoff_event_id"]})
            return res
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    payload = await anyio.to_thread.run_sync(_promote)
    return deps.fde_json_response(request, 200, payload)


@router.get(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/patch-pack",
    summary="从已四眼晋升的 code_patch Harness 会话导出离线防篡改补丁交接包 ZIP",
)
async def download_harness_patch_pack_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_read_actor),
) -> Response:
    from v2.fde import harness_bridge

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    app = deps.get_fde_app(request)

    def _export() -> dict[str, Any]:
        return harness_bridge.export_harness_session_patch_pack(Path(app.data_dir), engagement_id, session_id)

    try:
        res = await anyio.to_thread.run_sync(_export)
    except (HarnessError, ValueError) as exc:
        code = str(getattr(exc, "code", "invalid") or "invalid")
        return deps.fde_error_response(request, _harness_status(code), code, str(exc))
    return Response(
        content=res["zip_bytes"],
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{res["filename"]}"',
            "X-Bandi-Pack-Sha256": str(res["zip_sha256"]),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/engagements/{engagement_id}/harness/sessions/{session_id}/followup",
    summary="向活跃 agy ACP 热会话发起同沙箱多轮追问（每轮结束全新洁净影子树重验）",
)
async def followup_acp_session_route(
    engagement_id: str,
    session_id: str,
    request: Request,
    actor: team_auth_mod.ActorContext = Depends(deps.resolve_write_actor),
) -> Response:
    from v2.harness_track2 import has_active_acp_session, run_acp_followup

    if not fde_v20._is_safe_segment(engagement_id) or not fde_v20._is_safe_segment(session_id):
        return deps.fde_error_response(request, 400, "invalid", "engagement_id 或 session_id 非法")
    deps.check_engagement_scope(actor, engagement_id)
    data = await deps.read_json_body_bounded(request, max_bytes=64 * 1024)
    app = deps.get_fde_app(request)
    action = "fde.harness.followup"
    started = time.monotonic()
    actor_id = deps.authenticated_actor_identity(actor)
    run_sync = fde_v20._parse_bool(data.get("run_sync"), default=True)

    def _followup() -> tuple[int, dict[str, Any]]:
        wlog = app.get_write_log()
        entry_id = wlog.append(action, actor=actor.actor_label, target={"engagement_id": engagement_id, "session_id": session_id}, result=deps._WRITE_LOG_MODULE.RESULT_STARTED)
        try:
            goal = str(data.get("goal") or "").strip()
            if not goal:
                raise HarnessError("invalid", "追问指令 goal 不能为空")
            timeout_s = float(data.get("timeout_s") or 240.0)
            allow_tests = fde_v20._parse_bool(data.get("allow_test_file_edits"), default=False)
            run_docker = fde_v20._parse_bool(data.get("run_docker_tests"), default=False)
            docker_runner = str(data.get("docker_runner") or "unittest").strip() or "unittest"
            noncode_suite = str(data.get("noncode_suite_rel") or "").strip()

            if run_sync:
                res = run_acp_followup(
                    Path(app.data_dir), engagement_id, session_id, goal=goal, actor=actor_id,
                    timeout_s=timeout_s, allow_test_file_edits=allow_tests,
                    run_docker_tests=run_docker, docker_runner=docker_runner, noncode_suite_rel=noncode_suite,
                )
                deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"phase": res["session"]["phase"]})
                return 200, res

            if not has_active_acp_session(session_id):
                raise HarnessError("acp_session_unavailable", "活跃 agy ACP 热会话不存在或已空闲释放，请发起新会话或从检查点派生")
            hdr = load_session_header(Path(app.data_dir), engagement_id, session_id)
            if hdr is None:
                raise HarnessError("not_found", f"会话不存在：{session_id}")
            if str(hdr.get("phase") or "") == "promoted":
                raise HarnessError("already_promoted", "会话已晋升为正式证据，不可在原会话继续追问修改")

            def _bg_fu() -> None:
                try:
                    run_acp_followup(
                        Path(app.data_dir), engagement_id, session_id, goal=goal, actor=actor_id,
                        timeout_s=timeout_s, allow_test_file_edits=allow_tests,
                        run_docker_tests=run_docker, docker_runner=docker_runner, noncode_suite_rel=noncode_suite,
                    )
                except Exception:
                    pass

            threading.Thread(target=_bg_fu, name=f"bandi-acp-fu-{session_id[-6:]}", daemon=True).start()
            deps.finish_write_log_sync(app, entry_id, action, actor, started, deps._WRITE_LOG_MODULE.RESULT_OK, None, after={"phase": "running"})
            return 202, {"session": {**hdr, "phase": "running"}, "accepted": True}
        except (HarnessError, ValueError) as exc:
            code = str(getattr(exc, "code", "invalid") or "invalid")
            deps.finish_write_log_sync(app, entry_id, action, actor, started, "error", code)
            raise deps.NativeHttpError(_harness_status(code), code, str(exc)) from None

    status_code, payload = await anyio.to_thread.run_sync(_followup)
    return deps.fde_json_response(request, status_code, payload)
