"""TASK-106：真实 SMTP 适配器（v2.portal.mailer）+ 本地 loopback 假 SMTP 收发测试。

覆盖：
A. 配置解析：缺必填 / 坏 PORT / 坏 SECURITY / 用户名密码配对 / 坏 timeout / 坏地址 / CRLF /
   plain 仅 loopback / 旧 PORTAL_SMTP_READY 不生效 / safe_config_status 不泄露敏感值；
B. 发送参数校验：坏收件人 / 坏 code / 坏 expires_minutes / 未配置 / 校验先于网络；
C. 真实协议收发：测试内纯标准库 fake SMTP sink（127.0.0.1 动态端口），真实 smtplib 发信并解析
   EmailMessage 校验 From/To/Subject/正文（含验证码与有效期）——不是 mock；
D. 错误路径：connect_failed（未监听端口）/ 超时（只连不说话的 loopback 端口）/ auth_failed（535）/
   tls_failed（STARTTLS 不受支持 / SSL 握手失败）/ send_failed（RCPT 550）；
   异常消息、repr、格式化 traceback、返回值均不含 code / password；
E. 静态：纯标准库、无 print/logging、不读取 PORTAL_SMTP_READY、password 字段 repr=False、frozen。

不联网：只连 127.0.0.1 的测试内端口；不改 Portal 现有路由；不读改 review-receipts。
测试里的验证码与密码都是**假哨兵值**，不是任何真实凭据。
"""
from __future__ import annotations

import ast
import dataclasses
import email
import email.policy
import json
import os
import socket
import socketserver
import ssl
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import mailer  # noqa: E402
from v2.portal.mailer import (  # noqa: E402
    MAILER_ERROR_CODES,
    MailerError,
    SmtpConfig,
    configured_from_env,
    safe_config_status,
    send_go_live_otp,
)

SENDER = "no-reply@bandi.test"
RECIPIENT = "client@example.test"
OTP_CODE = "135790"                         # 假验证码（仅测试用）
PASSWORD_SENTINEL = "pw-FAKE-SENTINEL-7c1e"  # 假密码哨兵：任何输出里都不许出现
SUBJECT = "【Bandi】Go-Live 验证码"


# ---------------------------------------------------------------- 环境变量夹具

def _minimal_env(**overrides: str) -> dict[str, str]:
    """最小合法配置（默认 starttls + 外部主机，不实际连接）。"""
    env = {"PORTAL_SMTP_HOST": "smtp.example.test", "PORTAL_SMTP_FROM": SENDER}
    env.update(overrides)
    return env


def _plain_env(port: int | str, **overrides: str) -> dict[str, str]:
    """loopback plaintext 测试配置。"""
    env = {
        "PORTAL_SMTP_HOST": "127.0.0.1",
        "PORTAL_SMTP_PORT": str(port),
        "PORTAL_SMTP_SECURITY": "plain",
        "PORTAL_SMTP_FROM": SENDER,
        "PORTAL_SMTP_TIMEOUT_SECONDS": "2",
    }
    env.update(overrides)
    return env


def _unused_port() -> int:
    """拿一个当前没有监听的 loopback 临时端口（绑定后立刻关闭）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------- 测试内 fake SMTP sink

class _FakeSmtpServer:
    """最小 SMTP sink（纯标准库 socket/socketserver/threading；只绑 127.0.0.1:0）。

    支持：EHLO（含 AUTH PLAIN LOGIN 能力）/ HELO / AUTH（PLAIN、LOGIN，可配成功或 535）/
    MAIL FROM / RCPT TO（可配 550）/ DATA（反转 dot-stuffing 并收集原文）/ RSET / NOOP / QUIT。
    """

    def __init__(self, *, auth_ok: bool = True, reject_rcpt: bool = False, greeting_delay: float = 0.0) -> None:
        self.messages: list[bytes] = []
        self.mail_from: list[str] = []
        self.rcpt_to: list[str] = []
        self.commands: list[str] = []
        self.auth_ok = auth_ok
        self.reject_rcpt = reject_rcpt
        self.greeting_delay = greeting_delay
        self._lock = threading.Lock()
        self._stop = threading.Event()
        owner = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                owner._handle(self)

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
            block_on_close = False

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2.0)

    def __enter__(self) -> "_FakeSmtpServer":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _reply(conn: socketserver.StreamRequestHandler, data: bytes) -> None:
        conn.wfile.write(data)
        conn.wfile.flush()

    def _handle(self, conn: socketserver.StreamRequestHandler) -> None:
        # 超时测试用：故意晚打招呼（客户端先超时）
        if self.greeting_delay > 0 and self._stop.wait(self.greeting_delay):
            return
        try:
            self._reply(conn, b"220 fake.local ESMTP ready\r\n")
            mail_from = ""
            rcpt: list[str] = []
            while True:
                raw_line = conn.rfile.readline()
                if not raw_line:
                    return
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                verb = line.split(" ", 1)[0].upper()
                with self._lock:
                    self.commands.append(verb)
                if verb == "EHLO":
                    caps = ["250-fake.local", "250-SIZE 10485760", "250-8BITMIME", "250 AUTH PLAIN LOGIN"]
                    self._reply(conn, ("\r\n".join(caps) + "\r\n").encode("ascii"))
                elif verb == "HELO":
                    self._reply(conn, b"250 fake.local\r\n")
                elif verb == "AUTH":
                    self._handle_auth(conn, line)
                elif verb == "MAIL":
                    # 形如 "MAIL FROM:<a@b> size=123"：只取地址 token
                    mail_from = line.split(":", 1)[1].strip().split(" ")[0] if ":" in line else ""
                    self._reply(conn, b"250 2.1.0 OK\r\n")
                elif verb == "RCPT":
                    if self.reject_rcpt:
                        self._reply(conn, b"550 5.1.1 User unknown\r\n")
                    else:
                        rcpt.append(line.split(":", 1)[1].strip().split(" ")[0] if ":" in line else "")
                        self._reply(conn, b"250 2.1.5 OK\r\n")
                elif verb == "DATA":
                    self._reply(conn, b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    chunks: list[bytes] = []
                    while True:
                        data_line = conn.rfile.readline()
                        if not data_line:
                            return
                        if data_line in (b".\r\n", b".\n", b"."):
                            break
                        if data_line.startswith(b".."):
                            data_line = data_line[1:]  # 反转 dot-stuffing
                        chunks.append(data_line)
                    with self._lock:
                        self.messages.append(b"".join(chunks))
                        self.mail_from.append(mail_from)
                        self.rcpt_to.extend(rcpt)
                    mail_from = ""
                    rcpt = []
                    self._reply(conn, b"250 2.0.0 OK queued\r\n")
                elif verb == "QUIT":
                    self._reply(conn, b"221 2.0.0 Bye\r\n")
                    return
                elif verb == "RSET":
                    mail_from = ""
                    rcpt = []
                    self._reply(conn, b"250 2.0.0 OK\r\n")
                elif verb == "NOOP":
                    self._reply(conn, b"250 2.0.0 OK\r\n")
                else:
                    self._reply(conn, b"502 5.5.2 Command not implemented\r\n")
        except OSError:
            return

    def _handle_auth(self, conn: socketserver.StreamRequestHandler, line: str) -> None:
        parts = line.split()
        mech = parts[1].upper() if len(parts) > 1 else ""
        if mech == "PLAIN":
            if len(parts) < 3:
                self._reply(conn, b"334 \r\n")
                conn.rfile.readline()
        elif mech == "LOGIN":
            if len(parts) < 3:
                self._reply(conn, b"334 VXNlcm5hbWU6\r\n")
                conn.rfile.readline()
            self._reply(conn, b"334 UGFzc3dvcmQ6\r\n")
            conn.rfile.readline()
        else:
            self._reply(conn, b"504 5.5.4 Unrecognized authentication type\r\n")
            return
        if self.auth_ok:
            self._reply(conn, b"235 2.7.0 Authentication successful\r\n")
        else:
            self._reply(conn, b"535 5.7.8 Authentication failed\r\n")


# ================================================================ A. 配置解析

def test_from_env_defaults_and_valid_starttls() -> None:
    cfg = SmtpConfig.from_env(_minimal_env())
    assert cfg.host == "smtp.example.test"
    assert cfg.port == 587
    assert cfg.security == "starttls"
    assert cfg.username == ""
    assert cfg.password == ""
    assert cfg.sender == SENDER
    assert cfg.timeout == 10.0
    assert cfg.reply_to == ""
    assert cfg.is_configured() is True


def test_from_env_reads_all_fields() -> None:
    env = _minimal_env(**{
        "PORTAL_SMTP_PORT": "465",
        "PORTAL_SMTP_SECURITY": "ssl",
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        "PORTAL_SMTP_TIMEOUT_SECONDS": "12.5",
        "PORTAL_SMTP_REPLY_TO": "support@bandi.test",
    })
    cfg = SmtpConfig.from_env(env)
    assert cfg.port == 465
    assert cfg.security == "ssl"
    assert cfg.username == "mailer-user"
    assert cfg.password == PASSWORD_SENTINEL
    assert cfg.timeout == 12.5
    assert cfg.reply_to == "support@bandi.test"
    assert cfg.is_configured() is True


def test_from_env_uses_os_environ_when_env_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("PORTAL_SMTP_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PORTAL_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("PORTAL_SMTP_FROM", SENDER)
    cfg = SmtpConfig.from_env()
    assert cfg.is_configured() is True
    assert cfg.port == 587
    assert configured_from_env() is True


def test_config_is_frozen_and_password_hidden_from_repr() -> None:
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
    }))
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.password = "changed"  # type: ignore[misc]
    assert PASSWORD_SENTINEL not in repr(cfg)
    assert PASSWORD_SENTINEL not in str(cfg)
    password_field = [f for f in dataclasses.fields(SmtpConfig) if f.name == "password"][0]
    assert password_field.repr is False


def test_public_summary_has_only_safe_fields() -> None:
    env = _minimal_env(**{
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        "PORTAL_SMTP_REPLY_TO": "support@bandi.test",
    })
    cfg = SmtpConfig.from_env(env)
    summary = cfg.public_summary()
    assert summary == {
        "configured": True,
        "host_set": True,
        "port": 587,
        "security": "starttls",
        "username_set": True,
        "password_set": True,
        "sender_set": True,
        "reply_to_set": True,
        "timeout": 10.0,
    }
    blob = json.dumps(summary)
    for secret in (PASSWORD_SENTINEL, "mailer-user", "smtp.example.test", SENDER, "support@bandi.test"):
        assert secret not in blob


def test_safe_config_status_matches_public_summary_and_hides_values() -> None:
    env = _minimal_env(**{
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        "PORTAL_SMTP_REPLY_TO": "support@bandi.test",
    })
    status = safe_config_status(env)
    assert status == {**SmtpConfig.from_env(env).public_summary(), "error": ""}
    blob = json.dumps(status)
    for secret in (PASSWORD_SENTINEL, "mailer-user", "smtp.example.test", SENDER, "support@bandi.test"):
        assert secret not in blob


def test_safe_config_status_invalid_values_are_safe() -> None:
    env = {
        "PORTAL_SMTP_HOST": "127.0.0.1",
        "PORTAL_SMTP_PORT": "bad-port",
        "PORTAL_SMTP_SECURITY": "plain",
        "PORTAL_SMTP_FROM": "bad-sender",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
    }
    status = safe_config_status(env)
    assert status["configured"] is False
    assert status["host_set"] is True
    assert status["port"] is None
    assert status["security"] == "plain"
    assert status["password_set"] is True
    assert status["sender_set"] is True
    assert status["error"] == "invalid_config"
    assert PASSWORD_SENTINEL not in json.dumps(status)


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"PORTAL_SMTP_HOST": "smtp.example.test"},
        {"PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "", "PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "   ", "PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "smtp example.test", "PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "smtp.example.test\r\nX: y", "PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "smtp.example.test\r\n", "PORTAL_SMTP_FROM": SENDER},
        {"PORTAL_SMTP_HOST": "smtp.example.test", "PORTAL_SMTP_FROM": ""},
        {"PORTAL_SMTP_HOST": "smtp.example.test", "PORTAL_SMTP_FROM": "   "},
    ],
    ids=[
        "empty-env", "missing-from", "missing-host", "empty-host", "blank-host",
        "host-with-space", "host-crlf", "host-trailing-crlf", "empty-from", "blank-from",
    ],
)
def test_from_env_missing_or_bad_required_fields(env: dict[str, str]) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(env)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("bad_port", ["0", "65536", "abc", "-1", "587.5", "1e3", " 587 x"])
def test_from_env_rejects_bad_port(bad_port: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_PORT": bad_port}))
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("port", ["1", "587", "65535"])
def test_from_env_accepts_port_boundaries(port: str) -> None:
    assert SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_PORT": port})).port == int(port)


@pytest.mark.parametrize("bad_security", ["tls", "none", "STARTTLS", "smtps", "sslv3"])
def test_from_env_rejects_bad_security(bad_security: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_SECURITY": bad_security}))
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize(
    "overrides",
    [
        {"PORTAL_SMTP_USERNAME": "only-user"},
        {"PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL},
        {"PORTAL_SMTP_USERNAME": "only-user", "PORTAL_SMTP_PASSWORD": "   "},
        {"PORTAL_SMTP_USERNAME": "   ", "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL},
    ],
    ids=["user-only", "password-only", "blank-password", "blank-user"],
)
def test_from_env_rejects_unpaired_credentials(overrides: dict[str, str]) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**overrides))
    assert ei.value.code == "invalid_config"
    assert PASSWORD_SENTINEL not in str(ei.value)
    assert PASSWORD_SENTINEL not in repr(ei.value)


def test_from_env_accepts_empty_or_paired_credentials() -> None:
    cfg_none = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_USERNAME": "   ",
        "PORTAL_SMTP_PASSWORD": "   ",
    }))
    assert cfg_none.username == ""
    assert cfg_none.password == ""
    assert cfg_none.is_configured() is True

    cfg_pair = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_USERNAME": "  mailer-user  ",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
    }))
    assert cfg_pair.username == "mailer-user"
    assert cfg_pair.password == PASSWORD_SENTINEL
    assert cfg_pair.is_configured() is True


@pytest.mark.parametrize("bad_timeout", ["0", "-1", "abc", "121", "nan", "inf", "-inf", "120.1", "1e9"])
def test_from_env_rejects_bad_timeout(bad_timeout: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_TIMEOUT_SECONDS": bad_timeout}))
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("timeout", ["0.1", "10", "120"])
def test_from_env_accepts_timeout_boundaries(timeout: str) -> None:
    assert SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_TIMEOUT_SECONDS": timeout})).timeout == float(timeout)


@pytest.mark.parametrize(
    "bad_sender",
    [
        "no-at", "a@", "@b", "a@b@c", "a b@c", "a@b c", "a@b\r\nBcc: x@y", "a@b\n",
        "a@b,c@d", "a@b;c@d", "Name <a@b>", "a@b\"x",
    ],
)
def test_from_env_rejects_bad_from(bad_sender: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_FROM": bad_sender}))
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("bad_reply_to", ["no-at", "a@b@c", "a@b\r\nX: y", "a@b\n", "a@b,c@d", "a b@c"])
def test_from_env_rejects_bad_reply_to(bad_reply_to: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_REPLY_TO": bad_reply_to}))
    assert ei.value.code == "invalid_config"


def test_from_env_accepts_simple_sender_and_reply_to() -> None:
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_FROM": "a@b",
        "PORTAL_SMTP_REPLY_TO": "c@d",
    }))
    assert cfg.sender == "a@b"
    assert cfg.reply_to == "c@d"
    assert cfg.is_configured() is True


def test_invalid_config_error_never_echoes_password_sentinel() -> None:
    env = _minimal_env(**{
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        "PORTAL_SMTP_FROM": "bad-sender",
    })
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(env)
    assert ei.value.code == "invalid_config"
    assert PASSWORD_SENTINEL not in str(ei.value)
    assert PASSWORD_SENTINEL not in repr(ei.value)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_plain_allows_loopback_hosts(host: str) -> None:
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_HOST": host,
        "PORTAL_SMTP_SECURITY": "plain",
    }))
    assert cfg.is_configured() is True


@pytest.mark.parametrize("host", ["smtp.example.test", "192.168.1.10", "10.0.0.1", "example.com"])
def test_plain_rejects_non_loopback_hosts(host: str) -> None:
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(_minimal_env(**{
            "PORTAL_SMTP_HOST": host,
            "PORTAL_SMTP_SECURITY": "plain",
        }))
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("security", ["starttls", "ssl"])
def test_starttls_and_ssl_allow_external_host_config_without_connecting(security: str) -> None:
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_HOST": "smtp.example.test",
        "PORTAL_SMTP_SECURITY": security,
    }))
    assert cfg.security == security
    assert cfg.is_configured() is True


def test_legacy_ready_flag_does_not_make_empty_config_ready() -> None:
    env = {"PORTAL_SMTP_READY": "1"}
    with pytest.raises(MailerError) as ei:
        SmtpConfig.from_env(env)
    assert ei.value.code == "invalid_config"
    assert configured_from_env(env) is False
    status = safe_config_status(env)
    assert status["configured"] is False
    assert status["error"] == "invalid_config"


def test_legacy_ready_flag_is_ignored_for_valid_config() -> None:
    # PORTAL_SMTP_READY=0 不影响合法配置（证明它根本不被读取）
    cfg = SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_READY": "0"}))
    assert cfg.is_configured() is True


def test_configured_from_env_true_and_false() -> None:
    assert configured_from_env(_minimal_env()) is True
    assert configured_from_env({}) is False


def test_manual_config_is_configured_checks() -> None:
    good = SmtpConfig(host="127.0.0.1", port=2525, security="plain", username="", password="",
                      sender=SENDER, timeout=2.0)
    assert good.is_configured() is True
    assert SmtpConfig(host="smtp.example.test", port=2525, security="plain", username="", password="",
                      sender=SENDER, timeout=2.0).is_configured() is False
    assert SmtpConfig(host="127.0.0.1", port=2525, security="plain", username="u", password="",
                      sender=SENDER, timeout=2.0).is_configured() is False
    assert SmtpConfig(host="127.0.0.1", port=2525, security="plain", username="", password="",
                      sender=SENDER, timeout=0.0).is_configured() is False
    assert SmtpConfig(host="", port=2525, security="plain", username="", password="",
                      sender=SENDER, timeout=2.0).is_configured() is False
    assert SmtpConfig(host="127.0.0.1", port=0, security="plain", username="", password="",
                      sender=SENDER, timeout=2.0).is_configured() is False
    assert SmtpConfig(host="127.0.0.1", port=2525, security="bogus", username="", password="",
                      sender=SENDER, timeout=2.0).is_configured() is False


def test_mailer_error_repr_only_shows_code() -> None:
    exc = MailerError("auth_failed", "SMTP 认证失败")
    assert exc.code == "auth_failed"
    assert str(exc) == "SMTP 认证失败"
    assert repr(exc) == "MailerError(code='auth_failed')"


# ================================================================ B. 发送参数校验

def _valid_plain_config() -> SmtpConfig:
    # 指向一个当前无服务的 loopback 临时端口：参数校验类测试在联网前就会抛错；
    # 需要走到连接阶段的边界测试也能稳定得到 connect_failed
    return SmtpConfig.from_env(_plain_env(_unused_port()))


@pytest.mark.parametrize(
    "bad_to",
    [
        "", "no-at", "a@", "@b", "a@b@c", "a@b,c@d", "a@b;c@d", "a b@c", "a@b c",
        "a@b\r\nBcc: x@y", "a@b\n", "Name <a@b>", " a@b", "a@b ", None, 123,
    ],
)
def test_send_rejects_invalid_recipient(bad_to: Any) -> None:
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(_valid_plain_config(), to_email=bad_to, code=OTP_CODE)
    assert ei.value.code == "invalid_recipient"
    assert OTP_CODE not in str(ei.value)
    assert OTP_CODE not in repr(ei.value)


@pytest.mark.parametrize(
    "bad_code",
    [
        "", "12345", "1234567", "12345a", "123 456", "123456\n", " 123456", "123456 ",
        "123456\r\n", "１２３４５６", "12345X", None, 123456,
    ],
)
def test_send_rejects_invalid_code_without_echo(bad_code: Any) -> None:
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(_valid_plain_config(), to_email=RECIPIENT, code=bad_code)
    assert ei.value.code == "invalid_code"
    if isinstance(bad_code, str) and bad_code.strip():
        assert bad_code not in str(ei.value)
        assert bad_code not in repr(ei.value)


@pytest.mark.parametrize("bad_minutes", [0, 25, -1, 10.5, True, "10", None])
def test_send_rejects_invalid_expires_minutes(bad_minutes: Any) -> None:
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(_valid_plain_config(), to_email=RECIPIENT, code=OTP_CODE,
                         expires_minutes=bad_minutes)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("minutes", [1, 10, 24])
def test_send_accepts_expires_minutes_boundaries_in_validation(minutes: int) -> None:
    # 只验证边界能通过参数校验（随后会因临时端口无服务而 connect_failed）
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(_valid_plain_config(), to_email=RECIPIENT, code=OTP_CODE,
                         expires_minutes=minutes)
    assert ei.value.code == "connect_failed"


def test_send_rejects_unconfigured_config() -> None:
    cfg = SmtpConfig(host="smtp.example.test", port=2525, security="plain", username="",
                     password="", sender=SENDER, timeout=2.0)
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert ei.value.code == "invalid_config"


def test_send_rejects_non_config_object() -> None:
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(None, to_email=RECIPIENT, code=OTP_CODE)  # type: ignore[arg-type]
    assert ei.value.code == "invalid_config"


def test_validation_happens_before_network() -> None:
    cfg = SmtpConfig.from_env(_plain_env(_unused_port(), **{"PORTAL_SMTP_TIMEOUT_SECONDS": "0.5"}))
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email="bad", code=OTP_CODE)
    assert ei.value.code == "invalid_recipient"
    with pytest.raises(MailerError) as ei2:
        send_go_live_otp(cfg, to_email=RECIPIENT, code="bad")
    assert ei2.value.code == "invalid_code"


# ================================================================ C. 真实 loopback 协议收发

def test_real_loopback_plain_send_without_auth() -> None:
    with _FakeSmtpServer() as server:
        cfg = SmtpConfig.from_env(_plain_env(server.port))
        result = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE, expires_minutes=15)
        assert result == {"sent": True, "security": "plain"}
        assert OTP_CODE not in repr(result)
        assert len(server.messages) == 1
        raw = server.messages[0]
        assert server.mail_from == [f"<{SENDER}>"]
        assert server.rcpt_to == [f"<{RECIPIENT}>"]
        assert server.commands == ["EHLO", "MAIL", "RCPT", "DATA", "QUIT"]

    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["From"] == SENDER
    assert msg["To"] == RECIPIENT
    assert msg["Subject"] == SUBJECT
    assert msg["Reply-To"] is None
    assert msg.get_content_type() == "text/plain"
    body = msg.get_content()
    assert OTP_CODE in body
    assert "15" in body and "分钟" in body
    assert "转发" in body
    assert OTP_CODE not in str(msg["Subject"])
    decoded = raw.decode("utf-8", errors="replace")
    assert PASSWORD_SENTINEL not in decoded


def test_real_loopback_plain_send_with_auth_and_reply_to() -> None:
    with _FakeSmtpServer(auth_ok=True) as server:
        env = _plain_env(server.port, **{
            "PORTAL_SMTP_USERNAME": "mailer-user",
            "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
            "PORTAL_SMTP_REPLY_TO": "support@bandi.test",
        })
        cfg = SmtpConfig.from_env(env)
        result = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        assert result == {"sent": True, "security": "plain"}
        assert PASSWORD_SENTINEL not in repr(result)
        assert OTP_CODE not in repr(result)
        assert len(server.messages) == 1
        raw = server.messages[0]
        assert server.commands[0] == "EHLO"
        assert "AUTH" in server.commands

    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["Reply-To"] == "support@bandi.test"
    body = msg.get_content()
    assert OTP_CODE in body
    assert "10" in body and "分钟" in body
    decoded = raw.decode("utf-8", errors="replace")
    assert PASSWORD_SENTINEL not in decoded


# ================================================================ D. 错误路径

def test_connect_failed_on_unused_loopback_port() -> None:
    cfg = SmtpConfig.from_env(_plain_env(_unused_port(), **{"PORTAL_SMTP_TIMEOUT_SECONDS": "0.08"}))
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    exc = ei.value
    assert exc.code == "connect_failed"
    assert OTP_CODE not in str(exc) and OTP_CODE not in repr(exc)
    assert PASSWORD_SENTINEL not in str(exc) and PASSWORD_SENTINEL not in repr(exc)


def test_connect_timeout_maps_to_connect_failed() -> None:
    with _FakeSmtpServer(greeting_delay=1.0) as server:
        cfg = SmtpConfig.from_env(_plain_env(server.port, **{"PORTAL_SMTP_TIMEOUT_SECONDS": "0.15"}))
        with pytest.raises(MailerError) as ei:
            send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        assert ei.value.code == "connect_failed"
        assert server.messages == []


def test_auth_failed_535_maps_to_auth_failed_without_leaking() -> None:
    with _FakeSmtpServer(auth_ok=False) as server:
        env = _plain_env(server.port, **{
            "PORTAL_SMTP_USERNAME": "mailer-user",
            "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        })
        cfg = SmtpConfig.from_env(env)
        with pytest.raises(MailerError) as ei:
            send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        exc = ei.value
        assert exc.code == "auth_failed"
        assert server.messages == []
        rendered = "".join(traceback.format_exception(exc))
        for blob in (str(exc), repr(exc), rendered):
            assert PASSWORD_SENTINEL not in blob
            assert OTP_CODE not in blob
        assert exc.__cause__ is None
        assert exc.__suppress_context__ is True


def test_starttls_unsupported_maps_to_tls_failed() -> None:
    with _FakeSmtpServer() as server:
        cfg = SmtpConfig.from_env(_minimal_env(**{
            "PORTAL_SMTP_HOST": "127.0.0.1",
            "PORTAL_SMTP_PORT": str(server.port),
            "PORTAL_SMTP_SECURITY": "starttls",
            "PORTAL_SMTP_TIMEOUT_SECONDS": "2",
        }))
        with pytest.raises(MailerError) as ei:
            send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        exc = ei.value
        assert exc.code == "tls_failed"
        assert server.messages == []
        rendered = "".join(traceback.format_exception(exc))
        assert OTP_CODE not in rendered


def test_ssl_handshake_failure_maps_to_tls_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    class _BoomSSL:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise ssl.SSLError("handshake failed (test)")

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", _BoomSSL)
    cfg = SmtpConfig.from_env(_minimal_env(**{"PORTAL_SMTP_SECURITY": "ssl"}))
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert ei.value.code == "tls_failed"
    assert OTP_CODE not in str(ei.value)


def test_ssl_uses_default_context_and_expected_constructor_args(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _FakeSSL:
        def __init__(self, host: str, port: int, timeout: float | None = None,
                     context: ssl.SSLContext | None = None) -> None:
            captured.update(host=host, port=port, timeout=timeout, context=context, ehlo=0)

        def ehlo(self) -> None:
            captured["ehlo"] += 1

        def login(self, user: str, password: str) -> None:
            captured["login"] = True

        def send_message(self, msg: Any) -> None:
            captured["sent"] = True
            captured["msg"] = msg

        def quit(self) -> None:
            captured["quit"] = True

        def close(self) -> None:
            captured["close"] = True

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", _FakeSSL)
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_SECURITY": "ssl",
        "PORTAL_SMTP_PORT": "465",
        "PORTAL_SMTP_TIMEOUT_SECONDS": "7",
    }))
    result = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert result == {"sent": True, "security": "ssl"}
    assert captured["host"] == "smtp.example.test"
    assert captured["port"] == 465
    assert captured["timeout"] == 7.0
    assert isinstance(captured["context"], ssl.SSLContext)
    assert captured["ehlo"] == 1
    assert captured["sent"] is True
    assert captured["quit"] is True
    assert "close" not in captured


def test_starttls_sequence_ehlo_starttls_ehlo_login_send_quit(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    contexts: list[Any] = []

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            events.append("connect")

        def ehlo(self) -> None:
            events.append("ehlo")

        def starttls(self, *, context: ssl.SSLContext | None = None) -> None:
            events.append("starttls")
            contexts.append(context)

        def login(self, user: str, password: str) -> None:
            events.append("login")

        def send_message(self, msg: Any) -> None:
            events.append("send_message")

        def quit(self) -> None:
            events.append("quit")

        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    cfg = SmtpConfig.from_env(_minimal_env(**{
        "PORTAL_SMTP_SECURITY": "starttls",
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
    }))
    result = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert result == {"sent": True, "security": "starttls"}
    assert events == ["connect", "ehlo", "starttls", "ehlo", "login", "send_message", "quit"]
    assert len(contexts) == 1
    assert isinstance(contexts[0], ssl.SSLContext)


def test_send_failed_on_rcpt_rejected_without_leaking() -> None:
    with _FakeSmtpServer(reject_rcpt=True) as server:
        env = _plain_env(server.port, **{
            "PORTAL_SMTP_USERNAME": "mailer-user",
            "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
        })
        cfg = SmtpConfig.from_env(env)
        with pytest.raises(MailerError) as ei:
            send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        exc = ei.value
        assert exc.code == "send_failed"
        assert server.messages == []
        rendered = "".join(traceback.format_exception(exc))
        for blob in (str(exc), repr(exc), rendered):
            assert PASSWORD_SENTINEL not in blob
            assert OTP_CODE not in blob


def test_send_failed_when_data_rejected_without_leaking(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSMTP:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def ehlo(self) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            pass

        def send_message(self, msg: Any) -> None:
            raise mailer.smtplib.SMTPDataError(451, b"temporary failure (test)")

        def quit(self) -> None:
            raise AssertionError("发送失败时不应调用 quit")

        def close(self) -> None:
            pass

    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    cfg = SmtpConfig.from_env(_plain_env(2525, **{
        "PORTAL_SMTP_USERNAME": "mailer-user",
        "PORTAL_SMTP_PASSWORD": PASSWORD_SENTINEL,
    }))
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    exc = ei.value
    assert exc.code == "send_failed"
    rendered = "".join(traceback.format_exception(exc))
    for blob in (str(exc), repr(exc), rendered):
        assert PASSWORD_SENTINEL not in blob
        assert OTP_CODE not in blob


def test_close_failure_does_not_mask_original_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSMTP:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def ehlo(self) -> None:
            pass

        def send_message(self, msg: Any) -> None:
            raise mailer.smtplib.SMTPServerDisconnected("gone (test)")

        def quit(self) -> None:
            raise AssertionError("发送失败时不应调用 quit")

        def close(self) -> None:
            raise OSError("close boom (test)")

    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    cfg = SmtpConfig.from_env(_plain_env(2525))
    with pytest.raises(MailerError) as ei:
        send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert ei.value.code == "send_failed"


def test_quit_failure_does_not_fail_successful_send(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class _FakeSMTP:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def ehlo(self) -> None:
            pass

        def send_message(self, msg: Any) -> None:
            events.append("send_message")

        def quit(self) -> None:
            events.append("quit")
            raise mailer.smtplib.SMTPServerDisconnected("bye (test)")

        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    cfg = SmtpConfig.from_env(_plain_env(2525))
    result = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
    assert result == {"sent": True, "security": "plain"}
    assert events == ["send_message", "quit", "close"]


# ================================================================ E. 静态与导出

def _mailer_source() -> str:
    return (REPO_ROOT / "v2" / "portal" / "mailer.py").read_text(encoding="utf-8")


def test_mailer_is_pure_stdlib_without_print_logging_or_legacy_flag() -> None:
    src = _mailer_source()
    tree = ast.parse(src)
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported_roots.add(node.module.split(".")[0])
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    assert imported_roots <= allowed, imported_roots - allowed
    assert "logging" not in imported_roots
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "print"
    assert "PORTAL_SMTP_READY" not in src
    assert PASSWORD_SENTINEL not in src


def test_mailer_exports_required_api_and_constants() -> None:
    for name in ("SmtpConfig", "MailerError", "send_go_live_otp", "safe_config_status"):
        assert name in mailer.__all__
        assert hasattr(mailer, name)
    assert tuple(mailer.SMTP_SECURITY_MODES) == ("starttls", "ssl", "plain")
    assert set(mailer.LOOPBACK_HOSTS) == {"127.0.0.1", "localhost", "::1"}
    assert set(MAILER_ERROR_CODES) >= {
        "invalid_config", "invalid_recipient", "invalid_code",
        "connect_failed", "tls_failed", "auth_failed", "send_failed",
    }


def test_real_smtp_avoids_socket_getfqdn_hang_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归锁：真实 smtplib.SMTP 必须显式传 local_hostname，严禁触发 macOS Bonjour socket.getfqdn() 60s 阻塞。"""
    monkeypatch.setattr(socket, "getfqdn", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("getfqdn must not be called")))
    with _FakeSmtpServer() as server:
        cfg = SmtpConfig.from_env(_plain_env(server.port))
        res = send_go_live_otp(cfg, to_email=RECIPIENT, code=OTP_CODE)
        assert res == {"sent": True, "security": "plain"}
        assert len(server.messages) == 1

