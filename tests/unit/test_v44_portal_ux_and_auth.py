"""v4.4 Change 2（v44-layer1-portal-ux-and-auth）Layer 1 客户门户体验、认证续登、离线双签与三分离契约回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.fde import clause_registry as fde_clauses  # noqa: E402
from v2.fde import exec_brief as fde_exec_brief  # noqa: E402
from v2.fde import http_app  # noqa: E402
from v2.fde import models as fde_models  # noqa: E402
from v2.fde import store as fde_store  # noqa: E402
from v2.fde import writer as fde_writer  # noqa: E402
from v2.portal import accounts as portal_accounts  # noqa: E402
from v2.portal import admin as portal_admin  # noqa: E402
from v2.portal import approvals as portal_approvals  # noqa: E402
from v2.portal import auth as portal_auth  # noqa: E402
from v2.portal import change_requests as portal_cr  # noqa: E402
from v2.portal import http_api as portal_http_api  # noqa: E402
from v2.portal import milestones as portal_milestones  # noqa: E402
from v2.portal import notifier as portal_notifier  # noqa: E402
from v2.portal import prototypes as portal_prototypes  # noqa: E402
from v2.portal import snapshots as portal_snapshots  # noqa: E402

NOW = datetime(2027, 1, 1, 9, 0, 0, tzinfo=timezone.utc)


def _seed_published_engagement(data_dir: Path, eid: str = "e-l1") -> tuple[str, str]:
    fde_writer.create_engagement(
        data_dir, tenant_id="t1", engagement_id=eid, customer="测试客户甲", title="Layer 1 门户验收试炼", data_level="L2"
    )
    fde_writer.activate_engagement(
        data_dir, eid, nda_ref="NDA-1", sow_ref="SOW-1", client_dri="boss@client.local", compliance_path="priv"
    )
    fde_writer.create_ard(
        data_dir,
        eid,
        problem="提升老板验收透明度并降低认证摩擦",
        scope="Layer 1 全链路",
        non_goals=["不接个人微信自动化"],
        acceptance=[
            {"ac_id": "AC-1", "statement": "首页冷开 < 3s", "verification": "cold browser"},
            {"ac_id": "AC-2", "statement": "数据回执完整脱敏", "verification": "pytest"},
        ],
    )
    fde_writer.lock_ard(data_dir, eid)
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-internal-secret-99",
        ac_ids=["AC-1"],
        kind="report",
        ref="reports/demo-only.md",
        sha256="a" * 64,
        visibility="internal",
        fidelity={
            "data_scale": "synthetic_demo",
            "surface": "unit",
            "dep_lock_verified": False,
            "unverified_gaps": ["未在 3.6GB 全量镜像库复跑"],
        },
    )
    fde_writer.record_evidence(
        data_dir,
        eid,
        evidence_id="ev-client-1",
        ac_ids=["AC-1", "AC-2"],
        kind="report",
        ref="reports/client-summary.md",
        sha256="b" * 64,
        visibility="client",
        fidelity={"data_scale": "synthetic_demo", "surface": "unit", "dep_lock_verified": False},
    )
    fde_store.save_packet(data_dir, fde_models.GoLivePacket(engagement_id=eid, status="ready", evidence_ids=("ev-client-1",)))
    snap = portal_snapshots.publish_release(data_dir, eid, published_by="fde@local")
    return eid, snap.sha256


# ---------------------------------------------------------------- Group 1: Configurable TTL, Accounts & Offline Go-Live

def test_configurable_ttl_and_workday_idle_preserve_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eid, _sha = _seed_published_engagement(tmp_path, "e-ttl")

    # 1) 未设置环境变量时保持 24h / 30m / 8h 旧默认口径（保证既有单测零回归）
    monkeypatch.delenv(portal_auth.INVITE_TTL_ENV, raising=False)
    monkeypatch.delenv(portal_auth.SESSION_IDLE_MINUTES_ENV, raising=False)
    monkeypatch.delenv(portal_auth.SESSION_ABSOLUTE_HOURS_ENV, raising=False)
    inv_default = portal_auth.issue_invite(
        tmp_path, engagement_id=eid, email="def@c.local", name="默认", role="client_reviewer", created_by="fde@local", now=NOW
    )
    assert inv_default.invite.expires_at == (NOW + timedelta(hours=24)).isoformat()
    red_def = portal_auth.redeem_invite(tmp_path, inv_default.token, now=NOW)
    assert red_def.session.idle_expires_at == (NOW + timedelta(minutes=30)).isoformat()
    assert red_def.session.absolute_expires_at == (NOW + timedelta(hours=8)).isoformat()

    # 2) 配置工作日窗口 72h 邀请 + 240m 空闲 + 12h 绝对上限
    monkeypatch.setenv(portal_auth.INVITE_TTL_ENV, "72")
    monkeypatch.setenv(portal_auth.SESSION_IDLE_MINUTES_ENV, "240")
    monkeypatch.setenv(portal_auth.SESSION_ABSOLUTE_HOURS_ENV, "12")
    inv_72 = portal_auth.issue_invite(
        tmp_path, engagement_id=eid, email="boss@c.local", name="老板", role="client_approver", created_by="fde@local", now=NOW
    )
    assert inv_72.invite.expires_at == (NOW + timedelta(hours=72)).isoformat()
    red_work = portal_auth.redeem_invite(tmp_path, inv_72.token, now=NOW)
    assert red_work.session.idle_expires_at == (NOW + timedelta(minutes=240)).isoformat()
    assert red_work.session.absolute_expires_at == (NOW + timedelta(hours=12)).isoformat()


def test_account_activation_strong_password_totp_relogin_lockout_and_revoke_cascade(tmp_path: Path) -> None:
    eid, _sha = _seed_published_engagement(tmp_path, "e-acc")
    inv = portal_auth.issue_invite(
        tmp_path,
        engagement_id=eid,
        email="boss@client.local",
        name="张总",
        role="client_approver",
        approval_role="business",
        created_by="fde@local",
        now=NOW,
    )
    red = portal_auth.redeem_invite(tmp_path, inv.token, now=NOW)

    # 阴性 1：弱口令必须被拒
    for bad_pw in ("123456", "short1a", "onlylettersonlyletters", "password123456", "boss9988776655"):
        with pytest.raises(portal_accounts.AccountError) as exc:
            portal_accounts.activate_account(tmp_path, session=red.session, password=bad_pw, now=NOW)
        assert exc.value.code == "weak_password"

    # 阳性：激活高强度口令 + 离线 TOTP
    strong_pw = "K9#xQ7mL2@vR4nW"
    act = portal_accounts.activate_account(tmp_path, session=red.session, password=strong_pw, enable_totp=True, now=NOW)
    assert act.totp_enabled is True
    assert len(act.totp_secret) >= 24
    assert act.otpauth_uri.startswith("otpauth://totp/")
    # 明文口令绝不落盘
    raw_bytes_hit = [p for p in tmp_path.rglob("*") if p.is_file() and strong_pw.encode("utf-8") in p.read_bytes()]
    assert raw_bytes_hit == []

    # 阴性 2：开启 TOTP 时缺 TOTP 码拒登；错口令连续 5 次触发锁定
    with pytest.raises(portal_accounts.AccountError) as exc_totp:
        portal_accounts.login_with_password(tmp_path, engagement_id=eid, email="boss@client.local", password=strong_pw, now=NOW)
    assert exc_totp.value.code == "totp_required"

    for i in range(portal_accounts.MAX_LOGIN_FAILURES):
        wrong_pw = "".join(("Wrong", "Pass", "999!"))
        with pytest.raises(portal_accounts.AccountError) as exc_bad:
            portal_accounts.login_with_password(
                tmp_path, engagement_id=eid, email="boss@client.local", password=wrong_pw, now=NOW + timedelta(seconds=i)
            )
        if i == portal_accounts.MAX_LOGIN_FAILURES - 1:
            assert exc_bad.value.code == "locked"
        else:
            assert exc_bad.value.code == "invalid_credentials"

    # 锁定期内即使正确口令也被拦截
    t_locked = NOW + timedelta(minutes=2)
    valid_totp_locked = portal_accounts.compute_totp(act.totp_secret, int(t_locked.timestamp()) // 30)
    with pytest.raises(portal_accounts.AccountError) as exc_still_locked:
        portal_accounts.login_with_password(
            tmp_path, engagement_id=eid, email="boss@client.local", password=strong_pw, totp_code=valid_totp_locked, now=t_locked
        )
    assert exc_still_locked.value.code == "locked"

    # 锁定解除后凭口令 + 有效 TOTP 成功自助续登（继承 approval_role="business"）
    t_after = NOW + timedelta(minutes=20)
    valid_totp = portal_accounts.compute_totp(act.totp_secret, int(t_after.timestamp()) // 30)
    relogged = portal_accounts.login_with_password(
        tmp_path, engagement_id=eid, email="boss@client.local", password=strong_pw, totp_code=valid_totp, now=t_after
    )
    assert relogged.session.approval_role == "business"
    assert relogged.session.role == "client_approver"

    # 阴性 3：同时间步 TOTP 重放必须被拒
    with pytest.raises(portal_accounts.AccountError) as exc_replay:
        portal_accounts.login_with_password(
            tmp_path, engagement_id=eid, email="boss@client.local", password=strong_pw, totp_code=valid_totp, now=t_after
        )
    assert exc_replay.value.code == "totp_invalid"

    # 阴性 4：FDE 撤销邀请立即级联吊销活跃会话与已激活账号，禁止续登
    portal_auth.revoke_invite(tmp_path, inv.invite.invite_id, actor_email="fde@local", reason="offboard", now=t_after + timedelta(minutes=1))
    with pytest.raises(portal_auth.SessionError) as exc_ses:
        portal_auth.authenticate_session(tmp_path, relogged.session_token, now=t_after + timedelta(minutes=2))
    assert exc_ses.value.code == "revoked"
    t_next = t_after + timedelta(minutes=3)
    next_totp = portal_accounts.compute_totp(act.totp_secret, int(t_next.timestamp()) // 30)
    with pytest.raises(portal_accounts.AccountError) as exc_rev:
        portal_accounts.login_with_password(
            tmp_path, engagement_id=eid, email="boss@client.local", password=strong_pw, totp_code=next_totp, now=t_next
        )
    assert exc_rev.value.code == "revoked"


def test_offline_go_live_dual_signoff_with_preshared_code_and_totp_without_smtp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid, sha = _seed_published_engagement(tmp_path, "e-offline-gl")
    monkeypatch.setattr(portal_http_api, "smtp_ready", lambda: False)

    # 1) business 走 FDE 签发的一次性绑定离线核验码
    biz_code = portal_admin.issue_offline_go_live_code(
        tmp_path, engagement_id=eid, email="biz@client.local", step="business", issued_by="fde@local", now=NOW
    )
    # 阴性：错步骤/错邮箱绑定必须拒收且不消费
    with pytest.raises(portal_accounts.AccountError) as exc_mis:
        portal_accounts.verify_offline_go_live_code(
            tmp_path,
            code_id=biz_code.code_id,
            code=biz_code.code,
            engagement_id=eid,
            email="other@client.local",
            snapshot_sha256=sha,
            step="business",
            now=NOW,
        )
    assert exc_mis.value.code == "mismatch"

    # 阳性：business 使用绑定离线核验码完成第一步双签
    rec_biz = portal_approvals.approve_go_live(
        tmp_path,
        engagement_id=eid,
        actor_email="biz@client.local",
        actor_role="client_approver",
        approval_role="business",
        snapshot_sha256=sha,
        decision="approved",
        auth_mode="offline_code",
        offline_code_id=biz_code.code_id,
        offline_code=biz_code.code,
        now=NOW + timedelta(minutes=1),
    )
    assert rec_biz.otp_verified is True

    # 阴性：已消费离线核验码禁止重放
    with pytest.raises(portal_accounts.AccountError) as exc_used:
        portal_accounts.verify_offline_go_live_code(
            tmp_path,
            code_id=biz_code.code_id,
            code=biz_code.code,
            engagement_id=eid,
            email="biz@client.local",
            snapshot_sha256=sha,
            step="business",
            now=NOW + timedelta(minutes=2),
        )
    assert exc_used.value.code == "used"

    # 2) risk 走已激活账号的离线 TOTP 完成第二步双签（无 SMTP 全程线上闭环）
    inv_risk = portal_auth.issue_invite(
        tmp_path,
        engagement_id=eid,
        email="risk@client.local",
        name="风控总监",
        role="client_approver",
        approval_role="risk",
        created_by="fde@local",
        now=NOW,
    )
    red_risk = portal_auth.redeem_invite(tmp_path, inv_risk.token, now=NOW)
    risk_pw = "".join(("M8#", "vK4q", "9281", "xT@z"))
    act_risk = portal_accounts.activate_account(
        tmp_path, session=red_risk.session, password=risk_pw, enable_totp=True, now=NOW
    )
    t_risk = NOW + timedelta(minutes=3)
    totp_risk = portal_accounts.compute_totp(act_risk.totp_secret, int(t_risk.timestamp()) // 30)
    rec_risk = portal_approvals.approve_go_live(
        tmp_path,
        engagement_id=eid,
        actor_email="risk@client.local",
        actor_role="client_approver",
        approval_role="risk",
        snapshot_sha256=sha,
        decision="approved",
        auth_mode="totp",
        totp_code=totp_risk,
        now=t_risk,
    )
    assert rec_risk.otp_verified is True
    st = portal_approvals.go_live_status(tmp_path, engagement_id=eid, snapshot_sha256=sha)
    assert st["state"] == "approved"
    assert st["approved_emails"] == ["biz@client.local", "risk@client.local"]


# ---------------------------------------------------------------- Group 2: FDE Drafted CR & Multi-Channel Sanitized Notifications

def test_fde_draft_cr_for_single_boss_client_and_multichannel_sanitized_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid, _sha = _seed_published_engagement(tmp_path, "e-cr-draft")
    events_sent: list[dict[str, str]] = []
    monkeypatch.setattr(portal_notifier, "NOTIFY_SENDER", lambda ev: (events_sent.append(dict(ev)) or True))

    cr = portal_admin.draft_change_request_for_client_as_fde(
        tmp_path,
        engagement_id=eid,
        on_behalf_of_email="boss@client.local",
        title="新增导出对账单字段",
        description="老板口头提出需要补充实付金额列",
        risk_tier="normal",
        impact_analysis="仅调整导出列，+0.5 人日",
        affected_ac_ids=["AC-2"],
        actor_email="fde@local",
        now=NOW,
    )
    assert cr.status == "pending_approval"
    assert cr.drafted_by_fde == "fde@local"
    assert cr.on_behalf_of_email == "boss@client.local"
    assert cr.submitted_by_email == "fde@local"

    # 阴性：FDE 起草人本人绝不可自行批准
    with pytest.raises(portal_cr.ChangeRequestError) as exc_self:
        portal_cr.decide_change_request(
            tmp_path,
            engagement_id=eid,
            cr_id=cr.cr_id,
            actor_email="fde@local",
            actor_role="client_approver",
            decision="approved",
            now=NOW + timedelta(minutes=1),
        )
    assert exc_self.value.code == "self_approval_forbidden"

    # 阳性：单老板客户可以独立批准该代客起草的 CR（破解 D-048 死锁）
    decided = portal_cr.decide_change_request(
        tmp_path,
        engagement_id=eid,
        cr_id=cr.cr_id,
        actor_email="boss@client.local",
        actor_role="client_approver",
        decision="approved",
        comment="确认增加该字段",
        now=NOW + timedelta(minutes=2),
    )
    assert decided.status == "approved"

    # 多渠道脱敏通知（含里程碑签收）：不含客户邮箱或审批正文
    portal_milestones.define_milestone(
        tmp_path, engagement_id=eid, milestone_id="ms-demo", title="演示验收 40%", payment_ratio="40%", linked_ac_ids=["AC-1"]
    )
    portal_milestones.decide_milestone(
        tmp_path,
        engagement_id=eid,
        milestone_id="ms-demo",
        actor_email="boss@client.local",
        actor_role="client_approver",
        decision="approved",
        comment="演示通过，绝密备注不应进通知",
        now=NOW + timedelta(minutes=3),
    )
    assert any(ev["action"] == "milestone_signoff" and ev["object_id"] == "ms-demo" for ev in events_sent)
    serialized = json.dumps(events_sent, ensure_ascii=False)
    assert "boss@client.local" not in serialized
    assert "绝密备注不应进通知" not in serialized

    # 多渠道异常 fail-open：即使通知通道抛错也绝不阻断里程碑签认
    portal_milestones.define_milestone(
        tmp_path, engagement_id=eid, milestone_id="ms-demo-2", title="演示验收二期", payment_ratio="30%", linked_ac_ids=["AC-2"]
    )
    def _boom(_ev: dict[str, str]) -> bool:
        raise RuntimeError("wecom_timeout")

    monkeypatch.setattr(portal_notifier, "NOTIFY_SENDER", _boom)
    ms_out = portal_milestones.decide_milestone(
        tmp_path,
        engagement_id=eid,
        milestone_id="ms-demo-2",
        actor_email="boss@client.local",
        actor_role="client_approver",
        decision="approved",
        now=NOW + timedelta(minutes=4),
    )
    assert ms_out["status"] == "approved"


# ---------------------------------------------------------------- Group 3 & 4: Three-Way Separation, Clauses, Prototypes, Milestones, Exec Brief & HTTP

def _http_call(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        req_headers = dict(headers or {})
        raw = b""
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
            req_headers["Content-Length"] = str(len(raw))
        conn.request(method, path, body=raw if body is not None else None, headers=req_headers)
        resp = conn.getresponse()
        resp_body = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        cookies = [v.split(";", 1)[0] for k, v in resp.getheaders() if k.lower() == "set-cookie"]
        if cookies:
            resp_hdrs["set-cookie-all"] = "; ".join(cookies)
        return resp.status, resp_hdrs, resp_body
    finally:
        conn.close()


def test_three_way_separation_clauses_sandbox_prototype_milestones_exec_brief_and_http_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eid, sha_before = _seed_published_engagement(tmp_path, "e-sep")
    monkeypatch.setattr(portal_http_api, "smtp_ready", lambda: False)

    # 1) 条款注册表：孤儿 AC 与重复条款号必拒；合法条款落盘
    with pytest.raises(fde_clauses.ClauseRegistryError) as exc_orphan:
        fde_clauses.save_clause_registry(tmp_path, eid, [{"clause_id": "A1", "title": "孤儿测试", "ac_ids": ["AC-99"]}])
    assert exc_orphan.value.code == "orphan_ac"
    with pytest.raises(fde_clauses.ClauseRegistryError) as exc_dup:
        fde_clauses.save_clause_registry(
            tmp_path,
            eid,
            [
                {"clause_id": "D2", "title": "条款一", "ac_ids": ["AC-1"]},
                {"clause_id": "d2", "title": "重复条款", "ac_ids": ["AC-2"]},
            ],
        )
    assert exc_dup.value.code == "duplicate_clause"
    fde_clauses.save_clause_registry(
        tmp_path,
        eid,
        [
            {"clause_id": "A1", "title": "首屏 3 秒极速打开", "ac_ids": ["AC-1"]},
            {"clause_id": "B1", "title": "脱敏回执留痕", "ac_ids": ["AC-2"]},
        ],
    )

    # 2) 沙箱原型：含脚本/外链/PII 必拒；纯静态离线原型通过
    for bad_html in (
        "<html><body><script>alert(1)</script></body></html>",
        "<html><body><img src='https://evil.example/x.png'></body></html>",
        "<html><body>联系 boss@secret.com 或 13812345678</body></html>",
    ):
        with pytest.raises(portal_prototypes.PrototypeError) as exc_proto:
            portal_prototypes.register_prototype(tmp_path, engagement_id=eid, title="不安全原型", html_content=bad_html)
        assert exc_proto.value.code == "unsafe_content"

    proto = portal_prototypes.register_prototype(
        tmp_path,
        engagement_id=eid,
        title="首页假界面原型 v1",
        html_content="<!doctype html><html><body><h1>老板首页原型</h1><p>纯静态沙箱预览</p></body></html>",
        linked_ac_ids=["AC-1"],
        prototype_id="proto-home-v1",
    )
    assert len(proto["sha256"]) == 64

    # 3) 分期里程碑：client_reviewer 返回 forbidden；approver 签认不解锁 Go-Live
    portal_milestones.define_milestone(
        tmp_path, engagement_id=eid, milestone_id="ms-1", title="一期演示 40%", payment_ratio="40%", linked_ac_ids=["AC-1"]
    )
    with pytest.raises(portal_milestones.MilestoneError) as exc_forb:
        portal_milestones.decide_milestone(
            tmp_path,
            engagement_id=eid,
            milestone_id="ms-1",
            actor_email="rev@client.local",
            actor_role="client_reviewer",
            decision="approved",
        )
    assert exc_forb.value.code == "forbidden"
    ms_signed = portal_milestones.decide_milestone(
        tmp_path,
        engagement_id=eid,
        milestone_id="ms-1",
        actor_email="boss@client.local",
        actor_role="client_approver",
        decision="approved",
        comment="演示阶段达标",
    )
    assert ms_signed["contract_final_acceptance"] is False
    assert portal_approvals.go_live_status(tmp_path, engagement_id=eid, snapshot_sha256=sha_before)["state"] == "pending_business"

    # 4) 严守三分离：新增条款/原型/里程碑后，不可变审批快照 SHA 逐字节不变！
    assert portal_snapshots.current_snapshot_sha(tmp_path, eid) == sha_before

    # 5) 单文件零外链高管一页纸简报 + 篡改 1 字节离线验真必红
    brief = fde_exec_brief.render_exec_brief_html(tmp_path, eid)
    assert "160 小时" not in brief["html"]
    assert "<script" not in brief["html"].lower()
    assert "http://" not in brief["html"] and "https://" not in brief["html"]
    assert "ev-internal-secret-99" not in brief["html"]
    assert brief["honesty_banner_required"] is True
    assert fde_exec_brief.verify_exec_brief_html(brief["html"])["valid"] is True
    tampered = brief["html"].replace("首屏 3 秒极速打开", "首屏 3 秒极速打开!")
    assert fde_exec_brief.verify_exec_brief_html(tampered)["valid"] is False

    # 6) 真实 HTTP 端到端验证：Portal 端点（attestation 诚实披露 / 沙箱原型 CSP: sandbox / exec-brief / 激活与自助登录 / 无 SMTP 503）
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        inv = portal_auth.issue_invite(
            tmp_path,
            engagement_id=eid,
            email="boss@client.local",
            name="张总",
            role="client_approver",
            approval_role="business",
            created_by="fde@local",
        )
        st_red, hdr_red, body_red = _http_call(host, port, "POST", "/api/portal/auth/redeem", body={"token": inv.token})
        assert st_red == 200
        csrf = json.loads(body_red.decode("utf-8"))["csrf_token"]
        cookie_hdr = hdr_red.get("set-cookie-all", "")
        portal_hdrs = {"Cookie": cookie_hdr, "X-Portal-CSRF": csrf}

        # GET /api/portal/attestation 包含诚实披露（不泄内部 ev-internal-secret-99）、条款、里程碑与原型元数据
        st_att, _h_att, b_att = _http_call(host, port, "GET", "/api/portal/attestation", headers=portal_hdrs)
        assert st_att == 200
        att = json.loads(b_att.decode("utf-8"))
        assert att["honesty_disclosure"]["honesty_banner_required"] is True
        assert "ev-internal-secret-99" not in b_att.decode("utf-8")
        assert att["clause_registry"][0]["clause_id"] == "A1"
        assert att["milestones"][0]["contract_final_acceptance"] is False
        assert att["prototypes"][0]["prototype_id"] == "proto-home-v1"

        # GET /api/portal/prototypes/proto-home-v1 强制返回强 CSP 沙箱 + nosniff
        st_pr, h_pr, b_pr = _http_call(host, port, "GET", "/api/portal/prototypes/proto-home-v1", headers=portal_hdrs)
        assert st_pr == 200
        csp_pr = h_pr.get("content-security-policy", "")
        assert csp_pr.startswith("sandbox;") and "default-src 'none'" in csp_pr
        assert h_pr.get("x-content-type-options") == "nosniff"
        assert "老板首页原型" in b_pr.decode("utf-8")

        # GET /api/portal/exec-brief 返回零外链可验真 HTML
        st_eb, h_eb, b_eb = _http_call(host, port, "GET", "/api/portal/exec-brief", headers=portal_hdrs)
        assert st_eb == 200
        assert "default-src 'none'" in h_eb.get("content-security-policy", "")
        assert fde_exec_brief.verify_exec_brief_html(b_eb.decode("utf-8"))["valid"] is True

        # 无 SMTP 且未给离线核验码 → 503 smtp_not_configured（fail-closed）
        st_503, _h503, b_503 = _http_call(
            host,
            port,
            "POST",
            "/api/portal/approvals/go-live",
            body={"snapshot_sha256": sha_before, "decision": "approved"},
            headers=portal_hdrs,
        )
        assert st_503 == 503 and json.loads(b_503.decode("utf-8"))["error"]["code"] == "smtp_not_configured"

        # 内部 FDE 端点签发离线核验码 → 客户通过 HTTP 完成离线 Go-Live business 签认
        st_olc, _holc, b_olc = _http_call(
            host,
            port,
            "POST",
            f"/api/fde/engagements/{eid}/portal/offline-codes",
            body={"email": "boss@client.local", "step": "business"},
            headers={"X-Console-Token": app.get_token()},
        )
        assert st_olc == 200
        olc = json.loads(b_olc.decode("utf-8"))["offline_code"]
        st_gl_ok, _hgl, b_gl = _http_call(
            host,
            port,
            "POST",
            "/api/portal/approvals/go-live",
            body={
                "snapshot_sha256": sha_before,
                "decision": "approved",
                "auth_mode": "offline_code",
                "offline_code_id": olc["code_id"],
                "offline_code": olc["code"],
            },
            headers=portal_hdrs,
        )
        assert st_gl_ok == 200
        assert json.loads(b_gl.decode("utf-8"))["status"]["business"]["decision"] == "approved"

        # 激活强口令 → 登出 → 凭口令自助续登成功
        client_pw = "".join(("Q7#", "mZ4p", "2027", "xK@w"))
        st_act, _ha, _ba = _http_call(
            host,
            port,
            "POST",
            "/api/portal/auth/activate-account",
            body={"password": client_pw},
            headers=portal_hdrs,
        )
        assert st_act == 200
        st_lo, _hlo, _blo = _http_call(host, port, "POST", "/api/portal/auth/logout", body={}, headers=portal_hdrs)
        assert st_lo == 200
        st_login, _hli, b_li = _http_call(
            host,
            port,
            "POST",
            "/api/portal/auth/login",
            body={"engagement_id": eid, "email": "boss@client.local", "password": client_pw},
        )
        assert st_login == 200
        assert json.loads(b_li.decode("utf-8"))["session"]["email"] == "boss@client.local"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # 7) CLI 实跑验证（scripts/fde.py exec-brief / exec-brief-verify & scripts/fde_portal_admin.py cr draft-for-client）
    brief_out = tmp_path / "brief.html"
    p_eb = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "exec-brief", eid, "--data-dir", str(tmp_path), "--out", str(brief_out), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert p_eb.returncode == 0 and brief_out.is_file()
    p_ebv = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "fde.py"), "exec-brief-verify", str(brief_out), "--data-dir", str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert p_ebv.returncode == 0 and json.loads(p_ebv.stdout)["verification"]["valid"] is True


# ---------------------------------------------------------------- 3-Party Review Hardening Regressions (F1–F14)


def _mk_pw(tag: str) -> str:
    return "".join(("K9#", "vQ4m", tag, "2027@xW"))


def test_review_hardening_account_lifecycle_reauth_role_sync_and_custody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖三方会审 F2 / F3 / F13 / F14：
    - 已激活账号无重认证禁止修改口令/重绑 TOTP；验证现口令+现 TOTP 后成功轮换并吊销其它活跃会话；
    - Go-Live TOTP 连续 5 次错误触发锁定；
    - 撤销旧邀请不误杀同邮箱新邀请账号/会话；撤销后重发邀请可受控恢复；降级角色邀请同步更新账号防提权；
    - 口令登录错口令不暴露 revoked（防枚举）；显式账号撤销入口独立生效；
    - 离线码禁止自签、团队多操作员模式下强制双人分权；CLI --ttl-hours 缺省继承环境变量 72h。
    """
    eid, sha = _seed_published_engagement(tmp_path, "e-rev-auth")
    inv1 = portal_auth.issue_invite(
        tmp_path,
        engagement_id=eid,
        email="boss@client.local",
        name="张总",
        role="client_approver",
        approval_role="business",
        created_by="fde-a@local",
        now=NOW,
    )
    red1 = portal_auth.redeem_invite(tmp_path, inv1.token, now=NOW)
    pw1 = _mk_pw("First")
    act1 = portal_accounts.activate_account(tmp_path, session=red1.session, password=pw1, enable_totp=True, now=NOW)

    # F3：无现口令/现 TOTP 禁止覆盖已激活账号安全凭据
    pw2 = _mk_pw("Second")
    with pytest.raises(portal_accounts.AccountError) as exc_reauth1:
        portal_accounts.activate_account(tmp_path, session=red1.session, password=pw2, enable_totp=True, now=NOW)
    assert exc_reauth1.value.code == "reauth_required"

    # 先另开一条口令会话，验证凭据轮换后其它会话被自动吊销
    t1 = NOW + timedelta(minutes=1)
    totp1 = portal_accounts.compute_totp(act1.totp_secret, int(t1.timestamp()) // 30)
    other_ses = portal_accounts.login_with_password(
        tmp_path, engagement_id=eid, email="boss@client.local", password=pw1, totp_code=totp1, now=t1
    )
    t2 = NOW + timedelta(minutes=2)
    totp2 = portal_accounts.compute_totp(act1.totp_secret, int(t2.timestamp()) // 30)
    act2 = portal_accounts.activate_account(
        tmp_path,
        session=red1.session,
        password=pw2,
        enable_totp=True,
        current_password=pw1,
        current_totp_code=totp2,
        now=t2,
    )
    assert act2.totp_secret and act2.totp_secret != act1.totp_secret
    with pytest.raises(portal_auth.SessionError) as exc_other_rev:
        portal_auth.authenticate_session(tmp_path, other_ses.session_token, now=t2 + timedelta(seconds=5))
    assert exc_other_rev.value.code == "revoked"

    # F3：Go-Live 离线 TOTP 连续 5 次错误必须锁定
    t3 = NOW + timedelta(minutes=3)
    for i in range(portal_accounts.MAX_LOGIN_FAILURES):
        with pytest.raises(portal_accounts.AccountError) as exc_gt:
            portal_accounts.verify_account_totp_for_go_live(
                tmp_path,
                engagement_id=eid,
                email="boss@client.local",
                totp_code="000000",
                snapshot_sha256=sha,
                step="business",
                now=t3 + timedelta(seconds=i),
            )
        assert exc_gt.value.code == ("locked" if i == portal_accounts.MAX_LOGIN_FAILURES - 1 else "totp_invalid")

    # F2：新邀请降级角色（approver -> reviewer）并撤销旧邀请 #1，不误杀新邀请 #2 会话且口令续登只获 reviewer
    t4 = NOW + timedelta(minutes=30)
    inv2 = portal_auth.issue_invite(
        tmp_path,
        engagement_id=eid,
        email="boss@client.local",
        name="张总",
        role="client_reviewer",
        approval_role="",
        created_by="fde-a@local",
        now=t4,
    )
    red2 = portal_auth.redeem_invite(tmp_path, inv2.token, now=t4)
    portal_auth.revoke_invite(tmp_path, inv1.invite.invite_id, actor_email="fde@local", reason="cleanup_old", now=t4 + timedelta(seconds=10))
    # inv2 会话必须仍然有效！
    auth_s2 = portal_auth.authenticate_session(tmp_path, red2.session_token, now=t4 + timedelta(seconds=20))
    assert auth_s2.role == "client_reviewer" and auth_s2.approval_role == ""
    # 口令自助续登必须拿到降级后的 client_reviewer，绝不残留旧 client_approver 权限
    t5 = t4 + timedelta(minutes=1)
    totp5 = portal_accounts.compute_totp(act2.totp_secret, int(t5.timestamp()) // 30)
    relog_downgraded = portal_accounts.login_with_password(
        tmp_path, engagement_id=eid, email="boss@client.local", password=pw2, totp_code=totp5, now=t5
    )
    assert relog_downgraded.session.role == "client_reviewer" and relog_downgraded.session.approval_role == ""

    # F2 + F13：显式撤销账号后，错口令返回 invalid_credentials（不枚举），正确口令返回 revoked；重发 inv3 可恢复激活
    t6 = t5 + timedelta(minutes=1)
    assert portal_admin.revoke_portal_account(tmp_path, engagement_id=eid, email="boss@client.local", actor_email="fde@local", now=t6) is True
    with pytest.raises(portal_accounts.AccountError) as exc_enum:
        portal_accounts.login_with_password(tmp_path, engagement_id=eid, email="boss@client.local", password=_mk_pw("Wrong"), now=t6)
    assert exc_enum.value.code == "invalid_credentials"
    with pytest.raises(portal_accounts.AccountError) as exc_rev_ok:
        portal_accounts.login_with_password(tmp_path, engagement_id=eid, email="boss@client.local", password=pw2, now=t6)
    assert exc_rev_ok.value.code == "revoked"

    t7 = t6 + timedelta(minutes=1)
    inv3 = portal_auth.issue_invite(
        tmp_path,
        engagement_id=eid,
        email="boss@client.local",
        name="张总",
        role="client_approver",
        approval_role="business",
        created_by="fde-a@local",
        now=t7,
    )
    red3 = portal_auth.redeem_invite(tmp_path, inv3.token, now=t7)
    # 撤销后重发的新邀请会话可正常通过鉴权并重新激活新口令
    assert portal_auth.authenticate_session(tmp_path, red3.session_token, now=t7 + timedelta(seconds=5)).role == "client_approver"
    pw3 = _mk_pw("Recovered")
    portal_accounts.activate_account(tmp_path, session=red3.session, password=pw3, enable_totp=False, now=t7 + timedelta(seconds=10))
    assert portal_accounts.login_with_password(
        tmp_path, engagement_id=eid, email="boss@client.local", password=pw3, now=t7 + timedelta(seconds=20)
    ).session.role == "client_approver"

    # F14：离线核验码禁止自签、多操作员模式强制与邀请签发人分权
    with pytest.raises(portal_accounts.AccountError) as exc_self_olc:
        portal_admin.issue_offline_go_live_code(
            tmp_path, engagement_id=eid, email="boss@client.local", step="business", issued_by="boss@client.local", now=t7
        )
    assert exc_self_olc.value.code == "self_issue_forbidden"
    with pytest.raises(portal_accounts.AccountError) as exc_dual:
        portal_admin.issue_offline_go_live_code(
            tmp_path,
            engagement_id=eid,
            email="boss@client.local",
            step="business",
            issued_by="fde-a@local",
            enforce_dual_custody=True,
            now=t7,
        )
    assert exc_dual.value.code == "dual_custody_required"

    # F13：CLI scripts/fde_portal_admin.py invite issue 缺省 --ttl-hours 遵守 PORTAL_INVITE_DEFAULT_TTL_HOURS=72
    env = dict(os.environ)
    env[portal_auth.INVITE_TTL_ENV] = "72"
    p_inv = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fde_portal_admin.py"),
            "--data-dir",
            str(tmp_path),
            "--json",
            "invite",
            "issue",
            eid,
            "--email",
            "cli72@client.local",
            "--name",
            "CLI72",
            "--role",
            "client_reviewer",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert p_inv.returncode == 0
    inv_cli = json.loads(p_inv.stdout)
    delta_h = (portal_auth._parse(inv_cli["expires_at"]) - portal_auth._parse(inv_cli["created_at"])).total_seconds() / 3600.0
    assert abs(delta_h - 72.0) < 0.1


def test_review_hardening_sandbox_exec_brief_milestones_clauses_cr_sod_and_ui_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖三方会审 F1 / F5 / F6 / F7 / F8 / F9 / F10 / F11 / F12：
    - 原型 HTML 实体外链、CSS 转义外链、meta refresh、实体编码 PII 必拒；重复 prototype_id 必拒 409；
    - exec_brief 改 title/style/删 CSP/BODY 外注入事件处理器/外部 expected_sha256 不符均必红；
    - 内部证据自由文本 unverified_gaps 绝不泄露给客户 honesty_disclosure；
    - 里程碑已决后禁止 define_milestone 覆盖或 decide_milestone 翻转（409 already_decided）；
    - 条款注册表仅校验已锁 ARD（拒草稿 AC）、拒绝非数组/空列表覆盖、ARD 修订后标记 stale_ac_ids；
    - HTTP 端到端：FDE 代草 CR 对齐 fde-ui 请求体（含 impact_analysis+risk_tier），客户投影隐藏内部邮箱，
      主令牌代草 emergency CR 禁止同一令牌 emergency-lead 自批（403），显式 auth_mode=totp 无配置仍 503。
    """
    eid, sha = _seed_published_engagement(tmp_path, "e-rev-sec")
    monkeypatch.setattr(portal_http_api, "smtp_ready", lambda: False)

    # F8：内部证据的自由文本 unverified_gaps 绝不能进入客户 honesty_disclosure
    from v2.fde import api as fde_api

    ev_items = list(fde_api.engagement_detail(tmp_path, eid).get("evidence") or [])
    hd = fde_exec_brief.build_client_honesty_disclosure(ev_items)
    assert "未在 3.6GB 全量镜像库复跑" not in hd["explicit_unverified_gaps"]
    assert hd["honesty_banner_required"] is True

    # F6：原型 HTML 实体、CSS 转义、meta refresh、实体编码 PII 必拒；不可原地覆盖 prototype_id
    for evasive_html in (
        '<html><body><img src="&#104;ttps://evil.example/track.png"></body></html>',
        '<html><head><style>body{background:url(\\68 ttps://evil.example/bg.png)}</style></head><body>ok</body></html>',
        '<html><head><meta http-equiv="refresh" content="0;url=/x"></head><body>ok</body></html>',
        '<html><body><p>boss&#64;secret.com</p></body></html>',
    ):
        with pytest.raises(portal_prototypes.PrototypeError) as exc_ev:
            portal_prototypes.register_prototype(tmp_path, engagement_id=eid, title="绕过测试", html_content=evasive_html)
        assert exc_ev.value.code == "unsafe_content"

    portal_prototypes.register_prototype(
        tmp_path, engagement_id=eid, title="原型v1", description="脱敏描述", html_content="<html><body>ok</body></html>", prototype_id="p-immut"
    )
    with pytest.raises(portal_prototypes.PrototypeError) as exc_dup_p:
        portal_prototypes.register_prototype(
            tmp_path, engagement_id=eid, title="原型覆盖", html_content="<html><body>new</body></html>", prototype_id="p-immut"
        )
    assert exc_dup_p.value.code == "already_exists"

    # F5：里程碑已签认后不可覆盖定义，也不可二次翻转终态
    portal_milestones.define_milestone(tmp_path, engagement_id=eid, milestone_id="ms-immut", title="一期 40%", payment_ratio="40%")
    portal_milestones.decide_milestone(
        tmp_path, engagement_id=eid, milestone_id="ms-immut", actor_email="boss@client.local", actor_role="client_approver", decision="approved"
    )
    with pytest.raises(portal_milestones.MilestoneError) as exc_ms_def:
        portal_milestones.define_milestone(tmp_path, engagement_id=eid, milestone_id="ms-immut", title="篡改为 100%", payment_ratio="100%")
    assert exc_ms_def.value.code == "already_decided"
    with pytest.raises(portal_milestones.MilestoneError) as exc_ms_dec:
        portal_milestones.decide_milestone(
            tmp_path, engagement_id=eid, milestone_id="ms-immut", actor_email="boss@client.local", actor_role="client_approver", decision="rejected", comment="翻转"
        )
    assert exc_ms_dec.value.code == "already_decided"

    # F10 + F11：条款注册表只认已锁 ARD、拒绝未授权空表、ARD 升版移除 AC 后自动标 stale_ac_ids
    with pytest.raises(fde_clauses.ClauseRegistryError):
        fde_clauses.save_clause_registry(tmp_path, eid, [])
    fde_clauses.save_clause_registry(
        tmp_path,
        eid,
        [{"clause_id": "A1", "title": "条款一", "summary": "摘要", "milestone": "一期", "ac_ids": ["AC-1", "AC-2"]}],
    )
    # 新建未锁定 ARD v2（仅 AC-3），草稿 AC-3 不得通过条款校验
    fde_writer.create_ard(
        tmp_path, eid, problem="v2", scope="v2", non_goals=["不含范围外事项"], acceptance=[{"ac_id": "AC-3", "statement": "新AC", "verification": "pytest"}]
    )
    with pytest.raises(fde_clauses.ClauseRegistryError) as exc_draft:
        fde_clauses.save_clause_registry(tmp_path, eid, [{"clause_id": "C1", "title": "草稿AC", "ac_ids": ["AC-3"]}])
    assert exc_draft.value.code == "orphan_ac"
    # 锁定 v2（移除了 AC-1/AC-2）后，客户端读取自动标出 stale_ac_ids
    fde_writer.lock_ard(tmp_path, eid)
    view_clauses = fde_clauses.portal_clause_registry_view(tmp_path, eid)
    assert view_clauses[0]["ac_ids"] == [] and set(view_clauses[0]["stale_ac_ids"]) == {"AC-1", "AC-2"}

    # F7：exec_brief 整文档验真：改 title / 改 style / 删 CSP / BODY 外注入事件 / expected_sha256 不符全部必红
    brief = fde_exec_brief.render_exec_brief_html(tmp_path, eid)
    html_ok = brief["html"]
    assert fde_exec_brief.verify_exec_brief_html(html_ok, expected_sha256=brief["doc_sha256"])["valid"] is True
    assert fde_exec_brief.verify_exec_brief_html(html_ok.replace("<title>", "<title>伪造"), expected_sha256=brief["doc_sha256"])["valid"] is False
    assert fde_exec_brief.verify_exec_brief_html(html_ok.replace("body{margin:0", "body{display:none;margin:0"))["valid"] is False
    assert fde_exec_brief.verify_exec_brief_html(html_ok.replace(fde_exec_brief.EXEC_BRIEF_CSP, "default-src *"))["valid"] is False
    assert fde_exec_brief.verify_exec_brief_html(html_ok + '<img src="x" onerror="alert(1)">')["valid"] is False
    assert fde_exec_brief.verify_exec_brief_html(html_ok, expected_sha256="f" * 64)["valid"] is False

    # F1 + F8 + F9 + F11 + F12 HTTP 端到端验证
    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=True)
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        host, port = srv.server_address[0], srv.server_address[1]
        console_hdrs = {"X-Console-Token": app.get_token()}

        # F11：缺失 clauses 返回 400（不得静默清空）
        st_bad_cl, _hbc, _bbc = _http_call(
            host, port, "POST", f"/api/fde/engagements/{eid}/clause-registry", body={"clause": []}, headers=console_hdrs
        )
        assert st_bad_cl == 400
        assert len((fde_clauses.load_clause_registry(tmp_path, eid) or {}).get("clauses") or []) == 1

        # F1 + F9：按 fde-ui 同款载荷代草 emergency CR 成功，但同一主令牌紧急首签必被 403 self_approval_forbidden 拦截
        st_dr, _hdr, b_dr = _http_call(
            host,
            port,
            "POST",
            f"/api/fde/engagements/{eid}/change-requests/draft-for-client",
            body={
                "on_behalf_of_email": "boss@client.local",
                "title": "紧急热修",
                "description": "修复边界条件",
                "risk_tier": "emergency",
                "impact_analysis": "只影响单模块且可一键回滚",
                "rationale": "电话确认",
            },
            headers=console_hdrs,
        )
        assert st_dr == 201
        cr_id = json.loads(b_dr.decode("utf-8"))["change_request"]["cr_id"]
        st_lead_self, _hls, b_ls = _http_call(
            host,
            port,
            "POST",
            f"/api/fde/engagements/{eid}/change-requests/{cr_id}/emergency-lead",
            body={"decision": "approved", "comment": "尝试自批"},
            headers=console_hdrs,
        )
        assert st_lead_self == 403 and json.loads(b_ls.decode("utf-8"))["error"]["code"] == "self_approval_forbidden"

        # F8 + F12：客户投影绝不暴露 FDE 内部邮箱或 on_behalf_of_email；显式 auth_mode=totp 无配置仍 503；enable_totp="false" 返回 400
        inv = portal_auth.issue_invite(
            tmp_path, engagement_id=eid, email="boss@client.local", name="张总", role="client_approver", approval_role="business", created_by="fde@local"
        )
        st_r, h_r, b_r = _http_call(host, port, "POST", "/api/portal/auth/redeem", body={"token": inv.token})
        assert st_r == 200
        p_hdrs = {"Cookie": h_r.get("set-cookie-all", ""), "X-Portal-CSRF": json.loads(b_r.decode("utf-8"))["csrf_token"]}

        st_eng, _he, b_eng = _http_call(host, port, "GET", "/api/portal/engagement", headers=p_hdrs)
        assert st_eng == 200
        eng_json = json.loads(b_eng.decode("utf-8"))
        cr_view = eng_json["change_requests"][0]
        assert cr_view["drafted_by_fde"] is True
        assert "on_behalf_of_email" not in cr_view
        assert "fde@local" not in json.dumps(cr_view, ensure_ascii=False)

        st_totp_str, _hts, _bts = _http_call(
            host, port, "POST", "/api/portal/auth/activate-account", body={"password": _mk_pw("BoolChk"), "enable_totp": "false"}, headers=p_hdrs
        )
        assert st_totp_str == 400

        st_503_totp, _h5t, b_5t = _http_call(
            host,
            port,
            "POST",
            "/api/portal/approvals/go-live",
            body={"snapshot_sha256": sha, "decision": "approved", "auth_mode": "totp", "totp_code": "123456"},
            headers=p_hdrs,
        )
        assert st_503_totp == 503 and json.loads(b_5t.decode("utf-8"))["error"]["code"] == "smtp_not_configured"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    # F1 前端静态契约断言：fde-ui 代草 CR 必须声明并发送 impact_analysis 与 risk_tier
    ui_api_src = (REPO_ROOT / "fde-ui" / "src" / "api.ts").read_text(encoding="utf-8")
    ui_cr_src = (REPO_ROOT / "fde-ui" / "src" / "components" / "ChangeRequestPanel.tsx").read_text(encoding="utf-8")
    assert "impact_analysis: string" in ui_api_src
    assert "impact_analysis: draftImpact.trim()" in ui_cr_src and "risk_tier: draftRiskTier" in ui_cr_src


def test_review_hardening_sqlite_ha_dual_mode_migration_and_59_domains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖三方会审 F4：59/59 HA 注册表覆盖率 + File→SQLite-HA 无损迁移 + 空盘 Pod B 跨节点验真 + HA→File 导出。"""
    from v2.fde import pg_repository, pg_snapshot, repository as fde_repo, state_io

    assert len(state_io.PERSISTENT_STATE_REGISTRY) >= 59
    for ns in ("clause_registry", "portal_account", "portal_offline_code", "portal_milestone", "portal_prototype_meta", "portal_prototype_blob"):
        assert ns in state_io.REGISTRY_BY_DOMAIN_ID
    cov = state_io.ha_domain_coverage_report(tmp_path)
    assert cov["total_persistent_domains"] >= 59 and cov["ha_wired_domains"] == cov["total_persistent_domains"] and cov["coverage_percent"] == 100.0

    src_dir = tmp_path / "src_file"
    eid, sha = _seed_published_engagement(src_dir, "e-ha59")
    inv = portal_auth.issue_invite(
        src_dir, engagement_id=eid, email="boss@client.local", name="张总", role="client_approver", approval_role="business", created_by="fde@local", now=NOW
    )
    red = portal_auth.redeem_invite(src_dir, inv.token, now=NOW)
    ha_pw = _mk_pw("HaMig")
    portal_accounts.activate_account(src_dir, session=red.session, password=ha_pw, enable_totp=True, now=NOW)
    olc = portal_admin.issue_offline_go_live_code(src_dir, engagement_id=eid, email="boss@client.local", step="business", issued_by="fde@local", now=NOW)
    fde_clauses.save_clause_registry(src_dir, eid, [{"clause_id": "A1", "title": "HA迁移条款", "ac_ids": ["AC-1"]}])
    portal_milestones.define_milestone(src_dir, engagement_id=eid, milestone_id="ms-ha", title="HA里程碑", payment_ratio="50%", now=NOW)
    portal_prototypes.register_prototype(
        src_dir, engagement_id=eid, title="HA原型", html_content="<html><body><h1>HA</h1></body></html>", prototype_id="proto-ha"
    )

    ha_db = tmp_path / "ha59.sqlite3"
    repo = pg_repository.PostgresStateRepository(dialect="sqlite", sqlite_path=ha_db)
    repo.ensure_schema()
    mig = pg_snapshot.migrate_file_to_ha_repository(src_dir, repo, dry_run=False, verify=True)
    assert mig["ok"] is True and mig["post_verify_passed"] is True
    for ns in ("clause_registry", "portal_account", "portal_offline_code", "portal_milestone", "portal_prototype_meta", "portal_prototype_blob"):
        assert mig["migrated_counts_by_namespace"].get(ns, 0) >= 1

    # 空盘 Pod B 挂载同一 SQLite-HA，验证 6 域全部可直接读取与 CAS 写入
    monkeypatch.setenv("BANDI_STORAGE_BACKEND", "sqlite_ha")
    monkeypatch.setenv("BANDI_SQLITE_HA_PATH", str(ha_db))
    fde_repo.reset_active_repository_cache()
    try:
        pod_b = tmp_path / "pod_b_empty"
        pod_b.mkdir()
        assert fde_clauses.portal_clause_registry_view(pod_b, eid)[0]["clause_id"] == "A1"
        assert portal_milestones.list_milestones_client_view(pod_b, eid)[0]["milestone_id"] == "ms-ha"
        _pm, raw_p = portal_prototypes.read_prototype_html(pod_b, eid, "proto-ha")
        assert b"<h1>HA</h1>" in raw_p
        assert portal_accounts.has_active_offline_code(pod_b, engagement_id=eid, email="boss@client.local", snapshot_sha256=sha, now=NOW) is True
        # 在 HA 上通过 CAS 消费离线码并完成签认，二次消费必拒
        ver_olc = portal_accounts.verify_offline_go_live_code(
            pod_b, code_id=olc.code_id, code=olc.code, engagement_id=eid, email="boss@client.local", snapshot_sha256=sha, step="business", now=NOW + timedelta(minutes=1)
        )
        assert ver_olc["mode"] == "offline_code"
        with pytest.raises(portal_accounts.AccountError) as exc_ha_used:
            portal_accounts.verify_offline_go_live_code(
                pod_b, code_id=olc.code_id, code=olc.code, engagement_id=eid, email="boss@client.local", snapshot_sha256=sha, step="business", now=NOW + timedelta(minutes=2)
            )
        assert exc_ha_used.value.code == "used"

        # HA→File 导出回落盘验证
        exp_dir = tmp_path / "exported_file"
        pg_snapshot.export_engagement_to_files(repo, eid, exp_dir)
        assert (exp_dir / "fde" / "engagements" / eid / "clause-registry.json").is_file()
        assert (exp_dir / "fde" / "engagements" / eid / "portal" / "milestones" / "ms-ha.json").is_file()
        assert (exp_dir / "fde" / "engagements" / eid / "portal" / "prototypes" / "proto-ha.html").is_file()
    finally:
        repo.close()
        monkeypatch.undo()
        fde_repo.reset_active_repository_cache()
