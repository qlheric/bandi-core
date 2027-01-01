#requires -Version 7
<#
  sync_public_contract.ps1 —— 把 M1 契约件 + Python 参考校验器同步到公开提案仓。

  为什么要有它：
    公开提案仓（agent-run-semantics-contract）里的契约件必须与 M1 源仓**逐字节一致**；
    手工复制迟早漂移。本脚本是唯一同步入口，且**推送前先自己跑一遍 conformance**，
    不过就不推。

  用法：
    pwsh -NoProfile -File scripts/sync_public_contract.ps1            # 同步 + 校验 + 本地提交
    pwsh -NoProfile -File scripts/sync_public_contract.ps1 -Push      # 再推到公开仓
    pwsh -NoProfile -File scripts/sync_public_contract.ps1 -DryRun    # 只看差异、不写

  注意：PROPOSAL.md / README.md 是公开仓**自有的对外文风**，不由本脚本覆盖（人工维护）。
#>
[CmdletBinding()]
param(
    [string]$PublicRepo = 'G:\Agentwork_public\agent-run-semantics-contract',
    [string]$M1Repo = 'G:\Agentwork_mvp\m1-agent-run-control-plane',
    [switch]$Push,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path $PublicRepo)) { throw "公开仓目录不存在: $PublicRepo" }
if (-not (Test-Path (Join-Path $M1Repo 'contract'))) { throw "M1 契约目录不存在: $M1Repo\contract" }

$srcContract = Join-Path $M1Repo 'contract'
$dstContract = Join-Path $PublicRepo 'contract'
$srcChecker = Join-Path $M1Repo 'tools\contract_check.py'
$dstChecker = Join-Path $PublicRepo 'tools\contract_check.py'

# 1) 同步契约件（逐字节）
if (-not $DryRun) {
    if (Test-Path $dstContract) { Remove-Item $dstContract -Recurse -Force }
    New-Item -ItemType Directory -Path $dstContract -Force | Out-Null
    Copy-Item (Join-Path $srcContract '*') $dstContract -Recurse -Force
    Copy-Item $srcChecker $dstChecker -Force
}
$n = (Get-ChildItem $dstContract -Recurse -File | Measure-Object).Count
Write-Host ("  契约件: {0} 个；校验器: {1}" -f $n, (Split-Path $dstChecker -Leaf))

# 2) 推送前自检：公开仓里跑一遍 conformance（优先当前仓 .venv 的 python）
$repoRoot = Split-Path -Parent $PSScriptRoot
$py = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { $py = 'python' }
Push-Location $PublicRepo
try {
    & $py 'tools\contract_check.py' --all
    if ($LASTEXITCODE -ne 0) { throw "conformance 失败（exit $LASTEXITCODE）⇒ 拒绝同步" }
} finally { Pop-Location }

if ($DryRun) { Write-Host '  [DryRun] 不同步、不提交'; exit 0 }

# 3) 本地提交
Push-Location $PublicRepo
try {
    git add -A
    $st = git status --porcelain
    if (-not $st) { Write-Host '  无变化，跳过提交'; }
    else {
        $side = (Get-Date -Format 'yyyy-MM-dd')
        git -c core.autocrlf=false commit -q -m "contract: sync from control-plane ($side)"
        Write-Host '  已提交（本地）'
    }
    if ($Push) {
        git push origin main
        if ($LASTEXITCODE -ne 0) { throw "push 失败（exit $LASTEXITCODE）" }
        Write-Host '  已推送 origin/main'
    } else {
        Write-Host '  未推送（加 -Push 才推）'
    }
} finally { Pop-Location }
