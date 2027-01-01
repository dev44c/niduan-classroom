"""在截屏帧上手工合成鼠标光标。

dxcam (DXGI Desktop Duplication) 与 mss (GDI BitBlt) 抓到的都是不含硬件光标的桌面位图，
所以监看预览/远程桌面里看不到学生端的鼠标指针。这里用 ctypes 调 Win32 取当前光标位图，
再按虚拟桌面坐标合成到 PIL 图像上。

设计约束：
- 纯 ctypes，不引入新依赖（pywin32 在客户端并非必装）。
- 所有失败路径静默降级（返回原图），绝不影响推流/远程桌面主流程。
- 取不到光标（隐藏、跨解释器、权限不足）时原样返回，调用方无需关心。
"""
from __future__ import annotations

import logging
import sys

logger = logging.getLogger("client.screenwatch")

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32

    CURSOR_SHOWING = 0x00000001
    CURSOR_SUPPRESSED = 0x00000002
    DI_NORMAL = 0x0003
    BI_RGB = 0
    SM_CXCURSOR = 13
    SM_CYCURSOR = 14
    SM_MOUSEPRESENT = 19
    IDC_ARROW = 32512

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hCursor", wintypes.HANDLE),
            ("ptScreenPos", _POINT),
        ]

    class _ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", wintypes.HBITMAP),
            ("hbmColor", wintypes.HBITMAP),
        ]

    class _BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    _user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]
    _user32.GetCursorInfo.restype = wintypes.BOOL
    _user32.GetIconInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ICONINFO)]
    _user32.GetIconInfo.restype = wintypes.BOOL
    _user32.DrawIconEx.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HANDLE,
        ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HANDLE, wintypes.UINT,
    ]
    _user32.DrawIconEx.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = wintypes.HANDLE

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    _gdi32.GetObjectW.restype = ctypes.c_int

    def _default_arrow_handle():
        """回退默认系统箭头光标句柄（触屏抑制/无物理鼠标时使用）。"""
        try:
            return _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        except Exception:
            return 0

    def _render_cursor_rgba(hcursor, w, h):
        """双底色绘制还原光标 RGBA（DrawIconEx 不直接产出 alpha 通道）。"""
        hdc_screen = _user32.GetDC(0)
        if not hdc_screen:
            return None
        hdc_mem = 0
        hbmp = 0
        try:
            hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                return None
            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # 负高度 = 自上而下，原点在左上
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = BI_RGB
            bits_ptr = ctypes.c_void_p()
            hbmp = _gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
            if not hbmp or not bits_ptr.value:
                return None
            old = _gdi32.SelectObject(hdc_mem, hbmp)
            n = w * h
            buf = (ctypes.c_uint32 * n).from_address(bits_ptr.value)

            def _draw_on(fill_byte):
                ctypes.memset(bits_ptr, fill_byte, n * 4)
                _user32.DrawIconEx(hdc_mem, 0, 0, hcursor, w, h, 0, None, DI_NORMAL)
                return list(buf)

            black = _draw_on(0x00)   # 透明处保持黑
            white = _draw_on(0xFF)   # 透明处保持白
            _gdi32.SelectObject(hdc_mem, old)

            out = bytearray(n * 4)
            for i in range(n):
                bv = black[i]
                wv = white[i]
                bb, bg, br = bv & 0xFF, (bv >> 8) & 0xFF, (bv >> 16) & 0xFF
                wb, wg, wr = wv & 0xFF, (wv >> 8) & 0xFF, (wv >> 16) & 0xFF
                # alpha = 255 - (白底值 - 黑底值)：不透明处两者相等 → 255，全透明处差 255 → 0
                ar = 255 - (wr - br)
                ag = 255 - (wg - bg)
                ab = 255 - (wb - bb)
                a = (ar + ag + ab) // 3
                if a <= 0:
                    continue  # bytearray 默认 0，透明像素跳过
                if a > 255:
                    a = 255
                # 黑底值是预乘 alpha 的结果，还原成直通色
                r = br * 255 // a
                g = bg * 255 // a
                b = bb * 255 // a
                o = i * 4
                out[o] = r if r < 255 else 255
                out[o + 1] = g if g < 255 else 255
                out[o + 2] = b if b < 255 else 255
                out[o + 3] = a
            return bytes(out)
        finally:
            if hbmp:
                _gdi32.DeleteObject(hbmp)
            if hdc_mem:
                _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(0, hdc_screen)

    # 光标位图缓存:摆动鼠标时形状(hCursor)不变、只有位置在变。缓存上次渲染好的
    # 光标图像,只在形状切换(箭头↔文本↔手型…)时重渲染,避免每帧重复
    # GetIconInfo + GDI 取位图 + 纯 Python alpha 还原 —— 这套渲染在共享采集线程里
    # 按帧率跑,是鼠标移动时 CPU 飙升的主因之一。
    _cur_handle = None
    _cur_img = None
    _cur_hotspot = (0, 0)

    def _build_cursor_image(hcursor):
        """渲染光标句柄为 (PIL RGBA Image, xHotspot, yHotspot);失败返回 None。"""
        ii = _ICONINFO()
        if not _user32.GetIconInfo(hcursor, ctypes.byref(ii)):
            return None
        try:
            bm = _BITMAP()
            w = h = 0
            if ii.hbmColor and _gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
                w, h = int(bm.bmWidth), int(bm.bmHeight)
            elif ii.hbmMask and _gdi32.GetObjectW(ii.hbmMask, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
                # 单色光标：掩码位图高度是实际高度的两倍（AND 掩码 + XOR 掩码）
                w, h = int(bm.bmWidth), int(bm.bmHeight) // 2
            if w <= 0 or h <= 0:
                w = _user32.GetSystemMetrics(SM_CXCURSOR) or 32
                h = _user32.GetSystemMetrics(SM_CYCURSOR) or 32
            if w <= 0 or h <= 0 or w > 256 or h > 256:
                return None

            rgba = _render_cursor_rgba(hcursor, w, h)
            if not rgba:
                return None

            from PIL import Image
            # copy() 脱离 frombuffer 对原 bytes 的引用,便于长期缓存复用
            cursor = Image.frombuffer("RGBA", (w, h), rgba, "raw", "RGBA", 0, 1).copy()
            return cursor, int(ii.xHotspot), int(ii.yHotspot)
        finally:
            if ii.hbmMask:
                _gdi32.DeleteObject(ii.hbmMask)
            if ii.hbmColor:
                _gdi32.DeleteObject(ii.hbmColor)

    def draw_cursor(img, origin_left=0, origin_top=0):
        """把当前鼠标光标合成到 PIL RGB 图像上（原地 paste 并返回同一对象）。

        origin_left/origin_top：本帧画面左上角对应的虚拟桌面坐标，用于把屏幕光标
        坐标换算到图像坐标（mss 单屏/合屏的 left/top，dxcam 主屏为 0,0）。
        """
        global _cur_handle, _cur_img, _cur_hotspot
        try:
            ci = _CURSORINFO()
            ci.cbSize = ctypes.sizeof(_CURSORINFO)
            if not _user32.GetCursorInfo(ctypes.byref(ci)):
                return img
            showing = bool(ci.flags & CURSOR_SHOWING)
            suppressed = bool(ci.flags & CURSOR_SUPPRESSED)
            no_phys_mouse = False
            if not (showing or suppressed):
                gsm = getattr(_user32, "GetSystemMetrics", None)
                no_phys_mouse = bool(gsm is not None and gsm(SM_MOUSEPRESENT) == 0)
            if not (showing or suppressed or no_phys_mouse):
                return img
            hcursor = ci.hCursor
            if not hcursor and (suppressed or no_phys_mouse):
                hcursor = _default_arrow_handle()
            if not hcursor:
                return img

            if hcursor == _cur_handle and _cur_img is not None:
                cursor = _cur_img                 # 形状未变 → 复用缓存,跳过整套重渲染
                hx, hy = _cur_hotspot
            else:
                built = _build_cursor_image(hcursor)
                if built is None:
                    return img
                cursor, hx, hy = built
                _cur_handle, _cur_img, _cur_hotspot = hcursor, cursor, (hx, hy)

            px = int(ci.ptScreenPos.x - hx - origin_left)
            py = int(ci.ptScreenPos.y - hy - origin_top)
            img.paste(cursor, (px, py), cursor)
            return img
        except Exception as exc:
            logger.debug("draw_cursor failed: %s", exc)
            return img

    import io as _io
    _png_handle = None
    _png_blob = None          # (png_bytes, hx, hy)
    _png_info = None          # (png_bytes, hx, hy, w, h)

    def cursor_snapshot(include_suppressed: bool = True):
        """当前光标的屏幕坐标 + 句柄(零渲染,仅一次 GetCursorInfo)。"""
        try:
            ci = _CURSORINFO()
            ci.cbSize = ctypes.sizeof(_CURSORINFO)
            if not _user32.GetCursorInfo(ctypes.byref(ci)):
                return None
            showing = bool(ci.flags & CURSOR_SHOWING)
            suppressed = bool(ci.flags & CURSOR_SUPPRESSED)
            no_phys_mouse = (_user32.GetSystemMetrics(SM_MOUSEPRESENT) == 0)
            handle = int(ci.hCursor or 0)
            if showing and handle:
                visible = True
            elif include_suppressed and (suppressed or no_phys_mouse):
                if not handle:
                    handle = int(_default_arrow_handle() or 0)
                visible = bool(handle)
            else:
                visible = False
            return {
                "x": int(ci.ptScreenPos.x),
                "y": int(ci.ptScreenPos.y),
                "handle": handle,
                "visible": visible,
                "suppressed": suppressed,
            }
        except Exception as exc:
            logger.debug("cursor_snapshot failed: %s", exc)
            return None

    def render_cursor_png_info(handle):
        """把光标句柄渲染成 (png_bytes, hx, hy, w, h),按 handle 缓存(形状不变不重渲染)。"""
        global _png_handle, _png_blob, _png_info
        try:
            if not handle:
                return None
            if handle == _png_handle and _png_info is not None and _png_blob is not None:
                return _png_info
            built = _build_cursor_image(handle)   # (PIL RGBA, hx, hy) or None
            if built is None:
                return None
            cursor, hx, hy = built
            w, h = cursor.size
            buf = _io.BytesIO()
            cursor.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            _png_handle = handle
            _png_blob = (png_bytes, int(hx), int(hy))
            _png_info = (png_bytes, int(hx), int(hy), int(w), int(h))
            return _png_info
        except Exception as exc:
            logger.debug("render_cursor_png_info failed: %s", exc)
            return None

    def render_cursor_png(handle):
        """把光标句柄渲染成 PNG + 热点,按 handle 缓存(形状不变不重渲染)。"""
        try:
            if not handle:
                return None
            if handle == _png_handle and _png_blob is not None:
                return _png_blob
            info = render_cursor_png_info(handle)
            if info is None:
                return None
            return _png_blob
        except Exception as exc:
            logger.debug("render_cursor_png failed: %s", exc)
            return None

else:  # 非 Windows：空实现
    def draw_cursor(img, origin_left=0, origin_top=0):
        return img

    def cursor_snapshot(include_suppressed: bool = True):
        return None

    def render_cursor_png(handle):
        return None

    def render_cursor_png_info(handle):
        return None
