"""Native C++20 file transfer & P2P relay engine supervisor (classroom_xfer.exe).

Provides a lazy-spawned, mutually authenticated Named Pipe IPC supervisor for
``client/native/classroom_xfer.exe`` with automatic idle shutdown (0 MB idle RAM)
and a clean streaming API usable by ``filetransfer.py``, ``p2p_relay.py``,
and ``screenbroadcast_runtime.py``.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Union

logger = logging.getLogger("client.xfer_native")

_MAX_JSON_FRAME = 1024 * 1024  # 1 MiB (matches classroom::kMaxJsonFrame)
_DEFAULT_IDLE_SHUTDOWN_SEC = 120.0
_FALLBACK_CHUNK_BYTES = 256 * 1024
_PROGRESS_MIN_INTERVAL_SEC = 0.1  # max 10 Hz


def _find_xfer_exe() -> Optional[Path]:
    """Locate ``client/native/classroom_xfer.exe`` relative to the package or frozen bundle."""
    candidates: List[Path] = []
    here = Path(__file__).resolve()
    # Standard repo / packed layout: client/modules/xfer_native_client.py -> client/native/classroom_xfer.exe
    candidates.append(here.parent.parent / "native" / "classroom_xfer.exe")
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "client" / "native" / "classroom_xfer.exe")
        candidates.append(exe_dir / "native" / "classroom_xfer.exe")
        candidates.append(exe_dir / "classroom_xfer.exe")
    for p in candidates:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _get_native_cfg(cfg=None):
    if cfg is None:
        try:
            from ..config import load_config
            cfg = load_config()
        except Exception:
            return None
    return getattr(cfg, "native", None)


def is_available(cfg=None) -> bool:
    """Return True if native xfer engine is enabled in config and the binary exists."""
    if sys.platform != "win32":
        return False
    native_cfg = _get_native_cfg(cfg)
    if native_cfg is not None and not bool(getattr(native_cfg, "xfer_engine_enabled", True)):
        return False
    return _find_xfer_exe() is not None


def _encode_json_frame(obj: dict) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if not 0 < len(raw) <= _MAX_JSON_FRAME:
        raise ValueError(f"IPC frame size out of bounds: {len(raw)}")
    return struct.pack("<I", len(raw)) + raw


def _sanitize_short_id(task_id: str) -> str:
    clean = "".join(ch for ch in str(task_id or "") if ch.isalnum() or ch in ("_", "-"))[:8]
    return clean or "task"


class _WinPipeTransport:
    """Overlapped Windows Named Pipe transport matching classroom::PipeChannel framing."""

    def __init__(self, pipe_name: str, handle):
        self.pipe_name = pipe_name
        self._handle = handle
        self._closed = threading.Event()
        self._lifecycle = threading.Lock()
        self._write_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._active_ops = 0

    @classmethod
    def create(cls) -> "_WinPipeTransport":
        import pywintypes
        import win32api
        import win32pipe
        import win32security

        # Use default process-token DACL (sa=None) + PIPE_REJECT_REMOTE_CLIENTS +
        # FILE_FLAG_FIRST_PIPE_INSTANCE + strict peer PID authentication so both normal
        # and restricted/sandboxed tokens connect reliably.
        sa = None

        pipe_name = f"\\\\.\\pipe\\classroom-xfer-{os.getpid()}-{uuid.uuid4().hex}"
        open_mode = (
            win32pipe.PIPE_ACCESS_DUPLEX
            | 0x40000000  # FILE_FLAG_OVERLAPPED
            | 0x00080000  # FILE_FLAG_FIRST_PIPE_INSTANCE
        )
        pipe_mode = (
            win32pipe.PIPE_TYPE_BYTE
            | win32pipe.PIPE_READMODE_BYTE
            | win32pipe.PIPE_WAIT
            | 0x00000008  # PIPE_REJECT_REMOTE_CLIENTS
        )
        handle = win32pipe.CreateNamedPipe(
            pipe_name, open_mode, pipe_mode, 1, 65536, 65536, 0, sa
        )
        return cls(pipe_name, handle)

    def _io(self, op_fn, timeout: Optional[float]):
        import pywintypes
        import win32event
        import win32file

        with self._lifecycle:
            if self._closed.is_set() or self._handle is None:
                raise EOFError("pipe closed")
            self._active_ops += 1

        ov = pywintypes.OVERLAPPED()
        ov.hEvent = win32event.CreateEvent(None, True, False, None)
        pending = False
        try:
            try:
                rc = op_fn(self._handle, ov)
                if rc == 535:  # ERROR_PIPE_CONNECTED
                    return 0, rc
                pending = True
            except pywintypes.error as exc:
                if exc.winerror != 997:  # ERROR_IO_PENDING
                    raise
                rc = None
                pending = True

            deadline = (time.monotonic() + timeout) if timeout is not None else None
            while win32event.WaitForSingleObject(ov.hEvent, 50) == 258:
                if self._closed.is_set() or (deadline is not None and time.monotonic() >= deadline):
                    try:
                        win32file.CancelIo(self._handle)
                        win32file.GetOverlappedResult(self._handle, ov, True)
                    except pywintypes.error:
                        pass
                    pending = False
                    if self._closed.is_set():
                        raise EOFError("pipe closed")
                    raise TimeoutError("pipe timeout")

            count = win32file.GetOverlappedResult(self._handle, ov, True)
            pending = False
            return count, rc
        finally:
            if pending:
                try:
                    win32file.CancelIo(self._handle)
                    win32file.GetOverlappedResult(self._handle, ov, True)
                except Exception:
                    pass
            try:
                ov.hEvent.Close()
            except Exception:
                pass
            with self._lifecycle:
                self._active_ops -= 1
                if self._closed.is_set() and self._active_ops == 0 and self._handle is not None:
                    try:
                        self._handle.Close()
                    except Exception:
                        pass
                    self._handle = None

    def accept(self, expected_pid: int, timeout: float = 10.0) -> None:
        import win32pipe

        try:
            self._io(lambda h, o: win32pipe.ConnectNamedPipe(h, o), timeout)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 535:
                raise
        client_pid = win32pipe.GetNamedPipeClientProcessId(self._handle)
        if expected_pid and client_pid != expected_pid:
            raise PermissionError(f"unexpected xfer client pid={client_pid} expected={expected_pid}")

    def _read_exact(self, size: int, timeout: Optional[float]) -> bytes:
        import win32file

        buf = bytearray()
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while len(buf) < size:
            rem_to = None if deadline is None else max(0.0, deadline - time.monotonic())
            chunk_buf = win32file.AllocateReadBuffer(size - len(buf))
            count, _ = self._io(lambda h, o, b=chunk_buf: win32file.ReadFile(h, b, o), rem_to)
            if count == 0:
                raise EOFError("pipe EOF")
            buf.extend(chunk_buf[:count])
        return bytes(buf)

    def read_frame(self, timeout: Optional[float] = None) -> dict:
        with self._read_lock:
            hdr = self._read_exact(4, timeout)
            (size,) = struct.unpack("<I", hdr)
            if not 0 < size <= _MAX_JSON_FRAME:
                raise ValueError(f"invalid IPC frame length: {size}")
            raw = self._read_exact(size, 30.0 if timeout is None else timeout)
            return json.loads(raw.decode("utf-8"))

    def write_frame(self, obj: dict, timeout: float = 10.0) -> None:
        import win32file

        data = _encode_json_frame(obj)
        with self._write_lock:
            sent = 0
            while sent < len(data):
                chunk = data[sent:]
                count, _ = self._io(lambda h, o, c=chunk: win32file.WriteFile(h, c, o), timeout)
                if count <= 0:
                    raise OSError("short pipe write")
                sent += count

    def close(self) -> None:
        self._closed.set()
        with self._lifecycle:
            if self._active_ops == 0 and self._handle is not None:
                try:
                    self._handle.Close()
                except Exception:
                    pass
                self._handle = None


class _StdioTransport:
    """Fallback length-prefixed binary stdio transport (used if pywin32 is unavailable)."""

    def __init__(self, proc: subprocess.Popen):
        self._proc = proc
        self._write_lock = threading.Lock()
        self._closed = False

    def read_frame(self, timeout: Optional[float] = None) -> dict:
        _ = timeout
        stdout = self._proc.stdout
        if stdout is None or self._closed:
            raise EOFError("stdio closed")
        hdr = self._read_exact(stdout, 4)
        (size,) = struct.unpack("<I", hdr)
        if not 0 < size <= _MAX_JSON_FRAME:
            raise ValueError(f"invalid stdio frame length: {size}")
        raw = self._read_exact(stdout, size)
        return json.loads(raw.decode("utf-8"))

    @staticmethod
    def _read_exact(stream, size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            chunk = stream.read(size - len(buf))
            if not chunk:
                raise EOFError("stdio EOF")
            buf.extend(chunk)
        return bytes(buf)

    def write_frame(self, obj: dict, timeout: float = 10.0) -> None:
        _ = timeout
        stdin = self._proc.stdin
        if stdin is None or self._closed:
            raise EOFError("stdio closed")
        data = _encode_json_frame(obj)
        with self._write_lock:
            stdin.write(data)
            stdin.flush()

    def close(self) -> None:
        self._closed = True
        for s in (self._proc.stdin, self._proc.stdout):
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass


class XferNativeClient:
    """Thread-safe lazy supervisor & multiplexed JSON-RPC client for ``classroom_xfer.exe``."""

    def __init__(
        self,
        *,
        exe_path: Optional[Path] = None,
        max_concurrent: Optional[int] = None,
        idle_timeout_sec: float = _DEFAULT_IDLE_SHUTDOWN_SEC,
        use_stdio: bool = False,
    ):
        self._exe_override = exe_path
        self._max_concurrent_override = max_concurrent
        self._idle_timeout_sec = max(0.0, float(idle_timeout_sec))
        self._use_stdio = bool(use_stdio)

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._transport: Optional[Union[_WinPipeTransport, _StdioTransport]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._idle_thread: Optional[threading.Thread] = None
        self._idle_stop = threading.Event()
        self._generation = f"xfer-{uuid.uuid4().hex[:8]}"

        self._req_seq = 0
        self._pending_lock = threading.Lock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._progress_cbs: Dict[str, Callable[[dict], None]] = {}

        self._active_transfers = 0
        self._relay_active = False
        self._last_activity = time.monotonic()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None and self._transport is not None

    def _resolve_exe(self) -> Path:
        exe = self._exe_override or _find_xfer_exe()
        if exe is None or not Path(exe).is_file():
            raise FileNotFoundError("classroom_xfer.exe not found")
        return Path(exe)

    def _resolve_max_concurrent(self) -> int:
        if self._max_concurrent_override is not None:
            return max(1, min(16, int(self._max_concurrent_override)))
        ncfg = _get_native_cfg()
        val = int(getattr(ncfg, "xfer_max_concurrent", 3) or 3) if ncfg is not None else 3
        return max(1, min(16, val))

    def _ensure_started(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._transport is not None:
                return
            self._cleanup_locked(send_shutdown=False)

            exe = self._resolve_exe()
            max_conc = self._resolve_max_concurrent()
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self._generation = f"xfer-{uuid.uuid4().hex[:8]}"

            transport: Optional[Union[_WinPipeTransport, _StdioTransport]] = None
            proc: Optional[subprocess.Popen] = None

            use_pipe = (sys.platform == "win32") and not self._use_stdio
            if use_pipe:
                try:
                    pipe_tr = _WinPipeTransport.create()
                    try:
                        cmd = [
                            str(exe),
                            "--pipe",
                            pipe_tr.pipe_name,
                            "--server-pid",
                            str(os.getpid()),
                            "--max-concurrent",
                            str(max_conc),
                        ]
                        proc = subprocess.Popen(
                            cmd,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=creationflags,
                        )
                        pipe_tr.accept(expected_pid=proc.pid, timeout=10.0)
                        transport = pipe_tr
                    except Exception:
                        pipe_tr.close()
                        if proc is not None and proc.poll() is None:
                            try:
                                proc.terminate()
                                proc.wait(timeout=2.0)
                            except Exception:
                                pass
                        proc = None
                        raise
                except ImportError:
                    use_pipe = False

            if not use_pipe:
                cmd = [str(exe), "--stdio", "--max-concurrent", str(max_conc)]
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
                transport = _StdioTransport(proc)

            self._proc = proc
            self._transport = transport
            self._last_activity = time.monotonic()
            self._idle_stop.clear()

            self._reader_thread = threading.Thread(
                target=self._reader_loop, args=(transport,), daemon=True, name="xfer-native-reader"
            )
            self._reader_thread.start()

            if self._idle_timeout_sec > 0:
                self._idle_thread = threading.Thread(
                    target=self._idle_watchdog_loop, daemon=True, name="xfer-native-idle"
                )
                self._idle_thread.start()

            logger.info("classroom_xfer.exe started (pid=%s max_concurrent=%d)", proc.pid if proc else 0, max_conc)

    def _reader_loop(self, transport: Union[_WinPipeTransport, _StdioTransport]) -> None:
        try:
            while True:
                msg = transport.read_frame()
                if not isinstance(msg, dict):
                    continue
                kind = str(msg.get("kind", "") or "")
                op = str(msg.get("op", "") or "")
                payload = msg.get("payload")
                if not isinstance(payload, dict):
                    payload = {}

                if kind == "event" and op == "progress":
                    tid = str(payload.get("id", "") or "")
                    with self._pending_lock:
                        cb = self._progress_cbs.get(tid)
                    if cb is not None:
                        try:
                            cb(payload)
                        except Exception:
                            pass
                    continue

                if kind == "reply":
                    req_id = msg.get("id")
                    with self._pending_lock:
                        slot = self._pending.pop(req_id, None)
                    if slot is not None:
                        slot["result"] = payload
                        slot["event"].set()
        except Exception:
            pass
        finally:
            self._fail_all_pending("native_process_disconnected")

    def _fail_all_pending(self, reason: str) -> None:
        with self._pending_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for slot in items:
            slot["result"] = {"ok": False, "error": reason, "error_code": "ipc_disconnected"}
            slot["event"].set()

    def _idle_watchdog_loop(self) -> None:
        poll = min(5.0, max(0.05, self._idle_timeout_sec / 4.0))
        while not self._idle_stop.wait(poll):
            should_stop = False
            with self._lock:
                if self._proc is None or self._proc.poll() is not None:
                    return
                if (
                    self._active_transfers == 0
                    and not self._relay_active
                    and (time.monotonic() - self._last_activity) >= self._idle_timeout_sec
                ):
                    should_stop = True
            if should_stop:
                logger.info("classroom_xfer.exe idle for %.1fs, shutting down to reclaim RAM", self._idle_timeout_sec)
                self.shutdown()
                return

    def _request(
        self,
        op: str,
        payload: dict,
        *,
        timeout: Optional[float] = 30.0,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        task_id: str = "",
        progress_cb: Optional[Callable[[dict], None]] = None,
    ) -> dict:
        self._ensure_started()
        with self._lock:
            transport = self._transport
            gen = self._generation
            if transport is None:
                return {"ok": False, "error": "native_not_started"}
            self._req_seq += 1
            req_id = self._req_seq
            self._last_activity = time.monotonic()

        ev = threading.Event()
        slot: Dict[str, Any] = {"event": ev, "result": None}
        with self._pending_lock:
            self._pending[req_id] = slot
            if task_id and progress_cb is not None:
                self._progress_cbs[task_id] = progress_cb

        envelope = {
            "version": 1,
            "generation": gen,
            "kind": "request",
            "id": req_id,
            "op": op,
            "payload": payload,
        }

        try:
            transport.write_frame(envelope)
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
                if task_id:
                    self._progress_cbs.pop(task_id, None)
            self._cleanup_after_disconnect()
            return {"ok": False, "error": f"ipc_write_failed: {exc}", "error_code": "ipc_error"}

        cancel_sent = False
        last_paused = False
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        try:
            while not ev.wait(0.1):
                if cancel_event is not None and cancel_event.is_set() and not cancel_sent and task_id:
                    cancel_sent = True
                    try:
                        self._send_control_fire_and_forget("cancel", {"id": task_id})
                    except Exception:
                        pass
                if pause_event is not None and task_id:
                    cur_paused = bool(pause_event.is_set())
                    if cur_paused != last_paused:
                        last_paused = cur_paused
                        try:
                            self._send_control_fire_and_forget(
                                "pause" if cur_paused else "resume",
                                {"id": task_id, "paused": cur_paused},
                            )
                        except Exception:
                            pass
                if deadline is not None and time.monotonic() >= deadline:
                    if task_id and not cancel_sent:
                        try:
                            self._send_control_fire_and_forget("cancel", {"id": task_id})
                        except Exception:
                            pass
                    return {"ok": False, "error": f"ipc timeout waiting for {op}", "error_code": "timeout"}
            res = slot.get("result")
            return res if isinstance(res, dict) else {"ok": False, "error": "empty reply"}
        finally:
            with self._pending_lock:
                self._pending.pop(req_id, None)
                if task_id:
                    self._progress_cbs.pop(task_id, None)
            with self._lock:
                self._last_activity = time.monotonic()

    def _send_control_fire_and_forget(self, op: str, payload: dict) -> None:
        with self._lock:
            transport = self._transport
            gen = self._generation
            if transport is None:
                return
            self._req_seq += 1
            req_id = self._req_seq
        transport.write_frame({
            "version": 1,
            "generation": gen,
            "kind": "request",
            "id": req_id,
            "op": op,
            "payload": payload,
        })

    def _cleanup_after_disconnect(self) -> None:
        with self._lock:
            self._cleanup_locked(send_shutdown=False)

    def _cleanup_locked(self, *, send_shutdown: bool) -> None:
        self._idle_stop.set()
        proc = self._proc
        transport = self._transport
        self._proc = None
        self._transport = None
        self._relay_active = False

        if send_shutdown and transport is not None and proc is not None and proc.poll() is None:
            try:
                self._req_seq += 1
                transport.write_frame({
                    "version": 1,
                    "generation": self._generation,
                    "kind": "request",
                    "id": self._req_seq,
                    "op": "shutdown",
                    "payload": {},
                })
            except Exception:
                pass

        if proc is not None:
            try:
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        self._fail_all_pending("shutdown")

    def shutdown(self) -> None:
        with self._lock:
            self._cleanup_locked(send_shutdown=True)

    # ------------------------------------------------------------------
    # High-level RPC APIs
    # ------------------------------------------------------------------
    def ping(self, timeout: float = 5.0) -> dict:
        return self._request("ping", {}, timeout=timeout)

    def download_file(
        self,
        sources: Sequence[Union[str, dict]],
        dest_path: Union[str, Path],
        *,
        task_id: str = "",
        temp_dir: Union[str, Path] = "",
        expected_sha256: str = "",
        expected_size: int = 0,
        max_bytes: int = 0,
        resume: bool = True,
        bandwidth_bps: int = 0,
        timeout_ms: int = 30000,
        verify_ssl: bool = False,
        use_proxy: bool = False,
        progress_cb: Optional[Callable[[dict], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
    ) -> dict:
        tid = str(task_id or f"dl-{uuid.uuid4().hex[:12]}")
        norm_sources: List[dict] = []
        for s in sources:
            if isinstance(s, str) and s.strip():
                norm_sources.append({"url": s.strip()})
            elif isinstance(s, dict) and str(s.get("url", "")).strip():
                item: Dict[str, Any] = {"url": str(s["url"]).strip()}
                if isinstance(s.get("headers"), dict) and s["headers"]:
                    item["headers"] = {str(k): str(v) for k, v in s["headers"].items()}
                norm_sources.append(item)

        payload = {
            "id": tid,
            "sources": norm_sources,
            "dest_path": str(dest_path),
            "temp_dir": str(temp_dir) if temp_dir else "",
            "expected_sha256": str(expected_sha256 or "").strip().lower(),
            "expected_size": int(expected_size or 0),
            "max_bytes": int(max_bytes or 0),
            "resume": bool(resume),
            "bandwidth_bps": int(bandwidth_bps or 0),
            "timeout_ms": int(timeout_ms or 30000),
            "verify_ssl": bool(verify_ssl),
            "use_proxy": bool(use_proxy),
        }

        with self._lock:
            self._active_transfers += 1
        try:
            # Allow long transfers (multi-GB files) while native engine enforces socket timeouts.
            return self._request(
                "download",
                payload,
                timeout=None,
                cancel_event=cancel_event,
                pause_event=pause_event,
                task_id=tid,
                progress_cb=progress_cb,
            )
        finally:
            with self._lock:
                self._active_transfers = max(0, self._active_transfers - 1)
                self._last_activity = time.monotonic()

    def upload_chunked(
        self,
        url: str,
        file_path: Union[str, Path],
        *,
        task_id: str = "",
        headers: Optional[Dict[str, str]] = None,
        chunk_size: int = 1024 * 1024,
        start_offset: int = 0,
        field_names: Optional[Dict[str, str]] = None,
        verify_ssl: bool = False,
        use_proxy: bool = False,
        timeout_ms: int = 60000,
        status_url: str = "",
        max_retries: int = 3,
        progress_cb: Optional[Callable[[dict], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        tid = str(task_id or f"up-{uuid.uuid4().hex[:12]}")
        payload: Dict[str, Any] = {
            "id": tid,
            "url": str(url),
            "status_url": str(status_url or ""),
            "file_path": str(file_path),
            "headers": {str(k): str(v) for k, v in (headers or {}).items()},
            "chunk_size": int(chunk_size or 1024 * 1024),
            "start_offset": int(start_offset or 0),
            "field_names": dict(field_names or {}),
            "verify_ssl": bool(verify_ssl),
            "use_proxy": bool(use_proxy),
            "timeout_ms": int(timeout_ms or 60000),
            "max_retries": int(max_retries or 3),
        }
        with self._lock:
            self._active_transfers += 1
        try:
            return self._request(
                "upload_chunked",
                payload,
                timeout=None,
                cancel_event=cancel_event,
                task_id=tid,
                progress_cb=progress_cb,
            )
        finally:
            with self._lock:
                self._active_transfers = max(0, self._active_transfers - 1)
                self._last_activity = time.monotonic()

    def upload_multipart(
        self,
        url: str,
        file_path: Union[str, Path],
        *,
        task_id: str = "",
        file_field: str = "file",
        filename: str = "",
        content_type: str = "application/octet-stream",
        form_fields: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        verify_ssl: bool = False,
        use_proxy: bool = False,
        timeout_ms: int = 60000,
        max_retries: int = 3,
        progress_cb: Optional[Callable[[dict], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        tid = str(task_id or f"mp-{uuid.uuid4().hex[:12]}")
        payload: Dict[str, Any] = {
            "id": tid,
            "url": str(url),
            "file_path": str(file_path),
            "file_field": str(file_field or "file"),
            "filename": str(filename or ""),
            "content_type": str(content_type or "application/octet-stream"),
            "form_fields": {
                str(k): "" if v is None else str(v)
                for k, v in (form_fields or {}).items()
            },
            "headers": {str(k): str(v) for k, v in (headers or {}).items()},
            "verify_ssl": bool(verify_ssl),
            "use_proxy": bool(use_proxy),
            "timeout_ms": int(timeout_ms or 60000),
            "max_retries": int(max_retries if max_retries is not None else 3),
        }
        with self._lock:
            self._active_transfers += 1
        try:
            return self._request(
                "upload_multipart",
                payload,
                timeout=None,
                cancel_event=cancel_event,
                task_id=tid,
                progress_cb=progress_cb,
            )
        finally:
            with self._lock:
                self._active_transfers = max(0, self._active_transfers - 1)
                self._last_activity = time.monotonic()

    def cancel_task(self, task_id: str) -> dict:
        if not self.is_running:
            return {"ok": True, "id": task_id, "cancelled": False}
        return self._request("cancel", {"id": str(task_id)}, timeout=5.0)

    def pause_task(self, task_id: str, paused: bool = True) -> dict:
        if not self.is_running:
            return {"ok": True, "id": task_id, "paused": bool(paused), "active": False}
        return self._request(
            "pause" if paused else "resume",
            {"id": str(task_id), "paused": bool(paused)},
            timeout=5.0,
        )

    def relay_start(
        self,
        host: str = "0.0.0.0",
        port: int = 0,
        max_peers: int = 16,
        bandwidth_bps: int = 0,
        *,
        shop_assets_enabled: bool = False,
        probe_armed: bool = False,
        reaper_interval_ms: int = 15000,
    ) -> dict:
        res = self._request(
            "relay_start",
            {
                "host": str(host or "0.0.0.0"),
                "port": int(port or 0),
                "max_peers": int(max_peers or 16),
                "bandwidth_bps": int(bandwidth_bps or 0),
                "shop_assets_enabled": bool(shop_assets_enabled),
                "probe_armed": bool(probe_armed),
                "reaper_interval_ms": int(reaper_interval_ms or 15000),
            },
            timeout=10.0,
        )
        if res.get("ok"):
            with self._lock:
                self._relay_active = True
        return res

    def relay_config(
        self,
        *,
        shop_assets_enabled: Optional[bool] = None,
        probe_armed: Optional[bool] = None,
        bandwidth_bps: Optional[int] = None,
    ) -> dict:
        if not self.is_running:
            return {"ok": True}
        payload: Dict[str, Any] = {}
        if shop_assets_enabled is not None:
            payload["shop_assets_enabled"] = bool(shop_assets_enabled)
        if probe_armed is not None:
            payload["probe_armed"] = bool(probe_armed)
        if bandwidth_bps is not None:
            payload["bandwidth_bps"] = int(bandwidth_bps)
        return self._request("relay_config", payload, timeout=5.0)

    def relay_register(
        self,
        token: str,
        file_path: Union[str, Path],
        ttl_sec: float = 3600.0,
        *,
        sha256: str = "",
        content_type: str = "application/octet-stream",
        route: str = "token",
        key: str = "",
        session_key: str = "",
    ) -> dict:
        return self._request(
            "relay_register",
            {
                "token": str(token or ""),
                "key": str(key or token or ""),
                "route": str(route or "token"),
                "file_path": str(file_path),
                "ttl_sec": float(ttl_sec),
                "sha256": str(sha256 or "").lower(),
                "content_type": str(content_type or "application/octet-stream"),
                "session_key": str(session_key or ""),
            },
            timeout=10.0,
        )

    def relay_unregister(self, token: str, *, route: str = "", key: str = "") -> dict:
        if not self.is_running:
            return {"ok": True, "remaining": 0}
        return self._request(
            "relay_unregister",
            {"token": str(token or ""), "key": str(key or token or ""), "route": str(route or "")},
            timeout=5.0,
        )

    def relay_stop(self) -> dict:
        with self._lock:
            self._relay_active = False
        if not self.is_running:
            return {"ok": True}
        return self._request("relay_stop", {}, timeout=10.0)


# ----------------------------------------------------------------------
# Process-wide singleton supervisor & clean helper API
# ----------------------------------------------------------------------
_singleton_lock = threading.Lock()
_singleton: Optional[XferNativeClient] = None


def get_supervisor() -> XferNativeClient:
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = XferNativeClient()
        return _singleton


def shutdown() -> None:
    global _singleton
    with _singleton_lock:
        sup = _singleton
    if sup is not None:
        sup.shutdown()


atexit.register(shutdown)


def ping(timeout: float = 5.0) -> dict:
    return get_supervisor().ping(timeout=timeout)


def download_file(
    sources: Sequence[Union[str, dict]],
    dest_path: Union[str, Path],
    **kwargs,
) -> dict:
    return get_supervisor().download_file(sources, dest_path, **kwargs)


def upload_chunked(url: str, file_path: Union[str, Path], **kwargs) -> dict:
    return get_supervisor().upload_chunked(url, file_path, **kwargs)


def upload_multipart(url: str, file_path: Union[str, Path], **kwargs) -> dict:
    return get_supervisor().upload_multipart(url, file_path, **kwargs)


def relay_start(
    host: str = "0.0.0.0",
    port: int = 0,
    max_peers: int = 16,
    bandwidth_bps: int = 0,
    **kwargs,
) -> dict:
    return get_supervisor().relay_start(host, port, max_peers, bandwidth_bps, **kwargs)


def relay_config(**kwargs) -> dict:
    return get_supervisor().relay_config(**kwargs)


def relay_register(token: str, file_path: Union[str, Path], ttl_sec: float = 3600.0, **kwargs) -> dict:
    return get_supervisor().relay_register(token, file_path, ttl_sec, **kwargs)


def relay_unregister(token: str, **kwargs) -> dict:
    return get_supervisor().relay_unregister(token, **kwargs)


def relay_stop() -> dict:
    return get_supervisor().relay_stop()


def cancel_task(task_id: str) -> dict:
    return get_supervisor().cancel_task(task_id)


def pause_task(task_id: str, paused: bool = True) -> dict:
    return get_supervisor().pause_task(task_id, paused=paused)


def _python_stream_download_to_file(
    sources: Sequence[dict],
    dest_path: Path,
    *,
    task_id: str = "",
    expected_sha256: str = "",
    expected_size: int = 0,
    max_bytes: int = 0,
    resume: bool = True,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    verify_ssl: bool = False,
    timeout_sec: float = 30.0,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Zero-in-RAM Python streaming fallback to ``.ccpart`` in ``dest_dir`` + inline SHA-256."""
    import requests

    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    short_id = _sanitize_short_id(task_id or uuid.uuid4().hex[:8])
    part_path = dest_path.parent / f".{dest_path.name}.{short_id}.ccpart"
    exp_sha = str(expected_sha256 or "").strip().lower()
    last_err = "download failed"

    with requests.Session() as sess:
        sess.trust_env = False
        for idx, src in enumerate(sources):
            url = str(src.get("url", "") or "").strip()
            if not url:
                continue
            req_headers = dict(src.get("headers") or {})
            offset = 0
            if resume and part_path.exists():
                try:
                    offset = int(part_path.stat().st_size)
                except OSError:
                    offset = 0
            else:
                part_path.unlink(missing_ok=True)

            if offset > 0:
                req_headers["Range"] = f"bytes={offset}-"

            try:
                with sess.get(url, headers=req_headers, stream=True, timeout=timeout_sec, verify=verify_ssl) as resp:
                    if resp.status_code not in (200, 206):
                        last_err = f"HTTP {resp.status_code}"
                        continue
                    if resp.status_code == 200 and offset > 0:
                        part_path.unlink(missing_ok=True)
                        offset = 0
                    try:
                        clen = int(resp.headers.get("Content-Length") or 0)
                    except Exception:
                        clen = 0
                    full_size = (offset + clen) if clen > 0 else int(expected_size or 0)
                    if max_bytes > 0 and full_size > max_bytes:
                        return {"ok": False, "error": f"file too large: {full_size} > {max_bytes}"}

                    inline_hasher = hashlib.sha256() if offset == 0 else None
                    total = offset
                    last_emit = 0.0
                    mode = "ab" if offset > 0 else "wb"
                    with open(part_path, mode) as f:
                        for chunk in resp.iter_content(chunk_size=_FALLBACK_CHUNK_BYTES):
                            if cancel_event is not None and cancel_event.is_set():
                                part_path.unlink(missing_ok=True)
                                return {"ok": False, "error": "cancelled", "error_code": "cancelled"}
                            if not chunk:
                                continue
                            total += len(chunk)
                            if max_bytes > 0 and total > max_bytes:
                                raise RuntimeError(f"file too large: > {max_bytes}")
                            f.write(chunk)
                            if inline_hasher is not None:
                                inline_hasher.update(chunk)
                            if progress_cb is not None:
                                now = time.monotonic()
                                if last_emit == 0.0 or (now - last_emit) >= _PROGRESS_MIN_INTERVAL_SEC:
                                    last_emit = now
                                    try:
                                        progress_cb(total, full_size)
                                    except Exception:
                                        pass
                    if expected_size > 0 and total != expected_size:
                        part_path.unlink(missing_ok=True)
                        last_err = f"size mismatch: expected={expected_size} actual={total}"
                        continue
                    if inline_hasher is not None:
                        sha_got = inline_hasher.hexdigest()
                    else:
                        h = hashlib.sha256()
                        with open(part_path, "rb") as hf:
                            while True:
                                b = hf.read(_FALLBACK_CHUNK_BYTES)
                                if not b:
                                    break
                                h.update(b)
                        sha_got = h.hexdigest()
                    if exp_sha and sha_got != exp_sha:
                        part_path.unlink(missing_ok=True)
                        last_err = "sha256 mismatch"
                        continue
                    os.replace(str(part_path), str(dest_path))
                    if progress_cb is not None:
                        try:
                            progress_cb(total, total)
                        except Exception:
                            pass
                    return {
                        "ok": True,
                        "bytes": total,
                        "sha256": sha_got,
                        "dest_path": str(dest_path),
                        "source_used": idx,
                    }
            except Exception as exc:
                last_err = str(exc) or last_err
                continue

    return {"ok": False, "error": last_err}


def download_asset_to_file(
    url: str,
    dest_path: Union[str, Path],
    *,
    headers: Optional[Dict[str, str]] = None,
    fallback_urls: Optional[Iterable[str]] = None,
    expected_sha256: str = "",
    expected_size: int = 0,
    max_bytes: int = 0,
    resume: bool = True,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    verify_ssl: bool = False,
    timeout_ms: int = 30000,
    cancel_event: Optional[threading.Event] = None,
    cfg=None,
) -> dict:
    """Stream an asset URL (with optional fallback URLs) straight to ``dest_path``.

    Uses ``classroom_xfer.exe`` when available & enabled, falling back cleanly to
    a single-pass Python disk streamer so callers (``screenbroadcast_runtime.py``,
    ``filetransfer.py``) never buffer large assets in RAM. ``progress_cb``
    receives ``(downloaded_bytes, total_bytes)``.
    """
    sources: List[dict] = []
    if str(url or "").strip():
        src0: Dict[str, Any] = {"url": str(url).strip()}
        if headers:
            src0["headers"] = {str(k): str(v) for k, v in headers.items()}
        sources.append(src0)
    for fb in fallback_urls or ():
        if str(fb or "").strip():
            item: Dict[str, Any] = {"url": str(fb).strip()}
            if headers:
                item["headers"] = {str(k): str(v) for k, v in headers.items()}
            sources.append(item)

    if not sources:
        return {"ok": False, "error": "missing url"}

    dest = Path(dest_path)
    task_id = f"asset-{uuid.uuid4().hex[:10]}"

    if is_available(cfg=cfg):
        def _adapt_progress(ev: dict) -> None:
            if progress_cb is None:
                return
            try:
                progress_cb(int(ev.get("done_bytes", 0) or 0), int(ev.get("total_bytes", 0) or 0))
            except Exception:
                pass

        try:
            res = download_file(
                sources,
                dest,
                task_id=task_id,
                expected_sha256=expected_sha256,
                expected_size=expected_size,
                max_bytes=max_bytes,
                resume=resume,
                timeout_ms=timeout_ms,
                verify_ssl=verify_ssl,
                progress_cb=_adapt_progress if progress_cb is not None else None,
                cancel_event=cancel_event,
            )
            if res.get("ok") or res.get("error_code") not in ("ipc_disconnected", "ipc_error"):
                return res
            logger.warning("native asset download IPC failed (%s), falling back to Python", res.get("error"))
        except Exception as exc:
            logger.warning("native asset download failed (%s), falling back to Python", exc)

    return _python_stream_download_to_file(
        sources,
        dest,
        task_id=task_id,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        max_bytes=max_bytes,
        resume=resume,
        progress_cb=progress_cb,
        verify_ssl=verify_ssl,
        timeout_sec=max(5.0, float(timeout_ms or 30000) / 1000.0),
        cancel_event=cancel_event,
    )
