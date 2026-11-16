# Bandi console autostart (user-level, no admin).
# Installs a hidden watchdog in the user's Startup folder so 18086 survives DSH/desktop restarts.
param(
    [switch]$Uninstall,
    [switch]$StartNow
)

$ErrorActionPreference = 'Stop'
$repo = 'G:\Agentwork_v2'
$watchdog = Join-Path $repo 'scripts\console_watchdog.cmd'
$startup = [Environment]::GetFolderPath('Startup')
$vbs = Join-Path $startup 'bandi-console.vbs'

if ($Uninstall) {
    if (Test-Path $vbs) { Remove-Item $vbs -Force }
    Write-Host "Removed $vbs (watchdog/log kept)"
    exit 0
}

if (-not (Test-Path $watchdog)) { throw "watchdog missing: $watchdog" }
$vbsBody = @'
' Bandi console autostart: hidden watchdog, user-level Startup.
' ASCII only (wscript uses ANSI code page).
Set sh = CreateObject("WScript.Shell")
sh.Run "cmd /c ""G:\Agentwork_v2\scripts\console_watchdog.cmd""", 0, False
'@
# VBS must be pure ASCII; fail loudly if not.
if ($vbsBody.ToCharArray() | Where-Object { [int]$_ -gt 127 }) { throw 'VBS must be ASCII only' }
Set-Content -Path $vbs -Value $vbsBody -Encoding ASCII
Write-Host "Installed $vbs"

if ($StartNow) {
    Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"')
    Write-Host 'Started hidden watchdog'
}
