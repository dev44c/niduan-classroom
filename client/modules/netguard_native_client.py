"""Native C++20 NetGuard engine bridge & supervisor (classroom_netguard.exe).

Communicates over an authenticated single-instance local Named Pipe (with
--stdio fallback for headless tests) using the unified 4-byte LE length + UTF-8
JSON envelope shared with classroom_xfer / classroom_ui_host.
"""
from __future__ import annotations

import base64
from collections import defaultdict
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional, Union
import uuid

from client.config import load_config
from netguard import db as ng_db
from netguard.config import DEFAULT_SCAN_DOMAINS, BlockAction

logger = logging.getLogger("client.modules.netguard_native")

_MAX_JSON_FRAME = 1024 * 1024


def find_netguard_exe() -> Optional[Path]:
    """Locate classroom_netguard.exe in client/native or frozen bundle dirs."""
    candidates: list[Path] = []
    here = Path(__file__).resolve()
    candidates.append(here.parent.parent / "native" / "classroom_netguard.exe")
    candidates.append(Path(sys.executable).resolve().parent / "native" / "classroom_netguard.exe")
    candidates.append(Path(sys.executable).resolve().parent / "client" / "native" / "classroom_netguard.exe")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "client" / "native" / "classroom_netguard.exe")
        candidates.append(Path(meipass) / "native" / "classroom_netguard.exe")
    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def is_available() -> bool:
    """Return True if native C++ NetGuard engine is enabled and executable exists."""
    if sys.platform != "win32":
        return False
    try:
        cfg = load_config().native
        if not getattr(cfg, "netguard_engine_enabled", True):
            return False
    except Exception:
        pass
    return find_netguard_exe() is not None


def _encode_json_frame(obj: dict) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > _MAX_JSON_FRAME:
        raise ValueError(f"IPC frame too large: {len(raw)}")
    return struct.pack("<I", len(raw)) + raw


class _WinPipeTransport:
    """Overlapped Windows Named Pipe transport matching classroom::PipeChannel."""

    def __init__(self, pipe_name: str, handle: Any):
        self.pipe_name = pipe_name
        self._handle = handle
        self._closed = threading.Event()
        self._lifecycle = threading.Lock()
        self._write_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._active_ops = 0

    @classmethod
    def create(cls) -> "_WinPipeTransport":
        import win32pipe  # type: ignore[import-not-found]

        pipe_name = f"\\\\.\\pipe\\classroom-netguard-{os.getpid()}-{uuid.uuid4().hex}"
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
            pipe_name, open_mode, pipe_mode, 1, 65536, 65536, 0, None,
        )
        return cls(pipe_name, handle)

    def _io(self, op_fn: Callable[[Any, Any], Any], timeout: Optional[float]) -> tuple[int, Any]:
        import pywintypes  # type: ignore[import-not-found]
        import win32event  # type: ignore[import-not-found]
        import win32file  # type: ignore[import-not-found]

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
        import win32pipe  # type: ignore[import-not-found]

        try:
            self._io(lambda h, o: win32pipe.ConnectNamedPipe(h, o), timeout)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 535:
                raise
        client_pid = win32pipe.GetNamedPipeClientProcessId(self._handle)
        if expected_pid and client_pid != expected_pid:
            raise PermissionError(f"unexpected netguard client pid={client_pid} expected={expected_pid}")

    def _read_exact(self, size: int, timeout: Optional[float]) -> bytes:
        import win32file  # type: ignore[import-not-found]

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
        import win32file  # type: ignore[import-not-found]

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
    """Length-prefixed binary stdio transport for tests & pywin32-less fallback."""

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
    def _read_exact(stream: Any, size: int) -> bytes:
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


def _keyword_tuple_to_dict(item: tuple) -> dict[str, Any]:
    kw = str(item[0]).strip()
    mtype = str(item[1] if len(item) >= 2 else "any") or "any"
    sev = str(item[3] if len(item) >= 4 else "auto") or "auto"
    excl = str(item[4] if len(item) >= 5 else "")
    try:
        th = int(item[5] if len(item) >= 6 else 100)
    except (TypeError, ValueError):
        th = 100
    return {
        "keyword": kw,
        "match_type": mtype,
        "severity": sev,
        "exclude_words": excl,
        "threshold": th,
    }


def _domain_tuple_to_dict(item: tuple) -> dict[str, str]:
    pat = str(item[0]).strip()
    pp = str(item[1]) if len(item) >= 3 else ""
    src = str(item[2] if len(item) >= 3 else (item[1] if len(item) == 2 else "global"))
    return {"pattern": pat, "path_prefix": pp, "source": src}


class NativeNetGuardRuntime:
    """Runtime supervisor managing classroom_netguard.exe with transparent Python fallback."""

    def __init__(
        self,
        exe_path: Optional[Path] = None,
        *,
        use_stdio: bool = False,
        fallback_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._exe_override = exe_path
        self._use_stdio = bool(use_stdio)
        self._fallback_factory = fallback_factory

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._transport: Optional[Union[_WinPipeTransport, _StdioTransport]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._pending_lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._req_seq = 0
        self._generation = f"ng-{uuid.uuid4().hex[:8]}"
        self._stopping = False

        self._intended_running = False
        self._last_wfp: Optional[bool] = None
        self._using_fallback = False
        self._fallback_runtime: Any = None
        self._restart_failures = 0
        self._restarting = False

    def _get_fallback(self) -> Any:
        if self._fallback_runtime is None:
            if self._fallback_factory is not None:
                self._fallback_runtime = self._fallback_factory()
            else:
                from netguard.runtime import get_runtime
                self._fallback_runtime = get_runtime()
        return self._fallback_runtime

    def _resolve_exe(self) -> Path:
        exe = self._exe_override or find_netguard_exe()
        if exe is None or not exe.is_file():
            raise FileNotFoundError("classroom_netguard.exe not found")
        return exe

    def _strict_browser_wfp(self) -> bool:
        try:
            return bool(getattr(load_config().native, "netguard_strict_browser_wfp", False))
        except Exception:
            return False

    def _is_running_proc(self) -> bool:
        with self._lock:
            return (
                self._proc is not None
                and self._proc.poll() is None
                and self._transport is not None
            )

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._stopping:
                return False
            if self._is_running_proc():
                return True
            self._cleanup_locked()

            try:
                exe = self._resolve_exe()
            except FileNotFoundError as exc:
                logger.warning("native netguard binary missing: %s", exc)
                return False

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self._generation = f"ng-{uuid.uuid4().hex[:8]}"
            use_pipe = (sys.platform == "win32") and not self._use_stdio

            transport: Optional[Union[_WinPipeTransport, _StdioTransport]] = None
            proc: Optional[subprocess.Popen] = None

            if use_pipe:
                try:
                    pipe_tr = _WinPipeTransport.create()
                    try:
                        cmd = [
                            str(exe),
                            "--pipe", pipe_tr.pipe_name,
                            "--server-pid", str(os.getpid()),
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
                except Exception as exc:
                    logger.warning("native netguard NamedPipe startup failed: %r; trying stdio", exc)
                    use_pipe = False

            if not use_pipe:
                try:
                    proc = subprocess.Popen(
                        [str(exe), "--stdio"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        creationflags=creationflags,
                    )
                    transport = _StdioTransport(proc)
                except Exception as exc:
                    logger.error("native netguard stdio spawn failed: %r", exc)
                    return False

            self._proc = proc
            self._transport = transport
            self._reader_thread = threading.Thread(
                target=self._reader_loop, args=(transport,), daemon=True, name="netguard-native-reader"
            )
            self._reader_thread.start()
            logger.info("classroom_netguard.exe started (pid=%s)", proc.pid if proc else 0)
            return True

    def _cleanup_locked(self) -> None:
        tr = self._transport
        proc = self._proc
        self._transport = None
        self._proc = None
        if tr is not None:
            try:
                tr.close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                pass

    def _reader_loop(self, transport: Union[_WinPipeTransport, _StdioTransport]) -> None:
        unexpected = False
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

                if kind == "event":
                    self._handle_event(op, payload)
                    continue
                if kind == "reply":
                    req_id = msg.get("id")
                    with self._pending_lock:
                        slot = self._pending.pop(req_id, None)
                    if slot is not None:
                        slot["result"] = payload
                        slot["event"].set()
        except Exception:
            unexpected = not self._stopping
        finally:
            self._fail_all_pending("native_process_disconnected")
            if unexpected and self._intended_running and not self._using_fallback:
                threading.Thread(
                    target=self._supervise_restart, daemon=True, name="netguard-native-restart"
                ).start()

    def _fail_all_pending(self, reason: str) -> None:
        with self._pending_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for slot in items:
            slot["result"] = {"ok": False, "error": reason}
            slot["event"].set()

    def _handle_event(self, op: str, payload: dict) -> None:
        if op == "audit_batch":
            entries = payload.get("entries") or []
            if not entries:
                return
            try:
                from netguard.audit.logger import AuditEntry, _bulk_write
                batch: list[AuditEntry] = []
                for e in entries:
                    if not isinstance(e, dict):
                        continue
                    extras = e.get("extras") if isinstance(e.get("extras"), dict) else {}
                    batch.append(AuditEntry(
                        ts=str(e.get("ts", "") or ""),
                        kind=str(e.get("kind", "http") or "http"),
                        domain=str(e.get("domain", "") or ""),
                        url=str(e.get("url", "") or ""),
                        title=str(e.get("title", "") or ""),
                        matched_rule=str(e.get("matched_rule", "") or ""),
                        matched_keyword=str(e.get("matched_keyword", "") or ""),
                        blocked=bool(e.get("blocked", False)),
                        category=str(e.get("category", "") or ""),
                        extras=dict(extras),
                    ))
                if batch:
                    _bulk_write(batch)
            except Exception as exc:
                logger.warning("native audit_batch persist failed: %r", exc)
            return

        if op == "stats_batch":
            items = payload.get("items") or []
            if not items:
                return
            try:
                from netguard.audit.stats import _persist
                now = datetime.now()
                hour_b = now.strftime("%Y-%m-%dT%H")
                day_b = now.strftime("%Y-%m-%d")
                hourly: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
                daily: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    dom = str(item.get("domain", "") or "")
                    if not dom:
                        continue
                    q = int(item.get("queries", 0) or 0)
                    b = int(item.get("blocked", 0) or 0)
                    hourly[(hour_b, dom)][0] += q
                    hourly[(hour_b, dom)][1] += b
                    daily[(day_b, dom)][0] += q
                    daily[(day_b, dom)][1] += b
                if hourly or daily:
                    _persist(hourly, daily)
            except Exception as exc:
                logger.warning("native stats_batch persist failed: %r", exc)

    def _request(self, op: str, payload: Optional[dict] = None, *, timeout: float = 30.0) -> dict:
        if not self._ensure_started():
            return {"ok": False, "error": "native_not_started"}
        with self._lock:
            transport = self._transport
            gen = self._generation
            if transport is None:
                return {"ok": False, "error": "native_not_started"}
            self._req_seq += 1
            req_id = self._req_seq

        ev = threading.Event()
        slot: dict[str, Any] = {"event": ev, "result": None}
        with self._pending_lock:
            self._pending[req_id] = slot

        envelope = {
            "version": 1,
            "generation": gen,
            "kind": "request",
            "id": req_id,
            "op": op,
            "payload": payload or {},
        }
        try:
            transport.write_frame(envelope, timeout=min(10.0, timeout))
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            return {"ok": False, "error": f"pipe_write_failed: {exc}"}

        if not ev.wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            return {"ok": False, "error": f"native_timeout:{op}"}
        return slot["result"] or {"ok": False, "error": "empty_reply"}

    def _sync_state_to_native(self) -> None:
        """Push current rules and block action from netguard.db to running process."""
        try:
            ver = ng_db.get_rules_version()
            blk = [_domain_tuple_to_dict(r) for r in ng_db.list_enabled_block_patterns()]
            alw = [{"pattern": str(r[0]), "source": str(r[1])} for r in ng_db.list_enabled_allow_patterns()]
            kws = [
                _keyword_tuple_to_dict(r)
                for r in ng_db.list_enabled_keywords_detailed()
            ]
            scn_rows = ng_db.list_enabled_scan_patterns()
            if scn_rows:
                scn = [_domain_tuple_to_dict(r) for r in scn_rows]
            else:
                scn = [{"pattern": d, "path_prefix": "", "source": "global"} for d in DEFAULT_SCAN_DOMAINS]
            sa_raw = ng_db.get_setting("scan_all", "")
            scan_all = (sa_raw == "1") if sa_raw in ("0", "1") else False
            self._request("apply_rules", {
                "rules_version": ver,
                "block": blk,
                "allow": alw,
                "keywords": kws,
                "scan": scn,
                "scan_all": scan_all,
            }, timeout=10.0)
        except Exception as exc:
            logger.warning("sync rules to native failed: %r", exc)

        try:
            act = ng_db.get_setting("block_action", BlockAction.DEFAULT) or BlockAction.DEFAULT
            redir = ng_db.get_setting("block_redirect_url", "") or ""
            custom = ng_db.get_setting("block_custom_html", "") or ""
            self._request("set_block_action", {
                "action": act,
                "redirect_url": redir,
                "custom_html": custom,
            }, timeout=5.0)
        except Exception:
            pass

    def _supervise_restart(self) -> None:
        with self._lock:
            if self._restarting or self._stopping or not self._intended_running:
                return
            self._restarting = True
        try:
            for backoff in (1.0, 3.0, 5.0):
                time.sleep(backoff)
                if self._stopping or not self._intended_running:
                    return
                if self._ensure_started():
                    self._sync_state_to_native()
                    res = self._request("enable", {
                        "wfp": True if self._last_wfp is None else bool(self._last_wfp),
                        "strict_browser_wfp": self._strict_browser_wfp(),
                    }, timeout=45.0)
                    if res.get("ok"):
                        self._restart_failures = 0
                        logger.warning("classroom_netguard.exe restarted and restored successfully")
                        return
            # Native restart exhausted -> activate Python fallback cleanly
            logger.error("native netguard restart exhausted; switching to Python asyncio fallback")
            self._using_fallback = True
            self._get_fallback().enable(wfp=self._last_wfp)
        finally:
            with self._lock:
                self._restarting = False

    # ------------------------------------------------------------------
    # Public Runtime-compatible API
    # ------------------------------------------------------------------
    def ping(self) -> dict:
        return self._request("ping", {}, timeout=5.0)

    def test_match_domain(self, domain: str) -> dict:
        return self._request("test_match_domain", {"domain": domain}, timeout=5.0)

    def test_match_url(self, url: str) -> dict:
        return self._request("test_match_url", {"url": url}, timeout=5.0)

    def test_scan_html(self, url: str, html: str, content_type: str = "text/html; charset=utf-8") -> dict:
        return self._request("test_scan_html", {
            "url": url,
            "html": html,
            "content_type": content_type,
        }, timeout=10.0)

    def enable(self, wfp: Optional[bool] = None) -> dict:
        self._intended_running = True
        self._last_wfp = wfp
        if self._using_fallback:
            return self._get_fallback().enable(wfp=wfp)

        if not self._ensure_started():
            logger.warning("native netguard unavailable -> falling back to Python runtime")
            self._using_fallback = True
            return self._get_fallback().enable(wfp=wfp)

        self._sync_state_to_native()
        payload: dict[str, Any] = {
            "strict_browser_wfp": self._strict_browser_wfp(),
        }
        if wfp is not None:
            payload["wfp"] = bool(wfp)
        res = self._request("enable", payload, timeout=60.0)
        if not res.get("ok"):
            logger.warning("native netguard enable failed (%s) -> falling back to Python runtime", res.get("error"))
            with self._lock:
                self._cleanup_locked()
            self._using_fallback = True
            return self._get_fallback().enable(wfp=wfp)
        return res

    def disable(self) -> dict:
        self._intended_running = False
        if self._using_fallback:
            res = self._get_fallback().disable()
            self._using_fallback = False
            return res
        if not self._is_running_proc():
            try:
                from netguard.platform import windows as pw
                if pw.is_windows() and pw.detect_residual_hijack().get("has_residue"):
                    pw.restore_all_system_changes()
                    pw.flush_os_dns_cache()
            except Exception:
                pass
            return {"ok": True, "already_disabled": True}
        return self._request("disable", {}, timeout=20.0)

    def set_wfp_enabled(self, enabled: bool) -> dict:
        self._last_wfp = bool(enabled)
        if self._using_fallback:
            return self._get_fallback().set_wfp_enabled(enabled)
        if not self._is_running_proc():
            return {"ok": True, "skipped": "not_running", "wfp_enabled": bool(enabled)}
        return self._request("set_wfp", {
            "enabled": bool(enabled),
            "strict_browser_wfp": self._strict_browser_wfp(),
        }, timeout=20.0)

    def apply_rules(
        self,
        block_patterns: Iterable[tuple[str, ...]],
        allow_patterns: Iterable[tuple[str, str]],
        keywords: Iterable[tuple[str, ...]],
        rules_version: str,
        scan_patterns: Optional[Iterable[tuple[str, ...]]] = None,
        scan_all: Optional[bool] = None,
    ) -> dict:
        block_list = list(block_patterns)
        allow_list = list(allow_patterns)
        kw_list = list(keywords)
        scan_list = list(scan_patterns) if scan_patterns is not None else None

        try:
            ng_db.replace_all_rules(
                block_list, allow_list, kw_list, rules_version, scan_patterns=scan_list,
            )
            if scan_all is not None:
                ng_db.set_setting("scan_all", "1" if scan_all else "0")
        except Exception as exc:
            logger.exception("apply_rules DB persist failed")
            return {"ok": False, "error": str(exc)}

        if self._using_fallback:
            return self._get_fallback().apply_rules(
                block_list, allow_list, kw_list, rules_version,
                scan_patterns=scan_list, scan_all=scan_all,
            )

        if self._is_running_proc():
            payload: dict[str, Any] = {
                "rules_version": str(rules_version),
                "block": [_domain_tuple_to_dict(r) for r in block_list],
                "allow": [{"pattern": str(r[0]), "source": str(r[1] if len(r) > 1 else "global")} for r in allow_list],
                "keywords": [_keyword_tuple_to_dict(r) for r in kw_list],
            }
            if scan_list is not None:
                payload["scan"] = [_domain_tuple_to_dict(r) for r in scan_list]
            if scan_all is not None:
                payload["scan_all"] = bool(scan_all)
            return self._request("apply_rules", payload, timeout=10.0)

        return {"ok": True, "rules_version": str(rules_version)}

    def set_block_action(self, action: str, redirect_url: str = "", custom_html: str = "") -> dict:
        act = (action or BlockAction.DEFAULT).strip().lower()
        if act not in BlockAction.ALL:
            return {"ok": False, "error": f"invalid action: {action}"}
        ng_db.set_setting("block_action", act)
        if act == BlockAction.REDIRECT:
            ng_db.set_setting("block_redirect_url", redirect_url or "")
        ng_db.set_setting("block_custom_html", custom_html or "")

        if self._using_fallback:
            return self._get_fallback().set_block_action(act, redirect_url, custom_html)
        if self._is_running_proc():
            return self._request("set_block_action", {
                "action": act,
                "redirect_url": redirect_url or "",
                "custom_html": custom_html or "",
            }, timeout=5.0)
        return {"ok": True, "action": act}

    def refresh(self) -> dict:
        if self._using_fallback:
            return self._get_fallback().refresh()
        if not self._is_running_proc():
            return {"ok": True, "skipped": "not_running"}
        return self._request("refresh", {}, timeout=8.0)

    def status(self, *, with_checks: bool = False) -> dict:
        if self._using_fallback:
            return self._get_fallback().status(with_checks=with_checks)
        if self._is_running_proc():
            res = self._request("status", {"with_checks": bool(with_checks)}, timeout=5.0)
            if res.get("ok"):
                return res
        # Lightweight status when native daemon hasn't been enabled yet
        from netguard.platform import windows as pw
        s: dict[str, Any] = {
            "engine": "cpp_native",
            "running": False,
            "admin": pw.is_admin(),
            "dns_on": False,
            "proxy_on": False,
            "blockpage_on": False,
            "wfp_on": False,
            "rules_version": ng_db.get_rules_version(),
            "block_action": ng_db.get_setting("block_action", BlockAction.DEFAULT),
            "last_error": "",
            "subsystems": {},
            "degraded": False,
        }
        if with_checks and pw.is_windows():
            s["checks"] = {
                "port_53_udp": pw.port_owner(53, "UDP"),
                "port_80_tcp": pw.port_owner(80, "TCP"),
                "port_443_tcp": pw.port_owner(443, "TCP"),
                "port_8899_tcp": pw.port_owner(8899, "TCP"),
                "ca_root_trust": pw.is_ca_trusted_in_root_store(),
                "system_dns": pw.current_system_dns(),
                "system_proxy": pw.current_system_proxy(),
            }
        return s

    def detect_residual(self) -> dict:
        if self._is_running_proc() and not self._using_fallback:
            return self._request("detect_residual", {}, timeout=8.0)
        from netguard.platform import windows as pw
        return {"ok": True, "residual": pw.detect_residual_hijack()}

    def repair(self) -> dict:
        if self._is_running_proc() and not self._using_fallback:
            return self._request("repair", {}, timeout=15.0)
        from netguard.platform import windows as pw
        res = pw.restore_all_system_changes()
        return {"ok": bool(res.get("fully_cleared", False)), "repair": res}

    def stop(self) -> None:
        self._stopping = True
        self._intended_running = False
        if self._is_running_proc():
            try:
                self._request("shutdown", {}, timeout=5.0)
            except Exception:
                pass
        with self._lock:
            self._cleanup_locked()
        if self._fallback_runtime is not None:
            try:
                self._fallback_runtime.stop()
            except Exception:
                pass


_default_native_runtime: Optional[NativeNetGuardRuntime] = None


def get_native_runtime() -> NativeNetGuardRuntime:
    global _default_native_runtime
    if _default_native_runtime is None:
        _default_native_runtime = NativeNetGuardRuntime()
    return _default_native_runtime
