@echo off

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [error]
    pause
    exit /b 1
)

cd /d %~dp0
echo ============================================
echo   install classroom service
echo ============================================
echo.

:: Run the installer via the bundled private interpreter when present, so the
:: nssm service is registered against runtime\python.exe (watchdog computes
:: PYTHON_EXE = private runtime). Falls back to system python for old packages.
set "PYEXE=python"
if exist "%~dp0runtime\python.exe" set "PYEXE=%~dp0runtime\python.exe"
"%PYEXE%" watchdog.py --install
if errorlevel 1 (
    echo.
    echo [error] service registration failed ^(most likely tools\nssm.exe is
    echo         missing, or this window is not running as administrator^).
    echo         Without the LocalSystem service the watchdog runs as a normal
    echo         user, lacks SeTcbPrivilege, and cross-session client launch
    echo         fails with error 1314. Fix the cause above, then re-run.
    pause
    exit /b 1
)

echo.
echo ============================================
echo   harden install directory ACL
echo ============================================
echo.
call "%~dp0install_acl.bat"
if errorlevel 1 (
    echo [warn] ACL hardening returned non-zero; continuing anyway
)

echo.
echo ============================================
echo   install interception driver (optional)
echo ============================================
echo.

set "INTCP_DIR=%~dp0tools\interception"
if not exist "%INTCP_DIR%\install-interception.exe" (
    echo [skip] tools\interception\install-interception.exe not found
    echo.
    echo        remote keyboard/mouse will use pyautogui ^(may be
    echo        blocked by AV self-protection^).
    goto :done
)
if not exist "%INTCP_DIR%\interception.dll" (
    echo [error] tools\interception\interception.dll missing
    goto :done
)

echo  copying interception.dll to %~dp0 ...
copy /y "%INTCP_DIR%\interception.dll" "%~dp0interception.dll" >nul
if errorlevel 1 (
    echo [error] copy failed ^(is a client process holding the old dll?^)
    goto :done
)

echo  running install-interception.exe /install ...
pushd "%INTCP_DIR%"
install-interception.exe /install
set "INTCP_RC=%errorlevel%"
popd
if not "%INTCP_RC%"=="0" (
    echo [warn] installer exit code %INTCP_RC% ^(likely already installed^)
)

echo.
echo ============================================
echo   [important] REBOOT required for driver
echo   kernel input injection takes effect only
echo   after the next Windows restart.
echo ============================================

:done
echo.
echo ============================================
echo   check/install WebView2 Runtime (optional)
echo ============================================
echo.

if exist "%~dp0client\native\classroom_ui_host.exe" (
    "%~dp0client\native\classroom_ui_host.exe" --probe >nul 2>&1
    if not errorlevel 1 (
        echo [ok] WebView2 Runtime is already installed.
        goto :wv2_done
    )
)

set "WV2_INSTALLER="
if exist "%~dp0tools\webview2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe" (
    set "WV2_INSTALLER=%~dp0tools\webview2\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
) else if exist "%~dp0tools\webview2\MicrosoftEdgeWebView2Setup.exe" (
    set "WV2_INSTALLER=%~dp0tools\webview2\MicrosoftEdgeWebView2Setup.exe"
)

if defined WV2_INSTALLER (
    echo  installing WebView2 Runtime silently ^(this may take 1-2 minutes^)...
    "%WV2_INSTALLER%" /silent /install
    set "WV2_RC=%errorlevel%"
    if exist "%~dp0client\native\classroom_ui_host.exe" (
        "%~dp0client\native\classroom_ui_host.exe" --probe >nul 2>&1
        if not errorlevel 1 (
            echo [ok] WebView2 Runtime installed successfully.
            goto :wv2_done
        )
    )
    echo [warn] WebView2 installer finished with exit code %WV2_RC%.
    echo        Student UI will fall back to Python Tkinter until WebView2 is available.
) else (
    echo [skip] WebView2 Runtime not detected and no installer found under tools\webview2\.
    echo        Student UI will automatically fall back to Python Tkinter windows.
    echo        To enable modern WebView2 UI, place MicrosoftEdgeWebView2RuntimeInstallerX64.exe
    echo        in tools\webview2\ and re-run, or run it with /silent /install.
)

:wv2_done
echo.
echo ============================================
echo   success
echo ============================================
echo.
pause
