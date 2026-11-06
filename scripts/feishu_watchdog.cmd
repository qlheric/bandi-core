@echo off
rem ============================================================================
rem  Feishu gateway watchdog - auto-restart when the gateway dies.
rem  (TASK-028 / T11f)  User-level autostart, NO administrator rights needed.
rem
rem  THIS FILE IS A TEMPLATE (source of truth) - it lives in the repo.
rem  scripts\install_autostart.ps1 renders it into var\feishu_watchdog.cmd
rem  and replaces these placeholders:
rem      __REPO__      repo root
rem      __PYTHON__    this repo's .venv python.exe
rem      __GATEWAY__   absolute path of the gateway CLI
rem      __LOGFILE__   absolute path of the log file
rem      __LOGDIR__    log directory
rem      __MAXBYTES__  log rotation threshold in bytes
rem
rem  Loop: start gateway -> it exits -> wait 5s -> restart. Forever.
rem  Rotation: when the log exceeds the threshold, rotate it to .1 (keep ONE).
rem
rem  WHY ASCII-ONLY COMMENTS:
rem    cmd.exe reads .cmd files using the system ANSI code page (GBK on this
rem    machine).  A UTF-8 file with Chinese comments gets decoded as garbage,
rem    and cmd then tries to EXECUTE the garbled lines as commands.  Keeping this
rem    file pure ASCII makes it safe on any locale.
rem
rem  WHY NO `--log-file` HERE:
rem    The gateway's own --log-file writes to the file via a logging handler.
rem    Combining that with this file's `>>` redirect would write every line
rem    TWICE.  Here the redirect owns the file; rotation is done by :maybe_rotate.
rem ============================================================================
cd /d "__REPO__"
set "LOGFILE=__LOGFILE__"
set "LOGDIR=__LOGDIR__"
set "MAXBYTES=__MAXBYTES__"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" 2>nul

:loop
call :maybe_rotate
"__PYTHON__" "__GATEWAY__" start --worker >> "%LOGFILE%" 2>&1
echo %date% %time% watchdog: gateway exited, restart in 5s >> "%LOGFILE%"
rem Delay ~5s with ping instead of timeout:
rem   1) a bare `timeout` resolves to GNU coreutils `timeout` when Git Bash
rem      is on PATH (it rejects the /t switch) => the loop spins with no delay;
rem   2) the Windows timeout.exe itself refuses to run when stdin is
rem      redirected ("Input redirection is not supported") and returns
rem      immediately => same spin-without-delay problem.
rem   `ping -n 6` sleeps ~5s and works with redirected stdin.
rem
rem The two "watchdog:" echo lines are redirected into the log file as
rem well, so the log alone tells the whole story: gateway died ->
rem restarting in 5s -> new process connected to wss://.
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop

:maybe_rotate
rem Rotate when the log exceeds the threshold -> .1 (keep only ONE copy).
rem
rem Uses copy + truncate (NOT move):
rem   - `move` fails on Windows while a handle is still open on the file;
rem   - copy+truncate keeps the original path usable by this file's `>>`.
rem
rem The size is read with `for %%A in (...) do set "SIZE=%%~zA"` and compared
rem inside an `if defined` guard, so an unreadable/empty file never makes
rem cmd choke on an undefined variable.
if not exist "%LOGFILE%" exit /b 0
set "SIZE="
for %%A in ("%LOGFILE%") do set "SIZE=%%~zA"
if not defined SIZE exit /b 0
if %SIZE% LEQ %MAXBYTES% exit /b 0
del /q "%LOGFILE%.1" 2>nul
copy /y "%LOGFILE%" "%LOGFILE%.1" >nul
type nul > "%LOGFILE%"
echo %date% %time% watchdog: log rotated >> "%LOGFILE%"
exit /b 0
