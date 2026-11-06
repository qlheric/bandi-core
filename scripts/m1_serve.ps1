# 前台启动 M1（Java 控制面）—— **看门狗的子进程**（TASK-037 / T13-2b）。
#
# 为什么要有这个脚本：
#   * 事故（2026-11-07 00:31 重启）—— 网关、日报都由 Startup 的看门狗自动回来了，
#     **M1 没有** ⇒ 18085 拒绝连接 ⇒ 一切下游（运行层校验 / 日报统计）拿不到账本；
#   * 之前 M1 只能**手工**起：
#       java -cp <classes>;<deps> agentrun.controlplane.http.RunApiServer --port=18085 --data-dir=var/m1-r2
#     ⇒ 重启一次就断一次；
#   * ⇒ 本脚本把「起 M1」这串易错的手工命令固化下来，交给
#     `scripts\m1_watchdog.cmd` 反复拉起（崩了 5 秒后重起）。
#
# 本脚本的定位：**前台**（不 detach）—— 进程死了，父进程就知道 ⇒ 看门狗才能拉起。
#   （`scripts\dev_up.ps1` 是「开发时手动起、按 Ctrl-C 清理」的另一种用法，别混。）
#
# 用法（一般不由人直接跑；由看门狗调）：
#   pwsh -NoProfile -File scripts\m1_serve.ps1
#   pwsh -NoProfile -File scripts\m1_serve.ps1 -Port 18085 -DataDir var\m1-r2
#
# ⚠️ 纪律：
#   * **M1 仓只读** —— 本脚本只在 M1 仓里跑 mvn（编译产物写进 target/，不改源码）；
#   * **失败即 exit 1** —— 不许「假装起来了」；看门狗看到非 0 会留日志并重试；
#   * **端口必须显式** —— 默认 18080 在本机被别的项目占用（BindException）⇒ 一律 18085；
#   * **数据目录固定 `var\m1-r2`** —— 三本账（runs / audit / budgets）落在仓内，不许改到 %TEMP%
#     （%TEMP% 会被系统清理 ⇒ 账本没了；TASK-037 §2.4-6 明确不许改）。

[CmdletBinding()]
param(
    # M1 监听端口（显式 18085；默认 18080 在本机被占）。
    [int]$Port = 18085,

    # M1 数据目录（**相对本仓根**；缺省 var\m1-r2 —— 不许改成 %TEMP%）。
    [string]$DataDir = 'var\m1-r2',

    # 本仓根（缺省 = 本脚本所在 scripts\ 的上一级）。
    [string]$RepoRoot = '',

    # M1 仓（**只读**；缺省 = 本机默认位置）。
    [string]$M1Repo = 'G:\Agentwork_mvp\m1-agent-run-control-plane',

    # Maven（缺省 = 本机默认位置；不在就退到 PATH 上的 mvn）。
    [string]$MavenCmd = 'G:\develop\apache-maven-3.9.16\bin\mvn.cmd'
)

$ErrorActionPreference = 'Stop'
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # 极老环境没有这个属性 ⇒ 不该因此让脚本起不来。
}

# ── 路径 ────────────────────────────────────────────────────────────
if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = Split-Path -Parent $PSScriptRoot
}
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path

#: classpath 缓存文件（**仓内** var\m1-classpath.txt）—— 依赖没变就不重算 Maven。
$ClasspathFile = Join-Path $RepoRoot 'var\m1-classpath.txt'

#: M1 的 Maven 工程（Java 控制面模块）。
$M1Pom = Join-Path $M1Repo 'java\control-plane\pom.xml'

#: 编译产物（classes 目录）—— 与 classpath 一起拼成 java -cp。
$M1Classes = Join-Path $M1Repo 'java\control-plane\target\classes'

#: 数据目录：相对路径按**本仓根**解析（缺省 var\m1-r2）。
if ([System.IO.Path]::IsPathRooted($DataDir)) {
    $DataDirAbs = $DataDir
} else {
    $DataDirAbs = Join-Path $RepoRoot $DataDir
}

function Say([string]$msg) { Write-Host "[m1-serve] $msg" }
function Die([string]$msg) { Write-Error "[m1-serve] $msg"; exit 1 }

# ── 0) 前置检查 ─────────────────────────────────────────────────────
if (-not (Test-Path -LiteralPath $M1Pom)) {
    Die "M1 的 pom 不在：$M1Pom（M1 仓路径不对？）"
}

$mvn = $null
if (Test-Path -LiteralPath $MavenCmd) {
    $mvn = $MavenCmd
} else {
    $found = (Get-Command mvn -ErrorAction SilentlyContinue).Source
    if ($found) { $mvn = $found }
}
if (-not $mvn) {
    Die "maven 不在（$MavenCmd），也不在 PATH 上"
}

$javaExe = (Get-Command java -ErrorAction SilentlyContinue).Source
if (-not $javaExe) {
    Die "java 不在 PATH 上"
}

# ── 1) classpath 缓存 ───────────────────────────────────────────────
#
# **缓存判据**：缓存文件不存在 **或** M1 的 pom.xml 比缓存文件更新 ⇒ 重算。
#   （pom 变了 ⇒ 依赖可能变了 ⇒ 旧 classpath 会静默失效。）
# 重算用 `-o`（离线）优先：本机 m2 仓库齐全，离线最快也最稳（重启时可能没网）；
# 离线失败再退到联网跑一次。
$needRebuild = $true
if (Test-Path -LiteralPath $ClasspathFile) {
    $cpTime = (Get-Item -LiteralPath $ClasspathFile).LastWriteTime
    $pomTime = (Get-Item -LiteralPath $M1Pom).LastWriteTime
    if ($cpTime -ge $pomTime) { $needRebuild = $false }
}

if ($needRebuild) {
    Say "算 classpath（Maven）=> $ClasspathFile"
    $cpDir = Split-Path -Parent $ClasspathFile
    if (-not (Test-Path -LiteralPath $cpDir)) {
        New-Item -ItemType Directory -Path $cpDir -Force | Out-Null
    }
    # 重算前先删旧的（mvn 失败时可能留下半截文件 => 后面会误判成「有缓存」）。
    if (Test-Path -LiteralPath $ClasspathFile) {
        Remove-Item -LiteralPath $ClasspathFile -Force
    }
    $ran = $false
    foreach ($offline in @('-o', '')) {
        # ⚠️ 别用 $args（PowerShell 的自动变量）—— 变量名换成 $mvnArgs。
        $mvnArgs = @('-q')
        if ($offline) { $mvnArgs += $offline }
        $mvnArgs += @('dependency:build-classpath', "-Dmdep.outputFile=$ClasspathFile", '-f', $M1Pom)
        & $mvn @mvnArgs
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $ClasspathFile)) {
            $ran = $true
            break
        }
        Say "mvn dependency:build-classpath 失败（offline='$offline'，exit $LASTEXITCODE）=> 重试"
    }
    if (-not $ran) {
        Die "算 classpath 失败（离线与联网都试过）—— 看门狗会重试"
    }
} else {
    Say "classpath 缓存命中 => $ClasspathFile"
}

$deps = (Get-Content -LiteralPath $ClasspathFile -Raw).Trim()
if ([string]::IsNullOrWhiteSpace($deps)) {
    Die "classpath 缓存是空的：$ClasspathFile"
}

# ── 2) 编译 ─────────────────────────────────────────────────────────
# `-o`（离线）编译；失败 => exit 1（看门狗重试并把 Maven 的报错写进日志）。
Say "编译 M1（mvn -q -o -DskipTests compile）"
& $mvn -q -o -DskipTests compile -f $M1Pom
if ($LASTEXITCODE -ne 0) {
    Die "M1 编译失败（exit $LASTEXITCODE）—— 见上面的 Maven 输出"
}
if (-not (Test-Path -LiteralPath $M1Classes)) {
    Die "编译产物不在：$M1Classes"
}

# ── 3) 前台起 M1 ────────────────────────────────────────────────────
New-Item -ItemType Directory -Path $DataDirAbs -Force | Out-Null
$cp = "$M1Classes;$deps"

Say "起 M1：端口 $Port，数据目录 $DataDirAbs"
# ⚠️ 这里是**前台**（不用 Start-Process）—— 进程退出 => 本脚本退出 => 看门狗接手重起。
& $javaExe '-cp' $cp 'agentrun.controlplane.http.RunApiServer' "--port=$Port" "--data-dir=$DataDirAbs"
$rc = $LASTEXITCODE
Say "M1 进程退出（exit $rc）"
exit $rc
