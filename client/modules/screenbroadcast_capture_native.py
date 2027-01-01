"""Native C++20 DXGI/GDI screen capture + Media Foundation H.264 / WIC JPEG adapter.

Spawns ``classroom_media.exe --mode capture`` over an authenticated overlapped
Windows Named Pipe (``CAPH``, ``JPEG``, ``CTRL``, ``STAT`` 4CC-tagged frames).
Enables zero-PIL / zero-PyAV student screen publishing with hardware H.264 MFT
encoding and automatic software MFT / GDI fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import time
import uuid
from typing import Callable, Optional

from .screenbroadcast_native import (
    FLAG_KEYFRAME,
    TAG_CTRL,
    TAG_STAT,
    _WinNamedPipeChannel,
    default_media_engine_path,
)

_logger = logging.getLogger("client.screenbroadcast.capture_native")

TAG_CAPH = 0x48504143  # b"CAPH"
TAG_JPEG = 0x4745504A  # b"JPEG"

CAPH_HEADER_SIZE = 13  # 8B LE pts_us + 1B flags + 2B LE width + 2B LE height
JPEG_HEADER_SIZE = 12  # 8B LE pts_us + 2B LE width + 2B LE height

_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_SHUTDOWN_WAIT = 1.5
_MAX_QUEUE_SIZE = 8


@dataclass(frozen=True)
class NativeH264Packet:
    pts_us: int
    is_keyframe: bool
    width: int
    height: int
    annexb: bytes


@dataclass(frozen=True)
class NativeJpegFrame:
    pts_us: int
    width: int
    height: int
    jpeg: bytes


def parse_caph_payload(payload: bytes) -> Optional[NativeH264Packet]:
    """Parse a ``CAPH`` frame payload into ``NativeH264Packet``."""
    if not payload or len(payload) < CAPH_HEADER_SIZE:
        return None
    pts_us, flags, width, height = struct.unpack_from("<QBHH", payload, 0)
    annexb = bytes(payload[CAPH_HEADER_SIZE:])
    if not annexb:
        return None
    return NativeH264Packet(
        pts_us=int(pts_us),
        is_keyframe=bool(flags & FLAG_KEYFRAME),
        width=int(width),
        height=int(height),
        annexb=annexb,
    )


def parse_jpeg_payload(payload: bytes) -> Optional[NativeJpegFrame]:
    """Parse a ``JPEG`` frame payload into ``NativeJpegFrame``."""
    if not payload or len(payload) < JPEG_HEADER_SIZE:
        return None
    pts_us, width, height = struct.unpack_from("<QHH", payload, 0)
    jpeg = bytes(payload[JPEG_HEADER_SIZE:])
    if not jpeg:
        return None
    return NativeJpegFrame(
        pts_us=int(pts_us),
        width=int(width),
        height=int(height),
        jpeg=jpeg,
    )


def native_capture_enabled(cfg=None) -> bool:
    """Return whether native C++ capture+encode is enabled by config/env."""
    env_flag = os.environ.get("CLASSROOM_NATIVE_CAPTURE", "").strip().lower()
    if env_flag in ("0", "false", "no", "off"):
        return False
    if env_flag in ("1", "true", "yes", "on"):
        return True
    if cfg is not None:
        if hasattr(cfg, "media_capture_enabled"):
            if not bool(getattr(cfg, "media_capture_enabled")):
                return False
        for attr in ("native", "native_engine"):
            native_cfg = getattr(cfg, attr, None)
            if native_cfg is not None:
                if not bool(getattr(native_cfg, "media_capture_enabled", True)):
                    return False
    return True


def native_capture_available(cfg=None, exe_path: Optional[str] = None) -> bool:
    """Return True if Windows native capture engine is enabled and binary exists."""
    if sys.platform != "win32":
        return False
    if not native_capture_enabled(cfg):
        return False
    path = Path(exe_path) if exe_path else default_media_engine_path()
    return path.is_file()


def _default_capture_pipe_factory(pipe_name: str) -> _WinNamedPipeChannel:
    # Larger inbound buffer (1 MiB) because the child streams encoded H.264/JPEG to Python.
    return _WinNamedPipeChannel(pipe_name, out_buf=65536, in_buf=1048576)


class NativeCaptureClient:
    """Manages one ``classroom_media.exe --mode capture`` subprocess session."""

    supports_dual_stream = True

    def __init__(
        self,
        exe_path: Optional[str] = None,
        *,
        monitor_index: int = 0,
        max_width: int = 1920,
        max_height: int = 1080,
        fps: int = 15,
        bitrate_kbps: int = 2500,
        quality: int = 70,
        fmt: str = "h264",
        with_cursor: bool = True,
        primary_enabled: bool = True,
        compat_enabled: bool = False,
        compat_fps: int = 15,
        compat_quality: int = 60,
        compat_max_width: int = 0,
        compat_max_height: int = 0,
        on_h264: Optional[Callable[[NativeH264Packet], None]] = None,
        on_jpeg: Optional[Callable[[NativeJpegFrame], None]] = None,
        on_stats: Optional[Callable[[dict], None]] = None,
        process_factory: Callable = subprocess.Popen,
        pipe_factory: Optional[Callable[[str], object]] = None,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT,
        shutdown_wait: float = _DEFAULT_SHUTDOWN_WAIT,
        max_queue_size: int = _MAX_QUEUE_SIZE,
    ) -> None:
        fmt_norm = str(fmt or "h264").strip().lower()
        if fmt_norm not in ("h264", "jpeg"):
            raise ValueError(f"unsupported capture format: {fmt!r}")
        self._exe_path = str(exe_path or default_media_engine_path())
        self._monitor_index = max(-1, int(monitor_index))
        self._max_width = max(16, int(max_width))
        self._max_height = max(16, int(max_height))
        self._fps = max(1, min(120, int(fps)))
        self._bitrate_kbps = max(150, min(25000, int(bitrate_kbps)))
        self._quality = max(1, min(100, int(quality)))
        self._fmt = fmt_norm
        self._with_cursor = bool(with_cursor)
        self._primary_enabled = bool(primary_enabled)
        self._compat_enabled = bool(compat_enabled)
        self._compat_fps = max(1, min(120, int(compat_fps)))
        self._compat_quality = max(1, min(100, int(compat_quality)))
        cw = int(compat_max_width)
        ch = int(compat_max_height)
        self._compat_max_width = max(16, cw) if cw > 0 else 0
        self._compat_max_height = max(16, ch) if ch > 0 else 0

        self._on_h264 = on_h264
        self._on_jpeg = on_jpeg
        self._on_stats = on_stats
        self._process_factory = process_factory
        self._pipe_factory = pipe_factory or _default_capture_pipe_factory
        self._connect_timeout = max(0.2, float(connect_timeout))
        self._shutdown_wait = max(0.1, float(shutdown_wait))

        self._lock = threading.RLock()
        self._ctrl_lock = threading.Lock()
        self._stop = threading.Event()
        self._initial_stat_event = threading.Event()
        self._started = False
        self._closed = False
        self._ready = False
        self._error = ""
        self._stats: dict = {}

        self._h264_queue: queue.Queue = queue.Queue(maxsize=max(1, int(max_queue_size)))
        self._jpeg_queue: queue.Queue = queue.Queue(maxsize=max(1, int(max_queue_size)))

        self._pipe = None
        self._process = None
        self._reader: Optional[threading.Thread] = None

    @staticmethod
    def _new_pipe_name() -> str:
        return rf"\\.\pipe\classroom-capture-{os.getpid()}-{uuid.uuid4().hex}"

    @property
    def alive(self) -> bool:
        with self._lock:
            if not self._started or self._closed or self._error:
                return False
            if self._process is not None and self._process.poll() is not None:
                return False
            return True

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._ready and self.alive

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def stats(self) -> dict:
        with self._lock:
            out = dict(self._stats)
            if self._error and not out.get("error"):
                out["error"] = self._error
            return out

    def _build_args(self, pipe_name: str) -> list[str]:
        args = [
            self._exe_path,
            "--mode", "capture",
            "--pipe", pipe_name,
            "--server-pid", str(os.getpid()),
            "--monitor", str(self._monitor_index),
            "--max-width", str(self._max_width),
            "--max-height", str(self._max_height),
            "--fps", str(self._fps),
            "--bitrate-kbps", str(self._bitrate_kbps),
            "--quality", str(self._quality),
            "--format", self._fmt,
        ]
        if not self._with_cursor:
            args.append("--no-cursor")
        dual_non_default = (
            not self._primary_enabled
            or self._compat_enabled
            or self._compat_fps != 15
            or self._compat_quality != 60
            or self._compat_max_width > 0
            or self._compat_max_height > 0
        )
        if dual_non_default:
            args.extend(["--primary-enabled", "1" if self._primary_enabled else "0"])
            args.extend(["--compat-enabled", "1" if self._compat_enabled else "0"])
            if self._compat_enabled or self._compat_fps != 15:
                args.extend(["--compat-fps", str(self._compat_fps)])
            if self._compat_enabled or self._compat_quality != 60:
                args.extend(["--compat-quality", str(self._compat_quality)])
            if self._compat_max_width > 0:
                args.extend(["--compat-max-width", str(self._compat_max_width)])
            if self._compat_max_height > 0:
                args.extend(["--compat-max-height", str(self._compat_max_height)])
        return args

    def start(self) -> bool:
        with self._lock:
            if self._started:
                return not bool(self._error)
            if self._closed or self._error:
                return False

            pipe_name = self._new_pipe_name()
            try:
                pipe = self._pipe_factory(pipe_name)
            except Exception as exc:
                _logger.warning("native capture pipe create failed: %r", exc)
                self._set_error("native_capture_pipe_create_failed")
                return False

            args = self._build_args(pipe_name)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = self._process_factory(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
            except Exception as exc:
                _logger.warning("native capture spawn failed: %r", exc)
                try:
                    pipe.close()
                except Exception:
                    pass
                self._set_error("native_capture_process_start_failed")
                return False

            self._pipe = pipe
            self._process = proc

        accepted = False
        try:
            accepted = bool(pipe.accept(
                expected_client_pid=int(getattr(proc, "pid", 0) or 0),
                timeout=self._connect_timeout,
            ))
        except Exception as exc:
            _logger.warning("native capture pipe accept failed: %r", exc)
            accepted = False

        if not accepted:
            self._set_error("native_capture_pipe_accept_failed")
            self._cleanup_process_and_pipe()
            return False

        with self._lock:
            if self._closed or self._error:
                self._cleanup_process_and_pipe()
                return False
            self._started = True
            self._reader = threading.Thread(
                target=self._reader_loop,
                name="broadcast-native-capture-reader",
                daemon=True,
            )
            self._reader.start()

        self._initial_stat_event.wait(timeout=min(2.5, self._connect_timeout))
        with self._lock:
            if self._error or self._closed:
                self._cleanup_process_and_pipe()
                return False
            if self._process is not None and self._process.poll() is not None:
                self._set_error(f"process_exited:{self._process.poll()}")
                self._cleanup_process_and_pipe()
                return False
            return True

    def _send_ctrl(self, payload: dict) -> bool:
        with self._lock:
            if not self._started or self._closed or self._pipe is None:
                return False
            pipe = self._pipe
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        with self._ctrl_lock:
            try:
                return bool(pipe.write_tagged_frame(TAG_CTRL, raw, timeout=1.0))
            except Exception as exc:
                _logger.debug("native capture ctrl send failed: %r", exc)
                return False

    def request_keyframe(self) -> bool:
        return self._send_ctrl({"cmd": "keyframe"})

    def set_paused(self, paused: bool) -> bool:
        return self._send_ctrl({"cmd": "pause", "value": bool(paused)})

    def request_stats(self) -> bool:
        return self._send_ctrl({"cmd": "stats"})

    def reconfigure(
        self,
        *,
        max_width: Optional[int] = None,
        max_height: Optional[int] = None,
        fps: Optional[float] = None,
        bitrate_kbps: Optional[int] = None,
        quality: Optional[int] = None,
        monitor_index: Optional[int] = None,
        with_cursor: Optional[bool] = None,
        primary_enabled: Optional[bool] = None,
        compat_enabled: Optional[bool] = None,
        compat_fps: Optional[int] = None,
        compat_quality: Optional[int] = None,
        compat_max_width: Optional[int] = None,
        compat_max_height: Optional[int] = None,
    ) -> bool:
        cmd: dict = {"cmd": "reconfigure"}
        if max_width is not None:
            cmd["max_width"] = max(16, int(max_width))
        if max_height is not None:
            cmd["max_height"] = max(16, int(max_height))
        if fps is not None:
            cmd["fps"] = max(1.0, min(120.0, float(fps)))
        if bitrate_kbps is not None:
            cmd["bitrate_kbps"] = max(150, min(25000, int(bitrate_kbps)))
        if quality is not None:
            cmd["quality"] = max(1, min(100, int(quality)))
        if monitor_index is not None:
            cmd["monitor_index"] = max(-1, int(monitor_index))
        if with_cursor is not None:
            cmd["with_cursor"] = bool(with_cursor)
        if primary_enabled is not None:
            cmd["primary_enabled"] = bool(primary_enabled)
        if compat_enabled is not None:
            cmd["compat_enabled"] = bool(compat_enabled)
        if compat_fps is not None:
            cmd["compat_fps"] = max(1, min(120, int(compat_fps)))
        if compat_quality is not None:
            cmd["compat_quality"] = max(1, min(100, int(compat_quality)))
        if compat_max_width is not None:
            cmd["compat_max_width"] = max(16, int(compat_max_width))
        if compat_max_height is not None:
            cmd["compat_max_height"] = max(16, int(compat_max_height))
        if len(cmd) == 1:
            return True
        return self._send_ctrl(cmd)

    def read_h264(self, timeout: float = 0.5) -> Optional[NativeH264Packet]:
        try:
            return self._h264_queue.get(timeout=max(0.0, float(timeout)))
        except queue.Empty:
            return None

    def read_jpeg(self, timeout: float = 0.5) -> Optional[NativeJpegFrame]:
        try:
            return self._jpeg_queue.get(timeout=max(0.0, float(timeout)))
        except queue.Empty:
            return None

    def _enqueue_drop_oldest(self, q: queue.Queue, item) -> None:
        while True:
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    return

    def _reader_loop(self) -> None:
        while not self._stop.is_set():
            pipe = self._pipe
            if pipe is None:
                break
            try:
                status, tag, payload = pipe.read_tagged_frame(timeout=0.5)
            except Exception as exc:
                if not self._stop.is_set():
                    self._set_error(f"pipe_read_error:{exc}")
                break
            if status == "eof":
                if not self._stop.is_set():
                    with self._lock:
                        proc = self._process
                    rc = proc.poll() if proc is not None else None
                    self._set_error(f"pipe_eof:{rc}" if rc is not None else "pipe_eof")
                break
            if status != "ok":
                with self._lock:
                    proc = self._process
                if proc is not None and proc.poll() is not None:
                    if not self._stop.is_set():
                        self._set_error(f"process_exited:{proc.poll()}")
                    break
                continue
            if tag == TAG_CAPH:
                pkt = parse_caph_payload(payload)
                if pkt is None:
                    continue
                if self._on_h264 is not None:
                    try:
                        self._on_h264(pkt)
                    except Exception as exc:
                        _logger.debug("on_h264 callback error: %r", exc)
                else:
                    self._enqueue_drop_oldest(self._h264_queue, pkt)
            elif tag == TAG_JPEG:
                jpg = parse_jpeg_payload(payload)
                if jpg is None:
                    continue
                if self._on_jpeg is not None:
                    try:
                        self._on_jpeg(jpg)
                    except Exception as exc:
                        _logger.debug("on_jpeg callback error: %r", exc)
                else:
                    self._enqueue_drop_oldest(self._jpeg_queue, jpg)
            elif tag == TAG_STAT:
                try:
                    obj = json.loads(payload.decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                with self._lock:
                    self._stats = obj
                    self._ready = bool(obj.get("ready", False))
                    err = str(obj.get("error", "") or "")
                    if err and not self._ready:
                        self._error = err
                self._initial_stat_event.set()
                if self._on_stats is not None:
                    try:
                        self._on_stats(dict(obj))
                    except Exception:
                        pass

        self._initial_stat_event.set()

    def _set_error(self, message: str) -> None:
        with self._lock:
            if not self._error:
                self._error = str(message)
        self._initial_stat_event.set()

    def _cleanup_process_and_pipe(self) -> None:
        with self._lock:
            pipe = self._pipe
            proc = self._process
            self._pipe = None
            self._process = None

        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.wait(timeout=self._shutdown_wait)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            pipe = self._pipe
            reader = self._reader
            self._reader = None

        if pipe is not None:
            try:
                raw = b'{"cmd":"shutdown"}'
                with self._ctrl_lock:
                    pipe.write_tagged_frame(TAG_CTRL, raw, timeout=0.3)
            except Exception:
                pass
            try:
                pipe.close()
            except Exception:
                pass

        if reader is not None and reader.is_alive() and reader is not threading.current_thread():
            reader.join(timeout=1.5)

        self._cleanup_process_and_pipe()
