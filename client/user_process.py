"""Launch a process with the active interactive user's security context.

The client service commonly runs as LocalSystem.  Starting a dispatched file
directly from that service makes installers inherit SYSTEM and its current
directory.  This module obtains the active console user's token and uses it
for ordinary launches.  Elevated launches run a small PowerShell command in
that same user context; ``Start-Process -Verb RunAs`` then asks UAC to elevate
the logged-in user rather than LocalSystem.
"""
from __future__ import annotations

import base64
import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path


# Compiled only when the user's file has no registered default application.
# OAIF_EXEC opens the selected file instead of merely showing Settings.
_OPEN_WITH_INTEROP = r"""
using System;
using System.Runtime.InteropServices;
public static class ClassroomFileOpen {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct OpenAsInfo {
        [MarshalAs(UnmanagedType.LPWStr)] public string File;
        [MarshalAs(UnmanagedType.LPWStr)] public string Class;
        public uint Flags;
    }
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SHOpenWithDialog(IntPtr parent, ref OpenAsInfo info);
    public static void Show(string file) {
        var info = new OpenAsInfo { File = file, Flags = 0x00000004 };
        Marshal.ThrowExceptionForHR(SHOpenWithDialog(IntPtr.Zero, ref info));
    }
}
"""


def _windows_error(kernel32) -> str:
    code = int(kernel32.GetLastError())
    return f"Win32 error {code}" if code else "Win32 API call failed"


def _quote_ps(value: str) -> str:
    """Return a value as a PowerShell single-quoted literal."""
    return "'" + str(value or "").replace("'", "''") + "'"


def _powershell_start_command(
    executable: str,
    params: str,
    cwd: str,
    *,
    elevate: bool,
) -> tuple[str, str]:
    """Build a user-session Windows shell launcher.

    ``CreateProcessAsUserW`` cannot directly start shell-associated files such
    as .cmd/.bat and gives poor feedback for several installer wrappers.  A
    short PowerShell launcher uses the normal Windows shell semantics while
    still running inside the student's interactive session. Do not emit an
    empty ``ArgumentList``: Start-Process rejects an empty value on some
    PowerShell versions.
    """
    script_parts = ["$ErrorActionPreference = 'Stop'"]
    if elevate:
        script_parts.append(
            "$start = @{ FilePath = " + _quote_ps(executable)
            + "; WorkingDirectory = " + _quote_ps(cwd) + "; Verb = 'RunAs' }"
        )
        if params:
            script_parts.append(f"$start.ArgumentList = {_quote_ps(params)}")
    # Shell activation (Office DDE, Photos/UWP, an existing viewer) can succeed
    # without creating a process. PassThru/null-process checks reject that valid
    # result. A terminating shell error, rather than a PID, signals failure.
    if elevate:
        script_parts.append("Start-Process @start")
    else:
        # Start-Process discards the native error code. Use Process directly so
        # only ERROR_NO_ASSOCIATION triggers the chooser, never access failures.
        script_parts.extend([
            "$process = New-Object System.Diagnostics.Process",
            "$process.StartInfo.UseShellExecute = $true",
            "$process.StartInfo.FileName = " + _quote_ps(executable),
            "$process.StartInfo.WorkingDirectory = " + _quote_ps(cwd),
            "$process.StartInfo.Arguments = " + _quote_ps(params),
        ])
        script_parts.append(
            "try { [void]$process.Start() } catch { "
            "$cause = $_.Exception; "
            "while ($null -ne $cause -and "
            "$cause -isnot [System.ComponentModel.Win32Exception]) { "
            "$cause = $cause.InnerException }; "
            "if ($null -eq $cause -or $cause.NativeErrorCode -ne 1155) { throw }; "
            "Add-Type -TypeDefinition " + _quote_ps(_OPEN_WITH_INTEROP) + "; "
            "[ClassroomFileOpen]::Show($process.StartInfo.FileName) "
            "} finally { $process.Dispose() }"
        )
    script = "; ".join(script_parts)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return (
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        f"-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {encoded}",
    )


def _elevation_command(executable: str, params: str, cwd: str) -> tuple[str, str]:
    """Backward-compatible wrapper for callers/tests of the old helper."""
    return _powershell_start_command(executable, params, cwd, elevate=True)


def _active_user_token():
    """Return a duplicated primary token for the active console user.

    The caller owns the returned handle and must close it.  This path is
    intentionally Windows-only: WTSQueryUserToken is the service-safe API for
    bridging from Session 0 to the visible user's session.
    """
    kernel32 = ctypes.windll.kernel32
    wtsapi32 = ctypes.windll.wtsapi32
    advapi32 = ctypes.windll.advapi32

    session_id = int(kernel32.WTSGetActiveConsoleSessionId())
    if session_id in (0, 0xFFFFFFFF):
        return None, "No active interactive user session"

    raw_token = wintypes.HANDLE(0)
    if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(raw_token)):
        return None, f"WTSQueryUserToken failed ({_windows_error(kernel32)})"

    TOKEN_ASSIGN_PRIMARY = 0x0001
    TOKEN_DUPLICATE = 0x0002
    TOKEN_QUERY = 0x0008
    TOKEN_ADJUST_DEFAULT = 0x0080
    TOKEN_ADJUST_SESSIONID = 0x0100
    SECURITY_IMPERSONATION = 2
    TOKEN_PRIMARY = 1
    primary = wintypes.HANDLE(0)
    try:
        ok = advapi32.DuplicateTokenEx(
            raw_token,
            TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID,
            None,
            SECURITY_IMPERSONATION,
            TOKEN_PRIMARY,
            ctypes.byref(primary),
        )
        if not ok:
            return None, f"DuplicateTokenEx failed ({_windows_error(kernel32)})"
        return primary, ""
    finally:
        kernel32.CloseHandle(raw_token)


def _current_process_is_system() -> bool:
    """Return whether the current process token is LocalSystem.

    A watchdog-launched SYSTEM process may deliberately carry the student's
    environment block, so environment variables such as ``USERNAME`` cannot
    establish the process identity.  If token inspection itself fails, return
    True as the safe default: falling back to a direct launch would otherwise
    risk starting the dispatched file as SYSTEM.
    """
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        TOKEN_QUERY = 0x0008
        TOKEN_USER = 1
        WIN_LOCAL_SYSTEM_SID = 22

        class SID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

        class TOKEN_USER_INFO(ctypes.Structure):
            _fields_ = [("User", SID_AND_ATTRIBUTES)]

        token = wintypes.HANDLE(0)
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            return True
        try:
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, TOKEN_USER, None, 0, ctypes.byref(size))
            if not size.value:
                return True
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                token, TOKEN_USER, buffer, size, ctypes.byref(size),
            ):
                return True
            user = ctypes.cast(buffer, ctypes.POINTER(TOKEN_USER_INFO)).contents
            return bool(advapi32.IsWellKnownSid(user.User.Sid, WIN_LOCAL_SYSTEM_SID))
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return True


def _launch_current_user(executable: str, params: str, cwd: str, *, elevate: bool) -> dict:
    """Launch directly when this client is already running as the user."""
    try:
        launcher, launcher_params = _powershell_start_command(
            executable, str(params or ""), cwd, elevate=elevate,
        )
        command_line = f'"{launcher}" {launcher_params}'
        result = subprocess.run(
            command_line,
            cwd=cwd or None,
            shell=False,
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            detail = str(result.stderr or result.stdout or "").strip()
            return {
                "ok": False,
                "error": f"Start-Process failed (exit code {result.returncode}): {detail[:300]}",
            }
        return {"ok": True, "error": ""}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"Launch failed: {exc}"}


def _create_process_as_user(token, executable: str, params: str, cwd: str, *, wait: bool) -> dict:
    """Create one user-context process and optionally await the UAC launcher."""
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    userenv = ctypes.windll.userenv

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    environment = ctypes.c_void_p()
    environment_created = bool(userenv.CreateEnvironmentBlock(ctypes.byref(environment), token, False))
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = "winsta0\\default"
    pi = PROCESS_INFORMATION()

    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    command_line = f'"{executable}"'
    if params:
        command_line += f" {params}"
    mutable_command_line = ctypes.create_unicode_buffer(command_line)
    try:
        ok = advapi32.CreateProcessAsUserW(
            token,
            None,
            mutable_command_line,
            None,
            None,
            False,
            CREATE_UNICODE_ENVIRONMENT if environment_created else 0,
            environment if environment_created else None,
            cwd or None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            return {"ok": False, "error": f"CreateProcessAsUserW failed ({_windows_error(kernel32)})"}

        try:
            if wait:
                WAIT_OBJECT_0 = 0
                WAIT_TIMEOUT = 258
                status = kernel32.WaitForSingleObject(pi.hProcess, 300000)
                if status == WAIT_TIMEOUT:
                    return {"ok": False, "error": "Timed out waiting for launch confirmation"}
                if status != WAIT_OBJECT_0:
                    return {"ok": False, "error": f"WaitForSingleObject failed ({_windows_error(kernel32)})"}
                exit_code = wintypes.DWORD(1)
                if not kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code)):
                    return {"ok": False, "error": f"GetExitCodeProcess failed ({_windows_error(kernel32)})"}
                if exit_code.value != 0:
                    return {
                        "ok": False,
                        "error": f"Start-Process failed or UAC was cancelled (exit code {exit_code.value})",
                    }
            return {"ok": True, "error": ""}
        finally:
            kernel32.CloseHandle(pi.hProcess)
            kernel32.CloseHandle(pi.hThread)
    finally:
        if environment_created:
            userenv.DestroyEnvironmentBlock(environment)


def launch_as_active_user(executable: str, params: str = "", cwd: str = "", elevate: bool = False) -> dict:
    """Launch a file as the active user, requesting that user's UAC if needed."""
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}

    executable = str(executable or "").strip()
    if not executable:
        return {"ok": False, "error": "Executable path is empty"}
    cwd = str(cwd or Path(executable).parent)

    token, error = _active_user_token()
    if token is None:
        # WTSQueryUserToken is restricted to services.  If this process was
        # launched manually by the logged-in user, it already has the intended
        # identity and may safely launch directly.  Never use this fallback
        # from LocalSystem, or the service would again launch as SYSTEM.
        if not _current_process_is_system():
            return _launch_current_user(executable, str(params or ""), cwd, elevate=elevate)
        return {"ok": False, "error": error}
    try:
        # Always use a shell launcher inside the active user's session. Besides
        # supporting shell-associated files, waiting for this short launcher
        # lets us report a real launch/UAC error instead of claiming success as
        # soon as an intermediate process was created.
        launcher, launcher_params = _powershell_start_command(
            executable, str(params or ""), cwd, elevate=elevate,
        )
        return _create_process_as_user(
            token, launcher, launcher_params, cwd, wait=True,
        )
    finally:
        ctypes.windll.kernel32.CloseHandle(token)
