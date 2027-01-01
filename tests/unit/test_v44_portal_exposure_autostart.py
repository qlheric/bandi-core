"""Change 4 Group 2 回归测试：独立 --portal-only 非回环暴露守卫、受信反代真实 IP 限流、无管理员跨平台自启与 Preflight 扩展。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
import pytest

from v2 import bandi_cli
from v2.fde import asgi_app, http_app, preflight, server_entry, user_autostart
from v2.portal import exposure_guard, http_support

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_ephemeral_self_signed_tls(tmp_dir: Path) -> tuple[Path, Path]:
    """现场动态生成一次性自签名 TLS 证书与私钥，源码内零硬编码 PEM/密钥。"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "portal.example.com")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_dir / "ephemeral_portal_cert.pem"
    key_path = tmp_dir / "ephemeral_portal_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def test_portal_exposure_guard_config_separates_console_and_enforces_four_prerequisites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 PORTAL_ALLOW_NON_LOOPBACK 绝不放宽内部工作台，BANDI_ALLOW_CONTAINER_BIND 绝不绕过门户门禁，且 --portal-only 非回环强制四项真实前提。"""
    # 1) 内部工作台忽略 PORTAL_ALLOW_NON_LOOPBACK=1（server_entry 必须拒启动）
    monkeypatch.setenv("PORTAL_ALLOW_NON_LOOPBACK", "1")
    monkeypatch.delenv("BANDI_ALLOW_CONTAINER_BIND", raising=False)
    rc_console = server_entry.main(["--host", "0.0.0.0", "--port", "18099", "--data-dir", str(tmp_path), "--no-open"])
    assert rc_console == 1

    # 2) BANDI_ALLOW_CONTAINER_BIND=1 绝不可绕过 --portal-only 非回环四项安全门禁（Claude #1 / Codex #1 / DSH #1）
    monkeypatch.delenv("PORTAL_ALLOW_NON_LOOPBACK", raising=False)
    monkeypatch.setenv("BANDI_ALLOW_CONTAINER_BIND", "1")
    rc_bypass = server_entry.main(
        ["--portal-only", "--host", "0.0.0.0", "--port", "18097", "--data-dir", str(tmp_path), "--no-open"]
    )
    assert rc_bypass == 1
    monkeypatch.delenv("BANDI_ALLOW_CONTAINER_BIND", raising=False)

    # 3) --portal-only 缺 TLS / Secure Cookie / Host / Origin 白名单必须逐项 fail-closed
    bad_cfg = exposure_guard.validate_portal_exposure_config(
        "0.0.0.0",
        portal_only=True,
        allow_portal_non_loopback_flag=True,
        env={"PORTAL_ALLOW_NON_LOOPBACK": "1"},
    )
    assert bad_cfg["ok"] is False
    assert len(bad_cfg["errors"]) >= 4

    rc_portal_bad = server_entry.main(
        ["--portal-only", "--allow-portal-non-loopback", "--host", "0.0.0.0", "--port", "18098", "--data-dir", str(tmp_path), "--no-open"]
    )
    assert rc_portal_bad == 1

    # 4) 通配 * 主机/来源与 0.0.0.0/0 全局信任反代必须被拒绝
    wild_cfg = exposure_guard.validate_portal_exposure_config(
        "0.0.0.0",
        portal_only=True,
        env={
            "PORTAL_ALLOW_NON_LOOPBACK": "1",
            "PORTAL_TRUST_PROXY": "1",
            "PORTAL_TRUSTED_PROXIES": "0.0.0.0/0",
            "PORTAL_PUBLIC_BASE_URL": "https://portal.example.com",
            "PORTAL_COOKIE_SECURE": "1",
            "PORTAL_ALLOWED_HOSTS": "*",
            "PORTAL_ALLOWED_ORIGINS": "http://portal.example.com",
        },
    )
    assert wild_cfg["ok"] is False
    assert any("代理网段" in e for e in wild_cfg["errors"])
    assert any("通配" in e for e in wild_cfg["errors"])

    # 5) 受信代理 HTTPS 终结模式四项齐全（且支持 true/yes 布尔统一口径）→ ok=True
    good_proxy_env = {
        "PORTAL_ALLOW_NON_LOOPBACK": "true",
        "PORTAL_TRUST_PROXY": "yes",
        "PORTAL_TRUSTED_PROXIES": "127.0.0.1/32,10.0.0.0/8",
        "PORTAL_PUBLIC_BASE_URL": "https://portal.example.com",
        "PORTAL_COOKIE_SECURE": "true",
        "PORTAL_ALLOWED_HOSTS": "portal.example.com",
        "PORTAL_ALLOWED_ORIGINS": "https://portal.example.com",
    }
    good_proxy = exposure_guard.validate_portal_exposure_config("0.0.0.0", portal_only=True, env=good_proxy_env)
    assert good_proxy["ok"] is True
    assert good_proxy["tls_mode"] == "trusted_proxy_https"
    assert good_proxy["trusted_proxy_count"] == 2

    # 6) 伪造/损坏 TLS 证书必须被真实 SSLContext.load_cert_chain 拦截（Codex #20）
    bad_cert = tmp_path / "dummy.crt"
    bad_key = tmp_path / "dummy.key"
    bad_cert.write_text("not-a-valid-certificate", encoding="utf-8")
    bad_key.write_text("not-a-valid-key", encoding="utf-8")
    bad_tls = exposure_guard.validate_portal_exposure_config(
        "0.0.0.0",
        portal_only=True,
        env={
            "PORTAL_ALLOW_NON_LOOPBACK": "1",
            "PORTAL_TLS_CERTFILE": str(bad_cert),
            "PORTAL_TLS_KEYFILE": str(bad_key),
            "PORTAL_COOKIE_SECURE": "1",
            "PORTAL_ALLOWED_HOSTS": "portal.example.com:8443",
            "PORTAL_ALLOWED_ORIGINS": "https://portal.example.com:8443",
        },
    )
    assert bad_tls["ok"] is False

    # 7) 真实自签名 TLS 证书与私钥 → ok=True & native_tls
    cert_f, key_f = _write_ephemeral_self_signed_tls(tmp_path)
    good_tls = exposure_guard.validate_portal_exposure_config(
        "0.0.0.0",
        portal_only=True,
        env={
            "PORTAL_ALLOW_NON_LOOPBACK": "1",
            "PORTAL_TLS_CERTFILE": str(cert_f),
            "PORTAL_TLS_KEYFILE": str(key_f),
            "PORTAL_COOKIE_SECURE": "1",
            "PORTAL_ALLOWED_HOSTS": "portal.example.com:8443",
            "PORTAL_ALLOWED_ORIGINS": "https://portal.example.com:8443",
        },
    )
    assert good_tls["ok"] is True and good_tls["tls_mode"] == "native_tls"


def test_runtime_portal_host_origin_guard_and_trusted_proxy_client_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 ASGI 与标准库双运行时 Host(421/400)/Origin(403)/受信代理 HTTPS(403) 守卫与真实 IP 防欺骗。"""
    # 1) 真实客户端 IP 解析：未启用或直连非受信代理时忽略伪造 X-Forwarded-For
    assert exposure_guard.resolve_trusted_client_ip("203.0.113.5", "198.51.100.99", env={}) == "203.0.113.5"
    assert (
        exposure_guard.resolve_trusted_client_ip(
            "203.0.113.5",
            "198.51.100.99",
            env={"PORTAL_TRUST_PROXY": "1", "PORTAL_TRUSTED_PROXIES": "10.0.0.0/8"},
        )
        == "203.0.113.5"
    )
    # 受信代理链路：从右向左剥离受信代理 10.1.2.3，返回真实客户端 198.51.100.7
    assert (
        exposure_guard.resolve_trusted_client_ip(
            "127.0.0.1",
            "198.51.100.7, 10.1.2.3",
            env={"PORTAL_TRUST_PROXY": "1", "PORTAL_TRUSTED_PROXIES": "127.0.0.1/32,10.0.0.0/8"},
        )
        == "198.51.100.7"
    )

    class _FakeHandler:
        client_address = ("127.0.0.1", 54321)
        headers = {"X-Forwarded-For": "198.51.100.88, 10.2.3.4", "X-Forwarded-Proto": "https"}

    monkeypatch.setenv("PORTAL_TRUST_PROXY", "true")
    monkeypatch.setenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1/32,10.0.0.0/8")
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "true")
    assert http_support.env_flag("PORTAL_COOKIE_SECURE") is True
    assert http_support.client_ip(_FakeHandler()) == "198.51.100.88"
    assert http_support.is_https(_FakeHandler()) is True

    # 原生 ASGI HTTPS 协议识别（Codex #10）
    class _TlsHandler:
        client_address = ("203.0.113.9", 443)
        headers: dict[str, str] = {}
        _is_tls_scheme = True

    assert http_support.is_https(_TlsHandler()) is True

    # 2) 运行时 Host/Origin/受信代理守卫（仅经 CLI portal_non_loopback=True 同样 100% 生效，不依赖 env，Claude #3）
    monkeypatch.delenv("PORTAL_ALLOW_NON_LOOPBACK", raising=False)
    monkeypatch.setenv("PORTAL_ALLOWED_HOSTS", "portal.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_ORIGINS", "https://portal.example.com")

    # 单元级验证畸形 Host（?/#/@）与重复 Host 拒收（Codex #17-18）
    ok_q, st_q, _, _ = exposure_guard.validate_portal_request_headers(
        "GET", "portal.example.com?evil=1", portal_only=True, force_non_loopback=True
    )
    assert ok_q is False and st_q == 421
    ok_dup, st_dup, _, _ = exposure_guard.validate_portal_request_headers(
        "GET",
        "portal.example.com",
        portal_only=True,
        force_non_loopback=True,
        host_headers=["portal.example.com", "evil.example.net"],
    )
    assert ok_dup is False and st_dup == 400

    app = http_app.FdeApp(data_dir=tmp_path, require_read_auth=False)
    asgi = asgi_app.create_asgi_app(app, portal_only=True, portal_non_loopback=True)

    # 非受信代理直连业务路由 → 403 untrusted_proxy（Codex #19）
    client_untrusted = TestClient(asgi, client=("203.0.113.9", 50000))
    r_untrusted = client_untrusted.post(
        "/api/portal/redeem",
        headers={"Host": "portal.example.com", "Origin": "https://portal.example.com", "X-Forwarded-Proto": "https"},
        json={"token": "x"},
    )
    assert r_untrusted.status_code == 403
    assert r_untrusted.json()["error"]["code"] == "untrusted_proxy"

    # 受信代理链路
    client = TestClient(asgi, client=("127.0.0.1", 50000))

    r_bad_host = client.get("/portal/healthz", headers={"Host": "evil.attacker.invalid"})
    assert r_bad_host.status_code == 421
    assert r_bad_host.json()["error"]["code"] == "invalid_host"

    r_ok_host = client.get("/portal/healthz", headers={"Host": "portal.example.com"})
    assert r_ok_host.status_code == 200

    # 受信代理缺少 X-Forwarded-Proto: https → 403 https_required
    r_no_https = client.post(
        "/api/portal/redeem",
        headers={"Host": "portal.example.com", "Origin": "https://portal.example.com"},
        json={"token": "x"},
    )
    assert r_no_https.status_code == 403
    assert r_no_https.json()["error"]["code"] == "https_required"

    # 受信代理 + HTTPS 下校验坏 Origin / null Origin / 缺 Origin&Referer 全部 403 forbidden_origin
    r_bad_origin = client.post(
        "/api/portal/redeem",
        headers={"Host": "portal.example.com", "Origin": "https://evil.example.net", "X-Forwarded-Proto": "https"},
        json={"token": "x"},
    )
    assert r_bad_origin.status_code == 403
    assert r_bad_origin.json()["error"]["code"] == "forbidden_origin"

    r_null_origin = client.post(
        "/api/portal/redeem",
        headers={"Host": "portal.example.com", "Origin": "null", "X-Forwarded-Proto": "https"},
        json={"token": "x"},
    )
    assert r_null_origin.status_code == 403
    assert r_null_origin.json()["error"]["code"] == "forbidden_origin"

    r_missing_origin = client.post(
        "/api/portal/redeem",
        headers={"Host": "portal.example.com", "X-Forwarded-Proto": "https"},
        json={"token": "x"},
    )
    assert r_missing_origin.status_code == 403
    assert r_missing_origin.json()["error"]["code"] == "forbidden_origin"

    # 标准库 HTTP 服务器同步验证（同样仅通过 portal_non_loopback=True）
    srv = http_app.make_fde_server(app, host="127.0.0.1", port=0, portal_only=True, portal_non_loopback=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        req_bad = urllib.request.Request(f"{base}/portal/healthz", headers={"Host": "spoofed.invalid"})
        with pytest.raises(urllib.error.HTTPError) as exc_h:
            urllib.request.urlopen(req_bad, timeout=5)
        assert exc_h.value.code == 421

        req_ok = urllib.request.Request(f"{base}/portal/healthz", headers={"Host": "portal.example.com"})
        with urllib.request.urlopen(req_ok, timeout=5) as resp_ok:
            assert resp_ok.status == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_admin_free_cross_platform_user_autostart_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证无管理员跨平台用户级自启：Windows 纯 ASCII .vbs + 脱离 Job 看门狗、Linux systemd --user 转义与 wants 链接、macOS LaunchAgents、非回环门户前置校验与无损卸载。"""
    data_dir = tmp_path / "bandi_data"
    startup_win = tmp_path / "win_startup"

    # 1) Windows 模式安装（幂等 + 纯 ASCII + 零密钥 + DETACHED_PROCESS/CREATE_BREAKAWAY_FROM_JOB + REPO_ROOT）
    res_w1 = user_autostart.install_autostart(
        role="portal",
        data_dir=data_dir,
        host="127.0.0.1",
        port=18087,
        startup_dir=startup_win,
        platform_override="windows",
    )
    assert res_w1["ok"] is True and res_w1["requires_admin"] is False and res_w1["launcher_is_ascii"] is True
    vbs_path = Path(res_w1["launcher_path"])
    wd_path = Path(res_w1["watchdog_path"])
    assert vbs_path.is_file() and wd_path.is_file()
    vbs_text = vbs_path.read_text(encoding="ascii")
    assert vbs_text.isascii() and "WScript.Shell" in vbs_text
    wd_text = wd_path.read_text(encoding="utf-8")
    assert "DETACHED_PROCESS" in wd_text and "CREATE_BREAKAWAY_FROM_JOB" in wd_text and "CREATE_NEW_PROCESS_GROUP" in wd_text
    assert "--portal-only" in wd_text and "PYTHONPATH" in wd_text

    # Windows 路径含 % 必须拒绝防环境变量展开注入（Codex #21）
    with pytest.raises(user_autostart.AutostartError) as exc_pct:
        user_autostart.build_autostart_plan(
            role="console", data_dir=tmp_path / "dir%TEMP%bad", startup_dir=startup_win, platform_override="windows"
        )
    assert exc_pct.value.code == "unsafe_path"

    # 非回环 Portal 安装缺安全前提须前置拒收，配齐后自动透传 --allow-portal-non-loopback（DSH #19）
    for k in (
        "PORTAL_ALLOW_NON_LOOPBACK",
        "PORTAL_TLS_CERTFILE",
        "PORTAL_TLS_KEYFILE",
        "PORTAL_TRUST_PROXY",
        "PORTAL_TRUSTED_PROXIES",
        "PORTAL_PUBLIC_BASE_URL",
        "PORTAL_COOKIE_SECURE",
        "PORTAL_ALLOWED_HOSTS",
        "PORTAL_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(user_autostart.AutostartError) as exc_nl:
        user_autostart.build_autostart_plan(
            role="portal", data_dir=data_dir, host="0.0.0.0", port=18087, startup_dir=startup_win, platform_override="windows"
        )
    assert exc_nl.value.code == "portal_exposure_unconfigured"

    monkeypatch.setenv("PORTAL_ALLOW_NON_LOOPBACK", "1")
    monkeypatch.setenv("PORTAL_TRUST_PROXY", "1")
    monkeypatch.setenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://portal.example.com")
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "1")
    monkeypatch.setenv("PORTAL_ALLOWED_HOSTS", "portal.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_ORIGINS", "https://portal.example.com")
    plan_nl = user_autostart.build_autostart_plan(
        role="portal", data_dir=data_dir, host="0.0.0.0", port=18087, startup_dir=startup_win, platform_override="windows"
    )
    assert "--allow-portal-non-loopback" in plan_nl["watchdog_content"]

    # 模拟用户日志落盘，验证 uninstall 仅删启动器不删数据与日志
    fake_log = data_dir / "autostart" / "bandi_portal.log"
    fake_log.write_text("alive\n", encoding="utf-8")
    st_on = user_autostart.autostart_status(role="portal", data_dir=data_dir, startup_dir=startup_win, platform_override="windows")
    assert st_on["installed"] is True

    un = user_autostart.uninstall_autostart(role="portal", data_dir=data_dir, startup_dir=startup_win, platform_override="windows")
    assert un["removed"] is True and un["data_preserved"] is True
    assert not vbs_path.exists()
    assert fake_log.is_file() and wd_path.is_file()

    # 2) Linux systemd --user 模板生成（% 转义 %% + default.target.wants 启用链接 + uninstall 清理，Codex #23 / DSH #7-8）
    lin_startup = tmp_path / "lin_systemd"
    lin_data = tmp_path / "bandi_100%_data"
    res_l = user_autostart.install_autostart(
        role="console", data_dir=lin_data, startup_dir=lin_startup, platform_override="linux"
    )
    unit_txt = Path(res_l["launcher_path"]).read_text(encoding="utf-8")
    assert "[Service]" in unit_txt and "WantedBy=default.target" in unit_txt
    assert "100%%" in unit_txt
    wants_link = Path(res_l["enabled_link_path"])
    assert wants_link.exists() or wants_link.is_symlink()
    un_l = user_autostart.uninstall_autostart(
        role="console", data_dir=lin_data, startup_dir=lin_startup, platform_override="linux"
    )
    assert un_l["removed"] is True and not wants_link.exists() and not wants_link.is_symlink()

    # 3) macOS LaunchAgents 模板生成
    mac_startup = tmp_path / "mac_agents"
    res_m = user_autostart.install_autostart(
        role="console", data_dir=data_dir, startup_dir=mac_startup, platform_override="darwin"
    )
    plist_txt = Path(res_m["launcher_path"]).read_text(encoding="utf-8")
    assert "<plist" in plist_txt and "dev.bandi.console" in plist_txt

    # 4) M1 保留端口 18080 必须被拒绝
    with pytest.raises(user_autostart.AutostartError) as exc_port:
        user_autostart.build_autostart_plan(role="console", data_dir=data_dir, port=18080, startup_dir=startup_win, platform_override="windows")
    assert exc_port.value.code == "invalid_port"

    # 5) CLI 冒烟：bandi autostart dry-run / install / status / uninstall
    capsys.readouterr()
    assert bandi_cli.main(
        ["autostart", "dry-run", "--role", "console", "--data-dir", str(data_dir), "--startup-dir", str(startup_win), "--platform", "windows", "--json"]
    ) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["action"] == "dry_run" and dry_out["requires_admin"] is False


def test_preflight_portal_exposure_security_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 preflight 扩展：本地回环默认绿灯；开启 PORTAL_ALLOW_NON_LOOPBACK 但缺安全前提必 fail；配齐必 pass。"""
    for k in (
        "PORTAL_ALLOW_NON_LOOPBACK",
        "PORTAL_PUBLIC_BASE_URL",
        "BANDI_PORTAL_BASE_URL",
        "PORTAL_TLS_CERTFILE",
        "PORTAL_TLS_KEYFILE",
        "PORTAL_TRUST_PROXY",
        "PORTAL_TRUSTED_PROXIES",
        "PORTAL_COOKIE_SECURE",
        "PORTAL_ALLOWED_HOSTS",
        "PORTAL_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(k, raising=False)

    r_local = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    by_name = {c["name"]: c for c in r_local["checks"]}
    assert by_name["portal_exposure_security"]["status"] == "pass"

    monkeypatch.setenv("PORTAL_ALLOW_NON_LOOPBACK", "1")
    r_bad = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    assert r_bad["ready"] is False
    assert {c["name"]: c for c in r_bad["checks"]}["portal_exposure_security"]["status"] == "fail"

    monkeypatch.setenv("PORTAL_TRUST_PROXY", "1")
    monkeypatch.setenv("PORTAL_TRUSTED_PROXIES", "127.0.0.1/32")
    monkeypatch.setenv("PORTAL_PUBLIC_BASE_URL", "https://portal.example.com")
    monkeypatch.setenv("PORTAL_COOKIE_SECURE", "1")
    monkeypatch.setenv("PORTAL_ALLOWED_HOSTS", "portal.example.com")
    monkeypatch.setenv("PORTAL_ALLOWED_ORIGINS", "https://portal.example.com")
    r_good = preflight.run_preflight(REPO_ROOT, tmp_path, strict_privatization=False)
    assert {c["name"]: c for c in r_good["checks"]}["portal_exposure_security"]["status"] == "pass"
