"""通用右下角 toast 弹窗:独立线程 + 独立 Tk 根,N 秒后自动淡出销毁。

best-effort:tkinter 不可用或任何步骤失败只记 DEBUG 日志,绝不抛错影响上层。
积分 toast (points_toast) 与屏幕共享提示共用此实现。
"""
from __future__ import annotations

from .branding import brand_window_title

import logging
import sys
import threading
from typing import Callable, Optional, Tuple

from .ui_theme import animate, fade_out
from .ui_utils import (
    apply_window_icon,
    create_rounded_surface,
    load_ready_customtkinter,
)

_logger = logging.getLogger(__name__)

_MARGIN = 24


def _ensure_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def _get_work_area(root, scale: float) -> Tuple[int, int, int, int]:
    """返回主屏工作区 (x, y, w, h)，已排除任务栏；非 Windows 或失败时回退到屏宽/屏高。"""
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes as wt
            rect = wt.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0
            ):
                x, y = rect.left, rect.top
                w = max(0, rect.right - rect.left)
                h = max(0, rect.bottom - rect.top)
                if w > 0 and h > 0:
                    return (x, y, w, h)
        except Exception:
            pass
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    return (0, 0, sw, max(100, sh - int(round(40 * scale))))


def show_toast(
    title: str,
    body: str = "",
    *,
    accent: str = "",
    bg: str = "#1a2234",
    duration_sec: float = 4.0,
    icon: str = "app",
    width: int = 300,
    button_text: str = "",
    on_click: Optional[Callable[[], None]] = None,
) -> None:
    """显示一条右下角 toast。非阻塞,立即返回,失败静默。"""
    if not accent:
        from .ui_theme import get_system_accent
        accent = get_system_accent()[0]
    try:
        t = threading.Thread(
            target=_show_blocking,
            args=(str(title), str(body or ""), str(accent), str(bg),
                  float(duration_sec), str(icon or "app"), int(width),
                  str(button_text or ""), on_click),
            name="toast",
            daemon=True,
        )
        t.start()
    except Exception as exc:
        _logger.debug("toast spawn failed: %s", exc)


def _show_blocking(title, body, accent, bg, duration_sec, icon, width, button_text, on_click):
    try:
        import tkinter as tk
    except Exception as exc:
        _logger.debug("tkinter unavailable, skip toast: %s", exc)
        return

    _ensure_dpi_aware()

    # None if customtkinter is absent OR only partially initialized (see
    # load_ready_customtkinter); either way fall back to the plain-tk toast so a
    # partial import can't crash the toast thread.
    ctk = load_ready_customtkinter()
    if ctk is not None:
        _USE_CTK = True
        try:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("dark-blue")
        except Exception:
            pass
    else:
        _USE_CTK = False

    try:
        root = tk.Tk()
        root.withdraw()
        apply_window_icon(root, icon)
        root.title(brand_window_title(title))
        root.attributes("-topmost", True)
        try:
            root.overrideredirect(True)
        except Exception:
            pass

        text_fg = "#e7ecf6"

        surface = create_rounded_surface(
            root,
            bg=bg,
            border_color=accent,
            border_width=2,
            corner_radius=14,
        )
        frame = surface.content
        scale = surface.scale
        inset_logical = int(round(surface.inset / scale))
        has_button = bool(button_text and on_click is not None)

        if _USE_CTK:
            pad_x = max(4, 16 - inset_logical)
            pad_top = max(2, 12 - inset_logical)
            pad_bot = max(4, 12 - inset_logical)
            ctk.CTkLabel(
                frame, text=title,
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=18, weight="bold"),
                text_color=accent, fg_color="transparent",
            ).pack(
                anchor="w",
                padx=pad_x,
                pady=(pad_top, 0 if (body or has_button) else pad_bot),
            )
        else:
            pad_x_px = max(4, int(round(14 * scale)) - surface.inset)
            pad_top_px = max(2, int(round(10 * scale)) - surface.inset)
            pad_bot_px = max(4, int(round(10 * scale)) - surface.inset)
            tk.Label(
                frame, text=title, font=("Microsoft YaHei UI", 16, "bold"),
                fg=accent, bg=bg,
            ).pack(
                anchor="w",
                padx=pad_x_px,
                pady=(pad_top_px, 0 if (body or has_button) else pad_bot_px),
            )

        if body:
            if _USE_CTK:
                ctk.CTkLabel(
                    frame, text=body,
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    text_color=text_fg, fg_color="transparent",
                    wraplength=max(120, width - 32), justify="left", anchor="w",
                ).pack(
                    anchor="w",
                    padx=pad_x,
                    pady=(2, 0 if has_button else pad_bot),
                    fill="x",
                )
            else:
                tk.Label(
                    frame, text=body, font=("Microsoft YaHei UI", 11),
                    fg=text_fg, bg=bg,
                    wraplength=max(120, int(round((width - 28) * scale))),
                    justify="left",
                ).pack(
                    anchor="w",
                    padx=pad_x_px,
                    pady=(max(2, int(round(2 * scale))), 0 if has_button else pad_bot_px),
                )

        if has_button:
            def _wrap():
                try:
                    on_click()
                except Exception as exc:
                    _logger.debug("toast on_click failed: %s", exc)
                try:
                    btn.configure(text="✓ 已打开", state="disabled")
                except Exception:
                    pass

            if _USE_CTK:
                btn = ctk.CTkButton(
                    frame, text=button_text,
                    font=ctk.CTkFont(family="Microsoft YaHei UI", size=11),
                    fg_color=accent, hover_color=accent, text_color="white",
                    corner_radius=8, height=28, width=120, command=_wrap,
                )
                btn.pack(anchor="w", padx=pad_x, pady=(6, pad_bot))
            else:
                btn = tk.Button(
                    frame, text=button_text, font=("Microsoft YaHei UI", 10),
                    fg="white", bg=accent, activebackground=accent,
                    activeforeground="white", relief="flat", bd=0,
                    padx=10, pady=3, cursor="hand2", command=_wrap,
                )
                btn.pack(
                    anchor="w",
                    padx=pad_x_px,
                    pady=(max(4, int(round(4 * scale))), pad_bot_px),
                )

        root.update_idletasks()
        min_w = int(round(width * scale))
        min_h = int(round(70 * scale))
        margin = int(round(_MARGIN * scale))
        slide_px = int(round(24 * scale))
        final_xy = None
        phys_w = max(min_w, root.winfo_reqwidth())
        phys_h = max(min_h, root.winfo_reqheight())
        try:
            wa_x, wa_y, wa_w, wa_h = _get_work_area(root, scale)
            phys_w = max(min_w, min(phys_w, max(min_w, wa_w - 2 * margin)))
            x = max(wa_x, wa_x + wa_w - phys_w - margin)
            y = max(wa_y, wa_y + wa_h - phys_h - margin)
            final_xy = (x, y)
        except Exception as exc:
            _logger.debug("toast geometry failed: %s", exc)

        surface.render(phys_w, phys_h)

        if final_xy is not None:
            fx, fy = final_xy

            def _enter(p: float) -> None:
                root.attributes("-alpha", p)
                root.geometry(f"+{fx}+{round(fy + slide_px * (1 - p))}")

            try:
                root.geometry(f"{phys_w}x{phys_h}+{fx}+{fy + slide_px}")
                root.attributes("-alpha", 0.0)
                root.deiconify()
                animate(root, 200, _enter)
            except Exception as exc:
                _logger.debug("toast enter animation failed: %s", exc)
                try:
                    root.geometry(f"{phys_w}x{phys_h}+{fx}+{fy}")
                    root.attributes("-alpha", 1.0)
                    root.deiconify()
                except Exception:
                    pass
        else:
            root.deiconify()

        root.after(int(max(500, duration_sec * 1000)), lambda: fade_out(root, 150, root.destroy))
        try:
            root.mainloop()
        except Exception as exc:
            _logger.debug("toast mainloop exit: %s", exc)
    except Exception as exc:
        _logger.debug("toast display failed: %s", exc)
