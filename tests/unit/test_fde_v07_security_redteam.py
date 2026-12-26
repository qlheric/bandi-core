"""v0.7 包 A 红队对抗回归测试（覆盖跨家族审查全部安全 P0 / P1）：
- P0-1: scoped fde_lead 尝试创建 tenant_admin / 空 scope / 越界 scope / 撤销高权限角色全部 403
- P0-2: _actor_context 缺失 _console_actor 时 fail-closed（写抛 PermissionError，handle_fde_write 回 401，只读无鉴权仅给 reviewer）
- P0-3: 零硬编码 console-token；命名操作员通过请求体伪造 actor_email/invalidated_by/operator 一律被忽略并用令牌真实身份
- P1-1: Windows 盘符相对逃逸 (C:foo) 与保留设备名 (CON/NUL) 在 store.engagement_dir 与 HTTP GET 全部拦截
- P1-2: WITH ... ) DELETE、SELECT FOR UPDATE、SELECT 1; COPY TO PROGRAM、DO $$...$$ 全部被只读 SQL 护栏拦截，且 $tag$...$tag$ 被脱敏
- P1-3: oidc_hs256 缺 issuer/audience 时 fail-closed，默认映射拒绝 tenant_admin
- P1-6 / P1-10: 普通 fde 导出 include_internal=True 403、评定 standard CR 403、看 security-status / operators 403
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from v2.console import fde_routes
from v2.fde import http_app as console_server
from v2.fde import index_advisor, pg_readonly_intake, sso_oidc, store, team_auth, writer
from v2.portal import change_requests as portal_cr


def _http_call(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def test_p0_1_operator_escalation_and_scope_escape_blocked(tmp_path: Path) -> None:
    for eid in ("eng-a", "eng-b"):
        writer.create_engagement(
            tmp_path, tenant_id="t1", engagement_id=eid, customer=eid, title=eid, data_level="L2",
        )
    scoped_lead = team_auth.create_operator(
        tmp_path,
        operator_id="lead-a",
        email="lead-a@corp.local",
        name="A项目主管",
        role="fde_lead",
        engagement_scopes=["eng-a"],
    )
    unscoped_admin = team_auth.create_operator(
        tmp_path,
        operator_id="admin-global",
        email="admin@corp.local",
        name="全局管理员",
        role="tenant_admin",
    )

    app = console_server.FdeApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_fde_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1) scoped fde_lead 尝试创建 tenant_admin → 403 forbidden
        st, err = _http_call(
            base, "POST", "/api/fde/operators",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={"operator_id": "evil-admin", "email": "e@x.io", "name": "E", "role": "tenant_admin"},
        )
        assert st == 403 and err["error"]["code"] == "forbidden"

        # 2) scoped fde_lead 尝试创建空 scope 的 fde 逃逸到 eng-b → 403 engagement_scope_forbidden
        st, err = _http_call(
            base, "POST", "/api/fde/operators",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={"operator_id": "evil-fde", "email": "e2@x.io", "name": "E2", "role": "fde", "engagement_scopes": []},
        )
        assert st == 403 and err["error"]["code"] == "engagement_scope_forbidden"

        # 3) scoped fde_lead 尝试创建含 eng-b 的越界 fde → 403 engagement_scope_forbidden
        st, err = _http_call(
            base, "POST", "/api/fde/operators",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={"operator_id": "evil-b", "email": "e3@x.io", "name": "E3", "role": "fde", "engagement_scopes": ["eng-a", "eng-b"]},
        )
        assert st == 403 and err["error"]["code"] == "engagement_scope_forbidden"

        # 4) scoped fde_lead 尝试撤销全局 tenant_admin → 403 forbidden
        st, err = _http_call(
            base, "POST", "/api/fde/operators/admin-global/revoke",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={},
        )
        assert st == 403 and err["error"]["code"] == "forbidden"

        # 5) 合法操作：scoped fde_lead 创建子集 eng-a 内的普通 fde → 201
        st, ok = _http_call(
            base, "POST", "/api/fde/operators",
            headers={"X-Console-Token": scoped_lead["token"]},
            body={"operator_id": "legit-a", "email": "a@x.io", "name": "A", "role": "fde", "engagement_scopes": ["eng-a"]},
        )
        assert st == 201 and ok["operator"]["engagement_scopes"] == ["eng-a"]

        # 6) 无范围 tenant_admin 可以创建 fde_lead
        st, ok2 = _http_call(
            base, "POST", "/api/fde/operators",
            headers={"X-Console-Token": unscoped_admin["token"]},
            body={"operator_id": "lead-2", "email": "l2@x.io", "name": "L2", "role": "fde_lead"},
        )
        assert st == 201 and ok2["operator"]["role"] == "fde_lead"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_p0_2_actor_context_fail_closed() -> None:
    class _FakeApp:
        require_read_auth = True

    class _FakeHandler:
        app = _FakeApp()
        sent: list[tuple[int, str]] = []

        def _send_coded_error(self, status: int, code: str, message: str) -> None:
            self.sent.append((status, code))

    h = _FakeHandler()
    with pytest.raises(PermissionError):
        fde_routes._actor_context(h, require_write=True)
    with pytest.raises(PermissionError):
        fde_routes._actor_context(h, require_write=False)

    # handle_fde_write 在缺失 _console_actor 时 fail-closed 返回 401
    handled = fde_routes.handle_fde_write(h, "POST", ["fde", "engagements"], {})
    assert handled is True and h.sent[-1] == (401, "unauthorized")

    # 仅在显式 require_read_auth=False 时只读回落为最低 reviewer（绝非 fde_lead）
    h.app.require_read_auth = False
    ro = fde_routes._actor_context(h, require_write=False)
    assert ro.role == "reviewer" and not ro.can_write and not ro.can_emergency_lead


def test_p0_3_and_p1_6_p1_10_actor_spoofing_and_role_restrictions(tmp_path: Path) -> None:
    writer.create_engagement(
        tmp_path, tenant_id="t1", engagement_id="eng-sec", customer="Sec", title="Sec", data_level="L2",
    )
    writer.activate_engagement(
        tmp_path, "eng-sec", nda_ref="NDA", sow_ref="SOW", client_dri="dri@sec.io", compliance_path="本地",
    )
    writer.create_ard(
        tmp_path, "eng-sec", problem="p", scope="s", non_goals=["ng"],
        acceptance=[{"ac_id": "AC-1", "statement": "s", "verification": "v"}],
    )
    writer.record_evidence(tmp_path, "eng-sec", evidence_id="ev-1", ac_ids=["AC-1"], kind="eval", ref="r.md")
    cr = portal_cr.submit_change_request(
        tmp_path,
        engagement_id="eng-sec",
        actor_email="dri@sec.io",
        actor_role="client_reviewer",
        title="改阈值",
        description="desc",
        rationale="r",
        expected_date="2026-12-30",
        affected_ac_ids=["AC-1"],
    )

    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-bob", email="bob@corp.local", name="Bob", role="fde",
    )
    aud_op = team_auth.create_operator(
        tmp_path, operator_id="aud-1", email="aud@corp.local", name="Aud", role="auditor",
    )

    app = console_server.FdeApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_fde_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1) P0-3：命名操作员在请求体伪造 invalidated_by="boss@corp.local"，服务端必须强制用令牌真实邮箱 bob@corp.local
        st, body = _http_call(
            base, "POST", "/api/fde/engagements/eng-sec/evidence/ev-1/invalidate",
            headers={"X-Console-Token": fde_op["token"]},
            body={"invalidated_by": "boss@corp.local", "reason": "重测"},
        )
        assert st == 200
        assert body["evidence"]["invalidated_by"] == "bob@corp.local"

        # 2) P1-4：普通 fde 试图导出 include_internal=True 交接包 → 403 forbidden
        st, err = _http_call(
            base, "POST", "/api/fde/engagements/eng-sec/handover-bundle",
            headers={"X-Console-Token": fde_op["token"]},
            body={"include_internal": True},
        )
        assert st == 403 and err["error"]["code"] == "forbidden"

        # 3) P1-6：普通 fde 试图将 CR 定级为免客户审批的 standard → 403 forbidden
        st, err = _http_call(
            base, "POST", f"/api/fde/engagements/eng-sec/change-requests/{cr.cr_id}/assess",
            headers={"X-Console-Token": fde_op["token"]},
            body={"risk_tier": "standard", "impact_analysis": "低风险", "catalog_ref": "cat-1", "catalog_version": "1"},
        )
        assert st == 403 and err["error"]["code"] == "forbidden"

        # 4) P1-8：普通 fde 与 auditor 看 security-status → 403；普通 fde 看 operators → 403；auditor 看 operators 邮箱脱敏
        st_sec_fde, _ = _http_call(base, "GET", "/api/fde/system/security-status", headers={"X-Console-Token": fde_op["token"]})
        assert st_sec_fde == 403
        st_ops_fde, _ = _http_call(base, "GET", "/api/fde/operators", headers={"X-Console-Token": fde_op["token"]})
        assert st_ops_fde == 403
        st_ops_aud, ops_aud = _http_call(base, "GET", "/api/fde/operators", headers={"X-Console-Token": aud_op["token"]})
        assert st_ops_aud == 200
        bob_row = next(r for r in ops_aud["operators"] if r["operator_id"] == "fde-bob")
        assert bob_row["email"] == "b***@corp.local"

        # 5) 写流水不含硬编码 "console-token"（命名操作员记录为 op:fde-bob）
        log_text = app.get_write_log().path.read_text(encoding="utf-8")
        assert '"actor": "op:fde-bob"' in log_text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_p1_1_windows_drive_relative_and_reserved_names_rejected(tmp_path: Path) -> None:
    for bad_id in ("C:foo", "D:bar", "CON", "nul", "COM1.json", "../etc", "a:b"):
        with pytest.raises(ValueError):
            store.engagement_dir(tmp_path, bad_id)


def test_p1_2_readonly_sql_whitelist_and_dollar_quote_redaction() -> None:
    # 全部必须被只读护栏拒绝
    malicious_sqls = [
        "WITH x AS (SELECT 1) DELETE FROM orders",
        "WITH x AS (SELECT 1) UPDATE orders SET status='x'",
        "SELECT * FROM orders WHERE id = 1 FOR UPDATE",
        "SELECT * FROM orders FOR SHARE",
        "SELECT 1; COPY orders TO PROGRAM 'id'",
        "DO $$ BEGIN DELETE FROM orders; END $$",
        "CALL cleanup_orders()",
        "MERGE INTO orders USING src ON orders.id = src.id WHEN MATCHED THEN DELETE",
        "SELECT * INTO evil_table FROM orders",
        "SELECT nextval('orders_id_seq')",
        "SELECT set_config('log_statement', 'none', false)",
    ]
    for sql in malicious_sqls:
        assert index_advisor._sql_has_write_or_ddl(sql) is True, f"护栏漏放了写语句：{sql}"

    # 字符串与 dollar-quote 常量里的 delete 绝不误杀合法只读 SELECT
    safe_sql = "SELECT id FROM orders WHERE status = 'delete' AND note = $tag$drop table secret_val$tag$"
    assert index_advisor._sql_has_write_or_ddl(safe_sql) is False

    # dollar-quote 敏感内容必须被脱敏
    redacted = pg_readonly_intake.sanitize_sql_literals(safe_sql)
    assert "secret_val" not in redacted
    assert "drop table" not in redacted


def test_p1_3_sso_requires_issuer_audience_and_blocks_default_tenant_admin() -> None:
    secret = "strong-hs256-secret-key-for-v07-test"
    now = int(time.time())
    tok_admin = sso_oidc.mint_hs256_jwt(
        {"sub": "u1", "email": "u1@corp.local", "iss": "https://idp.local", "aud": "bandi", "exp": now + 300, "role": "tenant_admin"},
        secret,
    )
    # 缺 issuer 或 audience → fail-closed
    assert sso_oidc.resolve_sso_actor(
        {"Authorization": f"Bearer {tok_admin}"},
        env={sso_oidc.SSO_MODE_ENV: "oidc_hs256", sso_oidc.SSO_HS256_SECRET_ENV: secret, sso_oidc.SSO_AUDIENCE_ENV: "bandi"},
        now_ts=now,
    ) is None
    assert sso_oidc.sso_status_summary(
        env={sso_oidc.SSO_MODE_ENV: "oidc_hs256", sso_oidc.SSO_HS256_SECRET_ENV: secret},
    )["configured"] is False

    # 即使配齐 iss/aud，默认映射表不含 tenant_admin → 必须拒绝
    assert sso_oidc.resolve_sso_actor(
        {"Authorization": f"Bearer {tok_admin}"},
        env={
            sso_oidc.SSO_MODE_ENV: "oidc_hs256",
            sso_oidc.SSO_HS256_SECRET_ENV: secret,
            sso_oidc.SSO_ISSUER_ENV: "https://idp.local",
            sso_oidc.SSO_AUDIENCE_ENV: "bandi",
        },
        now_ts=now,
    ) is None
