"""Client Portal ClamAV 守护进程 TCP `zINSTREAM` 直连适配器（v1.3.0 · D-045）。

为什么单独建模块：
- `v2/portal/scanner.py` 保持零网络依赖的纯子进程 CLI 卫生边界（供 `clamscan` / `clamdscan --fdpass`）；
- 本模块使用纯标准库 `socket` + `struct` + `ipaddress` 实现标准 ClamAV `zINSTREAM` / `zPING` 协议，
  省去每次上传的进程 fork 与 300MB 病毒库冷启动加载，支持容器间私网常驻 `clamd:3310` 服务。

安全红线（fail-closed）：
1. 默认仅允许回环地址（`127.0.0.1` / `::1` / `localhost`）；
2. 仅当显式设置 `PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET=1` 时放行 RFC1918 私网 IP；
3. 永远硬拒绝公网 IP、云元数据段 `169.254.0.0/16`、IPv4-mapped IPv6 元数据地址与非法端口；
4. 任何连接失败、超时、截断响应、超长响应或协议错误均抛出 `ScannerError`（不回显扫描内容或服务端响应原文）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import ipaddress
import math
import os
from pathlib import Path
import socket
import struct
from typing import Any

from .scanner import MAX_TIMEOUT_SECONDS, ScannerError

CLAMD_ADDR_ENV = "PORTAL_SCANNER_CLAMD_ADDR"
CLAMD_ALLOW_PRIVATE_ENV = "PORTAL_SCANNER_CLAMD_ALLOW_PRIVATE_NET"
CLAMD_TIMEOUT_ENV = "PORTAL_SCANNER_CLAMD_TIMEOUT_SECONDS"
DEFAULT_CLAMD_TIMEOUT_SECONDS = 15.0
DEFAULT_CLAMD_MAX_FILE_BYTES = 25 * 1024 * 1024
_INSTREAM_CHUNK_BYTES = 64 * 1024
_MAX_RESPONSE_BYTES = 4096
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _is_safe_clamd_host(host: str, *, allow_private_net: bool) -> bool:
    clean = str(host or "").strip().lower()
    if not clean or any(ch in clean for ch in ("\r", "\n", "\x00", "/", "\\", "@")):
        return False
    if clean == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        # 不允许未解析的任意公网域名，除非显式允许私网且为受控内网单段/cluster.local 主机名
        if allow_private_net and (
            clean.endswith(".svc")
            or clean.endswith(".svc.cluster.local")
            or clean.endswith(".internal")
            or clean == "clamd"
            or clean == "bandi-clamd"
        ):
            return True
        return False

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    # 永远拒绝未指定、多播、链路本地 / 云元数据 169.254.0.0/16
    if addr.is_unspecified or addr.is_multicast or addr.is_link_local or addr.is_reserved:
        return False
    if addr.is_loopback:
        return True
    if allow_private_net and addr.is_private:
        return True
    return False


def _parse_addr(raw: str) -> tuple[str, int]:
    text = str(raw or "").strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 缺失或非法")
    if text.startswith("["):
        end = text.find("]")
        if end < 0 or end + 2 > len(text) or text[end + 1] != ":":
            raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR IPv6 格式必须为 [host]:port")
        host = text[1:end]
        port_raw = text[end + 2 :]
    else:
        if ":" not in text:
            raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 必须包含 host:port")
        host, port_raw = text.rsplit(":", 1)
    try:
        port = int(port_raw)
    except ValueError:
        raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 端口非法") from None
    if not (1 <= port <= 65535):
        raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 端口越界")
    return host.strip(), port


@dataclass(frozen=True)
class ClamdConfig:
    """ClamAV 守护进程 TCP 直连配置。"""

    host: str
    port: int
    timeout_seconds: float = DEFAULT_CLAMD_TIMEOUT_SECONDS
    allow_private_net: bool = False
    max_file_bytes: int = DEFAULT_CLAMD_MAX_FILE_BYTES

    def is_configured(self) -> bool:
        if not isinstance(self.host, str) or not isinstance(self.port, int) or isinstance(self.port, bool):
            return False
        if not (1 <= self.port <= 65535):
            return False
        if not _is_safe_clamd_host(self.host, allow_private_net=bool(self.allow_private_net)):
            return False
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, (int, float)):
            return False
        t = float(self.timeout_seconds)
        if not math.isfinite(t) or not (0 < t <= MAX_TIMEOUT_SECONDS):
            return False
        if isinstance(self.max_file_bytes, bool) or not isinstance(self.max_file_bytes, int):
            return False
        return self.max_file_bytes > 0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ClamdConfig":
        source = os.environ if env is None else env
        raw_addr = source.get(CLAMD_ADDR_ENV, "")
        if not isinstance(raw_addr, str) or not raw_addr.strip():
            raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 未配置")
        host, port = _parse_addr(raw_addr)
        allow_priv = str(source.get(CLAMD_ALLOW_PRIVATE_ENV, "") or "").strip().lower() in _TRUTHY
        if not _is_safe_clamd_host(host, allow_private_net=allow_priv):
            raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_ADDR 目标不在允许的回环或私网白名单内")

        raw_timeout = str(source.get(CLAMD_TIMEOUT_ENV, "") or "").strip()
        if raw_timeout == "":
            timeout_s = DEFAULT_CLAMD_TIMEOUT_SECONDS
        else:
            try:
                timeout_s = float(raw_timeout)
            except ValueError:
                raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_TIMEOUT_SECONDS 非法") from None
            if not math.isfinite(timeout_s) or not (0 < timeout_s <= MAX_TIMEOUT_SECONDS):
                raise ScannerError("invalid_config", "PORTAL_SCANNER_CLAMD_TIMEOUT_SECONDS 越界")

        return cls(
            host=host,
            port=port,
            timeout_seconds=timeout_s,
            allow_private_net=allow_priv,
        )


def _recv_until_nul(sock: socket.socket) -> bytes:
    buf = bytearray()
    while len(buf) < _MAX_RESPONSE_BYTES:
        chunk = sock.recv(min(1024, _MAX_RESPONSE_BYTES - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        if b"\x00" in chunk or b"\n" in chunk:
            break
    if len(buf) >= _MAX_RESPONSE_BYTES and b"\x00" not in buf and b"\n" not in buf:
        raise ScannerError("output_limit", "clamd 响应超过安全上限")
    return bytes(buf)


def ping_clamd(config: ClamdConfig) -> bool:
    """只读探活 clamd（发送 zPING\\0，期望严格回包 PONG\\0）。"""
    if not isinstance(config, ClamdConfig) or not config.is_configured():
        return False
    try:
        with socket.create_connection((config.host, config.port), timeout=config.timeout_seconds) as sock:
            sock.settimeout(config.timeout_seconds)
            sock.sendall(b"zPING\x00")
            raw = _recv_until_nul(sock)
        text = raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        return text == "PONG"
    except Exception:  # noqa: BLE001 - 探活异常一律视为不可达
        return False


def run_clamd_instream_scan(config: ClamdConfig, file_path: Any) -> str:
    """通过 ClamAV `zINSTREAM` 二进制流协议扫描文件：OK → "clean"，FOUND → "rejected"，其余 fail-closed。"""
    if not isinstance(config, ClamdConfig) or not config.is_configured():
        raise ScannerError("invalid_config", "clamd 扫描器配置无效")
    if isinstance(file_path, os.PathLike):
        raw_path = os.fspath(file_path)
    elif isinstance(file_path, str):
        raw_path = file_path
    else:
        raise ScannerError("invalid_path", "待扫描路径非法")
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise ScannerError("invalid_path", "待扫描路径非法")

    target = Path(raw_path)
    try:
        if not target.exists() or not target.is_file():
            raise ScannerError("invalid_path", "待扫描路径不存在或不是文件")
        size = target.stat().st_size
    except ScannerError:
        raise
    except OSError:
        raise ScannerError("invalid_path", "待扫描路径不可读") from None
    if size > config.max_file_bytes:
        raise ScannerError("scan_failed", "待扫描文件超过 clamd 流扫描上限")

    try:
        with socket.create_connection((config.host, config.port), timeout=config.timeout_seconds) as sock:
            sock.settimeout(config.timeout_seconds)
            sock.sendall(b"zINSTREAM\x00")
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(_INSTREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    sock.sendall(struct.pack("!I", len(chunk)) + chunk)
            sock.sendall(b"\x00\x00\x00\x00")
            raw_resp = _recv_until_nul(sock)
    except ScannerError:
        raise
    except socket.timeout:
        raise ScannerError("timeout", "clamd 守护进程扫描超时") from None
    except OSError:
        raise ScannerError("scan_failed", "无法连接 clamd 守护进程或通信中断") from None

    reply = raw_resp.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
    if reply == "stream: OK":
        return "clean"
    if reply.startswith("stream:") and reply.endswith("FOUND"):
        return "rejected"
    raise ScannerError("scan_failed", "clamd 返回非预期扫描结果")


def clamd_scanner(config: ClamdConfig) -> Callable[[Path], str]:
    """返回供 Portal UPLOAD_SCANNER 注入的 clamd INSTREAM 扫描闭包。"""

    def _scan(file_path: Path) -> str:
        return run_clamd_instream_scan(config, file_path)

    return _scan


def resolve_clamd_scanner_from_env(env: Mapping[str, str] | None = None) -> Callable[[Path], str] | None:
    """尝试从环境变量解析 clamd INSTREAM 扫描器；未配置或配置非法 fail-closed 返回 None。"""
    try:
        cfg = ClamdConfig.from_env(env)
    except Exception:  # noqa: BLE001
        return None
    if not cfg.is_configured():
        return None
    return clamd_scanner(cfg)


def safe_daemon_scanner_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回脱敏的守护进程扫描器状态（绝不回显主机地址或路径原文）。"""
    source = os.environ if env is None else env
    addr_set = bool(str(source.get(CLAMD_ADDR_ENV, "") or "").strip())
    if not addr_set:
        return {"configured": False, "addr_set": False, "timeout_seconds": None, "error": ""}
    try:
        cfg = ClamdConfig.from_env(source)
        return {
            "configured": cfg.is_configured(),
            "addr_set": True,
            "timeout_seconds": cfg.timeout_seconds,
            "allow_private_net": cfg.allow_private_net,
            "error": "" if cfg.is_configured() else "invalid_config",
        }
    except ScannerError as exc:
        return {
            "configured": False,
            "addr_set": True,
            "timeout_seconds": None,
            "allow_private_net": False,
            "error": exc.code,
        }


__all__ = [
    "CLAMD_ADDR_ENV",
    "CLAMD_ALLOW_PRIVATE_ENV",
    "CLAMD_TIMEOUT_ENV",
    "ClamdConfig",
    "DEFAULT_CLAMD_MAX_FILE_BYTES",
    "DEFAULT_CLAMD_TIMEOUT_SECONDS",
    "clamd_scanner",
    "ping_clamd",
    "resolve_clamd_scanner_from_env",
    "run_clamd_instream_scan",
    "safe_daemon_scanner_status",
]
