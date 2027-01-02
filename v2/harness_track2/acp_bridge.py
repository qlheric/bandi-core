"""Antigravity (`agy acp --stdio --sandbox`) 持久多轮 JSON-RPC 2.0 客户端与双向交互式 PEP 桥接（v4.9.0）。

安全红线：纯标准库、零危险跳过参数、永不发 `allow_always`（仅单次 `allow_once`）、统一过 `egress_guard` 与
`BANDI_TRACK2_DEPTH <= 1`、有界 TTL 热会话池（上限 4 / 空闲 300s / `atexit` 全清）、每轮洁净影子树零信用重验。
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from v2.fde import egress_guard, store as fde_store
from v2.harness.abi import ARTIFACT_TRACKS, EngineSession, HarnessError, HarnessLimits
from v2.harness.loop import _build_pinned_context
from v2.harness.sandbox_pep import evaluate_shell_pep, prepare_isolated_sandbox
from v2.harness.session_store import load_session_header, load_session_transcript, save_session_state

from .registry import _resolve_binary, get_engine_spec
from .runner import _append_ev, _fail_turn, _finish_shadow_verify, _kill_process_tree, build_track2_env, check_recursion_depth

MAX_ACP_SESSIONS = 4
ACP_IDLE_TTL_S = 300.0
ACP_PEP_WAIT_TIMEOUT_S = 180.0
_ACP_FILE_TOOLS: frozenset[str] = frozenset({
    "read_file", "view_file", "edit_file", "write_to_file", "replace_file_content",
    "multi_replace_file_content", "grep_search", "find_by_name", "list_dir",
})
_ACP_EXEC_TOOLS: frozenset[str] = frozenset({"run_command", "bash", "shell", "terminal", "execute"})


@dataclass
class _PendingAcpPerm:
    session_id: str
    permission_id: str
    event: threading.Event = field(default_factory=threading.Event)
    decision: str = ""
    actor: str = ""
    note: str = ""


class _AcpSessionHandle:
    """单个热 `agy acp --stdio --sandbox` 进程及其隔离沙箱句柄。"""

    def __init__(
        self, *, session_id: str, engagement_id: str, data_dir: Path, sandbox_dir: Path,
        source_workspace: Path | None, baseline_snapshot: Mapping[str, str],
        workspace_mode: str, clone_manifest: Any, proc: subprocess.Popen[bytes],
    ) -> None:
        self.session_id, self.engagement_id, self.data_dir = session_id, engagement_id, Path(data_dir)
        self.sandbox_dir = Path(sandbox_dir).resolve()
        self.source_workspace, self.baseline_snapshot = source_workspace, dict(baseline_snapshot)
        self.workspace_mode, self.clone_manifest, self.proc = workspace_mode, clone_manifest, proc
        self.acp_session_id, self.last_used, self.busy, self.closed, self._req_id = "", time.monotonic(), False, False, 0
        self._write_lock, self._turn_lock, self._resp_lock = threading.Lock(), threading.Lock(), threading.Lock()
        self._waiters: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._on_update: Callable[[dict[str, Any]], None] | None = None
        self._on_perm_req: Callable[[dict[str, Any]], None] | None = None
        self._eof = threading.Event()
        threading.Thread(target=self._read_loop, daemon=True).start()
        threading.Thread(target=self._drain_diag, daemon=True).start()

    def _drain_diag(self) -> None:
        if self.proc.stderr is None:
            return
        try:
            while self.proc.stderr.read(8192):
                pass
        except OSError:
            pass

    def _read_loop(self) -> None:
        try:
            if self.proc.stdout is None:
                return
            for raw in self.proc.stdout:
                txt = raw.decode("utf-8", errors="replace").strip()
                if not txt:
                    continue
                try:
                    msg = json.loads(txt)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                method = msg.get("method")
                if method == "session/request_permission" and "id" in msg:
                    cb = self._on_perm_req
                    if cb is not None:
                        threading.Thread(target=cb, args=(msg,), daemon=True).start()
                elif method == "session/update":
                    cb_u = self._on_update
                    if cb_u is not None:
                        try:
                            cb_u(msg.get("params") or {})
                        except Exception:
                            pass
                elif "id" in msg and method is None:
                    with self._resp_lock:
                        slot = self._waiters.get(msg["id"])
                    if slot is not None:
                        slot[1]["msg"] = msg
                        slot[0].set()
        finally:
            self._eof.set()
            with self._resp_lock:
                for ev, _ in self._waiters.values():
                    ev.set()

    def send(self, payload: Mapping[str, Any]) -> None:
        raw = (json.dumps(dict(payload), ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            if self.closed or self.proc.stdin is None:
                raise HarnessError("acp_closed", "ACP 管道已关闭")
            try:
                self.proc.stdin.write(raw)
                self.proc.stdin.flush()
            except OSError as exc:
                raise HarnessError("outcome_unknown", f"写入 ACP 管道失败：{exc}") from exc

    def rpc(self, method: str, params: Mapping[str, Any], *, timeout_s: float, should_cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
        with self._resp_lock:
            self._req_id += 1
            rid, ev, box = self._req_id, threading.Event(), {}
            self._waiters[rid] = (ev, box)
        try:
            self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": dict(params)})
            deadline = time.monotonic() + max(2.0, float(timeout_s))
            while not ev.is_set():
                if should_cancel is not None and should_cancel():
                    return {"_cancelled": True}
                if self._eof.is_set():
                    return {"_eof": True}
                if time.monotonic() >= deadline:
                    return {"_timed_out": True}
                ev.wait(timeout=0.25)
            return dict(box.get("msg") or {"_eof": True})
        finally:
            with self._resp_lock:
                self._waiters.pop(rid, None)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self.acp_session_id and self.proc.poll() is None and self.proc.stdin is not None:
                self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 999999, "method": "session/close", "params": {"sessionId": self.acp_session_id}}) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
                time.sleep(0.1)
        except Exception:
            pass
        _kill_process_tree(self.proc)
        root = self.sandbox_dir.parent if self.sandbox_dir.parent.name.startswith("bandi-harness-") else (self.sandbox_dir if self.sandbox_dir.name.startswith("bandi-harness-") else None)
        if root is not None and root.exists():
            shutil.rmtree(root, ignore_errors=True)


_POOL_LOCK = threading.RLock()
_ACP_POOL: dict[str, _AcpSessionHandle] = {}
_PENDING_PERMS: dict[str, _PendingAcpPerm] = {}


def _reap_idle_handles() -> None:
    now, stale = time.monotonic(), []
    with _POOL_LOCK:
        for sid, h in list(_ACP_POOL.items()):
            if h.closed or h.proc.poll() is not None or (not h.busy and (now - h.last_used) > ACP_IDLE_TTL_S):
                stale.append(_ACP_POOL.pop(sid))
        while len(_ACP_POOL) >= MAX_ACP_SESSIONS:
            idle = sorted((h for h in _ACP_POOL.values() if not h.busy), key=lambda x: x.last_used)
            if not idle:
                break
            stale.append(_ACP_POOL.pop(idle[0].session_id))
    for h in stale:
        h.close()


def close_acp_session(session_id: str) -> bool:
    with _POOL_LOCK:
        h = _ACP_POOL.pop(str(session_id or ""), None)
    if h is None:
        return False
    h.close()
    return True


def close_all_acp_sessions() -> None:
    with _POOL_LOCK:
        handles = list(_ACP_POOL.values())
        _ACP_POOL.clear()
        for p in _PENDING_PERMS.values():
            p.decision = "denied"
            p.event.set()
        _PENDING_PERMS.clear()
    for h in handles:
        h.close()


atexit.register(close_all_acp_sessions)


def has_active_acp_session(session_id: str) -> bool:
    with _POOL_LOCK:
        h = _ACP_POOL.get(str(session_id or ""))
        return bool(h is not None and not h.closed and h.proc.poll() is None)


def has_pending_acp_permission(permission_id: str) -> bool:
    with _POOL_LOCK:
        return str(permission_id or "") in _PENDING_PERMS


def resolve_acp_permission(
    data_dir: Path, engagement_id: str, session_id: str, *, permission_id: str, decision: str, actor: str, note: str = "",
) -> dict[str, Any]:
    """唤醒阻塞等待人类 PEP 审批的实时 ACP 会话。"""
    clean_dec = str(decision or "").strip().lower()
    if clean_dec not in ("approved", "denied"):
        raise HarnessError("invalid", "decision 必须是 approved 或 denied")
    with _POOL_LOCK:
        slot = _PENDING_PERMS.get(str(permission_id or ""))
    if slot is None or slot.session_id != session_id:
        raise HarnessError("acp_session_unavailable", f"活跃 ACP 权限等待句柄不存在或已超时释放：{permission_id}")
    slot.decision, slot.actor, slot.note = clean_dec, str(actor or "fde@local"), str(note or "")[:300]
    slot.event.set()
    time.sleep(0.15)
    hdr = load_session_header(Path(data_dir), engagement_id, session_id)
    evs = load_session_transcript(Path(data_dir), engagement_id, session_id) if hdr else []
    return {"session": hdr, "events": evs, "acp_permission_dispatched": True, "decision": clean_dec}


def _evaluate_acp_permission(params: Mapping[str, Any], sandbox_dir: Path) -> tuple[str, str, str, str, str, str]:
    """将 ACP `session/request_permission` 统一映射至班底 `evaluate_shell_pep` 三态裁决（永不选 allow_always）。"""
    tc = params.get("toolCall") if isinstance(params.get("toolCall"), Mapping) else {}
    opts = params.get("options") if isinstance(params.get("options"), list) else []
    allow_id = next((str(o.get("optionId")) for o in opts if isinstance(o, Mapping) and str(o.get("kind") or "").lower() == "allow_once"), "")
    if not allow_id:
        allow_id = next((str(o.get("optionId")) for o in opts if isinstance(o, Mapping) and "allow" in str(o.get("kind") or "").lower() and "always" not in str(o.get("kind") or "").lower()), "allow")
    deny_id = next((str(o.get("optionId")) for o in opts if isinstance(o, Mapping) and "reject" in str(o.get("kind") or "").lower()), "")

    kind, name = str(tc.get("kind") or "").strip().lower(), str(tc.get("name") or "").strip().lower()
    args = tc.get("args") if isinstance(tc.get("args"), Mapping) else (tc.get("rawInput") if isinstance(tc.get("rawInput"), Mapping) else {})

    if kind == "execute" or name in _ACP_EXEC_TOOLS or "CommandLine" in args or "command" in args:
        cmd = str(args.get("CommandLine") or args.get("command") or tc.get("title") or "").strip()
        v = evaluate_shell_pep(cmd, sandbox_dir)
        return v["decision"], v["reason"], name or "run_command", cmd, allow_id, deny_id
    if kind in ("read", "search", "edit", "write") or name in _ACP_FILE_TOOLS:
        raw_p = str(args.get("Path") or args.get("path") or args.get("TargetFile") or "").strip()
        if raw_p:
            try:
                p_obj = Path(raw_p)
                resolved = (sandbox_dir / p_obj).resolve() if not p_obj.is_absolute() else p_obj.resolve()
                if not resolved.is_relative_to(sandbox_dir.resolve()):
                    return "deny", f"ACP 文件路径越出隔离沙箱：{raw_p}", name or kind, raw_p, allow_id, deny_id
            except OSError:
                return "deny", f"ACP 文件路径非法：{raw_p}", name or kind, raw_p, allow_id, deny_id
        return "allow", f"隔离沙箱内工作区文件工具 {name or kind}", name or kind, raw_p or name, allow_id, deny_id
    return "prompt_user", f"未知或高风险 ACP 工具 {name or kind} 需人类现时审批", name or kind or "acp_tool", str(tc.get("title") or name or kind)[:200], allow_id, deny_id


def _execute_acp_turn(
    handle: _AcpSessionHandle, session: EngineSession, events: list[dict[str, Any]], *,
    turn_id: str, prompt_text: str, timeout_s: float, allow_test_file_edits: bool,
    run_docker_tests: bool, docker_runner: str, noncode_suite_rel: str, env: Mapping[str, str] | None,
) -> dict[str, Any]:
    ev_lock, last_flush, streamed, pep_timed_out = threading.Lock(), time.monotonic(), 0, False
    deadline = time.monotonic() + max(15.0, float(timeout_s))

    def _check_cancel() -> bool:
        hdr = load_session_header(handle.data_dir, handle.engagement_id, handle.session_id)
        return bool(hdr and hdr.get("cancel_requested"))

    def _on_update(params: dict[str, Any]) -> None:
        nonlocal last_flush, streamed
        upd = params.get("update") if isinstance(params.get("update"), Mapping) else {}
        ut = str(upd.get("sessionUpdate") or "")
        with ev_lock:
            if ut == "usage_update":
                tu = ((upd.get("_meta") or {}).get("antigravity") or {}).get("turnUsage") if isinstance(upd.get("_meta"), Mapping) else {}
                tok = int((tu or {}).get("totalTokens") or upd.get("used") or 0)
                if tok:
                    session.total_tokens = max(session.total_tokens, tok)
                return
            if streamed >= 120:
                return
            if ut == "tool_call":
                _append_ev(events, "tool_call", turn_id, {"tool": str(upd.get("name") or upd.get("kind") or "tool")[:80], "title": str(upd.get("title") or "")[:240], "transport": "acp_stdio"})
                streamed += 1
                session.step_count = max(session.step_count, streamed)
                save_session_state(handle.data_dir, session, events)
                last_flush = time.monotonic()
            elif ut == "agent_message_chunk":
                txt = str((upd.get("content") or {}).get("text") or "") if isinstance(upd.get("content"), Mapping) else ""
                if txt.strip():
                    _append_ev(events, "thought_chunk", turn_id, {"text": txt[:1500]})
                    streamed += 1
                    if (time.monotonic() - last_flush) >= 0.6:
                        save_session_state(handle.data_dir, session, events)
                        last_flush = time.monotonic()

    def _reply_perm(req_id: Any, *, approve: bool, allow_id: str, deny_id: str) -> None:
        outcome = {"outcome": "selected", "optionId": allow_id} if approve else ({"outcome": "selected", "optionId": deny_id} if deny_id else {"outcome": "cancelled"})
        try:
            handle.send({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": outcome}})
        except HarnessError:
            pass

    def _on_perm_req(msg: dict[str, Any]) -> None:
        nonlocal pep_timed_out
        req_id, params = msg.get("id"), msg.get("params") if isinstance(msg.get("params"), Mapping) else {}
        decision, reason, tool_name, cmd_str, allow_id, deny_id = _evaluate_acp_permission(params, handle.sandbox_dir)
        if decision in ("deny", "allow"):
            with ev_lock:
                _append_ev(events, "permission_resolved", turn_id, {"tool": tool_name, "command": cmd_str[:240], "decision": "allowed_once_by_pep" if decision == "allow" else "denied_by_pep", "reason": reason})
                save_session_state(handle.data_dir, session, events)
            _reply_perm(req_id, approve=(decision == "allow"), allow_id=allow_id, deny_id=deny_id)
            return

        pid = f"perm_{uuid.uuid4().hex[:10]}"
        slot = _PendingAcpPerm(session_id=handle.session_id, permission_id=pid)
        with _POOL_LOCK:
            _PENDING_PERMS[pid] = slot
        with ev_lock:
            session.phase = "awaiting_permission"
            session.pending_permission = {"permission_id": pid, "tool": tool_name, "command": cmd_str[:300], "reason": reason[:240], "status": "pending", "transport": "acp_stdio"}
            _append_ev(events, "permission_request", turn_id, dict(session.pending_permission))
            save_session_state(handle.data_dir, session, events)
        wait_until = min(deadline, time.monotonic() + ACP_PEP_WAIT_TIMEOUT_S)
        try:
            while not slot.event.is_set():
                if _check_cancel() or handle.closed:
                    slot.decision = "denied"; break
                if time.monotonic() >= wait_until:
                    pep_timed_out, slot.decision = True, "denied"; break
                slot.event.wait(timeout=0.25)
        finally:
            with _POOL_LOCK:
                _PENDING_PERMS.pop(pid, None)
        approved = slot.decision == "approved"
        with ev_lock:
            session.phase, session.pending_permission = "running", None
            _append_ev(events, "permission_resolved", turn_id, {"permission_id": pid, "tool": tool_name, "command": cmd_str[:240], "decision": "approved_once" if approved else "denied", "actor": slot.actor or "system", "note": slot.note})
            save_session_state(handle.data_dir, session, events)
        _reply_perm(req_id, approve=approved, allow_id=allow_id, deny_id=deny_id)

    t0, handle.busy, handle._on_update, handle._on_perm_req = time.monotonic(), True, _on_update, _on_perm_req
    try:
        resp = handle.rpc("session/prompt", {"sessionId": handle.acp_session_id, "prompt": [{"type": "text", "text": prompt_text}]}, timeout_s=max(15.0, deadline - time.monotonic()), should_cancel=_check_cancel)
        elapsed_s = round(time.monotonic() - t0, 2)
        if resp.get("_cancelled") or _check_cancel():
            close_acp_session(handle.session_id)
            return _fail_turn(handle.data_dir, session, events, turn_id, "cancelled", "用户申请中止，已关闭 ACP 会话并强杀进程树", phase="cancelled", elapsed_s=elapsed_s, cancelled=True)
        if resp.get("_timed_out") or resp.get("_eof") or pep_timed_out or "error" in resp:
            close_acp_session(handle.session_id)
            err_msg = str((resp.get("error") or {}).get("message") or ("PEP 审批等待超时" if pep_timed_out else "ACP 进程超时或意外中断"))
            return _fail_turn(handle.data_dir, session, events, turn_id, "outcome_unknown", f"agy ACP 异常终止（R4 禁自动重试）：{err_msg}", elapsed_s=elapsed_s)

        usage = (resp.get("result") or {}).get("usage") if isinstance(resp.get("result"), Mapping) else {}
        if isinstance(usage, Mapping) and usage.get("totalTokens"):
            session.total_tokens = max(session.total_tokens, int(usage["totalTokens"]))
        session.step_count = max(1, session.step_count, streamed)
        return _finish_shadow_verify(
            handle.data_dir, session, events, turn_id=turn_id, source_workspace=handle.source_workspace,
            sandbox_dir=handle.sandbox_dir, baseline=handle.baseline_snapshot,
            allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
            docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel,
            builder_family="gemini", transport="acp_stdio",
            detail="agy ACP 回合执行完毕并在全新洁净影子树重验，待独立四眼复核（支持同沙箱多轮追问）",
            elapsed_s=elapsed_s, env=env, extra_turn_end={"acp_session_id": handle.acp_session_id},
        )
    finally:
        handle.busy, handle.last_used, handle._on_update, handle._on_perm_req = False, time.monotonic(), None, None


def run_agy_acp_session(
    data_dir: Path, engagement_id: str, *, ac_id: str, goal: str, actor: str = "fde@local",
    artifact_track: str = "code_patch", model: str = "", workspace: str | Path | None = None,
    timeout_s: float = 240.0, allow_key_env: str = "", allow_test_file_edits: bool = False,
    run_docker_tests: bool = False, docker_runner: str = "unittest", noncode_suite_rel: str = "",
    session_id: str = "", keep_alive: bool = True, env: Mapping[str, str] | None = None,
    proc_factory: Callable[[list[str], Path, dict[str, str]], subprocess.Popen[bytes]] | None = None,
) -> dict[str, Any]:
    """启动持久 `agy acp --stdio --sandbox` 会话、绑定交互 PEP 并在首轮后于洁净影子树重验。"""
    spec = get_engine_spec("agy")
    eid, clean_ac = fde_store.validate_safe_id(engagement_id, "engagement_id"), fde_store.validate_safe_id(ac_id, "ac_id")
    clean_goal, track = str(goal or "").strip(), str(artifact_track or "code_patch").strip().lower()
    if not clean_goal or track not in ARTIFACT_TRACKS:
        raise HarnessError("invalid", "goal 不能为空且 artifact_track 必须合法")
    check_recursion_depth(env)
    try:
        egress_guard.enforce_egress(Path(data_dir), eid, channel="external_llm", target_url=spec.cloud_probe_url, env=env)
    except egress_guard.EgressGuardError as exc:
        raise HarnessError("egress_blocked", f"轨道 2 引擎 agy(acp_stdio) 被出口策略阻断：{exc}") from exc

    _reap_idle_handles()
    sid = fde_store.validate_safe_id(session_id, "session_id") if session_id else f"hses_{uuid.uuid4().hex[:12]}"
    src_ws = Path(workspace).resolve() if workspace else None
    sb_pack = prepare_isolated_sandbox(data_dir=Path(data_dir), engagement_id=eid, session_id=sid, source_workspace=src_ws, base_url=spec.cloud_probe_url, env=env)
    sb_dir, t2_env = Path(sb_pack["sandbox_dir"]).resolve(), build_track2_env(env, allow_key_env=allow_key_env)
    argv = [_resolve_binary(spec.binary, env) or spec.binary, "acp", "--stdio", "--sandbox", "--disable-telemetry"]
    try:
        proc = proc_factory(argv, sb_dir, t2_env) if proc_factory is not None else subprocess.Popen(argv, cwd=str(sb_dir), env=t2_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        shutil.rmtree(sb_dir.parent, ignore_errors=True)
        raise HarnessError("outcome_unknown", f"拉起 agy acp 进程失败：{exc}") from exc

    handle = _AcpSessionHandle(
        session_id=sid, engagement_id=eid, data_dir=Path(data_dir), sandbox_dir=sb_dir, source_workspace=src_ws,
        baseline_snapshot=sb_pack["baseline_snapshot"], workspace_mode=sb_pack["workspace_mode"], clone_manifest=sb_pack.get("clone_manifest"), proc=proc,
    )
    lim = HarnessLimits(max_wall_seconds=max(15.0, min(900.0, float(timeout_s))))
    session = EngineSession(
        session_id=sid, engagement_id=eid, ac_id=clean_ac, goal=clean_goal, actor=str(actor or "fde@local"),
        artifact_track=track, provider_kind="track2:agy", model=str(model or "agy:acp_stdio"), phase="running",
        workspace_mode=sb_pack["workspace_mode"], sandbox_dir=str(sb_dir), source_workspace=str(src_ws) if src_ws else "", limits=lim.as_dict(),
    )
    events: list[dict[str, Any]] = []
    _append_ev(events, "artifact_delta", "init", {"track2_engine": "agy", "builder_family": "gemini", "transport": "acp_stdio", "sandbox_isolation": sb_pack.get("clone_manifest")})
    save_session_state(Path(data_dir), session, events)

    r_init = handle.rpc("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}, "clientInfo": {"name": "bandi", "version": "4.9.0"}}, timeout_s=30.0)
    r_new = handle.rpc("session/new", {"cwd": str(sb_dir), "mcpServers": []}, timeout_s=45.0) if "result" in r_init else {}
    acp_sid = str((r_new.get("result") or {}).get("sessionId") or "")
    if not acp_sid:
        handle.close()
        return _fail_turn(data_dir, session, events, "init", "outcome_unknown", "agy acp initialize 或 session/new 握手失败（R4 禁自动重试）")
    handle.acp_session_id = acp_sid

    with _POOL_LOCK:
        _ACP_POOL[sid] = handle
    prompt = f"{_build_pinned_context(Path(data_dir), eid, clean_ac)}\n\n## DELIVERY_TASK\n- Target AC: {clean_ac}\n- Goal: {clean_goal}\n- Rules: Edit only files inside this workspace. Do NOT modify test files unless explicitly required. You may run safe read-only unit tests via PEP approval.\n"
    try:
        out = _execute_acp_turn(
            handle, session, events, turn_id="acp_turn_1", prompt_text=prompt, timeout_s=lim.max_wall_seconds,
            allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
            docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, env=env,
        )
        if not keep_alive:
            close_acp_session(sid)
        return out
    except Exception:
        close_acp_session(sid)
        raise


def run_acp_followup(
    data_dir: Path, engagement_id: str, session_id: str, *, goal: str, actor: str = "fde@local",
    timeout_s: float = 240.0, allow_test_file_edits: bool = False, run_docker_tests: bool = False,
    docker_runner: str = "unittest", noncode_suite_rel: str = "", env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """向活跃的 `agy` ACP 热会话发送同沙箱多轮追问并在全新洁净影子树重新验真。"""
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        raise HarnessError("invalid", "追问指令 goal 不能为空")
    with _POOL_LOCK:
        handle = _ACP_POOL.get(str(session_id or ""))
    if handle is None or handle.closed or handle.proc.poll() is not None:
        raise HarnessError("acp_session_unavailable", "活跃 agy ACP 热会话不存在或已空闲释放，请发起新会话或从检查点派生")
    if handle.engagement_id != engagement_id:
        raise HarnessError("not_found", "ACP 会话与当前项目不匹配")
    if not handle._turn_lock.acquire(blocking=False):
        raise HarnessError("invalid_state", "当前 ACP 会话仍有回合在执行中，请等待完成")
    try:
        header = load_session_header(Path(data_dir), engagement_id, session_id)
        if header is None:
            raise HarnessError("not_found", f"会话不存在：{session_id}")
        if str(header.get("phase") or "") == "promoted":
            raise HarnessError("already_promoted", "会话已晋升为正式证据，不可在原会话继续追问修改")
        events = load_session_transcript(Path(data_dir), engagement_id, session_id)
        turn_no = sum(1 for e in events if e.get("kind") == "turn_end") + 1
        session = EngineSession.from_header(header, phase="running", cancel_requested=False)
        _append_ev(events, "thought_chunk", f"acp_turn_{turn_no}", {"followup_actor": str(actor or "fde@local"), "followup_goal": clean_goal[:1000]})
        save_session_state(Path(data_dir), session, events)
        return _execute_acp_turn(
            handle, session, events, turn_id=f"acp_turn_{turn_no}", prompt_text=f"Follow-up instruction inside the same workspace:\n{clean_goal}",
            timeout_s=timeout_s, allow_test_file_edits=allow_test_file_edits, run_docker_tests=run_docker_tests,
            docker_runner=docker_runner, noncode_suite_rel=noncode_suite_rel, env=env,
        )
    finally:
        handle._turn_lock.release()


__all__ = [
    "MAX_ACP_SESSIONS", "ACP_IDLE_TTL_S", "close_acp_session", "close_all_acp_sessions",
    "has_active_acp_session", "has_pending_acp_permission", "resolve_acp_permission",
    "run_agy_acp_session", "run_acp_followup",
]
