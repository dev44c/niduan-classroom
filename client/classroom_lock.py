"""课堂锁屏控制器。"""

from .branding import brand_window_title
import queue
import sys
import threading
from dataclasses import dataclass
from typing import Optional

from .ui_utils import apply_window_icon


@dataclass
class LockState:
    locked: bool = False
    message: str = ""
    bg_color: str = "#111111"
    text_color: str = "#f2f2f2"
    title: str = "课堂锁屏中"


class ClassroomLockController:
    """基于 Tk 全屏覆盖层实现简单课堂锁屏。

    设计原则：
    - lock() 幂等：只要当前已锁定且 UI 线程存活，重复调用直接返回
    - unlock() 无条件：无论当前状态如何，一定清除所有锁屏
    """

    def __init__(self, *, enabled: bool = True, topmost: bool = True, default_message: str = ""):
        self._enabled = bool(enabled)
        self._topmost = bool(topmost)
        self._default_message = default_message or "课堂已锁屏，请等待老师解锁"

        self._lock = threading.Lock()
        self._state = LockState(False, "")
        self._ui_thread: Optional[threading.Thread] = None
        self._ui_ready = threading.Event()
        self._commands: "queue.Queue[tuple[str, dict]]" = queue.Queue()
        self._apply_lock = threading.RLock()
        self._command_epoch = 0

    def _supported(self) -> bool:
        return sys.platform == "win32"

    def get_status(self) -> dict:
        with self._lock:
            return {
                "supported": self._supported(),
                "enabled": self._enabled,
                "locked": self._state.locked,
                "message": self._state.message,
            }

    def lock(self, message: str = "", *, bg_color: str = "", text_color: str = "", title: str = "") -> dict:
        if not self._enabled:
            return {"ok": False, "error": "classroom lock is disabled by config"}
        if not self._supported():
            return {"ok": False, "error": "classroom lock only supports Windows client"}

        text = (message or "").strip() or self._default_message
        bg = (bg_color or "").strip() or "#111111"
        fg = (text_color or "").strip() or "#f2f2f2"
        ttl = (title or "").strip() or "课堂锁屏中"

        with self._lock:
            # 幂等：已锁定且 UI 线程存活 → 跳过
            if self._state.locked and self._ui_thread and self._ui_thread.is_alive():
                return {"ok": True, "locked": True, "already_locked": True}
            # 如果 state 说已锁定但 UI 线程已死，重置状态后重新锁定
            self._state.locked = False

        if not self._ensure_ui_thread():
            return {"ok": False, "error": "cannot initialize lock UI thread"}

        self._commands.put(("lock", {
            "message": text,
            "bg_color": bg,
            "text_color": fg,
            "title": ttl,
        }))
        with self._lock:
            self._state.locked = True
            self._state.message = text
            self._state.bg_color = bg
            self._state.text_color = fg
            self._state.title = ttl
        return {"ok": True, "locked": True, "already_locked": False}

    def queue_guarded(self, options, apply, cancel) -> dict:
        epoch = self._command_epoch
        if not self._enabled or not self._supported() or not self._ensure_ui_thread():
            return {'ok':False}
        self._commands.put(('guarded', {'options':dict(options), 'apply':apply, 'cancel':cancel, 'epoch':epoch}))
        return {'ok':True}

    def _consume_guarded(self, payload, display):
        """Called only by the GUI queue consumer; display is the actual effect."""
        def show():
            options = payload['options']
            display()
            with self._lock:
                self._state.locked = True
                self._state.message = options.get('message') or self._default_message
        with self._apply_lock:
            if payload['epoch'] != self._command_epoch:
                payload['cancel']()
                return
            payload['apply'](show)

    def unlock(self, *, cleanup=None) -> dict:
        with self._apply_lock:
            self._command_epoch += 1
            # All linked cleanup and overlay cancellation share the same
            # boundary as guarded display/effects, including dequeued tickets.
            if cleanup is not None:
                cleanup()
            return self._unlock()

    def _unlock(self) -> dict:
        """无条件解锁。不检查 enabled/supported，确保任何情况下都能解除锁屏。"""
        # 1. 清空命令队列，丢弃所有排队中的 lock 命令
        self._drain_queue()

        # 2. 向 UI 线程发送 unlock（只要线程还活着就发）
        if self._ui_thread and self._ui_thread.is_alive():
            self._commands.put(("unlock", {}))

        # 3. 无条件重置状态
        with self._lock:
            was_locked = self._state.locked
            self._state.locked = False
            self._state.message = ""
        return {"ok": True, "locked": False, "already_unlocked": not was_locked}

    def _drain_queue(self):
        """清空命令队列中所有待处理命令。"""
        while True:
            try:
                op, payload = self._commands.get_nowait()
                if op == 'guarded':
                    payload['cancel']()
            except queue.Empty:
                break

    def _ensure_ui_thread(self) -> bool:
        if self._ui_thread and self._ui_thread.is_alive():
            return True

        self._ui_ready.clear()
        self._ui_thread = threading.Thread(target=self._ui_loop, name="classroom-lock-ui", daemon=True)
        self._ui_thread.start()
        self._ui_ready.wait(timeout=2.0)
        return self._ui_thread.is_alive()

    @staticmethod
    def _get_real_screen_size() -> tuple[int, int]:
        """通过 Win32 API 获取真实屏幕像素尺寸（不受 DPI 缩放影响）。"""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            # 先尝试设置 DPI 感知，确保拿到物理像素
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
            except Exception:
                try:
                    user32.SetProcessDPIAware()
                except Exception:
                    pass
            # SM_CXSCREEN=0, SM_CYSCREEN=1 获取主屏幕物理分辨率
            w = user32.GetSystemMetrics(0)
            h = user32.GetSystemMetrics(1)
            if w > 0 and h > 0:
                return (w, h)
        except Exception:
            pass
        return (0, 0)

    def _ui_loop(self):
        try:
            import tkinter as tk
            from tkinter import font as tkfont
        except Exception:
            self._ui_ready.set()
            return

        try:
            import customtkinter as ctk  # type: ignore
            _USE_CTK = True
            try:
                ctk.set_appearance_mode("dark")
            except Exception:
                pass
        except ImportError:
            ctk = None  # type: ignore
            _USE_CTK = False

        root = tk.Tk()
        root.withdraw()
        root.title(brand_window_title('课堂锁屏（后台窗口）'))
        apply_window_icon(root, "lock")

        overlay = tk.Toplevel(root)
        overlay.withdraw()
        overlay.title(brand_window_title('课堂锁屏'))
        apply_window_icon(overlay, "lock")

        # 使用 overrideredirect 去除窗口装饰并覆盖任务栏
        overlay.overrideredirect(True)
        overlay.configure(bg="#111111")

        # 获取屏幕尺寸：优先 Win32 API，回退 Tk
        def _screen_size() -> tuple[int, int]:
            w, h = self._get_real_screen_size()
            if w > 0 and h > 0:
                return (w, h)
            return (root.winfo_screenwidth(), root.winfo_screenheight())

        sw, sh = _screen_size()
        overlay.geometry(f"{sw}x{sh}+0+0")

        if self._topmost:
            try:
                overlay.attributes("-topmost", True)
            except Exception:
                pass

        def _block_close():
            return None

        overlay.protocol("WM_DELETE_WINDOW", _block_close)

        # 阻止各种快捷键
        for key in ("<Alt-F4>", "<Escape>", "<Alt-Tab>", "<Alt-Escape>"):
            overlay.bind(key, lambda _evt: "break")

        # 内容容器（用于居中布局）
        container = tk.Frame(overlay, bg="#111111")
        container.place(relx=0.5, rely=0.5, anchor="center")

        # 顶部装饰圆点 (锁的图形提示, 替代纯文字)
        icon_label = tk.Label(
            container, text="🔒",
            fg="#fbbf24", bg="#111111",
            font=tkfont.Font(size=64, weight="bold"),
        )
        icon_label.pack(pady=(0, 16))

        if _USE_CTK:
            title_label = ctk.CTkLabel(
                container, text="课堂锁屏中",
                text_color="#f2f2f2",
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=46, weight="bold"),
                fg_color="transparent",
            )
            title_label.pack(pady=(0, 12))
            # 分隔细线 (橙黄色,与锁图标呼应)
            divider = tk.Frame(container, bg="#fbbf24", height=3, width=120)
            divider.pack(pady=(0, 22))
            message_label = ctk.CTkLabel(
                container, text=self._default_message,
                text_color="#dddddd",
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=26),
                wraplength=1400, justify="center",
                fg_color="transparent",
            )
            message_label.pack(padx=80)
        else:
            title_label = tk.Label(
                container, text="课堂锁屏中",
                fg="#f2f2f2", bg="#111111",
                font=tkfont.Font(size=46, weight="bold"),
            )
            title_label.pack(pady=(0, 12))
            divider = tk.Frame(container, bg="#fbbf24", height=3, width=120)
            divider.pack(pady=(0, 22))
            message_label = tk.Label(
                container, text=self._default_message,
                fg="#dddddd", bg="#111111",
                wraplength=1400, justify="center",
                font=tkfont.Font(size=26),
            )
            message_label.pack(padx=80)

        from .branding import get_branding
        school = get_branding().get("school_short_name", "")
        if school:
            tk.Label(container, text=school, fg="#949ba4", bg="#111111",
                     font=("Microsoft YaHei UI", 13)).pack(pady=(12, 0))

        self._ui_ready.set()

        # 跟踪锁屏是否可见
        _visible = {"v": False}

        def _enforce_fullscreen():
            """持续循环：重新获取屏幕尺寸 → 覆盖全屏 → 置顶 → 抢焦点。

            解决屏幕监看等功能改变分辨率/DPI 后锁屏窗口缩小的问题。
            """
            if _visible["v"]:
                try:
                    w, h = _screen_size()
                    overlay.geometry(f"{w}x{h}+0+0")
                    if self._topmost:
                        overlay.attributes("-topmost", True)
                    overlay.lift()
                    overlay.focus_force()
                except Exception:
                    pass
            root.after(500, _enforce_fullscreen)

        def _show_lock(payload):
            # UI 层面也做幂等：已显示则跳过
            if _visible["v"]:
                return
            msg_text = payload.get("message") or self._default_message
            bg = payload.get("bg_color") or "#111111"
            fg = payload.get("text_color") or "#f2f2f2"
            ttl = payload.get("title") or "课堂锁屏中"

            # 更新颜色和文本 (CTk 用 text_color/fg_color, tk 用 fg/bg)
            overlay.configure(bg=bg)
            container.configure(bg=bg)
            icon_label.configure(bg=bg)
            if _USE_CTK:
                title_label.configure(text=ttl, text_color=fg)
                message_label.configure(text=msg_text, text_color=fg)
            else:
                title_label.configure(text=ttl, fg=fg, bg=bg)
                message_label.configure(text=msg_text, fg=fg, bg=bg)

            # 立即按最新屏幕尺寸铺满
            w, h = _screen_size()
            overlay.geometry(f"{w}x{h}+0+0")

            overlay.deiconify()
            overlay.lift()
            overlay.focus_force()
            _visible["v"] = True

        def _poll_commands():
            try:
                while True:
                    op, payload = self._commands.get_nowait()
                    if op == "lock":
                        _show_lock(payload)
                    elif op == 'guarded':
                        self._consume_guarded(payload, lambda: _show_lock(payload['options']))
                    elif op == "unlock":
                        overlay.withdraw()
                        _visible["v"] = False
            except queue.Empty:
                pass
            root.after(100, _poll_commands)

        root.after(100, _poll_commands)
        root.after(500, _enforce_fullscreen)
        root.mainloop()
