"""v4.3.3 Phase 0 纯止血版本回归测试（REM-01 / D-077 / D-049 / NEW-02 / 门户基址环境变量对齐）。"""

from __future__ import annotations

import http.client
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.console import fde_routes  # noqa: E402
from v2.console import fde_routes_portal_admin  # noqa: E402
from v2.fde import http_app  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.portal import approvals, auth as portal_auth, http_api as portal_http_api, snapshots  # noqa: E402

NOW = datetime(2026, 12, 31, 8, 0, 0, tzinfo=timezone.utc)
APPROVER = "client_approver"


def _seed_project(data_dir: Path, eid: str = "e-v433") -> str:
    fde_store.save_engagement(
        data_dir,
        fde_models.Engagement(
            tenant_id="t1",
            engagement_id=eid,
            customer="测试客户",
            title="v4.3.3 止血验收",
            stage="prove",
            data_level="L2",
        ),
    )
    fde_store.save_ard(
        data_dir,
        fde_models.ARD(
            engagement_id=eid,
            version=1,
            problem="止血回归验证",
            scope="一期交付",
            non_goals=("不新增状态机",),
            acceptance=(
                fde_models.AcceptanceCriterion("AC-1", "驳回必须填原因", "pytest test_v433_bleed_stop"),
            ),
            status="locked",
        ),
    )
    fde_store.save_evidence(
        data_dir,
        fde_models.Evidence(
            evidence_id="ev-1",
            engagement_id=eid,
            ac_ids=("AC-1",),
            kind="report",
            ref="reports/ev-1.md",
            sha256="a" * 64,
            visibility="client",
        ),
    )
    fde_store.save_packet(
        data_dir,
        fde_models.GoLivePacket(engagement_id=eid, status="ready", evidence_ids=("ev-1",)),
    )
    return snapshots.publish_release(data_dir, eid, published_by="fde@local", now=NOW).sha256


def _http_req(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, list[tuple[str, str]], dict[str, Any]]:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if raw is not None:
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(raw))
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        resp_headers = list(resp.getheaders())
        text = resp.read().decode("utf-8", errors="replace")
        return resp.status, resp_headers, json.loads(text) if text else {}
    finally:
        conn.close()


# ---------------------------------------------------------------- 1. REM-01 模块瘦身与门面兼容

def test_rem01_modular_slimming_caps_and_facade_monkeypatch_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核心超大文件行数达标 + 新拆分子模块在位 + http_api 门面 monkeypatch 穿透生效。"""
    http_api_lines = (REPO_ROOT / "v2" / "portal" / "http_api.py").read_text(encoding="utf-8").splitlines()
    fde_routes_lines = (REPO_ROOT / "v2" / "console" / "fde_routes.py").read_text(encoding="utf-8").splitlines()
    ac_panel_lines = (
        REPO_ROOT / "fde-ui" / "src" / "components" / "AcWorkerPanel.tsx"
    ).read_text(encoding="utf-8").splitlines()

    assert len(http_api_lines) <= 840, f"v2/portal/http_api.py 超过 840 行：{len(http_api_lines)}"
    assert len(fde_routes_lines) <= 760, f"v2/console/fde_routes.py 超过 760 行：{len(fde_routes_lines)}"
    assert len(ac_panel_lines) <= 420, f"AcWorkerPanel.tsx 超过 420 行：{len(ac_panel_lines)}"

    assert (REPO_ROOT / "v2" / "portal" / "http_read.py").is_file()
    assert (REPO_ROOT / "v2" / "portal" / "http_write.py").is_file()
    assert (REPO_ROOT / "v2" / "console" / "fde_routes_portal_admin.py").is_file()
    assert (REPO_ROOT / "fde-ui" / "src" / "components" / "AcRunReviewBox.tsx").is_file()

    # 门面导出完整性与动态 monkeypatch 穿透（防止拆模块后静态绑定失效）
    assert hasattr(fde_routes, "serve_invite_issue")
    assert hasattr(fde_routes, "serve_portal_publish")
    assert hasattr(fde_routes, "resolve_portal_base_url")
    _seed_project(tmp_path, "e-compat")
    monkeypatch.setattr(portal_http_api, "smtp_ready", lambda: True)
    assert portal_http_api.engagement_view(tmp_path, "e-compat")["smtp_ready"] is True
    monkeypatch.setattr(portal_http_api, "smtp_ready", lambda: False)
    assert portal_http_api.engagement_view(tmp_path, "e-compat")["smtp_ready"] is False


# ---------------------------------------------------------------- 2. D-077 驳回必须填写非空原因

def test_d077_ac_reject_blocks_empty_comment_and_accepts_reason(tmp_path: Path) -> None:
    """阴性对照：空串/纯空白驳回抛 ApprovalError(comment_required) 且不落盘；正例：有原因驳回与无备注批准均放行。"""
    sha = _seed_project(tmp_path, "e-d077")

    for bad_comment in ("", "   ", "\t\n  "):
        with pytest.raises(approvals.ApprovalError) as exc:
            approvals.approve_ac(
                tmp_path,
                engagement_id="e-d077",
                ac_id="AC-1",
                actor_email="boss@client.local",
                actor_role=APPROVER,
                snapshot_sha256=sha,
                decision="rejected",
                comment=bad_comment,
                now=NOW,
            )
        assert exc.value.code == "comment_required"
    assert approvals.list_approvals(tmp_path, "e-d077", kind="ac") == []

    # 正例 1：带具体原因驳回成功落盘
    rej = approvals.approve_ac(
        tmp_path,
        engagement_id="e-d077",
        ac_id="AC-1",
        actor_email="boss@client.local",
        actor_role=APPROVER,
        snapshot_sha256=sha,
        decision="rejected",
        comment="缺少全量 5500 只标的性能证据",
        now=NOW,
    )
    assert rej.decision == "rejected"
    assert rej.comment == "缺少全量 5500 只标的性能证据"

    # 正例 2：批准仍允许空备注
    ok = approvals.approve_ac(
        tmp_path,
        engagement_id="e-d077",
        ac_id="AC-1",
        actor_email="boss@client.local",
        actor_role=APPROVER,
        snapshot_sha256=sha,
        decision="approved",
        comment="",
        now=NOW,
    )
    assert ok.decision == "approved"


def test_d077_http_ac_reject_returns_400_comment_required(tmp_path: Path) -> None:
    """真实 HTTP 链路：POST /api/portal/approvals/ac 空原因驳回返回 400 comment_required，填原因返回 200。"""
    sha = _seed_project(tmp_path, "e-d077-http")
    issued = portal_auth.issue_invite(
        tmp_path,
        engagement_id="e-d077-http",
        email="boss@client.local",
        role=APPROVER,
        name="老板",
        approval_role="business",
        created_by="fde@local",
    )
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        st, hdrs, redeem_body = _http_req(
            host, port, "POST", "/api/portal/auth/redeem", body={"token": issued.token}
        )
        assert st == 200 and redeem_body["ok"] is True
        cookie = "; ".join(v.split(";", 1)[0] for k, v in hdrs if k.lower() == "set-cookie")
        csrf = redeem_body["csrf_token"]
        auth_headers = {"Cookie": cookie, "X-Portal-CSRF": csrf}

        # 阴性：空白原因驳回 → 400 comment_required
        st_bad, _, body_bad = _http_req(
            host,
            port,
            "POST",
            "/api/portal/approvals/ac",
            body={"ac_id": "AC-1", "decision": "rejected", "comment": "   ", "snapshot_sha256": sha},
            headers=auth_headers,
        )
        assert st_bad == 400 and body_bad["error"]["code"] == "comment_required"

        # 阳性：填写具体原因 → 200 rejected
        st_ok, _, body_ok = _http_req(
            host,
            port,
            "POST",
            "/api/portal/approvals/ac",
            body={"ac_id": "AC-1", "decision": "rejected", "comment": "冷启动验证未通过", "snapshot_sha256": sha},
            headers=auth_headers,
        )
        assert st_ok == 200 and body_ok["status"]["state"] == "rejected"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


# ---------------------------------------------------------------- 3. 门户公开基址环境变量对齐

def test_portal_base_url_env_alignment_and_http_invite_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """支持 PORTAL_PUBLIC_BASE_URL（对齐 compose/k8s/helm）且 BANDI_PORTAL_BASE_URL 优先。"""
    monkeypatch.delenv("BANDI_PORTAL_BASE_URL", raising=False)
    monkeypatch.delenv("PORTAL_PUBLIC_BASE_URL", raising=False)
    assert fde_routes_portal_admin.resolve_portal_base_url() == "http://127.0.0.1:18087"

    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://portal.deploy.test/")
    assert fde_routes_portal_admin.resolve_portal_base_url() == "https://portal.deploy.test"

    monkeypatch.setenv("BANDI_PORTAL_BASE_URL", "https://bandi-override.test/")
    assert fde_routes_portal_admin.resolve_portal_base_url() == "https://bandi-override.test"

    # 真实 HTTP 签发邀请仅设置 PORTAL_PUBLIC_BASE_URL 时，invite_url 必须使用该基址
    monkeypatch.delenv("BANDI_PORTAL_BASE_URL", raising=False)
    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://portal.client.example")
    _seed_project(tmp_path, "e-env")
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        st, _, body = _http_req(
            host,
            port,
            "POST",
            "/api/fde/engagements/e-env/invites",
            body={"email": "boss@client.local", "role": APPROVER, "name": "老板", "approval_role": "business"},
            headers={"X-Console-Token": app.get_token()},
        )
        assert st == 200
        assert body["invite_url"].startswith("https://portal.client.example/portal/?token=")
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)

    # CLI _cmd_up 仅在两变量均未配置时才回填本地默认值
    cli_src = (REPO_ROOT / "v2" / "bandi_cli.py").read_text(encoding="utf-8")
    assert "PORTAL_PUBLIC_BASE_URL" in cli_src


# ---------------------------------------------------------------- 4. D-077 / D-049 / NEW-02 前端回归守卫

def test_portal_frontend_d077_d049_new02_source_and_dist_guards() -> None:
    """前端源码与构建产物同步守卫：弹窗必填驳回原因、CR 角色/本人过滤、去除 80 字截断。"""
    pages_src = (
        (REPO_ROOT / "fde-portal" / "src" / "portalPages.tsx").read_text(encoding="utf-8")
        + "\n"
        + (REPO_ROOT / "fde-portal" / "src" / "portalRoutePages.tsx").read_text(encoding="utf-8")
    )
    helpers_src = (REPO_ROOT / "fde-portal" / "src" / "portalHelpers.ts").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "fde-portal" / "src" / "App.tsx").read_text(encoding="utf-8")
    panels_src = (REPO_ROOT / "fde-portal" / "src" / "portalRequestsPanels.tsx").read_text(encoding="utf-8")

    # D-077 前端：PortalConfirmDialog 支持 confirmDisabled，AcRow 弹窗内可直接填写驳回原因且空原因禁提交
    assert "confirmDisabled" in pages_src
    assert "ac-dialog-comment-" in pages_src
    assert "驳回必须填写原因后方可提交" in pages_src

    # D-049 前端：上游过滤本人 CR 与非本轮次 CR，App.tsx 传入 session
    assert "export function canSessionDecideCr(" in helpers_src
    assert "actionablePendingCr" in helpers_src
    assert "derivePortalMetrics(view, session)" in (app_src + "\n" + pages_src)
    assert "canSessionDecideCr(cr, session)" in panels_src

    # NEW-02 前端：不再将 CR 确认备注硬截断到 80 字
    assert ".slice(0, 80)" not in panels_src

    # dist 产线包同步检查（确保 npm run build 已落盘且包含新逻辑）
    dist_assets = sorted((REPO_ROOT / "fde-portal" / "dist" / "assets").glob("*.js"))
    assert dist_assets, "fde-portal/dist/assets 缺失，请先执行 npm run build"
    bundle_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in dist_assets)
    assert "ac-dialog-comment-" in bundle_text
    assert "驳回必须填写原因后方可提交" in bundle_text
    assert ".slice(0,80)" not in bundle_text
