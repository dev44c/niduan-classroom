"""临时消息弹窗（学生端"发消息"接收方）。

教师在 WebUI 仪表盘右键"发消息"后，服务端下发 module=message / action=show。
本控制器在独立 UI 线程里持有一个隐藏的 Tk root，每条消息弹出一个独立 Toplevel：

- ``content_type="text"``：等宽换行的正文（Microsoft YaHei UI），保留换行。
  支持图文混排：正文中的【图N】标记处按 ``images``（base64）内嵌渲染图片，
  图文顺序与教师编辑时一致（PIL 缺失 / 解码失败时保留标记占位，不阻断文本）。
- ``content_type="code"``：Consolas 等宽、**不换行**、保留所有缩进/空格，配水平滚动条，
  保证教师发送的代码格式原样无误。
- 正文用只读 ``tk.Text``：可鼠标选中 + Ctrl+C，并提供"复制全文"按钮与右键菜单。

窗口行为开关（教师发送时设定）：
- ``allow_copy=False``：无复制按钮/右键菜单，拦截 Ctrl+C/Ctrl+A 并即时清除选区。
- ``allow_close=False``：无关闭按钮、拦截 WM_DELETE_WINDOW（含 Alt+F4），
  仅教师可通过 ``close_all()``（module=message / action=close）远程关闭。

打开中的窗口在控制器登记（含 allow_close 标记），开/关变化经
``set_on_windows_changed`` 回调即时上报（→ status_report），服务端据此
在仪表盘右键菜单显示"关闭消息窗口"入口。

UI 全部在本线程执行（与 interaction_popup / chat_window 一致的多 Tk 进程模式）。
"""
from __future__ import annotations

from .branding import brand_window_title

import logging
import queue
import re
import threading
from datetime import datetime
from typing import Callable, Optional

from .ui_theme import get_system_accent
from .ui_utils import apply_window_icon

_log = logging.getLogger("client.message")

_IMG_TOKEN_RE = re.compile(r"【图(\d+)】")


def _fmt_time(iso: str) -> str:
    s = str(iso or "").strip()
    if not s:
        return ""
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt.strftime("%m-%d %H:%M")
    except Exception:
        return s


class MessagePopupController:
    """瞬时消息弹窗控制器。``show(msg)`` / ``close_all()`` 线程安全，可从任意线程调用。"""

    def __init__(self, *, enabled: bool = True, topmost: bool = True):
        self._enabled = bool(enabled)
        self._topmost = bool(topmost)
        self._queue: "queue.Queue[dict]" = queue.Queue()
        self._ui_thread: Optional[threading.Thread] = None
        self._ui_ready = threading.Event()
        self._lock = threading.Lock()
        self._root = None
        self._last_error = ""
        # 打开中的窗口登记：id(win) → {"win": Toplevel, "allow_close": bool}
        self._win_lock = threading.Lock()
        self._open_wins: dict = {}
        self._on_changed: Optional[Callable[[dict], None]] = None

    # ── 对外 API ──

    def show(self, msg: dict) -> bool:
        """排入一条消息并弹窗。返回 True 表示 UI 线程可用、已成功排队。"""
        if not self._enabled:
            return False
        self._ensure_thread()
        if not self._ui_ready.wait(timeout=2.0):
            _log.warning("message popup UI not ready: %s", self._last_error or "timeout")
            return False
        self._queue.put(dict(msg or {}))
        return True

    def close_all(self) -> int:
        """关闭全部打开中的消息窗口（教师远程关闭）。返回排队关闭的窗口数。"""
        with self._win_lock:
            n = len(self._open_wins)
        if n == 0:
            return 0
        with self._lock:
            alive = self._ui_thread is not None and self._ui_thread.is_alive()
        if not alive:
            return 0
        # 经队列回到 UI 线程销毁（tkinter 非线程安全，沿用 show 的 drain 通道）
        self._queue.put({"__op__": "close_all"})
        return n

    def get_open_stats(self) -> dict:
        with self._win_lock:
            open_count = len(self._open_wins)
            no_close = sum(1 for v in self._open_wins.values() if not v.get("allow_close", True))
        return {"open_count": open_count, "no_close_count": no_close}

    def set_on_windows_changed(self, cb: Optional[Callable[[dict], None]]) -> None:
        """窗口开/关变化回调（UI 线程调用，参数为 get_open_stats() 结果）。"""
        self._on_changed = cb

    # ── 窗口登记 ──

    def _register_window(self, win, allow_close: bool) -> None:
        with self._win_lock:
            self._open_wins[id(win)] = {"win": win, "allow_close": bool(allow_close)}
        self._notify_changed()

    def _unregister_window(self, win) -> None:
        with self._win_lock:
            removed = self._open_wins.pop(id(win), None) is not None
        if removed:
            self._notify_changed()

    def _notify_changed(self) -> None:
        cb = self._on_changed
        if cb is None:
            return
        try:
            cb(self.get_open_stats())
        except Exception:
            _log.debug("windows-changed callback failed", exc_info=True)

    def _do_close_all(self) -> None:
        with self._win_lock:
            wins = [v.get("win") for v in self._open_wins.values()]
        closed = 0
        for w in wins:
            try:
                w.destroy()  # <Destroy> 绑定负责注销登记 + 上报
                closed += 1
            except Exception:
                _log.debug("destroy message window failed", exc_info=True)
        _log.info("[message] close_all destroyed %d window(s)", closed)

    # ── UI 线程 ──

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._ui_thread is not None and self._ui_thread.is_alive():
                return
            self._ui_ready.clear()
            self._ui_thread = threading.Thread(
                target=self._ui_loop, name="message-popup-ui", daemon=True,
            )
            self._ui_thread.start()

    def _ui_loop(self) -> None:
        try:
            import tkinter as tk  # noqa: F401
        except Exception as e:
            self._last_error = f"tkinter import failed: {e}"
            _log.warning("tkinter import failed: %s", e)
            self._ui_ready.set()
            return

        _use_ctk = True
        try:
            import customtkinter as ctk
            # 创建任何 CTk 窗口前必须设进程级 DPI 感知，否则高分屏双重缩放出屏
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass
            try:
                ctk.set_appearance_mode("dark")
                ctk.set_default_color_theme("dark-blue")
            except Exception:
                pass
        except ImportError:
            ctk = None
            _use_ctk = False
            _log.warning("customtkinter not installed; message popup falls back to plain tk")

        try:
            root = tk.Tk()
            root.withdraw()  # 必须紧跟 Tk()，再做主题/图标，避免启动闪窗
            root.title(brand_window_title('老师消息（后台窗口）'))
            apply_window_icon(root, "message")
        except Exception as e:
            self._last_error = f"create root failed: {e}"
            _log.exception("create message popup root failed")
            self._ui_ready.set()
            return

        self._root = root
        self._ctk = ctk
        self._use_ctk = _use_ctk
        self._tk = tk
        self._ui_ready.set()

        self._schedule_drain()
        try:
            root.mainloop()
        except Exception as e:
            _log.exception("message popup mainloop crashed: %s", e)

    def _schedule_drain(self) -> None:
        try:
            self._root.after(150, self._drain_queue)
        except Exception:
            pass

    def _drain_queue(self) -> None:
        try:
            while True:
                try:
                    msg = self._queue.get_nowait()
                except queue.Empty:
                    break
                op = msg.get("__op__", "")
                try:
                    if op == "close_all":
                        self._do_close_all()
                    else:
                        self._build_window(msg)
                except Exception as e:
                    _log.exception("build message window failed: %s", e)
        finally:
            self._schedule_drain()

    # ── 单条消息窗口 ──

    def _build_window(self, msg: dict) -> None:
        tk = self._tk
        ctk = self._ctk
        use_ctk = self._use_ctk
        root = self._root

        # 配色（深色 + 品牌蓝紫，与其它学生端窗口一致）
        BG = "#101522"
        BG_HEADER = "#1a2234"
        FG = "#e7ecf6"
        FG_DIM = "#9aa6be"
        BODY_FG = "#dbe4ff"
        ACCENT, ACCENT_HOVER = get_system_accent()  # 跟随系统强调色
        CLOSE_BG = "#2a2f3a"
        CLOSE_HOVER = "#3a4252"
        INPUT_BG = "#1e2636"
        OK_COLOR = "#39d98a"
        _FAMILY = "Microsoft YaHei UI"

        def _ctkfont(size: int, weight: str = "normal"):
            try:
                return ctk.CTkFont(family=_FAMILY, size=int(size), weight=weight)
            except Exception:
                return None

        title = str(msg.get("title", "") or "").strip()
        content = str(msg.get("content", "") or "")
        ctype = str(msg.get("content_type", "text") or "text").strip().lower()
        sender = str(msg.get("sender", "") or "").strip()
        created_at = _fmt_time(msg.get("created_at", ""))
        is_code = ctype == "code"
        allow_close = bool(msg.get("allow_close", True))
        allow_copy = bool(msg.get("allow_copy", True))

        # 图片映射：标记编号 → base64（仅 text 模式内嵌渲染）
        img_map: dict = {}
        if not is_code:
            for it in (msg.get("images") or []):
                if not isinstance(it, dict):
                    continue
                try:
                    n = int(it.get("n"))
                except Exception:
                    continue
                b64 = str(it.get("b64") or "")
                if n >= 1 and b64:
                    img_map[n] = b64
        has_imgs = bool(img_map)

        header_text = title or "老师消息"
        meta_bits = [b for b in (sender, created_at) if b]
        meta_text = "  ·  ".join(meta_bits)

        if use_ctk:
            win = ctk.CTkToplevel(root, fg_color=BG)
        else:
            win = tk.Toplevel(root)
            win.configure(bg=BG)
        apply_window_icon(win, "message")
        win.title(brand_window_title(header_text if header_text else "老师消息"))
        try:
            win.attributes("-topmost", bool(self._topmost))
        except Exception:
            pass
        win.resizable(True, True)

        # 禁止关闭：拦掉标题栏 X / Alt+F4，仅教师远程关闭
        if not allow_close:
            try:
                win.protocol("WM_DELETE_WINDOW", lambda: None)
            except Exception:
                pass

        # ── 顶部：标题 + 发件人/时间 ──
        if use_ctk:
            head = ctk.CTkFrame(win, fg_color=BG_HEADER, corner_radius=0)
            head.pack(fill="x", side="top")
            ctk.CTkLabel(
                head, text=header_text, text_color=FG,
                font=_ctkfont(18, "bold"), anchor="w", justify="left",
            ).pack(fill="x", padx=20, pady=(14, 0))
            if meta_text:
                ctk.CTkLabel(
                    head, text=meta_text, text_color=FG_DIM,
                    font=_ctkfont(11), anchor="w",
                ).pack(fill="x", padx=20, pady=(2, 12))
            else:
                ctk.CTkLabel(head, text="", height=4).pack(padx=20, pady=(0, 8))
        else:
            head = tk.Frame(win, bg=BG_HEADER)
            head.pack(fill="x", side="top")
            tk.Label(head, text=header_text, fg=FG, bg=BG_HEADER,
                     font=(_FAMILY, 16, "bold"), anchor="w").pack(fill="x", padx=20, pady=(14, 0))
            if meta_text:
                tk.Label(head, text=meta_text, fg=FG_DIM, bg=BG_HEADER,
                         font=(_FAMILY, 10), anchor="w").pack(fill="x", padx=20, pady=(2, 12))

        # ── 底部按钮：置顶开关 / 复制全文（allow_copy）/ 关闭（allow_close）──
        # 必须先于正文 pack(side="bottom")：pack 空间不足时收缩的是**后 pack** 的部件，
        # 这样被挤压的只会是正文区，按钮永不被顶出可视区（此前 footer 后 pack，
        # tk.Text 默认请求 80x24 字符的大尺寸，默认窗口下按钮直接看不见）。
        topmost_on = {"v": bool(self._topmost)}

        def _apply_topmost():
            try:
                win.attributes("-topmost", bool(topmost_on["v"]))
            except Exception:
                pass

        def _toggle_topmost():
            # 取消置顶后不额外 lower()：学生点自己的编辑器窗口即可自然盖过消息窗，
            # 主动压底反而容易"找不到消息窗"
            topmost_on["v"] = not topmost_on["v"]
            _apply_topmost()
            # 图片查看窗（transient 子窗）置顶态跟随消息窗，靠属主关系压在消息窗上方
            try:
                for child in win.winfo_children():
                    if isinstance(child, tk.Toplevel):
                        try:
                            child.attributes("-topmost", bool(topmost_on["v"]))
                        except Exception:
                            pass
            except Exception:
                pass
            _sync_pin_btn()

        def _to_clipboard(s: str):
            try:
                win.clipboard_clear()
                win.clipboard_append(s)
            except Exception:
                pass

        if use_ctk:
            footer = ctk.CTkFrame(win, fg_color=BG)
            footer.pack(fill="x", side="bottom", padx=18, pady=(0, 16))

            pin_btn = ctk.CTkButton(
                footer, text="取消置顶", width=100, height=36, corner_radius=8,
                fg_color="#26303f", hover_color="#33404f", text_color=FG,
                font=_ctkfont(13), command=_toggle_topmost,
            )

            def _sync_pin_btn():
                try:
                    if pin_btn.winfo_exists():
                        pin_btn.configure(text=("取消置顶" if topmost_on["v"] else "置顶显示"))
                except Exception:
                    pass
            _sync_pin_btn()
            pin_btn.pack(side="left")

            if allow_copy:
                copy_btn = ctk.CTkButton(
                    footer, text="复制全文", width=110, height=36, corner_radius=8,
                    fg_color="#26303f", hover_color="#33404f", text_color=FG,
                    font=_ctkfont(13),
                )

                def _reset_copy_ctk():
                    try:
                        if copy_btn.winfo_exists():
                            copy_btn.configure(text="复制全文", text_color=FG)
                    except Exception:
                        pass

                def _copy_all_ctk():
                    _to_clipboard(content)
                    copy_btn.configure(text="✓ 已复制", text_color=OK_COLOR)
                    win.after(1400, _reset_copy_ctk)
                copy_btn.configure(command=_copy_all_ctk)
                copy_btn.pack(side="left", padx=(10, 0))

            if allow_close:
                ctk.CTkButton(
                    footer, text="关闭", width=110, height=36, corner_radius=8,
                    fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
                    font=_ctkfont(13, "bold"), command=win.destroy,
                ).pack(side="right")
            else:
                ctk.CTkLabel(
                    footer, text="此消息需老师确认后关闭", text_color=FG_DIM,
                    font=_ctkfont(11),
                ).pack(side="right", pady=6)
        else:
            footer = tk.Frame(win, bg=BG)
            footer.pack(fill="x", side="bottom", padx=18, pady=(0, 16))

            pin_btn = tk.Button(
                footer, text="取消置顶", bg=CLOSE_BG, fg=FG,
                activebackground=CLOSE_HOVER, activeforeground=FG,
                relief="flat", bd=0, padx=14, pady=6, font=(_FAMILY, 11),
                command=_toggle_topmost,
            )

            def _sync_pin_btn():
                try:
                    if pin_btn.winfo_exists():
                        pin_btn.configure(text=("取消置顶" if topmost_on["v"] else "置顶显示"))
                except Exception:
                    pass
            _sync_pin_btn()
            pin_btn.pack(side="left")

            if allow_copy:
                copy_btn = tk.Button(
                    footer, text="复制全文", bg=CLOSE_BG, fg=FG,
                    activebackground=CLOSE_HOVER, activeforeground=FG,
                    relief="flat", bd=0, padx=14, pady=6, font=(_FAMILY, 11),
                )

                def _reset_copy_tk():
                    try:
                        if copy_btn.winfo_exists():
                            copy_btn.configure(text="复制全文", fg=FG)
                    except Exception:
                        pass

                def _copy_all_tk():
                    _to_clipboard(content)
                    copy_btn.configure(text="✓ 已复制", fg=OK_COLOR)
                    win.after(1400, _reset_copy_tk)
                copy_btn.configure(command=_copy_all_tk)
                copy_btn.pack(side="left", padx=(10, 0))

            if allow_close:
                tk.Button(
                    footer, text="关闭", bg=ACCENT, fg="#ffffff",
                    activebackground=ACCENT_HOVER, activeforeground="#ffffff",
                    relief="flat", bd=0, padx=18, pady=6, font=(_FAMILY, 11, "bold"),
                    command=win.destroy,
                ).pack(side="right")
            else:
                tk.Label(
                    footer, text="此消息需老师确认后关闭", fg=FG_DIM, bg=BG,
                    font=(_FAMILY, 10),
                ).pack(side="right", pady=6)

        # ── 正文：只读 tk.Text（allow_copy 时可选中/复制）──
        body_wrap = (tk.Frame(win, bg=BG) if not use_ctk
                     else ctk.CTkFrame(win, fg_color=BG))
        body_wrap.pack(fill="both", expand=True, padx=18, pady=(14, 8))

        text_font = ("Consolas", 11) if is_code else (_FAMILY, 12)
        txt = tk.Text(
            body_wrap,
            # 请求尺寸压小（默认 80x24 字符会把窗口请求撑爆），实际大小由 geometry 决定
            width=40, height=6,
            wrap=("none" if is_code else "word"),
            bg=INPUT_BG, fg=BODY_FG,
            insertbackground=BODY_FG,
            font=text_font,
            relief="flat", borderwidth=0,
            padx=12, pady=10,
            highlightthickness=1,
            highlightbackground="#26303f",
            highlightcolor="#3a4a66",
            selectbackground=ACCENT,
            selectforeground="#ffffff",
            exportselection=(1 if allow_copy else 0),
        )
        try:
            from tkinter import ttk
            vbar = ttk.Scrollbar(body_wrap, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=vbar.set)
            vbar.grid(row=0, column=1, sticky="ns")
            txt.grid(row=0, column=0, sticky="nsew")
            if is_code:
                hbar = ttk.Scrollbar(body_wrap, orient="horizontal", command=txt.xview)
                txt.configure(xscrollcommand=hbar.set)
                hbar.grid(row=1, column=0, sticky="ew")
            body_wrap.grid_rowconfigure(0, weight=1)
            body_wrap.grid_columnconfigure(0, weight=1)
        except Exception:
            txt.pack(fill="both", expand=True)

        # 窗口缩放系数（CTk 高分屏下物理/逻辑比；图片限宽按物理像素算）
        try:
            wscale = float(win._get_window_scaling())
        except Exception:
            wscale = 1.0
        if wscale <= 0:
            wscale = 1.0

        # 内嵌图片的引用必须长期持有（挂到窗口属性），否则被 GC 后图片空白
        win._msg_photos = []
        # 原始字节留给"点击放大"用（查看时按原图重新解码，不常驻大 PhotoImage）
        win._msg_raw_imgs = {}

        def _load_photo(n: int):
            b64 = img_map.get(n)
            if not b64:
                return None
            try:
                import base64
                import io
                raw = base64.b64decode(b64)
            except Exception:
                _log.warning("message image #%d base64 decode failed", n)
                return None
            try:
                from PIL import Image, ImageTk
                im = Image.open(io.BytesIO(raw))
                im.load()
                # 限宽：正文可视区约 560 逻辑px，超宽等比缩小（物理像素）
                max_w = max(200, int(560 * wscale))
                if im.width > max_w:
                    ratio = max_w / float(im.width)
                    im = im.resize((max_w, max(1, int(im.height * ratio))), Image.LANCZOS)
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                # PhotoImage 必须显式传 master，避免挂到被污染的 _default_root
                photo = ImageTk.PhotoImage(im, master=win)
                win._msg_photos.append(photo)
                win._msg_raw_imgs[n] = raw
                return photo
            except Exception:
                _log.warning("message image #%d render failed", n, exc_info=True)
                return None

        def _open_image_viewer(n: int):
            """点击内嵌图片 → 可缩放查看窗。

            与考试"放大镜"（interaction_popup._open_image_zoom）同一交互：滚轮
            缩放（以鼠标为中心）、左键拖拽平移、工具栏按钮、+/-/0/1 快捷键、
            双击适合窗口、Esc 关闭。查看窗 transient 挂在消息窗上——Z 序永远
            压在消息窗上方，不与消息窗抢置顶。
            """
            raw = getattr(win, "_msg_raw_imgs", {}).get(n)
            if not raw:
                return
            try:
                import io
                from PIL import Image as _Image, ImageTk as _ImageTk
            except Exception:
                return
            try:
                pil_original = _Image.open(io.BytesIO(raw))
                pil_original.load()
                if pil_original.mode not in ("RGB", "RGBA"):
                    pil_original = pil_original.convert("RGB")
                ow, oh = int(pil_original.width), int(pil_original.height)
                if ow <= 0 or oh <= 0:
                    return

                # 图片展示保留 tk.Toplevel + tk.Canvas（ImageTk 与 CTk 部件不兼容）
                viewer = tk.Toplevel(win)
                apply_window_icon(viewer, "image-view")
                viewer.title(brand_window_title("查看图片"))
                viewer.configure(bg="#05080f")
                # transient=属主窗口：查看窗永远在消息窗上方，消息窗点不上来，
                # 不需要也不参与置顶竞争；置顶态跟随消息窗当前状态
                try:
                    viewer.transient(win)
                except Exception:
                    pass
                try:
                    viewer.attributes("-topmost", bool(topmost_on["v"]))
                except Exception:
                    pass

                sw = int(viewer.winfo_screenwidth() or 1200)   # 物理像素
                sh = int(viewer.winfo_screenheight() or 800)
                ww = min(max(720, int(sw * 0.8)), max(720, sw - 80))
                wh = min(max(540, int(sh * 0.8)), max(540, sh - 100))
                viewer.geometry(f"{ww}x{wh}+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 2)}")
                viewer.minsize(480, 360)

                toolbar = tk.Frame(viewer, bg="#0c1220", height=46)
                toolbar.pack(side="top", fill="x")
                toolbar.pack_propagate(False)

                canvas = tk.Canvas(
                    viewer, bg="#05080f",
                    highlightthickness=0, borderwidth=0, cursor="fleur",
                )
                canvas.pack(side="top", fill="both", expand=True)

                zstate = {
                    "scale": 1.0,
                    "min_scale": 0.05,
                    "max_scale": 16.0,
                    "img_x": ww // 2,
                    "img_y": (wh - 46) // 2,
                    "image_id": None,
                    "photo": None,
                    "drag_origin": None,
                    "fit_done": False,
                    "render_after": None,
                }

                info_label = tk.Label(
                    toolbar, text="", bg="#0c1220", fg=FG_DIM, font=(_FAMILY, 10),
                )
                info_label.pack(side="right", padx=14)

                def _update_info():
                    pct = int(round(zstate["scale"] * 100))
                    info_label.config(
                        text=f"{ow}×{oh}   {pct}%   滚轮缩放 · 拖拽平移 · 0 适合 · 1 原图 · Esc 关闭"
                    )

                def _do_render():
                    zstate["render_after"] = None
                    scale = zstate["scale"]
                    nw = max(1, int(round(ow * scale)))
                    nh = max(1, int(round(oh * scale)))
                    try:
                        if scale < 1.0:
                            resample = _Image.LANCZOS
                        elif scale <= 1.001:
                            resample = _Image.NEAREST
                        else:
                            resample = _Image.BILINEAR
                        img = pil_original.resize((nw, nh), resample=resample)
                        photo = _ImageTk.PhotoImage(img, master=viewer)
                    except Exception as exc:
                        _log.warning("image zoom render failed scale=%.3f: %s", scale, exc)
                        return
                    zstate["photo"] = photo  # 持引用防 GC
                    if zstate["image_id"] is None:
                        zstate["image_id"] = canvas.create_image(
                            zstate["img_x"], zstate["img_y"], anchor="center", image=photo,
                        )
                    else:
                        canvas.itemconfigure(zstate["image_id"], image=photo)
                        canvas.coords(zstate["image_id"], zstate["img_x"], zstate["img_y"])
                    _update_info()

                def _schedule_render():
                    # 滚轮连续触发时合并到下一帧，避免每次都重采样大图
                    if zstate.get("render_after"):
                        return
                    try:
                        zstate["render_after"] = viewer.after(15, _do_render)
                    except Exception:
                        _do_render()

                def _fit_to_window():
                    cw = max(1, canvas.winfo_width())
                    ch = max(1, canvas.winfo_height())
                    fit = min(cw / ow, ch / oh, 1.0)
                    if fit <= 0:
                        fit = 1.0
                    zstate["scale"] = fit
                    zstate["img_x"] = cw // 2
                    zstate["img_y"] = ch // 2
                    _do_render()

                def _reset_actual():
                    cw = max(1, canvas.winfo_width())
                    ch = max(1, canvas.winfo_height())
                    zstate["scale"] = 1.0
                    zstate["img_x"] = cw // 2
                    zstate["img_y"] = ch // 2
                    _do_render()

                def _apply_zoom(new_scale, anchor_x=None, anchor_y=None):
                    new_scale = max(zstate["min_scale"], min(zstate["max_scale"], float(new_scale)))
                    old_scale = zstate["scale"]
                    if abs(new_scale - old_scale) / max(old_scale, 1e-6) < 0.005:
                        return
                    cw = canvas.winfo_width()
                    ch = canvas.winfo_height()
                    if anchor_x is None:
                        anchor_x = cw // 2
                    if anchor_y is None:
                        anchor_y = ch // 2
                    ratio = new_scale / old_scale
                    dx = zstate["img_x"] - anchor_x
                    dy = zstate["img_y"] - anchor_y
                    zstate["img_x"] = int(round(anchor_x + dx * ratio))
                    zstate["img_y"] = int(round(anchor_y + dy * ratio))
                    zstate["scale"] = new_scale
                    _schedule_render()

                def _on_mousewheel(event):
                    delta = getattr(event, "delta", 0)
                    if not delta:
                        num = getattr(event, "num", 0)
                        if num == 4:
                            delta = 120
                        elif num == 5:
                            delta = -120
                    if not delta:
                        return "break"
                    step = 1.2 if delta > 0 else (1.0 / 1.2)
                    _apply_zoom(zstate["scale"] * step, event.x, event.y)
                    return "break"

                def _on_press(event):
                    zstate["drag_origin"] = (event.x, event.y, zstate["img_x"], zstate["img_y"])

                def _on_motion(event):
                    origin = zstate.get("drag_origin")
                    if not origin:
                        return
                    x0, y0, ix, iy = origin
                    zstate["img_x"] = ix + (event.x - x0)
                    zstate["img_y"] = iy + (event.y - y0)
                    if zstate["image_id"] is not None:
                        canvas.coords(zstate["image_id"], zstate["img_x"], zstate["img_y"])

                def _on_release(_event):
                    zstate["drag_origin"] = None

                def _on_canvas_configure(_event):
                    # 第一次得到真实尺寸时按窗口适配，后续 resize 不再自动重设
                    if not zstate["fit_done"]:
                        zstate["fit_done"] = True
                        _fit_to_window()

                def _make_btn(parent, text, cmd):
                    if use_ctk and ctk is not None:
                        try:
                            return ctk.CTkButton(
                                parent, text=text, command=cmd,
                                fg_color="#1a2030", hover_color="#2b3750",
                                text_color=FG, corner_radius=8,
                                font=_ctkfont(11), height=30, width=76,
                            )
                        except Exception:
                            pass
                    return tk.Button(
                        parent, text=text, command=cmd,
                        bg="#1a2030", fg=FG,
                        activebackground="#2b3750", activeforeground=FG,
                        relief="flat", borderwidth=0,
                        font=(_FAMILY, 10), padx=12, pady=5, cursor="hand2",
                    )

                _make_btn(toolbar, "− 缩小", lambda: _apply_zoom(zstate["scale"] / 1.25)
                          ).pack(side="left", padx=(10, 3), pady=8)
                _make_btn(toolbar, "+ 放大", lambda: _apply_zoom(zstate["scale"] * 1.25)
                          ).pack(side="left", padx=3, pady=8)
                _make_btn(toolbar, "适合窗口", _fit_to_window).pack(side="left", padx=3, pady=8)
                _make_btn(toolbar, "1:1 原图", _reset_actual).pack(side="left", padx=3, pady=8)
                _make_btn(toolbar, "关闭", viewer.destroy).pack(side="left", padx=3, pady=8)

                canvas.bind("<MouseWheel>", _on_mousewheel)
                canvas.bind("<Button-4>", _on_mousewheel)
                canvas.bind("<Button-5>", _on_mousewheel)
                canvas.bind("<ButtonPress-1>", _on_press)
                canvas.bind("<B1-Motion>", _on_motion)
                canvas.bind("<ButtonRelease-1>", _on_release)
                canvas.bind("<Double-Button-1>", lambda _e: _fit_to_window())
                canvas.bind("<Configure>", _on_canvas_configure)
                viewer.bind("<Escape>", lambda _e: viewer.destroy())
                viewer.bind("<plus>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                viewer.bind("<equal>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                viewer.bind("<KP_Add>", lambda _e: _apply_zoom(zstate["scale"] * 1.25))
                viewer.bind("<minus>", lambda _e: _apply_zoom(zstate["scale"] / 1.25))
                viewer.bind("<KP_Subtract>", lambda _e: _apply_zoom(zstate["scale"] / 1.25))
                viewer.bind("<Key-0>", lambda _e: _fit_to_window())
                viewer.bind("<Key-1>", lambda _e: _reset_actual())

                _update_info()
                viewer.focus_force()
            except Exception:
                _log.warning("open image viewer failed (#%d)", n, exc_info=True)

        # 图文混排：按【图N】标记切分，文字与图片按原顺序插入；
        # 图片缺失/解码失败时保留标记占位（与老客户端降级显示一致）
        if has_imgs:
            pos = 0
            for m in _IMG_TOKEN_RE.finditer(content):
                pre = content[pos:m.start()]
                if pre:
                    txt.insert("end", pre)
                img_n = int(m.group(1))
                photo = _load_photo(img_n)
                if photo is not None:
                    # 记下图片落点，打 tag 绑定点击放大（嵌入图占一个字符位）
                    img_index = txt.index("end-1c")
                    txt.image_create("end", image=photo, padx=2, pady=6)
                    tag = f"msgimg-{img_n}-{img_index}"
                    txt.tag_add(tag, img_index)
                    txt.tag_bind(tag, "<Button-1>", lambda e, k=img_n: _open_image_viewer(k))
                    txt.tag_bind(tag, "<Enter>", lambda e: txt.configure(cursor="hand2"))
                    txt.tag_bind(tag, "<Leave>", lambda e: txt.configure(cursor="xterm"))
                else:
                    txt.insert("end", m.group(0))
                pos = m.end()
            tail = content[pos:]
            if tail:
                txt.insert("end", tail)
        else:
            txt.insert("1.0", content)

        # 只读：拦截编辑键；allow_copy 时放行选择 / Ctrl+C / Ctrl+A / 导航键
        def _readonly(event):
            ctrl = bool(event.state & 0x4)
            ks = (event.keysym or "").lower()
            if allow_copy and ctrl and ks in ("c", "a"):
                return
            if event.keysym in (
                "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
                "Shift_L", "Shift_R", "Control_L", "Control_R",
            ):
                return
            return "break"
        txt.bind("<Key>", _readonly)

        if allow_copy:
            # 右键菜单：复制 / 全选
            menu = tk.Menu(txt, tearoff=0, bg="#1e1f22", fg=FG,
                           activebackground=ACCENT, activeforeground="#ffffff",
                           relief="flat", bd=0)

            def _copy_selection():
                try:
                    sel = txt.get("sel.first", "sel.last")
                except Exception:
                    sel = ""
                if not sel:
                    sel = content
                _to_clipboard(sel)

            def _select_all():
                txt.tag_add("sel", "1.0", "end-1c")
                return "break"

            menu.add_command(label="复制", command=_copy_selection)
            menu.add_command(label="全选", command=_select_all)

            def _popup_menu(event):
                try:
                    menu.tk_popup(event.x_root, event.y_root)
                finally:
                    menu.grab_release()
            txt.bind("<Button-3>", _popup_menu)
            txt.bind("<Control-a>", lambda e: _select_all())
            txt.bind("<Control-A>", lambda e: _select_all())
        else:
            # 禁止复制：即时清除任何选区（拖选也无从复制）
            def _clear_sel(_e=None):
                try:
                    txt.tag_remove("sel", "1.0", "end")
                except Exception:
                    pass
            txt.bind("<<Selection>>", _clear_sel, add="+")

        # ── 窗口登记（教师远程关闭 + 打开数上报）──
        self._register_window(win, allow_close)

        def _on_destroy(event):
            if event.widget is win:
                self._unregister_window(win)
        win.bind("<Destroy>", _on_destroy, add="+")

        # ── 自适应尺寸与居中 ──
        # 尺寸按屏幕比例计算并夹在 [min, max] 之间：小屏不出屏、大屏不过小。
        # DPI 注意：winfo_screenwidth / winfo_width 返回**物理**像素；CTkToplevel
        # 的 geometry("WxH") 会把 WxH 再按 window_scaling 缩放，而 "+X+Y" 不缩放。
        # 故尺寸用**逻辑**像素喂 geometry，居中坐标用**物理**像素计算。
        if is_code:
            min_w, min_h, max_w, max_h = 520, 360, 1100, 820
            w_ratio, h_ratio = 0.46, 0.62
        elif has_imgs:
            # 图文混排：给图片留出宽度与高度
            min_w, min_h, max_w, max_h = 520, 380, 900, 780
            w_ratio, h_ratio = 0.42, 0.58
        else:
            min_w, min_h, max_w, max_h = 420, 300, 820, 680
            w_ratio, h_ratio = 0.36, 0.50
        try:
            win.update_idletasks()
            try:
                wscale = float(win._get_window_scaling())  # CTk：物理/逻辑
            except Exception:
                wscale = 1.0
            if wscale <= 0:
                wscale = 1.0

            sw = int(win.winfo_screenwidth() or 0)   # 物理
            sh = int(win.winfo_screenheight() or 0)  # 物理
            logical_sw = sw / wscale if sw else 0.0
            logical_sh = sh / wscale if sh else 0.0

            def _clamp(v, lo, hi):
                return max(int(lo), min(int(v), int(hi)))

            if logical_sw > 0 and logical_sh > 0:
                # 取屏幕比例，再夹到 [min, 屏幕 92%] 之间（留边不贴屏）
                w = _clamp(logical_sw * w_ratio, min_w, min(max_w, logical_sw * 0.92))
                h = _clamp(logical_sh * h_ratio, min_h, min(max_h, logical_sh * 0.92))
            else:
                w, h = (720, 520) if is_code else (560, 420)

            win.geometry(f"{int(w)}x{int(h)}")        # 逻辑像素
            try:
                win.minsize(int(min_w), int(min_h))   # 允许缩放但保持可用
            except Exception:
                pass

            win.update_idletasks()
            # 居中：物理尺寸算物理坐标
            phys_w = int(win.winfo_width() or int(w * wscale))
            phys_h = int(win.winfo_height() or int(h * wscale))
            if sw > 0 and sh > 0:
                x = max(0, (sw - phys_w) // 2)
                y = max(0, (sh - phys_h) // 3)
                win.geometry(f"+{x}+{y}")
        except Exception:
            pass

        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass
