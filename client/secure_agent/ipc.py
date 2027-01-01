"""Named-pipe control channel for the secure-desktop agent.

Pure helpers (encode/decode/dispatch) are unit-tested. `serve()` is the Windows
named-pipe server loop; its DACL restricts the pipe to SYSTEM so a logged-in
student process cannot drive the agent.
"""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger("secure_agent.ipc")

PROTOCOL_VERSION = 1
PIPE_NAME = r"\\.\pipe\ClassroomSecureAgent"
_VALID_MODES = {"none", "lock", "broadcast", "exam"}


def encode_message(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def decode_message(line: bytes) -> dict:
    return json.loads(line.decode("utf-8").strip())


def dispatch(state, msg: dict) -> dict:
    """Pure request handler. `state` exposes get_desktop_state / set_managed_state."""
    verb = msg.get("verb")
    if verb == "ping":
        return {"ok": True, "protocol_version": PROTOCOL_VERSION}
    if verb == "get_desktop_state":
        out = dict(state.get_desktop_state())
        out["ok"] = True
        return out
    if verb == "set_managed_state":
        mode = msg.get("mode")
        if mode not in _VALID_MODES:
            return {"ok": False, "error": "bad_mode"}
        try:
            session_id = int(msg.get("session_id", -1))
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_session_id"}
        state.set_managed_state(mode, session_id)
        return {"ok": True}
    return {"ok": False, "error": "unknown_verb"}


def serve(state, stop_event) -> None:
    """Blocking named-pipe server (Windows). One client at a time is enough:
    the only caller is the single primary connection (main / watchdog)."""
    import sys
    if sys.platform != "win32":
        logger.warning("ipc.serve: not on Windows, no-op")
        return
    try:
        import win32pipe  # type: ignore
        import win32file  # type: ignore
        import pywintypes  # type: ignore
    except ImportError:
        logger.warning("ipc.serve: pywin32 unavailable, IPC channel disabled")
        return

    # SYSTEM-only DACL: only Local System may connect.
    sa = _system_only_security_attributes()
    while not stop_event.is_set():
        handle = None
        try:
            handle = win32pipe.CreateNamedPipe(
                PIPE_NAME,
                win32pipe.PIPE_ACCESS_DUPLEX,
                win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT,
                1, 65536, 65536, 0, sa,
            )
            win32pipe.ConnectNamedPipe(handle, None)
            while not stop_event.is_set():
                try:
                    _hr, data = win32file.ReadFile(handle, 65536)
                except pywintypes.error:
                    break  # client disconnected
                try:
                    msg = decode_message(data)
                except Exception:
                    logger.exception("ipc: bad message")
                    continue
                resp = dispatch(state, msg)
                win32file.WriteFile(handle, encode_message(resp))
        except Exception:
            logger.exception("ipc: connection loop error")
            time.sleep(1.0)
        finally:
            if handle is not None:
                try:
                    win32file.CloseHandle(handle)
                except Exception:
                    logger.debug("ipc: close handle failed", exc_info=True)


def _system_only_security_attributes():
    """Build a SECURITY_ATTRIBUTES with a DACL granting only Local System."""
    import win32security  # type: ignore
    import pywintypes  # type: ignore
    system_sid = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
    dacl = win32security.ACL()
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, 0x1F01FF, system_sid)  # FULL
    sd = win32security.SECURITY_DESCRIPTOR()
    sd.SetSecurityDescriptorDacl(1, dacl, 0)
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = sd
    return sa
