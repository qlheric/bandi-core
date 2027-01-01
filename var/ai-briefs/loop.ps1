$ErrorActionPreference = 'Continue'
$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$BriefDir = Join-Path $Root 'var\ai-briefs'
$Runner = Join-Path $BriefDir 'run_brief.cmd'
$Log = Join-Path $BriefDir 'loop.log'

function Write-Log([string]$msg) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Add-Content -Path $Log -Encoding UTF8
}

function Invoke-Brief([string]$tag) {
    Write-Log "run ($tag)"
    & cmd /c "`"$Runner`"" 2>&1 | ForEach-Object { Write-Log ("  " + $_) }
    $today = (Get-Date).ToString('yyyy-MM-dd')
    if (Test-Path (Join-Path $BriefDir "$today.md")) { Write-Log "archive ok: $today.md" }
    else { Write-Log "archive MISSING: $today.md" }
}

Write-Log 'loop start'
$now = Get-Date
$today = $now.ToString('yyyy-MM-dd')
$target = $now.Date.AddHours(8).AddMinutes(30)
if ($now -gt $target -and $now.Hour -lt 12 -and -not (Test-Path (Join-Path $BriefDir "$today.md"))) {
    Invoke-Brief 'catch-up'
}

while ($true) {
    $now = Get-Date
    $next = $now.Date.AddHours(8).AddMinutes(30)
    if ($next -le $now) { $next = $next.AddDays(1) }
    Write-Log ("next run at " + $next.ToString('yyyy-MM-dd HH:mm'))
    while ((Get-Date) -lt $next) { Start-Sleep -Seconds 30 }
    Invoke-Brief 'scheduled'
    Start-Sleep -Seconds 60
}
