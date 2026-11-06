"""M1 **自启 + 看门狗**的单测（TASK-037 / T13-2b）。

对应任务书 §2.4 的 6 条 + 口径补充：

| # | 用例 | 覆盖 |
|---|------|------|
| 1 | 渲染后的 `m1_watchdog.cmd`：**无占位符残留** + 含 pwsh / serve / 日志路径 | §2.4-1 |
| 2 | 模板与渲染文件里**都不出现** `timeout /t`（本机坑，见 T11f） | §2.4-2 |
| 3 | `m1_serve.ps1` 含 `--port=`、`--data-dir=`、`RunApiServer`、classpath 缓存路径 | §2.4-3 |
| 4 | status：沙箱 APPDATA 未安装 ⇒ 非 0；装好 ⇒ 0 且报**三项** | §2.4-4 |
| 5 | dryrun 输出**三项** vbs 路径 | §2.4-5 |
| 6 | `-DataDir` 缺省为 `var\\m1-r2`（**不许**改成 `%TEMP%`） | §2.4-6 |
| 7 | M1 看门狗模板 + 渲染文件**纯 ASCII**（cmd 用系统 ANSI 码页读 ⇒ 中文会被当命令执行） | 口径 |
| 8 | Startup 的 M1 VBS 指向 **M1 看门狗**（不是裸的 serve 脚本） | 口径 |
| 9 | uninstall 删**三项** VBS，但看门狗与日志保留 | 口径 |
| 10 | install **幂等**（重复装结果一致） | 口径 |
| 11 | M1 看门狗是**无限循环**（退出 ⇒ 5 秒后重启） | 口径 |
| 12 | **真杀真愈**（慢测试，默认跳过；`BANDI_RUN_SLOW=1` 才跑） | 判据 3 的自动化版 |

**红线**

* **不真写 Startup 目录** —— 测试用 `-StartupDir` 指向 `tmp_path`
  ⇒ 真机安装由脑侧做（本文件**不碰真 Startup**）；
* **不真起 Java / 不连真 M1** —— 慢测试用**假 serve 脚本**（只 `sleep` 的 python）；
* **零网络**。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"

#: 安装脚本（PowerShell）。
INSTALL_PS1 = SCRIPTS / "install_autostart.ps1"

#: M1 前台启动器（看门狗的子进程）。
M1_SERVE_PS1 = SCRIPTS / "m1_serve.ps1"

#: M1 看门狗模板（仓里的真相源，T13-2b）。
M1_WATCHDOG_TEMPLATE = SCRIPTS / "m1_watchdog.cmd"

#: 看门狗重启标记（日志里那一行；模板与测试必须**字面一致**）。
RESTART_MARKER = "m1-watchdog: serve exited"


# ────────────────────────── PowerShell 辅助 ──────────────────────────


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


def _install_paths(tmp_path: Path) -> dict[str, str]:
    """一套**全在沙箱里**的安装路径参数（不碰真 Startup、不碰真 var/）。"""
    startup = tmp_path / "startup"
    startup.mkdir(exist_ok=True)
    return {
        "-StartupDir": str(startup),
        "-Watchdog": str(tmp_path / "feishu_watchdog.cmd"),
        "-DailyWatchdog": str(tmp_path / "daily_watchdog.cmd"),
        "-DailyCmd": str(tmp_path / "daily_report.cmd"),
        "-M1Watchdog": str(tmp_path / "m1_watchdog.cmd"),
        "-M1Serve": str(tmp_path / "m1_serve.ps1"),
        "-LogFile": str(tmp_path / "feishu-gateway.log"),
        "-DailyLog": str(tmp_path / "daily-report.log"),
        "-M1Log": str(tmp_path / "m1-server.log"),
    }


def _arglist(paths: dict[str, str]) -> list[str]:
    """把参数字典摊成 CLI 参数列表。"""
    out: list[str] = []
    for key, value in paths.items():
        out.extend([key, value])
    return out


def _executable_lines(text: str) -> list[str]:
    """只留**可执行行**（去掉 `rem` 注释与空行）。

    **为什么**：注释里当然可以写「为什么不用 timeout」，连注释一起断言
    ⇒ 会把**正确的说明**判成违规（同 T11f 现有口径）。
    """
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("rem ") or stripped.lower() == "rem":
            continue
        out.append(stripped)
    return out


def _powershell_code_lines(text: str) -> list[str]:
    """只留 PowerShell 的**可执行行**（去掉 `#` 注释与空行）。

    **为什么**：PowerShell 的注释是 `#` 开头；注释里可以写「为什么不用
    %TEMP%」这类说明 —— 连注释一起断言 ⇒ 把正确的说明判成违规。
    """
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        out.append(stripped)
    return out


def _command_words(line: str) -> list[str]:
    """从一行 cmd 里取出**命令词**（`timeout` / `timeout.exe`）。

    **为什么**：路径里可能**恰好**含 "timeout"（pytest 的 `tmp_path` 目录名
    就叫 `test_no_timeout_switch_in_temp0`）⇒ 只看整行会误伤。
    只看**命令词**才是「有没有用 timeout 这个命令」。
    """
    words = re.findall(r'"[^"]*"|\S+', line)
    for word in words:
        bare = word.strip('"').replace("/", "\\").split("\\")[-1].lower()
        if bare in ("timeout", "timeout.exe"):
            return [bare]
    return []


# ──────────────────── 1. 渲染：占位符清干净 + 内容对 ────────────────────


def test_rendered_m1_watchdog_has_no_placeholders_and_correct_paths(
    tmp_path: Path,
) -> None:
    """§2.4-1：渲染出的 `m1_watchdog.cmd` **无占位符残留**，且含
    pwsh / serve 脚本 / 日志路径。
    """
    paths = _install_paths(tmp_path)
    proc = _run_install(["-Action", "install", *_arglist(paths)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    wd = tmp_path / "m1_watchdog.cmd"
    assert wd.is_file(), f"该渲染出 M1 看门狗：\n{proc.stdout}{proc.stderr}"
    text = wd.read_text(encoding="ascii")

    # ① 占位符**一个都不许残留**。
    leftovers = sorted(set(re.findall(r"__[A-Z_]+__", text)))
    assert not leftovers, f"占位符残留：{leftovers}\n{text}"

    # ② 内容对：pwsh 可执行文件、serve 脚本、日志路径。
    assert "pwsh" in text.lower(), f"该用 pwsh 拉起 M1：\n{text}"
    assert str(tmp_path / "m1_serve.ps1") in text, (
        f"该指向 M1 前台启动器：\n{text}"
    )
    assert str(tmp_path / "m1-server.log") in text, f"该把日志写进 M1 日志文件：\n{text}"
    assert "-NoProfile" in text, "该用 -NoProfile 起 pwsh（别吃用户 profile）"


def test_m1_watchdog_template_keeps_placeholders_and_loop() -> None:
    """口径补充：模板里占位符齐全 + 有「退出 ⇒ 5 秒后重启」的无限循环。"""
    text = M1_WATCHDOG_TEMPLATE.read_text(encoding="ascii")
    for placeholder in ("__PWSH__", "__SERVE__", "__LOG__"):
        assert placeholder in text, f"模板缺占位符 {placeholder}"

    assert ":loop" in text and "goto loop" in text, "M1 看门狗该是无限循环"
    assert "restart in 5s" in text, "该打一行「M1 退出、5 秒后重启」"
    assert RESTART_MARKER in text, "该有重启标记那一行"
    # 延时用 ping（timeout 在 Git Bash 下不可靠 —— 见 T11f）。
    assert "ping.exe" in text, "该用 ping -n 6 延时"


# ──────────────────── 2. 模板与渲染文件都不许用 `timeout` 命令 ───────────


def test_no_timeout_command_in_template_or_rendered_file(tmp_path: Path) -> None:
    """§2.4-2：模板与渲染文件的**可执行行**里**都不许调用 `timeout`**。

    **本机坑（T11f）**：Git Bash 的 PATH 里 `timeout` 是 GNU coreutils 版
    ⇒ 它不认 `/t` ⇒ 延时变成空转（循环狂刷）。

    **只看可执行行 + 命令词**：
    * 注释里当然可以写「为什么不用 timeout」，连注释一起断言
      ⇒ 会把**正确的说明**判成违规；
    * 路径里可能恰好含 "timeout"（pytest 的 tmp 目录名就带这词）
      ⇒ 只看整行会误伤。
    """
    paths = _install_paths(tmp_path)
    proc = _run_install(["-Action", "install", *_arglist(paths)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    template_text = M1_WATCHDOG_TEMPLATE.read_text(encoding="ascii")
    rendered_text = (tmp_path / "m1_watchdog.cmd").read_text(encoding="ascii")

    for label, text in (
        ("模板", template_text),
        ("渲染文件", rendered_text),
    ):
        code_lines = _executable_lines(text)
        for line in code_lines:
            assert not _command_words(line), (
                f"{label}里不许调用 timeout 命令"
                f"（本机会被 GNU coreutils 接管）：{line}"
            )
        # `/t` 开关同样不许出现在**可执行行**里（注释里可以解释为什么不用它）。
        code = "\n".join(code_lines).lower()
        assert "/t " not in code, f"{label}的可执行行里不许出现 /t 开关"
    # 正确的延时手段在。
    assert "ping.exe" in template_text and "ping.exe" in rendered_text


# ──────────────────── 3. m1_serve.ps1 的关键行 ────────────────────


def test_m1_serve_script_has_required_arguments_and_classpath_cache() -> None:
    """§2.4-3：`m1_serve.ps1` 含 `--port=`、`--data-dir=`、`RunApiServer`、
    classpath 缓存路径。
    """
    text = M1_SERVE_PS1.read_text(encoding="utf-8")
    assert "RunApiServer" in text, "该跑 M1 的 RunApiServer"
    assert "--port=" in text, "该显式传 --port="
    assert "--data-dir=" in text, "该显式传 --data-dir="
    assert "m1-classpath.txt" in text, "该用 classpath 缓存（var\\m1-classpath.txt）"
    assert "dependency:build-classpath" in text, "该用 Maven 算 classpath"
    assert "agentrun.controlplane.http.RunApiServer" in text, "该用全限定主类名"


# ──────────────────── 4. status：未安装非 0 / 装好 0 ────────────────────


def test_status_not_installed_exits_nonzero_and_installed_exits_zero(
    tmp_path: Path,
) -> None:
    """§2.4-4：未安装 ⇒ 输出「未安装」且 **exit code 非 0**；装好 ⇒ **0**。

    沙箱：`APPDATA` 与 `-StartupDir` 都指到 `tmp_path` ⇒ **不碰真 Startup**。
    """
    paths = _install_paths(tmp_path)
    args = _arglist(paths)

    proc = _run_install(["-Action", "status", *args], env=_sandbox_env(tmp_path))
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, f"未安装 ⇒ 退出码该非 0：\n{combined}"
    assert "未安装" in combined, combined

    assert _run_install(["-Action", "install", *args]).returncode == 0
    proc = _run_install(["-Action", "status", *args])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "未安装" not in combined, combined


def test_status_reports_all_three_chains(tmp_path: Path) -> None:
    """口径补充：status 要把**三条链路**都说清楚 ——
    vbs 存在、watchdog 存在、进程数、日志大小，**外加 M1 的 healthz 探测**。
    """
    paths = _install_paths(tmp_path)
    args = _arglist(paths)
    assert _run_install(["-Action", "install", *args]).returncode == 0

    proc = _run_install(["-Action", "status", *args])
    out = proc.stdout
    assert "M1 watchdog" in out, f"status 该报 M1 watchdog：\n{out}"
    assert "M1 进程" in out, f"status 该报 M1 进程数：\n{out}"
    assert "M1 日志" in out, f"status 该报 M1 日志大小：\n{out}"
    assert "M1 健康" in out, f"status 该报 M1 的 healthz 探测结果：\n{out}"
    assert "bandi-m1.vbs" in out, f"status 该报 M1 的 Startup 启动项：\n{out}"
    assert "bandi-feishu-gateway.vbs" in out, f"status 该报网关启动项：\n{out}"
    assert "bandi-daily-report.vbs" in out, f"status 该报日报启动项：\n{out}"


# ──────────────────── 5. dryrun 输出三项 vbs 路径 ────────────────────


def test_install_dryrun_prints_three_vbs_paths(tmp_path: Path) -> None:
    """§2.4-5：**干跑**（不写任何文件）⇒ 输出**三项** vbs 的路径。
    """
    paths = _install_paths(tmp_path)
    proc = _run_install(["-Action", "dryrun", *_arglist(paths)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout

    for vbs in ("bandi-feishu-gateway.vbs", "bandi-daily-report.vbs", "bandi-m1.vbs"):
        assert vbs in out, f"dryrun 输出该有 {vbs}：\n{out}"
    assert "m1_watchdog.cmd" in out, f"dryrun 输出该有 M1 看门狗：\n{out}"
    assert str(tmp_path / "m1_watchdog.cmd") in out, (
        f"dryrun 输出该有 M1 看门狗的**绝对路径**：\n{out}"
    )
    # dryrun 只打印 ⇒ 不许写任何文件。
    assert not (tmp_path / "m1_watchdog.cmd").exists(), "dryrun **不许**写盘"
    assert not (tmp_path / "startup" / "bandi-m1.vbs").exists(), (
        "dryrun **不许**写 Startup 目录"
    )


# ──────────────────── 6. -DataDir 缺省 var\m1-r2 ────────────────────


def test_m1_serve_data_dir_defaults_to_var_m1_r2_not_temp() -> None:
    """§2.4-6：`-DataDir` 缺省为 `var\\m1-r2`，**不许**改成 `%TEMP%`。

    **为什么**：%TEMP% 会被系统清理 ⇒ M1 的三本账（runs / audit / budgets）
    说没就没。账本必须落在**仓内**。
    """
    text = M1_SERVE_PS1.read_text(encoding="utf-8")

    # ① 参数声明里就是 var\m1-r2。
    match = re.search(r"\$DataDir\s*=\s*'([^']+)'", text)
    assert match is not None, "该有 $DataDir 参数声明"
    default = match.group(1).replace("/", "\\")
    assert default == "var\\m1-r2", f"缺省该是 var\\m1-r2，实得 {default!r}"

    # ② 不许拿 %TEMP% / $env:TEMP 当数据目录。
    #    **只看可执行行** —— 注释里当然可以解释「为什么不用 %TEMP%」，
    #    连注释一起断言 ⇒ 把正确的说明判成违规（同 T11f 口径）。
    code = "\n".join(_powershell_code_lines(text))
    assert "%TEMP%" not in code, "不许把数据目录指到 %TEMP%（会被系统清理）"
    assert "TEMP" not in code.upper(), "不许在数据目录上依赖 TEMP 环境变量"


def test_m1_serve_data_dir_resolves_relative_to_repo_root() -> None:
    """口径补充：相对数据目录按**本仓根**解析（不是脚本目录、不是 cwd）。"""
    text = M1_SERVE_PS1.read_text(encoding="utf-8")
    assert "IsPathRooted" in text, "该判断数据目录是不是绝对路径"
    assert "Join-Path $RepoRoot $DataDir" in text, "该把相对数据目录挂到仓根下"


# ──────────────────── 7. 纯 ASCII ────────────────────


def test_m1_watchdog_template_is_pure_ascii() -> None:
    """M1 看门狗模板：**纯 ASCII**。

    **真机踩过**（T11f）：UTF-8 写的中文注释被 cmd 解成乱码，
    cmd 接着把乱码行**当命令执行** ⇒ 报一堆 "is not recognized"，
    循环直接崩。⇒ 模板只许 ASCII。
    """
    raw = M1_WATCHDOG_TEMPLATE.read_bytes()
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, f"M1 看门狗模板含非 ASCII 字节：{non_ascii[:20]}"
    assert b"\t" not in raw, "别用制表符（cmd 里是分隔符）"


def test_rendered_m1_watchdog_is_pure_ascii(tmp_path: Path) -> None:
    """渲染出的文件同样**纯 ASCII**（安装脚本用 ASCII 编码写盘）。"""
    paths = _install_paths(tmp_path)
    assert _run_install(["-Action", "install", *_arglist(paths)]).returncode == 0
    raw = (tmp_path / "m1_watchdog.cmd").read_bytes()
    non_ascii = [b for b in raw if b > 127]
    assert not non_ascii, f"渲染出的 M1 看门狗含非 ASCII 字节：{non_ascii[:20]}"


# ──────────────────── 8. Startup 的 M1 VBS 指向 M1 看门狗 ──────────────


def test_m1_startup_vbs_points_to_m1_watchdog(tmp_path: Path) -> None:
    """口径补充：Startup 的 `bandi-m1.vbs` 指向 **M1 看门狗**
    （T13-2b 的核心：崩了自愈 ⇒ 自启入口必须是看门狗，不是裸的 serve 脚本）。
    """
    paths = _install_paths(tmp_path)
    proc = _run_install(["-Action", "install", *_arglist(paths)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    vbs = tmp_path / "startup" / "bandi-m1.vbs"
    assert vbs.is_file(), f"该生成 M1 启动项：\n{proc.stdout}{proc.stderr}"
    text = vbs.read_text(encoding="ascii")
    assert str(tmp_path / "m1_watchdog.cmd") in text, (
        f"M1 VBS 该指向 M1 **看门狗**：\n{text}"
    )
    assert "WScript.Shell" in text
    assert '", 0, False' in text, "M1 VBS 该隐藏窗口（Run 的第二参为 0）"


def test_uninstall_removes_m1_vbs_but_keeps_watchdog(tmp_path: Path) -> None:
    """口径补充：uninstall 删**三项** VBS，但**看门狗与日志保留**（数据不删）。"""
    paths = _install_paths(tmp_path)
    args = _arglist(paths)
    assert _run_install(["-Action", "install", *args]).returncode == 0

    proc = _run_install(["-Action", "uninstall", *args])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for vbs in ("bandi-feishu-gateway.vbs", "bandi-daily-report.vbs", "bandi-m1.vbs"):
        assert not (tmp_path / "startup" / vbs).exists(), f"{vbs} 该被删"
    assert (tmp_path / "m1_watchdog.cmd").is_file(), "看门狗该保留（不许顺手删数据）"


def test_install_is_idempotent_with_m1_watchdog(tmp_path: Path) -> None:
    """口径补充：重复 install **幂等**（跑两次都成功，产物一致）。"""
    paths = _install_paths(tmp_path)
    args = _arglist(paths)
    assert _run_install(["-Action", "install", *args]).returncode == 0
    wd_text = (tmp_path / "m1_watchdog.cmd").read_text(encoding="ascii")
    vbs_text = (tmp_path / "startup" / "bandi-m1.vbs").read_text(encoding="ascii")

    assert _run_install(["-Action", "install", *args]).returncode == 0
    assert (tmp_path / "m1_watchdog.cmd").read_text(encoding="ascii") == wd_text
    assert (
        tmp_path / "startup" / "bandi-m1.vbs"
    ).read_text(encoding="ascii") == vbs_text


def test_m1_watchdog_runs_serve_in_foreground_loop(tmp_path: Path) -> None:
    """口径补充：M1 看门狗是**无限循环**（serve 退出 ⇒ 5 秒后重启），
    且调的是 serve 脚本（不是 java —— java 的 classpath 要 Maven 算）。
    """
    paths = _install_paths(tmp_path)
    assert _run_install(["-Action", "install", *_arglist(paths)]).returncode == 0
    text = (tmp_path / "m1_watchdog.cmd").read_text(encoding="ascii")

    code = _executable_lines(text)
    serve_lines = [l for l in code if "m1_serve.ps1" in l]
    assert len(serve_lines) == 1, f"看门狗里的 serve 行该恰好一条：{serve_lines}"
    assert "goto loop" in text and ":loop" in text, "该是无限循环"
    assert RESTART_MARKER in text, "该有重启标记那一行"
    # 不许在 cmd 里直接拼 java -cp（classpath 得 Maven 算，见 m1_serve.ps1）。
    assert not any("java" in l.lower() for l in code), (
        f"cmd 里不许直接调 java：{code}"
    )


# ──────────────────── 9. 真杀真愈（慢测试，默认跳过）────────────────────


def _ps(script: str) -> str:
    """跑一段 PowerShell，拿 stdout。"""
    r = subprocess.run(
        [_pwsh(), "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return r.stdout


def _kill_by_token(token: str) -> None:
    """杀掉命令行里带 `token` 的**全部**进程。

    **为什么不能"先杀 children 再全量杀"（真踩过，2026-11-06）**：
    先杀启动器 ⇒ cmd 的调用**立刻返回** ⇒ cmd 马上跑
    `echo ... >> 日志`，而**真解释器还活着、还锁着日志文件**
    ⇒ 那行「重启标记」**写不进去**（cmd 报"文件被另一进程占用"）
    ⇒ 核验日志时看不见「退出 ⇒ 重启」那一行 ⇒ **误判成「没自愈」**。
    ⇒ 杀法必须是「按命令行**一次性**全杀」⇒ 两个进程同时死 ⇒ 句柄释放
    ⇒ cmd 回来时日志能打开 ⇒ 标记行正常落盘。
    """
    _ps(
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like '*{token}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )


@pytest.mark.skipif(
    os.environ.get("BANDI_RUN_SLOW") != "1",
    reason="慢测试：真起 M1 看门狗并杀进程；设 BANDI_RUN_SLOW=1 才跑",
)
def test_m1_watchdog_restarts_m1_after_a_kill(tmp_path: Path) -> None:
    """判据 3（自动化版）：杀掉 M1 ⇒ 看门狗**自动重起**它。

    * 看门狗渲染到 `tmp_path` ⇒ **不碰真 Startup**、不碰真 `var/`；
    * 用**假 serve 脚本**（只 `sleep` 的 python）⇒ **不真起 Java**、不连真 M1；
    * 假 serve 被**杀** ⇒ 看门狗该在 5 秒后重新起一个 ⇒ 日志里出现第二个启动标记。
    """
    paths = _install_paths(tmp_path)
    proc = _run_install(["-Action", "install", *_arglist(paths)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    watchdog = tmp_path / "m1_watchdog.cmd"
    logfile = tmp_path / "m1-server.log"

    # 造一个**假 serve**：打印一行标记然后睡 30 秒。
    fake = tmp_path / "fake_serve.py"
    fake.write_text(
        "import os, sys, time\n"
        "print('FAKE-SERVE-START pid=%d' % os.getpid(), flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    # 把看门狗里的 serve 那一行换成假 serve（只改**可执行行** ⇒ 注释不动）。
    # ⚠️ 重定向的**日志路径要用渲染后的真实路径** —— 直接写 `__LOG__` 字面量
    #    会让 cmd 在仓根建一个叫 `__LOG__` 的垃圾文件（真踩过）。
    text = watchdog.read_text(encoding="utf-8")
    serve_lines = [l for l in _executable_lines(text) if "m1_serve.ps1" in l]
    assert len(serve_lines) == 1, f"看门狗里的 serve 行该恰好一条：{serve_lines}"
    text = text.replace(
        serve_lines[0],
        f'"{sys.executable}" "{fake}" >> "{logfile}" 2>&1',
    )
    watchdog.write_text(text, encoding="utf-8", newline="")

    wd = subprocess.Popen(
        ["cmd", "/c", str(watchdog)],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        # 等第一个假 serve 起来。
        deadline = time.time() + 30
        while time.time() < deadline:
            time.sleep(0.5)
            if logfile.exists() and "FAKE-SERVE-START" in logfile.read_text(
                encoding="utf-8", errors="replace"
            ):
                break
        assert logfile.exists() and "FAKE-SERVE-START" in logfile.read_text(
            encoding="utf-8", errors="replace"
        ), "假 serve 没起来"

        # 杀假 serve（**一次杀干净**：启动器 + 真解释器，见 _kill_by_token 注释）。
        _kill_by_token(fake.name)
        killed_at = time.time()

        # 等第二个启动标记（容忍窗 60s；产品时限 15s 由真机背书）。
        second_at = None
        deadline = killed_at + 60
        while time.time() < deadline:
            time.sleep(0.3)
            text = logfile.read_text(encoding="utf-8", errors="replace")
            if text.count("FAKE-SERVE-START") >= 2:
                second_at = time.time()
                break

        assert second_at is not None, (
            "60 秒内没有重启（M1 崩了没人拉）：\n"
            f"{logfile.read_text(encoding='utf-8', errors='replace')}"
        )
        assert second_at - killed_at <= 60

        # 「退出 ⇒ 5 秒后重启」那一行也该在日志里（核验时看日志就够）。
        text = logfile.read_text(encoding="utf-8", errors="replace")
        assert RESTART_MARKER in text, (
            f"日志里该有『M1 退出、5 秒后重启』那一行：\n{text}"
        )
    finally:
        try:
            wd.terminate()
            wd.wait(timeout=10)
        except Exception:
            wd.kill()
        _kill_by_token(fake.name)
