"""v4.9.0 `agy acp --stdio --sandbox` 持久 JSON-RPC 2.0 协议、双向交互式 PEP 桥接与同沙箱多轮追问全量单测。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest

from v2 import bandi_cli
from v2.fde import asgi_app as fde_asgi_app, egress_guard, http_app as fde_http_app, writer as fde_writer
from v2.harness import HarnessError, load_session_header, load_session_transcript, request_cancel
from v2.harness_track2 import (
    close_acp_session,
    close_all_acp_sessions,
    has_active_acp_session,
    run_acp_followup,
    run_agy_acp_session,
    run_track2_session,
)

# 真实 Python 子进程模拟 Antigravity ACP Server JSON-RPC 2.0 协议（测试真实管道、三态 PEP 与同沙箱多轮）
_MOCK_ACP_SERVER_PY = r"""
import json, sys
from pathlib import Path

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def read_msg():
    ln = sys.stdin.readline()
    return json.loads(ln) if ln else None

def ask_perm(pid, cmd):
    emit({
        "jsonrpc": "2.0", "id": pid, "method": "session/request_permission",
        "params": {
            "sessionId": "acp-mock-1",
            "toolCall": {"toolCallId": f"tc-{pid}", "name": "run_command", "kind": "execute", "title": cmd, "args": {"CommandLine": cmd}},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}, {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
        },
    })
    while True:
        m = read_msg()
        if m is None:
            return "eof"
        if m.get("id") == pid:
            out = (m.get("result") or {}).get("outcome") or {}
            return str(out.get("optionId") or out.get("outcome") or "")

turn = 0
while True:
    msg = read_msg()
    if msg is None:
        break
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        emit({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentInfo": {"name": "MockACP", "version": "1.0"}}})
    elif method == "session/new":
        emit({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "acp-mock-1"}})
    elif method == "session/close":
        emit({"jsonrpc": "2.0", "id": rid, "result": {}})
        break
    elif method == "session/prompt":
        turn += 1
        text = ((msg.get("params") or {}).get("prompt") or [{}])[0].get("text", "")
        if "SLEEP_FOREVER" in text:
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "name": "read_file", "title": "waiting"}}})
            import time
            time.sleep(30)
            emit({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            continue
        if turn == 1:
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "name": "edit_file", "title": "pricing.py"}}})
            r_deny = ask_perm("p-deny", "cat .env")
            r_allow = ask_perm("p-allow", "python -m unittest discover -s tests")
            r_human = ask_perm("p-human", "curl https://example.com")
            Path("pricing.py").write_text(
                f"def calc(x: float) -> float:\n    # pep={r_deny},{r_allow},{r_human}\n    return round(x * 1.1, 2)\n",
                encoding="utf-8",
            )
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "usage_update", "used": 2500}}})
            emit({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn", "usage": {"totalTokens": 2500}}})
        else:
            cur = Path("pricing.py").read_text(encoding="utf-8")
            Path("pricing.py").write_text(cur.replace("round(x * 1.1, 2)", "round(max(0.0, x) * 1.1, 2)"), encoding="utf-8")
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "added non-negative guard"}}}})
            emit({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn", "usage": {"totalTokens": 4200}}})
"""


def _seed(tmp_path: Path, *, eid: str = "eng-v49", data_level: str = "L1", allow_cloud: bool = True) -> tuple[Path, Path]:
    dd = tmp_path / "data"
    fde_writer.create_engagement(dd, tenant_id="default", engagement_id=eid, customer="ACP Corp", title="v49 ACP Test", data_level=data_level)
    fde_writer.activate_engagement(dd, eid, nda_ref="NDA-49", sow_ref="SOW-49", client_dri="boss@acp.local", compliance_path="l1")
    fde_writer.create_ard(
        dd, eid, problem="calc 缺舍入与负数保护", scope="仅改 pricing.py", non_goals=["不改测试"],
        acceptance=[{"ac_id": "AC-1", "statement": "calc 正确舍入且拒绝负值", "verification": "unittest"}],
    )
    fde_writer.lock_ard(dd, eid)
    if data_level == "L1" and allow_cloud:
        egress_guard.save_egress_policy(dd, eid, code_egress_policy="approved_cloud_l1_only", actor="lead@local", actor_role="fde_lead")
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "pyproject.toml").write_text('[project]\nname="v49"\n', encoding="utf-8")
    (ws / "pricing.py").write_text("def calc(x: float) -> float:\n    return x\n", encoding="utf-8")
    return dd, ws


def _mock_proc_factory(argv: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    assert "--sandbox" in argv and "acp" in argv and "--dangerously-skip-permissions" not in argv
    return subprocess.Popen(
        [sys.executable, "-u", "-c", _MOCK_ACP_SERVER_PY],
        cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def test_acp_three_way_pep_human_wakeup_and_multi_turn_followup(tmp_path: Path) -> None:
    """校验真实管道三态 PEP（deny 自动拒 / unittest 单次放行 / curl 暂停等人工经 FastAPI 唤醒）+ 同沙箱多轮 followup + 会话关闭清零。"""
    dd, ws = _seed(tmp_path, eid="eng-acp1")
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}
    sid = "hses_acp_live_01"
    app = fde_http_app.FdeApp(data_dir=dd, require_read_auth=True)
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))
    hdrs = {"X-Console-Token": app.get_token()}

    holder: dict[str, Any] = {}

    def _run_t1() -> None:
        holder["t1"] = run_agy_acp_session(
            dd, "eng-acp1", ac_id="AC-1", goal="修复 calc 并执行安全检查",
            actor="builder@acp.local", workspace=ws, timeout_s=45.0,
            session_id=sid, keep_alive=True, env=env, proc_factory=_mock_proc_factory,
        )

    th = threading.Thread(target=_run_t1, daemon=True)
    th.start()
    try:
        # 轮询等待 curl 触发 awaiting_permission
        perm_id = ""
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline and th.is_alive():
            hdr = load_session_header(dd, "eng-acp1", sid)
            if hdr and hdr.get("phase") == "awaiting_permission" and isinstance(hdr.get("pending_permission"), dict):
                perm_id = str(hdr["pending_permission"]["permission_id"])
                assert "curl" in str(hdr["pending_permission"]["command"])
                break
            time.sleep(0.15)
        assert perm_id, "高危命令 curl 未触发 awaiting_permission"

        # 通过既有 FastAPI POST .../permission 端点实时批准仅本次执行，唤醒阻塞中的 ACP 线程
        r_dec = client.post(
            f"/api/fde/engagements/eng-acp1/harness/sessions/{sid}/permission",
            headers=hdrs,
            json={"permission_id": perm_id, "decision": "approved", "note": "实单核准单次执行"},
        )
        assert r_dec.status_code == 200
        assert r_dec.json().get("acp_permission_dispatched") is True

        th.join(timeout=15.0)
        assert not th.is_alive()
        t1 = holder["t1"]
        assert t1["session"]["phase"] == "awaiting_review"
        assert t1["session"]["verification_summary"]["passed"] is True
        assert t1["session"]["total_tokens"] == 2500
        # 核实三态 PEP 实际传给 ACP 的结果：cat .env->deny, unittest->allow, curl->allow(经人工批准)
        evs = load_session_transcript(dd, "eng-acp1", sid)
        diff_ev = [e for e in evs if e.get("kind") == "artifact_delta" and "unified_diff" in (e.get("data") or {})][-1]
        assert "pep=deny,allow,allow" in diff_ev["data"]["unified_diff"]
        assert has_active_acp_session(sid) is True

        # GET session 暴露 acp_active=True
        r_get = client.get(f"/api/fde/engagements/eng-acp1/harness/sessions/{sid}", headers=hdrs)
        assert r_get.status_code == 200 and r_get.json()["acp_active"] is True

        # 第 2 轮同沙箱多轮追问（经 FastAPI POST .../followup）
        r_fu = client.post(
            f"/api/fde/engagements/eng-acp1/harness/sessions/{sid}/followup",
            headers=hdrs,
            json={"goal": "补充非负保护 max(0.0, x)", "run_sync": True},
        )
        assert r_fu.status_code == 200
        fu_body = r_fu.json()
        assert fu_body["session"]["phase"] == "awaiting_review"
        assert fu_body["session"]["verification_summary"]["passed"] is True
        assert fu_body["session"]["total_tokens"] == 4200
        latest_diff = [e for e in fu_body["events"] if e.get("kind") == "artifact_delta" and "unified_diff" in (e.get("data") or {})][-1]
        assert "max(0.0, x)" in latest_diff["data"]["unified_diff"]
        # 原仓始终 0 字节改动
        assert (ws / "pricing.py").read_text(encoding="utf-8") == "def calc(x: float) -> float:\n    return x\n"

        # 关闭会话后再次追问必须 fail-closed 报 409 acp_session_unavailable
        assert close_acp_session(sid) is True
        assert has_active_acp_session(sid) is False
        r_gone = client.post(f"/api/fde/engagements/eng-acp1/harness/sessions/{sid}/followup", headers=hdrs, json={"goal": "再来一轮", "run_sync": True})
        assert r_gone.status_code == 409 and r_gone.json()["error"]["code"] == "acp_session_unavailable"
    finally:
        close_all_acp_sessions()


def test_acp_l2_egress_block_non_agy_rejected_cancel_and_portal_only_404(tmp_path: Path) -> None:
    """校验 L2 密级硬拒 agy acp、非 agy 引擎禁选 acp_stdio、协作取消强杀进程树与 portal_only 404 隔离。"""
    dd_l2, ws_l2 = _seed(tmp_path / "l2", eid="eng-l2", data_level="L2", allow_cloud=False)
    with pytest.raises(HarnessError) as exc_l2:
        run_track2_session(dd_l2, "eng-l2", engine_id="agy", ac_id="AC-1", goal="x", workspace=ws_l2, transport="acp_stdio")
    assert exc_l2.value.code == "egress_blocked"

    with pytest.raises(HarnessError) as exc_eng:
        run_track2_session(dd_l2, "eng-l2", engine_id="codex", ac_id="AC-1", goal="x", workspace=ws_l2, transport="acp_stdio")
    assert exc_eng.value.code == "invalid"

    # portal_only=True 严格 404
    app = fde_http_app.FdeApp(data_dir=dd_l2, require_read_auth=True)
    hdrs = {"X-Console-Token": app.get_token()}
    p_client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=True))
    assert p_client.post("/api/fde/engagements/eng-l2/harness/sessions/hses_x/followup", headers=hdrs, json={"goal": "x"}).status_code == 404

    # 协作取消强杀 ACP 进程树
    dd_c, ws_c = _seed(tmp_path / "c", eid="eng-canc", data_level="L1", allow_cloud=True)
    env = {"PATH": os.environ.get("PATH", ""), "BANDI_ALLOW_APPROVED_CLOUD_L1": "1"}
    sid_c = "hses_acp_cancel1"
    box: dict[str, Any] = {}
    th = threading.Thread(
        target=lambda: box.__setitem__("res", run_agy_acp_session(
            dd_c, "eng-canc", ac_id="AC-1", goal="SLEEP_FOREVER", workspace=ws_c,
            timeout_s=30.0, session_id=sid_c, env=env, proc_factory=_mock_proc_factory,
        )),
        daemon=True,
    )
    th.start()
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not has_active_acp_session(sid_c):
            time.sleep(0.1)
        assert has_active_acp_session(sid_c) is True
        request_cancel(dd_c, "eng-canc", sid_c, actor="fde@local")
        th.join(timeout=8.0)
        assert not th.is_alive()
        assert box["res"]["session"]["phase"] == "cancelled"
        assert has_active_acp_session(sid_c) is False
    finally:
        close_all_acp_sessions()


def test_consistent_session_read_retries_transient_race_and_blocks_real_tamper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归校验：读会话遇到毫秒级写切换竞态短重试恢复 200，真磁盘篡改仍严格 409 fail-closed。"""
    from v2.fde.routes import harness as harness_routes
    from v2.harness.abi import EngineSession
    from v2.harness.session_store import _transcript_file, save_session_state

    dd, _ws = _seed(tmp_path, eid="eng-race")
    sid = "hses_race_01"
    sess = EngineSession(
        session_id=sid, engagement_id="eng-race", ac_id="AC-1", goal="race check",
        actor="fde@local", artifact_track="code_patch", provider_kind="track2:agy",
        model="agy:acp_stdio", phase="running", workspace_mode="sanitized_clone",
    )
    save_session_state(dd, sess, [{"seq": 1, "ts": "2027-01-02T00:00:00Z", "kind": "thought_chunk", "turn_id": "t1", "data": {"text": "ok"}}])

    app = fde_http_app.FdeApp(data_dir=dd, require_read_auth=True)
    client = TestClient(fde_asgi_app.create_asgi_app(app, portal_only=False))
    hdrs = {"X-Console-Token": app.get_token()}

    # 1. 模拟一次毫秒级写切换窗口（首次读报 integrity_error，第二次落盘完成恢复一致）
    real_load = harness_routes.load_session_transcript
    calls = {"n": 0}

    def _flaky_once(d: Path, e: str, s: str) -> list[dict[str, Any]]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise HarnessError("integrity_error", "simulated transient flush window")
        return real_load(d, e, s)

    monkeypatch.setattr(harness_routes, "load_session_transcript", _flaky_once)
    r_ok = client.get(f"/api/fde/engagements/eng-race/harness/sessions/{sid}", headers=hdrs)
    assert r_ok.status_code == 200 and calls["n"] == 2
    assert len(r_ok.json()["events"]) == 1

    # 2. 真实磁盘篡改（静态损坏）经全部重试后仍必须 409 integrity_error fail-closed
    monkeypatch.setattr(harness_routes, "load_session_transcript", real_load)
    tf = _transcript_file(dd, "eng-race", sid)
    tf.write_text(tf.read_text(encoding="utf-8") + '{"tampered": true}\n', encoding="utf-8")
    r_bad = client.get(f"/api/fde/engagements/eng-race/harness/sessions/{sid}", headers=hdrs)
    assert r_bad.status_code == 409 and r_bad.json()["error"]["code"] == "integrity_error"
