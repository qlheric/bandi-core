# 一键起 M1 + V2。
#
# T3a：**M1 真 HTTP 已落地**，本脚本现在能真起 M1 并做健康自证。
# V2 服务端**还没有**（T4/T6 才补）⇒ 本脚本只起 M1，并**如实说明** V2 没起
# （那是「还没造」，不是「坏了」⇒ 只告警，不算 NOT READY）。
#
# ⚠️ 纪律：**绝不打印"已启动"来伪造成功**（假绿会把「没起来」读成「起来了」）。
#    M1 起不来 ⇒ 打印 NOT READY 并 exit 1；`-CheckOnly` 只探测不启动。
#
# 用法：
#   pwsh -NoProfile -File scripts\dev_up.ps1 -CheckOnly   # 只探测（不起进程）
#   pwsh -NoProfile -File scripts\dev_up.ps1             # 起 M1（Ctrl-C 退出时自动清理）
#
# 端口：**显式** 18085（默认 18080 在本机被别的项目占用，M1 起不来 ⇒ BindException）。
# 数据目录：$env:TEMP\m1-dev（M1 的三本账：runs / audit / budgets）。

[CmdletBinding()]
param(
    [string]$M1Repo = 'G:\Agentwork_mvp\m1-agent-run-control-plane',
    [string]$MavenCmd = 'G:\develop\apache-maven-3.9.16\bin\mvn.cmd',
    [int]$Port = 18085,
    [string]$DataDir = (Join-Path $env:TEMP 'm1-dev'),
    [int]$HealthTimeoutSec = 30,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
$failures = New-Object System.Collections.Generic.List[string]

function Step([string]$title) { Write-Host "`n$title" -ForegroundColor Cyan }
function Ok([string]$msg) { Write-Host "  [OK]   $msg" -ForegroundColor Green }
function Bad([string]$msg) { Write-Host "  [MISS] $msg" -ForegroundColor Yellow }
function Warn([string]$msg) { Write-Host "  [--]   $msg" -ForegroundColor DarkGray }

function Test-M1Health([string]$baseUrl) {
    try {
        $resp = Invoke-WebRequest -Uri ($baseUrl.TrimEnd('/') + '/healthz') -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300)
    } catch {
        # 探活失败按未启动处理（仅用于状态判断，不中断启动流程）
        return $false
    }
}

# ── 1) Python / venv ─────────────────────────────────────────────────────
Step '1) Python / venv'
$venvPython = Join-Path $Repo '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    $ver = (& $venvPython -V 2>&1) -join ' '
    Ok "本仓 venv = $venvPython ($ver)"
} else {
    Bad "本仓 venv 不在（$venvPython）—— 跑测试需要它"
    $failures.Add('venv')
}

# ── 2) 契约漂移（门禁）───────────────────────────────────────────────────
Step '2) 契约漂移检查'
if (Test-Path $venvPython) {
    & $venvPython (Join-Path $PSScriptRoot 'check_contract_drift.py')
    if ($LASTEXITCODE -eq 0) { Ok 'vendor/ 与 FREEZE.sha256 一致' }
    else { Bad "契约漂移（exit $LASTEXITCODE）—— 先跑 pull_contract.ps1 或恢复源字节"; $failures.Add('contract-drift') }
}

# ── 3) M1 构建前提（Java / Maven / M1 仓）────────────────────────────────
Step '3) M1 构建前提（Java / Maven / M1 仓）'
$m1Pom = Join-Path $M1Repo 'java\control-plane\pom.xml'
if (Test-Path $m1Pom) { Ok "M1 仓 = $M1Repo（只读，不改）" }
else { Bad "M1 仓不在 $M1Repo（或路径不对）"; $failures.Add('m1-repo') }

$javaCmd = (Get-Command java -ErrorAction SilentlyContinue).Source
if ($javaCmd) {
    Ok "java = $javaCmd"
    Write-Host "        $((& java -version 2>&1) -join ' ')" -ForegroundColor DarkGray
} else {
    Bad 'java 不在 PATH'
    $failures.Add('java')
}

if (Test-Path $MavenCmd) { Ok "maven = $MavenCmd" }
else { Bad "maven 不在 $MavenCmd"; $failures.Add('maven') }

# ── 4) M1 健康（-CheckOnly 与真启动共用同一段探测）────────────────────────
$m1Url = "http://127.0.0.1:$Port"
Step "4) M1 健康（$m1Url）"

$alreadyUp = Test-M1Health $m1Url
if ($alreadyUp) {
    Ok "M1 已在跑（/healthz ⇒ 200）—— 不重复启动"
} elseif ($CheckOnly) {
    Bad "M1 未响应（$m1Url）—— -CheckOnly：只探测，不启动"
    $failures.Add('m1-not-running')
}

# ── 5) V2 服务入口（T4/T6 才补）─────────────────────────────────────────
Step '5) V2 服务入口'
$v2Entry = Join-Path $Repo 'v2\server.py'
if (Test-Path $v2Entry) { Ok "入口在：$v2Entry" }
else {
    # **告警而非失败**：V2 服务端是「还没造」（T4/T6 的活），不是「坏了」。
    # 把它算进 failures 会让本脚本永远 NOT READY ⇒ 自证能力归零。
    Warn 'v2/server.py 还没有 —— **V2 服务端本单未起**（T3a 只做 M1 侧；T4/T6 补）'
}

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Host "NOT READY（缺：$($failures -join '、')）" -ForegroundColor Yellow
    Write-Host '说明：M1 没起来 ⇒ 不能假报 READY。' -ForegroundColor DarkGray
    exit 1
}

if ($CheckOnly) {
    Write-Host 'READY：M1 健康 + 契约未漂移（-CheckOnly：不启动进程）' -ForegroundColor Green
    Write-Host '注：V2 服务端尚未存在（第 5 步），本单不含。' -ForegroundColor DarkGray
    exit 0
}

# ── 6) 真起 M1 ──────────────────────────────────────────────────────────
Step "6) 启动 M1（端口 $Port，数据目录 $DataDir）"

# classpath 由 Maven 自己算（不手抄 jar 路径 ⇒ 依赖升级不会悄悄失效）
$cpFile = Join-Path $env:TEMP 'm1-dev-classpath.txt'
& $MavenCmd -q -f $m1Pom dependency:build-classpath "-Dmdep.outputFile=$cpFile" '-Dmdep.includeScope=runtime'
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $cpFile)) {
    Bad "算 classpath 失败（exit $LASTEXITCODE）—— 见上面的 Maven 输出"
    exit 1
}
& $MavenCmd -q -f $m1Pom -DskipTests compile
if ($LASTEXITCODE -ne 0) {
    Bad "M1 编译失败（exit $LASTEXITCODE）"
    exit 1
}
$classes = Join-Path $M1Repo 'java\control-plane\target\classes'
$cp = "$classes;$((Get-Content $cpFile -Raw).Trim())"

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$m1Process = $null
try {
    $m1Process = Start-Process -FilePath 'java' `
        -ArgumentList @('-cp', $cp, 'agentrun.controlplane.http.RunApiServer', "--port=$Port", "--data-dir=$DataDir") `
        -PassThru -NoNewWindow `
        -RedirectStandardOutput (Join-Path $env:TEMP 'm1-dev-stdout.log') `
        -RedirectStandardError (Join-Path $env:TEMP 'm1-dev-stderr.log')

    # 轮询 /healthz，≤ HealthTimeoutSec 秒
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSec)
    $healthy = $false
    while ((Get-Date) -lt $deadline) {
        if ($m1Process.HasExited) {
            Bad "M1 进程已退出（exit $($m1Process.ExitCode)）—— 见 $env:TEMP\m1-dev-stderr.log"
            break
        }
        if (Test-M1Health $m1Url) { $healthy = $true; break }
        Start-Sleep -Milliseconds 500
    }

    if (-not $healthy) {
        Bad "M1 在 $HealthTimeoutSec 秒内没通过 /healthz（$m1Url）—— 见 $env:TEMP\m1-dev-stderr.log"
        exit 1
    }

    Ok "M1 已就绪：$m1Url"
    Ok "数据目录：$DataDir"
    Write-Host ''
    Write-Host 'READY：M1 真 HTTP 已起（V2 服务端尚未存在，见第 5 步）' -ForegroundColor Green
    Write-Host '按 Ctrl-C 退出（脚本会杀掉 M1 子进程）。' -ForegroundColor DarkGray

    # 等 M1 退出（Ctrl-C 时脚本会继续跑 finally ⇒ 清理子进程）
    $m1Process.WaitForExit()
}
finally {
    if ($m1Process -and -not $m1Process.HasExited) {
        Write-Host "`n清理：杀掉 M1 子进程（pid $($m1Process.Id)）" -ForegroundColor DarkGray
        $m1Process.Kill()
        $m1Process.WaitForExit(10000) | Out-Null
    }
}
