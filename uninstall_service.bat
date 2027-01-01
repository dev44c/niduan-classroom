@echo off
setlocal
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Run this script as administrator.
    pause
    exit /b 1
)
if exist "runtime\python.exe" (
    "runtime\python.exe" watchdog.py --uninstall
) else (
    call python watchdog.py --uninstall
)
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo [ERROR] Uninstall was cancelled or failed. The client was not fully removed.
) else (
    echo Service uninstall completed.
)
pause
exit /b %RESULT%
