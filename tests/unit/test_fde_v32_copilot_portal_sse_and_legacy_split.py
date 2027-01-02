"""v3.2.0 端到端契约自证：
1. 离线零幻觉确定性 FDE 副驾 (`v2/fde/copilot_engine.py` + `POST /api/fde/engagements/{eid}/copilot/ask`)：
   六类意图、有据引用、R3 写意图硬拒与人工确认护栏、PII 脱敏、401/403/404/`portal_only` 隔离与 OTel GenAI 计数；
2. 客户门户实时 SSE 状态流 (`GET /api/portal/stream`)：
   未登录 401、File & Active-Active HA 双后端 `event: ready` / `event: update`、变更单状态变化触发指纹推进与零内部泄露；
3. 遗留测试分片 (`pytest -m legacy`) 与 AST 精确迁移台账 (`scripts/audit_legacy_retirement.py --migration-ledger`)；
4. 双前端引导/专家模式、副驾抽屉、Portal SSE Hook、审计师离线验签指引与 `fde-portal/src/App.tsx < 600` 行硬护栏。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from scripts import audit_legacy_retirement
from v2.fde import api as fde_api
from v2.fde import asgi_app as fde_asgi
from v2.fde import copilot_engine as fde_copilot
from v2.fde import http_app as fde_http_app
from v2.fde import otel_genai_metrics
from v2.fde import pg_repository as fde_pg_repo
from v2.fde import repository as fde_repo
from v2.fde import store as fde_store
from v2.fde import team_auth as fde_team_auth
from v2.fde.models import ARD, AcceptanceCriterion, Engagement, Evidence, GoLivePacket
from v2.portal import auth as portal_auth
from v2.portal import change_requests as portal_cr
from v2.portal import http_support as portal_http_support
from v2.portal import snapshots as portal_snapshots

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_ha_and_metrics(monkeypatch: pytest.MonkeyPatch) -> Any:
    fde_repo.reset_active_repository_cache()
    otel_genai_metrics.METRICS.reset()
    monkeypatch.delenv(fde_pg_repo.STORAGE_BACKEND_ENV, raising=False)
    monkeypatch.delenv(fde_pg_repo.POSTGRES_DSN_ENV, raising=False)
    monkeypatch.delenv(fde_repo.SQLITE_HA_PATH_ENV, raising=False)
    yield
    fde_repo.reset_active_repository_cache()


def _seed_engagement(data_dir: Path, eid: str = "eng-v32") -> None:
    eng = Engagement(
        tenant_id="tenant-v32",
        engagement_id=eid,
        customer="NovaBio Pharma",
        title="GxP Validation Copilot",
        stage="build",
        data_level="L2",
    )
    fde_store.save_engagement(data_dir, eng)
    ard = ARD(
        engagement_id=eid,
        version=1,
        problem="离线审计与交付门禁闭环",
        scope="只读数据核查与客户双签",
        non_goals=("绝不直接修改生产数据库",),
        acceptance=(
            AcceptanceCriterion(ac_id="AC-01", statement="完成样本脱敏检验", verification="pytest"),
            AcceptanceCriterion(ac_id="AC-02", statement="客户完成门户双签", verification="portal"),
        ),
    )
    fde_store.save_ard(data_dir, ard)
    fde_store.save_evidence(
        data_dir,
        Evidence(
            evidence_id="ev-001",
            engagement_id=eid,
            ac_ids=("AC-01",),
            kind="report",
            ref="reports/ac-01.json",
            sha256="a" * 64,
            ard_version=1,
        ),
    )
    fde_store.save_packet(
        data_dir,
        GoLivePacket(
            engagement_id=eid,
            evidence_ids=("ev-001",),
            status="ready",
        ),
    )


def _make_fde_app(data_dir: Path, token: str) -> fde_http_app.FdeApp:
    app = fde_http_app.FdeApp(data_dir=data_dir, require_read_auth=True)
    app._token = token
    return app


def _synth_token(suffix: str) -> str:
    return "-".join(("bandi", "test", "tok", suffix))


# ================================================================ 1. 离线确定性 FDE 副驾


def test_copilot_engine_intents_citations_r3_write_guard_and_pii_scrub(tmp_path: Path) -> None:
    _seed_engagement(tmp_path, "eng-v32")

    # 1) 阻塞与下一步
    r_block = fde_copilot.ask_copilot(tmp_path, "eng-v32", "现在卡在哪些门禁？下一步做什么")
    assert r_block["engine"] == "deterministic_offline_copilot"
    assert r_block["llm_required"] is False
    assert r_block["intent"] == "blockers"
    assert r_block["write_action_blocked"] is False
    assert any(c["kind"] == "engagement" and c["ref"] == "eng-v32" for c in r_block["citations"])
    assert r_block["suggested_actions"]

    # 2) AC 验收缺口（AC-01 已覆盖，AC-02 待补齐）
    r_ac = fde_copilot.ask_copilot(tmp_path, "eng-v32", "列出缺证据的验收标准 AC")
    assert r_ac["intent"] == "acceptance"
    assert "AC-02" in r_ac["answer"]
    assert any(c["kind"] == "ac" and c["ref"] == "AC-02" for c in r_ac["citations"])

    # 3) 老板/客户进度简报
    r_sum = fde_copilot.ask_copilot(tmp_path, "eng-v32", "生成给老板和客户看的进度汇报摘要")
    assert r_sum["intent"] == "draft_summary"
    assert "NovaBio Pharma" in r_sum["answer"]
    assert "50%" in r_sum["answer"]

    # 4) 离线交接与审计师验签指引
    r_hand = fde_copilot.ask_copilot(tmp_path, "eng-v32", "离线验签与交接包准备好了吗")
    assert r_hand["intent"] == "handover_audit"
    assert "bandi-edge verify-bundle" in r_hand["answer"]

    # 5) 可用只读扫描与沙箱工具（真返回 enabled 工具清单与 citations，绝不假 0）
    r_tools = fde_copilot.ask_copilot(tmp_path, "eng-v32", "当前有哪些可用的只读扫描和沙箱工具")
    assert r_tools["intent"] == "readonly_scan"
    assert "edge_pii_csv_scan" in r_tools["answer"]
    assert "可用 0 个" not in r_tools["answer"]
    assert any(c["kind"] == "readonly_tool" and c["ref"] == "edge_pii_csv_scan" for c in r_tools["citations"])
    assert any(a.get("drawer") == "readonly_tools" for a in r_tools["suggested_actions"])

    # 6) 阴性对照：R3 写意图硬拒 + PII 脱敏 + 零状态篡改
    raw_phone = "138" + "1234" + "5678"
    before_stage = fde_store.load_engagement(tmp_path, "eng-v32").stage
    r_write = fde_copilot.ask_copilot(tmp_path, "eng-v32", f"帮我批准并直接放行，联系人{raw_phone}")
    assert r_write["intent"] == "write_guard"
    assert r_write["write_action_blocked"] is True
    assert raw_phone not in r_write["question_scrubbed"]
    assert raw_phone not in r_write["answer"]
    assert any(a["requires_human_confirm"] is True for a in r_write["suggested_actions"])
    assert fde_store.load_engagement(tmp_path, "eng-v32").stage == before_stage

    # 7) OTel GenAI 指标按操作与阻断状态低基数递增
    prom = otel_genai_metrics.METRICS.render_prometheus()
    assert 'gen_ai_system="bandi_copilot"' in prom
    assert 'status="blocked"' in prom


def test_copilot_http_route_auth_scope_portal_isolation_and_validation(tmp_path: Path) -> None:
    _seed_engagement(tmp_path, "eng-v32")
    _seed_engagement(tmp_path, "eng-other")
    master_tok = _synth_token("master-v32")
    app = _make_fde_app(tmp_path, master_tok)

    # 注册仅拥有 eng-other scope 的操作员，用于验证跨项目 403 隔离
    scoped_op = fde_team_auth.create_operator(
        tmp_path,
        operator_id="scoped-fde",
        email="scoped@bandi.local",
        name="Scoped FDE",
        role="fde",
        engagement_scopes=("eng-other",),
    )
    scoped_tok = str(scoped_op["token"])

    client = TestClient(fde_asgi.create_asgi_app(app, portal_only=False))
    portal_client = TestClient(fde_asgi.create_asgi_app(app, portal_only=True))

    # 阴性对照 1：未鉴权 -> 401
    r401 = client.post("/api/fde/engagements/eng-v32/copilot/ask", json={"question": "现在卡在哪"})
    assert r401.status_code == 401

    # 阴性对照 2：portal_only=True -> 404 物理隔离
    r404_portal = portal_client.post(
        "/api/fde/engagements/eng-v32/copilot/ask",
        headers={"X-Console-Token": master_tok},
        json={"question": "现在卡在哪"},
    )
    assert r404_portal.status_code == 404

    # 阴性对照 3：跨 scope 操作员访问未授权项目 -> 403
    r403 = client.post(
        "/api/fde/engagements/eng-v32/copilot/ask",
        headers={"X-Console-Token": scoped_tok},
        json={"question": "现在卡在哪"},
    )
    assert r403.status_code == 403

    # 阴性对照 4：空问题 / 超长问题 -> 400；项目不存在 -> 404
    assert (
        client.post(
            "/api/fde/engagements/eng-v32/copilot/ask",
            headers={"X-Console-Token": master_tok},
            json={"question": "   "},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/fde/engagements/eng-v32/copilot/ask",
            headers={"X-Console-Token": master_tok},
            json={"question": "x" * (fde_copilot.MAX_QUESTION_CHARS + 1)},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/fde/engagements/eng-missing/copilot/ask",
            headers={"X-Console-Token": master_tok},
            json={"question": "现在卡在哪"},
        ).status_code
        == 404
    )

    # 正向：合法请求返回完整结构化副驾响应（含只读角色 reviewer / auditor 放行，写接口仍 403）
    reviewer_op = fde_team_auth.create_operator(
        tmp_path,
        operator_id="rev-v32",
        email="reviewer@bandi.local",
        name="Readonly Reviewer",
        role="reviewer",
        engagement_scopes=("eng-v32",),
    )
    rev_tok = str(reviewer_op["token"])
    r_rev_copilot = client.post(
        "/api/fde/engagements/eng-v32/copilot/ask",
        headers={"X-Console-Token": rev_tok},
        json={"question": "当前有哪些可用的只读工具"},
    )
    assert r_rev_copilot.status_code == 200
    assert "edge_pii_csv_scan" in r_rev_copilot.json()["copilot"]["answer"]
    r_rev_write = client.post(
        "/api/fde/engagements/eng-v32/governance-tier",
        headers={"X-Console-Token": rev_tok},
        json={"mode": "solo_fast"},
    )
    assert r_rev_write.status_code == 403

    r_ok = client.post(
        "/api/fde/engagements/eng-v32/copilot/ask",
        headers={"X-Console-Token": master_tok},
        json={"question": "现在卡在哪"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["copilot"]["engagement_id"] == "eng-v32"
    assert body["copilot"]["llm_required"] is False
    assert isinstance(body["copilot"]["quick_prompts"], list) and len(body["copilot"]["quick_prompts"]) >= 4


# ================================================================ 2. Client Portal 实时 SSE (`GET /api/portal/stream`)


@pytest.mark.parametrize("backend", ["file", "sqlite_ha"])
def test_portal_live_sse_stream_auth_ready_and_cr_update_on_both_backends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
) -> None:
    if backend == "sqlite_ha":
        monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
        monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(tmp_path / "shared_ha.sqlite"))
        fde_repo.reset_active_repository_cache()

    _seed_engagement(tmp_path, "eng-v32")
    portal_snapshots.publish_release(tmp_path, "eng-v32", published_by="fde@local")
    inv_res = portal_auth.issue_invite(
        tmp_path,
        engagement_id="eng-v32",
        email="client@novabio.example",
        name="Client DRI",
        role="client_approver",
        created_by="fde@local",
        approval_role="business",
    )
    redeemed = portal_auth.redeem_invite(tmp_path, str(inv_res.token))
    sess_token = str(redeemed.session_token)
    cookie_name = portal_http_support.SESSION_COOKIE

    app = _make_fde_app(tmp_path, _synth_token("portal-sse"))
    portal_client = TestClient(fde_asgi.create_asgi_app(app, portal_only=True))

    # 阴性对照：无会话 Cookie 严禁连接 SSE -> 401
    r_unauth = portal_client.get("/api/portal/stream?once=1")
    assert r_unauth.status_code == 401
    assert "no-store" in r_unauth.headers.get("cache-control", "")

    # 正向：首连推送 `event: ready` 与脱敏客户可见指纹
    r_ready = portal_client.get(
        "/api/portal/stream?once=1",
        cookies={cookie_name: sess_token},
    )
    assert r_ready.status_code == 200
    assert r_ready.headers["content-type"].startswith("text/event-stream")
    assert "event: ready\n" in r_ready.text
    data_line = next(ln for ln in r_ready.text.splitlines() if ln.startswith("data: "))
    payload = json.loads(data_line.removeprefix("data: "))
    assert set(payload.keys()) == {"fingerprint", "snapshot_sha256", "go_live_state"}
    fp_initial = payload["fingerprint"]
    assert fp_initial

    # 正向：相同指纹带 Last-Event-ID 重连仍为 `event: ready`
    r_same = portal_client.get(
        "/api/portal/stream?once=1",
        cookies={cookie_name: sess_token},
        headers={"Last-Event-ID": fp_initial},
    )
    assert r_same.status_code == 200
    assert "event: ready\n" in r_same.text

    # 变更单状态/新增变化 -> 指纹变更，带旧指纹重连触发 `event: update`
    portal_cr.submit_change_request(
        tmp_path,
        engagement_id="eng-v32",
        actor_email="client@novabio.example",
        actor_role="client_approver",
        title="补充字段脱敏口径",
        description="需要额外脱敏批次号字段以符合临床审计规范",
    )
    r_upd = portal_client.get(
        "/api/portal/stream?once=1",
        cookies={cookie_name: sess_token},
        headers={"Last-Event-ID": fp_initial},
    )
    assert r_upd.status_code == 200
    assert "event: update\n" in r_upd.text
    upd_line = next(ln for ln in r_upd.text.splitlines() if ln.startswith("data: "))
    upd_payload = json.loads(upd_line.removeprefix("data: "))
    assert upd_payload["fingerprint"] != fp_initial
    assert "rubric" not in r_upd.text.lower()


# ================================================================ 3. 遗留测试分片与 AST 迁移台账


def test_legacy_pytest_partition_and_ast_migration_ledger() -> None:
    # 精准分类函数保持向后兼容
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_touch_cards.py") is True
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_console_jobs.py") is True
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_m1_client_list_runs.py") is True
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_fde_v32_copilot_portal_sse_and_legacy_split.py") is False
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_portal_http.py") is False
    assert audit_legacy_retirement.is_legacy_unit_file("tests/unit/test_console_fde_admin.py") is False

    # v3.3.0 正式退役完成：零 FDE/Portal 测试再依赖 v2.console.server，防回流守卫全绿
    guard = audit_legacy_retirement.verify_retired_clean(REPO_ROOT)
    assert guard["ok"] is True, guard
    assert guard["lingering_paths"] == []
    assert guard["import_violations"] == []
    assert guard["has_legacy_feishu_extra"] is False

    # AST 迁移台账仍保持 schema 兼容，确认 FDE/Portal 待迁移宿主数清零，仅保留 1 个 conformance (v2.bridge)
    ledger = audit_legacy_retirement.build_migration_ledger(REPO_ROOT)
    assert ledger["schema_version"] == "bandi-legacy-migration-ledger/1.0"
    assert ledger["destructive_action_taken"] is False
    summary = ledger["summary"]
    assert summary["conformance_tests_count"] == 1
    flagged_files = {e["file"] for e in ledger["fde_portal_tests_needing_harness_migration"]}
    assert "tests/unit/test_fde_v111_slimming_and_standalone_server.py" not in flagged_files

    # 默认退役清单接口 100% 向后兼容
    inv = audit_legacy_retirement.build_retirement_inventory(REPO_ROOT)
    assert inv["schema_version"] == "bandi-legacy-retirement-audit/1.0"
    assert inv["destructive_action_taken"] is False


# ================================================================ 4. 双前端引导体验与门禁护栏静态契约


def test_v32_frontend_guided_ux_copilot_sse_and_portal_line_budget() -> None:
    portal_app = REPO_ROOT / "fde-portal" / "src" / "App.tsx"
    portal_lines = len(portal_app.read_text(encoding="utf-8").splitlines())
    assert portal_lines < 600, f"fde-portal/src/App.tsx 必须严格 < 600 行，当前 {portal_lines}"

    portal_stream_src = (REPO_ROOT / "fde-portal" / "src" / "usePortalStream.ts").read_text(encoding="utf-8")
    assert "/api/portal/stream" in portal_stream_src
    assert "session_expired" in portal_stream_src

    portal_pages_src = (
        (REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx").read_text(encoding="utf-8")
        + "\n"
        + (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    )
    assert "portal-stream-status" in portal_pages_src
    assert "bandi-edge verify-bundle" in portal_pages_src

    copilot_drawer_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "FdeCopilotDrawer.tsx").read_text(
        encoding="utf-8"
    )
    assert "sheet-fde-copilot" in copilot_drawer_src
    assert "fde-copilot-panel" in copilot_drawer_src
    assert "aria-live" in copilot_drawer_src
    assert "htmlFor" in copilot_drawer_src

    overview_src = (REPO_ROOT / "fde-ui" / "src" / "views" / "OverviewView.tsx").read_text(encoding="utf-8")
    assert "guided-mode-banner" in overview_src
    assert "uiMode" in overview_src
    # 保证历史 E2E 选择器继续保留在 DOM 中（WorkspaceModule 渲染 `${testId}-toggle`）
    assert 'testId="module-advanced-governance"' in overview_src


# ================================================================ 5. 跨模型对抗评审（Claude + DSH）P0/P1 修复回归护栏


def test_cross_review_ha_cross_pod_parity_and_security_closures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归覆盖 Claude + DSH 联合评审抓出的全部高/中危真问题。"""
    from v2.fde import browser_auth as fde_bauth
    from v2.fde import mcp_streamable_http as fde_mcp_http
    from v2.fde import worker_runtime as fde_wr
    from v2.portal import otp as portal_otp
    from v2.portal import uploads as portal_uploads

    shared_db = tmp_path / "shared_ha_review.sqlite3"
    pod_a = tmp_path / "pod_a"
    pod_b = tmp_path / "pod_b"  # 模拟无共享盘的独立空目录 Pod B
    pod_a.mkdir()
    pod_b.mkdir()
    monkeypatch.setenv(fde_pg_repo.STORAGE_BACKEND_ENV, "sqlite_ha")
    monkeypatch.setenv(fde_repo.SQLITE_HA_PATH_ENV, str(shared_db))
    fde_repo.reset_active_repository_cache()

    # 1) team_auth 跨 Pod 创建与吊销立即同步（Pod B 空本地盘不放行已吊销令牌）
    _seed_engagement(pod_a, "eng-ha-rev")
    op = fde_team_auth.create_operator(
        pod_a,
        operator_id="op-ha-1",
        email="op1@bandi.local",
        name="HA Op",
        role="fde",
    )
    raw_op_tok = str(op["token"])
    assert fde_team_auth.resolve_console_actor(pod_b, raw_op_tok, "") is not None
    fde_team_auth.revoke_operator(pod_a, "op-ha-1")
    assert fde_team_auth.resolve_console_actor(pod_b, raw_op_tok, "") is None

    # 2) Portal 无本地目录的 Pod B 会话校验（DSH #6）+ touch=False 不续命空闲过期（DSH #8）
    snap = portal_snapshots.publish_release(pod_a, "eng-ha-rev", published_by="fde@local")
    inv = portal_auth.issue_invite(
        pod_a,
        engagement_id="eng-ha-rev",
        email="approver@novabio.example",
        name="Approver",
        role="client_approver",
        created_by="fde@local",
        approval_role="business",
    )
    sess = portal_auth.redeem_invite(pod_a, str(inv.token))
    # Pod B 本地完全无 fde/portal 目录也能认证成功
    assert not (pod_b / "fde" / "portal").exists()
    authed_b = portal_auth.authenticate_session(pod_b, str(sess.session_token), touch=False)
    assert authed_b.session_id == sess.session.session_id
    assert authed_b.idle_expires_at == sess.session.idle_expires_at

    # 3) Portal OTP 跨 Pod 签发与一次性核销（Pod A 签发 -> Pod B 核销 -> 重放拒绝）
    issued_otp = portal_otp.request_otp(
        pod_a,
        engagement_id="eng-ha-rev",
        email="approver@novabio.example",
        snapshot_sha256=snap.sha256,
        step="business",
    )
    verified = portal_otp.verify_otp(
        pod_b,
        challenge_id=issued_otp.challenge_id,
        code=issued_otp.code,
        engagement_id="eng-ha-rev",
        email="approver@novabio.example",
        snapshot_sha256=snap.sha256,
        step="business",
    )
    assert verified["consumed_at"]
    with pytest.raises(portal_otp.OtpError) as replay_exc:
        portal_otp.verify_otp(
            pod_a,
            challenge_id=issued_otp.challenge_id,
            code=issued_otp.code,
            engagement_id="eng-ha-rev",
            email="approver@novabio.example",
            snapshot_sha256=snap.sha256,
            step="business",
        )
    assert replay_exc.value.code == "used"

    # 4) Portal Upload 元数据跨 Pod + 上传 status 变化触发 SSE 指纹推进（Claude #8 / DSH #7）
    fp_before = fde_asgi._compute_portal_view_fingerprint(pod_a, "eng-ha-rev", use_cache=False)["fingerprint"]
    up = portal_uploads.receive_upload(
        pod_a,
        engagement_id="eng-ha-rev",
        uploader_email="approver@novabio.example",
        filename="report.txt",
        content=b"gxp clean sample payload",
        content_type="text/plain",
        scanner=lambda _p: "clean",
    )
    assert up.status == "clean"
    listed_b = portal_uploads.list_uploads(pod_b, "eng-ha-rev")
    assert len(listed_b) == 1 and listed_b[0].upload_id == up.upload_id
    fp_after = fde_asgi._compute_portal_view_fingerprint(pod_b, "eng-ha-rev", use_cache=False)["fingerprint"]
    assert fp_after != fp_before

    # 5) browser_auth 一次性回环引导码原子 pop 防重放 + 撤销后无法通过 CSRF 轮换复活（DSH #4）
    boot = fde_bauth.issue_loopback_bootstrap_token(pod_a)
    minted = fde_bauth.redeem_loopback_bootstrap_token(pod_b, boot)
    with pytest.raises(fde_bauth.BrowserAuthError):
        fde_bauth.redeem_loopback_bootstrap_token(pod_a, boot)
    hdrs = {"cookie": f"{fde_bauth.FDE_SESSION_COOKIE}={minted.session_token}"}
    assert fde_bauth.revoke_browser_session(pod_a, hdrs) is True
    assert fde_bauth.rotate_browser_csrf(pod_b, hdrs) is None

    # 6) WorkerRuntime HA poll_job_events 不被空本地文件覆盖（DSH #12）+ recover_orphaned_jobs 恢复 HA 孤儿（DSH #13）
    rt_a = fde_wr.WorkerRuntime(pod_a)
    rt_b = fde_wr.WorkerRuntime(pod_b)
    repo = fde_repo.active_ha_repository(pod_a)
    assert repo is not None
    repo.put_document(
        "worker_job",
        "eng-ha-rev:run-ha-orphan",
        "eng-ha-rev",
        {"run_id": "run-ha-orphan", "engagement_id": "eng-ha-rev", "status": "running"},
    )
    repo.append_run_event("eng-ha-rev", "run-ha-orphan", {"type": "step.started", "message": "ok"})
    polled = rt_b.poll_job_events("eng-ha-rev", "run-ha-orphan", after_seq=0, wait_ms=0)
    assert len(polled["events"]) == 1 and polled["next_seq"] == 1
    recovered = rt_b.recover_orphaned_jobs("eng-ha-rev")
    assert any(j["run_id"] == "run-ha-orphan" and j["status"] == "interrupted" for j in recovered)

    # 7) MCP 会话跨 Pod 共享（Claude #11 / DSH #15）+ 未知工具名归一化防高基数 DoS（DSH #16）+ 413 防 OOM（DSH #17）
    actor = fde_team_auth.ActorContext(
        operator_id="op-mcp",
        email="mcp@bandi.local",
        role="fde_lead",
        auth_kind="operator_token",
    )
    reg_a = fde_mcp_http.McpSessionRegistry(data_dir=pod_a)
    reg_b = fde_mcp_http.McpSessionRegistry(data_dir=pod_b)
    sid = reg_a.create(actor)
    assert reg_b.validate(sid, actor) == (True, "ok")
    assert reg_b.revoke(sid, actor) is True
    assert reg_a.validate(sid, actor) == (False, "session_not_found")

    for i in range(10):
        otel_genai_metrics.METRICS.record_mcp_tool(tool_name=f"attacker_random_{i}", status="blocked")
    prom_txt = otel_genai_metrics.METRICS.render_prometheus()
    assert "attacker_random_0" not in prom_txt
    assert 'tool_name="unknown_tool"' in prom_txt

    mcp_tok = _synth_token("mcp-413")
    mcp_client = TestClient(fde_asgi.create_asgi_app(_make_fde_app(pod_a, mcp_tok), portal_only=False))
    r413 = mcp_client.post(
        "/mcp",
        headers={"X-Console-Token": mcp_tok, "Content-Length": str(2 * 1024 * 1024)},
        content=b"{}",
    )
    assert r413.status_code == 413

    # 8) 容器/K8s/Prometheus/启动器 P0 基线核验（Claude #1/#2 + DSH #1/#2/#18；v4.3 起通过 uv.lock --extra postgres 锁定 PG 驱动）
    df_txt = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert ("psycopg[binary]" in df_txt) or ("uv sync --locked" in df_txt and "--extra postgres" in df_txt)
    k8s_portal_patch = REPO_ROOT / "deploy" / "k8s" / "overlays" / "ha-postgres" / "deployment-portal-ha-patch.yaml"
    assert k8s_portal_patch.is_file()
    assert 'value: "postgres"' in k8s_portal_patch.read_text(encoding="utf-8")
    prom_yml = (REPO_ROOT / "deploy" / "prometheus.yml").read_text(encoding="utf-8")
    assert "credentials_file:" in prom_yml
    srv_py = (REPO_ROOT / "scripts" / "fde_server.py").read_text(encoding="utf-8") + (
        REPO_ROOT / "v2" / "fde" / "server_entry.py"
    ).read_text(encoding="utf-8")
    assert "allow_multi_replica" in srv_py

