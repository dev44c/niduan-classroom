"""安全桌面（锁屏/登录界面）抓屏。

普通 mss/dxcam 抓屏运行在 default 桌面线程上；当屏幕锁定、输入桌面切到
`Winlogon` 安全桌面时，它们抓到的是 default 桌面（空/黑）。要抓到锁屏画面，必须
让抓屏线程用 `SetThreadDesktop` 绑到当前输入桌面，再用 GDI BitBlt 取屏。

`SecureDesktopGrabber` 起一个专用线程：每轮探测当前输入桌面，桌面变化就 SetThreadDesktop
过去，然后 BitBlt 整个虚拟屏，存为最近一帧；screenwatch/remotedesktop 在锁屏时读取该帧。
（password 输入框等受保护表面可能抓出来是黑的，这是 Windows 的限制；锁屏整体画面可见。）

需要 SYSTEM 权限才能附着 Winlogon 桌面；客户端主进程以 SYSTEM 运行，具备该权限。

⚠ 句柄必须按指针大小（c_void_p）声明 restype/argtypes，否则 64 位进程里句柄会被 ctypes
默认的 32 位 int 截断 → DeleteDC/DeleteObject/ReleaseDC/CloseDesktop 释放的是错的句柄 →
真正的 GDI/桌面对象永不释放 → 每帧泄漏 → 几分钟耗尽系统 GDI 句柄 → 整机画面卡死。
"""
from __future__ import annotations

import logging
import sys
import threading
import time

logger = logging.getLogger("client.secure_capture")

_GENERIC_ALL = 0x10000000
_UOI_NAME = 2
_SRCCOPY = 0x00CC0020
# CAPTUREBLT：把分层窗口（layered）也抓进来。登录/锁屏凭据界面(LogonUI)常是分层窗口，
# 不带这个标志 BitBlt 抓出来是黑的。带上它登录界面也能抓到（代价：可能轻微闪一下、略慢）。
_CAPTUREBLT = 0x40000000
_DIB_RGB_COLORS = 0
_BI_RGB = 0
# GetSystemMetrics 虚拟屏（所有显示器并集）索引
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

# Win32 函数原型：用独立 WinDLL 实例（不污染全局 ctypes.windll.*），所有句柄按指针大小声明。
_user32 = None
_gdi32 = None
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _H = ctypes.c_void_p  # 所有句柄（HDC/HBITMAP/HGDIOBJ/HDESK/HWND）按指针大小传，杜绝 64 位截断
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    _user32.OpenInputDesktop.restype = _H
    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL
    _user32.GetUserObjectInformationW.argtypes = [
        _H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _user32.CloseDesktop.restype = wintypes.BOOL
    _user32.CloseDesktop.argtypes = [_H]
    _user32.SetThreadDesktop.restype = wintypes.BOOL
    _user32.SetThreadDesktop.argtypes = [_H]
    _user32.GetDC.restype = _H
    _user32.GetDC.argtypes = [_H]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.ReleaseDC.argtypes = [_H, _H]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.c_void_p]

    _gdi32.CreateCompatibleDC.restype = _H
    _gdi32.CreateCompatibleDC.argtypes = [_H]
    _gdi32.CreateCompatibleBitmap.restype = _H
    _gdi32.CreateCompatibleBitmap.argtypes = [_H, ctypes.c_int, ctypes.c_int]
    _gdi32.SelectObject.restype = _H
    _gdi32.SelectObject.argtypes = [_H, _H]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.BitBlt.argtypes = [
        _H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        _H, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [
        _H, _H, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteObject.argtypes = [_H]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [_H]


def _input_desktop_name() -> str:
    """当前接收输入的桌面名（Default / Winlogon / Screen-saver / ""）。"""
    if _user32 is None:
        return ""
    h = _user32.OpenInputDesktop(0, False, _GENERIC_ALL)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        _user32.GetUserObjectInformationW(h, _UOI_NAME, buf, ctypes.sizeof(buf),
                                          ctypes.byref(needed))
        return buf.value
    finally:
        _user32.CloseDesktop(h)


# OpenInputDesktop 探测节流：采集/注入线程每帧都查会给 OpenInputDesktop 调用加抖动
# （WebRTC 画面会有"信号干扰"感），故 0.5s 内复用上次探测结果。
_SECURE_CHECK_TTL_SEC = 0.5
# 安全桌面"滞回"：登录界面在 Winlogon（凭据输入）↔ Default（锁屏）之间会以 1~2s 周期来回切
# （凭据框只短暂弹出，多由学生/远端在看不见时的盲点击触发）。若一读到 Default 就立刻判否，
# 上层（screenwatch/_capture_broker）会马上 grabber.stop()+置 None，下个 Winlogon 又新建，
# 抓屏线程活不到一帧稳定输出——日志现象就是"started"反复出现、心跳一次都不打、画面永远黑。
# 修法：读到一次安全桌面后，在此窗口内保持 True，直到"持续非安全"超过该时长才判否，
# 让同一个 grabber 跨抖动存活、持续 SetThreadDesktop 跟随输入桌面抓屏。
_SECURE_HYSTERESIS_SEC = 4.0
_sec_cache = {"t": -10.0, "last_secure": -100.0}
_sec_lock = threading.Lock()

# 需要 GDI 抓屏的安全桌面名。单一来源：既决定是否启动抓屏器（is_secure_desktop_active），
# 也决定抓屏器 _loop 该切到/抓哪个桌面 —— 两处必须用同一判据，否则会出现「上层认为安全、
# 启动了抓屏器，抓屏器却跟到 Default 去抓普通桌面」的错位。
_SECURE_DESKTOP_NAMES = ("winlogon", "screen-saver")


def _is_secure_desktop_name(name: str) -> bool:
    """桌面名是否为需要 GDI 抓屏的安全桌面（Winlogon 凭据/锁屏、屏保）。"""
    return (name or "").strip().lower() in _SECURE_DESKTOP_NAMES


def is_secure_desktop_active() -> bool:
    """输入桌面是否为安全桌面（锁屏/登录/UAC）。节流探测 + 滞回，见上方常量注释。"""
    now = time.monotonic()
    need_probe = False
    with _sec_lock:
        if now - _sec_cache["t"] >= _SECURE_CHECK_TTL_SEC:
            _sec_cache["t"] = now
            need_probe = True
    if need_probe:
        # OpenInputDesktop 调用放在锁外，避免持锁做系统调用。
        raw = _is_secure_desktop_name(_input_desktop_name())
        if raw:
            with _sec_lock:
                _sec_cache["last_secure"] = now
    with _sec_lock:
        return (now - _sec_cache["last_secure"]) < _SECURE_HYSTERESIS_SEC


_tls = threading.local()


def follow_input_desktop_for_injection() -> None:
    """把【调用线程】绑到当前输入桌面（锁屏=Winlogon），只在桌面变化时切换以避免句柄泄漏。

    用于远程控制的输入注入 worker：使该线程的 SendInput 打到锁屏/登录桌面，否则注入只
    落在 default 桌面、锁屏时无效。Interception 驱动级注入不受桌面影响（此调用对它无害）。
    调用线程不能持有窗口/钩子（注入 worker 满足）。
    """
    if _user32 is None:
        return
    name = _input_desktop_name()
    if not name or name == getattr(_tls, "desk_name", None):
        return
    h = _user32.OpenInputDesktop(0, False, _GENERIC_ALL)
    if not h:
        return
    if _user32.SetThreadDesktop(h):
        old = getattr(_tls, "desk_handle", None)
        _tls.desk_handle = h
        _tls.desk_name = name
        if old:
            try:
                _user32.CloseDesktop(old)
            except Exception:
                logger.debug("关闭旧注入桌面句柄失败", exc_info=True)
        logger.info("注入线程 -> 桌面 %s", name)
    else:
        _user32.CloseDesktop(h)


class SecureDesktopGrabber:
    """专用线程跟随输入桌面、GDI BitBlt 抓屏；get_frame() 返回最近一帧 PIL.Image。"""

    def __init__(self, target_fps: float = 8.0) -> None:
        self._interval = 1.0 / max(1.0, target_fps)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest = None  # PIL.Image | None
        # 虚拟屏几何（远程控制坐标映射要用）
        self.width = 0
        self.height = 0
        self.left = 0
        self.top = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="secure-grabber", daemon=True)
        self._thread.start()
        logger.info("secure desktop grabber started")

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._latest = None
        logger.info("secure desktop grabber stop() 调用")

    def get_frame(self):
        with self._lock:
            return self._latest

    def _loop(self) -> None:
        if _user32 is None:
            return
        cur_desktop = None  # 当前线程绑定的桌面句柄
        cur_name = ""
        frame_no = 0
        ok_no = 0
        last_hb = 0.0
        try:
            while not self._stop.is_set():
                try:
                    name = _input_desktop_name()
                    secure = _is_secure_desktop_name(name)
                    # 只跟随 / 只抓取安全桌面（Winlogon/Screen-saver）。登录·锁屏切换期输入
                    # 桌面会瞬时抖到 Default —— 若跟过去并 BitBlt，会用一帧「普通桌面(黑/旧)」
                    # 覆盖掉刚抓到的登录界面帧，消费端（screenwatch/_capture_broker）就永远
                    # 看不到登录界面（首次锁屏抓不到、抖动 settle 后二次锁屏才正常 的线上现象）。
                    # 抖到 Default 时既不切换也不抓取，保留最近一帧登录界面画面，抖回 Winlogon
                    # 再继续实时抓。判据与 is_secure_desktop_active 同源（_is_secure_desktop_name），
                    # 上层认为安全才会启动本抓屏器，故不会因此漏抓合法帧。
                    if secure and name != cur_name:
                        new_h = _user32.OpenInputDesktop(0, False, _GENERIC_ALL)
                        if new_h and _user32.SetThreadDesktop(new_h):
                            old = cur_desktop
                            cur_desktop = new_h
                            cur_name = name
                            if old:
                                _user32.CloseDesktop(old)
                            logger.info("secure grabber -> 桌面 %s", name)
                        elif new_h:
                            _user32.CloseDesktop(new_h)
                            logger.warning("SetThreadDesktop(%s) 失败 err=%d",
                                           name, ctypes.get_last_error())
                        else:
                            logger.warning("OpenInputDesktop(%s) 失败 err=%d",
                                           name, ctypes.get_last_error())
                    # cur_name 只会是安全桌面；仅当当前输入桌面仍是安全桌面且已成功绑定时抓帧。
                    if secure and cur_name:
                        frame_no += 1
                        img = self._bitblt_virtual_screen()
                        if img is not None:
                            ok_no += 1
                            with self._lock:
                                self._latest = img
                    now = time.monotonic()
                    if now - last_hb >= 3.0:
                        last_hb = now
                        logger.info("secure grabber 心跳: 桌面=%s 输入=%s 帧=%d 成功=%d 尺寸=%dx%d latest=%s",
                                    cur_name, name, frame_no, ok_no, self.width, self.height,
                                    "有" if self._latest is not None else "无")
                except Exception:
                    logger.warning("secure grab 单帧失败", exc_info=True)
                self._stop.wait(self._interval)
        finally:
            if cur_desktop:
                try:
                    _user32.CloseDesktop(cur_desktop)
                except Exception:
                    logger.debug("关闭抓屏桌面句柄失败", exc_info=True)
            logger.info("secure grabber 退出: 桌面=%s 总帧=%d 成功=%d", cur_name, frame_no, ok_no)

    def _bitblt_virtual_screen(self):
        """BitBlt 整个虚拟屏（所有显示器并集）→ PIL.Image（RGB）。每帧严格释放所有 GDI 对象。"""
        from PIL import Image

        x = _user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
        y = _user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
        w = _user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)
        h = _user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)
        if w <= 0 or h <= 0:
            return None
        self.left, self.top, self.width, self.height = x, y, w, h

        hdc_screen = _user32.GetDC(None)
        if not hdc_screen:
            return None
        hdc_mem = None
        hbmp = None
        old_obj = None
        try:
            hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                return None
            hbmp = _gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
            if not hbmp:
                return None
            old_obj = _gdi32.SelectObject(hdc_mem, hbmp)
            if not _gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, _SRCCOPY | _CAPTUREBLT):
                return None

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32),
                ]

            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # 负 = top-down，省得翻转
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = _BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            got = _gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), _DIB_RGB_COLORS)
            if got == 0:
                return None
            img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
            self._draw_cursor(img, x, y)
            return img
        finally:
            # 严格逆序释放，缺一不可（否则 GDI 句柄泄漏）
            if old_obj is not None and hdc_mem:
                _gdi32.SelectObject(hdc_mem, old_obj)
            if hbmp:
                _gdi32.DeleteObject(hbmp)
            if hdc_mem:
                _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(None, hdc_screen)

    def _draw_cursor(self, img, vx, vy) -> None:
        """在帧上画一个鼠标指针（BitBlt 不含硬件光标；远控端看不到光标就没法瞄准点击）。"""
        try:
            from PIL import ImageDraw

            class POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            pt = POINT()
            if not _user32.GetCursorPos(ctypes.byref(pt)):
                return
            cx, cy = pt.x - vx, pt.y - vy
            if not (0 <= cx < img.width and 0 <= cy < img.height):
                return
            draw = ImageDraw.Draw(img)
            # 经典箭头指针轮廓（白底黑边，锁屏深色背景上也看得清）
            arrow = [(cx, cy), (cx, cy + 17), (cx + 4, cy + 13), (cx + 7, cy + 20),
                     (cx + 10, cy + 19), (cx + 7, cy + 12), (cx + 12, cy + 12)]
            draw.polygon(arrow, fill=(255, 255, 255), outline=(0, 0, 0))
        except Exception:
            logger.debug("draw cursor failed", exc_info=True)
