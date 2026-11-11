# 班底回滚脚本（默认 dry-run；只有 -Execute 才真的动）
#
# 第⑦步「监控可回滚」的确定性产物。设计纪律：
#  * 默认只打印将要做什么（dry-run），不做任何修改；
#  * 支持 --help / -Help / -h，打印用法后退出 0（供八步门存在性门探测）；
#  * 只有显式 -Execute 才执行恢复动作；
#  * 恢复目标 = 最近一次通过八步门的提交（读 var/gates/last-green.json；没有则用 HEAD~1）。

$ErrorActionPreference = 'Stop'

if ($args -contains '--help' -or $args -contains '-Help' -or $args -contains '-h' -or $args -contains 'help') {
    Write-Host @'
班底回滚脚本 rollback.ps1

用法：
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\rollback.ps1            # dry-run（只打印）
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\rollback.ps1 -Execute   # 真执行

恢复动作：
  1) 读 var\gates\last-green.json 的 commit；没有则用 HEAD~1
  2) git checkout <commit> -- <受影响文件>（默认只回滚 v2/、scripts/、tests/）
  3) 打印恢复后需要重启的服务与验证命令

注意：本脚本不碰凭据、不碰 var\ 数据、不重启服务。
'@
    exit 0
}

$doExecute = $args -contains '-Execute'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$greenFile = Join-Path $repo 'var\gates\last-green.json'
$target = 'HEAD~1'
if (Test-Path $greenFile) {
    try { $target = (Get-Content $greenFile -Raw -Encoding UTF8 | ConvertFrom-Json).commit } catch { $target = 'HEAD~1' }
}

$paths = @('v2', 'scripts', 'tests')
Write-Host "回滚目标提交：$target"
Write-Host ("回滚范围：" + ($paths -join ', '))
if (-not $doExecute) {
    Write-Host 'dry-run：未做任何修改。确认无误后加 -Execute 再跑。'
    exit 0
}

foreach ($p in $paths) {
    if (Test-Path (Join-Path $repo $p)) {
        & git checkout $target -- $p
        if ($LASTEXITCODE -ne 0) { Write-Error "回滚 $p 失败（exit $LASTEXITCODE）"; exit 2 }
        Write-Host "已恢复：$p"
    }
}

Write-Host '回滚完成。请重启 M1/控制台并运行：python scripts\verify.py --level all'
exit 0
