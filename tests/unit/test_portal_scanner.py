"""TASK-107：ClamAV CLI 适配器（v2.portal.scanner）+ 本地假扫描器真子进程测试。

覆盖：
A. 配置：ScannerConfig 字段/frozen/is_configured、from_env 必填/默认/边界/坏值、
   configured_from_env 不抛、safe_config_status 不泄露 executable/argv 原文；
B. 命令：build_clamav_command 形状/args_prefix/单参数无 shell 拼接/坏 config 与坏 path；
C. 真子进程（tmp_path 里的纯合成 Python 假扫描器，sys.executable + args_prefix）：
   clean / infected / exit 2 / 超时杀进程并回收 / 输出超限（含 exit 0）/ 精确边界 /
   endless flood 及时杀掉 / 可执行文件缺失 / 坏 path 不执行 / 异常不泄露扫描器输出与文件内容；
D. clamav_scanner 闭包调用一次；静态：纯标准库、无 print/logging、无网络/DB、Popen 显式 shell=False、
   不读取 PORTAL_SMTP_READY。

不联网；不安装/调用真实 ClamAV；不读改 review-receipts；所有脚本与目标文件都在 tmp_path。
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from v2.portal import scanner  # noqa: E402
from v2.portal.scanner import (  # noqa: E402
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    MIN_OUTPUT_BYTES,
    SCANNER_ERROR_CODES,
    ScannerConfig,
    ScannerError,
    build_clamav_command,
    clamav_scanner,
    configured_from_env,
    run_clamav_scan,
    safe_config_status,
)

SCANNER_ENV_KEYS = (
    "PORTAL_SCANNER_EXECUTABLE",
    "PORTAL_SCANNER_ARGS_JSON",
    "PORTAL_SCANNER_TIMEOUT_SECONDS",
    "PORTAL_SCANNER_MAX_OUTPUT_BYTES",
)
# 假扫描器输出里的合成哨兵：任何 ScannerError 的 str/repr/traceback 都不许出现
OUTPUT_SENTINEL = "SECRET-OUTPUT-SENTINEL-9f2c"
CONTENT_SENTINEL = "UPLOAD-SECRET-CONTENT-SENTINEL-8d1f"

# 纯合成的本地假扫描器：按「最后参数的文件名」决定行为；把收到的 argv 追加写进 sidecar。
_FAKE_SCANNER_SOURCE = r'''
"""Synthetic fake scanner used only by tests (not a real antivirus)."""
import json
import os
import sys
import time
from pathlib import Path

LOG = Path(__file__).with_name("fake-scanner-calls.jsonl")
SECRET_SENTINEL = "SECRET-OUTPUT-SENTINEL-9f2c"


def _record():
    target = sys.argv[-1] if len(sys.argv) > 1 else ""
    entry = {"argv": sys.argv[1:], "target": target, "pid": os.getpid()}
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return target


def main():
    target = _record()
    name = os.path.basename(target)
    if name.startswith("infected"):
        sys.stdout.write("FAKE-FOUND FOUND\n")
        sys.stdout.flush()
        return 1
    if name.startswith("error"):
        sys.stdout.write(SECRET_SENTINEL + "\n")
        sys.stdout.flush()
        sys.stderr.write(SECRET_SENTINEL + " stderr\n")
        sys.stderr.flush()
        return 2
    if name.startswith("timeout"):
        time.sleep(30)
        return 0
    if name.startswith("endless"):
        end = time.monotonic() + 15.0
        chunk = b"Z" * 4096
        while time.monotonic() < end:
            try:
                os.write(1, chunk)
            except OSError:
                break
        return 0
    if name.startswith("stderrflood"):
        os.write(2, b"E" * 5000)
        return 0
    if name.startswith("exact256"):
        os.write(1, b"A" * 256)
        return 0
    if name.startswith("over257"):
        os.write(1, b"A" * 257)
        return 0
    if name.startswith("flood"):
        os.write(1, b"A" * 5000)
        return 0
    sys.stdout.write("clean: OK\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


# ---------------------------------------------------------------- 夹具 / 辅助

@pytest.fixture
def fake(tmp_path: Path) -> SimpleNamespace:
    """在 tmp_path 落假扫描器脚本，提供造 config / 目标文件 / 读 sidecar 的方法。"""
    script = tmp_path / "fake_scanner.py"
    script.write_text(_FAKE_SCANNER_SOURCE, encoding="utf-8")
    log = tmp_path / "fake-scanner-calls.jsonl"

    def make_config(**overrides: Any) -> ScannerConfig:
        params: dict[str, Any] = {
            "executable": sys.executable,
            "args_prefix": (str(script),),
            "timeout_seconds": 10.0,
            "max_output_bytes": DEFAULT_MAX_OUTPUT_BYTES,
        }
        params.update(overrides)
        return ScannerConfig(**params)

    def make_target(name: str, payload: bytes = b"synthetic upload payload\n") -> Path:
        target = tmp_path / name
        target.write_bytes(payload)
        return target

    def calls() -> list[dict[str, Any]]:
        if not log.exists():
            return []
        text = log.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    return SimpleNamespace(
        tmp=tmp_path, script=script, log=log,
        config=make_config, target=make_target, calls=calls,
    )


def _pid_is_alive(pid: int) -> bool:
    """跨平台判断 pid 是否仍存活（Windows 用 OpenProcess+GetExitCodeProcess；不用 os.kill(pid,0)）。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_pid_dead(pid: int, timeout: float = 2.0) -> bool:
    """在 timeout 内轮询等待 pid 消失；返回最终是否已退出。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_is_alive(pid):
            return True
        time.sleep(0.02)
    return not _pid_is_alive(pid)


# ---------------------------------------------------------------- A. ScannerError / 导出

def test_scanner_error_codes_str_and_repr():
    assert set(SCANNER_ERROR_CODES) == {
        "invalid_config", "invalid_path", "executable_missing",
        "timeout", "output_limit", "scan_failed",
    }
    for code in SCANNER_ERROR_CODES:
        err = ScannerError(code, "安全短语")
        assert err.code == code
        assert str(err) == "安全短语"
        assert repr(err) == f"ScannerError(code={code!r})"
        assert "安全短语" not in repr(err)
    default_err = ScannerError("timeout")
    assert str(default_err) == "timeout"
    assert repr(default_err) == "ScannerError(code='timeout')"
    # 未知 code 归一为 fail-closed 的 scan_failed
    assert ScannerError("unknown_code_xyz").code == "scan_failed"


def test_scanner_exports_required_api():
    expected = {
        "SCANNER_ERROR_CODES",
        "DEFAULT_TIMEOUT_SECONDS",
        "MAX_TIMEOUT_SECONDS",
        "DEFAULT_MAX_OUTPUT_BYTES",
        "MIN_OUTPUT_BYTES",
        "MAX_OUTPUT_BYTES",
        "ScannerError",
        "ScannerConfig",
        "configured_from_env",
        "safe_config_status",
        "build_clamav_command",
        "run_clamav_scan",
        "clamav_scanner",
    }
    assert expected <= set(scanner.__all__)
    for name in expected:
        assert hasattr(scanner, name)


# ---------------------------------------------------------------- A. ScannerConfig

def test_config_defaults_frozen_and_manual_validation():
    cfg = ScannerConfig(executable="clamscan")
    assert cfg.args_prefix == ()
    assert cfg.timeout_seconds == DEFAULT_TIMEOUT_SECONDS == 30.0
    assert cfg.max_output_bytes == DEFAULT_MAX_OUTPUT_BYTES == 8192
    assert cfg.is_configured() is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.executable = "other"  # type: ignore[misc]

    assert MIN_OUTPUT_BYTES == 256
    assert MAX_OUTPUT_BYTES == 65536
    assert MAX_TIMEOUT_SECONDS == 120.0
    assert ScannerConfig(executable="clamscan", timeout_seconds=120).is_configured() is True
    assert ScannerConfig(executable="clamscan", timeout_seconds=0.001).is_configured() is True
    assert ScannerConfig(executable="clamscan", max_output_bytes=256).is_configured() is True
    assert ScannerConfig(executable="clamscan", max_output_bytes=65536).is_configured() is True

    bad_configs = [
        ScannerConfig(executable=""),
        ScannerConfig(executable="   "),
        ScannerConfig(executable=" clamscan "),
        ScannerConfig(executable="a\nb"),
        ScannerConfig(executable="a\x00b"),
        ScannerConfig(executable="clamscan", args_prefix=("--ok", "")),
        ScannerConfig(executable="clamscan", args_prefix=("--ok", "   ")),
        ScannerConfig(executable="clamscan", args_prefix=("--ok", 123)),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", args_prefix=("a\x00b",)),
        ScannerConfig(executable="clamscan", args_prefix=["--list"]),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", timeout_seconds=0),
        ScannerConfig(executable="clamscan", timeout_seconds=-1),
        ScannerConfig(executable="clamscan", timeout_seconds=120.1),
        ScannerConfig(executable="clamscan", timeout_seconds=float("nan")),
        ScannerConfig(executable="clamscan", timeout_seconds=float("inf")),
        ScannerConfig(executable="clamscan", timeout_seconds=True),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", timeout_seconds="30"),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", max_output_bytes=255),
        ScannerConfig(executable="clamscan", max_output_bytes=65537),
        ScannerConfig(executable="clamscan", max_output_bytes=8192.0),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", max_output_bytes=True),  # type: ignore[arg-type]
        ScannerConfig(executable="clamscan", max_output_bytes="8192"),  # type: ignore[arg-type]
    ]
    for bad in bad_configs:
        assert bad.is_configured() is False, bad


def test_from_env_defaults_and_minimal():
    env = {"PORTAL_SCANNER_EXECUTABLE": "clamscan-not-installed-xyz"}
    cfg = ScannerConfig.from_env(env)
    assert cfg.executable == "clamscan-not-installed-xyz"
    assert cfg.args_prefix == ()
    assert cfg.timeout_seconds == 30.0
    assert cfg.max_output_bytes == 8192
    # 存在性不在 from_env 检查（执行时才报 executable_missing）
    assert cfg.is_configured() is True

    stripped = ScannerConfig.from_env({"PORTAL_SCANNER_EXECUTABLE": "  /opt/x/clamscan  "})
    assert stripped.executable == "/opt/x/clamscan"
    assert stripped.is_configured() is True


def test_from_env_full_fields_and_args_json():
    env = {
        "PORTAL_SCANNER_EXECUTABLE": "/opt/scan/clamscan",
        "PORTAL_SCANNER_ARGS_JSON": json.dumps(["--config-file", "path with space.conf"]),
        "PORTAL_SCANNER_TIMEOUT_SECONDS": "0.5",
        "PORTAL_SCANNER_MAX_OUTPUT_BYTES": "4096",
    }
    cfg = ScannerConfig.from_env(env)
    assert cfg.executable == "/opt/scan/clamscan"
    assert cfg.args_prefix == ("--config-file", "path with space.conf")
    assert cfg.timeout_seconds == 0.5
    assert cfg.max_output_bytes == 4096
    assert cfg.is_configured() is True

    assert ScannerConfig.from_env({
        "PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": "[]",
    }).args_prefix == ()
    assert ScannerConfig.from_env({
        "PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": "   ",
    }).args_prefix == ()


def test_from_env_reads_os_environ_when_env_is_none(monkeypatch):
    for key in SCANNER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert configured_from_env() is False
    monkeypatch.setenv("PORTAL_SCANNER_EXECUTABLE", "clamscan-from-os-env")
    cfg = ScannerConfig.from_env()
    assert cfg.executable == "clamscan-from-os-env"
    assert cfg.args_prefix == ()
    assert cfg.timeout_seconds == 30.0
    assert cfg.max_output_bytes == 8192
    assert cfg.is_configured() is True
    assert configured_from_env() is True
    monkeypatch.delenv("PORTAL_SCANNER_EXECUTABLE")
    assert configured_from_env() is False


@pytest.mark.parametrize("env", [
    {},
    {"PORTAL_SCANNER_EXECUTABLE": ""},
    {"PORTAL_SCANNER_EXECUTABLE": "   "},
    {"PORTAL_SCANNER_EXECUTABLE": "a\rb"},
    {"PORTAL_SCANNER_EXECUTABLE": "a\nb"},
    {"PORTAL_SCANNER_EXECUTABLE": "a\x00b"},
    {"PORTAL_SCANNER_EXECUTABLE": 123},
])
def test_from_env_rejects_missing_or_bad_executable(env):
    with pytest.raises(ScannerError) as ei:
        ScannerConfig.from_env(env)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("raw", [
    "not-json",
    "{",
    '{"key": 1}',
    '"just-a-string"',
    "123",
    "null",
    '["ok", ""]',
    '["ok", "   "]',
    "[1, 2]",
    '["ok", null]',
    '["a\\u0000b"]',
])
def test_from_env_rejects_bad_args_json(raw):
    env = {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": raw}
    with pytest.raises(ScannerError) as ei:
        ScannerConfig.from_env(env)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize("raw", [
    "0", "0.0", "-1", "-0.001", "120.0001", "121", "abc", "nan", "NaN",
    "inf", "-inf", "1e999", "1O",
])
def test_from_env_rejects_bad_timeout(raw):
    env = {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_TIMEOUT_SECONDS": raw}
    with pytest.raises(ScannerError) as ei:
        ScannerConfig.from_env(env)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize(("raw", "expected"), [
    ("120", 120.0), ("0.001", 0.001), ("30", 30.0), (" 12.5 ", 12.5), ("1e2", 100.0),
])
def test_from_env_accepts_timeout_boundaries(raw, expected):
    cfg = ScannerConfig.from_env({
        "PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_TIMEOUT_SECONDS": raw,
    })
    assert cfg.timeout_seconds == pytest.approx(expected)


@pytest.mark.parametrize("raw", [
    "255", "0", "-1", "65537", "8192.0", "abc", "0x2000", "8 192", "1e4", "+8192",
    "99999999999999999999999999999999999999999999999999",
])
def test_from_env_rejects_bad_max_output(raw):
    env = {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_MAX_OUTPUT_BYTES": raw}
    with pytest.raises(ScannerError) as ei:
        ScannerConfig.from_env(env)
    assert ei.value.code == "invalid_config"


@pytest.mark.parametrize(("raw", "expected"), [
    ("256", 256), ("65536", 65536), (" 8192 ", 8192), ("8192", 8192),
])
def test_from_env_accepts_max_output_boundaries(raw, expected):
    cfg = ScannerConfig.from_env({
        "PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_MAX_OUTPUT_BYTES": raw,
    })
    assert cfg.max_output_bytes == expected


def test_from_env_errors_never_echo_raw_values():
    sentinel = "SECRET-VALUE-SENTINEL-4b7d"
    bad_envs = [
        {"PORTAL_SCANNER_EXECUTABLE": f"{sentinel}\n"},
        {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": f'["{sentinel}", 1]'},
        {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_TIMEOUT_SECONDS": sentinel},
        {"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_MAX_OUTPUT_BYTES": sentinel},
    ]
    for env in bad_envs:
        with pytest.raises(ScannerError) as ei:
            ScannerConfig.from_env(env)
        assert ei.value.code == "invalid_config"
        assert sentinel not in str(ei.value)
        assert sentinel not in repr(ei.value)


@pytest.mark.parametrize(("env", "expected"), [
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan"}, True),
    ({}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": ""}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": "not-json"}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_TIMEOUT_SECONDS": "0"}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_MAX_OUTPUT_BYTES": "255"}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": 123}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SCANNER_ARGS_JSON": ["--x"]}, False),
    ({"PORTAL_SMTP_READY": "1"}, False),
    ({"PORTAL_SCANNER_EXECUTABLE": "clamscan", "PORTAL_SMTP_READY": "1"}, True),
])
def test_configured_from_env_never_raises(env, expected):
    assert configured_from_env(env) is expected


def test_safe_config_status_valid_env_hides_raw_values():
    env = {
        "PORTAL_SCANNER_EXECUTABLE": "C:\\SECRET-EXE-PATH\\clamscan.exe",
        "PORTAL_SCANNER_ARGS_JSON": json.dumps(["--config-file", "SECRET-ARGV-PATH/conf"]),
        "PORTAL_SCANNER_TIMEOUT_SECONDS": "12.5",
        "PORTAL_SCANNER_MAX_OUTPUT_BYTES": "4096",
    }
    status = safe_config_status(env)
    assert status == {
        "configured": True,
        "executable_set": True,
        "args_count": 2,
        "timeout_seconds": 12.5,
        "max_output_bytes": 4096,
        "error": "",
    }
    rendered = repr(status) + json.dumps(status, ensure_ascii=False)
    for secret in ("SECRET-EXE-PATH", "SECRET-ARGV-PATH", "clamscan", "--config-file"):
        assert secret not in rendered


def test_safe_config_status_invalid_env_is_safe():
    status = safe_config_status({
        "PORTAL_SCANNER_EXECUTABLE": "SECRET-EXE-PATH/clamscan",
        "PORTAL_SCANNER_ARGS_JSON": '["SECRET-ARGV", 1]',
        "PORTAL_SCANNER_TIMEOUT_SECONDS": "999",
        "PORTAL_SCANNER_MAX_OUTPUT_BYTES": "1",
    })
    assert status["configured"] is False
    assert status["executable_set"] is True
    assert status["args_count"] is None
    assert status["timeout_seconds"] is None
    assert status["max_output_bytes"] is None
    assert status["error"] == "invalid_config"
    rendered = repr(status) + json.dumps(status, ensure_ascii=False)
    for secret in ("SECRET-EXE-PATH", "SECRET-ARGV", "clamscan"):
        assert secret not in rendered

    empty = safe_config_status({})
    assert empty == {
        "configured": False,
        "executable_set": False,
        "args_count": 0,
        "timeout_seconds": 30.0,
        "max_output_bytes": 8192,
        "error": "invalid_config",
    }

    bad_type = safe_config_status({"PORTAL_SCANNER_EXECUTABLE": 123})
    assert bad_type["configured"] is False
    assert bad_type["executable_set"] is False
    assert bad_type["error"] == "invalid_config"


# ---------------------------------------------------------------- B. build_clamav_command

def test_build_clamav_command_order_and_args_prefix():
    cfg = ScannerConfig(
        executable="/opt/bin/clamscan",
        args_prefix=("--config-file", "/etc/x.conf"),
    )
    cmd = build_clamav_command(cfg, "uploads/a b&c.txt")
    assert cmd == [
        "/opt/bin/clamscan", "--config-file", "/etc/x.conf",
        "--no-summary", "--infected", "--", "uploads/a b&c.txt",
    ]
    assert isinstance(cmd, list)
    assert all(isinstance(part, str) for part in cmd)
    # Path 入参按 str(Path) 原样作为最后一个参数（Windows 下分隔符由 Path 决定）
    assert build_clamav_command(cfg, Path("uploads/a b&c.txt"))[-1] == str(Path("uploads/a b&c.txt"))

    no_prefix = build_clamav_command(ScannerConfig(executable="clamscan"), "x.txt")
    assert no_prefix == ["clamscan", "--no-summary", "--infected", "--", "x.txt"]


def test_build_clamav_command_preserves_path_as_single_element():
    cfg = ScannerConfig(executable="/opt/bin/clamscan")
    tricky = 'uploads/a "b" & $(whoami); c\'d.txt'
    cmd = build_clamav_command(cfg, tricky)
    assert cmd == [
        "/opt/bin/clamscan", "--no-summary", "--infected", "--", tricky,
    ]
    # 纯函数：不要求路径存在，也不做字符串命令拆分
    assert build_clamav_command(cfg, "not-created-yet/a b & c.txt")[-1] == "not-created-yet/a b & c.txt"


def test_build_clamav_command_rejects_bad_config_and_path():
    good_cfg = ScannerConfig(executable="clamscan")
    for bad_cfg in (ScannerConfig(executable=""), object()):
        with pytest.raises(ScannerError) as ei:
            build_clamav_command(bad_cfg, "x.txt")  # type: ignore[arg-type]
        assert ei.value.code == "invalid_config"

    for bad_path in (None, 123, b"bytes", "", "   ", "bad\x00path"):
        with pytest.raises(ScannerError) as ei:
            build_clamav_command(good_cfg, bad_path)  # type: ignore[arg-type]
        assert ei.value.code == "invalid_path"


# ---------------------------------------------------------------- C. 真子进程假扫描器

def test_run_clamav_scan_clean_and_argv_single_argument_no_shell(fake):
    target = fake.target("clean spaced & 'quoted'.txt")
    result = run_clamav_scan(fake.config(), target)
    assert result == "clean"

    calls = fake.calls()
    assert len(calls) == 1
    entry = calls[0]
    # 假脚本的 sys.argv[1:]：路径含空格 / & / 单引号仍是完整单参数；无 shell 解释
    assert entry["argv"] == ["--no-summary", "--infected", "--", str(target)]
    assert entry["target"] == str(target)
    assert entry["pid"] != os.getpid()


def test_run_clamav_scan_infected_returns_rejected(fake):
    target = fake.target("infected_normal.txt")
    result = run_clamav_scan(fake.config(), target)
    assert result == "rejected"
    calls = fake.calls()
    assert len(calls) == 1
    assert calls[0]["argv"][-1] == str(target)


def test_run_clamav_scan_error_exit_code_without_output_leak(fake):
    payload = (CONTENT_SENTINEL + " synthetic").encode("utf-8")
    target = fake.target("error_normal.txt", payload)
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(fake.config(), target)
    exc = ei.value
    assert exc.code == "scan_failed"
    assert exc.__cause__ is None
    rendered = "".join(traceback.format_exception(exc))
    for secret in (OUTPUT_SENTINEL, CONTENT_SENTINEL):
        assert secret not in str(exc)
        assert secret not in repr(exc)
        assert secret not in rendered
    assert len(fake.calls()) == 1


def test_run_clamav_scan_timeout_kills_and_reaps_child(fake):
    target = fake.target("timeout_sleep.txt")
    cfg = fake.config(timeout_seconds=0.5)
    started = time.monotonic()
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(cfg, target)
    elapsed = time.monotonic() - started
    assert ei.value.code == "timeout"
    assert 0.4 <= elapsed < 5.0
    assert OUTPUT_SENTINEL not in str(ei.value)
    calls = fake.calls()
    assert len(calls) == 1
    pid = calls[0]["pid"]
    assert pid != os.getpid()
    assert _wait_pid_dead(pid, 2.0) is True


@pytest.mark.parametrize(("name", "limit"), [
    ("over257.txt", 256),
    ("flood_5000.txt", 1024),
    ("stderrflood_5000.txt", 1024),
])
def test_run_clamav_scan_output_limit_even_when_exit_code_is_zero(fake, name, limit):
    target = fake.target(name)
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(fake.config(max_output_bytes=limit), target)
    assert ei.value.code == "output_limit"
    assert "AAAA" not in str(ei.value)


def test_run_clamav_scan_exact_output_limit_is_allowed(fake):
    target = fake.target("exact256.txt")
    assert run_clamav_scan(fake.config(max_output_bytes=256), target) == "clean"


def test_run_clamav_scan_output_limit_stops_endless_flood_and_kills_child(fake):
    target = fake.target("endless_flood.txt")
    started = time.monotonic()
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(fake.config(max_output_bytes=512), target)
    elapsed = time.monotonic() - started
    assert ei.value.code == "output_limit"
    assert elapsed < 5.0
    calls = fake.calls()
    assert len(calls) == 1
    assert _wait_pid_dead(calls[0]["pid"], 2.0) is True


def test_run_clamav_scan_executable_missing(fake):
    target = fake.target("clean_ok.txt")
    missing = fake.tmp / "no-such-scanner-executable.exe"
    cfg = fake.config(executable=str(missing), args_prefix=())
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(cfg, target)
    assert ei.value.code == "executable_missing"
    assert str(missing) not in str(ei.value)
    assert str(missing) not in repr(ei.value)
    assert fake.calls() == []


@pytest.mark.parametrize("bad_path_kind", [
    "missing_file", "directory", "empty", "blank", "nul", "none", "int", "bytes",
])
def test_run_clamav_scan_invalid_path_does_not_execute(fake, bad_path_kind):
    missing = fake.tmp / "does-not-exist.txt"
    bad_paths: dict[str, Any] = {
        "missing_file": missing,
        "directory": fake.tmp,
        "empty": "",
        "blank": "   ",
        "nul": "bad\x00path",
        "none": None,
        "int": 123,
        "bytes": b"bytes-path",
    }
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(fake.config(), bad_paths[bad_path_kind])
    assert ei.value.code == "invalid_path"
    assert fake.calls() == []          # 未执行假扫描器


@pytest.mark.parametrize("bad_cfg", [ScannerConfig(executable=""), object()])
def test_run_clamav_scan_invalid_config_does_not_execute(fake, bad_cfg):
    target = fake.target("clean_never.txt")
    with pytest.raises(ScannerError) as ei:
        run_clamav_scan(bad_cfg, target)  # type: ignore[arg-type]
    assert ei.value.code == "invalid_config"
    assert fake.calls() == []


# ---------------------------------------------------------------- D. 闭包 / 静态卫生

def test_clamav_scanner_closure_delegates_each_call(fake):
    scan = clamav_scanner(fake.config())
    assert callable(scan)
    assert scan(fake.target("clean_closure.txt")) == "clean"
    calls = fake.calls()
    assert len(calls) == 1
    assert calls[0]["target"] == str(fake.tmp / "clean_closure.txt")

    assert scan(fake.target("infected_closure.txt")) == "rejected"
    assert len(fake.calls()) == 2


def test_scanner_source_static_hygiene():
    source_path = REPO_ROOT / "v2" / "portal" / "scanner.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_roots.add(node.module.split(".")[0])

    # 纯标准库；不含日志/网络/DB/TLS 等模块
    assert imported_roots - set(sys.stdlib_module_names) - {"__future__"} == set()
    forbidden = {
        "logging", "socket", "http", "urllib", "requests", "sqlite3",
        "ssl", "smtplib", "ftplib", "telnetlib",
    }
    assert imported_roots.isdisjoint(forbidden)
    assert "PORTAL_SMTP_READY" not in source
    # 不允许任何 shell=True 写法（空格变体也一起查）
    assert "shell=True" not in source.replace(" ", "")

    popen_calls: list[ast.Call] = []
    print_calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "print":
                print_calls.append(node)
            if isinstance(func, ast.Attribute) and func.attr == "Popen":
                popen_calls.append(node)
    assert print_calls == []
    assert len(popen_calls) == 1
    shell_kwargs = [kw for kw in popen_calls[0].keywords if kw.arg == "shell"]
    assert len(shell_kwargs) == 1
    assert isinstance(shell_kwargs[0].value, ast.Constant)
    assert shell_kwargs[0].value.value is False
