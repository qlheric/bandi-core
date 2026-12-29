#Requires -Version 5.1
<#
.SYNOPSIS
  班底 Bandi FDE · Windows 一键安装与构建脚本（显式 UTF-8 / -LiteralPath）。
.EXAMPLE
  pwsh -NoProfile -File scripts/install.ps1
  pwsh -NoProfile -File scripts/install.ps1 -SkipRust
#>
param(
  [switch]$SkipUi,
  [switch]$SkipRust,
  [switch]$Postgres
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $RepoRoot

Write-Host '============================================================'
Write-Host "  班底 Bandi FDE · Windows 一键安装"
Write-Host "  仓库路径: $RepoRoot"
Write-Host '============================================================'

# 1. Python 锁依赖同步
if (Get-Command uv -ErrorAction SilentlyContinue) {
  Write-Host '[1/4] 使用 uv sync --locked 同步 Python 环境...'
  if ($Postgres) {
    uv sync --locked --extra postgres
  } else {
    uv sync --locked
  }
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
  Write-Host '[1/4] 未检测到 uv，尝试使用 python -m venv 建本地虚拟环境...'
  python -m venv (Join-Path $RepoRoot '.venv')
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $pyInit = Join-Path $RepoRoot '.venv\Scripts\python.exe'
  if ($Postgres) {
    & $pyInit -m pip install -e '.[postgres]'
  } else {
    & $pyInit -m pip install -e '.'
  }
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$PyBin = Join-Path $RepoRoot '.venv\Scripts\python.exe'

# 2. 双前端构建（隔离临时目录避免 Windows %TEMP% 权限冲突）
if (-not $SkipUi) {
  if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw '未检测到 Node.js / npm（要求 Node >= 22）；如仅跑后端可传 -SkipUi'
  }
  $tmpBuild = Join-Path $RepoRoot '.tmp_install_build'
  New-Item -ItemType Directory -Force -Path $tmpBuild | Out-Null
  $oldTemp = $env:TEMP
  $oldTmp = $env:TMP
  $env:TEMP = $tmpBuild
  $env:TMP = $tmpBuild
  try {
    Write-Host '[2/4] 安装并构建内部工作台 fde-ui...'
    Set-Location -LiteralPath (Join-Path $RepoRoot 'fde-ui')
    npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host '[2/4] 安装并构建客户门户 fde-portal...'
    Set-Location -LiteralPath (Join-Path $RepoRoot 'fde-portal')
    npm ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Set-Location -LiteralPath $RepoRoot
    node scripts/check_frontend_budgets.mjs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  } finally {
    Set-Location -LiteralPath $RepoRoot
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    Remove-Item -LiteralPath $tmpBuild -Recurse -Force -ErrorAction SilentlyContinue
  }
} else {
  Write-Host '[2/4] 已跳过双前端构建 (-SkipUi)'
}

# 3. 零依赖 Rust bandi-edge 离线编译（可选）
if (-not $SkipRust) {
  if (Get-Command cargo -ErrorAction SilentlyContinue) {
    Write-Host '[3/4] 离线编译原生零依赖 Rust bandi-edge...'
    Set-Location -LiteralPath (Join-Path $RepoRoot 'rust\bandi-edge')
    cargo test --offline -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    cargo build --release --offline
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & (Join-Path $RepoRoot 'rust\bandi-edge\target\release\bandi-edge.exe') version
    Set-Location -LiteralPath $RepoRoot
  } else {
    Write-Host '[3/4] 未检测到 Rust cargo：已自动跳过原生编译（运行时透明回退纯 Python 引擎）'
  }
} else {
  Write-Host '[3/4] 已跳过 Rust 编译 (-SkipRust)'
}

# 4. 环境体检（预先初始化默认 solo 数据目录，确保全新克隆目录 data_dir_rw 检查为绿）
Write-Host '[4/4] 执行跨平台环境体检 (bandi doctor)...'
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot 'var\bandi-solo') | Out-Null
& $PyBin (Join-Path $RepoRoot 'scripts\bandi.py') doctor --no-probe-llm
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '============================================================'
Write-Host '  安装完成！启动命令：'
Write-Host '    .\.venv\Scripts\bandi.exe up --profile solo'
Write-Host '============================================================'
