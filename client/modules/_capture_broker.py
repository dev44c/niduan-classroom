"""Process-wide, reference-counted screen-capture broker.

dxcam 0.3.0 is a singleton per (device, output): two independent ScreenCapturer
instances for the same monitor fight over one camera, and one closing it tears
the camera out from under the other (this is why opening remote desktop killed
screen-audit recording). The broker fixes that class of bug: one ScreenCapturer
(hence one dxcam camera) per monitor_index, grabbed once on an internal loop and
fanned out to every subscriber as "the latest frame". Subscribers at different
cadences each read independently; the camera lives until the last one releases.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger("client.modules.capture_broker")

_lock = threading.Lock()
_sources: dict = {}          # monitor_index -> _Source

# Strided 2D sample grid for sub-0.1ms static-frame detection (~3.9 KB RGB).
_SAMPLE_W = 48
_SAMPLE_H = 27
_EXACT_PIXEL_LIMIT = 4096


def _frame_fingerprint(img):
    """Compute a lightweight content fingerprint for static-screen detection.

    - Small PIL images (<=4096 px): exact blake2b digest of pixel bytes.
    - Full-screen PIL images: 48x27 NEAREST strided C-level sample (~0.08ms on 1080p)
      hashed with blake2b (no full-frame copy, no numpy dependency).
    - Numpy arrays / buffer-like frames: strided 2D sample digest.
    - Test doubles / opaque objects: fall back to object identity.
    """
    if img is None:
        return None
    size = getattr(img, "size", None)
    mode = getattr(img, "mode", None)
    tobytes = getattr(img, "tobytes", None)
    if (
        isinstance(size, tuple)
        and len(size) == 2
        and isinstance(mode, str)
        and callable(tobytes)
    ):
        w, h = int(size[0]), int(size[1])
        if w <= 0 or h <= 0:
            return (mode, w, h, b"")
        try:
            if w * h <= _EXACT_PIXEL_LIMIT:
                sample = tobytes()
            else:
                resize = getattr(img, "resize", None)
                if callable(resize):
                    # 0 == PIL.Image.Resampling.NEAREST without importing PIL.
                    sample = resize((min(w, _SAMPLE_W), min(h, _SAMPLE_H)), 0).tobytes()
                else:
                    sample = tobytes()
            digest = hashlib.blake2b(sample, digest_size=16).digest()
            return (mode, w, h, digest)
        except Exception:
            return ("obj", id(img))
    shape = getattr(img, "shape", None)
    if isinstance(shape, tuple) and len(shape) >= 2 and callable(tobytes):
        try:
            h, w = int(shape[0]), int(shape[1])
            sy = max(1, h // _SAMPLE_H)
            sx = max(1, w // _SAMPLE_W)
            sample = img[::sy, ::sx].tobytes()
            digest = hashlib.blake2b(sample, digest_size=16).digest()
            return ("arr", shape, digest)
        except Exception:
            return ("obj", id(img))
    return ("obj", id(img))


def _default_factory(target_fps: int, monitor_index):
    from ._screen_capture import ScreenCapturer
    return ScreenCapturer(target_fps=target_fps, monitor_index=monitor_index)


_capturer_factory: Callable = _default_factory


def set_capturer_factory(fn: Callable) -> None:
    """Override how underlying capturers are built (tests inject a fake)."""
    global _capturer_factory
    _capturer_factory = fn


class _Source:
    """One underlying capturer + grab loop for a single monitor_index."""

    def __init__(self, monitor_index, target_fps: int, *, capturer=None, clock=None):
        self._monitor_index = monitor_index
        self._target_fps = max(1, int(target_fps))
        self._pending_target_fps = None
        self._fps_requests: list = []   # 每个存活订阅者一条;_target_fps = max(本表)
        self._refcount = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._secure_grabber = None
        self._frame_lock = threading.Lock()
        self._latest = None
        self._latest_fp = None
        self._frame_seq = 0
        self._clock = clock or time.monotonic
        self._capturer = (capturer if capturer is not None
                          else _capturer_factory(self._target_fps, monitor_index))
        self.width = getattr(self._capturer, "width", 0)
        self.height = getattr(self._capturer, "height", 0)
        self.left = getattr(self._capturer, "left", 0)
        self.top = getattr(self._capturer, "top", 0)
        self.backend = getattr(self._capturer, "backend", "")
        self._thread = None
        if capturer is None and clock is None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _loop(self):
        self._secure_grabber = None
        try:
            while not self._stop.is_set():
                self._apply_pending_fps()
                started = self._clock()
                try:
                    secure = False
                    try:
                        from ..secure_capture import is_secure_desktop_active
                        secure = is_secure_desktop_active()
                    except Exception:
                        secure = False
                    if secure:
                        # 锁屏/登录界面：dxcam/mss 抓到的是 default 桌面（黑屏），
                        # 改用绑到 Winlogon 桌面的 GDI 抓屏器。
                        if self._secure_grabber is None:
                            from ..secure_capture import SecureDesktopGrabber
                            self._secure_grabber = SecureDesktopGrabber(target_fps=self._target_fps)
                            self._secure_grabber.start()
                        img = self._secure_grabber.get_frame()
                        if img is not None:
                            self._update_latest(img)
                            self.width = self._secure_grabber.width or self.width
                            self.height = self._secure_grabber.height or self.height
                            self.left = self._secure_grabber.left
                            self.top = self._secure_grabber.top
                    else:
                        if self._secure_grabber is not None:
                            self._secure_grabber.stop()
                            self._secure_grabber = None
                        img = self._capturer.grab()
                        if img is not None:
                            self._update_latest(img)
                            # refresh geometry (monitor can change resolution)
                            self.width = getattr(self._capturer, "width", self.width)
                            self.height = getattr(self._capturer, "height", self.height)
                            self.left = getattr(self._capturer, "left", self.left)
                            self.top = getattr(self._capturer, "top", self.top)
                except Exception:
                    logger.debug("capture_broker: grab error", exc_info=True)
                elapsed = self._clock() - started
                self._wake.wait(max(0.0, (1.0 / float(self._target_fps)) - elapsed))
                self._wake.clear()
        finally:
            if self._secure_grabber is not None:
                self._secure_grabber.stop()
                self._secure_grabber = None

    def _apply_pending_fps(self) -> bool:
        target_fps = self._pending_target_fps
        if target_fps is None:
            return False
        try:
            self._capturer.reconfigure_fps(target_fps)
        except Exception:
            logger.debug("capture_broker: fps reconfiguration failed", exc_info=True)
            if self._pending_target_fps is None:
                self._pending_target_fps = target_fps
            return False
        if self._pending_target_fps == target_fps:
            self._pending_target_fps = None
        if self._secure_grabber is not None:
            self._secure_grabber.stop()
            self._secure_grabber = None
        return True

    def _update_latest(self, img) -> bool:
        """Store `img` and advance `frame_seq` ONLY when pixels actually changed."""
        fp = _frame_fingerprint(img)
        with self._frame_lock:
            if self._latest is not None and fp == self._latest_fp:
                return False
            self._latest = img
            self._latest_fp = fp
            self._frame_seq += 1
            return True

    def _run_once_for_test(self) -> None:
        self._apply_pending_fps()
        started = self._clock()
        try:
            img = self._capturer.grab()
            if img is not None:
                self._update_latest(img)
        finally:
            elapsed = self._clock() - started
            self._stop.wait(max(0.0, (1.0 / float(self._target_fps)) - elapsed))

    def latest_frame(self):
        with self._frame_lock:
            return self._latest

    def latest_frame_with_seq(self):
        with self._frame_lock:
            return self._latest, self._frame_seq

    @property
    def frame_seq(self) -> int:
        with self._frame_lock:
            return self._frame_seq

    def add_fps(self, target_fps: int) -> None:
        """登记一个订阅者的目标帧率,并把采集帧率提到所有存活订阅者的最大值。"""
        self._fps_requests.append(max(1, int(target_fps)))
        self._set_target_fps(max(self._fps_requests))

    def remove_fps(self, target_fps: int) -> None:
        """注销一个订阅者的帧率;高帧率订阅者(如远程桌面 30fps)退出后,采集帧率
        回落到剩余订阅者的最大值(如低帧率监看 2fps),不再卡在 30fps 空转。"""
        try:
            self._fps_requests.remove(max(1, int(target_fps)))
        except ValueError:
            pass
        if self._fps_requests:
            self._set_target_fps(max(self._fps_requests))

    def _set_target_fps(self, target_fps: int) -> None:
        if target_fps != self._target_fps:
            self._target_fps = target_fps
            self._pending_target_fps = target_fps
            self._wake.set()

    def teardown(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        try:
            self._capturer.close()
        except Exception:
            pass


class CaptureSource:
    """Handle returned to a subscriber. Reads the shared latest frame; release()
    drops the ref and tears the camera down when it's the last one."""

    def __init__(self, monitor_index, target_fps: int = 2):
        self._monitor_index = monitor_index
        self._target_fps = max(1, int(target_fps))   # 本订阅者请求的帧率,release 时按此注销
        self._released = False

    @property
    def _src(self) -> Optional[_Source]:
        return _sources.get(self._monitor_index)

    def latest_frame(self, with_cursor: bool = False):
        s = self._src
        if s is None:
            return None
        img = s.latest_frame()
        if img is None or not with_cursor:
            return img
        from ._screen_capture import composite_cursor
        return composite_cursor(img, s.left, s.top)

    def latest_frame_with_seq(self, with_cursor: bool = False):
        """Return (latest_frame, monotonic_frame_seq) atomically."""
        s = self._src
        if s is None:
            return None, 0
        img, seq = s.latest_frame_with_seq()
        if img is None or not with_cursor:
            return img, seq
        from ._screen_capture import composite_cursor
        return composite_cursor(img, s.left, s.top), seq

    @property
    def frame_seq(self) -> int:
        s = self._src
        return 0 if s is None else s.frame_seq

    @property
    def width(self):  return getattr(self._src, "width", 0)
    @property
    def height(self): return getattr(self._src, "height", 0)
    @property
    def left(self):   return getattr(self._src, "left", 0)
    @property
    def top(self):    return getattr(self._src, "top", 0)
    @property
    def backend(self): return getattr(self._src, "backend", "")

    def reconfigure_fps(self, target_fps: int) -> None:
        if self._released:
            return
        target_fps = max(1, int(target_fps))
        if target_fps == self._target_fps:
            return
        with _lock:
            source = _sources.get(self._monitor_index)
            if source is None:
                return
            source.remove_fps(self._target_fps)
            self._target_fps = target_fps
            source.add_fps(target_fps)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        to_teardown = None
        with _lock:
            s = _sources.get(self._monitor_index)
            if s is None:
                return
            s._refcount -= 1
            s.remove_fps(self._target_fps)
            if s._refcount <= 0:
                _sources.pop(self._monitor_index, None)
                to_teardown = s
        if to_teardown is not None:
            to_teardown.teardown()


def acquire(monitor_index=None, target_fps: int = 2) -> CaptureSource:
    with _lock:
        s = _sources.get(monitor_index)
        if s is None:
            s = _Source(monitor_index, target_fps)
            _sources[monitor_index] = s
        s.add_fps(target_fps)
        s._refcount += 1
    return CaptureSource(monitor_index, target_fps)


# ---- test helpers ----
def _reset_for_tests() -> None:
    with _lock:
        for s in list(_sources.values()):
            try:
                s.teardown()
            except Exception:
                pass
        _sources.clear()


def _source_for_tests(monitor_index):
    return _sources.get(monitor_index)
