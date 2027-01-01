"""键盘/鼠标锁定控制器。

独立模块，可被锁屏或其他功能调用。
Windows 上使用 low-level keyboard/mouse hook 拦截所有输入事件。
"""
import sys
import threading
import logging
from typing import Optional

_log = logging.getLogger("client.input_lock")

# LL hook 注入标志位
_LLKHF_INJECTED = 0x10   # KBDLLHOOKSTRUCT.flags
_LLMHF_INJECTED = 0x01   # MSLLHOOKSTRUCT.flags

# RegisterPointerInputTarget 支持的 POINTER_INPUT_TYPE（PT_MOUSE 不允许注册）。
# 注册后，同一桌面上的触摸/触控笔都会被重定向到遮罩，包括任务栏和通知中心。
_PT_TOUCH = 0x00000002
_PT_PEN = 0x00000003


class _TouchInputShield:
    """Near-transparent topmost window that receives touch and pen input."""

    def __init__(self):
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._hwnd = None
        self._class_name = f"ClassroomInputLockTouchShield_{id(self):x}"

    def start(self) -> bool:
        if sys.platform != "win32":
            return True
        with self._lock:
            if self._thread and self._thread.is_alive():
                return bool(self._hwnd) and not self._stop_requested.is_set()
            self._ready.clear()
            self._stop_requested.clear()
            self._hwnd = None
            self._thread = threading.Thread(
                target=self._window_loop,
                name="input-lock-touch-shield",
                daemon=True,
            )
            self._thread.start()
        self._ready.wait(timeout=2.0)
        with self._lock:
            return bool(self._hwnd)

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            thread, hwnd = self._thread, self._hwnd
        if not thread:
            return
        self._stop_requested.set()
        if not hwnd:
            self._ready.wait(timeout=2.0)
            with self._lock:
                hwnd = self._hwnd
        if hwnd:
            try:
                import ctypes
                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                _log.debug("failed to close touch shield", exc_info=True)
        thread.join(timeout=3.0)
        with self._lock:
            if not thread.is_alive() and self._thread is thread:
                self._thread = None
                self._hwnd = None

    @staticmethod
    def _register_pointer_targets(user32, kernel32, hwnd: int) -> set[int]:
        """Best-effort global touch/pen redirection for Windows 8+.

        The API requires UIAccess.  Service-launched main clients receive that
        flag from watchdog; direct/debug launches simply retain the existing
        topmost-window fallback when registration is denied.
        """
        registered: set[int] = set()
        try:
            register = user32.RegisterPointerInputTarget
        except AttributeError:
            return registered
        try:
            register.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            register.restype = ctypes.c_int
        except Exception:
            pass
        for pointer_type, label in ((_PT_TOUCH, "touch"), (_PT_PEN, "pen")):
            try:
                if register(hwnd, pointer_type):
                    registered.add(pointer_type)
                else:
                    _log.warning(
                        "global %s redirection unavailable, error=%d",
                        label, kernel32.GetLastError(),
                    )
            except Exception:
                _log.warning("global %s redirection failed", label, exc_info=True)
        return registered

    @staticmethod
    def _unregister_pointer_targets(user32, hwnd: int, pointer_types: set[int]) -> None:
        if not pointer_types:
            return
        try:
            unregister = user32.UnregisterPointerInputTarget
        except AttributeError:
            return
        try:
            unregister.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            unregister.restype = ctypes.c_int
        except Exception:
            pass
        for pointer_type in tuple(pointer_types):
            try:
                unregister(hwnd, pointer_type)
            except Exception:
                _log.debug(
                    "cannot unregister global pointer target type=%s",
                    pointer_type, exc_info=True,
                )
        pointer_types.clear()

    def _window_loop(self) -> None:
        h_instance = None
        hwnd = None
        redirected_types: set[int] = set()
        try:
            import ctypes
            from ctypes import wintypes as wt

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            WNDPROC = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
            )

            class _WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                    ("hCursor", wt.HCURSOR), ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
                ]

            user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
            user32.RegisterClassW.restype = wt.ATOM
            user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
            user32.UnregisterClassW.restype = wt.BOOL
            user32.CreateWindowExW.argtypes = [
                wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p,
            ]
            user32.CreateWindowExW.restype = wt.HWND
            user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            user32.PostMessageW.restype = wt.BOOL
            user32.DestroyWindow.argtypes = [wt.HWND]
            user32.DestroyWindow.restype = wt.BOOL
            user32.SetLayeredWindowAttributes.argtypes = [
                wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD,
            ]
            user32.SetLayeredWindowAttributes.restype = wt.BOOL
            user32.SetWindowPos.argtypes = [
                wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wt.UINT,
            ]
            user32.SetWindowPos.restype = wt.BOOL
            user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            user32.GetSystemMetrics.restype = ctypes.c_int
            user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            user32.DefWindowProcW.restype = ctypes.c_ssize_t
            kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wt.HINSTANCE

            WM_CLOSE, WM_DESTROY = 0x0010, 0x0002
            WM_NCHITTEST, WM_MOUSEACTIVATE, WM_TOUCH = 0x0084, 0x0021, 0x0240
            pointer_messages = {0x0245, 0x0246, 0x0247, 0x0249, 0x024A, 0x024B, 0x024C}
            HTCLIENT, MA_NOACTIVATE = 1, 3
            WS_POPUP = 0x80000000
            WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x00080000, 0x00000080, 0x08000000
            LWA_ALPHA = 0x00000002
            HWND_TOPMOST = ctypes.c_void_p(-1)
            SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040

            def _wnd_proc(hwnd, message, w_param, l_param):
                if message == WM_NCHITTEST:
                    return HTCLIENT
                if message == WM_MOUSEACTIVATE:
                    return MA_NOACTIVATE
                if message == WM_TOUCH or message in pointer_messages:
                    return 0
                if message == WM_CLOSE:
                    self._unregister_pointer_targets(user32, hwnd, redirected_types)
                    user32.DestroyWindow(hwnd)
                    return 0
                if message == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, message, w_param, l_param)

            wnd_proc = WNDPROC(_wnd_proc)
            h_instance = kernel32.GetModuleHandleW(None)
            window_class = _WNDCLASSW()
            window_class.lpfnWndProc = wnd_proc
            window_class.hInstance = h_instance
            window_class.lpszClassName = self._class_name
            atom = user32.RegisterClassW(ctypes.byref(window_class))
            if not atom and kernel32.GetLastError() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                _log.warning("touch shield class registration failed: error=%d", kernel32.GetLastError())
                self._ready.set()
                return

            if self._stop_requested.is_set():
                self._ready.set()
                user32.UnregisterClassW(self._class_name, h_instance)
                return

            x = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            y = user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            width = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
            height = user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
            hwnd = user32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                self._class_name, "课堂输入锁定触控遮罩", WS_POPUP, x, y, width, height,
                None, None, h_instance, None,
            )
            if not hwnd:
                _log.warning("touch shield creation failed: error=%d", kernel32.GetLastError())
                self._ready.set()
                return
            user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA)
            user32.SetWindowPos(
                hwnd, HWND_TOPMOST, x, y, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            # 普通 topmost 窗口压不住 Win10 的通知中心等系统界面；全局指针
            # 重定向在命中测试前截走触摸/触控笔，系统界面因此收不到操作。
            redirected_types.update(
                self._register_pointer_targets(user32, kernel32, hwnd)
            )
            with self._lock:
                self._hwnd = hwnd
            self._ready.set()

            if self._stop_requested.is_set():
                user32.DestroyWindow(hwnd)

            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            _log.exception("touch shield failed")
            self._ready.set()
        finally:
            try:
                if hwnd:
                    self._unregister_pointer_targets(user32, hwnd, redirected_types)
            except Exception:
                pass
            with self._lock:
                self._hwnd = None
            try:
                if h_instance:
                    user32.UnregisterClassW(self._class_name, h_instance)
            except Exception:
                pass


class InputLockController:
    """通过 Windows low-level hook 锁定键盘和/或鼠标输入。

    设计原则：
    - lock()/unlock() 线程安全、可重入
    - unlock() 无条件解除，即使当前未锁定也不会报错
    - hook 运行在独立线程的消息循环中
    - allow_injected=True 时不能启用触摸遮罩：遮罩窗口无法区分本地点击和老师注入，
      会把本应放行的远控点击截获
    """

    def __init__(self, allow_injected: bool = False):
        self._lock = threading.Lock()
        self._allow_injected = bool(allow_injected)
        self._keyboard_locked = False
        self._mouse_locked = False
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_ready = threading.Event()
        self._stop_event = threading.Event()
        self._touch_shield = _TouchInputShield()
        # hook 线程中的 thread id，用于 PostThreadMessage 退出消息循环
        self._hook_thread_id: int = 0

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32"

    @staticmethod
    def _should_swallow(flags: int, allow_injected: bool, *, is_mouse: bool) -> bool:
        """True=吞掉该事件，False=放行（CallNextHookEx）。

        allow_injected=True 时，带注入标志的事件（老师 SendInput）放行，
        只吞不带标志的真实硬件事件（学生）。
        """
        if not allow_injected:
            return True
        injected_bit = _LLMHF_INJECTED if is_mouse else _LLKHF_INJECTED
        return not (flags & injected_bit)

    def get_status(self) -> dict:
        with self._lock:
            return {
                "supported": self.supported(),
                "keyboard_locked": self._keyboard_locked,
                "mouse_locked": self._mouse_locked,
            }

    def lock(self, *, keyboard: bool = True, mouse: bool = True) -> dict:
        """锁定键盘和/或鼠标。"""
        if not self.supported():
            return {"ok": False, "error": "input lock only supports Windows"}
        if not keyboard and not mouse:
            return {"ok": True, "message": "nothing to lock"}

        with self._lock:
            # 如果已经在运行且设置一样，幂等返回
            if self._hook_thread and self._hook_thread.is_alive():
                if (not self._stop_event.is_set()
                        and self._keyboard_locked == keyboard and self._mouse_locked == mouse):
                    return {"ok": True, "already_locked": True}
                # 设置变了，先停掉再重新启动
                self._stop_event.set()
                self._keyboard_locked = False
                self._mouse_locked = False
                self._stop_touch_shield_unlocked()
                if self._stop_hook_thread_unlocked() is False:
                    return {"ok": False, "error": "previous input hook still stopping"}

            self._keyboard_locked = keyboard
            self._mouse_locked = mouse
            touch_shield_required = self._mouse_locked and not self._allow_injected
            touch_shield_ok = self._start_touch_shield_unlocked()
            if not touch_shield_ok:
                self._stop_touch_shield_unlocked()
                self._keyboard_locked = False
                self._mouse_locked = False
                return {
                    "ok": False,
                    "error": "touch input shield unavailable",
                    "keyboard_locked": False,
                    "mouse_locked": False,
                    "touch_shield": False,
                }
            self._start_hook_thread_unlocked()

        return {
            "ok": True,
            "keyboard_locked": keyboard,
            "mouse_locked": mouse,
            "touch_shield": touch_shield_required and touch_shield_ok,
        }

    def unlock(self) -> dict:
        """无条件解锁所有输入。"""
        with self._lock:
            was_locked = self._keyboard_locked or self._mouse_locked
            # Stop swallowing immediately, even if shield/worker cleanup stalls.
            self._stop_event.set()
            self._keyboard_locked = False
            self._mouse_locked = False
            try:
                self._stop_touch_shield_unlocked()
            finally:
                self._stop_hook_thread_unlocked()
        return {"ok": True, "unlocked": True, "was_locked": was_locked}

    def _start_touch_shield_unlocked(self) -> bool:
        # 置顶窗口会命中所有鼠标点击，Windows 不会在窗口命中测试阶段提供
        # LL hook 的 injected 标志。远控独占模式依靠 allow_injected 放行老师
        # 的 SendInput，因此这里只能使用 LL hook，不能再覆盖触摸遮罩。
        if not self._mouse_locked or self._allow_injected:
            return True
        active = self._touch_shield.start()
        if not active:
            _log.warning("touch shield unavailable; pointer-aware apps may receive touch input")
        return active

    def _stop_touch_shield_unlocked(self) -> None:
        self._touch_shield.stop()

    def _start_hook_thread_unlocked(self):
        """启动 hook 线程（调用方需已持有 self._lock）。"""
        self._stop_event.clear()
        self._hook_ready.clear()
        self._hook_thread = threading.Thread(
            target=self._hook_loop,
            name="input-lock-hook",
            daemon=True,
            args=(self._keyboard_locked, self._mouse_locked),
        )
        self._hook_thread.start()
        self._hook_ready.wait(timeout=2.0)

    def _stop_hook_thread_unlocked(self):
        """停止 hook 线程（调用方需已持有 self._lock）。"""
        self._stop_event.set()
        if not self._hook_thread or not self._hook_thread.is_alive():
            self._hook_thread = None
            self._hook_thread_id = 0
            return True
        # 向 hook 线程的消息循环发送 WM_QUIT
        if self._hook_thread_id:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(
                    self._hook_thread_id, 0x0012, 0, 0  # WM_QUIT
                )
            except Exception:
                pass
        self._hook_thread.join(timeout=3.0)
        if self._hook_thread.is_alive():
            _log.warning("input hook worker still stopping; input interception disabled")
            return False
        self._hook_thread = None
        self._hook_thread_id = 0
        return True

    def _hook_loop(self, lock_keyboard: bool, lock_mouse: bool):
        """在独立线程中安装 low-level hook 并运行消息循环。"""
        try:
            import ctypes
            import ctypes.wintypes as wt
        except Exception as e:
            _log.error("ctypes import failed: %s", e)
            self._hook_ready.set()
            return

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        self._hook_thread_id = kernel32.GetCurrentThreadId()

        # 回调类型: LRESULT CALLBACK LowLevelProc(int nCode, WPARAM wParam, LPARAM lParam)
        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        # ctypes defaults to a 32-bit int: hook handles/LRESULT are pointer-sized.
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wt.HINSTANCE, wt.DWORD]
        user32.SetWindowsHookExW.restype = wt.HANDLE
        user32.CallNextHookEx.argtypes = [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wt.HANDLE]
        user32.UnhookWindowsHookEx.restype = wt.BOOL
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
        user32.PeekMessageW.restype = wt.BOOL
        user32.MsgWaitForMultipleObjects.argtypes = [
            wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD,
        ]
        user32.MsgWaitForMultipleObjects.restype = wt.DWORD
        QS_ALLINPUT = 0x04FF

        WH_KEYBOARD_LL = 13
        WH_MOUSE_LL = 14
        HC_ACTION = 0

        hooks = []

        import ctypes.wintypes as _wt

        class _KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", _wt.DWORD), ("scanCode", _wt.DWORD),
                ("flags", _wt.DWORD), ("time", _wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        class _POINT(ctypes.Structure):
            _fields_ = [("x", _wt.LONG), ("y", _wt.LONG)]

        class _MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", _POINT), ("mouseData", _wt.DWORD),
                ("flags", _wt.DWORD), ("time", _wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        allow_injected = self._allow_injected

        def _keyboard_proc(nCode, wParam, lParam):
            if nCode == HC_ACTION and not self._stop_event.is_set():
                flags = 0
                if allow_injected:
                    kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                    flags = kb.flags
                if InputLockController._should_swallow(flags, allow_injected, is_mouse=False):
                    return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def _mouse_proc(nCode, wParam, lParam):
            if nCode == HC_ACTION and not self._stop_event.is_set():
                flags = 0
                if allow_injected:
                    ms = ctypes.cast(lParam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    flags = ms.flags
                if InputLockController._should_swallow(flags, allow_injected, is_mouse=True):
                    return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        # 保持回调引用，防止被 GC
        kb_func = HOOKPROC(_keyboard_proc)
        ms_func = HOOKPROC(_mouse_proc)

        try:
            if lock_keyboard:
                h = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_func, None, 0)
                if h:
                    hooks.append(h)
                    _log.info("keyboard hook installed")
                else:
                    _log.warning("failed to install keyboard hook, error=%d", kernel32.GetLastError())

            if lock_mouse:
                h = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_func, None, 0)
                if h:
                    hooks.append(h)
                    _log.info("mouse hook installed")
                else:
                    _log.warning("failed to install mouse hook, error=%d", kernel32.GetLastError())

            self._hook_ready.set()
            if not hooks:
                _log.warning("no hooks installed, exiting hook thread")
                return

            # Bounded wait: failed WM_QUIT delivery must not strand the hooks.
            msg = wt.MSG()
            while not self._stop_event.is_set():
                if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0012:
                        break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                else:
                    # 不能用 time-based sleep：Windows 定时器粒度约 15.6ms，期间 LL hook
                    # 回调（含老师注入的输入）无法被派发，表现为鼠标不跟手。
                    user32.MsgWaitForMultipleObjects(0, None, False, 50, QS_ALLINPUT)
        except Exception:
            _log.exception("input hook worker failed")
        finally:
            self._hook_ready.set()
            for h in hooks:
                try:
                    if not user32.UnhookWindowsHookEx(h):
                        _log.warning("input hook removal failed, error=%d", kernel32.GetLastError())
                except Exception:
                    _log.warning("input hook removal failed", exc_info=True)
            _log.info("input hooks removed")


# ===== 系统热键屏蔽器 =====================================================

# Windows 虚拟键码
_VK_TAB = 0x09
_VK_ESCAPE = 0x1B
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_VK_F4 = 0x73

# LLKHF flags（KBDLLHOOKSTRUCT.flags）
_LLKHF_ALTDOWN = 0x20


class HotkeyBlockController:
    """屏蔽系统热键（Win 键 / Alt+Tab / Ctrl+Esc / Alt+Esc / Alt+F4）。

    与 InputLockController 相比，本控制器只拦截特定组合键，不影响正常字符输入。
    通过 low-level keyboard hook 实时生效，无需重启。

    注意：Ctrl+Alt+Del 是 SAS（Secure Attention Sequence），由 Winlogon 在内核
    级别处理，用户态 hook 无法拦截。若需禁用 Ctrl+Alt+Del 面板里的"锁定计算机/
    任务管理器"等选项，应配合注册表策略 DisableLockWorkstation/DisableTaskMgr，
    这些策略是实时生效的（每次调用 LockWorkStation 时重新读取）。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._active = False
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_ready = threading.Event()
        self._stop_event = threading.Event()
        self._hook_thread_id: int = 0
        self._registry_applied = False

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32"

    def get_status(self) -> dict:
        with self._lock:
            return {"supported": self.supported(), "active": self._active}

    def lock(self) -> dict:
        if not self.supported():
            return {"ok": False, "error": "hotkey block only supports Windows"}
        with self._lock:
            if self._hook_thread and self._hook_thread.is_alive():
                return {"ok": True, "already_active": True}
            self._stop_event.clear()
            self._hook_ready.clear()
            self._hook_thread = threading.Thread(
                target=self._hook_loop, name="hotkey-block-hook", daemon=True
            )
            self._hook_thread.start()
            self._active = True
        self._hook_ready.wait(timeout=2.0)
        # 注册表策略兜底：屏蔽 Win+L（内核级无法 hook）
        self._apply_registry_policy(True)
        _log.info("hotkey block activated")
        return {"ok": True, "active": True}

    def unlock(self) -> dict:
        with self._lock:
            was_active = self._active
            self._active = False
            thread = self._hook_thread
            tid = self._hook_thread_id
            self._hook_thread = None
            self._hook_thread_id = 0
        self._apply_registry_policy(False)
        if not thread or not thread.is_alive():
            return {"ok": True, "unlocked": True, "was_active": was_active}
        self._stop_event.set()
        if tid:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(tid, 0x0012, 0, 0)
            except Exception:
                pass
        thread.join(timeout=3.0)
        _log.info("hotkey block deactivated")
        return {"ok": True, "unlocked": True, "was_active": was_active}

    # ------------------------------------------------------------------

    def _hook_loop(self):
        try:
            import ctypes
            import ctypes.wintypes as wt
        except Exception as exc:
            _log.error("ctypes import failed: %s", exc)
            self._hook_ready.set()
            return

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._hook_thread_id = kernel32.GetCurrentThreadId()

        class _KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wt.DWORD),
                ("scanCode", wt.DWORD),
                ("flags", wt.DWORD),
                ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        HOOKPROC = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p)
        WH_KEYBOARD_LL = 13
        HC_ACTION = 0
        WM_KEYDOWN = 0x0100
        WM_KEYUP = 0x0101
        WM_SYSKEYDOWN = 0x0104
        WM_SYSKEYUP = 0x0105

        # 跨回调的状态：本次 Win 键按压期间是否发生了组合键
        state = {"win_combined": False}

        def _proc(nCode, wParam, lParam):
            if nCode == HC_ACTION:
                kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                vk = kb.vkCode
                is_down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_up = wParam in (WM_KEYUP, WM_SYSKEYUP)
                alt_down = bool(kb.flags & _LLKHF_ALTDOWN)
                ctrl_down = bool(user32.GetAsyncKeyState(0x11) & 0x8000)  # VK_CONTROL
                win_down = bool(
                    user32.GetAsyncKeyState(_VK_LWIN) & 0x8000
                    or user32.GetAsyncKeyState(_VK_RWIN) & 0x8000
                )

                # 1) Win 键自身：放行，只在"发生过组合"时吞掉 keyup 防止开始菜单弹出
                if vk in (_VK_LWIN, _VK_RWIN):
                    if is_down:
                        # 开始一轮新的 Win 按压，重置组合标记
                        state["win_combined"] = False
                    elif is_up:
                        if state["win_combined"]:
                            state["win_combined"] = False
                            return 1  # 组合用过 -> 吞 keyup,避免触发开始菜单
                    # 单按 Win（无组合）放行,开始菜单正常工作
                    return user32.CallNextHookEx(None, nCode, wParam, lParam)

                # 2) Win + 任意其他键：拦截 + 标记本次组合已使用
                if win_down:
                    if is_down:
                        state["win_combined"] = True
                    return 1

                # 3) Alt + Tab / Alt + Esc / Alt + F4
                if alt_down and vk in (_VK_TAB, _VK_ESCAPE, _VK_F4):
                    return 1
                # 4) Ctrl + Esc（等价开始菜单）
                if ctrl_down and vk == _VK_ESCAPE:
                    return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        cb = HOOKPROC(_proc)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, cb, None, 0)
        self._hook_ready.set()
        if not hook:
            _log.warning("hotkey hook install failed, error=%d", kernel32.GetLastError())
            return

        import ctypes.wintypes as _wt
        msg = _wt.MSG()
        while not self._stop_event.is_set():
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        try:
            user32.UnhookWindowsHookEx(hook)
        except Exception:
            pass
        _log.info("hotkey hook removed")

    def _apply_registry_policy(self, enable: bool) -> None:
        r"""用户态 hook 抓不到 Win+L（由 Winlogon 内核级处理），
        用 DisableLockWorkstation 注册表策略兜底。winlogon 在下一次触发 Win+L 时
        重新读取策略,所以无需重启或注销。

        写入三处:
        1. HKLM  -> 系统级,对所有用户生效(需要管理员权限,客户端服务一般具备)
        2. HKU\<real_user_sid> -> 客户端以 SYSTEM 身份运行时,HKCU 指向 SYSTEM 的 profile,
           必须直接写入真实登录用户的 hive 才能生效
        3. HKCU  -> 兜底(非服务/用户态运行场景)
        """
        if not self.supported():
            return
        value = 1 if enable else 0
        subkey = r"Software\Microsoft\Windows\CurrentVersion\Policies\System"
        subkey_hklm = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
        wrote_any = False

        try:
            import winreg
        except Exception as exc:
            _log.warning("winreg import failed: %s", exc)
            return

        # 1) HKLM —— 系统级
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE, subkey_hklm, 0, winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, "DisableLockWorkstation", 0, winreg.REG_DWORD, value)
            _log.info("HKLM DisableLockWorkstation=%d", value)
            wrote_any = True
        except PermissionError:
            _log.info("no permission for HKLM (non-admin), falling back to per-user")
        except OSError as exc:
            _log.warning("HKLM write failed: %s", exc)

        # 2) HKEY_USERS\<SID> —— 真实登录用户
        try:
            with winreg.OpenKey(
                winreg.HKEY_USERS, "", 0, winreg.KEY_ENUMERATE_SUB_KEYS,
            ) as users_root:
                i = 0
                while True:
                    try:
                        sid = winreg.EnumKey(users_root, i)
                    except OSError:
                        break
                    i += 1
                    # 只认真实交互用户 SID(S-1-5-21-...); 跳过 _Classes 辅助 hive
                    if not sid.startswith("S-1-5-21-") or sid.endswith("_Classes"):
                        continue
                    try:
                        with winreg.CreateKeyEx(
                            winreg.HKEY_USERS,
                            sid + "\\" + subkey,
                            0, winreg.KEY_SET_VALUE,
                        ) as key:
                            winreg.SetValueEx(
                                key, "DisableLockWorkstation", 0, winreg.REG_DWORD, value
                            )
                        _log.info("HKU\\%s DisableLockWorkstation=%d", sid, value)
                        wrote_any = True
                    except OSError as exc:
                        _log.debug("HKU\\%s write failed: %s", sid, exc)
        except OSError as exc:
            _log.debug("HKU enumeration failed: %s", exc)

        # 3) HKCU —— 兜底
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, "DisableLockWorkstation", 0, winreg.REG_DWORD, value)
            _log.debug("HKCU DisableLockWorkstation=%d", value)
            wrote_any = True
        except OSError as exc:
            _log.debug("HKCU write failed: %s", exc)

        if wrote_any:
            self._registry_applied = enable
        else:
            _log.warning("DisableLockWorkstation: all writes failed, Win+L block may not work")
