"""学生端系统托盘图标(纯 Win32 ctypes,无第三方依赖)。

托盘菜单:
  - ● 屏幕录像审计中(仅录制中且服务端允许提示时出现,不可点击;同时托盘图标叠加红点)
  - 显示/隐藏学生工具栏(服务端隐藏/授课模式压制时禁用)
  - 关于(发行信息)

设计要点:
  - 自己的线程 + 隐藏的顶层窗口(不是 HWND_MESSAGE:消息窗口收不到 TaskbarCreated 广播)。
  - 客户端可能以 SYSTEM 身份运行在用户桌面,Explorer 是中等完整性:必须
    ChangeWindowMessageFilterEx 放行托盘回调消息与 TaskbarCreated,否则点击被 UIPI 丢弃。
  - 模块顶层不得 import tkinter / customtkinter / PIL / numpy(懒加载)。
"""
from __future__ import annotations

import ctypes
import io
import logging
import os
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

_logger = logging.getLogger("client.system_tray")

ID_RECORDING_STATUS = 1001
ID_TOGGLE_TOOLBAR = 1002
ID_ABOUT = 1003

DEFAULT_TIP = "拟端电子教室（学生端）"


@dataclass(frozen=True)
class ToolbarTrayState:
    available: bool = False
    server_allowed: bool = True
    teaching_suppressed: bool = False
    visible: bool = False

    @property
    def can_toggle(self) -> bool:
        return bool(self.available and self.server_allowed and not self.teaching_suppressed)


@dataclass(frozen=True)
class TrayMenuItem:
    item_id: int
    label: str
    enabled: bool = True
    checked: bool = False
    separator: bool = False


# ── 纯逻辑(可单测) ───────────────────────────────────────────────


def build_tray_menu_items(toolbar_state: ToolbarTrayState,
                          recording_indicator: bool) -> list:
    items: list = []
    if recording_indicator:
        items.append(TrayMenuItem(ID_RECORDING_STATUS, "● 屏幕录像审计中", enabled=False))
        items.append(TrayMenuItem(0, "", separator=True))
    if toolbar_state.can_toggle:
        label = "隐藏学生工具栏" if toolbar_state.visible else "显示学生工具栏"
        items.append(TrayMenuItem(ID_TOGGLE_TOOLBAR, label, enabled=True))
    else:
        if not toolbar_state.available:
            label = "显示学生工具栏（未启用）"
        elif not toolbar_state.server_allowed:
            label = "显示学生工具栏（服务端已关闭）"
        else:
            label = "显示学生工具栏（授课模式）"
        items.append(TrayMenuItem(ID_TOGGLE_TOOLBAR, label, enabled=False))
    items.append(TrayMenuItem(0, "", separator=True))
    items.append(TrayMenuItem(ID_ABOUT, "关于", enabled=True))
    return items


def build_tray_tooltip(recording_indicator: bool, product_name: str = "") -> str:
    base = (product_name or "").strip() or DEFAULT_TIP
    tip = f"{base} - 屏幕录像审计中" if recording_indicator else base
    return tip[:127]


def render_recording_badge_image(base_img, size: int):
    """在图标右下角叠加红色录制点,返回 size x size 的 RGBA Pillow 图。"""
    from PIL import Image, ImageDraw
    size = max(8, int(size))
    work = max(32, size * 2)
    src = base_img.convert("RGBA")
    src.thumbnail((work, work), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (work, work), (0, 0, 0, 0))
    canvas.alpha_composite(src, ((work - src.width) // 2, (work - src.height) // 2))
    draw = ImageDraw.Draw(canvas)
    margin = max(1, work // 32)
    diameter = int(work * 0.56)
    x1 = work - margin
    y1 = work - margin
    x0 = x1 - diameter
    y0 = y1 - diameter
    draw.ellipse((x0, y0, x1, y1), fill=(255, 255, 255, 245))
    ring = max(2, work // 16)
    draw.ellipse((x0 + ring, y0 + ring, x1 - ring, y1 - ring), fill=(239, 68, 68, 255))
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


# ── Win32 ────────────────────────────────────────────────────────

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAY_CALLBACK = WM_APP + 1
WM_TRAY_REFRESH = WM_APP + 2
WM_TRAY_QUIT = WM_APP + 3

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4

MF_STRING = 0x0
MF_GRAYED = 0x1
MF_DISABLED = 0x2
MF_CHECKED = 0x8
MF_SEPARATOR = 0x800
TPM_RIGHTBUTTON = 0x2
TPM_RETURNCMD = 0x100
TPM_NONOTIFY = 0x80
MSGFLT_ALLOW = 1
WS_EX_TOOLWINDOW = 0x80
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10
SM_CXSMICON, SM_CYSMICON = 49, 50
IDI_APPLICATION = 32512
TIMER_RETRY_ADD = 1
TRAY_UID = 1

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


_api = None


def _get_api():
    """私有 WinDLL 实例,不污染全局 ctypes.windll 的 argtypes。"""
    global _api
    if _api is not None:
        return _api
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    H, U, W, L = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM

    user32.DefWindowProcW.argtypes = [H, U, W, L]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        H, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
    user32.CreateWindowExW.restype = H
    user32.DestroyWindow.argtypes = [H]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.PostMessageW.argtypes = [H, U, W, L]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), H, U, U]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = U
    user32.ChangeWindowMessageFilterEx.argtypes = [H, U, wintypes.DWORD, ctypes.c_void_p]
    user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, U, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, U, ctypes.c_int, ctypes.c_int,
                                        H, ctypes.c_void_p]
    user32.TrackPopupMenuEx.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [H]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [H, ctypes.c_size_t, U, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [H, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, U,
                                  ctypes.c_int, ctypes.c_int, U]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.CreateIconFromResourceEx.argtypes = [
        ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, U]
    user32.CreateIconFromResourceEx.restype = wintypes.HICON
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    _api = (user32, shell32, kernel32)
    return _api


def _enable_dark_menus() -> None:
    """best-effort:让弹出菜单跟随系统深色(uxtheme 未公开序号 135/136)。"""
    try:
        ux = ctypes.WinDLL("uxtheme")
        set_mode = ux[135]
        set_mode.argtypes = [ctypes.c_int]
        set_mode.restype = ctypes.c_int
        set_mode(2)  # ForceDark
        flush = ux[136]
        flush.argtypes = []
        flush.restype = None
        flush()
    except Exception:
        pass


def _png_bytes_to_hicon(png_bytes: bytes, cx: int, cy: int) -> int:
    user32, _, _ = _get_api()
    return int(user32.CreateIconFromResourceEx(
        png_bytes, len(png_bytes), True, 0x00030000, int(cx), int(cy), 0) or 0)


def _default_product_name() -> str:
    try:
        from .branding import get_branding
        return str(get_branding().get("product_name", "") or "")
    except Exception:
        return ""


def _default_icon_paths():
    try:
        from .ui_utils import _icon_path
        return _icon_path("app", "ico"), _icon_path("app", "png")
    except Exception:
        return None, None


def _mtime(path) -> float:
    try:
        return os.path.getmtime(str(path)) if path else 0.0
    except OSError:
        return 0.0


class SystemTrayController:
    """托盘图标控制器。所有公共方法线程安全。"""

    def __init__(self, *,
                 get_toolbar_state: Optional[Callable[[], dict]] = None,
                 on_toggle_toolbar: Optional[Callable[[], object]] = None,
                 on_open_about: Optional[Callable[[], object]] = None,
                 get_product_name: Optional[Callable[[], str]] = None,
                 get_icon_paths: Optional[Callable[[], tuple]] = None):
        self._get_toolbar_state = get_toolbar_state
        self._on_toggle_toolbar = on_toggle_toolbar
        self._on_open_about = on_open_about
        self._get_product_name = get_product_name or _default_product_name
        self._get_icon_paths = get_icon_paths or _default_icon_paths

        self._lock = threading.Lock()
        self._recording_indicator = False
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._hwnd = None
        self._wndproc = None
        self._class_name = f"ClassroomControlSystemTray_{id(self)}"
        self._hinstance = None
        self._wm_taskbar_created = 0
        self._icon_added = False
        self._menu_open = False
        self._retry_armed = False
        self._icons: dict = {}
        self._icon_key = None
        self._running = False

    # ── 公共 API ──

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._ready.clear()
            self._thread = threading.Thread(target=self._win32_loop,
                                            name="system-tray", daemon=True)
            self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._running

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            hwnd = self._hwnd
        if thread is None:
            return
        if hwnd:
            try:
                _get_api()[0].PostMessageW(hwnd, WM_TRAY_QUIT, 0, 0)
            except Exception:
                pass
        thread.join(timeout=2.0)

    def set_recording_indicator(self, active: bool) -> None:
        with self._lock:
            changed = self._recording_indicator != bool(active)
            self._recording_indicator = bool(active)
        if changed:
            self._post(WM_TRAY_REFRESH)

    def refresh(self) -> None:
        self._post(WM_TRAY_REFRESH)

    def get_status(self) -> dict:
        with self._lock:
            return {"running": self._running,
                    "recording_indicator": self._recording_indicator,
                    "icon_added": self._icon_added}

    # ── 内部 ──

    def _post(self, msg: int) -> None:
        hwnd = self._hwnd
        if not hwnd or sys.platform != "win32":
            return
        try:
            _get_api()[0].PostMessageW(hwnd, msg, 0, 0)
        except Exception:
            _logger.debug("tray post failed", exc_info=True)

    def _read_toolbar_state(self) -> ToolbarTrayState:
        raw = {}
        try:
            if self._get_toolbar_state is not None:
                raw = self._get_toolbar_state() or {}
        except Exception:
            _logger.debug("get toolbar state failed", exc_info=True)
        return ToolbarTrayState(
            available=bool(raw.get("available", False)),
            server_allowed=bool(raw.get("server_allowed", True)),
            teaching_suppressed=bool(raw.get("teaching_suppressed", False)),
            visible=bool(raw.get("visible", False)),
        )

    def _small_icon_size(self):
        user32 = _get_api()[0]
        return (user32.GetSystemMetrics(SM_CXSMICON) or 16,
                user32.GetSystemMetrics(SM_CYSMICON) or 16)

    def _compute_icon_key(self):
        ico, png = self._get_icon_paths()
        return (str(ico or ""), _mtime(ico), str(png or ""), _mtime(png),
                self._small_icon_size())

    def _load_icons(self) -> dict:
        """返回 {"normal": (h, owned), "rec": (h, owned)};h 可能为 0。"""
        user32 = _get_api()[0]
        cx, cy = self._small_icon_size()
        ico, png = self._get_icon_paths()
        normal, normal_owned = 0, True
        if ico:
            normal = int(user32.LoadImageW(None, str(ico), IMAGE_ICON, cx, cy,
                                           LR_LOADFROMFILE) or 0)
        pil_img = None
        try:
            from PIL import Image
            src = png or ico
            if src:
                pil_img = Image.open(str(src))
                pil_img.load()
        except Exception:
            pil_img = None
            _logger.debug("tray: open icon with PIL failed", exc_info=True)
        if not normal and pil_img is not None:
            try:
                buf = io.BytesIO()
                from PIL import Image  # noqa: F401
                pil_img.convert("RGBA").resize((max(cx, cy), max(cx, cy))).save(buf, format="PNG")
                normal = _png_bytes_to_hicon(buf.getvalue(), cx, cy)
            except Exception:
                normal = 0
        if not normal:
            normal = int(user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION)) or 0)
            normal_owned = False
        rec, rec_owned = 0, True
        if pil_img is not None:
            try:
                badge = render_recording_badge_image(pil_img, max(cx, cy))
                buf = io.BytesIO()
                badge.save(buf, format="PNG")
                rec = _png_bytes_to_hicon(buf.getvalue(), cx, cy)
            except Exception:
                rec = 0
                _logger.debug("tray: render recording badge failed", exc_info=True)
        if not rec:
            broadcast = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "assets", "icons", "broadcast.ico")
            if os.path.isfile(broadcast):
                rec = int(user32.LoadImageW(None, broadcast, IMAGE_ICON, cx, cy,
                                            LR_LOADFROMFILE) or 0)
        if not rec:
            rec, rec_owned = normal, False
        return {"normal": (normal, normal_owned), "rec": (rec, rec_owned)}

    @staticmethod
    def _destroy_icons(icons: dict) -> None:
        if not icons:
            return
        user32 = _get_api()[0]
        for h, owned in icons.values():
            if h and owned:
                try:
                    user32.DestroyIcon(h)
                except Exception:
                    pass

    def _build_nid(self, hicon: int, tip: str) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = TRAY_UID
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = hicon
        nid.szTip = tip
        return nid

    def _apply_tray_icon(self, add: bool = False) -> bool:
        """把当前状态写到托盘。成功返回 True。"""
        shell32 = _get_api()[1]
        with self._lock:
            recording = self._recording_indicator
        which = "rec" if recording else "normal"
        hicon = self._icons.get(which, (0, False))[0]
        try:
            product = str(self._get_product_name() or "")
        except Exception:
            product = ""
        nid = self._build_nid(hicon, build_tray_tooltip(recording, product))
        if add or not self._icon_added:
            ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
            if not ok:
                # 图标可能已存在(重复 ADD),退回 MODIFY
                ok = bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
        else:
            ok = bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
            if not ok:
                ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        return ok

    def _remove_tray_icon(self) -> None:
        if not self._icon_added or not self._hwnd:
            return
        try:
            nid = self._build_nid(0, "")
            _get_api()[1].Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        except Exception:
            pass
        self._icon_added = False

    def _arm_retry(self) -> None:
        if self._retry_armed or not self._hwnd:
            return
        _get_api()[0].SetTimer(self._hwnd, TIMER_RETRY_ADD, 2000, None)
        self._retry_armed = True

    def _disarm_retry(self) -> None:
        if self._retry_armed and self._hwnd:
            _get_api()[0].KillTimer(self._hwnd, TIMER_RETRY_ADD)
        self._retry_armed = False

    def _refresh_icon(self, force_add: bool = False) -> None:
        old = None
        try:
            key = self._compute_icon_key()
            if key != self._icon_key or not self._icons:
                old = self._icons
                self._icons = self._load_icons()
                self._icon_key = key
        except Exception:
            _logger.debug("tray reload icons failed", exc_info=True)
        ok = self._apply_tray_icon(add=force_add)
        if old:
            self._destroy_icons(old)
        if ok:
            self._disarm_retry()
        else:
            self._arm_retry()

    def _show_context_menu(self, hwnd) -> None:
        if self._menu_open:
            return
        self._menu_open = True
        user32 = _get_api()[0]
        hmenu = None
        try:
            with self._lock:
                recording = self._recording_indicator
            items = build_tray_menu_items(self._read_toolbar_state(), recording)
            hmenu = user32.CreatePopupMenu()
            for it in items:
                if it.separator:
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING
                if not it.enabled:
                    flags |= MF_GRAYED | MF_DISABLED
                if it.checked:
                    flags |= MF_CHECKED
                user32.AppendMenuW(hmenu, flags, it.item_id, it.label)
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = int(user32.TrackPopupMenuEx(
                hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                pt.x, pt.y, hwnd, None) or 0)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        except Exception:
            _logger.exception("tray menu failed")
            cmd = 0
        finally:
            if hmenu:
                try:
                    user32.DestroyMenu(hmenu)
                except Exception:
                    pass
            self._menu_open = False
        self._dispatch_command(cmd)

    def _dispatch_command(self, cmd: int) -> None:
        try:
            if cmd == ID_TOGGLE_TOOLBAR:
                if self._read_toolbar_state().can_toggle and self._on_toggle_toolbar:
                    self._on_toggle_toolbar()
            elif cmd == ID_ABOUT:
                if self._on_open_about:
                    self._on_open_about()
        except Exception:
            _logger.exception("tray command %s failed", cmd)

    def _handle_wndproc(self, hwnd, msg, wparam, lparam):
        user32 = _get_api()[0]
        try:
            if msg == WM_TRAY_CALLBACK:
                if (int(lparam) & 0xFFFF) in (WM_RBUTTONUP, WM_LBUTTONUP, WM_CONTEXTMENU):
                    self._show_context_menu(hwnd)
                return 0
            if msg == WM_TRAY_REFRESH:
                self._refresh_icon()
                return 0
            if self._wm_taskbar_created and msg == self._wm_taskbar_created:
                self._icon_added = False
                self._refresh_icon(force_add=True)
                return 0
            if msg == WM_TIMER and wparam == TIMER_RETRY_ADD:
                self._refresh_icon(force_add=True)
                return 0
            if msg == WM_TRAY_QUIT:
                self._disarm_retry()
                self._remove_tray_icon()
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._remove_tray_icon()
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            _logger.exception("tray wndproc failed (msg=%s)", msg)
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _win32_loop(self) -> None:
        user32, _, kernel32 = _get_api()
        registered = False
        try:
            _enable_dark_menus()
            self._hinstance = kernel32.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._handle_wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = self._hinstance
            wc.lpszClassName = self._class_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                _logger.error("tray: RegisterClassExW failed (%s)", ctypes.get_last_error())
                return
            registered = True
            hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW, self._class_name, "ClassroomTray",
                                          0, 0, 0, 0, 0, None, None, self._hinstance, None)
            if not hwnd:
                _logger.error("tray: CreateWindowExW failed (%s)", ctypes.get_last_error())
                return
            self._hwnd = hwnd
            self._wm_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)
            # SYSTEM 进程 vs 中等完整性 Explorer:放行回调与 TaskbarCreated
            user32.ChangeWindowMessageFilterEx(hwnd, WM_TRAY_CALLBACK, MSGFLT_ALLOW, None)
            if self._wm_taskbar_created:
                user32.ChangeWindowMessageFilterEx(hwnd, self._wm_taskbar_created,
                                                   MSGFLT_ALLOW, None)
            self._running = True
            self._refresh_icon(force_add=True)
            self._ready.set()
            msg = wintypes.MSG()
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            _logger.exception("tray loop crashed")
        finally:
            self._running = False
            try:
                self._remove_tray_icon()
            except Exception:
                pass
            try:
                self._destroy_icons(self._icons)
            except Exception:
                pass
            self._icons = {}
            if registered:
                try:
                    user32.UnregisterClassW(self._class_name, self._hinstance)
                except Exception:
                    pass
            self._hwnd = None
            self._ready.set()
