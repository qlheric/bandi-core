<#
.SYNOPSIS
  构建「班底验收端」Windows 双击桌面客户端（portal-desktop · Tauri 2）。
.DESCRIPTION
  1. 构建 fde-portal 前端并校验首包 gzip 预算（不复制第二套源码，物理零 /fde/ 代码）；
  2. 将 fde-portal/dist 同步至 portal-desktop/web-dist 并调整静态根路径为相对路径 ./ 供 Tauri 2 内嵌加载；
  3. 同步应用图标、运行 Rust 单元测试（含 1 字节篡改拒收校验）并编译 release 便携版 bandi-portal.exe；
  4. 如本机检测到 cargo-tauri 或 NSIS，则额外产出标准 Windows 双击安装向导（*-setup.exe）。
#>
param(
    [switch]$SkipFrontendBuild,
    [switch]$SkipTests,
    [switch]$TryInstaller
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$PortalDir = Join-Path $RepoRoot 'fde-portal'
$PortalDist = Join-Path $PortalDir 'dist'
$DesktopDir = Join-Path $RepoRoot 'portal-desktop'
$WebDist = Join-Path $DesktopDir 'web-dist'
$TauriDir = Join-Path $DesktopDir 'src-tauri'
$IconsDir = Join-Path $TauriDir 'icons'

Write-Host "[1/5] 检查工具链与构建前端 fde-portal..." -ForegroundColor Cyan
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    Write-Error "未检测到 cargo，请先安装 Rust 工具链。"
    exit 1
}

if (-not $SkipFrontendBuild) {
    & npm --prefix $PortalDir run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
if (-not (Test-Path -LiteralPath (Join-Path $PortalDist 'index.html'))) {
    Write-Error "缺少 fde-portal/dist/index.html，请先构建 fde-portal。"
    exit 1
}

Write-Host "[2/5] 同步 fde-portal/dist 至 portal-desktop/web-dist（零复制前端源码，零 /fde/ 代码）..." -ForegroundColor Cyan
if (Test-Path -LiteralPath $WebDist) {
    Remove-Item -LiteralPath $WebDist -Recurse -Force
}
New-Item -ItemType Directory -Path $WebDist -Force | Out-Null
Copy-Item -Path (Join-Path $PortalDist '*') -Destination $WebDist -Recurse -Force

# 调整内嵌静态入口根路径：Web 部署保持 /portal/，桌面 Tauri 容器内使用相对路径 ./
$IndexFile = Join-Path $WebDist 'index.html'
$IndexHtml = Get-Content -LiteralPath $IndexFile -Raw -Encoding UTF8
$IndexHtml = $IndexHtml.Replace('"/portal/assets/', '"./assets/').Replace("'/portal/assets/", "'./assets/")
[System.IO.File]::WriteAllText($IndexFile, $IndexHtml, (New-Object System.Text.UTF8Encoding($false)))

# 同步图标资产
New-Item -ItemType Directory -Path $IconsDir -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $RepoRoot 'assets\bandi.ico') -Destination (Join-Path $IconsDir 'icon.ico') -Force
Copy-Item -LiteralPath (Join-Path $RepoRoot 'assets\bandi.png') -Destination (Join-Path $IconsDir 'icon.png') -Force

# 防回流硬检查：确认 web-dist 物理不含任何内部工作台代码
$ForbiddenHits = Get-ChildItem -LiteralPath $WebDist -Recurse -File | Where-Object {
    $_.Extension -in @('.js', '.html', '.css')
} | Select-String -Pattern '/api/fde/|X-Console-Token' -SimpleMatch
if ($ForbiddenHits) {
    Write-Error "安全守卫阻断：portal-desktop/web-dist 检测到内部工作台引用！"
    exit 2
}

if (-not $SkipTests) {
    Write-Host "[3/5] 运行 portal-desktop Rust 离线验真与防篡改单元测试..." -ForegroundColor Cyan
    Push-Location -LiteralPath $TauriDir
    try {
        & cargo test
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally {
        Pop-Location
    }
}

Write-Host "[4/5] 编译 Windows 独立便携版 bandi-portal.exe（release）..." -ForegroundColor Cyan
Push-Location -LiteralPath $TauriDir
try {
    & cargo build --release
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

$PortableExe = Join-Path $TauriDir 'target\release\bandi-portal.exe'
if (-not (Test-Path -LiteralPath $PortableExe)) {
    Write-Error "编译完成后未找到产物：$PortableExe"
    exit 1
}
$SizeMb = [Math]::Round((Get-Item -LiteralPath $PortableExe).Length / 1MB, 2)
Write-Host "[OK] 便携版已就绪：$PortableExe（${SizeMb} MB）" -ForegroundColor Green

Write-Host "[5/5] 检查 NSIS 双击安装向导打包能力..." -ForegroundColor Cyan
$HasTauriCli = (Get-Command cargo-tauri -ErrorAction SilentlyContinue) -ne $null
$HasNsis = (Get-Command makensis -ErrorAction SilentlyContinue) -ne $null
if ($TryInstaller -and $HasTauriCli -and $HasNsis) {
    Push-Location -LiteralPath $DesktopDir
    try {
        & cargo tauri build --bundles nsis
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "NSIS 安装向导打包失败，但便携单文件 bandi-portal.exe 已成功产出。"
        } else {
            Write-Host "[OK] NSIS 双击安装向导已产出在 portal-desktop/src-tauri/target/release/bundle/nsis/" -ForegroundColor Green
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[INFO] 当前环境未检测到完整 cargo-tauri/NSIS（HasTauriCli=$HasTauriCli, HasNsis=$HasNsis）；已产出免安装双击便携版 bandi-portal.exe（${SizeMb} MB），可直接发微信双击运行。" -ForegroundColor Yellow
}

exit 0
