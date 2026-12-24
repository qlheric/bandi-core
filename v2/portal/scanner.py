"""Client Portal ClamAV CLI 扫描器适配器（TASK-107；已于 TASK-110 接入 Portal 上传路由，默认关闭 fail-closed）。

使用说明：
    from pathlib import Path
    from v2.portal.scanner import ScannerConfig, ScannerError, clamav_scanner, run_clamav_scan

    config = ScannerConfig.from_env()            # 读 PORTAL_SCANNER_*；缺失/非法 → ScannerError("invalid_config")
    verdict = run_clamav_scan(config, Path("/path/to/blob.bin"))
    # verdict == "clean" | "rejected"；其余失败一律 ScannerError（fail-closed）
    # 未来可注入：http_api.UPLOAD_SCANNER = clamav_scanner(config)

    safe_config_status()                         # 安全诊断：只返回布尔/计数/数值/错误码，不含可执行文件或 argv 原文

错误码（ScannerError.code）：
    invalid_config / invalid_path / executable_missing / timeout / output_limit / scan_failed

环境变量（只写含义）：
    PORTAL_SCANNER_EXECUTABLE          必填；扫描器可执行文件（from_env 不检查存在性，执行时才报 executable_missing）
    PORTAL_SCANNER_ARGS_JSON           可选；JSON 字符串数组，作为可执行文件之后的参数前缀（如 Python 假脚本路径）
    PORTAL_SCANNER_TIMEOUT_SECONDS     默认 30；数值 0 < timeout <= 120（拒绝 NaN/Inf/非数字）
    PORTAL_SCANNER_MAX_OUTPUT_BYTES    默认 8192；整数 256..65536（stdout + stderr 合计上限）

安全语义：
    - 命令行用参数列表构造并直传子进程，不经过 shell；文件路径永远是 `--` 之后的单个参数。
    - 子进程输出只计数、不保存；超过上限立即终止并按 output_limit 失败（哪怕退出码为 0）。
    - 退出码 0 → clean；1 → rejected；其他（含超时 / 启动失败 / 读输出失败）→ ScannerError。
    - 异常消息、repr、异常链只含固定安全短语与错误码，不含扫描器输出或文件内容。
    - 只使用标准库；不写日志、不向标准输出打印、不联网、不落盘。
    - 本模块是独立适配器：不读取旧就绪开关，不改 Portal 路由 / UPLOAD_SCANNER / uploads。
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: ScannerError 的稳定错误码集合
SCANNER_ERROR_CODES: tuple[str, ...] = (
    "invalid_config",
    "invalid_path",
    "executable_missing",
    "timeout",
    "output_limit",
    "scan_failed",
)
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_OUTPUT_BYTES = 8192
MIN_OUTPUT_BYTES = 256
MAX_OUTPUT_BYTES = 65536
#: ClamAV 命令行固定参数（`--` 之后必须紧跟单个文件路径）
CLAMAV_BASE_ARGS: tuple[str, ...] = ("--no-summary", "--infected", "--")
#: v1.3.0：clamdscan 守护进程模式参数（附加 --fdpass 跨容器/只读挂载透传文件描述符，零冷启动）
CLAMDSCAN_BASE_ARGS: tuple[str, ...] = ("--fdpass", "--no-summary", "--infected", "--")
SCANNER_MODES: tuple[str, ...] = ("clamscan", "clamdscan")

_READ_CHUNK_BYTES = 4096
_POLL_SLICE_SECONDS = 0.05
_REAP_TIMEOUT_SECONDS = 5.0
_DRAIN_AFTER_KILL_SECONDS = 2.0
_FINAL_JOIN_SECONDS = 0.5
_INT_RE = re.compile(r"[0-9]+")


class ScannerError(Exception):
    """扫描器适配器统一错误：只携带稳定 code 与固定安全短语，不回显输出/文件内容/配置原文。

    错误码：invalid_config / invalid_path / executable_missing / timeout /
    output_limit / scan_failed。未知 code 归一为 fail-closed 的 scan_failed。
    """

    def __init__(self, code: str, message: str = "") -> None:
        normalized = code if code in SCANNER_ERROR_CODES else "scan_failed"
        self.code = normalized
        self.message = str(message) if message else normalized
        super().__init__(self.message)

    def __repr__(self) -> str:
        # 只暴露 code：即使 repr 被误拼进日志，也不带出消息或多余内容
        return f"ScannerError(code={self.code!r})"


def _env_str(source: Mapping[str, str], key: str) -> str:
    """读取环境变量字符串：缺失/None 视为空串；非 str 视为非法配置（不打印值）。"""
    value = source.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ScannerError("invalid_config", f"{key} 必须是字符串")
    return value


def _parse_executable(raw: str) -> str:
    """PORTAL_SCANNER_EXECUTABLE：必填非空；原始值含 CR/LF/NUL 直接拒。"""
    if "\r" in raw or "\n" in raw or "\x00" in raw:
        raise ScannerError("invalid_config", "PORTAL_SCANNER_EXECUTABLE 缺失或非法")
    value = raw.strip()
    if not value:
        raise ScannerError("invalid_config", "PORTAL_SCANNER_EXECUTABLE 缺失或非法")
    return value


def _parse_args_prefix(raw: str) -> tuple[str, ...]:
    """PORTAL_SCANNER_ARGS_JSON：缺省空 tuple；否则必须是每项非空的 JSON 字符串数组。"""
    text = raw.strip()
    if text == "":
        return ()
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_ARGS_JSON 必须是 JSON 字符串数组"
        ) from None
    if not isinstance(parsed, list):
        raise ScannerError("invalid_config", "PORTAL_SCANNER_ARGS_JSON 必须是 JSON 字符串数组")
    items: list[str] = []
    for item in parsed:
        if not isinstance(item, str) or item.strip() == "" or "\x00" in item:
            raise ScannerError(
                "invalid_config", "PORTAL_SCANNER_ARGS_JSON 每项必须是非空字符串"
            )
        items.append(item)
    return tuple(items)


def _parse_timeout(raw: str) -> float:
    """PORTAL_SCANNER_TIMEOUT_SECONDS：缺省 30；有限数值且 0 < timeout <= 120。"""
    text = raw.strip()
    if text == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(text)
    except ValueError:
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_TIMEOUT_SECONDS 必须是 0<timeout<=120 的数值"
        ) from None
    if not math.isfinite(value) or not (0 < value <= MAX_TIMEOUT_SECONDS):
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_TIMEOUT_SECONDS 必须是 0<timeout<=120 的数值"
        )
    return value


def _parse_max_output(raw: str) -> int:
    """PORTAL_SCANNER_MAX_OUTPUT_BYTES：缺省 8192；十进制整数 256..65536。"""
    text = raw.strip()
    if text == "":
        return DEFAULT_MAX_OUTPUT_BYTES
    if _INT_RE.fullmatch(text) is None:
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_MAX_OUTPUT_BYTES 必须是 256..65536 的整数"
        )
    try:
        value = int(text)
    except ValueError:
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_MAX_OUTPUT_BYTES 必须是 256..65536 的整数"
        ) from None
    if not (MIN_OUTPUT_BYTES <= value <= MAX_OUTPUT_BYTES):
        raise ScannerError(
            "invalid_config", "PORTAL_SCANNER_MAX_OUTPUT_BYTES 必须是 256..65536 的整数"
        )
    return value


def _parse_mode(raw: str, executable: str) -> str:
    """PORTAL_SCANNER_MODE：缺省按可执行名推断（仅 clamdscan/clamdscan.exe 自动用 clamdscan，其余 clamscan）。"""
    text = raw.strip().lower()
    if text == "":
        base = Path(executable).name.lower()
        return "clamdscan" if base in ("clamdscan", "clamdscan.exe") else "clamscan"
    if text not in SCANNER_MODES:
        raise ScannerError("invalid_config", "PORTAL_SCANNER_MODE 必须是 clamscan 或 clamdscan")
    return text


@dataclass(frozen=True)
class ScannerConfig:
    """扫描器配置（frozen）：可执行文件 + 参数前缀 + 超时 + 输出上限 + 模式。"""

    executable: str
    args_prefix: tuple[str, ...] = ()
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    mode: str = "clamscan"

    def is_configured(self) -> bool:
        """配置是否完整合法（只做格式校验，不检查可执行文件是否存在）。"""
        exe = self.executable
        if (
            not isinstance(exe, str)
            or not exe
            or exe != exe.strip()
            or "\x00" in exe
            or "\r" in exe
            or "\n" in exe
        ):
            return False
        args = self.args_prefix
        if not isinstance(args, tuple):
            return False
        for item in args:
            if not isinstance(item, str) or item.strip() == "" or "\x00" in item:
                return False
        timeout = self.timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            return False
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(timeout_value) or not (0 < timeout_value <= MAX_TIMEOUT_SECONDS):
            return False
        limit = self.max_output_bytes
        if isinstance(limit, bool) or not isinstance(limit, int):
            return False
        if not isinstance(self.mode, str) or self.mode not in SCANNER_MODES:
            return False
        return MIN_OUTPUT_BYTES <= limit <= MAX_OUTPUT_BYTES

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ScannerConfig":
        """从环境变量解析配置；缺失必填或任何非法值 → ScannerError("invalid_config")。"""
        source = os.environ if env is None else env
        executable = _parse_executable(_env_str(source, "PORTAL_SCANNER_EXECUTABLE"))
        args_prefix = _parse_args_prefix(_env_str(source, "PORTAL_SCANNER_ARGS_JSON"))
        timeout_seconds = _parse_timeout(_env_str(source, "PORTAL_SCANNER_TIMEOUT_SECONDS"))
        max_output_bytes = _parse_max_output(_env_str(source, "PORTAL_SCANNER_MAX_OUTPUT_BYTES"))
        mode = _parse_mode(_env_str(source, "PORTAL_SCANNER_MODE"), executable)
        return cls(
            executable=executable,
            args_prefix=args_prefix,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            mode=mode,
        )


def configured_from_env(env: Mapping[str, str] | None = None) -> bool:
    """安全诊断：当前环境配置是否合法可用；绝不抛异常，缺/坏配置返回 False。"""
    try:
        return ScannerConfig.from_env(env).is_configured()
    except Exception:  # noqa: BLE001 - 诊断函数只返回 bool
        return False


def safe_config_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """安全配置状态：只含布尔 / 计数 / 数值与错误码，绝不含 executable 或 argv 原文。

    返回键：configured / executable_set / args_count / timeout_seconds /
    max_output_bytes / error（"" 或 ScannerError.code）。
    """
    source = os.environ if env is None else env
    status: dict[str, Any] = {
        "configured": False,
        "executable_set": False,
        "args_count": None,
        "timeout_seconds": None,
        "max_output_bytes": None,
        "error": "",
    }

    def _raw(key: str) -> str | None:
        try:
            return _env_str(source, key)
        except ScannerError:
            return None  # 值类型非法：按该项非法处理，不回显原值

    raw_exe = _raw("PORTAL_SCANNER_EXECUTABLE")
    if isinstance(raw_exe, str):
        status["executable_set"] = bool(raw_exe.strip())
    raw_args = _raw("PORTAL_SCANNER_ARGS_JSON")
    if raw_args is not None:
        try:
            status["args_count"] = len(_parse_args_prefix(raw_args))
        except ScannerError:
            status["args_count"] = None
    raw_timeout = _raw("PORTAL_SCANNER_TIMEOUT_SECONDS")
    if raw_timeout is not None:
        try:
            status["timeout_seconds"] = _parse_timeout(raw_timeout)
        except ScannerError:
            status["timeout_seconds"] = None
    raw_limit = _raw("PORTAL_SCANNER_MAX_OUTPUT_BYTES")
    if raw_limit is not None:
        try:
            status["max_output_bytes"] = _parse_max_output(raw_limit)
        except ScannerError:
            status["max_output_bytes"] = None

    try:
        cfg = ScannerConfig.from_env(source)
    except ScannerError as exc:
        status["error"] = exc.code
        return status
    except Exception:  # noqa: BLE001 - 诊断函数不抛异常
        status["error"] = "invalid_config"
        return status
    status["configured"] = cfg.is_configured()
    if not status["configured"]:
        status["error"] = "invalid_config"
    return status


def _validate_path_arg(file_path: Any) -> str:
    """把路径参数归一为 str 并做基础校验（空/空白/NUL/非文本路径 → invalid_path）。"""
    if isinstance(file_path, os.PathLike):
        try:
            raw = os.fspath(file_path)
        except TypeError:
            raise ScannerError("invalid_path", "待扫描路径非法") from None
    elif isinstance(file_path, str):
        raw = file_path
    else:
        raise ScannerError("invalid_path", "待扫描路径非法")
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ScannerError("invalid_path", "待扫描路径非法")
    return raw


def build_clamav_command(config: ScannerConfig, file_path: Any) -> list[str]:
    """构造 ClamAV 命令行参数列表（纯函数，不访问文件系统、不做字符串命令拆分）。

    - mode=="clamscan"  → [executable, *args_prefix, "--no-summary", "--infected", "--", str(file_path)]
    - mode=="clamdscan" → [executable, *args_prefix, "--fdpass", "--no-summary", "--infected", "--", str(file_path)]
    """
    if not isinstance(config, ScannerConfig) or not config.is_configured():
        raise ScannerError("invalid_config", "扫描器配置缺失或无效")
    path_text = _validate_path_arg(file_path)
    base_args = CLAMDSCAN_BASE_ARGS if config.mode == "clamdscan" else CLAMAV_BASE_ARGS
    return [config.executable, *config.args_prefix, *base_args, path_text]


class _OutputCounter:
    """子进程输出累计计数（只计数不保存内容）；超过上限立即置 exceeded。"""

    __slots__ = ("limit", "total", "exceeded", "io_error", "_lock")

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.total = 0
        self.exceeded = False
        self.io_error = False
        self._lock = threading.Lock()

    def add(self, size: int) -> bool:
        with self._lock:
            self.total += size
            if self.total > self.limit:
                self.exceeded = True
            return self.exceeded

    def mark_io_error(self) -> None:
        with self._lock:
            self.io_error = True


def _drain_pipe(stream: Any, counter: _OutputCounter, stop_event: threading.Event) -> None:
    """持续读取并丢弃 stdout/stderr 字节，只做计数；超上限或收到停止信号即退出。"""
    if stream is None:
        return
    try:
        fd = stream.fileno()
        while not stop_event.is_set() and not counter.exceeded:
            chunk = os.read(fd, _READ_CHUNK_BYTES)
            if not chunk:
                return
            if counter.add(len(chunk)):
                return
    except (OSError, ValueError):
        if not stop_event.is_set():
            counter.mark_io_error()


def _kill_and_reap(proc: subprocess.Popen[bytes]) -> None:
    """终止并等待回收子进程（Windows 走 TerminateProcess）；清理异常一律吞掉。"""
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=_REAP_TIMEOUT_SECONDS)
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:  # noqa: BLE001 - 清理阶段不抛出，不掩盖原始错误
            pass


def _join_readers(readers: list[threading.Thread], deadline: float) -> bool:
    """在 deadline 前等全部读线程结束；超时返回 False。"""
    for thread in readers:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if thread.is_alive():
                return False
            continue
        thread.join(timeout=remaining)
        if thread.is_alive():
            return False
    return True


def run_clamav_scan(config: ScannerConfig, file_path: Any) -> str:
    """无 shell 运行 ClamAV 兼容 CLI：退出码 0 → "clean"，1 → "rejected"，其余一律 ScannerError。

    - 先校验 config 与路径（路径必须存在且是普通文件），不合法时不启动子进程；
    - stdout/stderr 由读线程边读边丢弃、只计数；总量超过 max_output_bytes → 杀进程并抛 output_limit；
    - 超过 timeout_seconds → 杀进程、等待回收并抛 timeout；
    - 启动失败（可执行文件不存在 → executable_missing；其它 OSError → scan_failed）。
    """
    if not isinstance(config, ScannerConfig) or not config.is_configured():
        raise ScannerError("invalid_config", "扫描器配置缺失或无效")
    path_text = _validate_path_arg(file_path)
    try:
        candidate = Path(path_text)
        exists_and_file = candidate.exists() and candidate.is_file()
    except (OSError, ValueError):
        exists_and_file = False
    if not exists_and_file:
        raise ScannerError("invalid_path", "待扫描路径不存在或不是文件")

    command = build_clamav_command(config, path_text)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            command,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
    except FileNotFoundError:
        raise ScannerError("executable_missing", "扫描器可执行文件不存在") from None
    except (OSError, ValueError):
        raise ScannerError("scan_failed", "扫描器启动失败") from None

    counter = _OutputCounter(config.max_output_bytes)
    stop_event = threading.Event()
    stdout = proc.stdout
    stderr = proc.stderr
    readers: list[threading.Thread] = []
    for stream in (stdout, stderr):
        thread = threading.Thread(
            target=_drain_pipe, args=(stream, counter, stop_event), daemon=True
        )
        readers.append(thread)
        thread.start()

    deadline = time.monotonic() + float(config.timeout_seconds)
    timed_out = False
    try:
        while True:
            if counter.exceeded:
                break
            if proc.poll() is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                proc.wait(timeout=min(remaining, _POLL_SLICE_SECONDS))
            except subprocess.TimeoutExpired:
                pass

        if counter.exceeded:
            # 输出超限：立即杀进程并回收（哪怕退出码会是 0 也按 fail-closed 处理）
            _kill_and_reap(proc)
            stop_event.set()
            _join_readers(readers, time.monotonic() + _DRAIN_AFTER_KILL_SECONDS)
            raise ScannerError("output_limit", "扫描器输出超过上限")

        if timed_out:
            _kill_and_reap(proc)
            stop_event.set()
            _join_readers(readers, time.monotonic() + _DRAIN_AFTER_KILL_SECONDS)
            raise ScannerError("timeout", "扫描器执行超时")

        # 进程已退出：在总 deadline 内等读线程读到 EOF，避免被后代进程占住管道时挂死
        if not _join_readers(readers, deadline):
            _kill_and_reap(proc)
            stop_event.set()
            raise ScannerError("timeout", "扫描器执行超时")
        if counter.exceeded:
            raise ScannerError("output_limit", "扫描器输出超过上限")
        if counter.io_error:
            raise ScannerError("scan_failed", "扫描器输出读取失败")

        returncode = proc.returncode if proc.returncode is not None else proc.poll()
        if returncode == 0:
            return "clean"
        if returncode == 1:
            return "rejected"
        raise ScannerError("scan_failed", "扫描器返回非预期退出码")
    finally:
        stop_event.set()
        if proc.poll() is None:
            _kill_and_reap(proc)
        for stream in (stdout, stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001 - 清理阶段不抛出
                    pass
        for thread in readers:
            thread.join(timeout=_FINAL_JOIN_SECONDS)


def clamav_scanner(config: ScannerConfig) -> Callable[[Path], str]:
    """返回供未来 http_api.UPLOAD_SCANNER 注入的扫描闭包：每次调用执行一次 run_clamav_scan。"""

    def _scan(file_path: Path) -> str:
        return run_clamav_scan(config, file_path)

    return _scan


__all__ = [
    "SCANNER_ERROR_CODES",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "MIN_OUTPUT_BYTES",
    "MAX_OUTPUT_BYTES",
    "CLAMAV_BASE_ARGS",
    "CLAMDSCAN_BASE_ARGS",
    "SCANNER_MODES",
    "ScannerError",
    "ScannerConfig",
    "configured_from_env",
    "safe_config_status",
    "build_clamav_command",
    "run_clamav_scan",
    "clamav_scanner",
]
