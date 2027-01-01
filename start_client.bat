@echo off
cd /d "%~dp0"

:: Always launch via the bundled private interpreter (runtime\pythonw.exe).
:: Never use the system "python" - it may be the wrong version / missing /
:: have student-uninstalled modules. Fall back to runtime\python.exe, then
:: system python only if no runtime is present (old package / pre-migration).
set "PYW=%~dp0runtime\pythonw.exe"
set "PYC=%~dp0runtime\python.exe"
if exist "%PYW%" (
    start "" "%PYW%" "%~dp0main_new.py"
    goto :eof
)
if exist "%PYC%" (
    "%PYC%" "%~dp0main_new.py"
) else (
    python main_new.py
)
if %errorlevel% neq 0 (
    echo.
    echo [ERROR]  %errorlevel%
    pause
)
