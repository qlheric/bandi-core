@echo off
rem ============================================================================
rem  M1 (Java control-plane) watchdog - auto-restart when M1 dies.
rem  (TASK-037 / T13-2b)  User-level autostart, NO administrator rights needed.
rem
rem  THIS FILE IS A TEMPLATE (source of truth) - it lives in the repo.
rem  scripts\install_autostart.ps1 renders it into var\m1_watchdog.cmd
rem  and replaces these placeholders:
rem      __PWSH__       full path of pwsh.exe (PowerShell 7)
rem      __SERVE__      full path of scripts\m1_serve.ps1 (the foreground launcher)
rem      __LOG__        full path of the log file
rem
rem  Loop: start `m1_serve.ps1` -> it exits -> wait 5s -> restart. Forever.
rem
rem  WHY A POWERSHELL LAUNCHER AND NOT `java` DIRECTLY:
rem    starting M1 by hand is a long, error-prone command line:
rem      java -cp <classes>;<deps> agentrun.controlplane.http.RunApiServer
rem           --port=18085 --data-dir=var\m1-r2
rem    The classpath has to be computed by Maven, and the data dir must be
rem    var\m1-r2 (never %TEMP%).  scripts\m1_serve.ps1 does that once, so the
rem    watchdog only has to run one script and read its exit code.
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
rem  The "m1-watchdog:" echo line is redirected into the log file as well,
rem  so the log alone tells the whole story: M1 died -> restarting in 5s ->
rem  new M1 logs its startup line.
rem ============================================================================
set "LOGFILE=__LOG__"

:loop
"__PWSH__" -NoProfile -File "__SERVE__" >> "__LOG__" 2>&1
echo %date% %time% m1-watchdog: serve exited, restart in 5s >> "__LOG__"
"%SystemRoot%\System32\ping.exe" -n 6 127.0.0.1 >nul
goto loop
