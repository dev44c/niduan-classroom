"""Read-only Windows/Tk IME diagnostics; never inspect keys or student text.

One owner-thread timer per Tcl interpreter. No hooks, COM initialization, focus
changes, or input-context association: instrumentation must preserve the failure.
See docs/client-ime-diagnostics.md for deployment and interpretation.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import logging
import os
import sys
import threading
import time

_LOG = logging.getLogger(__name__)
_INPUT_CLASSES = {"Entry", "Text", "Spinbox", "TEntry", "TCombobox", "TSpinbox"}


class _GUIThreadInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD),
                ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND),
                ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
                ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
                ("rcCaret", wt.RECT)]


def _hex(value):
    return hex(int(value or 0))


class _NativeProbe:
    def __init__(self):
        # Private DLL wrappers avoid changing signatures used by other modules.
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.imm = ctypes.WinDLL("imm32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = [
            (self.kernel, "GetCurrentThreadId", [], wt.DWORD),
            (self.user, "GetForegroundWindow", [], wt.HWND),
            (self.user, "GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)], wt.DWORD),
            (self.user, "GetKeyboardLayout", [wt.DWORD], wt.HANDLE),
            (self.user, "GetKeyboardLayoutList", [ctypes.c_int, ctypes.POINTER(wt.HANDLE)], ctypes.c_int),
            (self.user, "GetGUIThreadInfo", [wt.DWORD, ctypes.POINTER(_GUIThreadInfo)], wt.BOOL),
            (self.user, "GetClassNameW", [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
            (self.imm, "ImmGetContext", [wt.HWND], wt.HANDLE),
            (self.imm, "ImmReleaseContext", [wt.HWND, wt.HANDLE], wt.BOOL),
            (self.imm, "ImmGetOpenStatus", [wt.HANDLE], wt.BOOL),
            (self.imm, "ImmGetConversionStatus", [wt.HANDLE, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD)], wt.BOOL),
        ]
        for dll, name, args, result in signatures:
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = args, result

    def identity(self):
        result = {"pid": os.getpid(), "python": sys.version.split()[0],
                  "pointer_bits": ctypes.sizeof(ctypes.c_void_p) * 8,
                  "windows": sys.getwindowsversion().build,
                  "watchdog": bool(os.environ.get("CLASSROOM_WATCHDOG_PID"))}
        try:
            import win32api
            import win32security
            token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), 0x0008)
            try:
                sid, _attrs = win32security.GetTokenInformation(token, win32security.TokenUser)
                sid_text = win32security.ConvertSidToStringSid(sid)
                result["is_system"] = sid_text == "S-1-5-18"
                # Record privilege category, not the student's username or SID.
                for name, kind in (("session", 12), ("elevated", 20), ("ui_access", 26)):
                    result[name] = win32security.GetTokenInformation(token, kind)
            finally:
                token.Close()
        except Exception as exc:
            result["token_error"] = type(exc).__name__
        return result

    def _context(self, hwnd):
        context = self.imm.ImmGetContext(hwnd)
        result = {"hwnd": _hex(hwnd), "himc": _hex(context)}
        if context:
            try:
                result["open"] = bool(self.imm.ImmGetOpenStatus(context))
                conversion, sentence = wt.DWORD(), wt.DWORD()
                if self.imm.ImmGetConversionStatus(context, ctypes.byref(conversion), ctypes.byref(sentence)):
                    result.update(conversion=_hex(conversion.value), sentence=_hex(sentence.value))
                else:
                    result["conversion_error"] = ctypes.get_last_error()
            finally:
                self.imm.ImmReleaseContext(hwnd, context)
        return result

    def snapshot(self, hwnd):
        tid = self.kernel.GetCurrentThreadId()
        owner_pid = wt.DWORD()
        owner_tid = self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        foreground = self.user.GetForegroundWindow()
        foreground_pid = wt.DWORD()
        foreground_tid = self.user.GetWindowThreadProcessId(foreground, ctypes.byref(foreground_pid)) if foreground else 0
        foreground_class = ctypes.create_unicode_buffer(256)
        if foreground:
            self.user.GetClassNameW(foreground, foreground_class, len(foreground_class))
        layouts = (wt.HANDLE * 64)()
        count = self.user.GetKeyboardLayoutList(len(layouts), layouts)
        result = {
            "tid": tid, "owner_tid": owner_tid, "owner_pid": owner_pid.value,
            "hkl": _hex(self.user.GetKeyboardLayout(tid)),
            "layouts": [_hex(layouts[i]) for i in range(max(0, min(count, len(layouts))))],
            "foreground": _hex(foreground), "foreground_pid": foreground_pid.value,
            "foreground_class": foreground_class.value,
            "foreground_hkl": _hex(self.user.GetKeyboardLayout(foreground_tid)) if foreground_tid else None,
        }
        info = _GUIThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if self.user.GetGUIThreadInfo(tid, ctypes.byref(info)):
            result.update(native_focus=_hex(info.hwndFocus), active=_hex(info.hwndActive),
                          gui_flags=_hex(info.flags))
            if info.hwndFocus and info.hwndFocus != hwnd:
                result["focus_ime"] = self._context(info.hwndFocus)
        else:
            result["gui_error"] = ctypes.get_last_error()
        # IMM calls must remain on the window's owner thread.
        if owner_tid == tid and owner_pid.value == os.getpid():
            result["widget_ime"] = self._context(hwnd)
        else:
            result["owner_mismatch"] = True
        return result


class _Monitor:
    def __init__(self, root):
        self.root = root
        self.job = None
        self.stopped = False
        self.probe = None
        self.last = None
        self.last_at = 0.0
        self.failures = 0

    def stop(self, event):
        if event.widget is not self.root:
            return
        self.stopped = True
        if self.job is not None:
            try:
                self.root.after_cancel(self.job)
            except Exception:
                pass
        self.job = None

    def schedule(self):
        if not self.stopped:
            try:
                self.job = self.root.after(1000, self.tick)
            except Exception as exc:
                self.stopped = True
                _LOG.warning("ime_schedule_stopped type=%s", type(exc).__name__)

    def tick(self):
        self.job = None
        if self.stopped:
            return
        try:
            if self.probe is None:
                self.probe = _NativeProbe()
                identity = self.probe.identity()
                identity.update(tcl=str(self.root.tk.call("info", "patchlevel")),
                                tk=str(self.root.tk.call("package", "present", "Tk")),
                                thread=threading.current_thread().name)
                _LOG.info("ime_attached %s", json.dumps(identity, sort_keys=True))
            widget = self.root.focus_get()
            if widget is None or widget.winfo_class() not in _INPUT_CLASSES:
                if self.last is not None:
                    _LOG.info("ime_focus_left tid=%s", threading.get_native_id())
                self.last = None
            else:
                state = self.probe.snapshot(widget.winfo_id())
                top = widget.winfo_toplevel()
                state.update(window=getattr(top, "_ime_diag_name", "unknown"),
                             widget_class=widget.winfo_class())
                for option in ("state", "validate"):
                    try:
                        state[option] = str(widget.cget(option))
                    except Exception:
                        pass  # Text, unlike Entry, has no validation option.
                grab = self.root.grab_current()
                state["tk_grab"] = _hex(grab.winfo_id()) if grab else None
                payload = json.dumps(state, sort_keys=True)
                now = time.monotonic()
                if payload != self.last or now - self.last_at >= 30:
                    _LOG.info("ime_snapshot %s", payload)
                    self.last, self.last_at = payload, now
            self.failures = 0
        except Exception as exc:
            self.failures += 1
            # Avoid exception messages: Tcl errors may contain widget contents.
            _LOG.warning("ime_probe_error type=%s consecutive=%d", type(exc).__name__, self.failures)
            if self.failures >= 3:
                self.stopped = True
                _LOG.warning("ime_probe_stopped after three consecutive errors")
        finally:
            self.schedule()


def install_ime_diagnostics(win, name="app"):
    """Called by the shared window helper, on the owning Tk thread only."""
    if sys.platform != "win32" or os.environ.get("CLASSROOM_IME_DIAGNOSTICS") == "0":
        return
    try:
        win._ime_diag_name = name
        root = win._root()
        if getattr(root, "_ime_diag_monitor", None) is not None:
            return
        monitor = _Monitor(root)
        root.bind("<Destroy>", monitor.stop, add="+")
        monitor.schedule()
        root._ime_diag_monitor = monitor
    except Exception as exc:
        _LOG.warning("ime_install_error type=%s", type(exc).__name__)
