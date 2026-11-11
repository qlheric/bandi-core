# Bandi rollback script (dry-run by default; only -Execute really writes)
#
# Step 7 "monitoring / rollback" deterministic artifact. Rules:
#  * Dry-run by default: prints what it would do, changes nothing.
#  * Supports --help / -Help / -h: prints usage and exits 0 (for the gate probe).
#  * Only explicit -Execute performs the restore.
#  * Restore target = last commit that passed the eight-step gate
#    (var/gates/last-green.json); fallback HEAD~1.
#
# ASCII-only on purpose: Windows PowerShell 5.1 mis-decodes UTF-8 without BOM.

$ErrorActionPreference = 'Stop'

if ($args -contains '--help' -or $args -contains '-Help' -or $args -contains '-h' -or $args -contains 'help') {
    Write-Host 'Bandi rollback script'
    Write-Host ''
    Write-Host 'Usage:'
    Write-Host '  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\rollback.ps1            # dry-run'
    Write-Host '  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\rollback.ps1 -Execute   # restore'
    Write-Host ''
    Write-Host 'What it does:'
    Write-Host '  1) read var/gates/last-green.json commit; fallback HEAD~1'
    Write-Host '  2) git checkout <commit> -- v2 scripts tests'
    Write-Host '  3) print next steps (restart services, run verify.py)'
    Write-Host ''
    Write-Host 'It never touches credentials, var/ data, or services.'
    exit 0
}

$doExecute = ($args -contains '-Execute')
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$greenFile = Join-Path $repo 'var\gates\last-green.json'
$target = 'HEAD~1'
if (Test-Path $greenFile) {
    try {
        $target = (Get-Content $greenFile -Raw -Encoding UTF8 | ConvertFrom-Json).commit
    } catch {
        # 读不到 last-green 时回退 HEAD~1 是有意的兜底（不重抛、不影响主流程）
        Write-Warning ('last-green.json read failed, fallback HEAD~1: ' + $_.Exception.Message)
        $target = 'HEAD~1'
    }
}

$paths = @('v2', 'scripts', 'tests')
Write-Host "Rollback target: $target"
Write-Host ("Scope: " + ($paths -join ', '))

if (-not $doExecute) {
    Write-Host 'dry-run: no changes. Re-run with -Execute to restore.'
    exit 0
}

foreach ($p in $paths) {
    if (Test-Path (Join-Path $repo $p)) {
        & git checkout $target -- $p
        if ($LASTEXITCODE -ne 0) {
            Write-Error "rollback failed for $p (exit $LASTEXITCODE)"
            exit 2
        }
        Write-Host "restored: $p"
    }
}

Write-Host 'done. restart M1/console, then run: python scripts\verify.py --level all'
exit 0


