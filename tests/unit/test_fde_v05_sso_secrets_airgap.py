"""v0.5 私有化安全基础设施单测：
1. D-045 OIDC/SSO 身份映射适配器（HS256 验签、alg=none/过期/未知角色拒绝、trusted_proxy 防伪造、HTTP 端到端角色+scope 隔离）
2. D-045 受控密钥托管解析器（env / file / vault_kv2，异常不泄露明文与 VAULT_TOKEN，Console auth 挂卷兼容）
3. D-045/D-047 离线气隙包构建/验真 + 全量数据备份与独立沙箱恢复演练（含篡改拦截与 CLI 验证）
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from v2.console import auth as console_auth
from v2.console import server as console_server
from v2.fde import airgap_ops, secret_provider, solution_manifest, sso_oidc, writer

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_CLI = REPO_ROOT / "scripts" / "fde.py"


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


# ---------------------------------------------------------------- 1. OIDC / SSO (D-045)


def test_sso_oidc_hs256_negative_controls_and_http_enforcement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "super-secret-hs256-key-at-least-32-bytes"
    now = int(time.time())
    valid_claims = {
        "sub": "u-alice",
        "email": "alice@corp.local",
        "iss": "https://idp.corp.local",
        "aud": "bandi-fde",
        "exp": now + 600,
        "groups": ["corp-fde-team"],
        "engagement_scopes": ["eng-sso-a"],
    }
    env_cfg = {
        sso_oidc.SSO_MODE_ENV: "oidc_hs256",
        sso_oidc.SSO_HS256_SECRET_ENV: secret,
        sso_oidc.SSO_ISSUER_ENV: "https://idp.corp.local",
        sso_oidc.SSO_AUDIENCE_ENV: "bandi-fde",
        sso_oidc.SSO_ROLE_MAP_ENV: json.dumps({"corp-fde-team": "fde", "corp-auditors": "auditor"}),
    }

    # 默认 disabled 时 fail-closed
    jwt_ok = sso_oidc.mint_hs256_jwt(valid_claims, secret)
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_ok}"}, env={}) is None

    # 正常解析
    actor = sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_ok}"}, env=env_cfg, now_ts=now)
    assert actor is not None
    assert actor.role == "fde"
    assert actor.engagement_scopes == ("eng-sso-a",)

    # 阴性对照 1：alg=none 攻击必须拒绝
    h_none = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode("ascii")
    p_b64 = base64.urlsafe_b64encode(json.dumps(valid_claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {h_none}.{p_b64}.fake"}, env=env_cfg, now_ts=now) is None

    # 阴性对照 2：已过期 / 错误 issuer / 未映射角色均拒绝
    jwt_expired = sso_oidc.mint_hs256_jwt({**valid_claims, "exp": now - 120}, secret)
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_expired}"}, env=env_cfg, now_ts=now) is None

    jwt_bad_iss = sso_oidc.mint_hs256_jwt({**valid_claims, "iss": "https://evil.invalid"}, secret)
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_bad_iss}"}, env=env_cfg, now_ts=now) is None

    jwt_bad_role = sso_oidc.mint_hs256_jwt({**valid_claims, "groups": ["unknown-group"]}, secret)
    assert sso_oidc.resolve_sso_actor({"Authorization": f"Bearer {jwt_bad_role}"}, env=env_cfg, now_ts=now) is None

    # 阴性对照 3：trusted_proxy 无共享密钥头必须拒绝
    proxy_env = {
        sso_oidc.SSO_MODE_ENV: "trusted_proxy",
        sso_oidc.SSO_PROXY_SECRET_ENV: "proxy-shared-secret-2026-strong",
    }
    assert sso_oidc.resolve_sso_actor(
        {"X-Forwarded-User": "bob", "X-Forwarded-Email": "bob@corp.local", "X-Forwarded-Role": "fde"},
        env=proxy_env,
    ) is None
    proxy_actor = sso_oidc.resolve_sso_actor(
        {
            "X-Bandi-Proxy-Secret": "proxy-shared-secret-2026-strong",
            "X-Forwarded-User": "bob",
            "X-Forwarded-Email": "bob@corp.local",
            "X-Forwarded-Role": "auditor",
        },
        env=proxy_env,
    )
    assert proxy_actor is not None and proxy_actor.role == "auditor" and not proxy_actor.can_write

    # HTTP 端到端集成：SSO Bearer JWT 继承角色 SoD 与 engagement_scopes 隔离
    for eid in ("eng-sso-a", "eng-sso-b"):
        writer.create_engagement(
            tmp_path, tenant_id="t1", engagement_id=eid, customer=eid, title=eid, data_level="L2",
        )
    for k, v in env_cfg.items():
        monkeypatch.setenv(k, v)
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 仅能看 eng-sso-a，访问 eng-sso-b 返回 403 engagement_scope_forbidden
        st_list, body_list = _http_call(base, "GET", "/api/fde/engagements", headers={"Authorization": f"Bearer {jwt_ok}"})
        assert st_list == 200
        assert [i["engagement_id"] for i in body_list["items"]] == ["eng-sso-a"]

        st_b, err_b = _http_call(base, "GET", "/api/fde/engagements/eng-sso-b", headers={"Authorization": f"Bearer {jwt_ok}"})
        assert st_b == 403 and err_b["error"]["code"] == "engagement_scope_forbidden"

        # auditor JWT 禁止 POST 写操作（403 forbidden）
        jwt_aud = sso_oidc.mint_hs256_jwt({**valid_claims, "sub": "u-aud", "groups": ["corp-auditors"]}, secret)
        st_w, err_w = _http_call(
            base,
            "POST",
            "/api/fde/engagements/eng-sso-a/legal-hold",
            headers={"Authorization": f"Bearer {jwt_aud}"},
            body={"enabled": True, "reason": "try write"},
        )
        assert st_w == 403 and err_w["error"]["code"] == "forbidden"
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- 2. Secret Provider (D-045)


def test_secret_provider_env_file_vault_and_console_token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) env
    assert secret_provider.resolve_secret({"provider": "env", "env_var": "MY_SEC"}, env={"MY_SEC": "val-123"}) == "val-123"
    with pytest.raises(secret_provider.SecretProviderError) as exc_env:
        secret_provider.resolve_secret({"provider": "env", "env_var": "MISSING_VAR"}, env={})
    assert exc_env.value.code == "secret_missing"

    # 2) file（Docker/K8s Secret 挂卷）+ 相对路径拒绝
    with pytest.raises(secret_provider.SecretProviderError) as exc_rel:
        secret_provider.load_secret_from_file("relative/secret.txt")
    assert exc_rel.value.code == "invalid_path"

    sec_file = tmp_path / "console_token.secret"
    sec_file.write_text("mounted-console-secret-xyz\n", encoding="utf-8")
    assert secret_provider.load_secret_from_file(sec_file) == "mounted-console-secret-xyz"

    # Console auth 优先支持 BANDI_CONSOLE_TOKEN_FILE
    monkeypatch.delenv(console_auth.TOKEN_ENV, raising=False)
    monkeypatch.setenv(console_auth.TOKEN_FILE_ENV, str(sec_file))
    assert console_auth.load_or_create_token(tmp_path / "fallback_token") == "mounted-console-secret-xyz"

    # 3) vault_kv2（正常 + 403 失败不泄露 VAULT_TOKEN）
    class _FakeResp(io.BytesIO):
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False

    def _ok_opener(req, timeout=5.0):
        assert req.headers["X-vault-token"] == "hvs.secret-vault-tok"
        assert req.full_url == "https://vault.internal:8200/v1/secret/data/bandi"
        return _FakeResp(json.dumps({"data": {"data": {"console_token": "vault-val-999"}}}).encode("utf-8"))

    val = secret_provider.load_secret_from_vault_kv2(
        "secret/data/bandi",
        "console_token",
        vault_addr="https://vault.internal:8200",
        vault_token="hvs.secret-vault-tok",
        opener=_ok_opener,
    )
    assert val == "vault-val-999"

    def _deny_opener(req, timeout=5.0):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    with pytest.raises(secret_provider.SecretProviderError) as exc_v:
        secret_provider.load_secret_from_vault_kv2(
            "secret/data/bandi",
            "console_token",
            vault_addr="https://vault.internal:8200",
            vault_token="hvs.NEVER_LEAK_ME",
            opener=_deny_opener,
        )
    assert exc_v.value.code == "vault_http_error"
    assert "NEVER_LEAK_ME" not in str(exc_v.value)


# ---------------------------------------------------------------- 3. Air-Gap Bundle & Backup Drill (D-045 / D-047)


def test_airgap_bundle_and_backup_restore_drill_and_tamper_detection(tmp_path: Path) -> None:
    # 1) 构造气隙包并独立验真（验证不夹带 .env）
    airgap_zip = tmp_path / "bandi-airgap-v0.5.zip"
    built = airgap_ops.build_airgap_bundle(REPO_ROOT, airgap_zip, release_version="0.5.0")
    assert built["file_count"] > 5
    verified = airgap_ops.verify_airgap_bundle(airgap_zip)
    assert verified["verified"] is True
    assert verified["bundle_sha256"] == built["bundle_sha256"]
    with zipfile.ZipFile(airgap_zip, "r") as zf:
        names = zf.namelist()
        assert not any(n.endswith(".env") for n in names)
        assert "vendor/FREEZE.sha256" in names

    # 篡改成员字节 → verify_airgap_bundle 必须失败
    tampered_zip = tmp_path / "tampered-airgap.zip"
    with zipfile.ZipFile(airgap_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "vendor/FREEZE.sha256":
                raw = raw + b"# tampered\n"
            zout.writestr(item, raw)
    with pytest.raises(airgap_ops.AirgapOpsError) as exc_tamper:
        airgap_ops.verify_airgap_bundle(tampered_zip)
    assert exc_tamper.value.code == "integrity_error"

    # 2) D-047 数据备份与独立沙箱恢复演练
    data_dir = tmp_path / "prod-data"
    writer.create_engagement(
        data_dir, tenant_id="t-bk", engagement_id="eng-bk", customer="备份客户", title="灾备演练", data_level="L2",
    )
    writer.activate_engagement(
        data_dir, "eng-bk", nda_ref="NDA-1", sow_ref="SOW-1", client_dri="dri@bk.local", compliance_path="本地隔离",
    )
    solution_manifest.save_solution_manifest(
        data_dir, "eng-bk", version="0.5.0", core_version="0.5.0",
        customization_tier="L1", deliverable_kind="agent_app", rollback_ref="git:v0.4.0",
    )
    backup_zip = tmp_path / "backup.zip"
    bk = airgap_ops.create_data_backup(data_dir, backup_zip)
    assert bk["file_count"] >= 3

    sandbox = tmp_path / "restore-sandbox"
    drill = airgap_ops.verify_and_restore_drill(backup_zip, sandbox)
    assert drill["drill_passed"] is True
    assert drill["restored_engagements"] == ["eng-bk"]
    assert drill["corrupt_items"] == []

    # 禁止覆盖非空沙箱目录
    with pytest.raises(airgap_ops.AirgapOpsError) as exc_nonempty:
        airgap_ops.verify_and_restore_drill(backup_zip, sandbox)
    assert exc_nonempty.value.code == "sandbox_not_empty"

    # 3) CLI 子命令端到端冒烟
    cli_bk = tmp_path / "cli-backup.zip"
    cli_sbx = tmp_path / "cli-sandbox"
    cp1 = subprocess.run(
        [sys.executable, str(FDE_CLI), "--data-dir", str(data_dir), "--json", "backup-create", "--out", str(cli_bk)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert cp1.returncode == 0, cp1.stderr
    cp2 = subprocess.run(
        [sys.executable, str(FDE_CLI), "--data-dir", str(data_dir), "--json", "backup-drill", str(cli_bk), "--sandbox", str(cli_sbx)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert cp2.returncode == 0, cp2.stderr
    assert json.loads(cp2.stdout)["drill"]["drill_passed"] is True


def test_system_security_status_and_backup_drill_http_endpoints(tmp_path: Path) -> None:
    from v2.fde import team_auth

    writer.create_engagement(
        tmp_path, tenant_id="t-sys", engagement_id="eng-sys", customer="Sys", title="Sys", data_level="L2",
    )
    fde_op = team_auth.create_operator(
        tmp_path, operator_id="fde-sys-1", email="fde@sys.local", name="普通FDE", role="fde",
    )
    app = console_server.ConsoleApp(data_dir=tmp_path, require_read_auth=True)
    master = app.get_token()
    httpd = console_server.make_server(app, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        st_s, body_s = _http_call(base, "GET", "/api/fde/system/security-status", headers={"X-Console-Token": master})
        assert st_s == 200
        assert body_s["contract_schema"]["present"] is True
        assert body_s["actor"]["role"] == "fde_lead"
        assert master not in json.dumps(body_s)

        # 普通 fde 禁止触发系统级备份演练（403）
        st_deny, err_deny = _http_call(base, "POST", "/api/fde/system/backup", headers={"X-Console-Token": fde_op["token"]})
        assert st_deny == 403 and err_deny["error"]["code"] == "forbidden"

        # 主令牌（fde_lead）可执行系统备份与独立沙箱恢复演练
        st_ok, body_ok = _http_call(base, "POST", "/api/fde/system/backup", headers={"X-Console-Token": master})
        assert st_ok == 200
        assert body_ok["drill"]["drill_passed"] is True
        assert body_ok["drill"]["restored_engagements"] == ["eng-sys"]
    finally:
        httpd.shutdown()
        httpd.server_close()

