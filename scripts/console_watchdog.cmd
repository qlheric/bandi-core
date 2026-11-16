@echo off
rem Bandi console watchdog: keep 127.0.0.1:18086 alive.
rem ASCII only. User-level, no admin.
cd /d "G:\Agentwork_v2"
set "PY=G:\Agentwork_v2\.venv\Scripts\python.exe"
set "LOG=G:\Agentwork_v2\var\console.log"
if not exist "%LOG%" type nul > "%LOG%"

:loop
rem rotate at 10 MB on each restart (best-effort; Windows built-in only)
for %%F in ("%LOG%") do if %%~zF GTR 10485760 move /Y "%LOG%" "%LOG%.1" >nul 2>&1
"%PY%" "G:\Agentwork_v2\scripts\console.py" --no-open >> "%LOG%" 2>&1
echo %date% %time% watchdog: console exited, restart in 5s >> "%LOG%"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
