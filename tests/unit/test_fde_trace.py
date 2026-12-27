"""v0.2：Task ↔ AC 追溯链 + 内部 Console FDE 写 API（token 保护 + portal-only 404）。"""
from __future__ import annotations

import http.client
import json
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import http_app as console_server  # noqa: E402
from v2.console import tasks as tasks_mod  # noqa: E402
from v2.fde import api as fde_api  # noqa: E402
from v2.fde import trace as fde_trace  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402


def _make_done_task(data_dir: Path, engagement_id: str, ac_ids: list[str], *, status: str = "done") -> str:
    created = tasks_mod.create_task(
        data_dir,
        title="实现索引只读校验",
        engagement_id=engagement_id,
        ac_ids=ac_ids,
        data_level="L1",
        task_type="implement",
    )
    tid = created["task"]["id"]
    if status == "done":
        tasks_mod.append_event(
            data_dir,
            tid,
            tasks_mod.EVENT_COMPLETED,
            actor="builder",
            artifact_hash="a" * 64,
            result={"summary": "ok", "verdict": "PASS"},
        )
    return tid


def test_task_ac_trace_and_promote_to_evidence(tmp_path: Path) -> None:
    fde_writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="e1", customer="ACME", title="Demo", data_level="L1",
    )
    fde_writer.create_ard(
        tmp_path, "e1",
        problem="P", scope="S", non_goals=["NG"],
        acceptance=[{"ac_id": "AC-1", "statement": "只读", "verification": "pytest"}],
    )
    todo_id = _make_done_task(tmp_path, "e1", ["AC-1"], status="todo")
    done_id = _make_done_task(tmp_path, "e1", ["AC-1"], status="done")

    detail = fde_api.engagement_detail(tmp_path, "e1")
    # raw engagement 键集合未被污染
    assert set(detail["engagement"].keys()) == {
        "tenant_id", "engagement_id", "customer", "title", "stage", "data_level", "created_at",
    }
    assert len(detail["linked_tasks"]) == 2
    assert detail["ac_trace"][0]["unpromoted_task_ids"] == [done_id]

    # 未完成任务禁止转证据
    with pytest.raises(fde_writer.FdeWriteError) as exc:
        fde_trace.promote_task_to_evidence(tmp_path, "e1", todo_id)
    assert exc.value.code == "invalid_state"

    # 已完成任务转为内部证据（visibility=internal，不自动对外）
    ev = fde_trace.promote_task_to_evidence(tmp_path, "e1", done_id)
    assert ev.visibility == "internal"
    assert ev.ac_ids == ("AC-1",)
    assert ev.ref.startswith(f"task:{done_id}#")
    assert ev.sha256 == "a" * 64

    detail_after = fde_api.engagement_detail(tmp_path, "e1")
    assert detail_after["ac_trace"][0]["covered"] is True
    assert detail_after["ac_trace"][0]["unpromoted_task_ids"] == []


def _http_call(port: int, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    conn.request(method, path, body=raw, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8", errors="replace")
    conn.close()
    return resp.status, json.loads(data) if data else {}


def test_http_fde_write_routes_token_gate_and_portal_only_404(tmp_path: Path) -> None:
    app = console_server.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv = console_server.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    portal_srv = console_server.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    portal_port = portal_srv.server_address[1]
    p_thread = threading.Thread(target=portal_srv.serve_forever, daemon=True)
    p_thread.start()

    tok = {"X-Console-Token": app.get_token()}
    try:
        # 无 token → 401
        st, _ = _http_call(port, "POST", "/api/fde/engagements", {
            "tenant_id": "t1", "engagement_id": "e-http", "customer": "ACME", "title": "HTTP",
        })
        assert st == 401

        # portal-only 即使带正确内部 token 也必须 404
        st_po, _ = _http_call(portal_port, "POST", "/api/fde/engagements", {
            "tenant_id": "t1", "engagement_id": "e-http", "customer": "ACME", "title": "HTTP",
        }, headers=tok)
        assert st_po == 404

        # 正常创建 → 激活 → ARD → 锁版 → 任务转证据 → 组装 Packet
        st, body = _http_call(port, "POST", "/api/fde/engagements", {
            "tenant_id": "t1", "engagement_id": "e-http", "customer": "ACME", "title": "HTTP",
            "data_level": "L1",
        }, headers=tok)
        assert st == 201 and body["engagement"]["stage"] == "draft"

        st, _ = _http_call(port, "POST", "/api/fde/engagements/e-http/activate", {
            "nda_ref": "NDA-1",
        }, headers=tok)
        assert st == 409

        st, body = _http_call(port, "POST", "/api/fde/engagements/e-http/activate", {
            "nda_ref": "NDA-1", "sow_ref": "SOW-1", "client_dri": "dri@acme", "compliance_path": "本地",
        }, headers=tok)
        assert st == 200 and body["engagement"]["stage"] == "discovery"

        st, body = _http_call(port, "POST", "/api/fde/engagements/e-http/ards", {
            "problem": "P", "scope": "S", "non_goals": ["NG"],
            "acceptance": [{"ac_id": "AC-1", "statement": "S", "verification": "V"}],
        }, headers=tok)
        assert st == 201 and body["ard"]["version"] == 1

        st, body = _http_call(port, "POST", "/api/fde/engagements/e-http/ards/1/lock", {}, headers=tok)
        assert st == 200 and body["ard"]["status"] == "locked"

        tid = _make_done_task(tmp_path, "e-http", ["AC-1"], status="done")
        st, body = _http_call(
            port, "POST", f"/api/fde/engagements/e-http/tasks/{tid}/promote", {}, headers=tok,
        )
        assert st == 201
        ev_id = body["evidence"]["evidence_id"]
        assert body["evidence"]["visibility"] == "internal"

        st, body = _http_call(port, "POST", "/api/fde/engagements/e-http/packet", {
            "evidence_ids": [ev_id], "status": "ready",
        }, headers=tok)
        assert st == 200 and body["packet"]["status"] == "ready"
    finally:
        srv.shutdown()
        srv.server_close()
        portal_srv.shutdown()
        portal_srv.server_close()
