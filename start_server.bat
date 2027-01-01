@echo off
setlocal
cd /d "%~dp0"
set "SERVER_PY=%~dp0runtime\python.exe"
if not exist "%SERVER_PY%" set "SERVER_PY=python"
set "ACTION=run"
if "%~1"=="-i" set "ACTION=install"
if "%~1"=="--install" set "ACTION=install"
if "%~1"=="-u" set "ACTION=uninstall"
if "%~1"=="--uninstall" set "ACTION=uninstall"
if "%~1"=="--status" set "ACTION=status"
if "%~1"=="--start" set "ACTION=start"
if "%~1"=="--stop" set "ACTION=stop"
if "%~1"=="--help" goto help
if "%~1"=="-h" goto help
if not "%~1"=="" if "%ACTION%"=="run" (
    echo Unknown option: %~1
    exit /b 2
)
call "%SERVER_PY%" "%~dp0tools\server_manage.py" %ACTION% --root "%~dp0."
set "SERVER_RC=%ERRORLEVEL%"
if not "%SERVER_RC%"=="0" echo Operation failed. See the log path above.
if not defined SERVER_NO_PAUSE pause
exit /b %SERVER_RC%
:help
echo Usage: start_server.bat [-i ^| -u ^| --start ^| --stop ^| --status]
echo No argument: start in foreground. Private runtime is preferred.
echo Thin ZIP requires Python and requirements.txt installed separately.
exit /b 0
