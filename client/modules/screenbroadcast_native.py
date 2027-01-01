"""Native C++20 D3D11 + Media Foundation H.264 renderer adapter (`classroom_media.exe`).

Implements the ``BroadcastRenderer`` protocol over an authenticated Windows Named Pipe
using 4CC-tagged frames (``H264``, ``CTRL``, ``STAT``, ``RPLY``) with overlapped I/O
so reads and writes run concurrently with ~0% idle CPU and zero dependency on
``av``, ``numpy``, ``PIL``, or ``pywin32``.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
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

from .screenbroadcast_renderer import RendererStats
from .screenbroadcast_stats import SlidingRate

_logger = logging.getLogger("client.screenbroadcast.native")

# 4CC tags in little-endian uint32 (matching native/media_engine/protocol_tags.hpp).
TAG_H264 = 0x34363248  # b"H264"
TAG_CTRL = 0x4C525443  # b"CTRL"
TAG_STAT = 0x54415453  # b"STAT"
TAG_RPLY = 0x594C5052  # b"RPLY"

FLAG_KEYFRAME = 0x01

_MAX_QUEUE_SIZE = 32
_MAX_TAGGED_PAYLOAD = 16 * 1024 * 1024
_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_SHUTDOWN_WAIT = 1.5
_STOP = object()


def default_media_engine_path() -> Path:
    """Return the expected path to the bundled ``classroom_media.exe`` binary."""
    return Path(__file__).resolve().parent.parent / "native" / "classroom_media.exe"


def _is_annexb_keyframe(header: dict, payload: bytes) -> bool:
    if header and bool(header.get("key", False)):
        return True
    if not payload or len(payload) < 4:
        return False
    mv = memoryview(payload)
    n = len(mv)
    i = 0
    while i + 3 < n:
        if mv[i] == 0 and mv[i + 1] == 0:
            if mv[i + 2] == 1:
                nal_idx = i + 3
                if nal_idx < n and (mv[nal_idx] & 0x1F) in (5, 7):
                    return True
                i = nal_idx + 1
                continue
            if i + 4 < n and mv[i + 2] == 0 and mv[i + 3] == 1:
                nal_idx = i + 4
                if nal_idx < n and (mv[nal_idx] & 0x1F) in (5, 7):
                    return True
                i = nal_idx + 1
                continue
        i += 1
    return False


def pack_tagged_frame(tag: int, payload: bytes) -> bytes:
    """Pack a single ``[4B LE tag][4B LE len][payload]`` frame."""
    return struct.pack("<II", int(tag), len(payload)) + payload


def pack_h264_payload(pts_us: int, is_keyframe: bool, annexb: bytes) -> bytes:
    """Pack ``[8B LE pts_us][1B flags][annexb]`` payload for an ``H264`` frame."""
    flags = FLAG_KEYFRAME if is_keyframe else 0
    return struct.pack("<QB", max(0, int(pts_us)), flags) + annexb


# ── Windows Authenticated Overlapped Named Pipe Server (pure ctypes) ──

if sys.platform == "win32":
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _PIPE_ACCESS_DUPLEX = 0x00000003
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
    _PIPE_TYPE_BYTE = 0x00000000
    _PIPE_READMODE_BYTE = 0x00000000
    _PIPE_WAIT = 0x00000000
    _PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
    _ERROR_IO_PENDING = 997
    _ERROR_PIPE_CONNECTED = 535
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _TOKEN_QUERY = 0x0008
    _TOKEN_USER = 1
    _TOKEN_INTEGRITY_LEVEL = 25
    _SDDL_REVISION_1 = 1

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    class _SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    _kernel32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    ]
    _kernel32.CreateNamedPipeW.restype = wintypes.HANDLE

    _kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    _kernel32.ConnectNamedPipe.restype = wintypes.BOOL

    _kernel32.GetNamedPipeClientProcessId.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG),
    ]
    _kernel32.GetNamedPipeClientProcessId.restype = wintypes.BOOL

    _kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR,
    ]
    _kernel32.CreateEventW.restype = wintypes.HANDLE

    _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.SetEvent.restype = wintypes.BOOL

    _kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.ResetEvent.restype = wintypes.BOOL

    _kernel32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
    ]
    _kernel32.WaitForMultipleObjects.restype = wintypes.DWORD

    _kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
    ]
    _kernel32.GetOverlappedResult.restype = wintypes.BOOL

    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL

    _kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.WriteFile.restype = wintypes.BOOL

    _kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _kernel32.CancelIoEx.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    _advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL

    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL

    _advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR),
    ]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    ]
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL


def _current_process_sids() -> tuple[str, str]:
    """Return (user_sid, integrity_sid) for the current process token."""
    if sys.platform != "win32":
        return "", ""
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(
        _kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token),
    ):
        return "", ""
    try:
        def _query_sid(info_class: int) -> str:
            needed = wintypes.DWORD(0)
            _advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                return ""
            buf = ctypes.create_string_buffer(needed.value)
            if not _advapi32.GetTokenInformation(
                token, info_class, buf, needed.value, ctypes.byref(needed),
            ):
                return ""
            info = ctypes.cast(buf, ctypes.POINTER(_SID_AND_ATTRIBUTES)).contents
            sid_ptr = wintypes.LPWSTR()
            if not _advapi32.ConvertSidToStringSidW(info.Sid, ctypes.byref(sid_ptr)):
                return ""
            try:
                return str(sid_ptr.value or "")
            finally:
                _kernel32.LocalFree(sid_ptr)

        return _query_sid(_TOKEN_USER), _query_sid(_TOKEN_INTEGRITY_LEVEL)
    finally:
        _kernel32.CloseHandle(token)


def _current_process_user_sid() -> str:
    return _current_process_sids()[0]


class _WinNamedPipeChannel:
    """Single-instance authenticated overlapped Windows Named Pipe server + channel."""

    def __init__(self, pipe_name: str, out_buf: int = 524288, in_buf: int = 65536) -> None:
        if sys.platform != "win32":
            raise OSError("Windows named pipes require win32")
        self.name = str(pipe_name)
        self._handle: Optional[int] = None
        self._stop_event = _kernel32.CreateEventW(None, True, False, None)
        self._read_event = _kernel32.CreateEventW(None, True, False, None)
        self._write_event = _kernel32.CreateEventW(None, True, False, None)
        self._lifecycle_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._active_ops = 0
        self._closed = False

        # Use default process-token DACL (sa_ptr=None) + PIPE_REJECT_REMOTE_CLIENTS +
        # FILE_FLAG_FIRST_PIPE_INSTANCE + strict GetNamedPipeClientProcessId validation.
        # Avoids D:P stripping restricted/AppContainer ACEs when parent and child share the same token.
        sa_ptr = None
        handle = _kernel32.CreateNamedPipeW(
            self.name,
            _PIPE_ACCESS_DUPLEX | _FILE_FLAG_OVERLAPPED | _FILE_FLAG_FIRST_PIPE_INSTANCE,
            _PIPE_TYPE_BYTE | _PIPE_READMODE_BYTE | _PIPE_WAIT | _PIPE_REJECT_REMOTE_CLIENTS,
            1,
            int(out_buf),
            int(in_buf),
            0,
            sa_ptr,
        )

        if not handle or handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            self._close_events()
            raise OSError(f"CreateNamedPipeW failed: winerr={err}")
        self._handle = int(handle)

    def _close_events(self) -> None:
        for attr in ("_stop_event", "_read_event", "_write_event"):
            ev = getattr(self, attr, None)
            if ev:
                _kernel32.CloseHandle(ev)
                setattr(self, attr, None)

    def _begin_op(self) -> Optional[int]:
        with self._lifecycle_lock:
            if self._closed or not self._handle:
                return None
            self._active_ops += 1
            return self._handle

    def _end_op(self) -> None:
        handle_to_close = None
        with self._lifecycle_lock:
            self._active_ops = max(0, self._active_ops - 1)
            if self._closed and self._active_ops == 0 and self._handle:
                handle_to_close = self._handle
                self._handle = None
        if handle_to_close:
            _kernel32.CloseHandle(handle_to_close)
            self._close_events()

    def _wait_ov(self, handle: int, ov: _OVERLAPPED, timeout_ms: int) -> tuple[bool, int]:
        arr = (wintypes.HANDLE * 2)(ov.hEvent, self._stop_event)
        wait_rc = _kernel32.WaitForMultipleObjects(2, arr, False, max(1, int(timeout_ms)))
        if wait_rc == _WAIT_OBJECT_0:
            transferred = wintypes.DWORD(0)
            if _kernel32.GetOverlappedResult(handle, ctypes.byref(ov), ctypes.byref(transferred), False):
                return True, int(transferred.value)
            return False, 0
        _kernel32.CancelIoEx(handle, ctypes.byref(ov))
        ignored = wintypes.DWORD(0)
        _kernel32.GetOverlappedResult(handle, ctypes.byref(ov), ctypes.byref(ignored), True)
        return False, 0

    def accept(self, *, expected_client_pid: int = 0, timeout: float = 5.0) -> bool:
        handle = self._begin_op()
        if not handle:
            return False
        try:
            _kernel32.ResetEvent(self._read_event)
            ov = _OVERLAPPED()
            ov.hEvent = self._read_event
            rc = _kernel32.ConnectNamedPipe(handle, ctypes.byref(ov))
            connected = False
            if rc:
                connected = True
            else:
                err = ctypes.get_last_error()
                if err == _ERROR_PIPE_CONNECTED:
                    connected = True
                elif err == _ERROR_IO_PENDING:
                    connected, _ = self._wait_ov(handle, ov, int(max(0.05, timeout) * 1000))
            if not connected:
                return False
            if expected_client_pid > 0:
                cpid = wintypes.ULONG(0)
                if not _kernel32.GetNamedPipeClientProcessId(handle, ctypes.byref(cpid)):
                    return False
                if int(cpid.value) != int(expected_client_pid):
                    _logger.warning(
                        "native media pipe rejected unexpected client pid=%s expected=%s",
                        cpid.value, expected_client_pid,
                    )
                    return False
            return True
        finally:
            self._end_op()

    def write_all(self, data: bytes, timeout: float = 5.0) -> bool:
        if not data:
            return True
        with self._write_lock:
            handle = self._begin_op()
            if not handle:
                return False
            try:
                deadline = time.monotonic() + max(0.05, float(timeout))
                buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
                sent = 0
                total = len(data)
                while sent < total:
                    if self._closed:
                        return False
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        return False
                    _kernel32.ResetEvent(self._write_event)
                    ov = _OVERLAPPED()
                    ov.hEvent = self._write_event
                    to_send = min(total - sent, 0x100000)
                    transferred = wintypes.DWORD(0)
                    ptr = ctypes.byref(buf, sent)
                    ok = _kernel32.WriteFile(
                        handle, ptr, to_send, ctypes.byref(transferred), ctypes.byref(ov),
                    )
                    if not ok:
                        err = ctypes.get_last_error()
                        if err != _ERROR_IO_PENDING:
                            return False
                        done, got = self._wait_ov(handle, ov, rem_ms)
                        if not done or got <= 0:
                            return False
                        sent += got
                    else:
                        got = int(transferred.value)
                        if got <= 0:
                            return False
                        sent += got
                return True
            finally:
                self._end_op()

    def read_exact(self, size: int, timeout: float = 1.0) -> Optional[bytes]:
        """Read exact `size` bytes. Returns bytes, b'' on timeout, or None on EOF/error."""
        if size <= 0:
            return b""
        with self._read_lock:
            handle = self._begin_op()
            if not handle:
                return None
            try:
                deadline = time.monotonic() + max(0.05, float(timeout))
                out = bytearray(size)
                got_total = 0
                while got_total < size:
                    if self._closed:
                        return None
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        return b"" if got_total == 0 else None
                    _kernel32.ResetEvent(self._read_event)
                    ov = _OVERLAPPED()
                    ov.hEvent = self._read_event
                    chunk_len = min(size - got_total, 0x100000)
                    chunk = (ctypes.c_char * chunk_len)()
                    transferred = wintypes.DWORD(0)
                    ok = _kernel32.ReadFile(
                        handle, chunk, chunk_len, ctypes.byref(transferred), ctypes.byref(ov),
                    )
                    if not ok:
                        err = ctypes.get_last_error()
                        if err != _ERROR_IO_PENDING:
                            return None
                        arr = (wintypes.HANDLE * 2)(ov.hEvent, self._stop_event)
                        wait_rc = _kernel32.WaitForMultipleObjects(2, arr, False, rem_ms)
                        if wait_rc == _WAIT_OBJECT_0:
                            if not _kernel32.GetOverlappedResult(
                                handle, ctypes.byref(ov), ctypes.byref(transferred), False,
                            ):
                                return None
                            n = int(transferred.value)
                        elif wait_rc == _WAIT_TIMEOUT:
                            _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                            ignored = wintypes.DWORD(0)
                            _kernel32.GetOverlappedResult(
                                handle, ctypes.byref(ov), ctypes.byref(ignored), True,
                            )
                            return b"" if got_total == 0 else None
                        else:
                            _kernel32.CancelIoEx(handle, ctypes.byref(ov))
                            ignored = wintypes.DWORD(0)
                            _kernel32.GetOverlappedResult(
                                handle, ctypes.byref(ov), ctypes.byref(ignored), True,
                            )
                            return None
                    else:
                        n = int(transferred.value)
                    if n <= 0:
                        return None
                    out[got_total:got_total + n] = chunk.raw[:n]
                    got_total += n
                return bytes(out)
            finally:
                self._end_op()

    def write_tagged_frame(self, tag: int, payload: bytes, timeout: float = 5.0) -> bool:
        return self.write_all(pack_tagged_frame(tag, payload), timeout=timeout)

    def read_tagged_frame(self, timeout: float = 1.0) -> tuple[str, int, bytes]:
        """Returns ('ok', tag, payload), ('timeout', 0, b''), or ('eof', 0, b'')."""
        hdr = self.read_exact(8, timeout=timeout)
        if hdr is None:
            return "eof", 0, b""
        if hdr == b"":
            return "timeout", 0, b""
        tag, length = struct.unpack("<II", hdr)
        if length > _MAX_TAGGED_PAYLOAD:
            return "eof", 0, b""
        if length == 0:
            return "ok", tag, b""
        body = self.read_exact(length, timeout=max(2.0, timeout))
        if body is None or len(body) != length:
            return "eof", 0, b""
        return "ok", tag, body

    def close(self) -> None:
        handle_to_close = None
        handle_to_cancel = None
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            if self._stop_event:
                _kernel32.SetEvent(self._stop_event)
            if self._handle:
                handle_to_cancel = self._handle
                if self._active_ops == 0:
                    handle_to_close = self._handle
                    self._handle = None
        if handle_to_cancel:
            _kernel32.CancelIoEx(handle_to_cancel, None)
        if handle_to_close:
            _kernel32.CloseHandle(handle_to_close)
            self._close_events()


class NativeMediaRenderer:
    """Native C++20 D3D11 + Media Foundation H.264 broadcast renderer."""

    def __init__(
        self,
        exe_path: Optional[str] = None,
        *,
        process_factory: Callable = subprocess.Popen,
        pipe_factory: Optional[Callable[[str], object]] = None,
        queue_size: int = _MAX_QUEUE_SIZE,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT,
        shutdown_wait: float = _DEFAULT_SHUTDOWN_WAIT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        queue_size = int(queue_size)
        if queue_size <= 0 or queue_size > _MAX_QUEUE_SIZE:
            raise ValueError(f"queue_size must be between 1 and {_MAX_QUEUE_SIZE}")
        self._exe_path = str(exe_path or default_media_engine_path())
        self._process_factory = process_factory
        self._pipe_factory = pipe_factory or _WinNamedPipeChannel
        self._connect_timeout = max(0.2, float(connect_timeout))
        self._shutdown_wait = max(0.1, float(shutdown_wait))
        self._clock = clock

        self._queue: queue.Queue = queue.Queue(maxsize=queue_size)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._initial_stat_event = threading.Event()
        self._closed = False
        self._started = False
        self._accepting = False
        self._error = ""

        # Status telemetry pushed by classroom_media.exe over STAT frames
        self._ready = False
        self._hardware_active = False
        self._decoder = "native_media"
        self._displayed_fps: Optional[float] = 0.0
        self._child_queue_depth = 0
        self._awaiting_keyframe = False
        self._dropped_frames = 0
        self._received_rate = SlidingRate()

        self._pipe = None
        self._process = None
        self._writer: Optional[threading.Thread] = None
        self._reader: Optional[threading.Thread] = None

        self._reply_lock = threading.Lock()
        self._next_reply_id = 0
        self._pending_replies: dict[int, queue.Queue] = {}

    @staticmethod
    def _new_pipe_name() -> str:
        return rf"\\.\pipe\classroom-media-{os.getpid()}-{uuid.uuid4().hex}"

    @property
    def vo_ready(self) -> bool:
        with self._lock:
            return self._ready and not self._closed and not bool(self._error)

    @property
    def engine_alive(self) -> bool:
        with self._lock:
            return self._started and not self._closed and not bool(self._error)

    @property
    def dropped_frames(self) -> int:
        with self._lock:
            return self._dropped_frames

    def start(self, parent_hwnd: int, width: int, height: int) -> bool:
        if not isinstance(parent_hwnd, int) or parent_hwnd < 0:
            raise ValueError("parent_hwnd must be a non-negative window handle")
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("renderer dimensions must be positive")
        with self._lock:
            if self._started:
                return not bool(self._error)
            if self._closed or self._error:
                return False

            pipe_name = self._new_pipe_name()
            try:
                pipe = self._pipe_factory(pipe_name)
            except Exception as exc:
                _logger.warning("native media pipe create failed: %r", exc)
                self._set_error("native_pipe_create_failed")
                return False

            args = [
                self._exe_path,
                "--pipe", pipe_name,
                "--parent-hwnd", str(int(parent_hwnd)),
                "--width", str(int(width)),
                "--height", str(int(height)),
                "--server-pid", str(os.getpid()),
            ]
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
                _logger.warning("native media spawn failed: %r", exc)
                try:
                    pipe.close()
                except Exception:
                    pass
                self._set_error("native_process_start_failed")
                return False

            self._pipe = pipe
            self._process = proc

        # Accept outside lock so close() can cancel accept cleanly if needed.
        accepted = False
        try:
            accepted = bool(pipe.accept(
                expected_client_pid=int(getattr(proc, "pid", 0) or 0),
                timeout=self._connect_timeout,
            ))
        except Exception as exc:
            _logger.warning("native media pipe accept failed: %r", exc)
            accepted = False

        if not accepted:
            self._set_error("native_pipe_accept_failed")
            self._cleanup_process_and_pipe()
            return False

        with self._lock:
            if self._closed or self._error:
                self._cleanup_process_and_pipe()
                return False
            self._started = True
            self._accepting = True
            self._writer = threading.Thread(
                target=self._writer_loop,
                name="broadcast-native-writer",
                daemon=True,
            )
            self._reader = threading.Thread(
                target=self._reader_loop,
                name="broadcast-native-reader",
                daemon=True,
            )
            self._writer.start()
            self._reader.start()

        # Wait briefly for initial STAT handshake confirming D3D11 + MFT init.
        self._initial_stat_event.wait(timeout=min(2.0, self._connect_timeout))
        with self._lock:
            if self._error or self._closed:
                return False
            if self._process is not None and self._process.poll() is not None:
                self._set_error(f"process_exited:{self._process.poll()}")
                return False
            return True

    def push_h264(self, header: dict, payload: bytes) -> bool:
        frame = bytes(payload)
        if not frame:
            return True
        is_key = _is_annexb_keyframe(header, frame)
        ts_ms = int((header or {}).get("ts", 0) or 0)
        pts_us = ts_ms * 1000 if ts_ms > 0 else int(self._clock() * 1_000_000)

        with self._lock:
            if not self._accepting or self._closed or self._error:
                return False
            if self._process is not None:
                rc = self._process.poll()
                if rc is not None:
                    self._set_error(f"process_exited:{rc}")
                    return False
            if self._awaiting_keyframe:
                if not is_key:
                    self._dropped_frames += 1
                    return True
                self._awaiting_keyframe = False

            item = (pts_us, is_key, frame)
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                drained = 0
                while True:
                    try:
                        old = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if old is _STOP:
                        try:
                            self._queue.put_nowait(_STOP)
                        except queue.Full:
                            pass
                        return False
                    self._queue.task_done()
                    drained += 1
                self._dropped_frames += drained
                if is_key:
                    self._awaiting_keyframe = False
                    try:
                        self._queue.put_nowait(item)
                    except queue.Full:
                        self._dropped_frames += 1
                        self._awaiting_keyframe = True
                else:
                    self._dropped_frames += 1
                    self._awaiting_keyframe = True
            self._received_rate.mark(now=self._clock())
            return True

    def _send_ctrl(self, obj: dict, timeout: float = 2.0) -> bool:
        with self._lock:
            if self._closed or self._error or not self._started or self._pipe is None:
                return False
            pipe = self._pipe
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            ok = bool(pipe.write_tagged_frame(TAG_CTRL, data, timeout=timeout))
        except Exception:
            ok = False
        if not ok and obj.get("cmd") != "shutdown":
            self._set_error("native_ctrl_write_failed")
        return ok

    def set_paused(self, value: bool) -> None:
        self._send_ctrl({"cmd": "pause", "value": bool(value)})

    def resize(self, width: int, height: int) -> bool:
        w = max(2, int(width))
        h = max(2, int(height))
        return self._send_ctrl({"cmd": "resize", "w": w, "h": h}, timeout=0.5)

    def set_visible(self, visible: bool) -> bool:
        return self._send_ctrl({"cmd": "visible", "value": bool(visible)}, timeout=0.5)

    def request_stats(self) -> bool:
        return self._send_ctrl({"cmd": "stats"})

    def screenshot(self, path: str, timeout: float = 5.0) -> bool:
        target = Path(path)
        try:
            if target.exists():
                target.unlink()
        except OSError:
            return False

        with self._reply_lock:
            self._next_reply_id += 1
            req_id = self._next_reply_id
            reply_q: queue.Queue = queue.Queue(maxsize=1)
            self._pending_replies[req_id] = reply_q

        try:
            if not self._send_ctrl(
                {"cmd": "screenshot", "id": req_id, "path": str(target)},
                timeout=min(2.0, timeout),
            ):
                return False
            try:
                reply = reply_q.get(timeout=max(0.1, float(timeout)))
            except queue.Empty:
                return False
            return bool(isinstance(reply, dict) and reply.get("ok")) and target.is_file()
        finally:
            with self._reply_lock:
                self._pending_replies.pop(req_id, None)

    def stats(self) -> RendererStats:
        with self._lock:
            now = self._clock()
            if self._decoder == "mft_d3d11":
                name = "native_d3d11"
            elif self._decoder == "mft_sw":
                name = "native_mft_sw"
            else:
                name = "native_media"
            # Both mft_d3d11 (D3D11VA) and mft_sw (SIMD MFT + D3D11 VideoProcessor)
            # render inside the native D3D11 child process without Python PyAV.
            native_active = bool(
                (self._hardware_active or self._decoder == "mft_sw")
                and not self._error
            )
            return RendererStats(
                renderer=name,
                hardware_active=native_active,
                received_fps=self._received_rate.snapshot(now=now),
                displayed_fps=self._displayed_fps,
                queue_depth=self._queue.qsize() + self._child_queue_depth,
                error=self._error,
            )

    def _writer_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                proc = self._process
                if proc is not None and proc.poll() is not None:
                    self._set_error(f"process_exited:{proc.poll()}")
                    return
                continue
            if item is _STOP:
                self._queue.task_done()
                return
            try:
                pts_us, is_key, annexb = item
                pipe = self._pipe
                if pipe is None:
                    raise BrokenPipeError("pipe closed")
                payload = pack_h264_payload(pts_us, is_key, annexb)
                if not pipe.write_tagged_frame(TAG_H264, payload, timeout=3.0):
                    raise BrokenPipeError("pipe write failed")
            except Exception as exc:
                if not self._stop.is_set() and not self._closed:
                    proc = self._process
                    rc = None if proc is None else proc.poll()
                    reason = f"process_exited:{rc}" if rc is not None else "pipe_write_failed"
                    _logger.warning("native media H264 write failed: reason=%s err=%r", reason, exc)
                    self._set_error(reason)
                return
            finally:
                self._queue.task_done()

    def _reader_loop(self) -> None:
        while not self._stop.is_set():
            pipe = self._pipe
            if pipe is None:
                return
            try:
                status, tag, payload = pipe.read_tagged_frame(timeout=0.5)
            except Exception:
                status, tag, payload = "eof", 0, b""

            if status == "timeout":
                proc = self._process
                if proc is not None and proc.poll() is not None:
                    self._set_error(f"process_exited:{proc.poll()}")
                    return
                continue
            if status != "ok":
                if not self._stop.is_set() and not self._closed:
                    proc = self._process
                    rc = None if proc is None else proc.poll()
                    reason = f"process_exited:{rc}" if rc is not None else "native_pipe_closed"
                    self._set_error(reason)
                return

            try:
                msg = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict):
                continue

            if tag == TAG_STAT:
                with self._lock:
                    self._ready = bool(msg.get("ready", self._ready))
                    self._hardware_active = bool(msg.get("hw_active", self._hardware_active))
                    dec = str(msg.get("decoder", "") or "").strip()
                    if dec:
                        self._decoder = dec
                    dfps = msg.get("displayed_fps")
                    if isinstance(dfps, (int, float)):
                        self._displayed_fps = float(dfps)
                    qdepth = msg.get("queue_depth")
                    if isinstance(qdepth, int):
                        self._child_queue_depth = max(0, qdepth)
                    err = str(msg.get("error", "") or "").strip()
                    if err:
                        self._set_error(err)
                self._initial_stat_event.set()
            elif tag == TAG_RPLY:
                req_id = msg.get("id")
                if isinstance(req_id, int):
                    with self._reply_lock:
                        q = self._pending_replies.get(req_id)
                    if q is not None:
                        try:
                            q.put_nowait(msg)
                        except queue.Full:
                            pass

    def _set_error(self, reason: str) -> None:
        with self._lock:
            if not self._error:
                self._error = str(reason)
            self._accepting = False
            self._hardware_active = False
            self._ready = False
            self._stop.set()
        self._initial_stat_event.set()
        # Wake any waiting screenshot callers immediately.
        with self._reply_lock:
            for q in self._pending_replies.values():
                try:
                    q.put_nowait({"ok": False, "error": reason})
                except queue.Full:
                    pass

    def _cleanup_process_and_pipe(self) -> None:
        with self._lock:
            pipe, self._pipe = self._pipe, None
            proc, self._process = self._process, None

        if pipe is not None and proc is not None and proc.poll() is None:
            try:
                shut = b'{"cmd":"shutdown"}'
                pipe.write_tagged_frame(TAG_CTRL, shut, timeout=0.3)
            except Exception:
                pass

        if proc is not None:
            try:
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=self._shutdown_wait)
                    except (subprocess.TimeoutExpired, TimeoutError):
                        proc.terminate()
                        try:
                            proc.wait(timeout=0.5)
                        except (subprocess.TimeoutExpired, TimeoutError):
                            proc.kill()
                            proc.wait(timeout=0.5)
            except Exception:
                pass

        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._accepting = False
            self._hardware_active = False
            self._ready = False
            self._stop.set()
            try:
                self._queue.put_nowait(_STOP)
            except queue.Full:
                pass
        self._initial_stat_event.set()
        self._cleanup_process_and_pipe()

        current = threading.current_thread()
        for thr in (self._writer, self._reader):
            if thr is not None and thr is not current and thr.is_alive():
                thr.join(timeout=1.0)
