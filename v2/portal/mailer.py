"""Client Portal 真实 SMTP 发信适配器（TASK-106；独立模块，尚未接入 Portal 路由）。

使用说明：
    from v2.portal.mailer import MailerError, SmtpConfig, safe_config_status, send_go_live_otp

    config = SmtpConfig.from_env()   # 读 PORTAL_SMTP_* 环境变量；缺必填/非法 → MailerError("invalid_config")
    result = send_go_live_otp(config, to_email="client@example.com", code="123456", expires_minutes=10)
    result  # {"sent": True, "security": "starttls"}；不含 code / 密码 / 邮件正文 / 原始服务器响应

    safe_config_status()             # 安全诊断：只返回布尔/非敏感字段，可用于未来就绪判定

安全语义：
    - 配置缺失或不合法一律 fail-closed（MailerError("invalid_config")）；不读取任何旧就绪开关。
    - security=plain 只允许 loopback 主机（127.0.0.1 / localhost / ::1），禁止明文外发。
    - 所有错误归一为 MailerError（code ∈ MAILER_ERROR_CODES）；异常消息、repr、异常链、返回值
      都不含 OTP code、SMTP 密码、完整邮件正文或原始服务器响应。
    - 不调用 print / logging，不落盘；只使用标准库 smtplib / ssl / email。

环境变量（只写含义）：
    PORTAL_SMTP_HOST              必填；SMTP 主机（不得含空白 / CR / LF）
    PORTAL_SMTP_PORT              默认 587；整数 1..65535
    PORTAL_SMTP_SECURITY          默认 starttls；仅 starttls | ssl | plain（大小写敏感）
    PORTAL_SMTP_USERNAME          可选；与 PASSWORD 必须同时非空或同时为空（strip 后判空）
    PORTAL_SMTP_PASSWORD          可选；仅空白视为空；非空时原样保留（不 strip）
    PORTAL_SMTP_FROM              必填；简单地址 x@y（不含 CR/LF/空白/逗号/分号/尖括号/引号）
    PORTAL_SMTP_TIMEOUT_SECONDS   默认 10；数值 0 < timeout <= 120
    PORTAL_SMTP_REPLY_TO          可选；非空时须为简单地址 x@y

边界：本模块是独立适配器，**未**接入 Portal `_route_otp` / `smtp_ready`；Portal 仍保持原行为。
"""

from __future__ import annotations

import math
import os
import re
import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any

#: 允许的传输安全模式（大小写敏感）
SMTP_SECURITY_MODES: tuple[str, ...] = ("starttls", "ssl", "plain")
#: security=plain 时允许的 loopback 主机白名单
LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
#: MailerError 的稳定错误码集合
MAILER_ERROR_CODES: tuple[str, ...] = (
    "invalid_config",
    "invalid_recipient",
    "invalid_code",
    "connect_failed",
    "tls_failed",
    "auth_failed",
    "send_failed",
)
DEFAULT_PORT = 587
DEFAULT_SECURITY = "starttls"
DEFAULT_TIMEOUT = 10.0
MAX_TIMEOUT_SECONDS = 120.0
OTP_EXPIRES_MIN = 1
OTP_EXPIRES_MAX = 24
MAX_ADDRESS_LENGTH = 254
MAX_HOST_LENGTH = 253
#: 邮件主题：不包含验证码
SUBJECT = "【Bandi】Go-Live 验证码"
#: 显式 EHLO 主机名：规避 macOS Bonjour/mDNS 下 socket.getfqdn() 阻塞 60s，并避免外泄宿主机内部主机名
SMTP_LOCAL_HOSTNAME = "localhost"
_ORIG_SMTP = smtplib.SMTP
_ORIG_SMTP_SSL = smtplib.SMTP_SSL

# 简单地址：单个 @，本地部分与域名部分不含空白/CR/LF/逗号/分号/尖括号/引号/反斜杠
_ADDRESS_RE = re.compile(r"[^@\s,;<>\"'\\]+@[^@\s,;<>\"'\\]+")
# OTP 验证码：与 Portal OTP 内核一致，6 位 ASCII 数字（拒绝空白/换行/非 6 位）
_CODE_RE = re.compile(r"[0-9]{6}")
_PORT_RE = re.compile(r"[0-9]+")


class MailerError(Exception):
    """SMTP 适配器统一错误：只携带稳定 code 与安全消息，绝不回显 OTP/密码/邮件正文。

    错误码：invalid_config / invalid_recipient / invalid_code / connect_failed /
    tls_failed / auth_failed / send_failed。
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message) if message else self.code
        super().__init__(self.message)

    def __repr__(self) -> str:
        # 只暴露 code：即使消息被误拼进日志，也不会带出多余内容
        return f"MailerError(code={self.code!r})"


def _env_str(env: Mapping[str, str], key: str) -> str:
    """读取环境变量文本；非 str / 缺失一律按空串处理（不打印值）。"""
    value = env.get(key, "")
    return value if isinstance(value, str) else ""


def _has_linebreak(value: str) -> bool:
    """原始值是否含 CR/LF（配置里出现换行一律拒绝，不靠 strip 掩盖）。"""
    return "\r" in value or "\n" in value


def _valid_host(value: Any) -> bool:
    """主机名基本校验：非空、长度合理、不含空白/控制字符（含 CR/LF）。"""
    if not isinstance(value, str) or not value or len(value) > MAX_HOST_LENGTH:
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_loopback_host(host: str) -> bool:
    """是否白名单内的 loopback 主机（127.0.0.1 / localhost / ::1）。"""
    return isinstance(host, str) and host.strip().lower() in LOOPBACK_HOSTS


def _is_simple_address(value: Any) -> bool:
    """简单地址校验（不引入 email_validator）：单地址 x@y，不含 CR/LF/空白/逗号/分号/尖括号/引号。"""
    if not isinstance(value, str) or not value or len(value) > MAX_ADDRESS_LENGTH:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    return _ADDRESS_RE.fullmatch(value) is not None


def _parse_port(raw: str) -> int:
    """PORTAL_SMTP_PORT：缺省 587；必须是 1..65535 的十进制整数。"""
    value = raw.strip()
    if value == "":
        return DEFAULT_PORT
    if _PORT_RE.fullmatch(value) is None:
        raise MailerError("invalid_config", "PORTAL_SMTP_PORT 必须是 1..65535 的整数")
    port = int(value)
    if not (1 <= port <= 65535):
        raise MailerError("invalid_config", "PORTAL_SMTP_PORT 必须是 1..65535 的整数")
    return port


def _parse_security(raw: str) -> str:
    """PORTAL_SMTP_SECURITY：缺省 starttls；仅允许 starttls | ssl | plain。"""
    value = raw.strip()
    if value == "":
        return DEFAULT_SECURITY
    if value not in SMTP_SECURITY_MODES:
        raise MailerError("invalid_config", "PORTAL_SMTP_SECURITY 只能是 starttls、ssl 或 plain")
    return value


def _parse_timeout(raw: str) -> float:
    """PORTAL_SMTP_TIMEOUT_SECONDS：缺省 10；数值 0 < timeout <= 120。"""
    value = raw.strip()
    if value == "":
        return DEFAULT_TIMEOUT
    try:
        timeout = float(value)
    except ValueError:
        raise MailerError(
            "invalid_config", "PORTAL_SMTP_TIMEOUT_SECONDS 必须是 0<timeout<=120 的数值"
        ) from None
    if not math.isfinite(timeout) or not (0 < timeout <= MAX_TIMEOUT_SECONDS):
        raise MailerError(
            "invalid_config", "PORTAL_SMTP_TIMEOUT_SECONDS 必须是 0<timeout<=120 的数值"
        )
    return timeout


@dataclass(frozen=True)
class SmtpConfig:
    """SMTP 连接配置（frozen）；password 不进 repr。"""

    host: str
    port: int
    security: str
    username: str
    password: str = field(repr=False)
    sender: str
    timeout: float
    reply_to: str = ""

    def is_configured(self) -> bool:
        """配置是否完整且合法（plain 额外要求 loopback 主机）。"""
        host = self.host if isinstance(self.host, str) else ""
        sender = self.sender if isinstance(self.sender, str) else ""
        reply_to = self.reply_to if isinstance(self.reply_to, str) else ""
        username = self.username if isinstance(self.username, str) else ""
        password = self.password if isinstance(self.password, str) else ""
        timeout = self.timeout
        timeout_ok = (
            isinstance(timeout, (int, float))
            and not isinstance(timeout, bool)
            and math.isfinite(float(timeout))
            and 0 < float(timeout) <= MAX_TIMEOUT_SECONDS
        )
        return (
            _valid_host(host)
            and isinstance(self.port, int)
            and not isinstance(self.port, bool)
            and 1 <= self.port <= 65535
            and self.security in SMTP_SECURITY_MODES
            and _is_simple_address(sender)
            and timeout_ok
            and bool(username.strip()) == bool(password.strip())
            and (not reply_to or _is_simple_address(reply_to))
            and (self.security != "plain" or _is_loopback_host(host))
        )

    def public_summary(self) -> dict[str, Any]:
        """安全摘要：只含布尔/非敏感值，绝不返回 password / 地址原文 / 完整 env。"""
        return {
            "configured": self.is_configured(),
            "host_set": bool(self.host),
            "port": self.port,
            "security": self.security,
            "username_set": bool(self.username.strip()),
            "password_set": bool(self.password.strip()),
            "sender_set": bool(self.sender),
            "reply_to_set": bool(self.reply_to),
            "timeout": self.timeout,
        }

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "SmtpConfig":
        """从环境变量解析配置；缺失必填或任何非法值 → MailerError("invalid_config")。"""
        source = os.environ if env is None else env
        host_raw = _env_str(source, "PORTAL_SMTP_HOST")
        host = host_raw.strip()
        # 原始值含 CR/LF 直接拒（不靠 strip 把换行掩盖成合法值）
        if _has_linebreak(host_raw) or not _valid_host(host):
            raise MailerError("invalid_config", "PORTAL_SMTP_HOST 缺失或非法")
        port = _parse_port(_env_str(source, "PORTAL_SMTP_PORT"))
        security = _parse_security(_env_str(source, "PORTAL_SMTP_SECURITY"))
        username_raw = _env_str(source, "PORTAL_SMTP_USERNAME")
        password_raw = _env_str(source, "PORTAL_SMTP_PASSWORD")
        username = username_raw.strip()
        # 密码：仅空白视为空；非空时原样保留（不 strip，避免悄悄改动密码）
        password = password_raw if password_raw.strip() else ""
        if bool(username) != bool(password):
            raise MailerError(
                "invalid_config",
                "PORTAL_SMTP_USERNAME 与 PORTAL_SMTP_PASSWORD 必须同时设置或同时留空",
            )
        sender_raw = _env_str(source, "PORTAL_SMTP_FROM")
        sender = sender_raw.strip()
        if _has_linebreak(sender_raw) or not _is_simple_address(sender):
            raise MailerError("invalid_config", "PORTAL_SMTP_FROM 缺失或非法")
        timeout = _parse_timeout(_env_str(source, "PORTAL_SMTP_TIMEOUT_SECONDS"))
        reply_to_raw = _env_str(source, "PORTAL_SMTP_REPLY_TO")
        reply_to = reply_to_raw.strip()
        if _has_linebreak(reply_to_raw) or (reply_to and not _is_simple_address(reply_to)):
            raise MailerError("invalid_config", "PORTAL_SMTP_REPLY_TO 非法")
        if security == "plain" and not _is_loopback_host(host):
            raise MailerError("invalid_config", "security=plain 仅允许 loopback 主机")
        return cls(
            host=host,
            port=port,
            security=security,
            username=username,
            password=password,
            sender=sender,
            timeout=timeout,
            reply_to=reply_to,
        )


def configured_from_env(env: Mapping[str, str] | None = None) -> bool:
    """安全诊断：当前环境配置是否合法可用（不抛异常，不泄露任何值）。"""
    try:
        return SmtpConfig.from_env(env).is_configured()
    except MailerError:
        return False


def safe_config_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """安全配置状态（供未来诊断/就绪判定）：只含布尔与端口/模式/超时等非敏感值。

    返回键：configured / host_set / port / security / username_set / password_set /
    sender_set / reply_to_set / timeout / error（error 为 "" 或 MailerError.code）。
    绝不返回 password、用户名/发件人/收件人原文或完整 env。
    """
    source = os.environ if env is None else env
    host = _env_str(source, "PORTAL_SMTP_HOST").strip()
    username = _env_str(source, "PORTAL_SMTP_USERNAME").strip()
    password = _env_str(source, "PORTAL_SMTP_PASSWORD")
    sender = _env_str(source, "PORTAL_SMTP_FROM").strip()
    reply_to = _env_str(source, "PORTAL_SMTP_REPLY_TO").strip()
    status: dict[str, Any] = {
        "configured": False,
        "host_set": bool(host),
        "port": None,
        "security": "",
        "username_set": bool(username),
        "password_set": bool(password.strip()),
        "sender_set": bool(sender),
        "reply_to_set": bool(reply_to),
        "timeout": None,
        "error": "",
    }
    # 非敏感字段尽力解析；非法时保持 None / ""，不抛异常、不回显原值
    try:
        status["port"] = _parse_port(_env_str(source, "PORTAL_SMTP_PORT"))
    except MailerError:
        status["port"] = None
    try:
        status["security"] = _parse_security(_env_str(source, "PORTAL_SMTP_SECURITY"))
    except MailerError:
        status["security"] = ""
    try:
        status["timeout"] = _parse_timeout(_env_str(source, "PORTAL_SMTP_TIMEOUT_SECONDS"))
    except MailerError:
        status["timeout"] = None
    try:
        cfg = SmtpConfig.from_env(source)
    except MailerError as exc:
        status["error"] = exc.code
        return status
    status["configured"] = cfg.is_configured()
    if not status["configured"]:
        status["error"] = "invalid_config"
    return status


def _build_message(config: SmtpConfig, *, to_email: str, code: str, expires_minutes: int) -> EmailMessage:
    """构造 Go-Live OTP 纯文本邮件；主题不含验证码，正文含验证码/有效期/勿转发提示。"""
    msg = EmailMessage()
    msg["From"] = config.sender
    msg["To"] = to_email
    if config.reply_to:
        msg["Reply-To"] = config.reply_to
    msg["Subject"] = SUBJECT
    body = (
        "您好，\n\n"
        f"您的 Go-Live 验证码是：{code}\n"
        f"有效期：{expires_minutes} 分钟，请在有效期内使用。\n\n"
        "安全提示：请勿将此验证码转发给任何人；如非本人操作，请忽略本邮件。\n"
    )
    msg.set_content(body, subtype="plain", charset="utf-8")
    return msg


def _safe_close(smtp: smtplib.SMTP | None) -> None:
    """安全关闭连接：关闭失败不得掩盖原始错误。"""
    if smtp is None:
        return
    try:
        smtp.close()
    except Exception:  # noqa: BLE001 - 清理阶段吞掉一切，避免掩盖原始异常
        pass


def _open_connection(config: SmtpConfig) -> smtplib.SMTP:
    """按 security 模式建立连接并完成必要的握手；失败归一为 MailerError。

    - ssl：SMTP_SSL(host, port, timeout, context=create_default_context()) → ehlo()
    - starttls：SMTP → ehlo() → starttls(context=create_default_context()) → ehlo()
    - plain：SMTP → ehlo()（仅 loopback，由 config 保证；此处再兜底一次）
    """
    if config.security == "ssl":
        context = ssl.create_default_context()
        try:
            if smtplib.SMTP_SSL is _ORIG_SMTP_SSL:
                smtp = smtplib.SMTP_SSL(
                    config.host,
                    config.port,
                    local_hostname=SMTP_LOCAL_HOSTNAME,
                    timeout=config.timeout,
                    context=context,
                )
            else:
                smtp = smtplib.SMTP_SSL(config.host, config.port, timeout=config.timeout, context=context)
        except (ssl.SSLError, ssl.CertificateError):
            raise MailerError("tls_failed", "SMTP SSL/TLS 握手或证书校验失败") from None
        except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError, OSError):
            raise MailerError("connect_failed", "无法连接 SMTP 服务") from None
        except smtplib.SMTPException:
            raise MailerError("connect_failed", "无法连接 SMTP 服务") from None
        try:
            smtp.ehlo()
        except (smtplib.SMTPException, TimeoutError, OSError):
            _safe_close(smtp)
            raise MailerError("connect_failed", "SMTP 握手失败") from None
        return smtp

    if config.security == "plain" and not _is_loopback_host(config.host):
        raise MailerError("invalid_config", "security=plain 仅允许 loopback 主机")

    try:
        if smtplib.SMTP is _ORIG_SMTP:
            smtp = smtplib.SMTP(
                config.host,
                config.port,
                local_hostname=SMTP_LOCAL_HOSTNAME,
                timeout=config.timeout,
            )
        else:
            smtp = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError, OSError):
        raise MailerError("connect_failed", "无法连接 SMTP 服务") from None
    except smtplib.SMTPException:
        raise MailerError("connect_failed", "无法连接 SMTP 服务") from None

    try:
        smtp.ehlo()
    except (smtplib.SMTPException, TimeoutError, OSError):
        _safe_close(smtp)
        raise MailerError("connect_failed", "SMTP 握手失败") from None

    if config.security == "starttls":
        context = ssl.create_default_context()
        try:
            smtp.starttls(context=context)
        except (ssl.SSLError, ssl.CertificateError, smtplib.SMTPException, TimeoutError, OSError):
            _safe_close(smtp)
            raise MailerError("tls_failed", "SMTP STARTTLS 失败") from None
        try:
            smtp.ehlo()
        except (smtplib.SMTPException, TimeoutError, OSError):
            _safe_close(smtp)
            raise MailerError("tls_failed", "STARTTLS 后 SMTP 握手失败") from None
    return smtp


def send_go_live_otp(
    config: SmtpConfig,
    *,
    to_email: str,
    code: str,
    expires_minutes: int = 10,
) -> dict[str, Any]:
    """发送 Go-Live OTP 邮件；成功返回 {"sent": True, "security": config.security}。

    校验顺序：config → to_email → code → expires_minutes（全部在联网之前）。
    任何失败抛 MailerError（安全消息，不含 code / password / 邮件正文 / 服务器响应）。
    """
    if not isinstance(config, SmtpConfig) or not config.is_configured():
        raise MailerError("invalid_config", "SMTP 配置缺失或无效")
    if not _is_simple_address(to_email):
        raise MailerError("invalid_recipient", "收件人地址非法")
    if not isinstance(code, str) or _CODE_RE.fullmatch(code) is None:
        raise MailerError("invalid_code", "验证码格式非法")
    if (
        isinstance(expires_minutes, bool)
        or not isinstance(expires_minutes, int)
        or not (OTP_EXPIRES_MIN <= expires_minutes <= OTP_EXPIRES_MAX)
    ):
        raise MailerError("invalid_config", "expires_minutes 必须是 1..24 的整数")

    msg = _build_message(config, to_email=to_email, code=code, expires_minutes=expires_minutes)

    smtp: smtplib.SMTP | None = None
    try:
        smtp = _open_connection(config)
        if config.username.strip():
            try:
                smtp.login(config.username.strip(), config.password)
            except smtplib.SMTPAuthenticationError:
                raise MailerError("auth_failed", "SMTP 认证失败") from None
            except (smtplib.SMTPException, TimeoutError, OSError):
                raise MailerError("auth_failed", "SMTP 认证失败") from None
        try:
            smtp.send_message(msg)
        except (smtplib.SMTPException, TimeoutError, OSError):
            raise MailerError("send_failed", "邮件发送失败") from None
    except MailerError:
        _safe_close(smtp)
        raise
    else:
        # 邮件已被服务器接收：quit 失败不影响发送结果，只做安全关闭
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001 - quit 异常不得掩盖已成功的发送
            _safe_close(smtp)
    return {"sent": True, "security": config.security}


__all__ = [
    "SMTP_SECURITY_MODES",
    "LOOPBACK_HOSTS",
    "MAILER_ERROR_CODES",
    "DEFAULT_PORT",
    "DEFAULT_SECURITY",
    "DEFAULT_TIMEOUT",
    "MAX_TIMEOUT_SECONDS",
    "OTP_EXPIRES_MIN",
    "OTP_EXPIRES_MAX",
    "SUBJECT",
    "SmtpConfig",
    "MailerError",
    "send_go_live_otp",
    "safe_config_status",
    "configured_from_env",
]
