# 一键装/卸「开机常驻」：Startup 里的 VBS（隐藏窗口）⇒ 看门狗 ⇒ 网关。
#
# 为什么要这个（TASK-028 / T11f）：
#   * 真机事故 —— 网关挂在 DSH 的终端会话里，DSH 一重启网关就掉 ⇒ 老板发消息没人回；
#   * `schtasks /Create ONLOGON` **要管理员**（真机实测 Access denied）⇒ 不能用；
#   * ⇒ 改走 **用户级 Startup 目录**（`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`）
#     —— **只写用户自己的目录，全程不需要管理员**。
#
# 装完的效果：
#   开机/登录 ⇒ Startup 里的 `bandi-feishu-gateway.vbs` 被 explorer 触发
#   ⇒ VBS 用 `WScript.Shell.Run(..., 0, False)` **隐藏窗口**调 `var\feishu_watchdog.cmd`
#   ⇒ cmd 里是无限循环：网关退出 ⇒ 5 秒后重启 ⇒ 日志超阈值就轮转一次。
#
# 用法：
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action status
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action uninstall
#   pwsh -NoProfile -File scripts\install_autostart.ps1 -Action dryrun   # 只打印，不写盘
#
# ⚠️ 纪律：**幂等**（重复 install 不报错、结果一样）；**uninstall 只删 Startup 的 vbs**
#    （watchdog 与日志**保留** —— 那是数据，不许顺手删）。
#
# ⚠️ **VBS 内容必须是纯 ASCII** —— wscript.exe 用系统 ANSI 码页读 .vbs，
#    里面有中文会被解成乱码 ⇒ 脚本直接崩（真机踩过）。

[CmdletBinding()]
param(
    [ValidateSet('install', 'uninstall', 'status', 'dryrun')]
    [string]$Action = 'install',

    # 仓根（缺省 = 本脚本所在仓的上一级）。
    [string]$Repo = '',

    # 看门狗脚本的位置（缺省 = <仓根>\var\feishu_watchdog.cmd）。
    [string]$Watchdog = '',

    # 日志文件（缺省 = <仓根>\var\feishu-gateway.log）。
    [string]$LogFile = '',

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

if ([string]::IsNullOrWhiteSpace($Watchdog)) {
    $Watchdog = Join-Path $Repo 'var\feishu_watchdog.cmd'
}
if ([string]::IsNullOrWhiteSpace($LogFile)) {
    $LogFile = Join-Path $Repo 'var\feishu-gateway.log'
}
if ([string]::IsNullOrWhiteSpace($StartupDir)) {
    $StartupDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
}
$VbsPath = Join-Path $StartupDir 'bandi-feishu-gateway.vbs'

#: 看门狗**模板**（在仓里，`scripts\feishu_watchdog.cmd`）—— 真相源。
$TemplatePath = Join-Path $PSScriptRoot 'feishu_watchdog.cmd'

#: 网关 CLI 与本仓 venv 的 python（watchdog 调它们）。
$GatewayScript = Join-Path $Repo 'scripts\feishu_gateway.py'
$PythonExe     = Join-Path $Repo '.venv\Scripts\python.exe'


function Info([string]$msg) { Write-Host "  [INFO] $msg" }
function Ok([string]$msg)   { Write-Host "  [OK]   $msg" -ForegroundColor Green }
function Bad([string]$msg)  { Write-Host "  [MISS] $msg" -ForegroundColor Yellow }


# ── VBS 内容（**纯 ASCII** —— 见文件头 ⚠️）──────────────────────────
#
# VBS 只做一件事：**隐藏窗口**跑 watchdog。
# `0` = 不显示窗口（SW_HIDE），`False` = 不等待（不阻塞 explorer）。
function New-VbsContent([string]$watchdogPath) {
    # VBS 里的字符串引号要翻倍：`""` 表示一个字面量双引号。
    $escaped = $watchdogPath.Replace('"', '""')
    return @"
' Feishu gateway watchdog - hidden-window autostart (TASK-028 / T11f).
' Runs var\feishu_watchdog.cmd with NO visible window.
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


# ── Action: dryrun（**不写任何文件**）────────────────────────────────
if ($Action -eq 'dryrun') {
    Write-Host "── dryrun（**不写任何文件**）──"
    Write-Host "  仓根      : $Repo"
    Write-Host "  Startup   : $StartupDir"
    Write-Host "  VBS       : $VbsPath"
    Write-Host "  watchdog  : $Watchdog"
    Write-Host "  日志      : $LogFile"
    Write-Host "  轮转阈值  : $LogMaxBytes 字节"
    Write-Host ""
    Write-Host "── 将要写入的 VBS 内容 ──"
    Write-Host (New-VbsContent $Watchdog)
    Write-Host "── 将要写入的 watchdog 内容 ──"
    Write-Host (Get-WatchdogContent)
    exit 0
}


# ── Action: install ────────────────────────────────────────────────
if ($Action -eq 'install') {
    Write-Host "── 安装开机常驻（**免管理员**）──"

    # 1) watchdog：渲染模板 ⇒ 写 var\feishu_watchdog.cmd。
    $watchdogDir = Split-Path -Parent $Watchdog
    if (-not (Test-Path -LiteralPath $watchdogDir)) {
        New-Item -ItemType Directory -Path $watchdogDir -Force | Out-Null
    }
    # 只写文本 ⇒ 用 .NET 写 **ASCII**、无 BOM
    # （cmd / wscript 用系统 ANSI 码页读 ⇒ 非 ASCII 会被解成乱码 ⇒ 直接崩）。
    [System.IO.File]::WriteAllText($Watchdog, (Get-WatchdogContent), (New-Object System.Text.ASCIIEncoding))
    Ok "watchdog：$Watchdog"

    # 2) Startup 的 VBS（隐藏窗口）。
    if (-not (Test-Path -LiteralPath $StartupDir)) {
        New-Item -ItemType Directory -Path $StartupDir -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($VbsPath, (New-VbsContent $Watchdog), (New-Object System.Text.ASCIIEncoding))
    Ok "Startup 启动项：$VbsPath"

    # 3) 自检：python 与网关脚本在不在（不在 ⇒ 现在就跑不起来，得说清）。
    if (-not (Test-Path -LiteralPath $PythonExe)) { Bad "本仓 venv 不在：$PythonExe" }
    if (-not (Test-Path -LiteralPath $GatewayScript)) { Bad "网关脚本不在：$GatewayScript" }

    Write-Host ""
    Ok "装好了 —— **下次登录生效**（不用重启机器）。"
    Info "现在想立刻起一条，可以在另一个终端手动跑："
    Write-Host "        $Watchdog"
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
    Info "watchdog 与日志**保留**（数据不删）：$Watchdog"
    exit 0
}


# ── Action: status ─────────────────────────────────────────────────
# 未安装 ⇒ 明确说「未安装」并 **exit 1**（不许假绿）。
$installed = Test-Path -LiteralPath $VbsPath
# 网关在跑吗？
# ⚠️ 本仓 .venv 的 python.exe 是**启动器** ⇒ 一个网关对应**两个** python 进程
#   （启动器 + 真正的解释器）⇒ 只要**有一个**在跑就算「在跑」。
$running = $false
try {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction Stop
    foreach ($p in $procs) {
        if ($p.CommandLine -and $p.CommandLine -like "*feishu_gateway.py*") { $running = $true; break }
    }
} catch {
    $running = $false
}

$logSize = 0
if (Test-Path -LiteralPath $LogFile) {
    $logSize = (Get-Item -LiteralPath $LogFile).Length
}

Write-Host "── 状态 ──"
Write-Host "  Startup 启动项：$VbsPath"
Write-Host "    存在      ：$installed"
Write-Host "  watchdog     ：$Watchdog"
Write-Host "    存在      ：$(Test-Path -LiteralPath $Watchdog)"
Write-Host "  日志         ：$LogFile"
Write-Host "    大小      ：$logSize 字节"
Write-Host "  网关进程     ：$(if ($running) { '在跑' } else { '没在跑' })"

if ($installed) {
    $vbsText = Get-Content -LiteralPath $VbsPath -Raw
    if ($vbsText -like "*$Watchdog*") {
        Ok "已安装且指向正确路径。"
        exit 0
    }
    Bad "已安装，但**指向的路径不对**（多半是仓搬过家）⇒ 请重跑 -Action install。"
    exit 1
}

Write-Host ""
Bad "**未安装**。"
Info "装一条：pwsh -NoProfile -File scripts\install_autostart.ps1 -Action install"
exit 1
