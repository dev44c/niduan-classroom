"""Session 0 Native Service Gateway Connector.

Connects user-session ``main_new.py`` to the persistent Session 0 C++ service
(``classroom_service.exe``) over an authenticated full-duplex overlapped Windows
Named Pipe (``\\\\.\\pipe\\ClassroomControl_Gateway``).

Why this exists:
- ``classroom_service.exe`` lives in Session 0 as LocalSystem and holds the single
  persistent WebSocket (remote + local), WebRTC PeerConnection, VNC tunnel, and
  ScreenWatch stream across Windows desktop <-> Winlogon transitions (logout,
  login, Win+L, UAC, Fast User Switching) with zero reconnect stall.
- ``main_new.py`` runs in the interactive user session for business modules
  (NetGuard, Classroom, Chat, Exam, FileTransfer, AppPolicy, StudentToolbar,
  ScreenBroadcast, Cinema, etc.) and shares the Session 0 WebSocket through this
  gateway without competing for ``device_id``.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import ctypes.wintypes as wintypes
import json
import logging
import math
import os
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .targeted_transport import BindingUnavailable, ChannelBinding, failure

logger = logging.getLogger("client.gateway_connector")

DEFAULT_GATEWAY_PIPE = r"\\.\pipe\ClassroomControl_Gateway"
TAG_GW_JS = int.from_bytes(b"GWJS", "little")
TAG_GW_BI = int.from_bytes(b"GWBI", "little")
MAX_GATEWAY_FRAME = 16 * 1024 * 1024

if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_FLAG_OVERLAPPED = 0x40000000
    SECURITY_SQOS_PRESENT = 0x00100000
    SECURITY_ANONYMOUS = 0x00000000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_IO_PENDING = 997
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 0x00000102
    INFINITE = 0xFFFFFFFF

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _k32.WaitNamedPipeW.restype = wintypes.BOOL
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.SetEvent.argtypes = [wintypes.HANDLE]
    _k32.SetEvent.restype = wintypes.BOOL
    _k32.ResetEvent.argtypes = [wintypes.HANDLE]
    _k32.ResetEvent.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED),
    ]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED),
    ]
    _k32.WriteFile.restype = wintypes.BOOL
    _k32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
    ]
    _k32.GetOverlappedResult.restype = wintypes.BOOL
    _k32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
    ]
    _k32.WaitForMultipleObjects.restype = wintypes.DWORD
    _k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    _k32.CancelIoEx.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _k32.PeekNamedPipe.restype = wintypes.BOOL
    _k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenMutexW.restype = wintypes.HANDLE
    _k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.ProcessIdToSessionId.restype = wintypes.BOOL


def _pid_session_id(pid: int) -> Optional[int]:
    if sys.platform != "win32" or pid <= 0:
        return None
    sid = wintypes.DWORD(0)
    if _k32.ProcessIdToSessionId(wintypes.DWORD(pid), ctypes.byref(sid)):
        return int(sid.value)
    return None


class OverlappedPipeClient:
    """Thread-safe full-duplex overlapped Windows Named Pipe channel."""

    def __init__(self, handle: int):
        self._handle: int = handle
        self._stop_event: int = _k32.CreateEventW(None, True, False, None)
        self._closed = False
        self._close_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        return not self._closed and self._handle not in (0, INVALID_HANDLE_VALUE)

    def close(self) -> None:
        stop_ev = 0
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            stop_ev = self._stop_event
            if stop_ev:
                _k32.SetEvent(stop_ev)
            if self._handle not in (0, INVALID_HANDLE_VALUE):
                _k32.CancelIoEx(self._handle, None)
                _k32.CloseHandle(self._handle)
                self._handle = INVALID_HANDLE_VALUE
        # Wait for any in-flight overlapped WaitForMultipleObjects to exit before closing stop_event.
        with self._read_lock:
            pass
        with self._write_lock:
            pass
        with self._close_lock:
            if self._stop_event:
                _k32.CloseHandle(self._stop_event)
                self._stop_event = 0

    def _wait_overlapped(self, ov: "_OVERLAPPED", timeout_ms: int) -> Optional[int]:
        handles = (wintypes.HANDLE * 2)(ov.hEvent, self._stop_event)
        rc = _k32.WaitForMultipleObjects(2, handles, False, timeout_ms)
        if rc == WAIT_OBJECT_0:
            transferred = wintypes.DWORD(0)
            if not _k32.GetOverlappedResult(self._handle, ctypes.byref(ov), ctypes.byref(transferred), False):
                return None
            return int(transferred.value)
        if self._handle not in (0, INVALID_HANDLE_VALUE):
            _k32.CancelIoEx(self._handle, ctypes.byref(ov))
            ignored = wintypes.DWORD(0)
            _k32.GetOverlappedResult(self._handle, ctypes.byref(ov), ctypes.byref(ignored), True)
        return None

    def read_exact(self, size: int, timeout_ms: int = 5000) -> Optional[bytes]:
        if size == 0:
            return b""
        with self._read_lock:
            if not self.is_open:
                return None
            ev = _k32.CreateEventW(None, True, False, None)
            if not ev:
                return None
            try:
                buf = bytearray(size)
                got = 0
                deadline = time.monotonic() + (timeout_ms / 1000.0)
                while got < size:
                    if not self.is_open:
                        return None
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        return None
                    _k32.ResetEvent(ev)
                    ov = _OVERLAPPED()
                    ov.hEvent = ev
                    chunk = min(size - got, 1024 * 1024)
                    tmp = (ctypes.c_char * chunk)()
                    transferred = wintypes.DWORD(0)
                    ok = _k32.ReadFile(self._handle, tmp, chunk, ctypes.byref(transferred), ctypes.byref(ov))
                    if not ok:
                        err = ctypes.get_last_error()
                        if err != ERROR_IO_PENDING:
                            return None
                        got_now = self._wait_overlapped(ov, rem_ms)
                        if got_now is None or got_now == 0:
                            return None
                    else:
                        got_now = int(transferred.value)
                        if got_now == 0:
                            return None
                    buf[got:got + got_now] = tmp.raw[:got_now]
                    got += got_now
                return bytes(buf)
            finally:
                _k32.CloseHandle(ev)

    def write_all(self, data: bytes, timeout_ms: int = 5000) -> bool:
        if not data:
            return True
        with self._write_lock:
            if not self.is_open:
                return False
            ev = _k32.CreateEventW(None, True, False, None)
            if not ev:
                return False
            try:
                sent = 0
                total = len(data)
                deadline = time.monotonic() + (timeout_ms / 1000.0)
                while sent < total:
                    if not self.is_open:
                        return False
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        return False
                    _k32.ResetEvent(ev)
                    ov = _OVERLAPPED()
                    ov.hEvent = ev
                    view = data[sent:sent + min(total - sent, 1024 * 1024)]
                    transferred = wintypes.DWORD(0)
                    ok = _k32.WriteFile(
                        self._handle, view, len(view), ctypes.byref(transferred), ctypes.byref(ov)
                    )
                    if not ok:
                        err = ctypes.get_last_error()
                        if err != ERROR_IO_PENDING:
                            return False
                        wrote = self._wait_overlapped(ov, rem_ms)
                        if wrote is None or wrote == 0:
                            return False
                    else:
                        wrote = int(transferred.value)
                        if wrote == 0:
                            return False
                    sent += wrote
                return True
            finally:
                _k32.CloseHandle(ev)

    def read_tagged_frame(self, timeout_ms: int = 1000) -> Optional[tuple[int, bytes]]:
        hdr = self.read_exact(8, timeout_ms=timeout_ms)
        if hdr is None:
            return None
        tag, length = struct.unpack("<II", hdr)
        if length > MAX_GATEWAY_FRAME:
            return None
        if length == 0:
            return tag, b""
        payload = self.read_exact(length, timeout_ms=max(timeout_ms, 5000))
        if payload is None:
            return None
        return tag, payload

    def write_tagged_frame(self, tag: int, payload: bytes, timeout_ms: int = 3000) -> bool:
        frame = struct.pack("<II", tag, len(payload)) + payload
        return self.write_all(frame, timeout_ms=timeout_ms)

    def is_pipe_alive(self) -> bool:
        if not self.is_open:
            return False
        avail = wintypes.DWORD(0)
        return bool(_k32.PeekNamedPipe(self._handle, None, 0, None, ctypes.byref(avail), None))


def connect_gateway_pipe(pipe_name: str = DEFAULT_GATEWAY_PIPE, timeout_ms: int = 2000) -> Optional[OverlappedPipeClient]:
    """Connects to the local Session 0 Gateway Named Pipe if running."""
    if sys.platform != "win32":
        return None
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while True:
        h = _k32.CreateFileW(
            pipe_name,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS,
            None,
        )
        if h not in (0, INVALID_HANDLE_VALUE):
            return OverlappedPipeClient(h)
        rem_ms = int((deadline - time.monotonic()) * 1000)
        if rem_ms <= 0:
            return None
        _k32.WaitNamedPipeW(pipe_name, min(rem_ms, 200))
        time.sleep(0.05)


def is_native_service_mutex_held() -> bool:
    """Checks whether ``classroom_service.exe`` holds its single-instance mutex (zero pipe side effects)."""
    if sys.platform != "win32":
        return False
    SYNCHRONIZE = 0x00100000
    for name in ("Global\\ClassroomControl_NativeService_Mutex",
                 "Local\\ClassroomControl_NativeService_Mutex"):
        h = _k32.OpenMutexW(SYNCHRONIZE, False, name)
        if h:
            _k32.CloseHandle(h)
            return True
    return False


def is_gateway_pipe_reachable(pipe_name: str = DEFAULT_GATEWAY_PIPE, timeout_ms: int = 200) -> bool:
    if sys.platform != "win32":
        return False
    if _k32.WaitNamedPipeW(pipe_name, timeout_ms):
        return True
    # ERROR_SEM_TIMEOUT (121) means the pipe exists (currently busy with an active worker).
    if ctypes.get_last_error() == 121:
        return True
    if pipe_name == DEFAULT_GATEWAY_PIPE and is_native_service_mutex_held():
        return True
    return False


def ensure_native_service_started(
    base_dir: Path,
    *,
    pipe_name: str = DEFAULT_GATEWAY_PIPE,
    comm_secret: str = "",
    device_id: str = "",
    wait_ms: int = 2500,
) -> bool:
    """Ensures ``client/native/classroom_service.exe`` is running in gateway daemon mode.

    Used automatically by ``main_new.py`` when launched standalone (e.g. ``start_client.bat``)
    without ``watchdog.py`` having already started the Session 0 daemon.
    Safe to call concurrently: ``classroom_service.exe`` enforces a single-instance mutex.
    """
    if sys.platform != "win32":
        return False
    if os.environ.get("CLASSROOM_DISABLE_NATIVE_SERVICE", "").strip() == "1":
        return False
    if is_native_service_mutex_held() or is_gateway_pipe_reachable(pipe_name, timeout_ms=100):
        return True

    # Safety guard for pre-reboot OTA: if launched by a Session 0 watchdog service (e.g. an older
    # watchdog still in memory before reboot), wait briefly for Session 0 to bring up the gateway,
    # and NEVER spawn classroom_service.exe inside a user session (Session > 0) where logout would
    # kill it and drop the persistent WebSocket/WebRTC connection!
    wd_pid_raw = os.environ.get("CLASSROOM_WATCHDOG_PID", "").strip()
    if wd_pid_raw.isdigit():
        wd_sid = _pid_session_id(int(wd_pid_raw))
        my_sid = _pid_session_id(os.getpid())
        if wd_sid == 0 and my_sid is not None and my_sid > 0:
            wait_deadline = time.monotonic() + min(wait_ms, 1500) / 1000.0
            while time.monotonic() < wait_deadline:
                if is_native_service_mutex_held() or is_gateway_pipe_reachable(pipe_name, timeout_ms=100):
                    return True
                time.sleep(0.05)
            logger.warning(
                "Session 0 watchdog (PID=%s) has not started classroom_service.exe yet; "
                "refusing to trap gateway inside user session %s (falling back to Python WS)",
                wd_pid_raw, my_sid,
            )
            return False

    svc_exe = base_dir / "client" / "native" / "classroom_service.exe"
    if not svc_exe.is_file():
        return False

    cfg_path = base_dir / "client_config.yaml"
    argv = [str(svc_exe), "--daemon", "--gateway", "--gateway-pipe", pipe_name]
    if cfg_path.is_file():
        argv.extend(["--config", str(cfg_path)])
    if device_id:
        argv.extend(["--device-id", device_id])

    env = os.environ.copy()
    if comm_secret:
        env["CLASSROOM_COMM_SECRET"] = comm_secret

    try:
        subprocess.Popen(
            argv,
            cwd=str(base_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
    except Exception as exc:
        logger.warning("Failed to auto-spawn classroom_service.exe: %s", exc)
        return False

    deadline = time.monotonic() + (wait_ms / 1000.0)
    while time.monotonic() < deadline:
        if is_native_service_mutex_held() or is_gateway_pipe_reachable(pipe_name, timeout_ms=100):
            return True
        time.sleep(0.05)
    return is_native_service_mutex_held() or is_gateway_pipe_reachable(pipe_name, timeout_ms=100)


class GatewayOriginConnector:
    """ServerConnector-compatible adapter backed by a shared Session 0 GatewayClient."""

    def __init__(self, client: "GatewayClient", origin: str, url: str = "", config: Any = None):
        self._client = client
        self.origin = origin
        self._url_override = url
        self.config = config
        self._connected = False
        self._running = False
        self._connection_generation = 0
        self._channel_token: Optional[object] = None
        self._session_token: Optional[object] = None
        self._handlers: Dict[str, Callable] = {}
        self._binary_handlers: Dict[str, Callable] = {}
        self._status_providers: Dict[str, Callable[[], dict]] = {}
        self._status_cache: Dict[str, dict] = {}
        self._pending_requests: Dict[str, concurrent.futures.Future] = {}
        self._pending_lock = threading.Lock()
        self.on_connected: Optional[Callable] = None
        self.on_disconnected: Optional[Callable] = None
        self.on_error: Optional[Callable[[str], None]] = None

    @property
    def connected(self) -> bool:
        return self._connected and self._client.pipe_connected

    def register_handler(self, msg_type: str, handler: Callable) -> None:
        self._handlers[msg_type] = handler

    def register_binary_frame_handler(self, module: str, handler: Callable) -> None:
        if module and callable(handler):
            self._binary_handlers[module] = handler

    def register_status_provider(self, module: str, provider: Callable[[], dict]) -> None:
        if module and callable(provider):
            self._status_providers[module] = provider

    def set_comm_secret(self, comm_secret: str) -> None:
        self._client.update_comm_secret(comm_secret)

    def reload_comm_secret(self, new_secret: str) -> None:
        self._client.update_comm_secret(new_secret)

    def update_url_override(self, new_url: Optional[str]) -> None:
        self._url_override = new_url or ""

    def start(self) -> None:
        self._running = True
        self._client.start()

    def stop(self) -> None:
        self._running = False
        self._set_origin_connected(False, self._url_override)
        if self.origin == "remote":
            self._client.stop()

    def _set_origin_connected(self, is_conn: bool, url: str) -> None:
        if url:
            self._url_override = url
        prev = self._connected
        self._connected = bool(is_conn)
        if is_conn and not prev:
            self._connection_generation += 1
            self._channel_token = object()
            self._session_token = object()
            cb = self.on_connected
            if cb:
                threading.Thread(target=self._safe_invoke, args=(cb,), daemon=True).start()
        elif not is_conn and prev:
            self._channel_token = None
            self._session_token = None
            self._fail_pending("disconnected")
            cb = self.on_disconnected
            if cb:
                threading.Thread(target=self._safe_invoke, args=(cb,), daemon=True).start()

    @staticmethod
    def _safe_invoke(cb: Callable) -> None:
        try:
            cb()
        except Exception as exc:
            logger.warning("gateway connector callback error: %s", exc, exc_info=True)

    def _fail_pending(self, reason: str) -> None:
        with self._pending_lock:
            pending = list(self._pending_requests.values())
            self._pending_requests.clear()
        for fut in pending:
            if not fut.done():
                fut.set_result({"ok": False, "error": reason})

    def _resolve_pending(self, request_id: str, msg: dict) -> bool:
        with self._pending_lock:
            fut = self._pending_requests.pop(request_id, None)
        if fut is not None:
            if not fut.done():
                fut.set_result(msg)
            return True
        return False

    def _dispatch_inbound(self, msg: dict) -> Optional[dict]:
        req_id = str(msg.get("request_id", "") or "")
        if req_id and self._resolve_pending(req_id, msg):
            return None

        msg_type = str(msg.get("type", "") or "")
        handler = self._handlers.get(msg_type)
        if not handler:
            return None
        payload = dict(msg)
        payload["__origin__"] = self.origin
        try:
            payload["__channel__"] = self.capture_channel()
        except Exception:
            payload["__channel__"] = None
        payload.pop("__binding__", None)
        res = handler(payload)
        if asyncio.iscoroutine(res):
            res = asyncio.run(res)
        return res if isinstance(res, dict) else None

    def _dispatch_binary(self, header: dict, payload: bytes) -> None:
        mod = str(header.get("module", "") or "")
        if not mod:
            t = str(header.get("type", "") or "")
            if t.startswith("broadcast_") or t == "broadcast":
                mod = "screenbroadcast"
        handler = self._binary_handlers.get(mod)
        if not handler:
            return
        try:
            res = handler(header, payload)
            if asyncio.iscoroutine(res):
                asyncio.run(res)
        except Exception as exc:
            logger.warning("gateway binary handler error (module=%s): %s", mod, exc)

    def send_sync(self, message: dict) -> None:
        if not isinstance(message, dict):
            return
        self._client.send_ws(self.origin, message)

    def send_event(self, module: str, action: str, data: Optional[dict] = None) -> bool:
        return self._client.send_ws(
            self.origin,
            {"type": "event", "module": module, "action": action, "data": data or {}},
        )

    def send_binary_frame(self, header: dict, payload: bytes) -> bool:
        if not self.connected:
            return False
        return self._client.send_binary(self.origin, header, payload)

    def request_sync(self, message: dict, timeout: float = 30.0) -> dict:
        if not self.connected:
            return {"ok": False, "error": "not connected"}
        req_id = str(uuid.uuid4())
        wire = dict(message)
        wire["request_id"] = req_id
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self._pending_lock:
            self._pending_requests[req_id] = fut
        if not self._client.send_ws(self.origin, wire):
            with self._pending_lock:
                self._pending_requests.pop(req_id, None)
            return {"ok": False, "error": "gateway send failed"}
        try:
            res = fut.result(timeout=float(timeout))
            return res if isinstance(res, dict) else {"ok": False, "error": "invalid response"}
        except concurrent.futures.TimeoutError:
            with self._pending_lock:
                self._pending_requests.pop(req_id, None)
            return {"ok": False, "error": "timeout or disconnected"}

    def capture_channel(self) -> ChannelBinding:
        if not self.connected or self._channel_token is None or self._session_token is None:
            raise BindingUnavailable("connection_unavailable")
        return ChannelBinding(
            self.origin, self._connection_generation, self,
            self._channel_token, self._session_token, None,
        )

    def channel_is_current(self, binding) -> bool:
        return (
            isinstance(binding, ChannelBinding)
            and binding._owner is self
            and binding.origin == self.origin
            and binding.generation == self._connection_generation
            and self._running
            and self.connected
            and binding._socket is self._channel_token
            and binding._session is self._session_token
            and binding._socket is not None
        )

    def request_bound_sync(self, binding, message: dict, *, timeout: float, guard) -> dict:
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            return failure("invalid_timeout")
        if not self.channel_is_current(binding) or not guard():
            return failure("binding_expired")
        if not isinstance(message, dict):
            return failure("invalid_message")
        try:
            serialized = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            snapshot = json.loads(serialized)
        except Exception:
            return failure("invalid_message")

        req_id = str(uuid.uuid4())
        snapshot["request_id"] = req_id
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self._pending_lock:
            if len(self._pending_requests) >= 64:
                return failure("too_many_pending_requests")
            self._pending_requests[req_id] = fut

        if not (self.channel_is_current(binding) and guard()):
            with self._pending_lock:
                self._pending_requests.pop(req_id, None)
            return failure("binding_expired")

        if not self._client.send_ws(self.origin, snapshot):
            with self._pending_lock:
                self._pending_requests.pop(req_id, None)
            return failure("transport_error", "not_sent")

        try:
            res = fut.result(timeout=float(timeout))
        except concurrent.futures.TimeoutError:
            with self._pending_lock:
                self._pending_requests.pop(req_id, None)
            return failure("request_timeout", "unknown")

        if not (self.channel_is_current(binding) and guard()):
            return failure("binding_expired", "unknown")
        if not isinstance(res, dict):
            return failure("invalid_response", "unknown")
        return {"ok": True, "delivery": "acknowledged", "response": res}

    def report_status(self, module: str, status: dict) -> None:
        if not module or not isinstance(status, dict):
            return
        self._status_cache[module] = status
        self.send_sync({"type": "status_report", "module": module, "data": status})

    def report_config(self, module: str, config: dict) -> None:
        self.send_sync({"type": "config_report", "module": module, "data": config})

    def emit_all_statuses(self) -> None:
        if not self.connected:
            return
        for mod, provider in list(self._status_providers.items()):
            try:
                st = provider()
                if isinstance(st, dict):
                    self.report_status(mod, st)
            except Exception as exc:
                logger.debug("gateway status provider failed (%s): %s", mod, exc)


class GatewayClient:
    """Manages the persistent Named Pipe connection from ``main_new.py`` to ``classroom_service.exe``."""

    def __init__(
        self,
        pipe_name: str = DEFAULT_GATEWAY_PIPE,
        *,
        on_local_discovered: Optional[Callable[[str], None]] = None,
        status_interval_sec: float = 60.0,
        config: Any = None,
    ):
        self._pipe_name = pipe_name or DEFAULT_GATEWAY_PIPE
        self._on_local_discovered = on_local_discovered
        self._status_interval_sec = max(10.0, float(status_interval_sec))
        self._config = config
        self._stop = threading.Event()
        self._pipe_lock = threading.Lock()
        self._pipe: Optional[OverlappedPipeClient] = None
        self._comm_secret: str = ""
        self._thread: Optional[threading.Thread] = None
        self._status_thread: Optional[threading.Thread] = None
        self._cmd_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="gw-cmd")
        self._remote = GatewayOriginConnector(self, "remote", config=config)
        self._local: Optional[GatewayOriginConnector] = None
        self._local_lock = threading.Lock()
        self._native_modules: set[str] = {"screenwatch", "remotedesktop_webrtc", "remotedesktop_vnc"}
        self.hello_received = threading.Event()
        self.service_device_id: str = ""

    @property
    def remote_connector(self) -> GatewayOriginConnector:
        return self._remote

    @property
    def local_connector(self) -> Optional[GatewayOriginConnector]:
        with self._local_lock:
            return self._local

    @property
    def pipe_connected(self) -> bool:
        with self._pipe_lock:
            return self._pipe is not None and self._pipe.is_open

    @property
    def native_modules(self) -> set[str]:
        return set(self._native_modules)

    def get_or_create_local_connector(self, url: str = "") -> GatewayOriginConnector:
        with self._local_lock:
            if self._local is None:
                self._local = GatewayOriginConnector(self, "local", url=url, config=self._config)
                self._local._running = True
            elif url:
                self._local.update_url_override(url)
            return self._local

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="gateway-pipe-client", daemon=True)
        self._thread.start()
        self._status_thread = threading.Thread(target=self._status_loop, name="gateway-status-loop", daemon=True)
        self._status_thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._pipe_lock:
            p = self._pipe
            self._pipe = None
        if p is not None:
            p.close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._cmd_pool.shutdown(wait=False, cancel_futures=True)

    def update_comm_secret(self, comm_secret: str) -> None:
        self._comm_secret = comm_secret or ""
        if self._comm_secret:
            self._send_json({"type": "update_comm_secret", "comm_secret": self._comm_secret})

    def send_ws(self, origin: str, msg: dict) -> bool:
        return self._send_json({"type": "send_ws", "origin": origin, "msg": msg})

    def send_binary(self, origin: str, header: dict, payload: bytes) -> bool:
        with self._pipe_lock:
            p = self._pipe
        if p is None or not p.is_open:
            return False
        meta = json.dumps({"origin": origin, "header": header}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        body = struct.pack("<I", len(meta)) + meta + payload
        return p.write_tagged_frame(TAG_GW_BI, body, timeout_ms=3000)

    def _send_json(self, obj: dict) -> bool:
        with self._pipe_lock:
            p = self._pipe
        if p is None or not p.is_open:
            return False
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return p.write_tagged_frame(TAG_GW_JS, raw, timeout_ms=3000)

    def _connector_for_origin(self, origin: str) -> Optional[GatewayOriginConnector]:
        if origin == "local":
            with self._local_lock:
                return self._local
        return self._remote

    def _handle_origin_state(self, origin: str, connected: bool, url: str) -> None:
        if origin == "local":
            if url and self._on_local_discovered:
                try:
                    self._on_local_discovered(url)
                except Exception as exc:
                    logger.warning("gateway local discovery hook error: %s", exc)
            conn = self.get_or_create_local_connector(url) if (connected or url) else self.local_connector
            if conn is not None:
                conn._set_origin_connected(connected, url)
        else:
            self._remote._set_origin_connected(connected, url)

    def _handle_cmd_req(self, envelope: dict) -> None:
        req_id = int(envelope.get("req_id", 0) or 0)
        origin = str(envelope.get("origin", "remote") or "remote")
        msg_type = str(envelope.get("msg_type", "command") or "command")
        module = str(envelope.get("module", "") or "")
        action = str(envelope.get("action", "") or "")
        data = envelope.get("data")
        if not isinstance(data, dict):
            data = {}

        conn = self._connector_for_origin(origin)
        if conn is None:
            result = {"ok": False, "error": f"origin_not_ready:{origin}"}
        else:
            try:
                res = conn._dispatch_inbound({
                    "type": msg_type,
                    "module": module,
                    "action": action,
                    "data": data,
                })
                result = res if isinstance(res, dict) else {"ok": True}
            except Exception as exc:
                logger.warning("gateway command error (%s.%s): %s", module, action, exc, exc_info=True)
                result = {"ok": False, "error": str(exc)}

        if req_id:
            self._send_json({"type": "cmd_reply", "req_id": req_id, "result": result})

    def _handle_json_frame(self, raw: bytes) -> None:
        try:
            env = json.loads(raw.decode("utf-8"))
        except Exception:
            return
        if not isinstance(env, dict):
            return
        kind = str(env.get("type", "") or "")
        if kind == "gateway_hello":
            self.service_device_id = str(env.get("device_id", "") or "")
            nmods = env.get("native_modules")
            if isinstance(nmods, list):
                self._native_modules = {str(m) for m in nmods if m}
            self.hello_received.set()
            if self._comm_secret:
                self._send_json({"type": "update_comm_secret", "comm_secret": self._comm_secret})
            origins = env.get("origins") or {}
            if isinstance(origins, dict):
                rem = origins.get("remote") or {}
                if isinstance(rem, dict):
                    self._handle_origin_state("remote", bool(rem.get("connected")), str(rem.get("url", "") or ""))
                loc = origins.get("local") or {}
                if isinstance(loc, dict) and (loc.get("connected") or loc.get("url")):
                    self._handle_origin_state("local", bool(loc.get("connected")), str(loc.get("url", "") or ""))
        elif kind == "origin_state":
            self._handle_origin_state(
                str(env.get("origin", "remote") or "remote"),
                bool(env.get("connected", False)),
                str(env.get("url", "") or ""),
            )
        elif kind == "cmd_req":
            self._cmd_pool.submit(self._handle_cmd_req, env)
        elif kind == "inbound_ws":
            origin = str(env.get("origin", "remote") or "remote")
            msg = env.get("msg")
            if isinstance(msg, dict):
                conn = self._connector_for_origin(origin)
                if conn is not None:
                    self._cmd_pool.submit(conn._dispatch_inbound, msg)

    def _handle_binary_frame(self, raw: bytes) -> None:
        if len(raw) < 4:
            return
        hlen = struct.unpack("<I", raw[:4])[0]
        if hlen == 0 or 4 + hlen > len(raw):
            return
        try:
            meta = json.loads(raw[4:4 + hlen].decode("utf-8"))
        except Exception:
            return
        if not isinstance(meta, dict):
            return
        origin = str(meta.get("origin", "remote") or "remote")
        hdr = meta.get("header")
        if not isinstance(hdr, dict):
            return
        payload = raw[4 + hlen:]
        conn = self._connector_for_origin(origin)
        if conn is not None:
            conn._dispatch_binary(hdr, payload)

    def _status_loop(self) -> None:
        # Push an initial status sweep shortly after attach, then periodically.
        self._stop.wait(2.5)
        while not self._stop.is_set():
            if self.pipe_connected:
                self._remote.emit_all_statuses()
                loc = self.local_connector
                if loc is not None:
                    loc.emit_all_statuses()
            self._stop.wait(self._status_interval_sec)

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            pipe = connect_gateway_pipe(self._pipe_name, timeout_ms=1500)
            if pipe is None:
                self._stop.wait(0.5)
                continue

            with self._pipe_lock:
                self._pipe = pipe
            logger.info("Connected to Session 0 native gateway pipe: %s", self._pipe_name)

            try:
                while not self._stop.is_set() and pipe.is_open:
                    item = pipe.read_tagged_frame(timeout_ms=1000)
                    if item is None:
                        if not pipe.is_pipe_alive():
                            break
                        continue
                    tag, payload = item
                    if tag == TAG_GW_JS:
                        self._handle_json_frame(payload)
                    elif tag == TAG_GW_BI:
                        self._handle_binary_frame(payload)
            except Exception as exc:
                logger.warning("Gateway pipe read loop error: %s", exc)
            finally:
                pipe.close()
                with self._pipe_lock:
                    if self._pipe is pipe:
                        self._pipe = None
                self._remote._set_origin_connected(False, self._remote._url_override)
                loc = self.local_connector
                if loc is not None:
                    loc._set_origin_connected(False, loc._url_override)
                if not self._stop.is_set():
                    self._stop.wait(0.5)
