# 一键起 M1 + V2。
#
# ⚠️ **T0 阶段这只是骨架**：M1 的真 HTTP 在 T2（硬门）、V2 服务端在 T3 才落地。
#    所以本脚本现在**只做前置探测，然后如实报 NOT READY 并 exit 1**——
#    绝不打印"已启动"来伪造成功（假绿会把「没起来」读成「起来了」）。
#
# 用法：
#   .\scripts\dev_up.ps1 -CheckOnly     # 只探测，不启动（T0 到 T3 期间都用这个）
#   .\scripts\dev_up.ps1                # T3 起才是真启动

[CmdletBinding()]
param(
    [string]$M1BaseUrl = 'http://127.0.0.1:8080',
    [int]$V2Port = 8765,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
$failures = New-Object System.Collections.Generic.List[string]

function Step([string]$title) { Write-Host "`n$title" -ForegroundColor Cyan }
function Ok([string]$msg) { Write-Host "  [OK]   $msg" -ForegroundColor Green }
function Bad([string]$msg) { Write-Host "  [MISS] $msg" -ForegroundColor Yellow }

# 1) Python + venv
Step '1) Python / venv'
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($python) {
    $ver = (& $python -V 2>&1) -join ' '
    Ok "python = $python ($ver)"
} else {
    Bad 'python 不在 PATH'
    $failures.Add('python')
}
$venvPython = Join-Path $Repo '.venv\Scripts\python.exe'
if (Test-Path $venvPython) { Ok "本仓 venv = $venvPython" } else { Bad "本仓 venv 不在（$venvPython）—— 跑测试需要它" ; $failures.Add('venv') }

# 2) 契约漂移（门禁）
Step '2) 契约漂移检查'
if ($python) {
    & $python (Join-Path $PSScriptRoot 'check_contract_drift.py')
    if ($LASTEXITCODE -eq 0) { Ok 'vendor/ 与 FREEZE.sha256 一致' }
    else { Bad "契约漂移（exit $LASTEXITCODE）—— 先跑 pull_contract.ps1 或恢复源字节"; $failures.Add('contract-drift') }
}

# 3) M1 健康（T2 起才有）
Step "3) M1 健康（$M1BaseUrl）"
$m1Up = $false
foreach ($probePath in @('/health', '/healthz', '/api/health')) {
    try {
        $resp = Invoke-WebRequest -Uri ($M1BaseUrl.TrimEnd('/') + $probePath) -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300) { $m1Up = $true; Ok "M1 健康：$probePath -> $($resp.StatusCode)"; break }
    } catch { }
}
if (-not $m1Up) { Bad "M1 未响应（T2 完成前属预期）"; $failures.Add('m1') }

# 4) V2 服务入口（T3 起才有）
Step "4) V2 服务入口（:$V2Port）"
$v2Entry = Join-Path $Repo 'v2\server.py'
if (Test-Path $v2Entry) { Ok "入口在：$v2Entry" } else { Bad 'v2/server.py 还没有（T3 落地）'; $failures.Add('v2-server') }

Write-Host ''
if ($failures.Count -gt 0) {
    Write-Host "NOT READY（缺：$($failures -join '、')）" -ForegroundColor Yellow
    Write-Host 'T0 阶段这是**预期结果**：M1 真 HTTP 在 T2、V2 服务端在 T3。' -ForegroundColor DarkGray
    Write-Host '本脚本现在不是验收证据；T3 起 -CheckOnly 全绿才算 "起得来"。' -ForegroundColor DarkGray
    exit 1
}

Write-Host 'READY：前置全过' -ForegroundColor Green
if ($CheckOnly) { Write-Host '（-CheckOnly：不启动进程）'; exit 0 }

throw 'T3 才实现启动逻辑：M1 用 java 起、V2 用本仓 venv python 起。现在没有任何"启动"代码可跑。'
