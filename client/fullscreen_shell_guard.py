"""Best-effort shell UI suppression used only by fullscreen broadcasts.

The notification-center policy is deliberately isolated from ``secure_lockdown``:
screen broadcasts can switch to windowed mode while the latter remains active for
other classroom features.  This module snapshots every value it changes and has
a startup recovery marker so an interrupted client fails open.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Optional

try:
    import winreg
except ImportError:  # pragma: no cover - exercised through the no-op path
    winreg = None  # type: ignore


_LOG = logging.getLogger("client.fullscreen_shell_guard")
_POLICY_SUBKEY = r"SOFTWARE\Policies\Microsoft\Windows\Explorer"
_POLICY_NAME = "DisableNotificationCenter"
_MARKER = (Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
           / "ClassroomControl" / "client" / "fullscreen_shell_guard.marker")

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


class _RegistryPolicyStore:
    """Access the HKLM and loaded interactive-user policy locations."""

    def targets(self) -> list[str]:
        if winreg is None or sys.platform != "win32":
            return []
        result = ["HKLM"]
        try:
            with winreg.OpenKey(winreg.HKEY_USERS, "", 0,
                                winreg.KEY_ENUMERATE_SUB_KEYS) as users:
                index = 0
                while True:
                    try:
                        sid = winreg.EnumKey(users, index)
                    except OSError:
                        break
                    index += 1
                    if sid.startswith("S-1-5-21-") and not sid.endswith("_Classes"):
                        result.append(f"HKU:{sid}")
        except OSError:
            _LOG.debug("cannot enumerate interactive user hives", exc_info=True)
        return result

    @staticmethod
    def _root_and_path(target: str):
        if target == "HKLM":
            return winreg.HKEY_LOCAL_MACHINE, _POLICY_SUBKEY
        if target.startswith("HKU:"):
            return winreg.HKEY_USERS, target[4:] + "\\" + _POLICY_SUBKEY
        raise ValueError(f"unknown notification-policy target: {target}")

    def read(self, target: str) -> Optional[int]:
        if winreg is None:
            return None
        try:
            root, path = self._root_and_path(target)
            with winreg.OpenKey(root, path, 0, winreg.KEY_QUERY_VALUE) as key:
                value, _kind = winreg.QueryValueEx(key, _POLICY_NAME)
            return int(value)
        except FileNotFoundError:
            return None
        except OSError:
            _LOG.warning("cannot read notification-center policy for %s", target,
                         exc_info=True)
            raise

    def write(self, target: str, value: int) -> None:
        if winreg is None:
            return
        try:
            root, path = self._root_and_path(target)
            with winreg.CreateKeyEx(root, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, _POLICY_NAME, 0, winreg.REG_DWORD, int(value))
        except OSError:
            _LOG.warning("cannot write notification-center policy for %s", target,
                         exc_info=True)
            raise

    def delete(self, target: str) -> None:
        if winreg is None:
            return
        try:
            root, path = self._root_and_path(target)
            with winreg.OpenKey(root, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _POLICY_NAME)
        except FileNotFoundError:
            pass
        except OSError:
            _LOG.warning("cannot delete notification-center policy for %s", target,
                         exc_info=True)
            raise


class FullscreenShellGuard:
    """Reference-counted, reversible notification-center policy override."""

    def __init__(self, *, store=None, marker_path: Optional[Path] = None):
        self._store = store if store is not None else _RegistryPolicyStore()
        self._marker_path = marker_path if marker_path is not None else _MARKER
        self._lock = threading.RLock()
        self._depth = 0
        self._snapshot: Optional[dict[str, Optional[int]]] = None

    def _write_marker(self, values: dict[str, Optional[int]]) -> bool:
        try:
            self._marker_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self._marker_path.with_suffix(self._marker_path.suffix + ".tmp")
            temp_path.write_text(json.dumps({"values": values}), encoding="utf-8")
            temp_path.replace(self._marker_path)
            return True
        except OSError:
            _LOG.warning("cannot persist fullscreen shell guard marker", exc_info=True)
            return False

    def _clear_marker(self) -> None:
        try:
            if self._marker_path.exists():
                self._marker_path.unlink()
        except OSError:
            _LOG.warning("cannot clear fullscreen shell guard marker", exc_info=True)

    def _restore(self, values: dict[str, Optional[int]]) -> bool:
        restored = True
        for target, value in values.items():
            try:
                if value is None:
                    self._store.delete(target)
                else:
                    self._store.write(target, value)
            except Exception:
                restored = False
                _LOG.warning("cannot restore notification-center policy for %s", target,
                             exc_info=True)
        return restored

    def acquire(self) -> bool:
        with self._lock:
            if self._depth:
                self._depth += 1
                return True
            targets = list(self._store.targets())
            if not targets:
                return False
            try:
                snapshot = {target: self._store.read(target) for target in targets}
            except Exception:
                _LOG.warning("cannot snapshot notification-center policy", exc_info=True)
                return False
            if not self._write_marker(snapshot):
                return False
            try:
                for target in targets:
                    self._store.write(target, 1)
            except Exception:
                _LOG.warning("cannot enable notification-center suppression", exc_info=True)
                if self._restore(snapshot):
                    self._clear_marker()
                return False
            self._snapshot = snapshot
            self._depth = 1
            return True

    def release(self) -> bool:
        with self._lock:
            if not self._depth:
                return False
            if self._depth > 1:
                self._depth -= 1
                return True
            snapshot = self._snapshot
            if snapshot is None:
                return False
            if not self._restore(snapshot):
                return False
            self._depth = 0
            self._snapshot = None
            self._clear_marker()
            return True

    def revert_on_startup(self) -> bool:
        with self._lock:
            try:
                if not self._marker_path.exists():
                    return False
                raw = json.loads(self._marker_path.read_text(encoding="utf-8"))
                values = raw.get("values") if isinstance(raw, dict) else None
                if not isinstance(values, dict):
                    raise ValueError("missing values snapshot")
                snapshot = {
                    str(target): (None if value is None else int(value))
                    for target, value in values.items()
                }
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                _LOG.warning("cannot read fullscreen shell guard marker", exc_info=True)
                self._clear_marker()
                return False
            if not self._restore(snapshot):
                return False
            self._clear_marker()
            return True


def _send_escape() -> bool:
    """Send one Escape press/release pair before keyboard hooks are enabled."""
    try:
        user32 = ctypes.windll.user32

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                        ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                        ("dwExtraInfo", ctypes.c_void_p)]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("ki", _KEYBDINPUT)]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("union", _INPUT_UNION)]

        inputs = (_INPUT * 2)()
        inputs[0].type, inputs[0].union.ki.wVk = 1, 0x1B  # INPUT_KEYBOARD / VK_ESCAPE
        inputs[1].type, inputs[1].union.ki.wVk = 1, 0x1B
        inputs[1].union.ki.dwFlags = 0x0002  # KEYEVENTF_KEYUP
        return user32.SendInput(2, ctypes.byref(inputs), ctypes.sizeof(_INPUT)) == 2
    except Exception:
        _LOG.debug("cannot dismiss transient shell UI", exc_info=True)
        return False


def dismiss_transient_shell_ui() -> bool:
    """Close an already-visible IME candidate list or shell flyout, if possible."""
    return _send_escape() if sys.platform == "win32" else False


class WindowActivationGuard:
    """Restore the receiver's exact extended style after fullscreen display."""

    def __init__(self):
        self._hwnd = 0
        self._original_style: Optional[int] = None

    @property
    def needs_restore(self) -> bool:
        return self._hwnd != 0 and self._original_style is not None

    def enable(self, hwnd: int) -> bool:
        if sys.platform != "win32" or not hwnd:
            return False
        if self._hwnd == hwnd and self._original_style is not None:
            return True
        try:
            style = _get_window_ex_style(hwnd)
            new_style = style | WS_EX_NOACTIVATE
            if not _set_window_ex_style(hwnd, new_style):
                return False
            self._hwnd = hwnd
            self._original_style = style
            if not _reframe_no_activate(hwnd):
                self.restore()
                return False
            return True
        except Exception:
            _LOG.debug("cannot make receiver non-activating", exc_info=True)
            return False

    def restore(self) -> bool:
        if not self._hwnd or self._original_style is None:
            return True
        try:
            if not (_set_window_ex_style(self._hwnd, self._original_style)
                    and _reframe_no_activate(self._hwnd)):
                return False
        except Exception:
            _LOG.debug("cannot restore receiver activation style", exc_info=True)
            return False
        self._hwnd = 0
        self._original_style = None
        return True


def _get_window_ex_style(hwnd: int) -> int:
    user32 = ctypes.windll.user32
    getter = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    getter.restype = ctypes.c_ssize_t
    return int(getter(hwnd, GWL_EXSTYLE))


def _set_window_ex_style(hwnd: int, style: int) -> bool:
    try:
        user32 = ctypes.windll.user32
        setter = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        setter(hwnd, GWL_EXSTYLE, style)
        return True
    except Exception:
        _LOG.debug("cannot change receiver extended window style", exc_info=True)
        return False


def _reframe_no_activate(hwnd: int) -> bool:
    try:
        flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        return bool(ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, flags))
    except Exception:
        _LOG.debug("cannot reframe receiver no-activate style", exc_info=True)
        return False


def set_window_no_activate(hwnd: int, enabled: bool) -> bool:
    """Prevent/restore activation for the fullscreen Tk receiver window."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        style = _get_window_ex_style(hwnd)
        new_style = style | WS_EX_NOACTIVATE if enabled else style & ~WS_EX_NOACTIVATE
        return _set_window_ex_style(hwnd, new_style) and _reframe_no_activate(hwnd)
    except Exception:
        _LOG.debug("cannot toggle receiver no-activate style", exc_info=True)
        return False


def revert_on_startup() -> None:
    FullscreenShellGuard().revert_on_startup()
