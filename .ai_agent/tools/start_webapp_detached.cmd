@echo off
rem Starts the web UI as a process of its own, not a child of the Claude desktop app.
rem The app's preview manager stops the servers it started and, with them, the drivers of every run (issue #104;
rem it stopped this one on 2026-11-08 15:09). A console started this way is an orphan once this script ends,
rem so no tree-kill from the app reaches it. Close its console window ("microwave-package web app") to stop it.
rem Each start writes its own log, .ai_agent\local\logs\webapp_<date>_<time>.log: the drivers of running jobs survive a restart of
rem the web app and keep the previous log open (a second process cannot open that file again).
rem To restart the web app without stopping those drivers, kill only the python that listens on port 5000 -- never its
rem process tree (no taskkill /T) -- and run this script again.
setlocal
cd /d "%~dp0\..\.."
if not exist ".ai_agent\local\logs" mkdir ".ai_agent\local\logs"
netstat -ano | findstr /R /C:":5000 .*LISTENING" >nul && (echo The web app is already listening on port 5000. & exit /b 0)
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set STAMP=%%i
start "microwave-package web app" /min cmd /c ".\webapp.cmd > .ai_agent\local\logs\webapp_%STAMP%.log 2>&1"
echo Started; the log is .ai_agent\local\logs\webapp_%STAMP%.log
