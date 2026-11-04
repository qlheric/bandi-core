# 显式升级 vendor/ 里的契约 —— **唯一**合法的契约变更入口。
#
# 纪律（交接件 §三）：
#   1. 五份契约只读；改动只能在**源仓**做，V2 只做「显式拉取」。
#   2. 拉取后必须重生成 FREEZE.sha256 + 重跑 conformance 测试 + 提交（三件事同批）。
#   3. 升级前先看这里打印的源仓 sha，把 sha 写进各 vendor/*/SOURCE.md 的「源仓 commit」行。
#
# 用法：
#   .\scripts\pull_contract.ps1                      # 三份源仓全拉
#   .\scripts\pull_contract.ps1 -Which djt           # 只拉点将台
#   .\scripts\pull_contract.ps1 -DryRun              # 只说会做什么，不动文件
#   .\scripts\pull_contract.ps1 -AutoloopRoot <路径>  # autoloop 临时目录被清了时指到新 clone

[CmdletBinding()]
param(
    [ValidateSet('all', 'm1', 'djt', 'autoloop')]
    [string]$Which = 'all',

    [string]$M1Root = 'G:\Agentwork_mvp\m1-agent-run-control-plane',
    [string]$DjtRoot = 'G:\Obsidian\点将台\团队\03-派单总线',
    [string]$AutoloopRoot = 'C:\Users\38628\AppData\Local\Temp\autoloop\repo',

    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$Repo = Split-Path -Parent $PSScriptRoot
$Vendor = Join-Path $Repo 'vendor'
$Python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $Python) { throw '找不到 python（需要 3.12+ 来跑 check_contract_drift.py）' }

function Say([string]$msg, [string]$color = 'Gray') { Write-Host $msg -ForegroundColor $color }

function Copy-Tree([string]$from, [string]$to, [scriptblock]$filter) {
    if (-not (Test-Path $from)) { throw "源不存在：$from" }
    New-Item -ItemType Directory -Path $to -Force | Out-Null
    $files = Get-ChildItem $from -Recurse -File | Where-Object { & $filter $_ }
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($from.Length).TrimStart('\')
        $dst = Join-Path $to $rel
        New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
        if ($DryRun) { Say "  [dry] $rel" } else { Copy-Item $f.FullName $dst -Force }
    }
    Say ("  {0} 个文件 ← {1}" -f $files.Count, $from)
}

function Update-M1 {
    Say '── ① M1 run 语义契约 ──────────────────────'
    $src = Join-Path $M1Root 'contract'
    $dst = Join-Path $Vendor 'm1-contract'
    Copy-Tree $src $dst { param($f) $true }
    # 校验器留在 M1 工具链（V2 用自己的 tests），说明写进 SOURCE.md，不 vendor。
    & git -C $M1Root rev-parse HEAD 2>$null | ForEach-Object { Say "  源仓 commit：$_" }
}

function Update-Djt {
    Say '── ②③ 点将台 dispatch/receipt ───────────────'
    $dst = Join-Path $Vendor 'djt-contract'
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    foreach ($name in @('dispatch.schema.json', 'receipt.schema.json', '派单规范.md')) {
        $from = Join-Path $DjtRoot $name
        if (-not (Test-Path $from)) { throw "源不存在：$from" }
        if ($DryRun) { Say "  [dry] $name" } else { Copy-Item $from (Join-Path $dst $name) -Force }
    }
    Say '  3 个文件（统帅视图.md 是只读展示件，不 vendor）'
    & git -C 'G:\Obsidian\点将台' rev-parse HEAD 2>$null | ForEach-Object { Say "  源仓 commit：$_" }
}

function Update-Autoloop {
    Say '── ④⑤ autoloop 协议 + 规则校验 ─────────────'
    $proto = Join-Path $AutoloopRoot 'protocol'
    if (-not (Test-Path (Join-Path $proto 'schema.json'))) {
        throw "autoloop 源码不在：$AutoloopRoot`n  重取：git clone --depth 1 https://github.com/KKKKhazix/agent-autoloop.git <目标>（实测直连可通）"
    }
    $dst = Join-Path $Vendor 'autoloop-contract'
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    foreach ($name in @('schema.json', 'rules.ts')) {
        if ($DryRun) { Say "  [dry] protocol/$name" } else { Copy-Item (Join-Path $proto $name) (Join-Path $dst $name) -Force }
    }
    # conformance 用例：只搬数据与说明（.ts 示例代码不搬 —— 它不支持 Windows，且我们不跑它的代码）
    foreach ($rec in @('feedback', 'browser-handoff')) {
        $from = Join-Path $AutoloopRoot "examples\recipes\$rec"
        $to = Join-Path $dst "examples\recipes\$rec"
        Copy-Tree $from $to { param($f) $f.Extension -ne '.ts' }
    }
    & git -C $AutoloopRoot rev-parse HEAD 2>$null | ForEach-Object { Say "  源仓 commit：$_" }
}

if ($Which -eq 'all' -or $Which -eq 'm1') { Update-M1 }
if ($Which -eq 'all' -or $Which -eq 'djt') { Update-Djt }
if ($Which -eq 'all' -or $Which -eq 'autoloop') { Update-Autoloop }

Say ''
Say '── 重生成 FREEZE.sha256 ────────────────────'
if ($DryRun) {
    Say '  [dry] 不写 FREEZE'
} else {
    & $Python (Join-Path $PSScriptRoot 'check_contract_drift.py') '--write'
    if ($LASTEXITCODE -ne 0) { throw "重生成 FREEZE 失败（exit $LASTEXITCODE）" }
}

Say ''
Say '── 自检 ────────────────────────────────────'
if ($DryRun) {
    Say '  [dry] 不跑漂移检查'
} else {
    & $Python (Join-Path $PSScriptRoot 'check_contract_drift.py')
    if ($LASTEXITCODE -ne 0) { throw "漂移检查失败（exit $LASTEXITCODE）" }
}

Say ''
Say '下一步（三件事同批提交，缺一不算升级完成）：' 'Yellow'
Say '  1) 把上面的源仓 sha 写进 vendor/*/SOURCE.md 的「源仓 commit」行'
Say '  2) .\.venv\Scripts\python.exe -m pytest tests/conformance -q    # 全绿'
Say '  3) git add -A && git commit -m "chore(contract): 升级契约 @ <sha>"'
