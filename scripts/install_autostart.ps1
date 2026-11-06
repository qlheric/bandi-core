# 一键装/卸「开机常驻」：Startup 里的 VBS（隐藏窗口）⇒ 看门狗 ⇒ 网关 **+ 每日日报**。
#
# 为什么要这个（TASK-028 / T11f）：
#   * 真机事故 —— 网关挂在 DSH 的终端会话里，DSH 一重启网关就掉 ⇒ 老板发消息没人回；
#   * `schtasks /Create ONLOGON` **要管理员**（真机实测 Access denied）⇒ 不能用；
#   * ⇒ 改走 **用户级 Startup 目录**（`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`）
#     —— **只写用户自己的目录，全程不需要管理员**。
#
# 装完的效果：
#   开机/登录 ⇒ Startup 里的两个 VBS 被 explorer 触发
#   ① `bandi-feishu-gateway.vbs` ⇒ 隐藏窗口调 `var\feishu_watchdog.cmd`
#      ⇒ cmd 里是无限循环：网关退出 ⇒ 5 秒后重启 ⇒ 日志超阈值就轮转一次；
#   ② `bandi-daily-report.vbs`（TASK-031 / T12a ⇒ TASK-032 / T12b）⇒ 隐藏窗口调
#      `var\daily_watchdog.cmd`
#      ⇒ cmd 里也是无限循环：`python scripts\daily_report.py --loop`，
#        日报循环退出 ⇒ 5 秒后重启（**崩了自愈** ⇒ 老板可以永远不知道「它挂过」）。
#   **两个启动项并存** —— 网关是「有消息就回」，日报是「每天 09:00 主动汇报」，互不替代。
#
# 用法：
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action status
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action uninstall
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action dryrun   # 只打印，不写盘
#
# ⚠️ 纪律：**幂等**（重复 install 不报错、结果一样）；**uninstall 只删 Startup 的 vbs**
#    （watchdog / 日报 cmd 与日志**保留** —— 那是数据，不许顺手删）。
#
# ⚠️ **VBS 内容必须是纯 ASCII** —— wscript.exe 用系统 ANSI 码页读 .vbs，
#    里面有中文会被解成乱码 ⇒ 脚本直接崩（真机踩过）。

[CmdletBinding()]
param(
    [ValidateSet('install', 'uninstall', 'status', 'dryrun')]
    [string]$Action = 'install',

    # 仓根（缺省 = 本脚本所在仓的上一级）。
    [string]$Repo = '',

    # 网关看门狗脚本的位置（缺省 = <仓根>\var\feishu_watchdog.cmd）。
    [string]$Watchdog = '',

    # 日报**看门狗**脚本的位置（T12b；缺省 = <仓根>\var\daily_watchdog.cmd）。
    # **Startup 的日报启动项拉起的就是它** ⇒ 日报崩了 5 秒后自动重起。
    [string]$DailyWatchdog = '',

    # 日报**手动单跑**脚本的位置（T12a；缺省 = <仓根>\var\daily_report.cmd）。
    # ⚠️ 它**不再是**开机自启入口（自启入口 = 上面的日报看门狗）。
    #    显式给了本参数而没给 `-DailyWatchdog` 时 ⇒ 认为调用方要的就是
    #    「日报自启入口」⇒ 本参数即自启入口（内容渲染成看门狗版）。
    [string]$DailyCmd = '',

    # 日志文件（缺省 = <仓根>\var\feishu-gateway.log）。
    [string]$LogFile = '',

    # 日报日志文件（缺省 = <仓根>\var\daily-report.log）。
    [string]$DailyLog = '',

    # 日志轮转阈值（字节）—— 与网关的 `--log-max-bytes` 同义。
    [int]$LogMaxBytes = 5MB,

    # Startup 目录（缺省 = 用户级 Startup）。
    # **测试用**：指到临时目录 ⇒ 全程不碰真 Startup。
    [string]$StartupDir = ''
)

$ErrorActionPreference = 'Stop'

# 输出**统一成 UTF-8** —— 否则中文在重定向/管道里是 GBK 乱码
#（本机实测：pytest 用 encoding='utf-8' 收 subprocess 输出会全是乱码）。
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # 极老的环境没有这个属性 ⇒ 不该因此让整个脚本起不来。
}

# ── 路径 ────────────────────────────────────────────────────────────
if ([string]::IsNullOrWhiteSpace($Repo)) {
    $Repo = Split-Path -Parent $PSScriptRoot
}
$Repo = (Resolve-Path -LiteralPath $Repo).Path

#: 调用方**显式**给了哪些路径（用于兼容规则，见下面 $DailyWatchdog 的推导）。
$dailyCmdGiven = -not [string]::IsNullOrWhiteSpace($DailyCmd)
$dailyWatchdogGiven = -not [string]::IsNullOrWhiteSpace($DailyWatchdog)

if ([string]::IsNullOrWhiteSpace($Watchdog)) {
    $Watchdog = Join-Path $Repo 'var\feishu_watchdog.cmd'
}
if ([string]::IsNullOrWhiteSpace($DailyWatchdog)) {
    $DailyWatchdog = Join-Path $Repo 'var\daily_watchdog.cmd'
}
if ([string]::IsNullOrWhiteSpace($DailyCmd)) {
    $DailyCmd = Join-Path $Repo 'var\daily_report.cmd'
}
# 兼容规则：显式指定了 `-DailyCmd` 却没指定 `-DailyWatchdog`
#   ⇒ 把 `-DailyCmd` 当作**日报自启入口**（内容渲染成看门狗版）。
#   （老调用方只认 `-DailyCmd`；这保证「显式指定的日报启动脚本」就是 Startup 拉起的那个。）
if ($dailyCmdGiven -and -not $dailyWatchdogGiven) {
    $DailyWatchdog = $DailyCmd
}
if ([string]::IsNullOrWhiteSpace($LogFile)) {
    $LogFile = Join-Path $Repo 'var\feishu-gateway.log'
}
if ([string]::IsNullOrWhiteSpace($DailyLog)) {
    $DailyLog = Join-Path $Repo 'var\daily-report.log'
}
if ([string]::IsNullOrWhiteSpace($StartupDir)) {
    $StartupDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
}
$VbsPath = Join-Path $StartupDir 'bandi-feishu-gateway.vbs'
$DailyVbsPath = Join-Path $StartupDir 'bandi-daily-report.vbs'

#: 看门狗**模板**（在仓里，`scripts\feishu_watchdog.cmd`）—— 真相源。
$TemplatePath = Join-Path $PSScriptRoot 'feishu_watchdog.cmd'

#: 日报看门狗**模板**（在仓里，`scripts\daily_watchdog.cmd`）—— 真相源（T12b）。
$DailyTemplatePath = Join-Path $PSScriptRoot 'daily_watchdog.cmd'

#: 网关 CLI 与本仓 venv 的 python（watchdog / 日报 cmd 都调它们）。
$GatewayScript = Join-Path $Repo 'scripts\feishu_gateway.py'
$DailyScript   = Join-Path $Repo 'scripts\daily_report.py'
$PythonExe     = Join-Path $Repo '.venv\Scripts\python.exe'


function Info([string]$msg) { Write-Host "  [INFO] $msg" }
function Ok([string]$msg)   { Write-Host "  [OK]   $msg" -ForegroundColor Green }
function Bad([string]$msg)  { Write-Host "  [MISS] $msg" -ForegroundColor Yellow }


# ── VBS 内容（**纯 ASCII** —— 见文件头 ⚠️）──────────────────────────
#
# VBS 只做一件事：**隐藏窗口**跑 cmd 脚本。
# `0` = 不显示窗口（SW_HIDE），`False` = 不等待（不阻塞 explorer）。
function New-VbsContent([string]$cmdPath, [string]$comment) {
    # VBS 里的字符串引号要翻倍：`""` 表示一个字面量双引号。
    $escaped = $cmdPath.Replace('"', '""')
    return @"
' $comment - hidden-window autostart.
' Install/uninstall: pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install|uninstall
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c ""$escaped""", 0, False
"@
}


# ── watchdog 内容（由仓里的模板渲染而来）────────────────────────────
function Get-WatchdogContent {
    $logDir = Split-Path -Parent $LogFile
    if (-not (Test-Path -LiteralPath $TemplatePath)) {
        throw "缺看门狗模板：$TemplatePath"
    }
    $text = Get-Content -LiteralPath $TemplatePath -Raw
    return $text.
        Replace('__REPO__', $Repo).
        Replace('__PYTHON__', $PythonExe).
        Replace('__GATEWAY__', $GatewayScript).
        Replace('__LOGFILE__', $LogFile).
        Replace('__LOGDIR__', $logDir).
        Replace('__MAXBYTES__', "$LogMaxBytes")
}


# ── 日报 watchdog 内容（TASK-032 / T12b）─────────────────────────────
#
# 与网关看门狗**同款**：无限循环，`daily_report.py --loop` 退出 ⇒ 5 秒后重启。
# **不轮转日志**（日报日志很小；需要轮转另派一单）。
function Get-DailyWatchdogContent {
    $dailyLogDir = Split-Path -Parent $DailyLog
    if (-not (Test-Path -LiteralPath $DailyTemplatePath)) {
        throw "缺日报看门狗模板：$DailyTemplatePath"
    }
    $text = Get-Content -LiteralPath $DailyTemplatePath -Raw
    return $text.
        Replace('__REPO__', $Repo).
        Replace('__PYTHON__', $PythonExe).
        Replace('__DAILY__', $DailyScript).
        Replace('__LOGFILE__', $DailyLog).
        Replace('__LOGDIR__', $dailyLogDir)
}


# ── 日报 cmd 内容（TASK-031 / T12a）────────────────────────────────
#
# **纯 ASCII**（同看门狗的规矩：cmd 用系统 ANSI 码页读）。
# 内容：`python scripts\daily_report.py --loop >> var\daily-report.log 2>&1`
# ⚠️ 这个 cmd **不再是**开机自启入口（自启入口 = 日报看门狗，T12b）；
#    它保留下来供**手动**跑一次常驻进程用。
function Get-DailyCmdContent {
    $dailyLogDir = Split-Path -Parent $DailyLog
    return @"
@echo off
REM Daily report - sends one Feishu card every day at 09:00 (TASK-031 / T12a).
REM NOT the autostart entry any more - autostart uses var\daily_watchdog.cmd (T12b).
cd /d "$Repo"
if not exist "$dailyLogDir" mkdir "$dailyLogDir"
"$PythonExe" "$DailyScript" --loop >> "$DailyLog" 2>&1
"@
}


# ── Action: dryrun（**不写任何文件**）────────────────────────────────
if ($Action -eq 'dryrun') {
    Write-Host "── dryrun（**不写任何文件**）──"
    Write-Host "  仓根        : $Repo"
    Write-Host "  Startup     : $StartupDir"
    Write-Host "  VBS（网关）  : $VbsPath"
    Write-Host "  VBS（日报）  : $DailyVbsPath"
    Write-Host "  watchdog    : $Watchdog"
    Write-Host "  日报 watchdog: $DailyWatchdog"
    Write-Host "  日报 cmd    : $DailyCmd"
    Write-Host "  日志        : $LogFile"
    Write-Host "  日报日志    : $DailyLog"
    Write-Host "  轮转阈值    : $LogMaxBytes 字节"
    Write-Host ""
    Write-Host "── 将要写入的 VBS 内容（网关）──"
    Write-Host (New-VbsContent $Watchdog 'Feishu gateway watchdog')
    Write-Host "── 将要写入的 watchdog 内容 ──"
    Write-Host (Get-WatchdogContent)
    Write-Host "── 将要写入的 VBS 内容（日报）──"
    Write-Host (New-VbsContent $DailyWatchdog 'Daily report watchdog')
    Write-Host "── 将要写入的日报 watchdog 内容 ──"
    Write-Host (Get-DailyWatchdogContent)
    Write-Host "── 将要写入的日报 cmd 内容 ──"
    Write-Host (Get-DailyCmdContent)
    exit 0
}


# ── Action: install ────────────────────────────────────────────────
if ($Action -eq 'install') {
    Write-Host "── 安装开机常驻（**免管理员**）──"

    # 1) 网关 watchdog：渲染模板 ⇒ 写 var\feishu_watchdog.cmd。
    $watchdogDir = Split-Path -Parent $Watchdog
    if (-not (Test-Path -LiteralPath $watchdogDir)) {
        New-Item -ItemType Directory -Path $watchdogDir -Force | Out-Null
    }
    # 只写文本 ⇒ 用 .NET 写 **ASCII**、无 BOM
    # （cmd / wscript 用系统 ANSI 码页读 ⇒ 非 ASCII 会被解成乱码 ⇒ 直接崩）。
    [System.IO.File]::WriteAllText($Watchdog, (Get-WatchdogContent), (New-Object System.Text.ASCIIEncoding))
    Ok "watchdog：$Watchdog"

    # 2) 日报 watchdog（T12b）：渲染模板 ⇒ 写 var\daily_watchdog.cmd。
    #    **这是 Startup 的日报启动项真正拉起的东西** ⇒ 日报崩了 5 秒后自动重起。
    $dailyWdDir = Split-Path -Parent $DailyWatchdog
    if (-not (Test-Path -LiteralPath $dailyWdDir)) {
        New-Item -ItemType Directory -Path $dailyWdDir -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($DailyWatchdog, (Get-DailyWatchdogContent), (New-Object System.Text.ASCIIEncoding))
    Ok "日报 watchdog：$DailyWatchdog"

    # 3) 日报 cmd（T12a）：渲染 ⇒ 写 var\daily_report.cmd（**手动**跑用，不是自启入口）。
    #    与日报 watchdog 同一个文件时跳过（内容已经是看门狗版了）。
    if ($DailyCmd -ne $DailyWatchdog) {
        $dailyDir = Split-Path -Parent $DailyCmd
        if (-not (Test-Path -LiteralPath $dailyDir)) {
            New-Item -ItemType Directory -Path $dailyDir -Force | Out-Null
        }
        [System.IO.File]::WriteAllText($DailyCmd, (Get-DailyCmdContent), (New-Object System.Text.ASCIIEncoding))
        Ok "日报 cmd：$DailyCmd"
    } else {
        Info "日报 cmd 与日报 watchdog 同一个文件（$DailyCmd）⇒ 只写看门狗版。"
    }

    # 4) Startup 的两个 VBS（隐藏窗口）—— **与网关并存**。
    if (-not (Test-Path -LiteralPath $StartupDir)) {
        New-Item -ItemType Directory -Path $StartupDir -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($VbsPath, (New-VbsContent $Watchdog 'Feishu gateway watchdog'), (New-Object System.Text.ASCIIEncoding))
    Ok "Startup 启动项（网关）：$VbsPath"
    # 日报 VBS 指向 **日报看门狗**（T12b）⇒ 日报崩了 5 秒后自动重起。
    [System.IO.File]::WriteAllText($DailyVbsPath, (New-VbsContent $DailyWatchdog 'Daily report watchdog'), (New-Object System.Text.ASCIIEncoding))
    Ok "Startup 启动项（日报）：$DailyVbsPath"

    # 5) 自检：python 与脚本在不在（不在 ⇒ 现在就跑不起来，得说清）。
    if (-not (Test-Path -LiteralPath $PythonExe)) { Bad "本仓 venv 不在：$PythonExe" }
    if (-not (Test-Path -LiteralPath $GatewayScript)) { Bad "网关脚本不在：$GatewayScript" }
    if (-not (Test-Path -LiteralPath $DailyScript)) { Bad "日报脚本不在：$DailyScript" }

    Write-Host ""
    Ok "装好了 —— **下次登录生效**（不用重启机器）。"
    Info "网关与日报**并存**：前者有消息就回，后者每天 09:00 主动发日报。"
    Info "日报**崩了自愈**：Startup 的日报启动项拉起的是日报看门狗（崩了 5 秒后重启）。"
    Info "现在想立刻起一条，可以在另一个终端手动跑："
    Write-Host "        $Watchdog"
    Write-Host "        $DailyWatchdog"
    exit 0
}


# ── Action: uninstall ──────────────────────────────────────────────
if ($Action -eq 'uninstall') {
    Write-Host "── 卸载开机常驻 ──"
    if (Test-Path -LiteralPath $VbsPath) {
        Remove-Item -LiteralPath $VbsPath -Force
        Ok "已删：$VbsPath"
    } else {
        Info "本来就没装：$VbsPath"
    }
    if (Test-Path -LiteralPath $DailyVbsPath) {
        Remove-Item -LiteralPath $DailyVbsPath -Force
        Ok "已删：$DailyVbsPath"
    } else {
        Info "本来就没装：$DailyVbsPath"
    }
    Info "watchdog、日报 cmd 与日志**保留**（数据不删）：$Watchdog / $DailyWatchdog / $DailyCmd"
    exit 0
}


# ── Action: status ─────────────────────────────────────────────────
# 未安装 ⇒ 明确说「未安装」并 **exit 1**（不许假绿）。
$installed = Test-Path -LiteralPath $VbsPath
$dailyInstalled = Test-Path -LiteralPath $DailyVbsPath
# 网关在跑吗？
# ⚠️ 本仓 .venv 的 python.exe 是**启动器** ⇒ 一个网关对应**两个** python 进程
#   （启动器 + 真正的解释器）⇒ 只要**有一个**在跑就算「在跑」。
$running = $false
$dailyRunning = $false
$dailyProcCount = 0
try {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction Stop
    foreach ($p in $procs) {
        if ($p.CommandLine -and $p.CommandLine -like "*feishu_gateway.py*") { $running = $true }
        if ($p.CommandLine -and $p.CommandLine -like "*daily_report.py*") {
            $dailyRunning = $true
            $dailyProcCount++
        }
    }
} catch {
    $running = $false
    $dailyRunning = $false
    $dailyProcCount = 0
}

$logSize = 0
if (Test-Path -LiteralPath $LogFile) {
    $logSize = (Get-Item -LiteralPath $LogFile).Length
}
$dailyLogSize = 0
if (Test-Path -LiteralPath $DailyLog) {
    $dailyLogSize = (Get-Item -LiteralPath $DailyLog).Length
}

Write-Host "── 状态 ──"
Write-Host "  Startup 启动项（网关）：$VbsPath"
Write-Host "    存在      ：$installed"
Write-Host "  Startup 启动项（日报）：$DailyVbsPath"
Write-Host "    存在      ：$dailyInstalled"
Write-Host "  watchdog     ：$Watchdog"
Write-Host "    存在      ：$(Test-Path -LiteralPath $Watchdog)"
Write-Host "  日报 watchdog：$DailyWatchdog"
Write-Host "    存在      ：$(Test-Path -LiteralPath $DailyWatchdog)"
Write-Host "  日报 cmd     ：$DailyCmd"
Write-Host "    存在      ：$(Test-Path -LiteralPath $DailyCmd)"
Write-Host "  日志         ：$LogFile"
Write-Host "    大小      ：$logSize 字节"
Write-Host "  日报日志     ：$DailyLog"
Write-Host "    大小      ：$dailyLogSize 字节"
Write-Host "  网关进程     ：$(if ($running) { '在跑' } else { '没在跑' })"
Write-Host "  日报进程     ：$(if ($dailyRunning) { '在跑' } else { '没在跑' })（$dailyProcCount 个）"

if ($installed -and $dailyInstalled) {
    $vbsText = Get-Content -LiteralPath $VbsPath -Raw
    $dailyVbsText = Get-Content -LiteralPath $DailyVbsPath -Raw
    if (($vbsText -like "*$Watchdog*") -and ($dailyVbsText -like "*$DailyWatchdog*")) {
        Ok "已安装且指向正确路径（网关 + 日报看门狗）。"
        exit 0
    }
    Bad "已安装，但**指向的路径不对**（多半是仓搬过家）⇒ 请重跑 -Action install。"
    exit 1
}

Write-Host ""
Bad "**未安装**（网关或日报缺一）。"
Info "装一条：pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install"
exit 1
