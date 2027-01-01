@echo off
REM Lock down the install directory so unprivileged users (students) can't
REM modify any deployed file. The Windows service (LocalSystem) and admins
REM retain full control.
REM
REM ProgramData state (logs / SQLite) stays writable by Users.
REM This batch is idempotent: running it again applies the same ACL.

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [error] need admin privileges
    pause
    exit /b 1
)

cd /d %~dp0
echo ============================================
echo   harden install directory ACL
echo ============================================
echo.
echo target: %~dp0
echo.

REM IMPORTANT: /inheritance:r and /grant MUST be a single icacls invocation.
REM Running "icacls DIR /inheritance:r" on its own leaves DIR with an EMPTY DACL
REM (no ACE for anyone, not even Administrators). cmd.exe reads this .bat file
REM line-by-line from disk while it runs, so the instant the install dir loses
REM its ACL the running script can no longer be read -> cmd aborts BEFORE the
REM following /grant can restore access, terminating the whole install and
REM leaving the directory permanently locked. Combining /inheritance:r with
REM /grant:r writes the final DACL (with the grants) in one atomic step, so
REM there is never an empty-DACL window. Do NOT split these back into two lines.
echo [1/2] harden install dir (remove inheritance + grant, atomic)...
icacls "%~dp0." /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "Users:(OI)(CI)RX" >nul
if errorlevel 1 (
    echo [error] icacls hardening of install dir failed
    pause
    exit /b 1
)

echo [2/2] ensure ProgramData state dir is writable by Users...
set "PD_DIR=%PROGRAMDATA%\ClassroomControl\client"
if not exist "%PD_DIR%" mkdir "%PD_DIR%" >nul 2>&1
REM Same atomic rule here (empty-DACL window would leave the state dir locked).
icacls "%PD_DIR%" /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "Users:(OI)(CI)M" >nul
if errorlevel 1 (
    echo [warn] could not lock down ProgramData state, continuing
)

echo.
echo ============================================
echo   ACL hardening complete
echo ============================================
echo.
echo install dir: %~dp0
echo   - SYSTEM/Administrators: full control
echo   - Users: read + execute only
echo.
echo state dir: %PD_DIR%
echo   - Users: modify (logs/db are writable)
echo.
echo NOTE: if a student belongs to the local Administrators group
echo (uncommon in school deployments) this hardening can be bypassed.
echo This is an OS-level limitation; treat ACL as defense-in-depth.
echo.
