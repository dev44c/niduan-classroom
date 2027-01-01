"""WinUI3 观感助手:系统强调色跟随 + 轻量动画 + 深色窗口边框。

公开 API:

- ``get_system_accent()`` — 读 Windows 强调色,返回 ``(accent, hover)`` 两个 hex。
  SYSTEM 服务运行时 HKCU 是 SYSTEM 自身 hive,必须枚举 ``HKU\\<S-1-5-21-...>``
  命中真实交互用户(与系统主题 / input_lock 同款处理);
  读不到再回退 DWM 着色色,最终兜底品牌色 ``#5865f2``。永不抛错。
- ``watch_accent(win, callback)`` — 在 ``win`` 自己的 Tk 线程里用 ``after`` 轮询
  强调色变化,变了回调 ``callback(accent, hover)``。窗口销毁自动停止。
  (CTk 自带的主题轮询已被 ``ui_utils.disable_ctk_background_loops`` 关停——它是
  跨线程的进程级循环会拖死客户端;本实现 per-window per-thread,无此问题。)
- ``animate(win, duration_ms, on_frame)`` — 通用 60fps 缓动驱动器。
- ``fade_in / fade_out / slide_to`` — 淡入、淡出、位移三个常用动画。
  ``slide_to`` 只写 ``+x+y`` 位置,不碰 ``WxH``,天然规避 CTk 的 DPI 二次缩放陷阱。
- ``apply_dark_titlebar(win)`` — DWM 深色标题栏(+ 可选标题/边框配色、Mica)。
  由 ``ui_utils.apply_window_icon`` 统一调用,所有带标题栏的窗口免费获得。

颜色数学函数(hex_to_rgb / mix_color / accent_from_dword 等)是纯函数,
单测见 ``tests/test_ui_theme.py``。
"""
from __future__ import annotations

import logging
import sys
import time
from typing import Any, Callable, Optional

_logger = logging.getLogger(__name__)

DEFAULT_ACCENT = "#5865f2"

_ACCENT_REG_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Accent"
_ACCENT_REG_VALUE = "AccentColorMenu"

_FRAME_MS = 16  # ~60fps


# ── 颜色数学(纯函数)──────────────────────────────────────────────


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """``"#rrggbb"`` → ``(r, g, b)``。容错:缺 ``#`` 也接受。"""
    s = str(color).strip().lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    clamp = lambda v: max(0, min(255, int(v)))
    return f"#{clamp(r):02x}{clamp(g):02x}{clamp(b):02x}"


def mix_color(c1: str, c2: str, t: float) -> str:
    """两色线性插值,``t=0`` 取 c1,``t=1`` 取 c2。用于 hover 过渡 / 颜色动画。"""
    t = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    return rgb_to_hex(r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t)


def darken(color: str, f: float) -> str:
    return mix_color(color, "#000000", f)


def lighten(color: str, f: float) -> str:
    return mix_color(color, "#ffffff", f)


def _luminance(color: str) -> float:
    r, g, b = hex_to_rgb(color)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def accent_from_dword(value: int) -> str:
    """注册表 ``AccentColorMenu`` 的 REG_DWORD(ABGR 布局)→ ``#rrggbb``。"""
    v = int(value) & 0xFFFFFFFF
    return rgb_to_hex(v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF)


def derive_hover(accent: str) -> str:
    """从强调色推 hover 色:常规加深 18%;本身过暗时改提亮,保证 hover 可辨。"""
    if _luminance(accent) < 0.15:
        return lighten(accent, 0.15)
    return darken(accent, 0.18)


def _sanitize_accent(accent: str) -> str:
    """深色背景上近黑/近白的强调色不可辨,拉回可见区间。"""
    lum = _luminance(accent)
    if lum < 0.05:
        return lighten(accent, 0.3)
    if lum > 0.92:
        return darken(accent, 0.25)
    return accent


# ── 系统强调色 ────────────────────────────────────────────────────


def _real_user_reg_roots() -> list[tuple[Any, str]]:
    """返回 ``(hive, subkey前缀)`` 列表:真实交互用户的 HKU hive,兜底 HKCU。

    SYSTEM 服务运行时 HKCU 指向 S-1-5-18 的空 hive,强调色读不到——
    需枚举 HKU\\<S-1-5-21-...> 命中当前登录的交互用户。
    """
    import winreg

    targets: list[tuple[Any, str]] = []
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
                if not sid.startswith("S-1-5-21-") or sid.endswith("_Classes"):
                    continue
                targets.append((winreg.HKEY_USERS, sid + "\\"))
    except OSError as exc:
        _logger.debug("HKU enum failed: %s", exc)
    # 用户态运行 / 无人登录时兜底 HKCU
    targets.append((winreg.HKEY_CURRENT_USER, ""))
    return targets


def _read_accent_from_registry() -> Optional[str]:
    import winreg

    for hive, prefix in _real_user_reg_roots():
        try:
            with winreg.OpenKey(hive, prefix + _ACCENT_REG_PATH) as key:
                value, vtype = winreg.QueryValueEx(key, _ACCENT_REG_VALUE)
                if vtype == winreg.REG_DWORD:
                    return accent_from_dword(value)
        except OSError:
            continue  # 该 hive 没有这个键 —— 正常,试下一个
    return None


def _read_accent_from_dwm() -> Optional[str]:
    """DWM 着色色兜底(ARGB)。反映当前会话,SYSTEM 同桌面会话下通常也有效。"""
    try:
        import ctypes

        color = ctypes.c_uint()
        opaque = ctypes.c_int()
        if ctypes.windll.dwmapi.DwmGetColorizationColor(
            ctypes.byref(color), ctypes.byref(opaque),
        ) == 0:
            v = color.value
            return rgb_to_hex((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)
    except Exception as exc:
        _logger.debug("DwmGetColorizationColor failed: %s", exc)
    return None


_accent_cache: tuple[float, tuple[str, str]] | None = None
_ACCENT_CACHE_TTL_SEC = 2.5


def get_system_accent() -> tuple[str, str]:
    """读系统强调色,返回 ``(accent, hover)``。永不抛错,失败回退品牌色。

    带 2.5s 进程级缓存:多个窗口同时创建/多个 watcher 轮询时不重复枚举 HKU。
    """
    global _accent_cache
    now = time.monotonic()
    if _accent_cache is not None and now - _accent_cache[0] < _ACCENT_CACHE_TTL_SEC:
        return _accent_cache[1]

    from . import branding
    if branding.has_cached_branding():
        accent = branding.accent_color()
        pair = (accent, derive_hover(accent))
        _accent_cache = (now, pair)
        return pair

    accent: Optional[str] = None
    if sys.platform == "win32":
        try:
            accent = _read_accent_from_registry()
        except Exception as exc:
            _logger.debug("accent registry read failed: %s", exc)
        if accent is None:
            accent = _read_accent_from_dwm()
    if accent is None:
        accent = DEFAULT_ACCENT
    accent = _sanitize_accent(accent)
    pair = (accent, derive_hover(accent))
    _accent_cache = (now, pair)
    return pair


def watch_accent(
    win: Any,
    callback: Callable[[str, str], None],
    interval_ms: int = 3000,
) -> None:
    """在 ``win`` 自己的 Tk 线程里轮询强调色,变化时回调 ``callback(accent, hover)``。

    必须从拥有 ``win`` 的线程调用(和所有 tkinter 操作一样)。窗口销毁后
    ``after`` 调度失败,轮询自然停止。常驻窗口(工具栏/聊天)用它做实时跟随;
    短命弹窗创建时取一次 ``get_system_accent()`` 即可,不必挂 watcher。
    """
    last = {"pair": get_system_accent()}

    def _tick() -> None:
        try:
            if not win.winfo_exists():
                return
        except Exception:
            return  # 窗口已销毁(TclError)—— 正常退出,无需记录
        try:
            pair = get_system_accent()
            if pair != last["pair"]:
                last["pair"] = pair
                _logger.info("system accent changed -> %s", pair[0])
                try:
                    callback(*pair)
                except Exception as exc:
                    _logger.error("accent change callback failed: %s", exc)
        except Exception as exc:
            _logger.debug("accent poll failed: %s", exc)
        try:
            win.after(int(interval_ms), _tick)
        except Exception:
            return  # mainloop 已退出

    try:
        win.after(int(interval_ms), _tick)
    except Exception as exc:
        _logger.debug("watch_accent schedule failed: %s", exc)


# ── 动画 ─────────────────────────────────────────────────────────


def ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def animate(
    win: Any,
    duration_ms: int,
    on_frame: Callable[[float], Any],
    on_done: Optional[Callable[[], Any]] = None,
    easing: Callable[[float], float] = ease_out_cubic,
) -> None:
    """通用动画驱动:以 ~60fps 调 ``on_frame(progress)``,progress 已过缓动。

    必须从拥有 ``win`` 的线程调用。窗口中途销毁时 ``on_frame`` 抛 TclError,
    动画终止但 **仍会执行 ``on_done``**(它通常是 destroy 之类的收尾,不能丢)。
    """
    duration_ms = max(1, int(duration_ms))
    state = {"elapsed": 0}

    def _finish() -> None:
        if on_done is None:
            return
        try:
            on_done()
        except Exception as exc:
            _logger.debug("animate on_done failed: %s", exc)

    def _step() -> None:
        state["elapsed"] += _FRAME_MS
        t = min(1.0, state["elapsed"] / duration_ms)
        try:
            on_frame(easing(t))
        except Exception as exc:
            _logger.debug("animate frame aborted: %s", exc)
            _finish()
            return
        if t >= 1.0:
            _finish()
            return
        try:
            win.after(_FRAME_MS, _step)
        except Exception as exc:
            _logger.debug("animate reschedule failed: %s", exc)
            _finish()

    try:
        on_frame(easing(0.0))
        win.after(_FRAME_MS, _step)
    except Exception as exc:
        _logger.debug("animate start failed: %s", exc)
        _finish()


def fade_in(win: Any, duration_ms: int = 160, to_alpha: float = 1.0) -> None:
    """从全透明淡入到 ``to_alpha``。需在窗口 deiconify 前后均可调用。"""
    try:
        win.attributes("-alpha", 0.0)
    except Exception as exc:
        _logger.debug("fade_in alpha unsupported: %s", exc)
        return
    animate(win, duration_ms, lambda p: win.attributes("-alpha", to_alpha * p))


def fade_out(
    win: Any,
    duration_ms: int = 140,
    on_done: Optional[Callable[[], Any]] = None,
) -> None:
    """淡出到全透明后执行 ``on_done``(通常是 ``win.destroy``)。

    alpha 不可用时直接执行 ``on_done``——收尾动作绝不能因动画失败而丢失。
    """
    try:
        start = float(win.attributes("-alpha"))
    except Exception as exc:
        _logger.debug("fade_out alpha unsupported: %s", exc)
        if on_done is not None:
            try:
                on_done()
            except Exception as exc2:
                _logger.debug("fade_out on_done failed: %s", exc2)
        return
    animate(
        win, duration_ms,
        lambda p: win.attributes("-alpha", start * (1.0 - p)),
        on_done=on_done,
    )


def slide_to(
    win: Any,
    x: int,
    y: int,
    duration_ms: int = 160,
    on_done: Optional[Callable[[], Any]] = None,
) -> None:
    """把窗口平滑移动到 ``(x, y)``(物理像素)。

    只写 ``geometry("+x+y")`` 位置部分——位置不经 CTk 缩放,无 DPI 二次缩放问题。
    """
    try:
        sx, sy = win.winfo_x(), win.winfo_y()
    except Exception as exc:
        _logger.debug("slide_to read pos failed: %s", exc)
        return
    dx, dy = int(x) - sx, int(y) - sy
    if dx == 0 and dy == 0:
        if on_done is not None:
            try:
                on_done()
            except Exception as exc:
                _logger.debug("slide_to on_done failed: %s", exc)
        return
    animate(
        win, duration_ms,
        lambda p: win.geometry(f"+{round(sx + dx * p)}+{round(sy + dy * p)}"),
        on_done=on_done,
    )


# ── 深色窗口边框(DWM)──────────────────────────────────────────


def apply_dark_titlebar(
    win: Any,
    *,
    caption_color: Optional[str] = None,
    border_color: Optional[str] = None,
    mica: bool = False,
) -> None:
    """给窗口套 DWM 深色标题栏,可选标题/边框精确配色与 Mica 背景。

    - 深色标题栏:``DWMWA_USE_IMMERSIVE_DARK_MODE``(attr 20,旧 build 19)。
    - ``caption_color`` / ``border_color``:attr 35 / 34(Win11+),传窗口 BG
      色可让标题栏与内容完全融合。
    - ``mica=True``:attr 38 = Mica(Win11 22H2+)。客户区是不透明 Tk 画面,
      实际只影响标题栏质感,默认关。

    全程 best-effort:非 Windows / 旧系统 / 无边框窗口都静默跳过。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        # Before the first map, winfo_id is only the Tk content HWND: the
        # decorated wrapper does not exist yet. Never pump the event queue here
        # to create it -- callers may still be building this (or another) UI.
        if not hwnd:
            def _on_map(event):
                if event.widget is not win:
                    return
                win.unbind("<Map>", binding)
                apply_dark_titlebar(
                    win, caption_color=caption_color,
                    border_color=border_color, mica=mica,
                )

            binding = win.bind("<Map>", _on_map, add="+")
            return
        dwm = ctypes.windll.dwmapi

        def _set(attr: int, value: int) -> int:
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(v), ctypes.sizeof(v),
            )

        if _set(20, 1) != 0:  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+)
            _set(19, 1)  # 20H1 前的未公开属性号
        if caption_color:
            r, g, b = hex_to_rgb(caption_color)
            _set(35, (b << 16) | (g << 8) | r)  # DWMWA_CAPTION_COLOR, COLORREF
        if border_color:
            r, g, b = hex_to_rgb(border_color)
            _set(34, (b << 16) | (g << 8) | r)  # DWMWA_BORDER_COLOR
        if mica:
            _set(38, 2)  # DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_MAINWINDOW
    except Exception as exc:
        _logger.debug("apply_dark_titlebar failed: %s", exc)


__all__ = [
    "DEFAULT_ACCENT",
    "accent_from_dword",
    "animate",
    "apply_dark_titlebar",
    "darken",
    "derive_hover",
    "ease_out_cubic",
    "fade_in",
    "fade_out",
    "get_system_accent",
    "hex_to_rgb",
    "lighten",
    "mix_color",
    "rgb_to_hex",
    "slide_to",
    "watch_accent",
]
