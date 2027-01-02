"""轨道 2 受控子进程调度器：Windows 进程树防挂死哨兵、凭据隔离、R4/R6 流解析与洁净影子树重验。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from v2.fde import egress_guard, store as fde_store
from v2.harness.abi import ARTIFACT_TRACKS, EngineSession, HarnessError, HarnessEvent, HarnessLimits, TurnEndReason, utc_now_iso
from v2.harness.loop import _build_pinned_context, _verify_in_fresh_shadow
from v2.harness.sandbox_pep import prepare_isolated_sandbox
from v2.harness.session_store import load_session_header, save_session_state

from .registry import TRACK2_DEPTH_ENV, TRACK2_MAX_DEPTH, build_engine_command, get_engine_spec

#: 轨道 2 允许外部 CLI 使用的宿主机基础系统与登录态目录变量（物理剥离无关 API Key/Token）。
TRACK2_SAFE_ENV_KEYS: tuple[str, ...] = (
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
    "LANG", "LC_ALL", "PYTHONUTF8", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "NODE_USE_ENV_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "DSH_HOME", "DSH_DATA_DIR", "CODEX_HOME", "CLAUDE_CONFIG_DIR",
    "GEMINI_CLI_HOME", "ANTIGRAVITY_HOME",
)
_BLOCKED_KEY_SUBSTRINGS: tuple[str, ...] = (
    "API_KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "BANDI_MASTER", "BANDI_CONSOLE", "AWS_", "AZURE_",
)
TASK_PROMPT_FILENAME = ".bandi-track2-task.md"


def check_recursion_depth(env: Mapping[str, str] | None = None) -> int:
    raw = str((os.environ if env is None else env).get(TRACK2_DEPTH_ENV) or "0").strip()
    try:
        depth = int(raw) if raw else 0
    except ValueError:
        depth = TRACK2_MAX_DEPTH
    if depth >= TRACK2_MAX_DEPTH:
        raise HarnessError("recursion_depth_exceeded", f"轨道 2 防套娃深度闸触发（{TRACK2_DEPTH_ENV}={depth} >= {TRACK2_MAX_DEPTH}）")
    return depth


def build_track2_env(
    base_env: Mapping[str, str] | None = None,
    *,
    allow_key_env: str = "",
) -> dict[str, str]:
    """构造隔离环境：保留引擎自身登录态目录，剥离宿主机无关 API Key/Token 并递增防套娃深度。"""
    source = os.environ if base_env is None else base_env
    depth = check_recursion_depth(source)
    clean: dict[str, str] = {
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        TRACK2_DEPTH_ENV: str(depth + 1),
    }
    for k in TRACK2_SAFE_ENV_KEYS:
        val = source.get(k)
        if val and not any(bad in k.upper() for bad in _BLOCKED_KEY_SUBSTRINGS):
            clean[k] = str(val)
    opt_key = str(allow_key_env or "").strip()
    if opt_key and opt_key in source and source[opt_key]:
        clean[opt_key] = str(source[opt_key])
    return clean


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Windows/POSIX 跨平台强杀整棵子进程树，彻底防止 cmd/node/agy 孤儿驻留。"""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _extract_tokens(usage: Any) -> int:
    if not isinstance(usage, Mapping):
        return 0
    total = usage.get("total_tokens") or usage.get("totalTokens")
    if total:
        return int(total)
    inp = int(usage.get("input_tokens") or usage.get("inputTokens") or 0)
    out = int(usage.get("output_tokens") or usage.get("outputTokens") or 0)
    return inp + out


def _reason_error_detail(reason: Any) -> str:
    if not isinstance(reason, Mapping):
        return ""
    if str(reason.get("kind") or "").lower() != "error":
        return ""
    err = reason.get("error")
    if isinstance(err, Mapping):
        return str(err.get("message") or err.get("code") or "protocol_error")[:400]
    return str(reason.get("detail") or err or "protocol_error")[:400]


def parse_stream_event(engine_id: str, raw_line: str) -> dict[str, Any] | None:
    """将 4 大引擎的 NDJSON 行归一为轻量结构化事件（含 agy step_update / dsh reason.kind=error 协议判错）。"""
    line = str(raw_line or "").strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return {"kind": "thought_chunk", "text": line[:1200], "done": False, "tokens": 0}
    if not isinstance(obj, dict):
        return None

    etype = str(obj.get("type") or obj.get("event") or "").lower()
    if etype == "thinking":
        return None
    tokens = _extract_tokens(obj.get("usage"))
    err_detail = _reason_error_detail(obj.get("reason"))

    # agy 嵌套 step_update（工具调用 / 文本增量 / 分步用量）
    if etype == "step_update" and isinstance(obj.get("step_update"), Mapping):
        su = obj["step_update"]
        st = str(su.get("step_type") or "").lower()
        su_tok = _extract_tokens(su.get("usage"))
        if st == "tool" and str(su.get("state") or "").upper() == "DONE":
            return {"kind": "tool_call", "tool": str(su.get("tool_name") or "tool")[:80], "text": "", "done": False, "tokens": su_tok}
        delta = str(su.get("text_delta") or "")
        if delta or su_tok:
            return {"kind": "thought_chunk", "text": delta[:2000], "done": False, "tokens": su_tok}
        return None

    # dsh/status 的 turn_end 协议错误识别（严守 R6：只看协议层 reason.kind）
    if etype == "status" and err_detail:
        return {"kind": "thought_chunk", "text": "", "done": True, "tokens": tokens, "is_error": True, "error_detail": err_detail}

    # 终态事件识别（agy/claude: result; codex: turn.completed; dsh: final / run.completed）
    if etype in ("result", "turn.completed", "run.completed", "done", "final", "session.completed"):
        res_obj = obj.get("result")
        if isinstance(res_obj, Mapping):
            res_text = str(res_obj.get("response") or res_obj.get("text") or "")
            st = str(res_obj.get("status") or "").upper()
            is_err = bool(obj.get("is_error")) or (bool(st) and st not in ("SUCCESS", "OK")) or bool(err_detail)
            detail = err_detail or (str(res_obj.get("error") or st) if is_err else "")
        else:
            res_text = str(res_obj or obj.get("text") or obj.get("message") or obj.get("output") or "")
            is_err = bool(obj.get("is_error")) or bool(err_detail)
            detail = err_detail or (res_text[:300] if is_err else "")
        return {"kind": "thought_chunk", "text": res_text[:2000], "done": True, "tokens": tokens, "is_error": is_err, "error_detail": detail}

    # 工具事件识别
    if "tool" in etype or obj.get("tool_name") or obj.get("tool"):
        tname = str(obj.get("tool_name") or obj.get("tool") or etype)
        return {"kind": "tool_call", "tool": tname[:80], "text": json.dumps(obj, ensure_ascii=False)[:600], "done": False, "tokens": tokens}

    # 文本增量（claude assistant, codex item.completed, dsh text/delta）
    text = ""
    if isinstance(obj.get("text"), str):
        text = obj["text"]
    elif isinstance(obj.get("delta"), str):
        text = obj["delta"]
    elif isinstance(obj.get("delta"), Mapping) and isinstance(obj["delta"].get("text"), str):
        text = str(obj["delta"]["text"])
    elif isinstance(obj.get("item"), Mapping):
        item = obj["item"]
        text = str(item.get("text") or item.get("command") or "")
    elif isinstance(obj.get("message"), Mapping):
        content = obj["message"].get("content")
        if isinstance(content, list):
            text = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, Mapping) and b.get("text"))
        elif isinstance(content, str):
            text = content
    if text or tokens:
        return {"kind": "thought_chunk", "text": text[:2000], "done": False, "tokens": tokens}
    return None


def execute_managed_cli(
    argv: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    stdin_text: str,
    timeout_s: float,
    engine_id: str,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """带独立 stdout/stderr 读取线程、实时事件回调与 Windows 进程树防挂死/协作取消哨兵（严守 R4/R6）。"""
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": dict(env),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.PIPE,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"timed_out": False, "cancelled": False, "exit_code": 127, "parsed_events": [], "final_text": "", "total_tokens": 0, "saw_done": False, "saw_err_event": False, "error_detail": "", "exec_error": f"{type(exc).__name__}: {exc}"}

    parsed_events: list[dict[str, Any]] = []
    text_chunks: list[str] = []
    terminal_text = ""
    saw_done = False
    saw_err_event = False
    error_detail = ""
    total_tokens = 0

    def _read_stdout() -> None:
        nonlocal terminal_text, saw_done, saw_err_event, error_detail, total_tokens
        assert proc.stdout is not None
        for raw_b in proc.stdout:
            ev = parse_stream_event(engine_id, raw_b.decode("utf-8", errors="replace"))
            if ev is None:
                continue
            if ev.get("tokens"):
                total_tokens = (total_tokens + int(ev["tokens"])) if engine_id == "agy" else max(total_tokens, int(ev["tokens"]))
            if ev.get("done"):
                saw_done = True
                if ev.get("text"):
                    terminal_text = str(ev["text"])
            if ev.get("is_error"):
                saw_err_event = True
                if ev.get("error_detail"):
                    error_detail = str(ev["error_detail"])[:400]
            if ev.get("text"):
                text_chunks.append(str(ev["text"]))
            if len(parsed_events) < 200:
                parsed_events.append(ev)
                if on_event is not None:
                    try:
                        on_event(ev)
                    except Exception:
                        pass

    def _drain_diag() -> None:
        assert proc.stderr is not None
        while proc.stderr.read(8192):
            pass

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_diag = threading.Thread(target=_drain_diag, daemon=True)
    t_out.start()
    t_diag.start()

    try:
        if proc.stdin is not None:
            if stdin_text:
                proc.stdin.write(stdin_text.encode("utf-8"))
            proc.stdin.close()
    except OSError:
        pass

    timed_out = False
    cancelled = False
    deadline = time.monotonic() + max(5.0, float(timeout_s))
    exit_code = -1
    while True:
        rc = proc.poll()
        if rc is not None:
            exit_code = int(rc)
            break
        if should_cancel is not None and should_cancel():
            cancelled = True
            _kill_process_tree(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_process_tree(proc)
            break
        time.sleep(0.25)

    t_out.join(timeout=3.0)
    t_diag.join(timeout=2.0)
    return {
        "timed_out": timed_out, "cancelled": cancelled, "exit_code": exit_code, "parsed_events": parsed_events,
        "final_text": (terminal_text or "\n".join(c for c in text_chunks if c))[-6000:], "total_tokens": total_tokens,
        "saw_done": saw_done, "saw_err_event": saw_err_event, "error_detail": error_detail, "exec_error": "",
    }


def _append_ev(events: list[dict[str, Any]], kind: str, turn_id: str, data: Mapping[str, Any]) -> None:
    events.append(HarnessEvent(seq=len(events) + 1, ts=utc_now_iso(), kind=kind, turn_id=turn_id, data=dict(data)).as_dict())


def _fail_turn(data_dir: Path, session: EngineSession, events: list[dict[str, Any]], turn_id: str, kind: str, detail: str, *, phase: str = "failed", elapsed_s: float = 0.0, cancelled: bool = False) -> dict[str, Any]:
    reason = TurnEndReason(kind, detail, retryable=False)
    session.phase, session.turn_end_reason = phase, reason.as_dict()
    if cancelled:
        session.cancel_requested = True
    _append_ev(events, "turn_end", turn_id, {"reason": reason.as_dict(), "elapsed_s": elapsed_s})
    return {"session": save_session_state(Path(data_dir), session, events), "events": events}


def _finish_shadow_verify(
    data_dir: Path, session: EngineSession, events: list[dict[str, Any]], *,
    turn_id: str, source_workspace: Path | None, sandbox_dir: Path, baseline: Mapping[str, str],
    allow_test_file_edits: bool, run_docker_tests: bool, docker_runner: str, noncode_suite_rel: str,
    builder_family: str, transport: str, detail: str, elapsed_s: float, env: Mapping[str, str] | None,
    extra_turn_end: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """零信用继承送入全新洁净影子树重验并落盘 artifact_delta / verification_summary / awaiting_review。"""
    ver = _verify_in_fresh_shadow(
        data_dir=Path(data_dir), engagement_id=session.engagement_id, artifact_track=session.artifact_track,
        source_workspace=source_workspace, sandbox_dir=sandbox_dir, baseline=baseline,
        allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
        docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, env=env,
    )
    diff_blob = str(ver.pop("_unified_diff", "") or "")
    file_hashes, diff_stats = ver.pop("_file_hashes", None) or {}, ver.pop("_diff_stats", None) or {}
    t0_rep, t1_rep = ver.pop("_tier0_report", None) or {}, ver.pop("_tier1_report", None)
    if diff_blob:
        _append_ev(events, "artifact_delta", turn_id, {
            "patch_sha256": ver.get("patch_sha256", ""), "changed_files": ver.get("changed_files", []),
            "unified_diff": diff_blob, "file_hashes": file_hashes, "diff_stats": diff_stats,
            "tier0_report": t0_rep, "tier1_report": t1_rep, "allow_test_file_edits": bool(allow_test_file_edits),
            "builder_family": builder_family, "transport": transport,
        })
    session.verification_summary = ver
    _append_ev(events, "verification_summary", turn_id, ver)
    reason = TurnEndReason("completed", detail)
    session.phase, session.turn_end_reason = "awaiting_review", reason.as_dict()
    te_data: dict[str, Any] = {"reason": reason.as_dict(), "elapsed_s": elapsed_s}
    if extra_turn_end:
        te_data.update(extra_turn_end)
    _append_ev(events, "turn_end", turn_id, te_data)
    return {"session": save_session_state(Path(data_dir), session, events), "events": events}


def run_track2_session(
    data_dir: Path, engagement_id: str, *, engine_id: str, ac_id: str, goal: str,
    actor: str = "fde@local", artifact_track: str = "code_patch", model: str = "",
    workspace: str | Path | None = None, timeout_s: float = 240.0, allow_key_env: str = "",
    allow_test_file_edits: bool = False, run_docker_tests: bool = False, docker_runner: str = "unittest",
    noncode_suite_rel: str = "", session_id: str = "", transport: str = "stream_cli",
    keep_alive: bool = True, env: Mapping[str, str] | None = None,
    proc_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """在物理脱敏隔离副本中托管运行轨道 2 强 Agent，收口丢弃信用进全新洁净影子树重验。"""
    spec = get_engine_spec(engine_id)
    clean_transport = str(transport or "stream_cli").strip().lower()
    if clean_transport not in ("stream_cli", "acp_stdio"):
        raise HarnessError("invalid", f"不支持的传输协议：{transport!r}（仅允许 stream_cli 或 acp_stdio）")
    if clean_transport == "acp_stdio":
        if spec.engine_id != "agy":
            raise HarnessError("invalid", f"引擎 {spec.engine_id} 仅支持 stream_cli，不支持 acp_stdio 持久交互协议")
        from .acp_bridge import run_agy_acp_session

        return run_agy_acp_session(
            data_dir, engagement_id, ac_id=ac_id, goal=goal, actor=actor, artifact_track=artifact_track,
            model=model, workspace=workspace, timeout_s=timeout_s, allow_key_env=allow_key_env,
            allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
            docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, session_id=session_id,
            keep_alive=keep_alive, env=env,
        )
    eid = fde_store.validate_safe_id(engagement_id, "engagement_id")
    clean_ac = fde_store.validate_safe_id(ac_id, "ac_id")
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        raise HarnessError("invalid", "goal 不能为空")
    track = str(artifact_track or "code_patch").strip().lower()
    if track not in ARTIFACT_TRACKS:
        raise HarnessError("invalid", f"artifact_track 必须是 {ARTIFACT_TRACKS}")

    check_recursion_depth(env)
    if spec.requires_cloud_egress:
        try:
            egress_guard.enforce_egress(Path(data_dir), eid, channel="external_llm", target_url=spec.cloud_probe_url, env=env)
        except egress_guard.EgressGuardError as exc:
            raise HarnessError("egress_blocked", f"轨道 2 引擎 {spec.engine_id} 被出口策略阻断：{exc}") from exc

    sid = fde_store.validate_safe_id(session_id, "session_id") if session_id else f"hses_{uuid.uuid4().hex[:12]}"
    src_ws = Path(workspace).resolve() if workspace else None
    sb_pack = prepare_isolated_sandbox(
        data_dir=Path(data_dir), engagement_id=eid, session_id=sid,
        source_workspace=src_ws, base_url=spec.cloud_probe_url, env=env,
    )
    sb_dir = Path(sb_pack["sandbox_dir"]).resolve()
    pinned = _build_pinned_context(Path(data_dir), eid, clean_ac)
    prompt_body = (
        f"{pinned}\n\n"
        f"## DELIVERY_TASK\n"
        f"- Target AC: {clean_ac}\n"
        f"- Goal: {clean_goal}\n"
        f"- Rules: Only edit files inside the current working directory using file tools. Do NOT modify test files unless explicitly required. Bandi will independently verify your patch in a fresh clean shadow tree after you finish.\n"
    )

    lim = HarnessLimits(max_wall_seconds=max(15.0, min(900.0, float(timeout_s))))
    session = EngineSession(
        session_id=sid, engagement_id=eid, ac_id=clean_ac, goal=clean_goal, actor=str(actor or "fde@local"),
        artifact_track=track, provider_kind=f"track2:{spec.engine_id}", model=str(model or spec.engine_id),
        phase="running", workspace_mode=sb_pack["workspace_mode"], sandbox_dir=str(sb_dir),
        source_workspace=str(src_ws) if src_ws else "", limits=lim.as_dict(),
    )
    events: list[dict[str, Any]] = []
    _append_ev(events, "artifact_delta", "init", {
        "track2_engine": spec.engine_id, "builder_family": spec.model_family,
        "transport": spec.transport, "sandbox_isolation": sb_pack.get("clone_manifest"),
    })
    save_session_state(Path(data_dir), session, events)

    ev_lock = threading.Lock()
    streamed_count = 0
    last_flush = time.monotonic()

    def _on_live_ev(ev: dict[str, Any]) -> None:
        nonlocal streamed_count, last_flush
        with ev_lock:
            if streamed_count >= 80:
                return
            if ev.get("kind") == "tool_call":
                _append_ev(events, "tool_call", "track2", {"tool": ev.get("tool", ""), "detail": ev.get("text", "")[:300]})
                streamed_count += 1
            elif ev.get("text"):
                _append_ev(events, "thought_chunk", "track2", {"text": str(ev["text"])[:1500]})
                streamed_count += 1
            else:
                return
            session.step_count = max(session.step_count, streamed_count)
            now = time.monotonic()
            if ev.get("kind") == "tool_call" or (now - last_flush) >= 0.6:
                save_session_state(Path(data_dir), session, events)
                last_flush = now

    def _check_cancel() -> bool:
        hdr = load_session_header(Path(data_dir), eid, sid)
        return bool(hdr and hdr.get("cancel_requested"))

    task_file = sb_dir / TASK_PROMPT_FILENAME
    try:
        if spec.engine_id == "agy":
            task_file.write_text(prompt_body, encoding="utf-8")
        argv, stdin_text = build_engine_command(
            spec.engine_id, mode="write", sandbox_dir=sb_dir, prompt_text=prompt_body,
            task_rel_path=TASK_PROMPT_FILENAME if spec.engine_id == "agy" else "",
            model=model, timeout_s=lim.max_wall_seconds, env=env,
        )
        t2_env = build_track2_env(env, allow_key_env=allow_key_env or spec.own_key_env)
        t0 = time.monotonic()
        if proc_runner is None:
            run_out = execute_managed_cli(
                argv, cwd=sb_dir, env=t2_env, stdin_text=stdin_text,
                timeout_s=lim.max_wall_seconds, engine_id=spec.engine_id,
                on_event=_on_live_ev, should_cancel=_check_cancel,
            )
        else:
            run_out = proc_runner(
                argv, cwd=sb_dir, env=t2_env, stdin_text=stdin_text,
                timeout_s=lim.max_wall_seconds, engine_id=spec.engine_id,
            )
        elapsed_s = round(time.monotonic() - t0, 2)
        if task_file.exists():
            task_file.unlink(missing_ok=True)

        with ev_lock:
            session.step_count = max(1, len(run_out.get("parsed_events") or []), streamed_count)
            session.total_tokens = int(run_out.get("total_tokens") or 0)
            if streamed_count == 0:
                for ev in (run_out.get("parsed_events") or [])[:80]:
                    if ev.get("kind") == "tool_call":
                        _append_ev(events, "tool_call", "track2", {"tool": ev.get("tool", ""), "detail": ev.get("text", "")[:300]})
                    elif ev.get("text"):
                        _append_ev(events, "thought_chunk", "track2", {"text": str(ev["text"])[:1500]})

        if run_out.get("cancelled") or _check_cancel():
            return _fail_turn(data_dir, session, events, "track2", "cancelled", f"用户申请中止，已强杀轨道 2 引擎 {spec.engine_id} 进程树", phase="cancelled", elapsed_s=elapsed_s, cancelled=True)
        if run_out.get("timed_out"):
            return _fail_turn(data_dir, session, events, "track2", "outcome_unknown", f"轨道 2 引擎 {spec.engine_id} 超过 {lim.max_wall_seconds:.0f}s 墙钟上限已强杀进程树（R4 禁自动重试）", elapsed_s=elapsed_s)
        if run_out.get("saw_err_event"):
            detail = run_out.get("error_detail") or f"轨道 2 引擎 {spec.engine_id} 协议层返回错误终态"
            return _fail_turn(data_dir, session, events, "track2", "provider_error", f"轨道 2 引擎 {spec.engine_id} 协议错误：{detail}", elapsed_s=elapsed_s)
        if run_out.get("exec_error") or (int(run_out.get("exit_code", 1)) != 0 and not run_out.get("saw_done")):
            detail = run_out.get("exec_error") or f"轨道 2 引擎 {spec.engine_id} 非正常退出（exit={run_out.get('exit_code')}，无协议终态事件）"
            return _fail_turn(data_dir, session, events, "track2", "outcome_unknown", detail, elapsed_s=elapsed_s)

        return _finish_shadow_verify(
            data_dir, session, events, turn_id="track2", source_workspace=src_ws, sandbox_dir=sb_dir,
            baseline=sb_pack["baseline_snapshot"], allow_test_file_edits=allow_test_file_edits,
            run_docker_tests=run_docker_tests, docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel,
            builder_family=spec.model_family, transport=spec.transport,
            detail=f"轨道 2 引擎 {spec.engine_id} 执行完毕并在全新洁净影子树重验，待独立四眼复核",
            elapsed_s=elapsed_s, env=env,
        )
    finally:
        if sb_dir.exists():
            root = sb_dir.parent if sb_dir.parent.name.startswith("bandi-harness-") else None
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)
