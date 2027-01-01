"""Active-input-desktop detection for the secure-desktop agent.

Classifies the current input desktop (Default / Winlogon / Screen-saver) so the
agent knows when the OS has switched to the secure desktop. Pure helpers are
unit-tested; the live Win32 read degrades to a safe default off-Windows.
"""
from __future__ import annotations

import logging
import sys

logger = logging.getLogger("secure_agent.desktop")

_NAME_MAP = {
    "default": "Default",
    "winlogon": "Winlogon",
    "screen-saver": "ScreenSaver",
}


def classify_desktop_name(name: str) -> str:
    """Map a raw desktop object name to a stable kind string."""
    return _NAME_MAP.get((name or "").strip().lower(), "Unknown")


def get_desktop_state() -> dict:
    """Read the current input desktop, console session id, and user-present flag.

    Returns a safe default off-Windows or on any failure (never raises).
    """
    state = {"desktop": "Unknown", "session_id": -1, "user_present": False}
    if sys.platform != "win32":
        return state
    try:
        import ctypes
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        wtsapi32 = ctypes.windll.wtsapi32

        GENERIC_READ = 0x80000000
        UOI_NAME = 2

        h = user32.OpenInputDesktop(0, False, GENERIC_READ)
        if h:
            try:
                needed = wt.DWORD(0)
                buf = ctypes.create_unicode_buffer(256)
                user32.GetUserObjectInformationW(
                    h, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
                )
                state["desktop"] = classify_desktop_name(buf.value)
            finally:
                user32.CloseDesktop(h)
        else:
            # OpenInputDesktop commonly fails when the secure desktop is active
            # and not openable from this context -> treat as Winlogon.
            state["desktop"] = "Winlogon"

        session_id = kernel32.WTSGetActiveConsoleSessionId()
        state["session_id"] = int(session_id) if session_id != 0xFFFFFFFF else -1

        token = wt.HANDLE(0)
        if state["session_id"] >= 0 and wtsapi32.WTSQueryUserToken(
            wt.DWORD(state["session_id"]), ctypes.byref(token)
        ):
            state["user_present"] = True
            kernel32.CloseHandle(token)
    except Exception:
        logger.exception("get_desktop_state failed")
    return state
