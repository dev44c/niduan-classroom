"""锁定到桌面控制器。

启用后，任何非桌面/任务栏的前台窗口会被立即最小化，
让学生实际无法使用其他应用，但仍可看到桌面与图标。

基于 SetWinEventHook(EVENT_SYSTEM_FOREGROUND) 事件驱动，
不做轮询，资源占用极低。
"""
import ctypes
import ctypes.wintypes as wt
import logging
import os
import sys
import threading
from typing import Optional

_log = logging.getLogger("client.desktop_lock")

# 白名单类名：这些前台窗口不会被最小化
_ALLOWED_CLASSES = {
    "Progman",                      # 桌面
    "WorkerW",                      # 桌面壁纸 worker
    "Shell_TrayWnd",                # 主任务栏
    "Shell_SecondaryTrayWnd",       # 副显示器任务栏
    "DV2ControlHost",               # 开始菜单宿主（Win10 旧版）
    "Windows.UI.Core.CoreWindow",   # 开始菜单 / Cortana / 搜索
    "ApplicationFrameWindow",       # 部分系统 UWP 容器（不最小化以免闪烁）
    "Shell_InputSwitchTopLevelWindow",  # 输入法切换
    "NotifyIconOverflowWindow",     # 托盘溢出
}


class DesktopLockController:
    """锁定到桌面：事件驱动的前台窗口最小化器。

    与 ClassroomLockController（全屏遮罩）不同，这里允许学生操作桌面图标，
    只是不允许"切到别的应用"——任何前台窗口被切出，立即被压到最小化。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._active = False
        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._stop_event = threading.Event()
        self._ready = threading.Event()

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32"

    def get_status(self) -> dict:
        with self._lock:
            return {"supported": self.supported(), "active": self._active}

    def lock(self) -> dict:
        if not self.supported():
            return {"ok": False, "error": "desktop lock only supports Windows"}
        with self._lock:
            if self._active and self._thread and self._thread.is_alive():
                return {"ok": True, "already_active": True}
            self._stop_event.clear()
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._hook_loop, name="desktop-lock-hook", daemon=True
            )
            self._thread.start()
            self._active = True
        self._ready.wait(timeout=2.0)
        # 立即对当前前台窗口做一次判定
        try:
            self._minimize_foreground_if_not_desktop()
        except Exception as exc:
            _log.debug("initial minimize failed: %s", exc)
        _log.info("desktop lock activated")
        return {"ok": True, "active": True}

    def unlock(self) -> dict:
        with self._lock:
            was_active = self._active
            self._active = False
            thread = self._thread
            tid = self._thread_id
            self._thread = None
            self._thread_id = 0
        if not thread or not thread.is_alive():
            return {"ok": True, "unlocked": True, "was_active": was_active}
        self._stop_event.set()
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        thread.join(timeout=3.0)
        _log.info("desktop lock deactivated")
        return {"ok": True, "unlocked": True, "was_active": was_active}

    # ------------------------------------------------------------------

    def _hook_loop(self):
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()

            WINEVENTPROC = ctypes.CFUNCTYPE(
                None, ctypes.c_void_p, wt.DWORD, wt.HWND,
                ctypes.c_long, ctypes.c_long, wt.DWORD, wt.DWORD,
            )

            def _proc(hook, event, hwnd, id_obj, id_child, thread_id, ev_time):
                # OBJID_WINDOW = 0：仅处理顶层窗口事件
                if not hwnd or id_obj != 0 or id_child != 0:
                    return
                if self._stop_event.is_set():
                    return
                try:
                    self._maybe_minimize(hwnd)
                except Exception as exc:
                    _log.debug("minimize failed hwnd=%s: %s", hwnd, exc)

            cb = WINEVENTPROC(_proc)

            # 同时监听三类事件——从任务栏点回被最小化的窗口时顺序为：
            #   MINIMIZEEND → FOREGROUND；只挂 FOREGROUND 会与 Windows 的还原流程竞态
            # OBJECT_SHOW 用来兜底新创建 / 从托盘弹出的窗口
            EVENT_SYSTEM_FOREGROUND = 0x0003
            EVENT_SYSTEM_MINIMIZEEND = 0x0017
            EVENT_OBJECT_SHOW = 0x8002
            WINEVENT_OUTOFCONTEXT = 0
            WINEVENT_SKIPOWNPROCESS = 0x0002
            flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS

            hooks = []
            for ev in (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_MINIMIZEEND, EVENT_OBJECT_SHOW):
                h = user32.SetWinEventHook(ev, ev, None, cb, 0, 0, flags)
                if h:
                    hooks.append(h)
                else:
                    _log.warning("SetWinEventHook(%#x) failed, error=%d",
                                 ev, kernel32.GetLastError())

            self._ready.set()
            if not hooks:
                return

            msg = wt.MSG()
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            for h in hooks:
                try:
                    user32.UnhookWinEvent(h)
                except Exception:
                    pass
            _log.info("desktop lock hooks removed (%d)", len(hooks))
        except Exception as exc:
            _log.exception("desktop lock hook crashed: %s", exc)
            self._ready.set()

    def _maybe_minimize(self, hwnd: int) -> None:
        user32 = ctypes.windll.user32
        # 跳过本进程窗口（避免最小化课堂锁屏遮罩、学生工具栏等）
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid():
            return
        # 跳过不可见 / 子窗口
        if not user32.IsWindowVisible(hwnd):
            return
        GWL_STYLE = -16
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        if style & WS_CHILD:
            return
        if not (style & WS_VISIBLE):
            return
        # 已最小化就跳过（MINIMIZEEND 会在一次还原过程中可能连续触发）
        if user32.IsIconic(hwnd):
            return
        # 类名白名单
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        cls = buf.value
        if cls in _ALLOWED_CLASSES:
            return
        # 用 PostMessage 投递 WM_SYSCOMMAND/SC_MINIMIZE：跨进程比 ShowWindow 更稳，
        # 且由目标窗口自己的消息泵执行，避免与 Windows 正在进行的激活/还原打架
        WM_SYSCOMMAND = 0x0112
        SC_MINIMIZE = 0xF020
        if not user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_MINIMIZE, 0):
            # 兜底
            SW_MINIMIZE = 6
            user32.ShowWindow(hwnd, SW_MINIMIZE)
        _log.debug("minimized hwnd=%s class=%s pid=%s", hwnd, cls, pid.value)

    def _minimize_foreground_if_not_desktop(self) -> None:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            self._maybe_minimize(hwnd)
