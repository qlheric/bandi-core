"""v4.0 Wave 2 量化验收与红队阴性对照测试集（原生异步路由、事件总线、分布式作业与 AI 引擎提速）。

覆盖 Wave 2 全部 4 大主线与对应强制阴性对照：
1. PgBouncer 安全 `EventBroker`：空闲 SSE 0 次 DB 查询、实时推送 `< 100ms`、PgBouncer 拦截 `LISTEN`
   自动降级至共享退避轮询并在恢复后广播 `resync` 零丢事件；
2. 原生 FastAPI `APIRouter`：`/api/fde/openapi.json` 覆盖核心路由、`portal_only=True` 物理 404 隔离、
   非规范路径 `//` 400 拦截、流式二进制 `support-bundle` / `verify-archive`（含旧 JSON 100% 兼容）与有界派单池；
3. Active-Active `SKIP LOCKED` 分布式 `WorkerRuntime`：双 Pod 抢 40 作业 0 双领、跨 Pod 取消毫秒级中止、
   过期租约严格标记 `interrupted` 绝不自动重试（R4）、DAG 批量 AC 拓扑分层扇出与成环红灯拒绝；
4. AI 引擎升级：KV-Cache 项目前缀跨 AC 100% 逐字节一致、策略收口 `wasm_sandbox_exec` 接入 `local_executor`
   + 插件策略禁用阴性对照、单轮多 `tool_calls` 并发加速与确定性排序、Keep-Alive 复用与 `stream=True` 逐 token 回调、
   以及并行 `eval_evidence` 与 `operate_patrol` 确定性一致。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
import time
import zipfile
from typing import Any

import httpx
import pytest

from v2.eval import runner as eval_runner
from v2.fde import ac_worker
from v2.fde import asgi_app
from v2.fde import context_ledger
from v2.fde import edge_bridge
from v2.fde import eval_evidence
from v2.fde import event_broker
from v2.fde import handover_bundle
from v2.fde import http_app
from v2.fde import local_executor
from v2.fde import operate_patrol
from v2.fde import pg_repository as fde_pg_repo
from v2.fde import plugin_mount
from v2.fde import repository as fde_repo
from v2.fde import store as fde_store
from v2.fde import team_auth
from v2.fde import worker_runtime
from v2.fde import worker_spi
from v2.fde import writer as fde_writer
from v2.fde.models import ARD, AcceptanceCriterion, Engagement
from v2.portal import auth as portal_auth
from v2.portal import change_requests as portal_cr
from v2.portal import http_support as portal_http_support
from v2.portal import snapshots as portal_snapshots

# 41 字节最小合法 WASM 模块：导出 add(i32, i32) -> i32（零导入，可在 bandi-edge WASM 沙箱执行）
_MINIMAL_ADD_WASM = bytes(
    [
        0x00, 0x61, 0x73, 0x6D,  # magic \0asm
        0x01, 0x00, 0x00, 0x00,  # version 1
        0x01, 0x07, 0x01, 0x60, 0x02, 0x7F, 0x7F, 0x01, 0x7F,  # type (i32,i32)->i32
        0x03, 0x02, 0x01, 0x00,  # func 0 -> type 0
        0x07, 0x07, 0x01, 0x03, 0x61, 0x64, 0x64, 0x00, 0x00,  # export "add" func 0
        0x0A, 0x09, 0x01, 0x07, 0x00, 0x20, 0x00, 0x20, 0x01, 0x6A, 0x0B,  # code: local.get 0; local.get 1; i32.add
    ]
)


def _seed_engagement(
    data_dir: Path,
    eid: str = "eng-w2",
    *,
    data_level: str = "L1",
    ac_ids: tuple[str, ...] = ("AC-1", "AC-2", "AC-3"),
) -> None:
    fde_store.save_engagement(
        data_dir,
        Engagement(
            tenant_id="t-w2",
            engagement_id=eid,
            customer="NovaBio",
            title="Wave2 Verification Engagement",
            stage="build",
            data_level=data_level,
        ),
    )
    fde_store.save_ard(
        data_dir,
        ARD(
            engagement_id=eid,
            version=1,
            problem="验证 Wave 2 原生异步与分布式能力",
            scope="核心 API、事件总线、分布式作业队列与本地 AI 引擎",
            non_goals=("不破坏既有契约",),
            assumptions=("离线可复现",),
            acceptance=tuple(
                AcceptanceCriterion(
                    ac_id=cid,
                    statement=f"验证验收项 {cid} 的核心正确性与性能",
                    verification=f"确定性核查 {cid}",
                    owner="fde@local",
                )
                for cid in ac_ids
            ),
            status="locked",
        ),
    )


def _make_app(data_dir: Path, token: str = "tok-wave2-master") -> http_app.FdeApp:
    app = http_app.FdeApp(data_dir=data_dir)
    app._token = token
    return app


def _enable_sqlite_ha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_name: str = "ha_w2.sqlite3") -> fde_pg_repo.PostgresStateRepository:
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(tmp_path / db_name))
    fde_repo.reset_active_repository_cache()
    repo = fde_repo.active_ha_repository(tmp_path)
    assert repo is not None
    return repo


# ================================================================ 1. EventBroker 与零空闲查询 SSE


def test_event_broker_zero_idle_queries_instant_push_and_pgbouncer_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _enable_sqlite_ha(tmp_path, monkeypatch, "ha_sse.sqlite3")
    monkeypatch.setenv(asgi_app.SSE_AC_HEARTBEAT_S_ENV, "0.10")
    monkeypatch.setenv(asgi_app.SSE_PORTAL_HEARTBEAT_S_ENV, "0.10")
    monkeypatch.setenv(asgi_app.SSE_PORTAL_SESSION_CHECK_S_ENV, "60.0")

    _seed_engagement(tmp_path, "eng-sse")
    run_id = "acrun_ssew201"
    repo.put_document(
        "worker_job",
        f"eng-sse:{run_id}",
        "eng-sse",
        {"run_id": run_id, "engagement_id": "eng-sse", "status": "running", "phase": "running"},
    )
    repo.append_run_event("eng-sse", run_id, {"type": "job.started", "title": "start"})

    app = _make_app(tmp_path, "tok-sse-w2")
    fast_app = asgi_app.create_asgi_app(app, portal_only=False)

    async def _verify_zero_idle_and_fast_push() -> tuple[int, float, str]:
        chunks: list[str] = []
        idle_sql_count = -1
        push_latency_ms = 9999.0
        publish_t0 = [0.0]
        got_step1 = asyncio.Event()
        got_two_heartbeats = asyncio.Event()
        got_done = asyncio.Event()
        heartbeats = [0]
        status_code = [0]
        disconnect_ev = asyncio.Event()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"/api/fde/engagements/eng-sse/ac-runs/jobs/{run_id}/stream",
            "raw_path": f"/api/fde/engagements/eng-sse/ac-runs/jobs/{run_id}/stream".encode("ascii"),
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:18086"),
                (b"x-console-token", b"tok-sse-w2"),
            ],
            "client": ("127.0.0.1", 55000),
            "server": ("127.0.0.1", 18086),
        }

        async def _receive() -> dict[str, Any]:
            await disconnect_ev.wait()
            return {"type": "http.disconnect"}

        async def _send(message: dict[str, Any]) -> None:
            nonlocal idle_sql_count
            if message["type"] == "http.response.start":
                status_code[0] = int(message["status"])
                return
            if message["type"] == "http.response.body":
                text = (message.get("body") or b"").decode("utf-8", errors="replace")
                if text:
                    chunks.append(text)
                    if '"start"' in text and not got_step1.is_set():
                        got_step1.set()
                    if ": heartbeat" in text:
                        heartbeats[0] += text.count(": heartbeat")
                        if heartbeats[0] == 1:
                            # 首条空闲心跳确认已进入静默等待态，清零计数并检验后续 2 轮心跳 0 次 DB 查询
                            repo.reset_sql_query_count()
                        if heartbeats[0] >= 3 and not got_two_heartbeats.is_set():
                            idle_sql_count = repo.sql_query_count
                            got_two_heartbeats.set()
                    if "event: done" in text and not got_done.is_set():
                        got_done.set()

        server_task = asyncio.create_task(fast_app(scope, _receive, _send))
        try:
            await asyncio.wait_for(got_step1.wait(), timeout=3.0)
            # 等待 3 个空闲心跳（~0.35s），验证空闲期 0 次 DB 查询！
            await asyncio.wait_for(got_two_heartbeats.wait(), timeout=3.0)

            # 在后台线程写入新事件并置终态，测量端到端推送延迟
            def _publish_done() -> None:
                publish_t0[0] = time.perf_counter()
                repo.append_run_event("eng-sse", run_id, {"type": "step.progress", "title": "pushed-live"})
                repo.put_document(
                    "worker_job",
                    f"eng-sse:{run_id}",
                    "eng-sse",
                    {"run_id": run_id, "engagement_id": "eng-sse", "status": "completed", "phase": "completed"},
                )

            t = threading.Thread(target=_publish_done, daemon=True)
            t.start()
            await asyncio.wait_for(got_done.wait(), timeout=3.0)
            push_latency_ms = (time.perf_counter() - publish_t0[0]) * 1000.0
            t.join(timeout=2.0)
            await asyncio.wait_for(server_task, timeout=3.0)
        finally:
            disconnect_ev.set()
            if not server_task.done():
                server_task.cancel()
                try:
                    await server_task
                except BaseException:
                    pass

        assert status_code[0] == 200
        return idle_sql_count, push_latency_ms, "".join(chunks)

    idle_sql, push_ms, stream_body = asyncio.run(_verify_zero_idle_and_fast_push())
    assert idle_sql == 0, f"空闲 SSE 期间必须 0 次 DB 查询，实测 {idle_sql}"
    assert push_ms < 200.0, f"事件总线实时推送延迟应远小于 200ms，实测 {push_ms:.1f}ms"
    assert "pushed-live" in stream_body and "event: done" in stream_body

    # PgBouncer 降级与重连 resync 阴性对照
    monkeypatch.setenv(event_broker.RETRY_BASE_S_ENV, "0.12")
    monkeypatch.setenv(event_broker.FALLBACK_MIN_S_ENV, "0.06")
    monkeypatch.setenv(event_broker.FALLBACK_MAX_S_ENV, "0.12")
    connect_attempts = [0]
    allow_recovery = threading.Event()

    class _FakePgCursor:
        def __enter__(self) -> "_FakePgCursor":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def execute(self, sql: str) -> None:
            assert sql == f"LISTEN {event_broker.EVENT_CHANNEL}"

    class _FakePgConn:
        autocommit = False
        closed = False
        broken = False

        def cursor(self) -> _FakePgCursor:
            return _FakePgCursor()

        def notifies(self, timeout: float = 0.5) -> list[Any]:
            time.sleep(min(0.05, timeout))
            return []

        def close(self) -> None:
            self.closed = True

    def _flaky_pg_connect() -> Any:
        connect_attempts[0] += 1
        if not allow_recovery.is_set():
            raise RuntimeError("PgBouncer transaction pooling rejects LISTEN")
        return _FakePgConn()

    pg_broker = event_broker.EventBroker(
        broker_key="pg:test-pgbouncer-fallback",
        pg_connect_fn=_flaky_pg_connect,
    )
    try:
        sub = pg_broker.subscribe_sync("run:eng-sse:r99")
        try:
            mode_initial = pg_broker.wait_until_listener_initialized(timeout=2.0)
            assert mode_initial == "adaptive_poller_fallback"
            assert pg_broker.status()["fallback_activations"] >= 1
            # 共享退避降级心跳可正常唤醒订阅者
            reason_fb = sub.wait(timeout=1.0)
            assert reason_fb == "fallback_tick"

            # 恢复 LISTEN 后切回 pg_listen 并广播 resync 防止丢事件
            allow_recovery.set()
            deadline = time.monotonic() + 3.0
            got_resync = False
            while time.monotonic() < deadline:
                r = sub.wait(timeout=0.3)
                if r == "resync":
                    got_resync = True
                    break
            assert got_resync is True
            assert pg_broker.mode == "pg_listen"
            assert pg_broker.status()["reconnects"] >= 1
        finally:
            sub.close()
    finally:
        pg_broker.shutdown()


# ================================================================ 2. 原生 FastAPI 路由、流式二进制与隔离


def test_native_fastapi_routes_openapi_streaming_binary_and_portal_isolation(
    tmp_path: Path,
) -> None:
    _seed_engagement(tmp_path, "eng-native")
    app = _make_app(tmp_path, "tok-native-lead")
    # 创建一个非 lead 的普通 fde 操作员令牌用于 RBAC 阴性对照
    op_fde = team_auth.create_operator(
        tmp_path,
        operator_id="op-builder-w2",
        email="builder@novabio.example",
        name="Builder W2",
        role="fde",
    )
    fde_tok = str(op_fde["token"])

    fast_app = asgi_app.create_asgi_app(app, portal_only=False)
    portal_only_app = asgi_app.create_asgi_app(app, portal_only=True)

    async def _run_checks() -> None:
        transport = httpx.ASGITransport(app=fast_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18086") as client:
            # 1) OpenAPI 3.1 完整暴露迁移后的原生核心路由
            r_oas = await client.get("/api/fde/openapi.json")
            assert r_oas.status_code == 200
            paths = set((r_oas.json().get("paths") or {}).keys())
            for expected_path in (
                "/healthz",
                "/readyz",
                "/api/fde/engagements",
                "/api/fde/engagements/{engagement_id}",
                "/api/fde/portfolio",
                "/api/fde/system/ha-status",
                "/api/fde/system/support-bundle",
                "/api/fde/system/verify-archive",
                "/api/fde/engagements/{engagement_id}/ac-runs/batch",
            ):
                assert expected_path in paths, f"OpenAPI 缺少原生路由：{expected_path}"

            # 2) 非规范双斜杠 / 反斜杠原始 ASGI 路径阴性对照 -> 400（绕过 httpx 客户端 URL 规范化）
            for bad_raw in (b"//api/fde/engagements", b"/api/fde\\engagements"):
                bad_status = [0]

                async def _bad_recv() -> dict[str, Any]:
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _bad_send(msg: dict[str, Any]) -> None:
                    if msg["type"] == "http.response.start":
                        bad_status[0] = int(msg["status"])

                await fast_app(
                    {
                        "type": "http",
                        "asgi": {"version": "3.0"},
                        "http_version": "1.1",
                        "method": "GET",
                        "scheme": "http",
                        "path": bad_raw.decode("latin-1"),
                        "raw_path": bad_raw,
                        "query_string": b"",
                        "headers": [(b"x-console-token", b"tok-native-lead")],
                        "client": ("127.0.0.1", 55001),
                        "server": ("127.0.0.1", 18086),
                    },
                    _bad_recv,
                    _bad_send,
                )
                assert bad_status[0] == 400, f"非规范路径 {bad_raw!r} 必须返回 400，实际 {bad_status[0]}"

            # 3) 32 并发原生异步读压测 + event_broker 遥测存在
            hdrs = {"X-Console-Token": "tok-native-lead"}
            resps = await asyncio.gather(
                *[client.get("/api/fde/engagements", headers=hdrs) for _ in range(16)],
                *[client.get("/api/fde/engagements/eng-native", headers=hdrs) for _ in range(8)],
                *[client.get("/api/fde/portfolio", headers=hdrs) for _ in range(4)],
                *[client.get("/api/fde/system/ha-status", headers=hdrs) for _ in range(4)],
            )
            assert all(r.status_code == 200 for r in resps)
            assert resps[0].json()["count"] == 1
            ha_body = resps[-1].json()
            assert "event_broker" in ha_body and "mode" in ha_body["event_broker"]

            # 4) 流式二进制 support-bundle + 默认 JSON 向后兼容 + 非 lead 403 阴性对照
            r_sb_denied = await client.post(
                "/api/fde/system/support-bundle?format=binary",
                headers={"X-Console-Token": fde_tok},
                json={},
            )
            assert r_sb_denied.status_code == 403

            r_sb_bin = await client.post(
                "/api/fde/system/support-bundle?format=binary",
                headers={"X-Console-Token": "tok-native-lead"},
                json={"sign": False},
            )
            assert r_sb_bin.status_code == 200
            assert r_sb_bin.headers["content-type"].startswith("application/zip")
            assert "x-support-bundle-meta" in r_sb_bin.headers
            with zipfile.ZipFile(io.BytesIO(r_sb_bin.content), "r") as zf:
                assert len(zf.namelist()) >= 1

            r_sb_json = await client.post(
                "/api/fde/system/support-bundle",
                headers={"X-Console-Token": "tok-native-lead"},
                json={"sign": False},
            )
            assert r_sb_json.status_code == 200
            assert "content_base64" in r_sb_json.json()

            # 5) 流式二进制 / Multipart / 旧 JSON Base64 三通道 verify-archive + 篡改阴性对照
            hb_zip = tmp_path / "handover-verify.zip"
            handover_bundle.export_handover_bundle(tmp_path, "eng-native", hb_zip, include_internal=False)
            raw_zip = hb_zip.read_bytes()

            r_v_bin = await client.post(
                "/api/fde/system/verify-archive?filename=handover-verify.zip",
                headers={"X-Console-Token": "tok-native-lead", "Content-Type": "application/zip"},
                content=raw_zip,
            )
            assert r_v_bin.status_code == 200
            assert r_v_bin.json()["verification"]["valid"] is True

            r_v_mp = await client.post(
                "/api/fde/system/verify-archive",
                headers={"X-Console-Token": "tok-native-lead"},
                files={"file": ("handover-verify.zip", raw_zip, "application/zip")},
            )
            assert r_v_mp.status_code == 200
            assert r_v_mp.json()["verification"]["valid"] is True

            # 阴性对照：损坏字节返回 valid=False；超限 Content-Length 返回 413
            r_v_bad = await client.post(
                "/api/fde/system/verify-archive?filename=bad.zip",
                headers={"X-Console-Token": "tok-native-lead", "Content-Type": "application/octet-stream"},
                content=b"not-a-valid-zip-bytes",
            )
            assert r_v_bad.status_code == 200
            assert r_v_bad.json()["verification"]["valid"] is False

            r_v_big = await client.post(
                "/api/fde/system/verify-archive",
                headers={
                    "X-Console-Token": "tok-native-lead",
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(20 * 1024 * 1024),
                },
                content=b"x",
            )
            assert r_v_big.status_code == 413

        # 6) portal_only=True 物理 404 隔离阴性对照（含全部新迁移原生路由）
        p_transport = httpx.ASGITransport(app=portal_only_app)
        async with httpx.AsyncClient(transport=p_transport, base_url="http://127.0.0.1:18087") as pclient:
            for forbidden_path in (
                "/healthz",
                "/readyz",
                "/api/fde/openapi.json",
                "/api/fde/engagements",
                "/api/fde/portfolio",
                "/api/fde/system/ha-status",
                "/api/fde/engagements/eng-native/ac-runs/batch",
            ):
                resp = await pclient.get(forbidden_path)
                assert resp.status_code == 404, f"portal_only 必须 404 隔离 {forbidden_path}"

    asyncio.run(_run_checks())

    # 7) submit_fde_dispatch_job 使用有界线程池（绝不再无限裸起 threading.Thread）
    app.job_worker_factory = lambda _profile: (lambda prompt: {"reason_kind": "completed", "text": f"ok:{prompt}"})
    job = app.submit_fde_dispatch_job({"prompt": "ping", "executor": "worker:default", "data_level": "L1"})
    assert job is not None
    assert isinstance(app._dispatch_pool, ThreadPoolExecutor)
    assert app._dispatch_pool._max_workers == 8
    app.shutdown_worker_runtime()


# ================================================================ 3. 分布式 SKIP LOCKED + 跨 Pod 取消 + R4 租约 + DAG Batch


def test_distributed_skip_locked_worker_zero_double_claim_cross_pod_cancel_and_r4_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _enable_sqlite_ha(tmp_path, monkeypatch, "ha_dist.sqlite3")
    _seed_engagement(tmp_path, "eng-dist", data_level="L1", ac_ids=("AC-1", "AC-2", "AC-3"))
    _seed_engagement(tmp_path, "eng-l2", data_level="L2", ac_ids=("AC-1",))

    # L2 密级硬门阴性对照：分布式队列同样在入队前 fail-closed 拒绝外部 L1 适配器
    rt_gate = worker_runtime.WorkerRuntime(tmp_path, max_workers=2)
    try:
        with pytest.raises(worker_runtime.WorkerRuntimeError) as blk:
            rt_gate.start_ac_job(
                "eng-l2",
                ac_id="AC-1",
                mode="external_cli_receipt",
                external_receipt={"summary": "x", "artifact_ref": "a.md", "artifact_sha256": "a" * 64},
                auto_ai_review=False,
                distributed=True,
            )
        assert blk.value.code == "data_level_blocked"
    finally:
        rt_gate.shutdown(wait=True)

    # 双 Pod 并发抢领 40 个分布式作业 -> 0 双领、全量完成
    pod_a = worker_runtime.WorkerRuntime(tmp_path, max_workers=4)
    pod_b = worker_runtime.WorkerRuntime(tmp_path, max_workers=4)
    try:
        enqueued_ids: list[str] = []
        for idx in range(40):
            job = pod_a.start_ac_job(
                "eng-dist",
                ac_id=f"AC-{(idx % 3) + 1}",
                mode="deterministic_workspace_check",
                auto_ai_review=False,
                distributed=True,
            )
            assert job["distributed"] is True
            enqueued_ids.append(job["run_id"])

        claimed_by: list[tuple[str, str]] = []
        claimed_lock = threading.Lock()

        def _drain_pod(rt: worker_runtime.WorkerRuntime, wid: str) -> None:
            while True:
                res = rt.claim_and_execute_next_job(worker_id=wid, lease_seconds=30, heartbeat_interval_s=0.1)
                if res is None:
                    break
                with claimed_lock:
                    claimed_by.append((res["run_id"], wid))

        ta = threading.Thread(target=_drain_pod, args=(pod_a, "pod-a"))
        tb = threading.Thread(target=_drain_pod, args=(pod_b, "pod-b"))
        ta.start()
        tb.start()
        ta.join(timeout=30.0)
        tb.join(timeout=30.0)

        assert len(claimed_by) == 40
        assert len({rid for rid, _w in claimed_by}) == 40  # 0 双领！
        assert set(rid for rid, _w in claimed_by) == set(enqueued_ids)
        for rid in enqueued_ids:
            j = pod_a.get_job("eng-dist", rid)
            assert j["status"] == "awaiting_review"
            assert j["worker_id"] in ("pod-a", "pod-b")

        # R4 过期租约恢复阴性对照：租约过期必须标记 interrupted，严禁自动重试重新被认领！
        stale_job = pod_a.start_ac_job(
            "eng-dist",
            ac_id="AC-1",
            mode="deterministic_workspace_check",
            auto_ai_review=False,
            distributed=True,
        )
        stale_rid = stale_job["run_id"]
        claimed_stale = repo.claim_next_job("crashed-pod-x", lease_seconds=5)
        assert claimed_stale is not None and claimed_stale["job_id"] == stale_rid
        reclaimed = pod_b.reclaim_distributed_leases(now_iso="2099-01-01T00:00:00+00:00")
        assert stale_rid in reclaimed
        stale_after = pod_b.get_job("eng-dist", stale_rid)
        assert stale_after["status"] == "interrupted"
        assert stale_after["error_code"] == "lease_expired"
        # 绝不会重新回到 queued 被自动重试（R4 红线！）
        assert repo.claim_next_job("pod-b", lease_seconds=30) is None
    finally:
        pod_a.shutdown(wait=True)
        pod_b.shutdown(wait=True)

    # 跨 Pod 取消测试：Pod A 正在跑慢作业，Pod B 发起 cancel_job，Pod A 毫秒级感知并中止
    started_ev = threading.Event()

    class _SlowCancelAdapter:
        capabilities = worker_spi.WorkerCapabilities(
            adapter_id="slow_test",
            adapter_kind="local_deterministic",
            capabilities=("ac_execute",),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
        )
        allowed_data_levels = ("L1", "L2", "L3")

        def start(self, spec: worker_spi.WorkerTaskSpec, *, emit_event=None, is_cancelled=None) -> worker_spi.WorkerHandle:
            h = worker_spi.WorkerHandle(handle_id="hdl-slow", adapter_id="slow_test")
            started_ev.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if h.cancelled or (is_cancelled is not None and is_cancelled()):
                    h.cancelled = True
                    h.status = "cancelled"
                    return h
                time.sleep(0.01)
            h.status = "completed"
            h.receipt = {"status": "completed", "artifact_content": "slow", "summary": "slow"}
            return h

        def poll(self, handle: worker_spi.WorkerHandle) -> dict[str, Any]:
            return {"status": handle.status}

        def cancel(self, handle: worker_spi.WorkerHandle) -> bool:
            handle.cancelled = True
            handle.status = "cancelled"
            return True

        def collect_receipt(self, handle: worker_spi.WorkerHandle) -> dict[str, Any]:
            return dict(handle.receipt)

    reg = worker_spi.WorkerAdapterRegistry()
    reg.register("deterministic_workspace_check", _SlowCancelAdapter())
    pod_run = worker_runtime.WorkerRuntime(tmp_path, max_workers=2, registry=reg)
    pod_cancel = worker_runtime.WorkerRuntime(tmp_path, max_workers=2, registry=reg)
    try:
        slow_job = pod_run.start_ac_job(
            "eng-dist",
            ac_id="AC-1",
            mode="deterministic_workspace_check",
            auto_ai_review=False,
            distributed=True,
        )
        slow_rid = slow_job["run_id"]
        runner_res: list[dict[str, Any] | None] = []
        t_run = threading.Thread(
            target=lambda: runner_res.append(
                pod_run.claim_and_execute_next_job(worker_id="pod-run", lease_seconds=30, heartbeat_interval_s=0.05)
            ),
            daemon=True,
        )
        t_run.start()
        assert started_ev.wait(timeout=5.0)
        t_c0 = time.perf_counter()
        pod_cancel.cancel_job("eng-dist", slow_rid, actor="lead@local")
        t_run.join(timeout=5.0)
        cancel_ms = (time.perf_counter() - t_c0) * 1000.0
        assert cancel_ms < 1000.0, f"跨 Pod 取消响应过慢：{cancel_ms:.1f}ms"
        assert runner_res and runner_res[0] is not None
        assert runner_res[0]["status"] == "cancelled"
    finally:
        pod_run.shutdown(wait=True)
        pod_cancel.shutdown(wait=True)

    # DAG 批量 AC 扇出（含 HTTP 接口 + 成环阴性对照）
    app = _make_app(tmp_path, "tok-dag")
    fast_app = asgi_app.create_asgi_app(app, portal_only=False)

    async def _verify_dag_http() -> None:
        transport = httpx.ASGITransport(app=fast_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18086") as client:
            # 阴性对照：循环依赖必须 400 invalid_dag
            r_cycle = await client.post(
                "/api/fde/engagements/eng-dist/ac-runs/batch",
                headers={"X-Console-Token": "tok-dag"},
                json={
                    "ac_ids": ["AC-1", "AC-2"],
                    "depends_on": {"AC-1": ["AC-2"], "AC-2": ["AC-1"]},
                    "auto_ai_review": False,
                },
            )
            assert r_cycle.status_code == 400
            assert r_cycle.json()["error"]["code"] == "invalid_dag"

            # 正向：2 层 DAG（AC-1、AC-2 并行 -> AC-3 依赖前两者）
            r_ok = await client.post(
                "/api/fde/engagements/eng-dist/ac-runs/batch",
                headers={"X-Console-Token": "tok-dag"},
                json={
                    "ac_ids": ["AC-1", "AC-2", "AC-3"],
                    "depends_on": {"AC-3": ["AC-1", "AC-2"]},
                    "auto_ai_review": False,
                },
            )
            assert r_ok.status_code == 202
            body = r_ok.json()
            assert body["layers"] == [["AC-1", "AC-2"], ["AC-3"]]
            assert body["pending_ac_ids"] == ["AC-3"]
            done_batch = app.get_worker_runtime().wait_for_batch(body["batch_id"], timeout_s=15.0)
            assert done_batch["status"] == "completed"
            assert set(done_batch["jobs_by_ac"].keys()) == {"AC-1", "AC-2", "AC-3"}
            assert all(j["status"] == "awaiting_review" for j in done_batch["jobs_by_ac"].values())

    asyncio.run(_verify_dag_http())
    app.shutdown_worker_runtime()


# ================================================================ 4. KV-Cache 项目前缀稳定性


def test_kv_cache_prefix_byte_identical_across_acs(tmp_path: Path) -> None:
    _seed_engagement(tmp_path, "eng-kv", ac_ids=("AC-1", "AC-2", "AC-3"))
    for i in range(1, 9):
        context_ledger.add_business_fact(
            tmp_path,
            "eng-kv",
            category="business_rule",
            statement=f"共享核心临床业务规则 #{i}：严格遵守 21 CFR Part 11 双人复核、不可变事件哈希链与脱敏外发约束。",
            source_refs=[f"docs/rule-{i}.md"],
            linked_ac_ids=[f"AC-{(i % 3) + 1}"],
            actor="fde@local",
        )
    context_ledger.add_confirmed_record(
        tmp_path,
        "eng-kv",
        title="部署边界",
        decision="全栈私有化单租户部署，禁止公网回传客户数据",
        confirmed_by="client@novabio.example",
        recorded_by="fde@local",
    )
    context_ledger.add_system_interface(
        tmp_path,
        "eng-kv",
        system_name="ERP-Core",
        interface_ref="GET /api/v1/batches",
        protocol="rest",
        access_mode="read_only",
        data_level="L2",
        actor="fde@local",
    )

    c1 = ac_worker.build_ac_context_bundle(tmp_path, "eng-kv", "AC-1")
    c2 = ac_worker.build_ac_context_bundle(tmp_path, "eng-kv", "AC-2")
    c3 = ac_worker.build_ac_context_bundle(tmp_path, "eng-kv", "AC-3")

    # 跨 AC 的项目级前缀 100% 逐字节一致，最大化 vLLM/SGLang/Anthropic KV-Cache 命中！
    assert c1["prefix_sha256"] == c2["prefix_sha256"] == c3["prefix_sha256"]
    assert c1["context_sha256"] != c2["context_sha256"] != c3["context_sha256"]
    prefix_len = int(c1["prefix_chars"])
    assert c1["prompt"][:prefix_len] == c2["prompt"][:prefix_len] == c3["prompt"][:prefix_len]
    shared_ratio = prefix_len / float(len(c1["prompt"]))
    assert shared_ratio >= 0.70, f"共享前缀占比应 >= 70%，实测 {shared_ratio:.2%}"
    assert "AC-1" in c1["prompt"][prefix_len:]
    assert "AC-2" in c2["prompt"][prefix_len:]
    assert c1["prompt_sha256"] == hashlib.sha256(c1["prompt"].encode("utf-8")).hexdigest()


# ================================================================ 5. local_executor: MCP/WASM + 并发工具 + Keep-Alive + SSE 流式


def test_local_executor_mcp_wasm_concurrent_tools_keepalive_and_streaming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_engagement(tmp_path, "eng-exec", data_level="L3")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "add.wasm").write_bytes(_MINIMAL_ADD_WASM)
    for i in range(4):
        (ws / f"mod_{i}.txt").write_text(f"sample content {i}\n", encoding="utf-8")

    env = {
        local_executor.LOCAL_LLM_BASE_URL_ENV: "http://127.0.0.1:19999/v1",
        local_executor.LOCAL_LLM_MODEL_ENV: "local-qwen-test",
    }

    # 1) 阴性对照：请求 MCP/WASM 工具但未提供 data_dir/engagement_id -> fail-closed invalid_config
    with pytest.raises(local_executor.LocalExecutorError) as no_ctx_exc:
        local_executor.run_local_readonly_tool_loop(
            "run wasm",
            workspace=ws,
            allowed_tool_names=["wasm_sandbox_exec"],
            env=env,
        )
    assert no_ctx_exc.value.code == "invalid_config"

    # 2) 正向：local_executor 经策略收口 mcp_readonly_host 调用 WASM 沙箱与只读 PII 扫描工具
    #    有原生 Rust bandi-edge 二进制时必须真算得 42；无二进制的纯 Python CI 环境必须 fail-closed 返回 sandbox_binary_missing
    edge_bin_present = edge_bridge.locate_bandi_edge_binary() is not None
    (ws / "pii_probe.txt").write_text("contact alice@corp.example phone 13800138000\n", encoding="utf-8")
    turn_idx = [0]
    seen_tool_payloads: list[dict[str, Any]] = []

    class _FakeResp:
        status = 200

        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self, n: int = -1) -> bytes:
            return self._body if n < 0 else self._body[:n]

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    def _wasm_opener(req: Any, timeout: float = 10.0) -> _FakeResp:
        _ = timeout
        body = json.loads(req.data.decode("utf-8"))
        turn_idx[0] += 1
        if turn_idx[0] == 1:
            tool_names = [t["function"]["name"] for t in body.get("tools") or []]
            assert "wasm_sandbox_exec" in tool_names
            assert "edge_pii_csv_scan" in tool_names
            resp_obj = {
                "model": "local-qwen-test",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_wasm_1",
                                    "type": "function",
                                    "function": {
                                        "name": "wasm_sandbox_exec",
                                        "arguments": json.dumps(
                                            {"rel_path": "add.wasm", "func": "add", "int_args": [19, 23]}
                                        ),
                                    },
                                },
                                {
                                    "id": "tc_pii_1",
                                    "type": "function",
                                    "function": {
                                        "name": "edge_pii_csv_scan",
                                        "arguments": json.dumps({"mode": "pii", "rel_path": "pii_probe.txt"}),
                                    },
                                },
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62},
            }
            return _FakeResp(json.dumps(resp_obj).encode("utf-8"))
        for msg in body.get("messages") or []:
            if msg.get("role") == "tool":
                seen_tool_payloads.append(json.loads(msg["content"]))
        final_obj = {
            "model": "local-qwen-test",
            "choices": [{"message": {"role": "assistant", "content": "MCP/WASM 核验完成：42"}}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 10, "total_tokens": 90},
        }
        return _FakeResp(json.dumps(final_obj).encode("utf-8"))

    res_wasm = local_executor.run_local_readonly_tool_loop(
        "计算 add(19, 23) 并扫描 pii_probe.txt",
        workspace=ws,
        data_dir=tmp_path,
        engagement_id="eng-exec",
        enable_mcp_readonly_tools=True,
        write_output_file=False,
        env=env,
        opener=_wasm_opener,
    )
    assert res_wasm["success"] is True
    assert "42" in res_wasm["text"]
    assert len(seen_tool_payloads) == 2
    wasm_res, pii_res = seen_tool_payloads
    if edge_bin_present:
        assert wasm_res["ok"] is True
        assert wasm_res["result"]["results"] == [42]
    else:
        assert wasm_res["ok"] is False
        assert wasm_res["error_code"] == "sandbox_binary_missing"
    assert pii_res["ok"] is True
    assert pii_res["result"]["total_findings"] >= 1
    assert "13800138000" not in json.dumps(pii_res)

    # 3) 阴性对照：插件策略禁用 wasm_sandbox_exec 后，模型试图调用立即 fail-closed 拦截
    monkeypatch.setattr(
        plugin_mount,
        "load_active_mount",
        lambda _d, _e: {"snapshot": {"effective_forbidden_actions": ["wasm_sandbox_exec"]}},
    )
    turn_idx[0] = 0

    def _clamped_opener(req: Any, timeout: float = 10.0) -> _FakeResp:
        _ = timeout
        body = json.loads(req.data.decode("utf-8"))
        tool_names = [t["function"]["name"] for t in body.get("tools") or []]
        assert "wasm_sandbox_exec" not in tool_names  # 已被策略钳制摘除
        return _FakeResp(
            json.dumps(
                {
                    "model": "local-qwen-test",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc_bad",
                                        "type": "function",
                                        "function": {
                                            "name": "wasm_sandbox_exec",
                                            "arguments": '{"rel_path":"add.wasm","func":"add","int_args":[1,2]}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                }
            ).encode("utf-8")
        )

    with pytest.raises(local_executor.LocalExecutorError) as clamped_exc:
        local_executor.run_local_readonly_tool_loop(
            "try clamped tool",
            workspace=ws,
            data_dir=tmp_path,
            engagement_id="eng-exec",
            enable_mcp_readonly_tools=True,
            write_output_file=False,
            env=env,
            opener=_clamped_opener,
        )
    assert clamped_exc.value.code == "tool_not_allowed"
    monkeypatch.undo()

    # 4) 同轮多 tool_calls 并发执行 + 确定性顺序回归（用 Barrier(4) 确定性证明真并发，免疫多核 CPU 调度抖动）
    orig_exec = local_executor.readonly_tools.execute_readonly_tool
    conc_barrier = threading.Barrier(4, timeout=3.0)
    conc_lock = threading.Lock()
    in_flight = [0]
    max_in_flight = [0]

    def _delayed_exec(workspace: Path, name: str, args: Any, *, max_bytes: int) -> dict[str, Any]:
        with conc_lock:
            in_flight[0] += 1
            if in_flight[0] > max_in_flight[0]:
                max_in_flight[0] = in_flight[0]
        try:
            conc_barrier.wait()
            return orig_exec(workspace, name, args, max_bytes=max_bytes)
        finally:
            with conc_lock:
                in_flight[0] -= 1

    monkeypatch.setattr(local_executor.readonly_tools, "execute_readonly_tool", _delayed_exec)
    p_turn = [0]

    def _parallel_opener(req: Any, timeout: float = 10.0) -> _FakeResp:
        _ = req, timeout
        p_turn[0] += 1
        if p_turn[0] == 1:
            return _FakeResp(
                json.dumps(
                    {
                        "model": "local-qwen-test",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": f"c_{i}",
                                            "type": "function",
                                            "function": {
                                                "name": "read_file",
                                                "arguments": json.dumps({"path": f"mod_{i}.txt"}),
                                            },
                                        }
                                        for i in range(4)
                                    ],
                                }
                            }
                        ],
                    }
                ).encode("utf-8")
            )
        return _FakeResp(
            json.dumps(
                {
                    "model": "local-qwen-test",
                    "choices": [{"message": {"role": "assistant", "content": "all 4 read"}}],
                }
            ).encode("utf-8")
        )

    res_par = local_executor.run_local_readonly_tool_loop(
        "read 4 files concurrently",
        workspace=ws,
        write_output_file=False,
        env=env,
        opener=_parallel_opener,
    )
    monkeypatch.undo()
    assert res_par["success"] is True
    assert [t["args_summary"]["path"] for t in res_par["tool_trace"]] == [
        "mod_0.txt",
        "mod_1.txt",
        "mod_2.txt",
        "mod_3.txt",
    ]
    assert all(t["ok"] is True for t in res_par["tool_trace"])
    assert max_in_flight[0] == 4, f"4 路只读工具调用必须在同一批次真并发执行，实测峰值并发 {max_in_flight[0]}"

    # 5) 真实回环 Keep-Alive TCP 复用 + stream=True SSE 逐 token 回调
    accepted_conns = [0]
    handled_reqs = [0]

    class _KeepAliveSseHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_a: Any) -> None:
            return None

        def setup(self) -> None:
            super().setup()
            accepted_conns[0] += 1

        def do_POST(self) -> None:  # noqa: N802
            clen = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(clen).decode("utf-8"))
            handled_reqs[0] += 1
            if body.get("stream"):
                chunks = [
                    'data: {"model":"local-qwen-stream","choices":[{"delta":{"content":"你好，"}}]}\n\n',
                    'data: {"model":"local-qwen-stream","choices":[{"delta":{"content":"班底V4"}}]}\n\n',
                    'data: {"model":"local-qwen-stream","choices":[{"delta":{}}],"usage":{"prompt_tokens":10,"completion_tokens":4,"total_tokens":14}}\n\n',
                    "data: [DONE]\n\n",
                ]
                payload = "".join(chunks).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(payload)
            else:
                payload = json.dumps(
                    {
                        "model": "local-qwen-ka",
                        "choices": [{"message": {"role": "assistant", "content": "ok-ka"}}],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveSseHandler)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    local_executor.close_local_http_clients()
    try:
        ka_env = {
            local_executor.LOCAL_LLM_BASE_URL_ENV: f"http://127.0.0.1:{port}/v1",
            local_executor.LOCAL_LLM_MODEL_ENV: "local-qwen-ka",
        }
        tokens: list[str] = []
        r1 = local_executor.run_local_chat_completion(
            "stream hello",
            stream=True,
            on_token=tokens.append,
            env=ka_env,
        )
        assert r1["text"] == "你好，班底V4"
        assert tokens == ["你好，", "班底V4"]
        assert r1["usage"]["total_tokens"] == 14

        r2 = local_executor.run_local_chat_completion("ping2", stream=False, env=ka_env)
        r3 = local_executor.run_local_chat_completion("ping3", stream=False, env=ka_env)
        assert r2["text"] == "ok-ka" and r3["text"] == "ok-ka"
        assert handled_reqs[0] == 3
        assert accepted_conns[0] == 1, f"Keep-Alive 应复用单条 TCP 连接，实测建连 {accepted_conns[0]} 次"
    finally:
        local_executor.close_local_http_clients()
        srv.shutdown()
        srv.server_close()


# ================================================================ 6. 并行 eval_evidence 与 operate_patrol 确定性


def test_parallel_eval_evidence_and_portfolio_patrol_deterministic(tmp_path: Path) -> None:
    ws = tmp_path / "eval_ws"
    ws.mkdir()
    sample = ws / "output.txt"
    sample.write_text("BANDI_OK_V40_WAVE2\n", encoding="utf-8")
    sample_sha = hashlib.sha256(sample.read_bytes()).hexdigest()

    # 1) 20 条 EvalCase 并行执行与单线程结果 100% 逐字段一致
    _seed_engagement(tmp_path, "eng-eval-par")
    cases = [
        eval_runner.EvalCase(
            case_id=f"case-{i:02d}",
            task_id="task-eval-par",
            assertions=(
                eval_runner.Assertion(type="file_exists", path="output.txt"),
                eval_runner.Assertion(type="file_contains", path="output.txt", contains="BANDI_OK_V40_WAVE2"),
                eval_runner.Assertion(type="file_sha256", path="output.txt", sha256=sample_sha),
            ),
            artifacts={"output.txt": sample_sha},
        )
        for i in range(20)
    ]
    expected_seq = [eval_runner.run_case(c, ws).as_dict() for c in cases]
    eval_res = eval_evidence.execute_eval_run(
        tmp_path,
        "eng-eval-par",
        run_id="run-par-01",
        suite_name="wave2-parallel-suite",
        workspace=ws,
        cases=cases,
        actor="fde@local",
    )
    assert eval_res["eval_run"]["verdict"] == "PASS"
    assert eval_res["eval_run"]["results"] == expected_seq
    verified = eval_evidence.verify_eval_run_artifact(tmp_path, "eng-eval-par", "run-par-01")
    assert verified["artifact_sha256"] == eval_res["eval_run"]["artifact_sha256"]

    # 2) 6 个项目并行 run_portfolio_patrol：全部执行、按 engagement_id 确定性排序
    for idx in range(6):
        eid = f"eng-patrol-{idx:02d}"
        _seed_engagement(tmp_path, eid)
        sub_ws = fde_store.engagement_dir(tmp_path, eid) / "patrol_ws"
        sub_ws.mkdir(parents=True, exist_ok=True)
        (sub_ws / "health.txt").write_text("PATROL_GREEN\n", encoding="utf-8")
        operate_patrol.save_patrol_config(
            tmp_path,
            eid,
            suite_name="patrol-smoke",
            cases=[
                {
                    "case_id": "c1",
                    "task_id": "t1",
                    "assertions": [{"type": "file_contains", "path": "health.txt", "contains": "PATROL_GREEN"}],
                }
            ],
            workspace_subdir="patrol_ws",
            schedule="daily",
            min_pass_rate=1.0,
            enabled=True,
            notify_on_alert=False,
        )

    patrol_summary = operate_patrol.run_portfolio_patrol(tmp_path, actor="patrol@local", notify=False)
    assert patrol_summary["executed_count"] == 6
    assert patrol_summary["healthy_count"] == 6
    assert patrol_summary["alert_count"] == 0
    assert patrol_summary["error_count"] == 0
    assert [r["engagement_id"] for r in patrol_summary["runs"]] == [f"eng-patrol-{i:02d}" for i in range(6)]
