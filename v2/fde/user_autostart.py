r"""无管理员权限纯 Python 跨平台用户级开机自启与脱离 Shell 看门狗（v4.4 Change 4 红队加固版 · 解 D-066）。

安全与工程边界（纯 Python 标准库，零外部依赖，零管理员权限要求）：
1. **双角色进程隔离**：支持 `--role console`（内部工作台，默认回环 18086）与 `--role portal`
   （客户门户 `--portal-only`，默认 18087）独立装卸与看护，互不干扰；
2. **彻底根治 Windows Job Object 杀进程（D-066）**：
   - Windows 看门狗采用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，
     并优先尝试 `CREATE_BREAKAWAY_FROM_JOB`（若父 Job 禁 breakaway 自动平稳回退），内建崩溃退避重启与 5 MiB 日志轮转；
   - Windows Startup `.vbs` 强制纯 ASCII 并拒绝 `%` 环境变量展开与控制字符；
   - Linux 生成 `~/.config/systemd/user/bandi-<role>.service`（严格转义 `\`/`"`/`%` 并拒绝控制字符/换行），
     并同步维护 `default.target.wants/bandi-<role>.service` 启用链接确保登录自启真正生效；
   - macOS 生成 `~/Library/LaunchAgents/dev.bandi.<role>.plist`；
3. **非回环 Portal 安装前置核验**：安装 `--role portal` 且绑定非回环地址时，前置经 `exposure_guard`
   校验四项安全前提并在看门狗命令自动透传 `--allow-portal-non-loopback`，杜绝安装后无限崩溃重启；
4. **零密钥落盘与无损卸载**：生成的启动器与看门狗严禁内嵌任何令牌/口令/密钥；`uninstall` 仅移除自启入口与启用链接，
   完整保留用户数据目录、数据库与历史日志。
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any, Mapping
import xml.sax.saxutils as xml_escape

from v2.portal import exposure_guard as portal_exposure_guard

from . import http_app as fde_http_app

AUTOSTART_ROLES: tuple[str, ...] = ("console", "portal")
SUPPORTED_PLATFORMS: tuple[str, ...] = ("windows", "linux", "darwin")
DEFAULT_ROLE_PORTS: dict[str, int] = {"console": 18086, "portal": 18087}


class AutostartError(ValueError):
    """用户级自启配置校验或路径安全错误。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(message)


def _detect_platform(platform_override: str = "") -> str:
    raw = str(platform_override or "").strip().lower()
    if raw:
        if raw in ("win", "win32", "nt", "windows"):
            return "windows"
        if raw in ("linux", "posix"):
            return "linux"
        if raw in ("mac", "macos", "darwin"):
            return "darwin"
        raise AutostartError("invalid", f"不支持的目标平台：{platform_override!r}")
    if os.name == "nt" or sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _clean_role(role: str) -> str:
    clean = str(role or "console").strip().lower()
    if clean not in AUTOSTART_ROLES:
        raise AutostartError("invalid", f"role 必须是 {AUTOSTART_ROLES}")
    return clean


def _clean_host(host: str) -> str:
    clean = str(host or "127.0.0.1").strip()
    if not clean or any(ch.isspace() or ord(ch) < 0x20 or ch in '"\';|&$`<>%' for ch in clean):
        raise AutostartError("invalid", f"host 含非法字符：{host!r}")
    return clean


def _validate_path_no_control_chars(raw_path: str, label: str) -> str:
    text = str(raw_path or "")
    if not text or any(ord(ch) < 0x20 or ch == "\x7f" for ch in text):
        raise AutostartError("unsafe_path", f"{label} 包含控制字符或换行符，已拒绝")
    return text


def _escape_systemd_quoted(value: str) -> str:
    """按 systemd.syntax 规则转义双引号参数：反斜杠、双引号与 % 说明符（防 %h/%u 展开与指令注入）。"""
    _validate_path_no_control_chars(value, "systemd_path")
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")


def _default_startup_dir(plat: str) -> Path:
    if plat == "windows":
        appdata = str(os.environ.get("APPDATA") or "").strip()
        if appdata:
            return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    if plat == "darwin":
        return Path.home() / "Library" / "LaunchAgents"
    xdg = str(os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "systemd" / "user"


def _launcher_filename(plat: str, role: str) -> str:
    if plat == "windows":
        return f"bandi-{role}.vbs"
    if plat == "darwin":
        return f"dev.bandi.{role}.plist"
    return f"bandi-{role}.service"


def _render_watchdog_script(
    *,
    role: str,
    python_exe: str,
    data_dir: Path,
    host: str,
    port: int,
    repo_root: Path | None,
    portal_non_loopback: bool = False,
) -> str:
    """生成跨平台纯 Python 看门狗脚本（零明文密钥、崩溃退避自愈、5 MiB 日志轮转、DETACHED/BREAKAWAY 脱离 Job）。"""
    portal_flag = "True" if role == "portal" else "False"
    non_lb_flag = "True" if (role == "portal" and portal_non_loopback) else "False"
    repo_str = str(repo_root.resolve()) if repo_root is not None else ""
    return f'''# -*- coding: utf-8 -*-
"""Bandi user-level watchdog ({role}) - admin-free, zero-secret, self-healing."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

ROLE = {role!r}
PYTHON_EXE = {python_exe!r}
DATA_DIR = Path({str(data_dir.resolve())!r})
REPO_ROOT = {repo_str!r}
HOST = {host!r}
PORT = {int(port)}
PORTAL_ONLY = {portal_flag}
PORTAL_NON_LOOPBACK = {non_lb_flag}
MAX_LOG_BYTES = 5 * 1024 * 1024


def _rotate_log(log_path: Path) -> None:
    try:
        if log_path.is_file() and log_path.stat().st_size >= MAX_LOG_BYTES:
            bak = log_path.with_suffix(".log.1")
            if bak.exists():
                bak.unlink()
            log_path.replace(bak)
    except OSError:
        pass


def _build_cmd() -> list[str]:
    cmd = [
        PYTHON_EXE,
        "-m",
        "v2.fde.server_entry",
        "--host",
        HOST,
        "--port",
        str(PORT),
        "--data-dir",
        str(DATA_DIR),
        "--no-open",
    ]
    if PORTAL_ONLY:
        cmd.append("--portal-only")
        if PORTAL_NON_LOOPBACK:
            cmd.append("--allow-portal-non-loopback")
    return cmd


def _spawn_detached(cmd: list[str], *, env: dict[str, str], log_fh: object) -> subprocess.Popen[bytes]:
    cwd = REPO_ROOT if (REPO_ROOT and Path(REPO_ROOT).is_dir()) else None
    if os.name == "nt":
        base_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        breakaway_flag = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                cwd=cwd,
                env=env,
                creationflags=base_flags | breakaway_flag,
            )
        except OSError:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                cwd=cwd,
                env=env,
                creationflags=base_flags,
            )
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=log_fh,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )


def main() -> int:
    run_dir = DATA_DIR / "autostart"
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / f"bandi_{{ROLE}}.log"
    pid_path = run_dir / f"bandi_{{ROLE}}.watchdog.pid"
    pid_path.write_text(str(os.getpid()), encoding="utf-8")

    env = os.environ.copy()
    env["BANDI_DATA_DIR"] = str(DATA_DIR)
    env.setdefault("PYTHONUNBUFFERED", "1")
    if REPO_ROOT:
        env.setdefault("BANDI_REPO_ROOT", REPO_ROOT)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = REPO_ROOT + (os.pathsep + existing_pp if existing_pp else "")

    backoff_s = 2.0
    while True:
        _rotate_log(log_path)
        started = time.monotonic()
        with log_path.open("ab") as fh:
            proc = _spawn_detached(_build_cmd(), env=env, log_fh=fh)
            proc.wait()
        lived = time.monotonic() - started
        backoff_s = 2.0 if lived >= 30.0 else min(backoff_s * 2.0, 30.0)
        time.sleep(backoff_s)


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _render_windows_vbs(python_exe: str, watchdog_path: Path) -> str:
    """生成纯 ASCII Windows Startup VBS 启动器（0=隐藏窗口，False=异步脱离；拒绝 % 展开与控制字符）。"""
    py_exe = _validate_path_no_control_chars(str(python_exe), "python_exe")
    if py_exe.lower().endswith("python.exe"):
        cand = Path(py_exe).with_name("pythonw.exe")
        if cand.is_file():
            py_exe = str(cand)
    wd_str = _validate_path_no_control_chars(str(watchdog_path.resolve()), "watchdog_path")
    if "%" in py_exe or "%" in wd_str:
        raise AutostartError("unsafe_path", "Windows Startup VBS 路径禁止包含 %（防 WScript.Shell 环境变量展开）")
    py_escaped = py_exe.replace('"', '""')
    wd_escaped = wd_str.replace('"', '""')
    content = (
        "' Bandi admin-free user autostart launcher (pure ASCII)\r\n"
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'cmd = """{py_escaped}"" ""{wd_escaped}"""\r\n'
        "sh.Run cmd, 0, False\r\n"
    )
    if not content.isascii():
        raise AutostartError(
            "non_ascii_path",
            "Windows Startup VBS 要求纯 ASCII 路径（wscript ANSI 码页限制）；请将 data_dir / Python 路径放在纯 ASCII 目录",
        )
    return content


def _render_systemd_user_unit(
    role: str,
    python_exe: str,
    watchdog_path: Path,
    data_dir: Path,
    repo_root: Path | None,
) -> str:
    py_esc = _escape_systemd_quoted(python_exe)
    wd_esc = _escape_systemd_quoted(str(watchdog_path.resolve()))
    dd_esc = _escape_systemd_quoted(str(data_dir.resolve()))
    lines = [
        "[Unit]",
        f"Description=Bandi FDE User Autostart ({role})",
        "After=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f'ExecStart="{py_esc}" "{wd_esc}"',
        f'Environment="BANDI_DATA_DIR={dd_esc}"',
    ]
    if repo_root is not None:
        rr_esc = _escape_systemd_quoted(str(repo_root.resolve()))
        lines.append(f'WorkingDirectory="{rr_esc}"')
        lines.append(f'Environment="BANDI_REPO_ROOT={rr_esc}"')
        lines.append(f'Environment="PYTHONPATH={rr_esc}"')
    lines.extend(
        [
            "Restart=on-failure",
            "RestartSec=5",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )
    return "\n".join(lines)


def _render_launchd_plist(
    role: str,
    python_exe: str,
    watchdog_path: Path,
    data_dir: Path,
    repo_root: Path | None,
) -> str:
    _validate_path_no_control_chars(python_exe, "python_exe")
    _validate_path_no_control_chars(str(watchdog_path.resolve()), "watchdog_path")
    _validate_path_no_control_chars(str(data_dir.resolve()), "data_dir")
    label = f"dev.bandi.{role}"
    log_file = str((data_dir.resolve() / "autostart" / f"bandi_{role}.launchd.log"))
    env_block = [
        "  <key>EnvironmentVariables</key>",
        "  <dict>",
        f"    <key>BANDI_DATA_DIR</key><string>{xml_escape.escape(str(data_dir.resolve()))}</string>",
    ]
    if repo_root is not None:
        rr = _validate_path_no_control_chars(str(repo_root.resolve()), "repo_root")
        env_block.append(f"    <key>BANDI_REPO_ROOT</key><string>{xml_escape.escape(rr)}</string>")
        env_block.append(f"    <key>PYTHONPATH</key><string>{xml_escape.escape(rr)}</string>")
    env_block.append("  </dict>")
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
            '<plist version="1.0">',
            "<dict>",
            f"  <key>Label</key><string>{xml_escape.escape(label)}</string>",
            "  <key>ProgramArguments</key>",
            "  <array>",
            f"    <string>{xml_escape.escape(python_exe)}</string>",
            f"    <string>{xml_escape.escape(str(watchdog_path.resolve()))}</string>",
            "  </array>",
            *env_block,
            "  <key>RunAtLoad</key><true/>",
            "  <key>KeepAlive</key><true/>",
            f"  <key>StandardOutPath</key><string>{xml_escape.escape(log_file)}</string>",
            f"  <key>StandardErrorPath</key><string>{xml_escape.escape(log_file)}</string>",
            "</dict>",
            "</plist>",
            "",
        ]
    )


def build_autostart_plan(
    *,
    role: str = "console",
    data_dir: Path,
    host: str = "127.0.0.1",
    port: int | None = None,
    python_exe: str = "",
    startup_dir: Path | None = None,
    repo_root: Path | None = None,
    platform_override: str = "",
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """构造无管理员权限跨平台自启计划与渲染产物（纯计算、不落盘；非回环前置校验）。"""
    clean_role = _clean_role(role)
    plat = _detect_platform(platform_override)
    clean_host = _clean_host(host)
    eff_port = DEFAULT_ROLE_PORTS[clean_role] if port is None else int(port)
    try:
        fde_http_app.validate_port(eff_port)
    except ValueError as exc:
        raise AutostartError("invalid_port", str(exc)) from exc
    if eff_port <= 0:
        raise AutostartError("invalid_port", "自启端口必须为 1–65535")

    non_loopback = not portal_exposure_guard.is_loopback_host(clean_host)
    if non_loopback:
        if clean_role == "console":
            raise AutostartError("unsafe_host", "内部工作台自启仅允许绑定回环地址（127.0.0.1 / localhost / ::1）")
        exp_rep = portal_exposure_guard.validate_portal_exposure_config(
            clean_host,
            portal_only=True,
            allow_portal_non_loopback_flag=True,
            env=env,
        )
        if not exp_rep["ok"]:
            raise AutostartError(
                "portal_exposure_unconfigured",
                "非回环门户自启前必须配齐 TLS/Secure Cookie/Host/Origin 安全前提：" + "；".join(exp_rep["errors"]),
            )

    py = _validate_path_no_control_chars(str(python_exe or sys.executable).strip(), "python_exe")
    resolved_data = Path(data_dir).resolve()
    target_startup = Path(startup_dir).resolve() if startup_dir is not None else _default_startup_dir(plat)
    watchdog_path = resolved_data / "autostart" / f"bandi_watchdog_{clean_role}.py"
    launcher_path = target_startup / _launcher_filename(plat, clean_role)
    enabled_link_path = (
        str(target_startup / "default.target.wants" / launcher_path.name) if plat == "linux" else ""
    )

    watchdog_src = _render_watchdog_script(
        role=clean_role,
        python_exe=py,
        data_dir=resolved_data,
        host=clean_host,
        port=eff_port,
        repo_root=repo_root,
        portal_non_loopback=non_loopback,
    )
    if plat == "windows":
        launcher_src = _render_windows_vbs(py, watchdog_path)
    elif plat == "darwin":
        launcher_src = _render_launchd_plist(clean_role, py, watchdog_path, resolved_data, repo_root)
    else:
        launcher_src = _render_systemd_user_unit(clean_role, py, watchdog_path, resolved_data, repo_root)

    return {
        "schema_version": "bandi-user-autostart/1.0",
        "role": clean_role,
        "platform": plat,
        "requires_admin": False,
        "host": clean_host,
        "port": eff_port,
        "data_dir": str(resolved_data),
        "watchdog_path": str(watchdog_path),
        "launcher_path": str(launcher_path),
        "enabled_link_path": enabled_link_path,
        "launcher_is_ascii": launcher_src.isascii(),
        "watchdog_content": watchdog_src,
        "launcher_content": launcher_src,
    }


def install_autostart(
    *,
    role: str = "console",
    data_dir: Path,
    host: str = "127.0.0.1",
    port: int | None = None,
    python_exe: str = "",
    startup_dir: Path | None = None,
    repo_root: Path | None = None,
    platform_override: str = "",
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """幂等安装用户级开机自启与看门狗（零管理员权限、零明文密钥；Linux 同步建立 wants 启用项）。"""
    plan = build_autostart_plan(
        role=role,
        data_dir=data_dir,
        host=host,
        port=port,
        python_exe=python_exe,
        startup_dir=startup_dir,
        repo_root=repo_root,
        platform_override=platform_override,
        env=env,
    )
    wants_enabled = False
    if not dry_run:
        wd_path = Path(plan["watchdog_path"])
        lc_path = Path(plan["launcher_path"])
        wd_path.parent.mkdir(parents=True, exist_ok=True)
        lc_path.parent.mkdir(parents=True, exist_ok=True)
        wd_path.write_text(plan["watchdog_content"], encoding="utf-8")
        lc_enc = "ascii" if plan["platform"] == "windows" else "utf-8"
        lc_path.write_text(plan["launcher_content"], encoding=lc_enc)
        if plan["platform"] == "linux" and plan["enabled_link_path"]:
            wants_p = Path(plan["enabled_link_path"])
            wants_p.parent.mkdir(parents=True, exist_ok=True)
            if wants_p.exists() or wants_p.is_symlink():
                wants_p.unlink()
            try:
                wants_p.symlink_to(lc_path)
                wants_enabled = True
            except OSError:
                # Windows 模拟 Linux 单元测试无软链权限时写入同内容启用副本，保持跨平台可测
                wants_p.write_text(plan["launcher_content"], encoding="utf-8")
                wants_enabled = True
    return {
        "ok": True,
        "action": "dry_run" if dry_run else "installed",
        "role": plan["role"],
        "platform": plan["platform"],
        "requires_admin": False,
        "host": plan["host"],
        "port": plan["port"],
        "watchdog_path": plan["watchdog_path"],
        "launcher_path": plan["launcher_path"],
        "enabled_link_path": plan["enabled_link_path"],
        "systemd_wants_enabled": wants_enabled,
        "launcher_is_ascii": plan["launcher_is_ascii"],
    }


def uninstall_autostart(
    *,
    role: str = "console",
    data_dir: Path,
    startup_dir: Path | None = None,
    platform_override: str = "",
) -> dict[str, Any]:
    """仅移除用户级自启入口与 wants 启用链接，绝不删除 data_dir、看门狗脚本或日志数据。"""
    clean_role = _clean_role(role)
    plat = _detect_platform(platform_override)
    target_startup = Path(startup_dir).resolve() if startup_dir is not None else _default_startup_dir(plat)
    launcher_path = target_startup / _launcher_filename(plat, clean_role)
    removed = False
    if launcher_path.is_file() or launcher_path.is_symlink():
        launcher_path.unlink()
        removed = True
    wants_removed = False
    if plat == "linux":
        wants_p = target_startup / "default.target.wants" / launcher_path.name
        if wants_p.exists() or wants_p.is_symlink():
            wants_p.unlink()
            wants_removed = True
    return {
        "ok": True,
        "action": "uninstalled",
        "role": clean_role,
        "platform": plat,
        "requires_admin": False,
        "launcher_path": str(launcher_path),
        "removed": removed,
        "wants_removed": wants_removed,
        "data_preserved": True,
    }


def autostart_status(
    *,
    role: str = "console",
    data_dir: Path,
    startup_dir: Path | None = None,
    platform_override: str = "",
) -> dict[str, Any]:
    clean_role = _clean_role(role)
    plat = _detect_platform(platform_override)
    resolved_data = Path(data_dir).resolve()
    target_startup = Path(startup_dir).resolve() if startup_dir is not None else _default_startup_dir(plat)
    launcher_path = target_startup / _launcher_filename(plat, clean_role)
    watchdog_path = resolved_data / "autostart" / f"bandi_watchdog_{clean_role}.py"
    pid_path = resolved_data / "autostart" / f"bandi_{clean_role}.watchdog.pid"
    if plat == "linux":
        wants_p = target_startup / "default.target.wants" / launcher_path.name
        enabled = launcher_path.is_file() and (wants_p.exists() or wants_p.is_symlink())
    else:
        enabled = launcher_path.is_file()
    return {
        "ok": True,
        "role": clean_role,
        "platform": plat,
        "requires_admin": False,
        "installed": enabled,
        "launcher_present": launcher_path.is_file(),
        "watchdog_present": watchdog_path.is_file(),
        "launcher_path": str(launcher_path),
        "watchdog_path": str(watchdog_path),
        "pid_file_present": pid_path.is_file(),
    }


LEGACY_WINDOWS_STARTUP_FILES: tuple[str, ...] = (
    "bandi-feishu-gateway.vbs",
    "bandi-daily-report.vbs",
    "bandi-m1.vbs",
)


def cleanup_legacy_windows_autostart(*, startup_dir: Path | None = None) -> dict[str, Any]:
    """受控清理旧 install_autostart.ps1 遗留的 3 枚 Windows Startup .vbs 启动器（绝不删日志与数据目录）。"""
    target_startup = Path(startup_dir).resolve() if startup_dir is not None else _default_startup_dir("windows")
    removed_files: list[str] = []
    for fname in LEGACY_WINDOWS_STARTUP_FILES:
        cand = target_startup / fname
        if cand.is_file() or cand.is_symlink():
            cand.unlink()
            removed_files.append(fname)
    return {
        "ok": True,
        "action": "cleanup_legacy",
        "role": "legacy",
        "platform": "windows",
        "requires_admin": False,
        "startup_dir": str(target_startup),
        "launcher_path": str(target_startup),
        "removed_files": removed_files,
        "removed_count": len(removed_files),
        "data_preserved": True,
    }


__all__ = [
    "AUTOSTART_ROLES",
    "SUPPORTED_PLATFORMS",
    "DEFAULT_ROLE_PORTS",
    "LEGACY_WINDOWS_STARTUP_FILES",
    "AutostartError",
    "build_autostart_plan",
    "install_autostart",
    "uninstall_autostart",
    "autostart_status",
    "cleanup_legacy_windows_autostart",
]
