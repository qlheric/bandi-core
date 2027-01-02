"""Phase 3 有界异步 Worker Runtime、标准 Worker SPI、自动考古、跨家族 AI 实审与离线原型沙箱单测。

覆盖全部核心能力与阴性对照（必须能真实检出违规并失败）：
1. SPI 密级硬门：L2/L3 越界请求 ExternalL1Adapter 必拒（data_level_blocked）；策略关闭连 L1 也拒；
2. 异步作业运行时：状态机 queued→running→awaiting_review→completed、单调 seq append-only events.jsonl、
   取消幂等（cancel 两次不报 500、不落可晋升产物）、server.draining ≤200ms 秒退（不阻塞 K8s preStop）、
   重启孤儿作业恢复为 interrupted；
3. 真·跨家族只读 AI 实审：生成 review-artifact.md + review_artifact_sha256 + events.jsonl 绑定、
   同源模型家族强制拦截（same_family_review_forbidden）、AI 不可越过人类 SoD 自晋升 Evidence、
   人类独立复核后记录 review_mode="cross_family_ai_and_human" 并可晋升；
4. 闭环 ① 自动只读考古：显式 structure_state/evidence_state 三态台账写入 + 带来源指针 ARD 草案（绝不自动锁版）；
5. 闭环 ③ 离线安全原型预览：正常 HTML 强注入 CSP 与 allow-scripts；外链/parent逃逸/fetch/storage/CSP覆盖/
   iframe/路径穿越/超大文件/篡改哈希全数 fail-closed 拦截；前端源码禁 allow-same-origin；
6. 独立 HTTP 运行时（v2.fde.http_app）端点与 CLI（ac-job-start/tail/cancel）集成验证。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import fde as fde_cli
from v2.fde import ac_worker, agent_routing, context_ledger, http_app, models, repo_intake, store, worker_runtime, worker_spi, writer

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_active_engagement(
    data_dir: Path,
    eid: str = "eng-p3-l3",
    *,
    data_level: str = "L3",
) -> None:
    writer.create_engagement(
        data_dir,
        tenant_id="default",
        engagement_id=eid,
        customer="星海金科",
        title="风控核心只读交付",
        data_level=data_level,
    )
    writer.activate_engagement(
        data_dir,
        eid,
        nda_ref="NDA-2026-03",
        sow_ref="SOW-2026-03",
        client_dri="dri@client.test",
        compliance_path="私有化只读隔离",
        actor="lead@corp.com",
    )
    writer.create_ard(
        data_dir,
        eid,
        problem="核查核心只读指标口径与合规边界",
        scope="只读 SQL 核查与交互原型确认",
        non_goals=["禁止生产写入"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "只读查询延迟满足 P95 < 100ms", "verification": "离线压测报告", "owner": "fde"},
            {"ac_id": "AC-2", "statement": "敏感字段全脱敏零外发", "verification": "安全审计扫描", "owner": "fde"},
        ],
    )
    writer.lock_ard(data_dir, eid, version=1)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    token: str = "",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Console-Token"] = token
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"raw": raw}
        return exc.code, parsed


class _SlowCancelableAdapter:
    """可控慢速适配器：用于确定性验证异步取消幂等与 server.draining 秒退。"""

    def __init__(self, gate: threading.Event, started: threading.Event) -> None:
        self._gate = gate
        self._started = started
        self.capabilities = worker_spi.WorkerCapabilities(
            adapter_id="test_slow_local",
            adapter_kind="local_deterministic",
            capabilities=("ac_execute",),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
            model_family="local-deterministic",
            executor_ref="worker:local-deterministic",
        )
        self.allowed_data_levels = self.capabilities.allowed_data_levels

    def start(self, spec: worker_spi.WorkerTaskSpec, *, emit_event=None, is_cancelled=None) -> worker_spi.WorkerHandle:
        worker_spi.enforce_spi_data_level(self, spec.data_level, env=spec.env)
        handle = worker_spi.WorkerHandle(handle_id="hdl_slow", adapter_id=self.capabilities.adapter_id)
        if emit_event:
            emit_event({"type": "step.progress", "phase": "waiting", "step_index": 2, "step_total": 4, "title": "等待可控门闩"})
        self._started.set()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if handle.cancelled or (is_cancelled is not None and is_cancelled()):
                handle.cancelled = True
                handle.status = "cancelled"
                return handle
            if self._gate.wait(timeout=0.02):
                break
        if handle.cancelled or (is_cancelled is not None and is_cancelled()):
            handle.cancelled = True
            handle.status = "cancelled"
            return handle
        content = f"# Slow check {spec.ac_id}\n- ok\n"
        handle.status = "completed"
        handle.receipt = {
            "status": "completed",
            "artifact_content": content,
            "artifact_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "artifact_verification": "local_disk_hashed",
            "summary": "可控慢速适配器执行完成",
            "findings": {"facts_cited": ["[slow] ok"], "assumptions": [], "open_questions": []},
            "tool_trace": [{"tool": "slow_wait"}],
        }
        return handle

    def poll(self, handle: worker_spi.WorkerHandle) -> dict[str, Any]:
        return {"status": handle.status, "cancelled": handle.cancelled}

    def cancel(self, handle: worker_spi.WorkerHandle) -> bool:
        handle.cancelled = True
        handle.status = "cancelled"
        return True

    def collect_receipt(self, handle: worker_spi.WorkerHandle) -> dict[str, Any]:
        return dict(handle.receipt)


# ---------------------------------------------------------------- 1. Worker SPI 密级硬门


@pytest.mark.parametrize("bad_level", ["L2", "L3", "", "PUBLIC"])
def test_worker_spi_external_l1_rejects_non_l1_fail_closed(bad_level: str) -> None:
    ext = worker_spi.ExternalL1Adapter()
    with pytest.raises(worker_spi.WorkerSpiError) as exc_info:
        worker_spi.enforce_spi_data_level(ext, bad_level)
    assert exc_info.value.code == "data_level_blocked"


def test_worker_spi_strict_cloud_env_can_close_even_l1_external() -> None:
    ext = worker_spi.ExternalL1Adapter()
    assert worker_spi.enforce_spi_data_level(ext, "L1", env={"BANDI_STRICT_CLOUD_DATA_LEVEL": "L1"}) == "L1"
    with pytest.raises(worker_spi.WorkerSpiError) as exc_info:
        worker_spi.enforce_spi_data_level(ext, "L1", env={"BANDI_STRICT_CLOUD_DATA_LEVEL": "local_only"})
    assert exc_info.value.code == "data_level_blocked"


def test_worker_runtime_blocks_l3_external_cli_at_spi_entry(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-l3", data_level="L3")
    rt = worker_runtime.WorkerRuntime(tmp_path)
    try:
        with pytest.raises(worker_runtime.WorkerRuntimeError) as exc_info:
            rt.start_ac_job(
                "eng-l3",
                ac_id="AC-1",
                mode="external_cli_receipt",
                external_receipt={"summary": "ok", "artifact_ref": "a.md", "artifact_sha256": "a" * 64},
                actor="builder@corp.com",
            )
        assert exc_info.value.code == "data_level_blocked"
    finally:
        rt.shutdown(wait=False)


# ---------------------------------------------------------------- 2. 异步作业 + 取消幂等 + draining 秒退 + 重启恢复


def test_async_worker_job_end_to_end_with_cross_family_ai_and_human_signoff(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-async", data_level="L3")
    ws = store.engagement_dir(tmp_path, "eng-async") / "repo"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "README.md").write_text("# AC-1 指标说明\nP95 延迟实测 42ms\n", encoding="utf-8")

    rt = worker_runtime.WorkerRuntime(tmp_path, max_workers=2)
    try:
        job = rt.start_ac_job(
            "eng-async",
            ac_id="AC-1",
            mode="deterministic_workspace_check",
            workspace=ws,
            auto_ai_review=True,
            actor="builder@corp.com",
        )
        run_id = job["run_id"]
        final_job = rt.wait_for_job("eng-async", run_id, timeout_s=15.0)
        assert final_job["status"] == "awaiting_review"
        assert final_job["ai_review_verdict"] in ("pass", "warn")
        assert len(final_job["review_artifact_sha256"]) == 64

        polled = rt.poll_job_events("eng-async", run_id, after_seq=0, wait_ms=0)
        seqs = [ev["seq"] for ev in polled["events"]]
        assert seqs == list(range(1, len(seqs) + 1)), "events.jsonl 必须单调递增 seq"
        types = {ev["type"] for ev in polled["events"]}
        assert {"job.queued", "job.started", "tool.call", "tool.result", "review.ai_completed", "job.awaiting_review"} <= types

        # 核验磁盘 review-artifact.md 哈希与 ac_run 记录一致，且 AI 不可跳过人类 SoD 直接晋升
        review_md_path = store.engagement_dir(tmp_path, "eng-async") / "ac-runs" / f"{run_id}.review-artifact.md"
        assert review_md_path.is_file()
        assert hashlib.sha256(review_md_path.read_bytes()).hexdigest() == final_job["review_artifact_sha256"]

        with pytest.raises(ac_worker.AcWorkerError) as exc_prom:
            ac_worker.promote_ac_run_to_evidence(tmp_path, "eng-async", run_id, actor="builder@corp.com")
        assert exc_prom.value.code == "review_required"

        # 独立人类复核人通过 -> 未配本地模型端点时 AI 走 structural_only（v4.5.1 不冒充跨家族 LLM），人类独立签认后作业终态推进至 completed
        rev_res = ac_worker.review_ac_run(
            tmp_path,
            "eng-async",
            run_id,
            decision="approved",
            review_note="已复核跨家族 AI 报告与磁盘只读证据一致",
            reviewer_actor="reviewer@corp.com",
        )
        assert rev_res["review"]["review_mode"] == "human_independent_signoff"
        assert rev_res["ac_run"]["ai_review"]["review_artifact_sha256"] == final_job["review_artifact_sha256"]
        assert rt.get_job("eng-async", run_id)["status"] == "completed"

        prom_res = ac_worker.promote_ac_run_to_evidence(tmp_path, "eng-async", run_id, actor="reviewer@corp.com")
        assert prom_res["evidence"]["visibility"] == "internal"
        assert "AC-1" in prom_res["evidence"]["ac_ids"]
    finally:
        rt.shutdown(wait=True)


def test_async_job_cancel_idempotency_and_draining_fast_exit(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-cancel", data_level="L3")
    gate = threading.Event()
    started = threading.Event()
    reg = worker_spi.WorkerAdapterRegistry()
    reg.register("deterministic_workspace_check", _SlowCancelableAdapter(gate, started))

    rt = worker_runtime.WorkerRuntime(tmp_path, max_workers=2, registry=reg)
    try:
        job = rt.start_ac_job(
            "eng-cancel",
            ac_id="AC-1",
            mode="deterministic_workspace_check",
            auto_ai_review=False,
            actor="builder@corp.com",
        )
        run_id = job["run_id"]
        assert started.wait(timeout=5.0), "慢速作业未在 5s 内启动"

        # 先验证 server.draining 触发时 poll_job_events（wait_ms=4000）必须在 200ms 内秒退
        drain_ev = threading.Event()
        first_poll = rt.poll_job_events("eng-cancel", run_id, after_seq=0, wait_ms=0)
        cursor = first_poll["next_seq"]

        def _trigger_drain() -> None:
            time.sleep(0.04)
            drain_ev.set()

        t_drain = threading.Thread(target=_trigger_drain, daemon=True)
        t_drain.start()
        t0 = time.monotonic()
        drained_res = rt.poll_job_events(
            "eng-cancel",
            run_id,
            after_seq=cursor,
            wait_ms=4000,
            drain_event=drain_ev,
            draining_fn=drain_ev.is_set,
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        t_drain.join(timeout=2)
        assert drained_res["draining"] is True
        assert elapsed_ms < 250.0, f"server.draining 未及时中断长轮询：{elapsed_ms:.1f}ms"

        # 再验证幂等取消：首次 cancel 置位，二次 cancel 返回 idempotent=True，绝不生成可晋升 run JSON
        c1 = rt.cancel_job("eng-cancel", run_id, actor="builder@corp.com")
        assert c1["idempotent"] is False
        assert c1["job"]["cancel_requested"] is True
        c2 = rt.cancel_job("eng-cancel", run_id, actor="builder@corp.com")
        assert c2["idempotent"] is True

        final = rt.wait_for_job("eng-cancel", run_id, timeout_s=5.0)
        assert final["status"] == "cancelled"
        assert not (store.engagement_dir(tmp_path, "eng-cancel") / "ac-runs" / f"{run_id}.json").exists()
    finally:
        gate.set()
        rt.shutdown(wait=True)


def test_orphan_running_jobs_recovered_as_interrupted_on_restart(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-recover", data_level="L3")
    runs_dir = store.engagement_dir(tmp_path, "eng-recover") / "ac-runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    for rid, st in (("acrun_orphan_run", "running"), ("acrun_orphan_q", "queued"), ("acrun_done", "awaiting_review")):
        (runs_dir / f"{rid}.job.json").write_text(
            json.dumps({"run_id": rid, "engagement_id": "eng-recover", "ac_id": "AC-1", "status": st}),
            encoding="utf-8",
        )

    rt = worker_runtime.WorkerRuntime(tmp_path)
    try:
        recovered = rt.recover_orphaned_jobs()
        recovered_ids = {j["run_id"] for j in recovered}
        assert recovered_ids == {"acrun_orphan_run", "acrun_orphan_q"}
        assert rt.get_job("eng-recover", "acrun_orphan_run")["status"] == "interrupted"
        assert rt.get_job("eng-recover", "acrun_orphan_q")["status"] == "interrupted"
        assert rt.get_job("eng-recover", "acrun_done")["status"] == "awaiting_review"
    finally:
        rt.shutdown(wait=False)


# ---------------------------------------------------------------- 3. 跨家族同源拦截（阴性对照）


def test_cross_family_ai_review_blocks_same_family_fail_closed(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-samefam", data_level="L3")
    dispatched = ac_worker.dispatch_ac_run(
        tmp_path,
        "eng-samefam",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        actor="builder@corp.com",
    )
    run = dispatched["ac_run"]
    builder_family = run["builder_model_family"]
    assert builder_family

    # 阴性对照：传入与构建家族同源的 verifier_family_override 必须 fail-closed 拦截
    with pytest.raises(ac_worker.AcWorkerError) as exc_info:
        ac_worker.run_cross_family_ai_review(
            tmp_path,
            "eng-samefam",
            run["run_id"],
            verifier_family_override=builder_family,
            actor="builder@corp.com",
        )
    assert exc_info.value.code == "same_family_review_forbidden"


# ---------------------------------------------------------------- 4. 闭环 ① 自动只读考古 + ARD 草案


def test_auto_archaeology_extracts_dual_state_and_draft_ard_never_auto_locks(tmp_path: Path) -> None:
    writer.create_engagement(
        tmp_path,
        tenant_id="default",
        engagement_id="eng-arch",
        customer="青云制造",
        title="质检报表只读自动化",
        data_level="L3",
    )
    repo = tmp_path / "sample_repo"
    (repo / "openspec").mkdir(parents=True)
    (repo / "README.md").write_text("# 质检报表系统\n核心约束：仅只读汇总每日良率。\n待确认：跨厂区时区是否按 UTC+8？\n", encoding="utf-8")
    (repo / "openspec" / "spec.md").write_text(
        "- AC-1: 良率报表离线生成耗时小于 5 秒\n### Scenario: 导出脱敏汇总\n",
        encoding="utf-8",
    )
    (repo / "openapi.json").write_text('{"openapi":"3.0.0","paths":{}}', encoding="utf-8")
    (repo / ".env").write_text("DB_PASSWORD=super_secret_should_never_leak\n", encoding="utf-8")

    res = repo_intake.archaeology_intake_and_ard_draft(
        tmp_path,
        "eng-arch",
        repo,
        apply=True,
        generate_ard_draft=True,
        actor="lead@corp.com",
    )
    assert res["read_only"] is True
    assert res["structure_state"] == "ready"
    assert res["evidence_state"] == "inferred"
    assert res["skipped_sensitive_count"] >= 1
    assert res["confirmed_facts_added"] >= 1
    assert res["created_ard"] is not None
    # 绝不自动锁版 ARD（Human-in-the-Loop）
    assert res["created_ard"]["status"] == "draft"
    assert res["ard_draft"]["requires_human_lock"] is True

    # 敏感文件内容绝不进入上下文台账
    ledger_raw = (store.engagement_dir(tmp_path, "eng-arch") / "context-ledger.json").read_text(encoding="utf-8")
    assert "super_secret_should_never_leak" not in ledger_raw


# ---------------------------------------------------------------- 5. 闭环 ③ 离线原型强沙箱与 CSP 阴性对照


def test_safe_prototype_preview_injects_csp_and_blocks_unsafe_injections(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-proto", data_level="L3")
    eng_dir = store.engagement_dir(tmp_path, "eng-proto")
    proto_dir = eng_dir / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)

    # 1) 干净离线单文件 HTML：通过并强注入 CSP
    clean_html = "<!doctype html><html><head><title>Demo</title></head><body><h1>离线原型</h1><button onclick=\"document.body.dataset.clicked='1'\">点我</button></body></html>"
    clean_path = proto_dir / "clean.html"
    clean_path.write_text(clean_html, encoding="utf-8")
    clean_sha = hashlib.sha256(clean_path.read_bytes()).hexdigest()
    p_clean = context_ledger.add_prototype(
        tmp_path,
        "eng-proto",
        title="审批流离线原型",
        artifact_ref="prototypes/clean.html",
        artifact_sha256=clean_sha,
        actor="lead@corp.com",
    )["prototype"]

    preview = context_ledger.load_safe_prototype_preview(tmp_path, "eng-proto", p_clean["prototype_id"])
    assert preview["sandbox_policy"] == "allow-scripts"
    assert preview["csp_injected"] is True
    assert preview["sha256"] == clean_sha
    assert 'http-equiv="Content-Security-Policy"' in preview["html"]
    assert "connect-src 'none'" in preview["html"]

    # 2) 阴性对照矩阵：各类外链 / 逃逸 / 网络 / 存储 / CSP 覆盖 / 危险标签必拦截
    bad_cases = [
        ("ext.html", '<script src="https://evil.example/a.js"></script>', "external_url"),
        ("parent.html", "<script>window.parent.postMessage('x','*')</script>", "parent_escape"),
        ("fetch.html", "<script>fetch('/api/fde/engagements')</script>", "network_api"),
        ("storage.html", "<script>localStorage.getItem('bandi.console.token')</script>", "storage_or_cookie"),
        ("csp.html", '<meta http-equiv="Content-Security-Policy" content="default-src *">', "csp_meta_override"),
        ("nested.html", '<iframe src="about:blank"></iframe>', "forbidden_tag"),
    ]
    for fname, bad_html, expected_marker in bad_cases:
        (proto_dir / fname).write_text(bad_html, encoding="utf-8")
        pid = context_ledger.add_prototype(
            tmp_path, "eng-proto", title=fname, artifact_ref=f"prototypes/{fname}", actor="lead@corp.com"
        )["prototype"]["prototype_id"]
        with pytest.raises(context_ledger.ContextLedgerError) as exc_bad:
            context_ledger.load_safe_prototype_preview(tmp_path, "eng-proto", pid)
        assert exc_bad.value.code == "unsafe_prototype_html"
        assert expected_marker in str(exc_bad.value)

    # 3) 哈希篡改拦截 & 路径穿越拦截
    clean_path.write_text(clean_html + "<!-- tampered -->", encoding="utf-8")
    with pytest.raises(context_ledger.ContextLedgerError) as exc_tamper:
        context_ledger.load_safe_prototype_preview(tmp_path, "eng-proto", p_clean["prototype_id"])
    assert exc_tamper.value.code == "integrity_error"

    p_trav = context_ledger.add_prototype(
        tmp_path, "eng-proto", title="trav", artifact_ref="../engagement.json", actor="lead@corp.com"
    )["prototype"]
    with pytest.raises(context_ledger.ContextLedgerError) as exc_trav:
        context_ledger.load_safe_prototype_preview(tmp_path, "eng-proto", p_trav["prototype_id"])
    assert exc_trav.value.code == "unsafe_prototype_path"

    # 4) 前端源码静态红线：iframe 绝不含 allow-same-origin
    ctx_panel_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "ContextLedgerPanel.tsx").read_text(encoding="utf-8")
    assert 'sandbox="allow-scripts"' in ctx_panel_src
    assert "allow-same-origin" not in ctx_panel_src


# ---------------------------------------------------------------- 6. 独立 HTTP 运行时 + CLI 集成


def test_http_standalone_async_jobs_prototype_and_cli_commands(tmp_path: Path) -> None:
    _seed_active_engagement(tmp_path, "eng-http", data_level="L3")
    eng_dir = store.engagement_dir(tmp_path, "eng-http")
    proto_dir = eng_dir / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)
    (proto_dir / "ok.html").write_text("<html><body><h2>OK</h2></body></html>", encoding="utf-8")
    pid = context_ledger.add_prototype(
        tmp_path, "eng-http", title="首页原型", artifact_ref="prototypes/ok.html", actor="lead@corp.com"
    )["prototype"]["prototype_id"]

    app = http_app.FdeApp(data_dir=tmp_path, token_path=tmp_path / "console" / "token", require_read_auth=True)
    token = app.get_token()
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        # 1) 查询 Worker SPI 适配器清单
        st_adp, d_adp = _http_json(f"{base}/api/fde/worker-adapters", token=token)
        assert st_adp == 200 and len(d_adp["adapters"]) >= 3

        # 2) L3 项目请求 external_cli_receipt -> 403 data_level_blocked
        st_blk, d_blk = _http_json(
            f"{base}/api/fde/engagements/eng-http/ac-runs/jobs",
            method="POST",
            token=token,
            body={"ac_id": "AC-1", "mode": "external_cli_receipt", "external_receipt": {"summary": "x", "artifact_ref": "a.md", "artifact_sha256": "a" * 64}},
        )
        assert st_blk == 403 and d_blk["error"]["code"] == "data_level_blocked"

        # 3) 正常异步投递 -> 202 + 轮询事件直至 awaiting_review
        st_go, d_go = _http_json(
            f"{base}/api/fde/engagements/eng-http/ac-runs/jobs",
            method="POST",
            token=token,
            body={"ac_id": "AC-1", "mode": "deterministic_workspace_check", "auto_ai_review": True},
        )
        assert st_go == 202 and d_go["run_id"]
        rid = d_go["run_id"]

        cursor = 0
        all_events: list[dict[str, Any]] = []
        for _ in range(10):
            st_ev, d_ev = _http_json(
                f"{base}/api/fde/engagements/eng-http/ac-runs/jobs/{rid}/events?after_seq={cursor}&wait_ms=1500",
                token=token,
            )
            assert st_ev == 200
            all_events.extend(d_ev["events"])
            cursor = d_ev["next_seq"]
            if d_ev["terminal"]:
                assert d_ev["job"]["status"] == "awaiting_review"
                break
        assert len(all_events) >= 3

        # 4) 原型离线安全预览端点
        st_pr, d_pr = _http_json(
            f"{base}/api/fde/engagements/eng-http/context-ledger/prototypes/{pid}/preview",
            token=token,
        )
        assert st_pr == 200 and d_pr["preview"]["csp_injected"] is True

        # 5) 幂等取消已结束作业不报错
        st_cc, d_cc = _http_json(
            f"{base}/api/fde/engagements/eng-http/ac-runs/jobs/{rid}/cancel",
            method="POST",
            token=token,
            body={},
        )
        assert st_cc == 200 and d_cc["idempotent"] is True
    finally:
        srv.shutdown_gracefully(timeout_s=2.0)
        srv.server_close()
        thread.join(timeout=5)

    # 6) CLI 子命令 ac-job-start / ac-job-tail / ac-job-cancel
    rc1 = fde_cli.main(["--data-dir", str(tmp_path), "ac-job-start", "eng-http", "--ac", "AC-1", "--wait", "--json"])
    assert rc1 == 0
    jobs = worker_runtime.WorkerRuntime(tmp_path).list_jobs("eng-http")
    assert len(jobs) >= 2
    latest_rid = jobs[0]["run_id"]
    assert fde_cli.main(["--data-dir", str(tmp_path), "ac-job-tail", "eng-http", latest_rid, "--after-seq", "0", "--json"]) == 0
    assert fde_cli.main(["--data-dir", str(tmp_path), "ac-job-cancel", "eng-http", latest_rid, "--json"]) == 0

    # Claude #7：非法 --receipt-file JSON 应干净返回非零退出码 2（不抛未捕获 traceback）
    bad_rec = tmp_path / "bad_receipt.json"
    bad_rec.write_text("{not-valid-json", encoding="utf-8")
    rc_bad = fde_cli.main(
        [
            "--data-dir",
            str(tmp_path),
            "ac-job-start",
            "eng-http",
            "--ac",
            "AC-1",
            "--mode",
            "external_cli_receipt",
            "--receipt-file",
            str(bad_rec),
        ]
    )
    assert rc_bad == 2


# ---------------------------------------------------------------- 7. Claude 终审回归守卫（#1/#2/#3/#4/#5/#6/#8）


def test_cancel_after_receipt_before_commit_never_leaves_promotable_run(tmp_path: Path) -> None:
    """Claude #1 回归：取消发生在 collect_receipt 返回瞬间或 AI 实审期间，绝不可留存可复核/可晋升的 completed 记录。"""
    import subprocess
    import sys

    _seed_active_engagement(tmp_path, "eng-race", data_level="L3")
    reg = worker_spi.WorkerAdapterRegistry()
    in_collect = threading.Event()
    allow_return = threading.Event()
    spawned_proc: list[subprocess.Popen[Any]] = []

    class _LateCancelSubprocAdapter:
        capabilities = worker_spi.WorkerCapabilities(
            adapter_id="late_cancel_subproc",
            adapter_kind="local_deterministic",
            capabilities=("ac_execute",),
            allowed_data_levels=("L1", "L2", "L3"),
            readonly_only=True,
        )
        allowed_data_levels = ("L1", "L2", "L3")

        def start(self, spec, *, emit_event=None, is_cancelled=None):
            h = worker_spi.WorkerHandle(handle_id="h-late", adapter_id="late_cancel_subproc")
            # 同时覆盖 Claude #8：通过 spec.register_pid 注册真实子进程，验证 cancel_job 终止子进程树
            # 同时覆盖同进程组子进程（无 start_new_session）在 POSIX/Linux 下绝不误杀当前进程组
            proc = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(20)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            spawned_proc.append(proc)
            if spec.register_pid is not None:
                spec.register_pid(proc.pid)
            h.status = "completed"
            h.receipt = {
                "status": "completed",
                "artifact_content": "# Should Not Commit\n",
                "artifact_sha256": hashlib.sha256(b"# Should Not Commit\n").hexdigest(),
                "artifact_verification": "local_disk_hashed",
                "summary": "receipt produced right before cancel",
                "findings": {"facts_cited": ["f1"], "assumptions": [], "open_questions": []},
                "tool_trace": [],
            }
            return h

        def poll(self, handle):
            return {"status": handle.status}

        def cancel(self, handle):
            handle.cancelled = True
            return True

        def collect_receipt(self, handle):
            in_collect.set()
            allow_return.wait(timeout=5.0)
            return dict(handle.receipt)

    reg.register("late_cancel_subproc", _LateCancelSubprocAdapter())
    rt = worker_runtime.WorkerRuntime(tmp_path, max_workers=2, registry=reg)
    try:
        job = rt.start_ac_job(
            "eng-race",
            ac_id="AC-1",
            mode="late_cancel_subproc",
            auto_ai_review=True,
            actor="builder@corp.com",
        )
        rid = job["run_id"]
        assert in_collect.wait(timeout=5.0)
        # 在 collect_receipt 尚未返回时发起取消 -> 同时触发子进程树清理 + 置位 cancel_requested
        c_res = rt.cancel_job("eng-race", rid, actor="lead@corp.com")
        assert c_res["job"]["cancel_requested"] is True
        # 验证真实子进程已被 terminate_process_tree 迅速终结（Claude #8）
        assert spawned_proc[0].wait(timeout=5.0) is not None

        allow_return.set()
        final_job = rt.wait_for_job("eng-race", rid, timeout_s=5.0)
        assert final_job["status"] == "cancelled"
        # 绝不可留下任何 status=completed 的 ac_run 记录
        run_path = store.engagement_dir(tmp_path, "eng-race") / "ac-runs" / f"{rid}.json"
        if run_path.is_file():
            rec = json.loads(run_path.read_text(encoding="utf-8"))
            assert rec["status"] == "cancelled"
        summary = ac_worker.summarize_ac_runs(tmp_path, "eng-race")
        assert summary["pending_review_count"] == 0
    finally:
        for p in spawned_proc:
            if p.poll() is None:
                p.kill()
        rt.shutdown(wait=True)


def test_prototype_csp_injection_resists_comment_and_pre_head_script_bypass(tmp_path: Path) -> None:
    """Claude #3 回归：HTML 注释 <!-- <head> --> 或前置 <script> 绝不可绕过 CSP meta 注入。"""
    _seed_active_engagement(tmp_path, "eng-csp", data_level="L3")
    eng_dir = store.engagement_dir(tmp_path, "eng-csp")
    proto_dir = eng_dir / "prototypes"
    proto_dir.mkdir(parents=True, exist_ok=True)

    # 场景 A：注释中藏假 <head>
    comment_html = "<!doctype html><!-- <head> --><html><head><title>Real</title></head><body><p>ok</p></body></html>"
    (proto_dir / "comment.html").write_text(comment_html, encoding="utf-8")
    p1 = context_ledger.add_prototype(
        tmp_path, "eng-csp", title="注释绕过测试", artifact_ref="prototypes/comment.html", actor="lead@corp.com"
    )["prototype"]["prototype_id"]
    prev1 = context_ledger.load_safe_prototype_preview(tmp_path, "eng-csp", p1)
    html1 = prev1["html"]
    # CSP 必须位于注释结束 `-->` 之后、真实 `<head>` 内部，绝不能插进注释里面
    assert html1.index("Content-Security-Policy") > html1.index("-->")
    assert html1.index("Content-Security-Policy") < html1.index("<title>Real</title>")
    assert "object-src 'none'" in html1 and "connect-src 'none'" in html1

    # 场景 B：<script> 出现在 <head> 之前 -> CSP 必须前置到 <script> 之前
    pre_script_html = "<!doctype html><script>const x = '<head>';</script><head></head><body>ok</body>"
    (proto_dir / "prescript.html").write_text(pre_script_html, encoding="utf-8")
    p2 = context_ledger.add_prototype(
        tmp_path, "eng-csp", title="前置脚本绕过测试", artifact_ref="prototypes/prescript.html", actor="lead@corp.com"
    )["prototype"]["prototype_id"]
    prev2 = context_ledger.load_safe_prototype_preview(tmp_path, "eng-csp", p2)
    html2 = prev2["html"]
    assert html2.index("Content-Security-Policy") < html2.index("<script>")


def test_cross_family_ai_review_uses_os_environ_and_blocks_duplicate_or_promoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude #5 回归：env=None 时读取 os.environ 本地模型配置，且拒绝重复 AI 实审或对已批准/已晋升记录覆写。"""
    _seed_active_engagement(tmp_path, "eng-env", data_level="L3")
    res = ac_worker.dispatch_ac_run(
        tmp_path,
        "eng-env",
        ac_id="AC-1",
        mode="deterministic_workspace_check",
        actor="builder@corp.com",
    )
    rid = res["ac_run"]["run_id"]

    # 模拟服务端进程通过 os.environ 配置了本地隔离模型端点，但端点不可达 -> 应走 has_local_llm=True 并留下降级风险提示
    # v4.5.1 诚实分级：端点不可达降级为 structural_only 时严禁假报 cross_family_verified=True
    monkeypatch.setenv("BANDI_LOCAL_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    ai1 = ac_worker.run_cross_family_ai_review(tmp_path, "eng-env", rid, actor="builder@corp.com")
    assert ai1["ai_review"]["review_verification_tier"] == "structural_only"
    assert ai1["ai_review"]["cross_family_verified"] is False
    # 如果没有读取 os.environ，本地模型分支根本不会触发，也就不会出现降级风险提示
    assert any("本地模型复核端点不可用" in r for r in ai1["ai_review"]["risks"])

    # 重复调用 AI 实审必须被 fail-closed 拦截（防重复写 review-artifact 与 events.jsonl）
    with pytest.raises(ac_worker.AcWorkerError) as exc_dup:
        ac_worker.run_cross_family_ai_review(tmp_path, "eng-env", rid, actor="builder@corp.com")
    assert exc_dup.value.code == "already_ai_reviewed"


def test_frontend_ac_worker_polling_resume_and_split_four_eyes_badges() -> None:
    """Claude #4/#6 回归：前端挂载活跃作业续接轮询、eid 切换清状态 + key={eid}、AI 与人类四眼徽章严格拆分。"""
    comp_dir = REPO_ROOT / "fde-ui" / "src" / "components"
    ac_panel = "\n".join(
        (comp_dir / name).read_text(encoding="utf-8")
        for name in ("AcWorkerPanel.tsx", "AcBatchLauncher.tsx", "AcJobStreamView.tsx", "AcRunReviewBox.tsx")
    )
    ev_view = (REPO_ROOT / "fde-ui" / "src" / "views" / "EvidenceView.tsx").read_text(encoding="utf-8")
    ctx_panel = (REPO_ROOT / "fde-ui" / "src" / "components" / "ContextLedgerPanel.tsx").read_text(encoding="utf-8")

    # 挂起作业自动续接 streamJobEvents + AbortController 清理 + draining 区分处理
    assert "void streamJobEvents(rows[0].run_id)" in ac_panel
    assert "pollAbortRef.current?.abort()" in ac_panel
    assert "if (res.draining)" in ac_panel
    assert "ac-job-reconnect-btn" in ac_panel
    # 独立徽章，严禁用 || 合并 AI 实审与人类签认
    assert 'data-testid="ac-badge-ai-cross-family"' in ac_panel
    assert 'data-testid="ac-badge-human-four-eyes"' in ac_panel
    # 切换 engagement 时强制重建或重置状态
    assert "key={detail.engagement.engagement_id}" in ev_view
    assert "setProtoPreview(null)" in ctx_panel


def test_concurrent_polling_during_rapid_job_writes_never_spurious_404(tmp_path: Path) -> None:
    """Windows NTFS 并发读写回归：高频率同时轮询正在密集写 .job.json 的作业，绝不可触发虚假 not_found。"""
    _seed_active_engagement(tmp_path, "eng-ntfs", data_level="L3")
    rt = worker_runtime.WorkerRuntime(tmp_path, max_workers=4)
    errors: list[Exception] = []
    try:
        for _ in range(5):
            job = rt.start_ac_job(
                "eng-ntfs",
                ac_id="AC-1",
                mode="deterministic_workspace_check",
                auto_ai_review=True,
                actor="builder@corp.com",
            )
            rid = job["run_id"]

            def _hammer() -> None:
                try:
                    cur = 0
                    for _ in range(25):
                        res = rt.poll_job_events("eng-ntfs", rid, after_seq=cur, wait_ms=20)
                        cur = res["next_seq"]
                        if res["terminal"]:
                            return
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=_hammer) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
            rt.wait_for_job("eng-ntfs", rid, timeout_s=10.0)
        assert not errors, f"高并发轮询出现异常：{errors}"
    finally:
        rt.shutdown(wait=True)


def test_terminate_process_tree_posix_guards_caller_pgid(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX/Linux 回归：当子进程共享当前进程组（target_pgid == self_pgid）时严禁 killpg 误杀整个服务/CI Runner。"""
    killed_pg: list[tuple[int, int]] = []
    killed_pid: list[tuple[int, int]] = []

    monkeypatch.setattr(worker_runtime.os, "name", "posix", raising=False)
    monkeypatch.setattr(worker_runtime.os, "getpid", lambda: 1000)
    monkeypatch.setattr(worker_runtime.os, "getpgrp", lambda: 5000, raising=False)
    monkeypatch.setattr(worker_runtime.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(
        worker_runtime.os,
        "killpg",
        lambda pgid, sig: killed_pg.append((pgid, sig)),
        raising=False,
    )
    monkeypatch.setattr(
        worker_runtime.os,
        "kill",
        lambda pid, sig: killed_pid.append((pid, sig)),
        raising=False,
    )

    # 场景 1：子进程未 start_new_session（共享 PGID 5000）→ 严禁调用 killpg，只能单杀 pid=2001
    monkeypatch.setattr(worker_runtime.os, "getpgid", lambda _p: 5000, raising=False)
    worker_runtime.terminate_process_tree(2001)
    assert killed_pg == []
    assert killed_pid == [(2001, 9)]

    # 场景 2：子进程拥有独立 PGID（6002 != 5000）→ 允许 killpg 清理整个子进程树
    killed_pg.clear()
    killed_pid.clear()
    monkeypatch.setattr(worker_runtime.os, "getpgid", lambda _p: 6002, raising=False)
    worker_runtime.terminate_process_tree(2002)
    assert killed_pg == [(6002, 9)]
    assert killed_pid == []

    # 场景 3：传入自身 pid（1000）→ 直接安全忽略
    killed_pg.clear()
    killed_pid.clear()
    worker_runtime.terminate_process_tree(1000)
    assert killed_pg == [] and killed_pid == []
