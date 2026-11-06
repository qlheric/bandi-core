"""网关的**日志轮转**与**开机常驻安装脚本** —— 单测（TASK-028 / T11f）。

对应任务书 §2.4 的 5 条：

| # | 用例 | 覆盖 |
|---|------|------|
| 1 | 小于阈值不动；超过 ⇒ 生成 `.1` 且原文件清空 | §2.4-1 |
| 2 | `.1` 已存在时再轮转 ⇒ **覆盖** `.1`（只保一份） | §2.4-2 |
| 3 | `--log-file` 给了 ⇒ 日志写文件而非 stdout | §2.4-3 |
| 4 | install 脚本生成 vbs 内容含正确 repo 路径（干跑，不真写 Startup） | §2.4-4 |
| 5 | `-Action status` 未安装 ⇒ 输出「未安装」且 **exit code 非 0** | §2.4-5 |

**红线**

* **不真写 Startup 目录** —— 测试用 `-StartupDir` 指向 `tmp_path`
  ⇒ 真机安装由脑侧做（本文件**不碰真 Startup**）；
* **不启动真网关** —— 只测纯函数（`_rotate_if_needed`）与日志 handler；
* **不联网** —— 全程零网络。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"

#: 安装脚本（PowerShell）。
INSTALL_PS1 = SCRIPTS / "install_autostart.ps1"

#: 看门狗模板（仓里的真相源）。
WATCHDOG_TEMPLATE = SCRIPTS / "feishu_watchdog.cmd"


def _load_gateway():
    """按文件路径加载 `scripts/feishu_gateway.py`（`scripts/` 不是包）。"""
    path = SCRIPTS / "feishu_gateway.py"
    spec = importlib.util.spec_from_file_location("_t11f_feishu_gateway", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gw = _load_gateway()


# ────────────────────────── PowerShell / cmd 辅助 ──────────────────────────


def _pwsh() -> str:
    """找 pwsh / powershell（找不到就跳过 —— 本机必有，但测试不该因此误报红）。"""
    for name in ("pwsh", "powershell"):
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if not directory:
                continue
            candidate = Path(directory) / (name + ".exe")
            if candidate.is_file():
                return str(candidate)
    pytest.skip("本机没有 pwsh / powershell")


def _run_install(
    args: list[str], *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """跑 install 脚本，拿真实退出码与输出。

    **编码**：脚本自己把 `[Console]::OutputEncoding` 设成 UTF-8 ⇒ 这里按
    UTF-8 收；`errors="replace"` 兜底（万一是 GBK 也不该炸掉整条用例）。

    **env**：需要证明"没写默认 Startup"时，传一个把 `APPDATA` 指到
    `tmp_path` 的环境 ⇒ 默认路径也落进沙箱，测试与环境无关
    （2026-11-06：真机安装后这三条会误红，因为断言"真 Startup 没有 vbs"
    在**合法安装**之后必假）。
    """
    return subprocess.run(
        [_pwsh(), "-NoProfile", "-File", str(INSTALL_PS1), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def _sandbox_env(tmp_path: Path) -> dict[str, str]:
    """把 `APPDATA` 指到 tmp ⇒ 默认 Startup 路径也进沙箱（测试不许碰真 Startup）。"""
    appdata = tmp_path / "appdata"
    (appdata / "Microsoft/Windows/Start Menu/Programs/Startup").mkdir(parents=True)
    return {**os.environ, "APPDATA": str(appdata)}


def _sandbox_startup_vbs(tmp_path: Path) -> Path:
    return (
        tmp_path
        / "appdata/Microsoft/Windows/Start Menu/Programs/Startup"
        / "bandi-feishu-gateway.vbs"
    )


# ──────────────────── 1. 轮转：小于阈值不动 / 超过 ⇒ 清空原文件 ────────────────────


def test_rotate_below_threshold_leaves_file_untouched(tmp_path: Path) -> None:
    """§2.4-1 前半：文件**小于**阈值 ⇒ 什么都不动（不生成 `.1`）。"""
    log = tmp_path / "feishu-gateway.log"
    log.write_text("短日志\n", encoding="utf-8")

    rotated = gw._rotate_if_needed(log, 1024)

    assert rotated is False
    assert log.read_text(encoding="utf-8") == "短日志\n"
    assert not (tmp_path / "feishu-gateway.log.1").exists()


def test_rotate_over_threshold_creates_dot_one_and_truncates_original(tmp_path: Path) -> None:
    """§2.4-1 后半：超过阈值 ⇒ 生成 `.1`（**内容是老日志**）且**原文件被清空**。"""
    log = tmp_path / "feishu-gateway.log"
    payload = "大日志" * 500
    log.write_text(payload, encoding="utf-8")
    assert log.stat().st_size > 1024

    rotated = gw._rotate_if_needed(log, 1024)

    assert rotated is True
    backup = tmp_path / "feishu-gateway.log.1"
    assert backup.exists(), "超阈值 ⇒ 必须有 .1"
    assert backup.read_text(encoding="utf-8") == payload, ".1 里该是老日志的原文"
    assert log.exists(), "原文件不许消失（看门狗的 >> 重定向还要用它）"
    assert log.stat().st_size == 0, "原文件该被清空"


# ──────────────────── 2. `.1` 已存在 ⇒ 覆盖（只保一份）────────────────────


def test_rotate_overwrites_existing_dot_one_and_keeps_only_one_backup(tmp_path: Path) -> None:
    """§2.4-2：`.1` 已存在时再轮转 ⇒ **覆盖**它（**只留一份**，不留 `.2`）。"""
    log = tmp_path / "feishu-gateway.log"
    backup = tmp_path / "feishu-gateway.log.1"

    # 第一轮：造出 `.1`。
    log.write_text("第一轮" * 500, encoding="utf-8")
    assert gw._rotate_if_needed(log, 1024) is True
    assert backup.exists()

    # 第二轮：`.1` 已存在 ⇒ 覆盖。
    log.write_text("第二轮" * 500, encoding="utf-8")
    assert gw._rotate_if_needed(log, 1024) is True

    assert backup.read_text(encoding="utf-8").startswith("第二轮"), ".1 该被新一轮覆盖"
    assert not (tmp_path / "feishu-gateway.log.2").exists(), "只留一份 .1"
    assert log.stat().st_size == 0


def test_rotate_missing_file_is_noop(tmp_path: Path) -> None:
    """口径补充：文件不存在 ⇒ 不轮转、不报错（不许炸）。"""
    log = tmp_path / "nope.log"
    assert gw._rotate_if_needed(log, 1024) is False
    assert not (tmp_path / "nope.log.1").exists()


# ──────────────────── 3. `--log-file` ⇒ 日志写文件而非 stdout ────────────────────


def test_build_logger_with_log_file_writes_to_file_not_stdout(tmp_path: Path) -> None:
    """§2.4-3：给了日志文件 ⇒ 日志**进文件**（不是只进 stdout）。"""
    log = tmp_path / "feishu-gateway.log"
    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    try:
        logger = gw.build_logger("INFO", log, 1024)
        logger.info("落文件的一行")
        for handler in root.handlers:
            handler.flush()
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)

    assert log.exists(), "日志文件该被建出来"
    text = log.read_text(encoding="utf-8")
    assert "落文件的一行" in text, f"日志内容该在文件里：{text!r}"
    assert "INFO" in text


def test_build_logger_without_log_file_keeps_stdout_behaviour() -> None:
    """§2.4-3 的另一半：**不给**日志文件 ⇒ 保持既有 stdout 行为（不许改）。

    **怎么断言「走 stdout」**：不看 `capsys`（`logging.basicConfig` 的
    StreamHandler 抓的是**当时的** `sys.stderr`，pytest 的 `capsys` 抓不到）。
    改为**检查 root 上确实有 `StreamHandler`**（那正是 stdout/stderr 行为）
    且**没有**写到真实文件的 handler（不许偷偷落文件）。
    """
    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    try:
        gw.build_logger("INFO", None, 1024)
        handlers = root.handlers[:]
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)

    assert handlers, "没给 --log-file ⇒ 该照旧配好日志"
    assert any(isinstance(h, logging.StreamHandler) for h in handlers), (
        f"该是 StreamHandler（stdout 行为）：{handlers}"
    )
    # **不许**写到真实文件。
    # （pytest 的 logging 插件自带一个指向 `nul` 的 FileHandler ⇒ 排除掉。）
    real_file_handlers = [
        h for h in handlers
        if isinstance(h, logging.FileHandler)
        and "nul" not in str(getattr(h, "baseFilename", "")).lower()
    ]
    assert not real_file_handlers, (
        f"没给 --log-file ⇒ **不许**写文件：{real_file_handlers}"
    )


def test_cli_start_accepts_log_file_and_log_max_bytes() -> None:
    """§2.4-3（续）：CLI 上 `--log-file` / `--log-max-bytes` 确实存在且可解析。"""
    parser = gw.build_parser()
    args = parser.parse_args(
        ["start", "--log-file", "var/x.log", "--log-max-bytes", "1234"]
    )
    assert args.log_file == "var/x.log"
    assert args.log_max_bytes == 1234

    # 缺省 ⇒ 不落文件、阈值 5MB。
    args_default = parser.parse_args(["start"])
    assert args_default.log_file == ""
    assert args_default.log_max_bytes == gw.DEFAULT_LOG_MAX_BYTES == 5 * 1024 * 1024


def test_sdk_logger_is_adopted_only_when_log_file_given(tmp_path: Path) -> None:
    """§2.4-3（续）：落文件时 SDK 的 logger 也收进 root（`connected to wss://` 那行）。

    **为什么这条重要**：判据 3「重启后重新连上」要抓的就是 SDK 那行 ⇒
    它不进日志文件 ⇒ 核验就没得抓。

    **另一头**：stdout 那一路**不许**动 SDK 的既有 handler
    （既有 stdout 行为一个字都不许变）。
    """
    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    sdk = logging.getLogger("Lark")
    old_sdk_handlers = sdk.handlers[:]
    old_propagate = sdk.propagate
    try:
        # 装一个**替身** handler 当作 SDK 的 stdout handler。
        # （SDK 的 handler 是 `import lark_oapi` 时挂上的**全局状态** ⇒
        #   别的用例跑过之后它可能早被清掉 ⇒ 这里自备一个，才与执行顺序无关。）
        stub = logging.StreamHandler()
        sdk.handlers = [stub]
        sdk.propagate = True

        # ① stdout 那一路：**不许**动 SDK 的既有 handler。
        gw.build_logger("INFO", None, 1024)
        assert sdk.handlers == [stub], "stdout 那一路**不许**动 SDK 的既有 handler"

        # ② 落文件那一路：清掉 SDK 的 stdout handler，让它 propagate 到 root。
        gw.build_logger("INFO", tmp_path / "t11f-sdk.log", 1024)
        assert not sdk.handlers, "落文件那一路该清掉 SDK 的 stdout handler"
        assert sdk.propagate is True, "SDK 的日志该 propagate 到 root（⇒ 进文件）"
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)
        sdk.handlers = old_sdk_handlers
        sdk.propagate = old_propagate


# ──────────────────── 4. install 脚本：干跑出正确的 VBS 内容 ────────────────────


def test_install_dryrun_prints_vbs_with_correct_paths(tmp_path: Path) -> None:
    """§2.4-4：**干跑**（不写任何文件）⇒ 打印的 VBS 含正确的仓路径与 watchdog 路径。"""
    proc = _run_install(["-Action", "dryrun"], env=_sandbox_env(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout

    assert str(REPO_ROOT) in out, f"dryrun 输出里该有仓根 {REPO_ROOT}：\n{out}"
    assert "feishu_watchdog.cmd" in out
    assert "WScript.Shell" in out, "VBS 该用 WScript.Shell 起 watchdog"
    # 隐藏窗口（0 = SW_HIDE）⇒ 不许开机弹黑窗。
    assert '", 0, False' in out, "VBS 该隐藏窗口（Run 的第二参为 0）"
    # **不许真写 Startup**（沙箱里的默认路径也不许有 vbs）—— dryrun 只打印。
    assert not _sandbox_startup_vbs(tmp_path).exists(), "dryrun **不许**写 Startup 目录"


def test_install_writes_vbs_and_watchdog_to_target_dirs(tmp_path: Path) -> None:
    """§2.4-4（续）：真装到**临时目录** ⇒ VBS 与 watchdog 都写出来，路径正确。

    * `-StartupDir` / `-Watchdog` 都指到 `tmp_path` ⇒ **不碰真 Startup**；
    * VBS 里含正确的 watchdog 绝对路径 ⇒ 装了就能用。
    """
    startup = tmp_path / "startup"
    startup.mkdir()
    watchdog = tmp_path / "feishu_watchdog.cmd"

    proc = _run_install(
        [
            "-Action", "install",
            "-StartupDir", str(startup),
            "-Watchdog", str(watchdog),
        ],
        env=_sandbox_env(tmp_path),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    vbs = startup / "bandi-feishu-gateway.vbs"
    assert vbs.is_file(), f"该生成 VBS：{proc.stdout}{proc.stderr}"
    vbs_text = vbs.read_text(encoding="utf-8")
    assert str(watchdog) in vbs_text, "VBS 该指向 watchdog 的绝对路径"
    assert "WScript.Shell" in vbs_text

    assert watchdog.is_file(), "该生成 watchdog"
    wd_text = watchdog.read_text(encoding="utf-8")
    assert str(REPO_ROOT) in wd_text, "watchdog 该 cd 到仓根"
    assert "__REPO__" not in wd_text, "占位符该被替换掉"
    assert "__LOGFILE__" not in wd_text
    assert "python.exe" in wd_text, "watchdog 该用本仓 venv 的 python"

    # 默认 Startup（沙箱里的）**没被碰**。
    assert not _sandbox_startup_vbs(tmp_path).exists(), "测试**不许**写默认 Startup 目录"


def test_install_is_idempotent(tmp_path: Path) -> None:
    """口径补充：重复 install **幂等**（跑两次都成功，产物一致）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    watchdog = tmp_path / "feishu_watchdog.cmd"
    args = [
        "-Action", "install",
        "-StartupDir", str(startup),
        "-Watchdog", str(watchdog),
    ]

    first = _run_install(args)
    assert first.returncode == 0, first.stdout + first.stderr
    vbs_text = (startup / "bandi-feishu-gateway.vbs").read_text(encoding="utf-8")
    wd_text = watchdog.read_text(encoding="utf-8")

    second = _run_install(args)
    assert second.returncode == 0, second.stdout + second.stderr
    assert (startup / "bandi-feishu-gateway.vbs").read_text(encoding="utf-8") == vbs_text
    assert watchdog.read_text(encoding="utf-8") == wd_text


def test_uninstall_removes_vbs_but_keeps_watchdog(tmp_path: Path) -> None:
    """口径补充：uninstall 只删 VBS，**watchdog 与日志保留**（数据不删）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    watchdog = tmp_path / "feishu_watchdog.cmd"
    install_args = [
        "-StartupDir", str(startup),
        "-Watchdog", str(watchdog),
    ]
    assert _run_install(["-Action", "install", *install_args]).returncode == 0

    proc = _run_install(["-Action", "uninstall", *install_args])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (startup / "bandi-feishu-gateway.vbs").exists(), "VBS 该被删"
    assert watchdog.is_file(), "watchdog 该保留（不许顺手删数据）"


def test_watchdog_template_is_pure_ascii() -> None:
    """看门狗模板：**纯 ASCII**（cmd 用系统 ANSI 码页读 ⇒ 中文会被当命令执行）。

    **真机踩过**（2026-11-06）：UTF-8 写的中文注释被 cmd 解成乱码，
    cmd 接着把乱码行**当命令执行** ⇒ 报一堆 "is not recognized"，
    循环直接崩。⇒ 模板只许 ASCII。
    """
    raw = WATCHDOG_TEMPLATE.read_bytes()
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, f"看门狗模板含非 ASCII 字节：{non_ascii[:20]}"
    assert b"\t" not in raw, "别用制表符（cmd 里是分隔符）"


def test_watchdog_template_contains_placeholder_and_reconnect_loop() -> None:
    """看门狗模板：占位符齐全 + 有「退出 ⇒ 5 秒后重启」的循环。"""
    text = WATCHDOG_TEMPLATE.read_text(encoding="ascii")
    for placeholder in (
        "__REPO__",
        "__PYTHON__",
        "__GATEWAY__",
        "__LOGFILE__",
        "__LOGDIR__",
        "__MAXBYTES__",
    ):
        assert placeholder in text, f"模板缺占位符 {placeholder}"

    assert ":loop" in text and "goto loop" in text, "看门狗该是无限循环"
    assert "restart in 5s" in text, "该打一行「网关退出、5 秒后重启」"
    # 延时：**不许**用裸 `timeout`（Git Bash 的 PATH 里是 GNU 版 ⇒ /t 不认）。
    assert "ping.exe" in text, "该用 ping -n 6 延时（timeout 在 Git Bash 下不可靠）"
    assert "\ntimeout " not in text, "不许用裸 timeout"
    # 轮转：只留一份 `.1`。
    assert ".1" in text and "del /q" in text, "轮转该覆盖旧的 .1"


def test_install_script_does_not_need_admin() -> None:
    """口径补充：脚本的**可执行语句**里不许有要管理员的动作。

    真机依据：`schtasks /Create ONLOGON` 实测 Access denied ⇒ 本单走用户级
    Startup 目录 ⇒ **只写用户自己的目录**。

    **为什么只看可执行语句**：注释里当然可以写「为什么不用 schtasks」，
    连注释一起断言 ⇒ 会把**正确的说明**判成违规。
    """
    text = INSTALL_PS1.read_text(encoding="utf-8")
    code_lines = [
        line.split("#", 1)[0]
        for line in text.splitlines()
        if not line.lstrip().startswith("#")
    ]
    code = "\n".join(code_lines).lower()
    assert "schtasks" not in code, "不许用 schtasks（要管理员）"
    assert "runas" not in code, "不许提权运行"
    assert "start menu\\programs\\startup" in code, "该写用户级 Startup 目录"


# ──────────────────── 5. `-Action status` 未安装 ⇒ 明确 + 非 0 退出 ────────────────────


def test_status_when_not_installed_reports_not_installed_and_exits_nonzero(
    tmp_path: Path,
) -> None:
    """§2.4-5：未安装 ⇒ 输出「未安装」且 **exit code 非 0**（不许假绿）。"""
    startup = tmp_path / "startup"
    startup.mkdir()

    proc = _run_install(
        ["-Action", "status", "-StartupDir", str(startup)], env=_sandbox_env(tmp_path)
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, f"未安装 ⇒ 退出码该非 0，实际 {proc.returncode}：\n{combined}"
    assert "未安装" in combined, f"输出该说「未安装」：\n{combined}"
    # 默认 Startup（沙箱里的）**没被碰**。
    assert not _sandbox_startup_vbs(tmp_path).exists(), "测试**不许**写默认 Startup 目录"


def test_status_when_installed_exits_zero(tmp_path: Path) -> None:
    """口径补充：装好了 ⇒ status exit 0（与「未安装」的非 0 区分开）。"""
    startup = tmp_path / "startup"
    startup.mkdir()
    watchdog = tmp_path / "feishu_watchdog.cmd"
    common = ["-StartupDir", str(startup), "-Watchdog", str(watchdog)]
    assert _run_install(["-Action", "install", *common]).returncode == 0

    proc = _run_install(["-Action", "status", *common])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "未安装" not in combined, combined
