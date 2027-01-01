"""统一键鼠注入 - 优先 Interception 内核驱动,失败回退 pyautogui。

动机:
- pyautogui → user32.SendInput,会被 AV 自保护 hook 过滤,远控时键鼠打不到目标窗口。
- Interception (https://github.com/oblita/Interception) 是一个签名的 Windows 内核过滤驱动,
  在 HID 驱动栈中注入,看起来等同于真实键盘鼠标,AV 无法区分。

使用前提:
- 需要管理员跑一次 `install-interception.exe /install` 装驱动并重启。
- `interception.dll` 要在 DLL 搜索路径中 (System32 或与客户端 exe 同目录)。
- 上述条件不满足时自动回退 pyautogui,功能不中断。

坐标系:
- mouse_move(x, y) 接收虚拟桌面绝对坐标 (像素);内部归一化到 [0, 65535]。
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

from ..input_lock import InputLockController

# Interception predicate 回调类型: int (*)(InterceptionDevice)
_PREDICATE_T = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)

# Interception filter 掩码
_IC_FILTER_NONE = 0x0000
_IC_FILTER_KEY_ALL = 0xFFFF
_IC_FILTER_MOUSE_ALL = 0xFFFF

# --- Interception 常量 ---
_INTERCEPTION_MAX_KEYBOARD = 10
_INTERCEPTION_MAX_MOUSE = 10
_INTERCEPTION_MAX_DEVICE = _INTERCEPTION_MAX_KEYBOARD + _INTERCEPTION_MAX_MOUSE

_KEY_DOWN = 0x00
_KEY_UP = 0x01
_KEY_E0 = 0x02

_MOUSE_LEFT_DOWN = 0x001
_MOUSE_LEFT_UP = 0x002
_MOUSE_RIGHT_DOWN = 0x004
_MOUSE_RIGHT_UP = 0x008
_MOUSE_MIDDLE_DOWN = 0x010
_MOUSE_MIDDLE_UP = 0x020
_MOUSE_WHEEL = 0x400

_MOVE_ABSOLUTE = 0x001
_MOVE_VIRTUAL_DESKTOP = 0x002


class _InterceptionKeyStroke(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("state", ctypes.c_ushort),
        ("information", ctypes.c_uint),
    ]


class _InterceptionMouseStroke(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_ushort),
        ("flags", ctypes.c_ushort),
        ("rolling", ctypes.c_short),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("information", ctypes.c_uint),
    ]


# --- user32 SendInput (Unicode 文本输入用) ---
try:
    import ctypes.wintypes as _wt
    _ULONG_PTR = _wt.WPARAM  # 指针宽度整型

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", _wt.LONG), ("dy", _wt.LONG), ("mouseData", _wt.DWORD),
                    ("dwFlags", _wt.DWORD), ("time", _wt.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", _wt.WORD), ("wScan", _wt.WORD), ("dwFlags", _wt.DWORD),
                    ("time", _wt.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", _wt.DWORD), ("wParamL", _wt.WORD), ("wParamH", _wt.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", _wt.DWORD), ("u", _INPUTUNION)]

    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1
    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_VIRTUALDESK = 0x4000
    _MOUSEEVENTF_ABSOLUTE = 0x8000
    _KEYEVENTF_UNICODE = 0x0004
    _KEYEVENTF_KEYUP = 0x0002
except Exception:  # 非 Windows / 导入失败
    _INPUT = None


# 键名 (pyautogui 风格) → (scancode, is_extended_E0)
_SC: dict = {
    "escape": (0x01, False),
    "f1": (0x3B, False), "f2": (0x3C, False), "f3": (0x3D, False), "f4": (0x3E, False),
    "f5": (0x3F, False), "f6": (0x40, False), "f7": (0x41, False), "f8": (0x42, False),
    "f9": (0x43, False), "f10": (0x44, False), "f11": (0x57, False), "f12": (0x58, False),
    "`": (0x29, False),
    "1": (0x02, False), "2": (0x03, False), "3": (0x04, False), "4": (0x05, False),
    "5": (0x06, False), "6": (0x07, False), "7": (0x08, False), "8": (0x09, False),
    "9": (0x0A, False), "0": (0x0B, False),
    "-": (0x0C, False), "=": (0x0D, False),
    "backspace": (0x0E, False),
    "tab": (0x0F, False),
    "q": (0x10, False), "w": (0x11, False), "e": (0x12, False), "r": (0x13, False),
    "t": (0x14, False), "y": (0x15, False), "u": (0x16, False), "i": (0x17, False),
    "o": (0x18, False), "p": (0x19, False),
    "[": (0x1A, False), "]": (0x1B, False), "\\": (0x2B, False),
    "capslock": (0x3A, False),
    "a": (0x1E, False), "s": (0x1F, False), "d": (0x20, False), "f": (0x21, False),
    "g": (0x22, False), "h": (0x23, False), "j": (0x24, False), "k": (0x25, False),
    "l": (0x26, False),
    ";": (0x27, False), "'": (0x28, False),
    "enter": (0x1C, False),
    "shift": (0x2A, False), "shiftleft": (0x2A, False), "shiftright": (0x36, False),
    "z": (0x2C, False), "x": (0x2D, False), "c": (0x2E, False), "v": (0x2F, False),
    "b": (0x30, False), "n": (0x31, False), "m": (0x32, False),
    ",": (0x33, False), ".": (0x34, False), "/": (0x35, False),
    "ctrl": (0x1D, False), "ctrlleft": (0x1D, False),
    "alt": (0x38, False), "altleft": (0x38, False),
    "space": (0x39, False), " ": (0x39, False),
    # 扩展键 (E0 前缀)
    "up": (0x48, True), "down": (0x50, True),
    "left": (0x4B, True), "right": (0x4D, True),
    "insert": (0x52, True), "delete": (0x53, True),
    "home": (0x47, True), "end": (0x4F, True),
    "pageup": (0x49, True), "pagedown": (0x51, True),
    "ctrlright": (0x1D, True), "altright": (0x38, True),
    "win": (0x5B, True), "winleft": (0x5B, True), "winright": (0x5C, True),
    "printscreen": (0x37, True), "apps": (0x5D, True),
    # 数字键盘
    "numlock": (0x45, False), "scrolllock": (0x46, False), "pause": (0x46, False),
    "num0": (0x52, False), "num1": (0x4F, False), "num2": (0x50, False),
    "num3": (0x51, False), "num4": (0x4B, False), "num5": (0x4C, False),
    "num6": (0x4D, False), "num7": (0x47, False), "num8": (0x48, False),
    "num9": (0x49, False),
    "add": (0x4E, False), "subtract": (0x4A, False),
    "multiply": (0x37, False), "divide": (0x35, True), "decimal": (0x53, False),
}


class InputInjector:
    def __init__(self):
        self._backend = ""
        self._lock = threading.Lock()
        self._lib = None
        self._ctx = 0
        self._mouse_dev = 0
        self._kbd_dev = 0

        # 本地输入封锁(仅老师模式)状态
        self._can_filter = False
        self._blocked = False
        self._block_thread: Optional[threading.Thread] = None
        self._block_stop = threading.Event()
        self._fallback_lock: Optional[InputLockController] = None
        self._pred_kbd = None
        self._pred_mouse = None

        # 虚拟桌面几何(Interception 绝对坐标归一化用)
        self._virt_left = 0
        self._virt_top = 0
        self._virt_w = 1
        self._virt_h = 1
        self._refresh_virtual_desktop()

        if not self._try_interception():
            self._backend = "pyautogui"
            logger.info("InputInjector: backend=pyautogui (未检测到 Interception 驱动)")

    @property
    def backend(self) -> str:
        return self._backend

    def _refresh_virtual_desktop(self) -> None:
        try:
            user32 = ctypes.windll.user32
            self._virt_left = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
            self._virt_top = user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
            self._virt_w = max(1, user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
            self._virt_h = max(1, user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        except Exception as exc:
            logger.debug("GetSystemMetrics virtual desktop failed: %s", exc)

    def _try_interception(self) -> bool:
        try:
            lib = ctypes.CDLL("interception.dll")
        except OSError as exc:
            logger.info("interception.dll not loadable (%s) — 回退 pyautogui", exc)
            return False
        except Exception as exc:
            logger.warning("Loading interception.dll failed: %s", exc)
            return False

        try:
            lib.interception_create_context.restype = ctypes.c_void_p
            lib.interception_create_context.argtypes = []
            lib.interception_destroy_context.restype = None
            lib.interception_destroy_context.argtypes = [ctypes.c_void_p]
            lib.interception_send.restype = ctypes.c_int
            lib.interception_send.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
            ]
            lib.interception_is_keyboard.restype = ctypes.c_int
            lib.interception_is_keyboard.argtypes = [ctypes.c_int]
            lib.interception_is_mouse.restype = ctypes.c_int
            lib.interception_is_mouse.argtypes = [ctypes.c_int]

            ctx = lib.interception_create_context()
            if not ctx:
                logger.warning("interception_create_context 返回 NULL — 驱动未加载,回退 pyautogui")
                return False

            # 枚举设备 slot: 1..10 键盘, 11..20 鼠标。找到第一个真实存在的。
            kbd_dev = 0
            mouse_dev = 0
            for d in range(1, 1 + _INTERCEPTION_MAX_DEVICE):
                if kbd_dev == 0 and lib.interception_is_keyboard(d):
                    kbd_dev = d
                if mouse_dev == 0 and lib.interception_is_mouse(d):
                    mouse_dev = d
                if kbd_dev and mouse_dev:
                    break
            # 找不到真实设备时用默认 slot,驱动仍会按类别派发
            if kbd_dev == 0:
                kbd_dev = 1
            if mouse_dev == 0:
                mouse_dev = 11

            self._lib = lib
            self._ctx = ctx
            self._kbd_dev = kbd_dev
            self._mouse_dev = mouse_dev

            try:
                lib.interception_set_filter.restype = None
                lib.interception_set_filter.argtypes = [
                    ctypes.c_void_p, _PREDICATE_T, ctypes.c_ushort,
                ]
                lib.interception_wait_with_timeout.restype = ctypes.c_int
                lib.interception_wait_with_timeout.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                lib.interception_receive.restype = ctypes.c_int
                lib.interception_receive.argtypes = [
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
                ]
                self._can_filter = True
            except Exception as exc:
                logger.warning("interception filter funcs unavailable (%s) — 仅老师降级 LL 钩子", exc)
                self._can_filter = False

            self._backend = "interception"
            logger.info("InputInjector: backend=interception (kbd=%d mouse=%d)", kbd_dev, mouse_dev)
            return True

        except Exception as exc:
            logger.warning("Interception setup failed: %s — 回退 pyautogui", exc)
            return False

    def close(self) -> None:
        try:
            self.unblock_local_input()
        except Exception:
            pass
        with self._lock:
            if self._lib is not None and self._ctx:
                try:
                    self._lib.interception_destroy_context(self._ctx)
                except Exception:
                    pass
            self._ctx = 0
            self._lib = None
            self._backend = ""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def mouse_move(self, x: int, y: int) -> None:
        with self._lock:
            if self._backend == "interception":
                self._ic_mouse_move(x, y)
            else:
                self._pa_mouse_move(x, y)

    def mouse_button(self, button: str, down: bool) -> None:
        """button: 'left'/'right'/'middle'"""
        with self._lock:
            if self._backend == "interception":
                self._ic_mouse_button(button, down)
            else:
                self._pa_mouse_button(button, down)

    def mouse_click(self, x: int, y: int, button: str = "left") -> None:
        with self._lock:
            if self._backend == "interception":
                self._ic_mouse_move(x, y)
                self._ic_mouse_button(button, True)
                self._ic_mouse_button(button, False)
            else:
                self._pa_mouse_move(x, y)
                self._pa_mouse_button(button, True)
                self._pa_mouse_button(button, False)

    def scroll(self, clicks: int) -> None:
        """clicks: 正数向上,负数向下(与 pyautogui 一致)"""
        with self._lock:
            if self._backend == "interception":
                self._ic_scroll(clicks)
            else:
                self._pa_scroll(clicks)

    def key_down(self, key: str) -> None:
        with self._lock:
            if self._backend == "interception":
                self._ic_key(key, True)
            else:
                self._pa_key(key, True)

    def key_up(self, key: str) -> None:
        with self._lock:
            if self._backend == "interception":
                self._ic_key(key, False)
            else:
                self._pa_key(key, False)

    def type_unicode(self, text: str) -> None:
        """以 Unicode 方式键入文本（手机软键盘/中文输入用），独立于 backend。

        走 user32.SendInput + KEYEVENTF_UNICODE，可输入任意字符(含中文)且不受
        键盘布局影响。Interception 是 scancode 级、不支持 Unicode，故此处统一用 SendInput。
        """
        if not text:
            return
        with self._lock:
            try:
                self._send_unicode(text)
            except Exception as exc:
                logger.debug("type_unicode failed: %s", exc)

    def key_combo(self, keys) -> None:
        """按下一组键(组合键)，短暂保持后逆序抬起。

        keys: 键名列表，如 ["ctrl", "shift", "escape"] / ["win"] / ["alt", "tab"]。
        注意：Ctrl+Alt+Del 无法用这种方式触发(Windows 安全保留)，需走 _sas_bridge。
        """
        keys = [str(k).lower() for k in (keys or []) if k]
        if not keys:
            return
        with self._lock:
            press = self._ic_key if self._backend == "interception" else self._pa_key
            for k in keys:
                press(k, True)
            # 短暂保持，让目标应用识别为同时按下
            time.sleep(0.04)
            for k in reversed(keys):
                press(k, False)

    # ------------------------------------------------------------------
    # 本地输入封锁(仅老师模式) —— 封学生硬件、放行老师注入
    # ------------------------------------------------------------------

    def block_local_input(self, *, keyboard: bool = True, mouse: bool = True) -> dict:
        with self._lock:
            if self._blocked:
                return {"ok": True, "already_blocked": True}
            method = ""
            if self._backend == "interception" and self._can_filter:
                try:
                    self._ic_block(keyboard, mouse)
                    method = "interception"
                except Exception as exc:
                    logger.warning("interception block failed, 降级 LL 钩子: %s", exc)
            if not method:
                if self._fallback_lock is None:
                    self._fallback_lock = InputLockController(allow_injected=True)
                self._fallback_lock.lock(keyboard=keyboard, mouse=mouse)
                method = "hook"
            self._blocked = True
            logger.info("local input blocked (method=%s, kbd=%s mouse=%s)", method, keyboard, mouse)
            return {"ok": True, "method": method}

    def unblock_local_input(self) -> dict:
        with self._lock:
            if not self._blocked:
                return {"ok": True, "was_blocked": False}
            if self._backend == "interception" and self._can_filter:
                try:
                    self._ic_unblock()
                except Exception as exc:
                    logger.warning("interception unblock failed: %s", exc)
            if self._fallback_lock is not None:
                try:
                    self._fallback_lock.unlock()
                except Exception:
                    pass
            self._blocked = False
            logger.info("local input unblocked")
            return {"ok": True, "was_blocked": True}

    def _ic_block(self, keyboard: bool, mouse: bool) -> None:
        lib = self._lib
        # 保存回调引用防 GC（set_filter 同步遍历设备调用 predicate）
        self._pred_kbd = _PREDICATE_T(lambda d: lib.interception_is_keyboard(d))
        self._pred_mouse = _PREDICATE_T(lambda d: lib.interception_is_mouse(d))
        if keyboard:
            lib.interception_set_filter(self._ctx, self._pred_kbd, _IC_FILTER_KEY_ALL)
        if mouse:
            lib.interception_set_filter(self._ctx, self._pred_mouse, _IC_FILTER_MOUSE_ALL)
        self._block_stop.clear()
        self._block_thread = threading.Thread(
            target=self._ic_drain_loop, name="ic-input-block", daemon=True,
        )
        self._block_thread.start()

    def _ic_drain_loop(self) -> None:
        """收下真实硬件 stroke 但不转发 = 丢弃，学生硬件输入被封；
        老师走 interception_send 注入(往 OS 方向)，不进本接收队列。"""
        lib = self._lib
        buf = ctypes.create_string_buffer(64)  # 容纳 key/mouse stroke
        while not self._block_stop.is_set():
            try:
                dev = lib.interception_wait_with_timeout(self._ctx, 100)
                if not dev:
                    continue
                lib.interception_receive(self._ctx, dev, buf, 1)
            except Exception as exc:
                logger.error("interception drain loop error, stopping block drain: %s", exc)
                break

    def _ic_unblock(self) -> None:
        lib = self._lib
        # 先清过滤,真实输入恢复直通
        if self._pred_kbd is not None:
            lib.interception_set_filter(self._ctx, self._pred_kbd, _IC_FILTER_NONE)
        if self._pred_mouse is not None:
            lib.interception_set_filter(self._ctx, self._pred_mouse, _IC_FILTER_NONE)
        self._block_stop.set()
        t = self._block_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._block_thread = None

    # ------------------------------------------------------------------
    # Interception backend
    # ------------------------------------------------------------------

    def _send_mouse(self, state: int, flags: int, rolling: int, x: int, y: int) -> None:
        stroke = _InterceptionMouseStroke(
            state=state, flags=flags, rolling=rolling, x=x, y=y, information=0,
        )
        self._lib.interception_send(self._ctx, self._mouse_dev, ctypes.byref(stroke), 1)

    def _send_key(self, code: int, state: int) -> None:
        stroke = _InterceptionKeyStroke(code=code, state=state, information=0)
        self._lib.interception_send(self._ctx, self._kbd_dev, ctypes.byref(stroke), 1)

    def _send_unicode(self, text: str) -> None:
        if _INPUT is None:
            # 退化：用 pyautogui.typewrite(仅 ASCII)
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                pyautogui.typewrite(text, _pause=False)
            except Exception as exc:
                logger.debug("pyautogui typewrite: %s", exc)
            return
        user32 = ctypes.windll.user32
        for ch in text:
            cp = ord(ch)
            for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                ki = _KEYBDINPUT(wVk=0, wScan=cp, dwFlags=flags, time=0, dwExtraInfo=0)
                inp = _INPUT(type=_INPUT_KEYBOARD, u=_INPUTUNION(ki=ki))
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))

    def _ic_mouse_move(self, x: int, y: int) -> None:
        nx = int((int(x) - self._virt_left) * 65535 / self._virt_w)
        ny = int((int(y) - self._virt_top) * 65535 / self._virt_h)
        nx = max(0, min(65535, nx))
        ny = max(0, min(65535, ny))
        self._send_mouse(0, _MOVE_ABSOLUTE | _MOVE_VIRTUAL_DESKTOP, 0, nx, ny)

    def _ic_mouse_button(self, button: str, down: bool) -> None:
        if button == "left":
            state = _MOUSE_LEFT_DOWN if down else _MOUSE_LEFT_UP
        elif button == "right":
            state = _MOUSE_RIGHT_DOWN if down else _MOUSE_RIGHT_UP
        elif button == "middle":
            state = _MOUSE_MIDDLE_DOWN if down else _MOUSE_MIDDLE_UP
        else:
            return
        self._send_mouse(state, 0, 0, 0, 0)

    def _ic_scroll(self, clicks: int) -> None:
        # WHEEL_DELTA = 120;正数向上
        rolling = int(clicks) * 120
        self._send_mouse(_MOUSE_WHEEL, 0, rolling, 0, 0)

    def _ic_key(self, key: str, down: bool) -> None:
        key_norm = (key or "").lower()
        info = _SC.get(key_norm)
        if info is None:
            # 未知键名后备:单字符直接取 ASCII;其他走 pyautogui
            if len(key_norm) == 1 and key_norm in _SC:
                info = _SC[key_norm]
            else:
                self._pa_key(key, down)
                return
        code, is_e0 = info
        state = _KEY_DOWN if down else _KEY_UP
        if is_e0:
            state |= _KEY_E0
        self._send_key(code, state)

    # ------------------------------------------------------------------
    # pyautogui fallback
    # ------------------------------------------------------------------

    def _pa_mouse_move(self, x: int, y: int) -> None:
        if _INPUT is not None:
            try:
                if self._virt_w <= 1 or self._virt_h <= 1:
                    self._refresh_virtual_desktop()
                denom_x = max(1, self._virt_w - 1)
                denom_y = max(1, self._virt_h - 1)
                nx = int(round((int(x) - self._virt_left) * 65535 / denom_x))
                ny = int(round((int(y) - self._virt_top) * 65535 / denom_y))
                nx = max(0, min(65535, nx))
                ny = max(0, min(65535, ny))
                mi = _MOUSEINPUT(
                    dx=nx,
                    dy=ny,
                    mouseData=0,
                    dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
                    time=0,
                    dwExtraInfo=0,
                )
                inp = _INPUT(type=_INPUT_MOUSE, u=_INPUTUNION(mi=mi))
                sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
                if sent:
                    return
                logger.debug("SendInput mouse move returned 0; falling back to pyautogui")
            except Exception as exc:
                logger.debug("SendInput mouse move failed (%s); falling back to pyautogui", exc)
        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.moveTo(int(x), int(y), _pause=False)
        except Exception as exc:
            logger.debug("pyautogui moveTo: %s", exc)

    def _pa_mouse_button(self, button: str, down: bool) -> None:
        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            if down:
                pyautogui.mouseDown(button=button, _pause=False)
            else:
                pyautogui.mouseUp(button=button, _pause=False)
        except Exception as exc:
            logger.debug("pyautogui mouse button: %s", exc)

    def _pa_scroll(self, clicks: int) -> None:
        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.scroll(int(clicks), _pause=False)
        except Exception as exc:
            logger.debug("pyautogui scroll: %s", exc)

    def _pa_key(self, key: str, down: bool) -> None:
        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            if down:
                pyautogui.keyDown(key, _pause=False)
            else:
                pyautogui.keyUp(key, _pause=False)
        except Exception as exc:
            logger.debug("pyautogui key: %s", exc)


# --- 模块单例 ---

_singleton: Optional[InputInjector] = None
_singleton_lock = threading.Lock()


def get_input_injector() -> InputInjector:
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = InputInjector()
        return _singleton
