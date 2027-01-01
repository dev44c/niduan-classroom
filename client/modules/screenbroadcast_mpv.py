"""Low-latency mpv renderer for sequential Annex-B H.264 broadcast frames."""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from .screenbroadcast_renderer import RendererStats
from .screenbroadcast_stats import SlidingRate


_MAX_QUEUE_SIZE = 32
_DEFAULT_IPC_TIMEOUT = 5.0
_DEFAULT_IPC_CLOSE_TIMEOUT = 0.05
_DEFAULT_READINESS_TIMEOUT = 10.0
_DEFAULT_READINESS_RETRY_INTERVAL = 0.25
_IPC_ACTIVE_POLL_SECONDS = 0.01
_IPC_IDLE_MIN_POLL_SECONDS = 0.05
_IPC_IDLE_MAX_POLL_SECONDS = 0.10
_STOP = object()


_logger = logging.getLogger("client.screenbroadcast.mpv")


def _is_annexb_keyframe(header: dict, payload: bytes) -> bool:
    """Return True if header marks a keyframe or Annex-B stream contains IDR (5) / SPS (7)."""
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


class MpvCommandError(OSError):
    """mpv rejected a command while the IPC transport remained usable."""


def build_broadcast_mpv_args(
    mpv_exe: str,
    parent_hwnd: int,
    ipc_endpoint: str,
) -> list[str]:
    if not isinstance(parent_hwnd, int) or parent_hwnd <= 0:
        raise ValueError("parent_hwnd must be a positive window handle")
    if not str(ipc_endpoint or "").strip():
        raise ValueError("ipc_endpoint is required")
    return [
        str(mpv_exe),
        "--no-config",
        f"--wid={parent_hwnd}",
        "--profile=low-latency",
        "--hwdec=auto-safe",
        "--untimed",
        "--cache=no",
        "--no-audio",
        "--no-osc",
        "--screenshot-sw=no",
        "--no-osd-bar",
        "--no-input-default-bindings",
        "--input-terminal=no",
        "--force-window=yes",
        "--demuxer-lavf-format=h264",
        f"--input-ipc-server={ipc_endpoint}",
        "--really-quiet",
        "-",
    ]


def _wait_named_pipe(path: str, timeout_seconds: float) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.WaitNamedPipeW.restype = wintypes.BOOL
    timeout_ms = max(1, int(max(0.0, timeout_seconds) * 1000))
    return bool(kernel32.WaitNamedPipeW(path, timeout_ms))


def _default_readiness_probe_path() -> Path:
    return Path(tempfile.gettempdir()) / (
        f".classroom-screenbroadcast-probe-{os.getpid()}-{uuid.uuid4().hex}.png"
    )


class _CancellablePipeStream:
    """File-like Windows pipe with explicit cancellation for pending I/O."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._kernel32 = None
        self._pipe_handle = None
        if sys.platform == "win32":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            self._pipe_handle = wintypes.HANDLE(
                msvcrt.get_osfhandle(self._stream.fileno())
            )
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.PeekNamedPipe.argtypes = [
                wintypes.HANDLE,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
            ]
            kernel32.PeekNamedPipe.restype = wintypes.BOOL
            kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
            kernel32.CancelIoEx.restype = wintypes.BOOL
            self._kernel32 = kernel32

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def read_available(self) -> bytes:
        """Read only bytes already buffered by the Windows named pipe.

        A synchronous ``ReadFile`` on the same duplex handle blocks a concurrent
        ``WriteFile``.  JSON commands would therefore sit behind the permanent
        event reader and time out.  Peeking first keeps ownership of the single
        request/response connection while ensuring reads never block writes.
        """
        if sys.platform != "win32":
            return b""
        import ctypes
        from ctypes import wintypes

        available = wintypes.DWORD(0)
        if not self._kernel32.PeekNamedPipe(
            self._pipe_handle, None, 0, None, ctypes.byref(available), None,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if available.value <= 0:
            return b""
        return bytes(self._stream.read(int(available.value)) or b"")

    def cancel(self) -> None:
        if sys.platform != "win32":
            return
        self._kernel32.CancelIoEx(self._pipe_handle, None)

    def close(self) -> None:
        self._stream.close()


def _open_cancellable_pipe(path: str):
    return _CancellablePipeStream(open(path, "r+b", buffering=0))


class MpvJsonIpc:
    """Small persistent JSON IPC connection with bounded public operations."""

    def __init__(
        self,
        endpoint: str,
        *,
        pipe_waiter: Callable[[str, float], bool] = _wait_named_pipe,
        stream_opener: Callable[[str], object] = _open_cancellable_pipe,
    ) -> None:
        self._endpoint = endpoint
        self._pipe_waiter = pipe_waiter
        self._stream_opener = stream_opener
        self._stream = None
        self._closed = threading.Event()
        self._reader_wake = threading.Event()
        self._events: queue.Queue = queue.Queue()
        self._responses: dict[int, queue.Queue] = {}
        self._responses_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._request_id = 0
        self._reader: Optional[threading.Thread] = None
        self._opener: Optional[threading.Thread] = None
        self._close_thread: Optional[threading.Thread] = None
        self._writers: set[threading.Thread] = set()
        self._threads_lock = threading.Lock()

    def connect(self, timeout: float) -> bool:
        if self._stream is not None:
            return True
        if self._closed.is_set():
            return False
        timeout = max(0.001, float(timeout))
        deadline = time.monotonic() + timeout
        # WaitNamedPipeW returns immediately with ERROR_FILE_NOT_FOUND while
        # mpv is still starting and has not created the named pipe yet.  A
        # single call therefore races every cold start.  Poll inside the same
        # total deadline; this runs on the renderer preparation thread, never
        # the UI or network thread.
        pipe_ready = False
        while not self._closed.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if self._pipe_waiter(self._endpoint, min(0.100, remaining)):
                pipe_ready = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.010, remaining))
        if not pipe_ready:
            self._closed.set()
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            self._closed.set()
            return False

        result: queue.Queue = queue.Queue(maxsize=1)

        def _open() -> None:
            try:
                stream = self._stream_opener(self._endpoint)
            except Exception as exc:
                result.put(exc)
            else:
                if self._closed.is_set():
                    try:
                        cancel = getattr(stream, "cancel", None)
                        if callable(cancel):
                            cancel()
                        stream.close()
                    except Exception:
                        pass
                    return
                result.put(stream)

        opener = threading.Thread(target=_open, name="broadcast-mpv-ipc-open", daemon=True)
        self._opener = opener
        opener.start()
        try:
            opened = result.get(timeout=max(0.001, remaining))
        except queue.Empty:
            self._closed.set()
            return False
        if isinstance(opened, BaseException):
            self._closed.set()
            return False
        if self._closed.is_set():
            try:
                cancel = getattr(opened, "cancel", None)
                if callable(cancel):
                    cancel()
                opened.close()
            except Exception:
                pass
            return False
        self._stream = opened
        self._reader = threading.Thread(
            target=self._reader_loop,
            name="broadcast-mpv-ipc-read",
            daemon=True,
        )
        self._reader.start()
        return True

    def _reader_loop(self) -> None:
        stream = self._stream
        pending = bytearray()

        def _dispatch(raw: bytes) -> None:
            if not raw:
                raise OSError("mpv IPC closed")
            try:
                message = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return
            if not isinstance(message, dict):
                return
            request_id = message.get("request_id")
            if isinstance(request_id, int):
                with self._responses_lock:
                    response = self._responses.get(request_id)
                if response is not None:
                    response.put(message)
                    return
            if message.get("event"):
                self._events.put(message)

        idle_wait = _IPC_IDLE_MIN_POLL_SECONDS
        try:
            while not self._closed.is_set() and stream is not None:
                read_available = getattr(stream, "read_available", None)
                if callable(read_available):
                    # Serialize the short non-blocking read with writes on the
                    # same Windows pipe handle. A response stays on this exact
                    # connection, so opening a separate write handle is invalid.
                    with self._write_lock:
                        chunk = read_available()
                    if not chunk:
                        with self._responses_lock:
                            has_pending = bool(self._responses)
                        if has_pending:
                            wait_s = _IPC_ACTIVE_POLL_SECONDS
                            idle_wait = _IPC_IDLE_MIN_POLL_SECONDS
                        else:
                            wait_s = idle_wait
                            idle_wait = min(_IPC_IDLE_MAX_POLL_SECONDS, idle_wait * 1.5)
                        self._reader_wake.wait(wait_s)
                        self._reader_wake.clear()
                        continue
                    idle_wait = _IPC_IDLE_MIN_POLL_SECONDS
                    pending.extend(chunk)
                    while True:
                        newline = pending.find(b"\n")
                        if newline < 0:
                            break
                        raw = bytes(pending[:newline])
                        del pending[:newline + 1]
                        _dispatch(raw)
                    continue
                _dispatch(stream.readline())
        except Exception as exc:
            if not self._closed.is_set():
                self._events.put(exc)

    def command(self, command, timeout: float):
        if self._closed.is_set() or self._stream is None:
            raise OSError("mpv IPC is not connected")
        timeout = max(0.001, float(timeout))
        with self._responses_lock:
            self._request_id += 1
            request_id = self._request_id
            response: queue.Queue = queue.Queue(maxsize=1)
            self._responses[request_id] = response
        payload = (
            json.dumps(
                {"command": list(command), "request_id": request_id},
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        write_result: queue.Queue = queue.Queue(maxsize=1)

        def _write() -> None:
            try:
                with self._write_lock:
                    self._stream.write(payload)
                self._reader_wake.set()
                write_result.put(None)
            except Exception as exc:
                write_result.put(exc)
            finally:
                with self._threads_lock:
                    self._writers.discard(threading.current_thread())

        started = time.monotonic()
        writer = threading.Thread(target=_write, name="broadcast-mpv-ipc-write", daemon=True)
        with self._threads_lock:
            self._writers.add(writer)
        writer.start()
        try:
            write_error = write_result.get(timeout=timeout)
            if write_error is not None:
                raise write_error
            remaining = max(0.001, timeout - (time.monotonic() - started))
            message = response.get(timeout=remaining)
        except queue.Empty as exc:
            self.close()
            raise TimeoutError("mpv IPC command timed out") from exc
        finally:
            with self._responses_lock:
                self._responses.pop(request_id, None)
        error = message.get("error")
        if error not in (None, "success"):
            raise MpvCommandError(f"mpv IPC error: {error}")
        return message.get("data")

    def wait_event(self, timeout: float):
        try:
            event = self._events.get(timeout=max(0.001, float(timeout)))
        except queue.Empty:
            return None
        if isinstance(event, BaseException):
            raise event
        return event

    def close(self) -> None:
        self._closed.set()
        self._reader_wake.set()
        stream, self._stream = self._stream, None
        with self._threads_lock:
            should_start_close = stream is not None and self._close_thread is None
        if should_start_close:
            def _close_stream() -> None:
                try:
                    cancel = getattr(stream, "cancel", None)
                    if callable(cancel):
                        cancel()
                    stream.close()
                except Exception:
                    pass

            close_thread = threading.Thread(
                target=_close_stream,
                name="broadcast-mpv-ipc-close",
                daemon=True,
            )
            with self._threads_lock:
                if self._close_thread is None:
                    self._close_thread = close_thread
                    close_thread.start()

        deadline = time.monotonic() + _DEFAULT_IPC_CLOSE_TIMEOUT
        current = threading.current_thread()
        with self._threads_lock:
            tracked = list(self._writers)
        tracked.extend((self._opener, self._reader, self._close_thread))
        for thread in tracked:
            if thread is None or thread is current or not thread.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)


class MpvBroadcastRenderer:
    """Bounded, prediction-safe mpv backend for a single broadcast surface."""

    def __init__(
        self,
        mpv_path: str = "mpv.exe",
        *,
        process_factory: Callable = subprocess.Popen,
        ipc_factory: Callable[[str], object] = MpvJsonIpc,
        queue_size: int = _MAX_QUEUE_SIZE,
        ipc_timeout: float = _DEFAULT_IPC_TIMEOUT,
        readiness_timeout: float = _DEFAULT_READINESS_TIMEOUT,
        readiness_retry_interval: float = _DEFAULT_READINESS_RETRY_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        readiness_probe_path_factory: Callable[[], Path] = _default_readiness_probe_path,
    ) -> None:
        queue_size = int(queue_size)
        if queue_size <= 0 or queue_size > _MAX_QUEUE_SIZE:
            raise ValueError(f"queue_size must be between 1 and {_MAX_QUEUE_SIZE}")
        self._mpv_path = str(mpv_path)
        self._process_factory = process_factory
        self._ipc_factory = ipc_factory
        self._ipc_timeout = max(0.01, float(ipc_timeout))
        self._readiness_timeout = max(0.1, float(readiness_timeout))
        self._readiness_retry_interval = max(
            0.01, float(readiness_retry_interval),
        )
        self._clock = clock
        self._readiness_probe_path_factory = readiness_probe_path_factory
        self._queue: queue.Queue = queue.Queue(maxsize=queue_size)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._closed = False
        self._started = False
        self._accepting = True
        self._error = ""
        self._hardware_active = False
        self._vo_ready = False
        self._awaiting_keyframe = False
        self._dropped_frames = 0
        self._first_frame = False
        self._readiness_pending = False
        self._readiness_deadline = 0.0
        self._next_readiness_probe_at = 0.0
        self._process = None
        self._ipc = None
        self._writer: Optional[threading.Thread] = None
        self._monitor: Optional[threading.Thread] = None
        self._cleanup_thread: Optional[threading.Thread] = None
        self._cleanup_started = False
        self._stdin_close_thread: Optional[threading.Thread] = None
        self._lifecycle_generation = 0
        self._received_rate = SlidingRate()

    @staticmethod
    def _new_ipc_endpoint() -> str:
        return rf"\\.\pipe\classroom-screenbroadcast-{os.getpid()}-{uuid.uuid4().hex}"

    def start(self, parent_hwnd: int, width: int, height: int) -> bool:
        if not isinstance(parent_hwnd, int) or parent_hwnd <= 0:
            raise ValueError("parent_hwnd must be a positive window handle")
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("renderer dimensions must be positive")
        with self._lock:
            if self._started:
                return not bool(self._error)
            if self._closed or self._error:
                return False
            endpoint = self._new_ipc_endpoint()
            args = build_broadcast_mpv_args(self._mpv_path, parent_hwnd, endpoint)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                self._process = self._process_factory(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                    creationflags=creationflags,
                )
            except Exception:
                self._set_error("process_start_failed")
                self._close_resources()
                return False
            if self._process.stdin is None:
                self._set_error("pipe_unavailable")
                self._close_resources()
                return False
            try:
                self._ipc = self._ipc_factory(endpoint)
                if not self._ipc.connect(self._ipc_timeout):
                    raise OSError("mpv IPC unavailable")
            except Exception:
                self._set_error("ipc_connect_failed")
                self._close_resources()
                return False
            self._lifecycle_generation += 1
            self._started = True
            self._writer = threading.Thread(
                target=self._writer_loop,
                name="broadcast-mpv-writer",
                daemon=True,
            )
            self._monitor = threading.Thread(
                target=self._monitor_loop,
                name="broadcast-mpv-monitor",
                daemon=True,
            )
            self._writer.start()
            self._monitor.start()
            return True

    def push_h264(self, header: dict, payload: bytes) -> bool:
        frame = bytes(payload)
        is_key = _is_annexb_keyframe(header, frame)
        with self._lock:
            if not self._accepting or self._closed or self._error:
                return False
            if self._process is not None:
                returncode = self._process.poll()
                if returncode is not None:
                    self._terminal_failure(f"process_exited:{returncode}")
                    return False
            if self._awaiting_keyframe:
                if not is_key:
                    self._dropped_frames += 1
                    return True
                self._awaiting_keyframe = False
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                # Drop queued delta backlog and resync cleanly on next IDR/SPS
                # instead of killing mpv with a fatal queue_overflow error.
                drained = 0
                while True:
                    try:
                        item = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if item is _STOP:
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
                        self._queue.put_nowait(frame)
                    except queue.Full:
                        self._dropped_frames += 1
                        self._awaiting_keyframe = True
                else:
                    self._dropped_frames += 1
                    self._awaiting_keyframe = True
                _logger.debug(
                    "mpv queue full; dropped=%d awaiting_keyframe=%s",
                    drained + (0 if is_key else 1), self._awaiting_keyframe,
                )
            self._received_rate.mark(now=self._clock())
            self._arm_readiness_probe_locked()
            return True

    def _arm_readiness_probe_locked(self) -> None:
        if self._first_frame or self._readiness_pending or self._error or self._closed:
            return
        now = time.monotonic()
        self._readiness_pending = True
        self._readiness_deadline = now + self._readiness_timeout
        self._next_readiness_probe_at = now

    def _arm_readiness_probe(self) -> None:
        with self._lock:
            self._arm_readiness_probe_locked()

    def _writer_loop(self) -> None:
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.1)
            except queue.Empty:
                if self._process_exited():
                    return
                continue
            if frame is _STOP:
                return
            try:
                process = self._process
                if process is None or process.poll() is not None or process.stdin is None:
                    returncode = None if process is None else process.poll()
                    raise BrokenPipeError(f"process exited: {returncode}")
                remaining = memoryview(frame)
                while remaining:
                    written = process.stdin.write(remaining)
                    if written is None:
                        break
                    count = int(written)
                    if count <= 0 or count > len(remaining):
                        raise BrokenPipeError("invalid mpv stdin write length")
                    remaining = remaining[count:]
            except Exception as exc:
                process = self._process
                returncode = None if process is None else process.poll()
                reason = (
                    f"process_exited:{returncode}"
                    if returncode is not None else "pipe_write_failed"
                )
                _logger.warning(
                    "mpv stdin write failed: reason=%s error=%r", reason, exc,
                )
                self._terminal_failure(reason)
                return
            finally:
                self._queue.task_done()

    def _monitor_loop(self) -> None:
        while not self._stop.is_set():
            if self._process_exited():
                return
            try:
                event = self._ipc.wait_event(0.1) if self._ipc is not None else None
            except Exception:
                self._terminal_failure("ipc_read_failed")
                return
            if not isinstance(event, dict):
                self._run_readiness_probe_if_due()
                continue
            if event.get("event") == "video-reconfig":
                self._arm_readiness_probe()
            self._run_readiness_probe_if_due()
            # JSON IPC playback/time-position events do not prove that the VO
            # presented a frame.  A separate VO readiness probe owns hardware
            # confirmation; unrelated events are deliberately ignored here.

    def _run_readiness_probe_if_due(self) -> None:
        now = time.monotonic()
        with self._lock:
            if not self._readiness_pending or self._closed or self._error:
                return
            if now >= self._readiness_deadline:
                timed_out = True
            elif now < self._next_readiness_probe_at:
                return
            else:
                timed_out = False
                self._next_readiness_probe_at = now + self._readiness_retry_interval
        if timed_out:
            self._terminal_failure("hardware_readiness_timeout")
            return
        self._probe_vo_readiness()

    def _probe_vo_readiness(self) -> None:
        with self._lock:
            if self._first_frame or self._closed or self._error:
                return
            ipc = self._ipc
            process = self._process
            generation = self._lifecycle_generation
        if ipc is None:
            return
        command_ok, vo_configured = self._readiness_command(
            ipc, ["get_property", "vo-configured"]
        )
        if command_ok is None:
            return
        vo_ready = (command_ok is True and vo_configured is True)
        if not vo_ready:
            dw_ok, dwidth = self._readiness_command(
                ipc, ["get_property", "dwidth"]
            )
            if dw_ok is None:
                return
            try:
                vo_ready = bool(dw_ok and dwidth is not None and int(dwidth) > 0)
            except (TypeError, ValueError):
                vo_ready = False
        if not vo_ready:
            return
        command_ok, hwdec = self._readiness_command(
            ipc, ["get_property", "hwdec-current"]
        )
        if command_ok is None:
            return
        normalized = str(hwdec or "").strip().lower() if command_ok else ""
        hw_active = bool(normalized and normalized != "no")
        with self._lock:
            if (
                self._closed
                or self._stop.is_set()
                or self._error
                or self._ipc is not ipc
                or self._process is not process
                or process is None
                or self._lifecycle_generation != generation
            ):
                return
            try:
                if process.poll() is not None:
                    return
            except Exception:
                return
            self._first_frame = True
            self._vo_ready = True
            self._hardware_active = hw_active
            self._readiness_pending = False
        if hw_active:
            _logger.info("mpv hardware decoder active: hwdec-current=%s", normalized)
        else:
            _logger.info(
                "mpv GPU-rendered software decode active: hwdec-current=%s",
                normalized or "no",
            )

    def _readiness_command(self, ipc, command):
        try:
            return True, ipc.command(command, timeout=self._ipc_timeout)
        except MpvCommandError:
            return False, None
        except Exception as exc:
            _logger.warning(
                "mpv readiness command failed: command=%s error=%r",
                command, exc,
            )
            self._terminal_failure("ipc_command_failed")
            return None, None

    def _process_exited(self) -> bool:
        process = self._process
        if process is None:
            return False
        returncode = process.poll()
        if returncode is None:
            return False
        self._terminal_failure(f"process_exited:{returncode}")
        return True

    def _set_error(self, reason: str) -> None:
        with self._lock:
            self._lifecycle_generation += 1
            if not self._error:
                self._error = str(reason)
            self._accepting = False
            self._hardware_active = False
            self._vo_ready = False
            self._readiness_pending = False
            self._stop.set()

    def _terminal_failure(self, reason: str) -> None:
        self._set_error(reason)
        self._schedule_cleanup()

    def _schedule_cleanup(self) -> None:
        with self._lock:
            if self._cleanup_started:
                return
            self._cleanup_started = True
            self._cleanup_thread = threading.Thread(
                target=self._close_resources,
                name="broadcast-mpv-cleanup",
                daemon=True,
            )
            self._cleanup_thread.start()

    def _ipc_command(self, command) -> bool:
        with self._lock:
            if self._closed or self._error or not self._started or self._ipc is None:
                return False
            ipc = self._ipc
        try:
            ipc.command(command, timeout=self._ipc_timeout)
            return True
        except Exception:
            self._terminal_failure("ipc_command_failed")
            return False

    def set_paused(self, value: bool) -> None:
        self._ipc_command(["set_property", "pause", bool(value)])

    def screenshot(self, path: str) -> bool:
        target = Path(path)
        try:
            if target.exists():
                target.unlink()
        except OSError:
            return False
        if not self._ipc_command(["screenshot-to-file", str(target), "video"]):
            return False
        return target.is_file()

    @property
    def vo_ready(self) -> bool:
        with self._lock:
            return self._vo_ready and not self._closed and not bool(self._error)

    @property
    def dropped_frames(self) -> int:
        with self._lock:
            return self._dropped_frames

    def stats(self) -> RendererStats:
        with self._lock:
            now = self._clock()
            if self._hardware_active:
                name = "mpv_hw"
            elif self._vo_ready:
                name = "mpv_sw"
            else:
                name = "mpv"
            return RendererStats(
                renderer=name,
                hardware_active=self._hardware_active,
                received_fps=self._received_rate.snapshot(now=now),
                displayed_fps=None,
                queue_depth=self._queue.qsize(),
                error=self._error,
            )

    def _close_resources(self) -> None:
        with self._lock:
            self._lifecycle_generation += 1
            self._hardware_active = False
            self._vo_ready = False
            ipc, self._ipc = self._ipc, None
            process, self._process = self._process, None
        if ipc is not None:
            try:
                ipc.close()
            except Exception:
                pass
        if process is None:
            self._join_stdin_close()
            return
        stdin = getattr(process, "stdin", None)
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1.0)
                except (subprocess.TimeoutExpired, TimeoutError):
                    process.kill()
                    process.wait(timeout=1.0)
        except Exception:
            pass
        if stdin is not None:
            self._close_stdin_bounded(stdin)

    def _close_stdin_bounded(self, stdin) -> None:
        with self._lock:
            thread = self._stdin_close_thread
            if thread is None:
                def _close() -> None:
                    try:
                        stdin.close()
                    except Exception:
                        pass

                thread = threading.Thread(
                    target=_close,
                    name="broadcast-mpv-stdin-close",
                    daemon=True,
                )
                self._stdin_close_thread = thread
                thread.start()
        if thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=_DEFAULT_IPC_CLOSE_TIMEOUT)

    def _join_stdin_close(self) -> None:
        thread = self._stdin_close_thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=_DEFAULT_IPC_CLOSE_TIMEOUT)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._accepting = False
                self._lifecycle_generation += 1
                self._hardware_active = False
                self._stop.set()
                try:
                    self._queue.put_nowait(_STOP)
                except queue.Full:
                    pass
            self._close_resources()
        current = threading.current_thread()
        for thread in (self._writer, self._monitor, self._cleanup_thread):
            if thread is not None and thread is not current:
                thread.join(timeout=1.0)
