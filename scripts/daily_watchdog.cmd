@echo off
rem ============================================================================
rem  Daily report watchdog - auto-restart when the daily report loop dies.
rem  (TASK-032 / T12b)  User-level autostart, NO administrator rights needed.
rem
rem  THIS FILE IS A TEMPLATE (source of truth) - it lives in the repo.
rem  scripts\install_autostart.ps1 renders it into var\daily_watchdog.cmd
rem  and replaces these placeholders:
rem      __REPO__      repo root
rem      __PYTHON__    this repo's .venv python.exe
rem      __DAILY__     absolute path of the daily report CLI
rem      __LOGFILE__   absolute path of the log file
rem      __LOGDIR__    log directory
rem
rem  Loop: start `daily_report.py --loop` -> it exits -> wait 5s -> restart.
rem  Forever.  The daily loop sleeps until 09:00 on its own; this watchdog is
rem  what brings it back when the process dies (crash / kill / reboot of a
rem  child process).  Without it a dead daily loop stays dead until the next
rem  user logon - the daily card would silently go missing.
rem
rem  WHY NO LOG ROTATION HERE:
rem    The daily log is tiny (one line per day plus a restart marker).
rem    The rotating variant lives in scripts\feishu_watchdog.cmd.
rem
rem  WHY ASCII-ONLY COMMENTS:
rem    cmd.exe reads .cmd files using the system ANSI code page (GBK on this
rem    machine).  A UTF-8 file with Chinese comments gets decoded as garbage,
rem    and cmd then tries to EXECUTE the garbled lines as commands.  Keeping this
rem    file pure ASCII makes it safe on any locale.
rem
rem  WHY NO `timeout` FOR THE DELAY:
rem    1) a bare `timeout` resolves to GNU coreutils `timeout` when Git Bash
rem       is on PATH (it rejects the /t switch) => the loop spins with no delay;
rem    2) the Windows timeout.exe itself refuses to run when stdin is
rem       redirected ("Input redirection is not supported") and returns
rem       immediately => same spin-without-delay problem.
rem    `ping -n 6` sleeps ~5s and works with redirected stdin.
rem
rem  The "daily-watchdog:" echo line is redirected into the log file as well,
rem  so the log alone tells the whole story: daily loop died -> restarting in
rem  5s -> new loop logs "next daily report at ...".
rem ============================================================================
cd /d "__REPO__"
set "LOGFILE=__LOGFILE__"
set "LOGDIR=__LOGDIR__"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" 2>nul

:loop
"__PYTHON__" "__DAILY__" --loop >> "%LOGFILE%" 2>&1
echo %date% %time% daily-watchdog: report loop exited, restart in 5s >> "%LOGFILE%"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
