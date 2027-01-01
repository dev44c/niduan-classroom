"""Launch child processes in the active interactive user's desktop session.

This helper intentionally has no fallback to the service account: a process
which must display UI must either run with the active user's token or not run.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import subprocess
import sys
from dataclasses import dataclass


logger = logging.getLogger(__name__)

_INVALID_SESSION_ID = 0xFFFFFFFF
_TOKEN_ASSIGN_PRIMARY = 0x0001
_TOKEN_DUPLICATE = 0x0002
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_ADJUST_SESSIONID = 0x0100
_SECURITY_IMPERSONATION = 2
_TOKEN_PRIMARY = 1
_NORMAL_PRIORITY_CLASS = 0x00000020
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_WAIT_OBJECT_0 = 0x00000000
_IDENTITY_CLEANUP_TIMEOUT_MS = 1000


@dataclass(frozen=True)
class InteractiveProcessIdentity:
    """Identity sampled from a newly-created process handle before it is closed."""

    pid: int
    creation_time: int
    session_id: int


@dataclass(frozen=True)
class InteractiveLaunchCleanup:
    """PID retained only to send a scoped stop after identity setup failed."""

    pid: int


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", ctypes.c_ushort),
        ("cbReserved2", ctypes.c_ushort),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def quote_windows_command_line(argv: list[str]) -> str:
    """Quote argv using the Windows command-line parsing rules."""
    return subprocess.list2cmdline(argv)


def _configure_win32_apis(kernel32, wtsapi32, advapi32, userenv) -> None:
    """Declare the Win32 signatures used by this module exactly once per API set."""
    handle_ptr = ctypes.POINTER(wintypes.HANDLE)
    environment_ptr = ctypes.POINTER(ctypes.c_void_p)

    kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    wtsapi32.WTSQueryUserToken.argtypes = [wintypes.DWORD, handle_ptr]
    wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL
    advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        handle_ptr,
    ]
    advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessAsUserW.restype = wintypes.BOOL
    userenv.CreateEnvironmentBlock.argtypes = [environment_ptr, wintypes.HANDLE, wintypes.BOOL]
    userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
    userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    userenv.DestroyEnvironmentBlock.restype = wintypes.BOOL


def _load_win32_apis():
    kernel32 = ctypes.windll.kernel32
    wtsapi32 = ctypes.windll.wtsapi32
    advapi32 = ctypes.windll.advapi32
    userenv = ctypes.windll.userenv
    _configure_win32_apis(kernel32, wtsapi32, advapi32, userenv)
    return kernel32, wtsapi32, advapi32, userenv


def launch_in_active_user_session(
    argv: list[str], *, desktop: str = "winsta0\\default"
) -> tuple[bool, int, str]:
    """Start *argv* in the active user's session, returning ``(ok, pid, reason)``.

    The caller never receives a process handle and this function never waits
    for the child. A missing user token is a safe failure rather than a reason
    to start the UI under LocalSystem.
    """
    if sys.platform != "win32":
        return False, 0, "not_windows"
    if not argv:
        return False, 0, "empty_argv"

    token = _query_active_user_primary_token()
    if not token:
        return False, 0, "no_interactive_user_token"
    try:
        return _create_process_as_user(token, quote_windows_command_line(argv), desktop)
    finally:
        _close_handle(token)


def launch_in_active_user_session_with_identity(
    argv: list[str], *, desktop: str = "winsta0\\default"
) -> tuple[bool, InteractiveProcessIdentity | InteractiveLaunchCleanup | None, str]:
    """Start *argv* and return its identity captured from the creation handle.

    Unlike the legacy PID-only helper, this never reopens a numeric PID after
    CreateProcessAsUserW has returned.  That prevents a fast PID reuse from
    being mistaken for the interactive wallpaper host.
    """
    if sys.platform != "win32":
        return False, None, "not_windows"
    if not argv:
        return False, None, "empty_argv"
    token = _query_active_user_primary_token()
    if not token:
        return False, None, "no_interactive_user_token"
    try:
        return _create_process_as_user_with_identity(
            token, quote_windows_command_line(argv), desktop
        )
    finally:
        _close_handle(token)


def _query_active_user_primary_token() -> wintypes.HANDLE | None:
    """Return an owned primary token for the active console user, if any."""
    try:
        kernel32, wtsapi32, advapi32, _userenv = _load_win32_apis()
        session_id = int(kernel32.WTSGetActiveConsoleSessionId())
    except Exception:
        logger.exception("could not query the active console session")
        return None

    # Session 0 is non-interactive services; 0xFFFFFFFF means no active console.
    if session_id in (0, _INVALID_SESSION_ID):
        return None

    user_token = wintypes.HANDLE()
    try:
        if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(user_token)):
            return None
        primary_token = wintypes.HANDLE()
        access = (
            _TOKEN_ASSIGN_PRIMARY
            | _TOKEN_DUPLICATE
            | _TOKEN_QUERY
            | _TOKEN_ADJUST_DEFAULT
            | _TOKEN_ADJUST_SESSIONID
        )
        if not advapi32.DuplicateTokenEx(
            user_token,
            access,
            None,
            _SECURITY_IMPERSONATION,
            _TOKEN_PRIMARY,
            ctypes.byref(primary_token),
        ):
            return None
        return primary_token if primary_token.value else None
    except Exception:
        logger.exception("could not acquire active user primary token")
        return None
    finally:
        if user_token.value:
            _close_handle(user_token, kernel32)


def _create_process_as_user(
    token: wintypes.HANDLE, command_line: str, desktop: str
) -> tuple[bool, int, str]:
    """Create the process and release its environment and returned handles."""
    environment = ctypes.c_void_p()
    try:
        kernel32, _wtsapi32, advapi32, userenv = _load_win32_apis()
        if not userenv.CreateEnvironmentBlock(ctypes.byref(environment), token, False):
            return False, 0, f"create_environment_block_failed:{kernel32.GetLastError()}"

        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(_STARTUPINFOW)
        startup.lpDesktop = desktop
        process = _PROCESS_INFORMATION()
        mutable_command_line = ctypes.create_unicode_buffer(command_line)
        if not advapi32.CreateProcessAsUserW(
            token,
            None,
            mutable_command_line,
            None,
            None,
            False,
            _NORMAL_PRIORITY_CLASS | _CREATE_UNICODE_ENVIRONMENT,
            environment,
            None,
            ctypes.byref(startup),
            ctypes.byref(process),
        ):
            return False, 0, f"create_process_as_user_failed:{kernel32.GetLastError()}"
        try:
            pid = int(process.dwProcessId)
            return True, pid, "ok"
        finally:
            if process.hThread:
                _close_handle(wintypes.HANDLE(process.hThread), kernel32)
            if process.hProcess:
                _close_handle(wintypes.HANDLE(process.hProcess), kernel32)
    except Exception:
        logger.exception("CreateProcessAsUserW setup failed")
        return False, 0, "create_process_as_user_exception"
    finally:
        if environment.value:
            try:
                userenv.DestroyEnvironmentBlock(environment)
            except Exception:
                logger.exception("DestroyEnvironmentBlock failed")


def _identity_from_created_process_handle(
    kernel32, process_handle: wintypes.HANDLE, pid: int
) -> InteractiveProcessIdentity | None:
    """Read immutable process identity while the original creation handle lives."""
    created = wintypes.FILETIME()
    exited = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    session_id = wintypes.DWORD()
    if not kernel32.GetProcessTimes(
        process_handle, ctypes.byref(created), ctypes.byref(exited),
        ctypes.byref(kernel), ctypes.byref(user),
    ):
        return None
    if not kernel32.ProcessIdToSessionId(wintypes.DWORD(pid), ctypes.byref(session_id)):
        return None
    creation_time = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
    return InteractiveProcessIdentity(int(pid), creation_time, int(session_id.value))


def _create_process_as_user_with_identity(
    token: wintypes.HANDLE, command_line: str, desktop: str
) -> tuple[bool, InteractiveProcessIdentity | InteractiveLaunchCleanup | None, str]:
    """Create a process and capture identity before releasing its process handle."""
    environment = ctypes.c_void_p()
    try:
        kernel32, _wtsapi32, advapi32, userenv = _load_win32_apis()
        if not userenv.CreateEnvironmentBlock(ctypes.byref(environment), token, False):
            return False, None, f"create_environment_block_failed:{kernel32.GetLastError()}"
        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(_STARTUPINFOW)
        startup.lpDesktop = desktop
        process = _PROCESS_INFORMATION()
        mutable_command_line = ctypes.create_unicode_buffer(command_line)
        if not advapi32.CreateProcessAsUserW(
            token, None, mutable_command_line, None, None, False,
            _NORMAL_PRIORITY_CLASS | _CREATE_UNICODE_ENVIRONMENT, environment,
            None, ctypes.byref(startup), ctypes.byref(process),
        ):
            return False, None, f"create_process_as_user_failed:{kernel32.GetLastError()}"
        try:
            try:
                identity = _identity_from_created_process_handle(
                    kernel32, wintypes.HANDLE(process.hProcess), int(process.dwProcessId)
                )
            except Exception:
                # Identity sampling must never bypass cleanup merely because a
                # ctypes adapter or query unexpectedly raises.
                logger.exception("could not sample newly-created process identity")
                identity = None
            if identity is None:
                cleanup_ok = _terminate_created_process_for_identity_failure(
                    kernel32, wintypes.HANDLE(process.hProcess)
                )
                reason = (
                    "create_process_identity_unavailable_cleanup_terminated"
                    if cleanup_ok else "create_process_identity_unavailable_cleanup_failed"
                )
                # The supervisor must still overwrite its already-created
                # generation control file with stop.  It may not inspect or
                # terminate this PID after the original handle is released.
                return False, InteractiveLaunchCleanup(int(process.dwProcessId)), reason
            return True, identity, "ok"
        finally:
            if process.hThread:
                _close_handle(wintypes.HANDLE(process.hThread), kernel32)
            if process.hProcess:
                _close_handle(wintypes.HANDLE(process.hProcess), kernel32)
    except Exception:
        logger.exception("CreateProcessAsUserW identity setup failed")
        return False, None, "create_process_as_user_exception"
    finally:
        if environment.value:
            try:
                userenv.DestroyEnvironmentBlock(environment)
            except Exception:
                logger.exception("DestroyEnvironmentBlock failed")


def _terminate_created_process_for_identity_failure(kernel32, process_handle: wintypes.HANDLE) -> bool:
    """Best-effort cleanup using the original owned process handle only."""
    try:
        if not kernel32.TerminateProcess(process_handle, 1):
            return False
        return kernel32.WaitForSingleObject(
            process_handle, _IDENTITY_CLEANUP_TIMEOUT_MS
        ) == _WAIT_OBJECT_0
    except Exception:
        logger.exception("could not clean up process without an identity")
        return False


def _close_handle(handle: wintypes.HANDLE, kernel32=None) -> None:
    """Best-effort close for Win32 handles owned by this module."""
    try:
        if kernel32 is None:
            kernel32, _wtsapi32, _advapi32, _userenv = _load_win32_apis()
        kernel32.CloseHandle(handle)
    except Exception:
        logger.exception("CloseHandle failed")


@dataclass
class UserProcessHandle:
    """Own the creation handle until the UI supervisor releases it."""
    handle: object
    pid: int
    creation_time: object
    session_id: int
    user_sid: str

    def is_alive(self) -> bool:
        import win32event
        return self.handle is not None and win32event.WaitForSingleObject(self.handle, 0) == 258

    def terminate(self) -> None:
        import win32api
        if self.is_alive():
            win32api.TerminateProcess(self.handle, 1)

    def close(self) -> None:
        if self.handle is not None:
            self.handle.Close()
            self.handle = None


def launch_in_active_user_session_owned(
    argv: list[str], *, expected_session: int, expected_sid: str,
) -> tuple[UserProcessHandle | None, str]:
    """Create UI with the user's environment; never fall back to SYSTEM."""
    if sys.platform != 'win32' or not argv:
        return None, 'unsupported_launch'
    import os
    import win32api
    import win32con
    import win32process
    import win32profile
    import win32security
    import win32ts
    from .ui_process_transport import active_user_identity
    token = process = thread = None
    try:
        if active_user_identity() != (expected_session, expected_sid):
            return None, 'interactive_user_changed'
        token = win32ts.WTSQueryUserToken(expected_session)
        actual_sid = win32security.ConvertSidToStringSid(
            win32security.GetTokenInformation(token, win32security.TokenUser)[0])
        if actual_sid != expected_sid:
            return None, 'interactive_user_changed'
        environment = win32profile.CreateEnvironmentBlock(token, False)
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = 'winsta0\\default'
        # Installation root is trusted and independent of service's current directory.
        cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        process, thread, pid, _ = win32process.CreateProcessAsUser(
            token, argv[0], quote_windows_command_line(argv), None, None, False,
            win32con.CREATE_UNICODE_ENVIRONMENT | win32con.CREATE_NO_WINDOW,
            environment, cwd, startup)
        created = win32process.GetProcessTimes(process)['CreationTime']
        result = UserProcessHandle(process, pid, created, expected_session, expected_sid)
        process = None  # transfer ownership
        return result, 'ok'
    except Exception as exc:
        return None, 'user_launch_failed:' + str(getattr(exc, 'winerror', type(exc).__name__))
    finally:
        if process is not None:
            try:
                win32api.TerminateProcess(process, 1)
            finally:
                process.Close()
        if thread is not None:
            thread.Close()
        if token is not None:
            token.Close()
