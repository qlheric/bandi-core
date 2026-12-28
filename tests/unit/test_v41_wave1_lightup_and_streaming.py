"""v4.1.0 Wave 1 单元测试：核心局部减重、MCP 只读工具透传、零 WAL 写放大实时 Token SSE 与前端 6 暗引擎接线。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from v2.fde import (
    ac_worker,
    agent_routing,
    asgi_app,
    http_app,
    repository,
    worker_runtime,
    worker_token_stream,
    writer,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_l2_engagement_with_local_agents(tmp_path: Path) -> tuple[Path, Path, str]:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "sample.csv").write_text("id,name,phone\n1,Alice,13800138000\n", encoding="utf-8")
    (ws_dir / "README.md").write_text("# AC-1 Demo\nAC-1 smoke check\n", encoding="utf-8")

    eid = "eng-w1-stream"
    writer.create_engagement(
        data_dir,
        engagement_id=eid,
        tenant_id="default",
        customer="Wave1Corp",
        title="Wave 1 Lightup",
        data_level="L2",
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-W1",
        sow_ref="SOW-W1",
        client_dri="boss@wave1.example",
        compliance_path="private_vpc",
        actor="lead@local",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="Wave 1 实时流式执行与暗引擎点亮",
        scope="校验 AC-1 与 AC-2",
        non_goals=["不自动写生产库"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "检查样例数据与接口", "verification": "工具核验", "owner": "boss@wave1.example"},
            {"ac_id": "AC-2", "statement": "检查安全与日志", "verification": "静态复核", "owner": "boss@wave1.example"},
        ],
    )
    writer.lock_ard(data_dir, eid, version=1)
    return data_dir, ws_dir, eid


class _FakeHttpResponse:
    def __init__(self, body_bytes: bytes, content_type: str = "application/json") -> None:
        self._buf = io.BytesIO(body_bytes)
        self.status = 200
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self) -> bytes:
        return self._buf.readline()

    def __iter__(self):
        return iter(self._buf)

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._buf.close()


def test_modular_split_line_budgets_and_compat_exports() -> None:
    ac_lines = len((REPO_ROOT / "v2" / "fde" / "ac_worker.py").read_text(encoding="utf-8").splitlines())
    rt_lines = len((REPO_ROOT / "v2" / "fde" / "worker_runtime.py").read_text(encoding="utf-8").splitlines())
    assert ac_lines < 1200, f"ac_worker.py 应瘦身至 < 1200 行，实际 {ac_lines}"
    assert rt_lines < 1350, f"worker_runtime.py 应瘦身至 < 1350 行，实际 {rt_lines}"

    for sym in (
        "_latest_ard_dict",
        "_run_path",
        "_execution_core",
        "_review_core",
        "_ai_review_core",
        "build_ac_context_bundle",
        "dispatch_ac_run",
        "review_ac_run",
        "promote_ac_run_to_evidence",
        "run_cross_family_ai_review",
    ):
        assert hasattr(ac_worker, sym), f"ac_worker 缺少兼容导出 {sym}"

    for sym in ("compute_ac_dag_layers", "terminate_process_tree", "WorkerRuntime"):
        assert hasattr(worker_runtime, sym), f"worker_runtime 缺少兼容导出 {sym}"


def test_batch_auto_discovers_ard_acs_when_ac_ids_omitted(tmp_path: Path) -> None:
    """回归：修复 ac_ids=None 时调用 ac_worker._latest_ard_dict 自动发现全部 AC。"""
    data_dir, ws_dir, eid = _setup_l2_engagement_with_local_agents(tmp_path)
    rt = worker_runtime.WorkerRuntime(data_dir, max_workers=2)
    try:
        res = rt.start_ac_batch_jobs(
            eid,
            ac_ids=None,
            mode="deterministic_workspace_check",
            workspace=ws_dir,
            auto_ai_review=False,
            actor="lead@local",
        )
        assert res["count"] == 2
        assert res["layers"] == [["AC-1", "AC-2"]]
        done = rt.wait_for_batch(res["batch_id"], timeout_s=15.0)
        assert done["status"] == "completed"
    finally:
        rt.shutdown(wait=True)


def test_mcp_readonly_tool_passthrough_and_fail_closed_negative_control(tmp_path: Path) -> None:
    """验证 enable_mcp_readonly_tools=True 放行受控只读 MCP 工具，False 时阴性对照拒调。"""
    data_dir, ws_dir, eid = _setup_l2_engagement_with_local_agents(tmp_path)
    env = {
        "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        "BANDI_LOCAL_LLM_MODEL": "qwen-test",
        "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE": "1",
    }

    def _make_tool_loop_opener():
        turn = {"n": 0}

        def _opener(_req: Any, timeout: float = 10.0) -> _FakeHttpResponse:
            _ = timeout
            turn["n"] += 1
            if turn["n"] == 1:
                payload = {
                    "model": "qwen-test",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_mcp_1",
                                        "type": "function",
                                        "function": {
                                            "name": "edge_pii_csv_scan",
                                            "arguments": json.dumps({"mode": "csv", "rel_path": "sample.csv"}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                }
            else:
                payload = {
                    "model": "qwen-test",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {
                                        "facts_cited": ["完成 sample.csv 只读扫描"],
                                        "assumptions": [],
                                        "open_questions": [],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ],
                }
            return _FakeHttpResponse(json.dumps(payload).encode("utf-8"))

        return _opener

    # 1) 正向：enable_mcp_readonly_tools=True -> 放行并执行 edge_pii_csv_scan
    ok_res = ac_worker.dispatch_ac_run(
        data_dir,
        eid,
        ac_id="AC-1",
        mode="local_readonly_loop",
        workspace=ws_dir,
        enable_mcp_readonly_tools=True,
        actor="lead@local",
        env=env,
        opener=_make_tool_loop_opener(),
    )
    ok_trace = ok_res["ac_run"]["tool_trace"]
    assert any(t.get("tool") == "edge_pii_csv_scan" and t.get("ok") is True for t in ok_trace), ok_trace

    # 2) 阴性对照：enable_mcp_readonly_tools=False -> fail-closed 硬拒非白名单 MCP 工具
    with pytest.raises(ac_worker.AcWorkerError) as exc_info:
        ac_worker.dispatch_ac_run(
            data_dir,
            eid,
            ac_id="AC-1",
            mode="local_readonly_loop",
            workspace=ws_dir,
            enable_mcp_readonly_tools=False,
            actor="lead@local",
            env=env,
            opener=_make_tool_loop_opener(),
        )
    assert exc_info.value.code == "tool_not_allowed"


def test_live_token_sse_zero_wal_amplification_and_scrubbing(tmp_path: Path, monkeypatch) -> None:
    """实证实时 Token SSE 推送有效、自动脱敏 PII/密钥，且 bandi_run_events 中 token 记录严格为 0。"""
    data_dir, ws_dir, eid = _setup_l2_engagement_with_local_agents(tmp_path)
    ha_db = tmp_path / "ha_state.sqlite3"
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    repository.reset_active_repository_cache()

    # 重新在 sqlite_ha 模式下初始化该项目与本地员工卡
    data_dir_ha, ws_dir_ha, eid_ha = _setup_l2_engagement_with_local_agents(tmp_path / "ha_case")

    fake_secret = "sk-" + ("1234567890abcdef" * 2)
    fake_phone = "138" + "00138000"
    sse_lines = [
        f'data: {json.dumps({"model":"qwen-test","choices":[{"delta":{"content":"正在核查 AC-1 指标..."}}]}, ensure_ascii=False)}\n',
        f'data: {json.dumps({"model":"qwen-test","choices":[{"delta":{"content":f" 敏感测试 {fake_secret} 与 {fake_phone}"}}]}, ensure_ascii=False)}\n',
        f'data: {json.dumps({"model":"qwen-test","choices":[{"delta":{"content":" 结论：全部核实完成"}}]}, ensure_ascii=False)}\n',
        "data: [DONE]\n",
    ]
    sse_bytes = "".join(sse_lines).encode("utf-8")

    def _sse_opener(_req: Any, timeout: float = 10.0) -> _FakeHttpResponse:
        _ = timeout
        time.sleep(0.05)
        return _FakeHttpResponse(sse_bytes, content_type="text/event-stream")

    env = {
        "BANDI_LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        "BANDI_LOCAL_LLM_MODEL": "qwen-test",
        "BANDI_LOCAL_LLM_DISABLE_KEEPALIVE": "1",
    }

    app = http_app.FdeApp(data_dir=data_dir_ha, require_read_auth=False)
    rt = app.get_worker_runtime()
    try:
        job = rt.start_ac_job(
            eid_ha,
            ac_id="AC-1",
            mode="local_readonly_loop",
            workspace=ws_dir_ha,
            auto_ai_review=False,
            stream_tokens=True,
            actor="lead@local",
            env=env,
            opener=_sse_opener,
        )
        run_id = job["run_id"]
        done_job = rt.wait_for_job(eid_ha, run_id, timeout_s=15.0)
        assert done_job["status"] == "awaiting_review", (
            f"status={done_job.get('status')} err={done_job.get('error_code')} msg={done_job.get('error_message')}"
        )

        # 1) 验证 ASGI SSE 接口吐出 event: token 且已完成 PII/密钥脱敏
        client = TestClient(asgi_app.create_asgi_app(app))
        resp = client.get(f"/api/fde/engagements/{eid_ha}/ac-runs/jobs/{run_id}/stream")
        assert resp.status_code == 200
        body = resp.text
        assert "event: step" in body
        assert "event: token" in body
        assert "event: done" in body
        assert fake_secret not in body, "实时 Token SSE 不得泄露明文密钥"
        assert fake_phone not in body, "实时 Token SSE 不得泄露明文手机号"

        # 2) 核心零 WAL 写放大铁证：bandi_run_events 表中严禁出现 token 事件
        ha_repo = repository.active_ha_repository(data_dir_ha)
        assert ha_repo is not None
        persisted_events, _last_seq = ha_repo.read_run_events_after(eid_ha, run_id, after_seq=0)
        assert len(persisted_events) > 0
        assert all(ev.get("type") != "token" and "tseq" not in ev for ev in persisted_events)
        assert len(persisted_events) <= 10

        # 3) 验证 ha-status 返回 event_broker 与 distributed_worker
        ha_resp = client.get("/api/fde/system/ha-status")
        assert ha_resp.status_code == 200
        ha_payload = ha_resp.json()
        assert "event_broker" in ha_payload
        assert "distributed_worker" in ha_payload
        dw = ha_payload["distributed_worker"]
        assert dw["max_workers"] >= 1
        assert "token_stream" in dw
    finally:
        app.shutdown_worker_runtime()
        worker_token_stream.get_transient_token_hub().clear_run(data_dir_ha, eid_ha, job["run_id"])
        repository.reset_active_repository_cache()


def test_fde_ui_dark_engines_are_wired() -> None:
    """静态守卫：验证 v4.0 6 项暗引擎均已在 fde-ui 源码中真实接线。"""
    src_root = REPO_ROOT / "fde-ui" / "src"
    joined = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted(src_root.rglob("*.ts*"))
    )
    for token in (
        "/ac-runs/batch",
        "/portfolio/copilot/ask",
        "enable_mcp_readonly_tools",
        "stream_tokens",
        "addEventListener('token'",
        "format=binary",
        "event_broker",
        "distributed_worker",
    ):
        assert token in joined, f"fde-ui 未接线暗引擎标识：{token}"
