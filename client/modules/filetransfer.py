"""文件下发/作业回收客户端模块（基础流程）。"""
from __future__ import annotations

import gc
import hashlib
import errno
import json
import logging
import os
import shutil
import threading
import time
import zipfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import fnmatch

import httpx

from .base import BaseClientModule
from ..config import BASE_DIR, load_config
from ..user_process import launch_as_active_user
from ..user_paths import expand_portable_path, get_user_profile_dir

logger = logging.getLogger("client.filetransfer")

_COPY_PROGRESS_THRESHOLD = 50 * 1024 * 1024
_DISK_FREE_RESERVE = 16 * 1024 * 1024


def _http_base_from_ws_url(ws_url: str) -> str:
    p = urlparse(str(ws_url or "").strip())
    scheme = (p.scheme or "").lower()
    if scheme == "wss":
        http_scheme = "https"
    else:
        http_scheme = "http"
    return f"{http_scheme}://{p.netloc}"


def _safe_filename(name: str, fallback: str = "file.bin") -> str:
    raw = str(name or "").strip().replace("\x00", "")
    base = Path(raw).name
    base = base.strip().replace("\x00", "")
    base = base.replace("/", "_").replace("\\", "_")
    # Windows 不允许的字符
    import re
    base = re.sub(r'[<>:"|?*]', "_", base)
    base = re.sub(r"\s+", " ", base).strip()
    if base in ("", ".", ".."):
        base = fallback
    if len(base) > 180:
        stem = Path(base).stem[:160]
        suffix = Path(base).suffix[:20]
        base = f"{stem}{suffix}" if suffix else stem
    return base or fallback


def _resolve_dir(path_text: str) -> Path:
    raw = str(path_text or "").strip()
    if not raw:
        return BASE_DIR
    p = Path(raw)
    if p.is_absolute():
        return p
    return BASE_DIR / p


def _list_files_recursive(root: Path) -> List[Path]:
    files: List[Path] = []
    try:
        for p in root.rglob("*"):
            try:
                if p.is_file():
                    files.append(p)
            except Exception:
                continue
    except Exception:
        return []
    return files


def _retry_delay(attempt: int, *, base: float, factor: float, jitter: float) -> float:
    """
    attempt 从 1 开始计数。
    """
    if attempt <= 0:
        attempt = 1
    raw = float(base) * (float(factor) ** float(attempt - 1))
    raw = max(0.0, raw)
    if jitter and jitter > 0:
        import random
        j = max(0.0, min(float(jitter), 1.0))
        raw = raw * (1.0 + random.uniform(-j, j))
    return raw


def _normalize_http_url(http_base: str, path_or_url: str) -> str:
    url = str(path_or_url or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        return urljoin(http_base, url)
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urljoin(http_base + "/", url)


def _split_url_query(url: str) -> tuple[str, dict]:
    """
    将 url 拆成 base_url(无 query) + query dict，便于后续追加参数。
    """
    p = urlparse(str(url or "").strip())
    base = urlunparse((p.scheme, p.netloc, p.path, "", "", ""))
    query = dict(parse_qsl(p.query, keep_blank_values=True))
    return base, query


def _relative_posix_path(base: Path, target: Path) -> str:
    try:
        rel = target.resolve().relative_to(base.resolve())
        return str(rel).replace("\\", "/")
    except Exception:
        return ""

def _scope_signature(scope: dict) -> str:
    """
    将 scope 转为一个稳定的短签名，避免临时文件名过长，同时便于断点续传复用。
    """
    try:
        text = json.dumps(scope or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.md5(text.encode("utf-8")).hexdigest()[:8]
    except Exception:
        return "unknown"


def _select_homework_files(homework_dir: Path, scope: dict) -> List[Path]:
    """
    根据 scope 选择要回收的文件。
    支持：
    - mode=all：全量
    - mode=single_file：单文件（scope.path 为 homework_dir 内相对路径）
    - mode=extensions：按扩展名（scope.extensions 例如 [".docx",".pdf"]）
    - mode=glob：按 include/exclude 规则（glob 匹配相对路径，使用 / 分隔）
    """
    mode = str((scope or {}).get("mode", "all") or "all").strip().lower()
    max_files = scope.get("max_files")
    try:
        max_n = int(max_files) if max_files is not None else 0
    except Exception:
        max_n = 0
    if max_n <= 0:
        max_n = 0
    max_n = min(max_n, 5000) if max_n else 0

    if mode == "single_file":
        raw_path = str((scope or {}).get("path", "") or "").strip().replace("\x00", "")
        if not raw_path:
            return []
        # 仅允许相对路径
        p = Path(raw_path)
        if p.is_absolute():
            return []
        candidate = (homework_dir / p).resolve()
        try:
            if homework_dir.resolve() not in candidate.parents and candidate != homework_dir.resolve():
                return []
        except Exception:
            return []
        if not candidate.exists() or not candidate.is_file():
            return []
        return [candidate]

    files = _list_files_recursive(homework_dir)
    # 稳定排序，便于截断
    files.sort(key=lambda p: _relative_posix_path(homework_dir, p))

    if mode == "extensions":
        raw_exts = (scope or {}).get("extensions", [])
        exts: List[str] = []
        if isinstance(raw_exts, str):
            raw_exts = [raw_exts]
        if isinstance(raw_exts, list):
            for e in raw_exts:
                s = str(e or "").strip().lower()
                if not s:
                    continue
                if not s.startswith("."):
                    s = "." + s
                if len(s) > 16:
                    continue
                exts.append(s)
        ext_set = set(exts)
        if not ext_set:
            return []
        selected = [p for p in files if p.suffix.lower() in ext_set]
        return selected[:max_n] if max_n else selected

    if mode == "glob":
        include_globs = (scope or {}).get("include_globs", [])
        exclude_globs = (scope or {}).get("exclude_globs", [])
        if isinstance(include_globs, str):
            include_globs = [include_globs]
        if isinstance(exclude_globs, str):
            exclude_globs = [exclude_globs]

        inc: List[str] = []
        exc: List[str] = []
        if isinstance(include_globs, list):
            for g in include_globs:
                s = str(g or "").strip()
                if s and len(s) <= 200:
                    inc.append(s)
        if isinstance(exclude_globs, list):
            for g in exclude_globs:
                s = str(g or "").strip()
                if s and len(s) <= 200:
                    exc.append(s)

        def _match_any(patterns: List[str], text: str) -> bool:
            for pat in patterns:
                try:
                    if fnmatch.fnmatch(text, pat):
                        return True
                except Exception:
                    continue
            return False

        selected: List[Path] = []
        for p in files:
            rel = _relative_posix_path(homework_dir, p)
            if not rel:
                continue
            if inc and not _match_any(inc, rel):
                continue
            if exc and _match_any(exc, rel):
                continue
            selected.append(p)
            if max_n and len(selected) >= max_n:
                break
        return selected

    # 默认 all
    return files[:max_n] if max_n else files



class FileTransferClientModule(BaseClientModule):
    module_name = "filetransfer"

    def __init__(self):
        self._cfg = load_config()
        self._enabled = bool(getattr(self._cfg, "filetransfer", None) and getattr(self._cfg.filetransfer, "enabled", True))
        self._last_download_at: str = ""
        self._last_upload_at: str = ""
        self._last_error: str = ""
        self._event_reporter: Optional[callable] = None
        self._local_http_base: str = ""
        # P2P 中继模块引用：relay 角色下载完成后用它启动对外文件服务
        self._relay_module = None
        # file_id -> threading.Event，取消下载时由服务器侧通过 cancel_download 命令触发
        import threading as _threading
        self._download_cancels: Dict[str, _threading.Event] = {}
        self._download_pauses: Dict[str, _threading.Event] = {}
        self._download_cancels_lock = _threading.Lock()
        native_cfg = getattr(self._cfg, "native", None)
        max_conc = max(1, int(getattr(native_cfg, "xfer_max_concurrent", 3) or 3))
        self._download_sem = _threading.Semaphore(max_conc)

    def set_local_http_base(self, ws_url: str) -> None:
        """当本地连接建立或 URL 变化时由 main_new 调用，保存本地服务端 HTTP 基础 URL。"""
        self._local_http_base = _http_base_from_ws_url(ws_url) if ws_url else ""

    def _get_http_base(self, origin: str = "") -> str:
        """根据命令来源（remote/local）返回对应的 HTTP 基础 URL。"""
        if origin == "local" and self._local_http_base:
            return self._local_http_base
        return _http_base_from_ws_url(getattr(self._cfg.server, "url", ""))

    def set_event_reporter(self, reporter: callable) -> None:
        """设置事件报告函数，用于向服务器发送上传进度等事件。"""
        self._event_reporter = reporter

    def set_relay_module(self, relay_module) -> None:
        """注入 P2P 中继模块；relay 角色下载完成后用它对下游提供文件服务。"""
        self._relay_module = relay_module

    @staticmethod
    def _fallback_payload(payload: dict) -> dict:
        """把 relay 下载 payload 转换为直连服务器的回落 payload。"""
        p = dict(payload)
        fb = str(p.get("fallback_download_path", "") or "").strip()
        if fb:
            p["download_path"] = fb
        p["relay_mode"] = False
        p["fallback_download_path"] = ""
        return p

    # ------------------------------------------------------------------
    # 下载取消：主动取消正在进行中的下载
    # ------------------------------------------------------------------
    def _register_download_cancel(self, file_id: str):
        """为某个 file_id 注册并返回 cancel Event；已存在就复用，避免与 cancel_download 产生竞争。
        新一次下载若需"重置"flag，调用方应先 _unregister_download_cancel。"""
        import threading
        fid = str(file_id or "").strip()
        if not fid:
            return threading.Event()
        with self._download_cancels_lock:
            evt = self._download_cancels.get(fid)
            if evt is None:
                evt = threading.Event()
                self._download_cancels[fid] = evt
            self._download_pauses.setdefault(fid, threading.Event())
            return evt

    def _unregister_download_cancel(self, file_id: str) -> None:
        fid = str(file_id or "").strip()
        if not fid:
            return
        with self._download_cancels_lock:
            self._download_cancels.pop(fid, None)
            self._download_pauses.pop(fid, None)

    def _signal_download_cancel(self, file_id: str) -> bool:
        """标记某 file_id 的下载为已取消；下载线程会在下一次 chunk 循环中退出。"""
        fid = str(file_id or "").strip()
        if not fid:
            return False
        with self._download_cancels_lock:
            evt = self._download_cancels.get(fid)
            if evt is None:
                return False
            evt.set()
            return True

    def _signal_download_pause(self, file_id: str, paused: bool) -> bool:
        """切换某个下载线程的暂停标志；未注册时为幂等 no-op。"""
        fid = str(file_id or "").strip()
        if not fid:
            return False
        with self._download_cancels_lock:
            evt = self._download_pauses.get(fid)
            if evt is None:
                return False
            if paused:
                evt.set()
            else:
                evt.clear()
            return True

    def _download_pause_event(self, file_id: str):
        import threading
        fid = str(file_id or "").strip()
        with self._download_cancels_lock:
            return self._download_pauses.setdefault(fid, threading.Event())

    def _report_upload_progress(
        self,
        collection: str,
        progress: float,
        status: str,
        error: str = "",
        *,
        filename: str = "",
        uploaded_bytes: int = 0,
        total_bytes: int = 0,
    ) -> None:
        """向服务器报告上传进度。"""
        if not self._event_reporter:
            return
        try:
            self._event_reporter({
                "type": "event",
                "module": "filetransfer",
                "action": "upload_progress",
                "data": {
                    "collection": collection,
                    "progress": round(progress, 2),
                    "status": status,
                    "error": error,
                    "filename": filename,
                    "uploaded_bytes": uploaded_bytes,
                    "total_bytes": total_bytes,
                },
            })
        except Exception as exc:
            logger.debug("报告上传进度失败: %s", exc)

    def _emit_throttled_upload_progress(
        self,
        collection: str,
        *,
        filename: str,
        uploaded_bytes: int,
        total_bytes: int,
        progress_pct: Optional[float] = None,
    ) -> None:
        """节流报告上传进度 (<=10 Hz 或 >=2% 增量)，避免局域网下刷屏 WS。"""
        pct = (
            float(progress_pct)
            if progress_pct is not None
            else ((uploaded_bytes / total_bytes * 100.0) if total_bytes > 0 else 0.0)
        )
        now_mono = time.monotonic()
        prev_t = getattr(self, "_last_upload_prog_ts", 0.0)
        prev_p = getattr(self, "_last_upload_prog_pct", -10.0)
        if pct >= 100.0 or (now_mono - prev_t) >= 0.1 or (pct - prev_p) >= 2.0:
            self._last_upload_prog_ts = now_mono
            self._last_upload_prog_pct = pct
            self._report_upload_progress(
                collection,
                pct,
                "uploading",
                filename=filename,
                uploaded_bytes=uploaded_bytes,
                total_bytes=total_bytes,
            )

    def _report_download_progress(
        self,
        file_id: str,
        progress: float,
        downloaded_bytes: int = 0,
        total_bytes: int = 0,
        *,
        phase: str = "downloading",
        phase_progress: float = 0.0,
        detail: str = "",
    ) -> None:
        """向服务器报告下载进度。"""
        if not self._event_reporter:
            return
        try:
            self._event_reporter({
                "type": "event",
                "module": "filetransfer",
                "action": "download_progress",
                "data": {
                    "file_id": file_id,
                    "progress": round(progress, 1),
                    "downloaded_bytes": downloaded_bytes,
                    "total_bytes": total_bytes,
                    "phase": phase,
                    "phase_progress": round(phase_progress, 1),
                    "detail": detail,
                },
            })
        except Exception:
            pass

    def _now_iso(self) -> str:
        return datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def _sha256_of(path: Path, on_chunk=None) -> str:
        h = hashlib.sha256()
        total = 0
        try:
            total = int(path.stat().st_size)
        except Exception:
            total = 0
        done = 0
        with open(path, "rb") as f:
            while True:
                chunk = f.read(4 * 1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
                done += len(chunk)
                if on_chunk:
                    on_chunk(done, total)
        return h.hexdigest()

    @staticmethod
    def _friendly_io_error(exc: BaseException, context: str) -> str:
        """把常见 Windows/Unix 存储异常转换为可直接展示给教师的提示。"""
        winerror = int(getattr(exc, "winerror", 0) or 0)
        err_no = int(getattr(exc, "errno", 0) or 0)
        if err_no == errno.ENOSPC or winerror == 112:
            return f"{context}所在磁盘空间不足"
        if err_no in (errno.EACCES, errno.EPERM, errno.EROFS) or winerror in (5, 19):
            return f"{context}不可用或无写入权限"
        text = str(exc or "").strip()
        return f"{context}不可用: {text}" if text else f"{context}不可用"

    @staticmethod
    def _same_storage_volume(left: Path, right: Path) -> bool:
        try:
            return int(left.stat().st_dev) == int(right.stat().st_dev)
        except Exception:
            return left.anchor.lower() == right.anchor.lower()

    @classmethod
    def _check_free_space(cls, folder: Path, needed: int, context: str) -> str:
        if needed <= 0:
            return ""
        try:
            free = int(shutil.disk_usage(str(folder)).free)
        except Exception as exc:
            return cls._friendly_io_error(exc, context)
        required = int(needed) + _DISK_FREE_RESERVE
        if free < required:
            return (
                f"{context}所在磁盘空间不足（需要至少 {required} 字节，"
                f"当前可用 {free} 字节）"
            )
        return ""

    def _move_download_into_place(
        self,
        part_path: Path,
        dest_path: Path,
        *,
        file_id: str,
        total_size: int,
        check_control,
    ) -> None:
        """同盘原子移动；跨盘时分块复制，并为大文件报告复制进度。"""
        try:
            os.replace(str(part_path), str(dest_path))
            self._report_download_progress(
                file_id, 100.0, downloaded_bytes=total_size, total_bytes=total_size,
                phase="copying", phase_progress=100.0, detail="已保存到目标目录",
            )
            return
        except OSError as exc:
            if not (exc.errno == errno.EXDEV or int(getattr(exc, "winerror", 0) or 0) == 17):
                raise

        copy_path = dest_path.with_name(f".{dest_path.name}.{file_id[:8]}.copying")
        report_copy_progress = total_size >= _COPY_PROGRESS_THRESHOLD
        copied = 0
        last_reported = -1.0
        try:
            copy_path.unlink(missing_ok=True)
            with open(part_path, "rb") as src, open(copy_path, "wb") as dst:
                while True:
                    pct = (copied / total_size * 100.0) if total_size > 0 else 0.0
                    check_control("copying", pct)
                    chunk = src.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                    if report_copy_progress and total_size > 0:
                        # 100% 只在 flush/fsync + 原子落位都完成后上报，避免再次
                        # 出现“复制条已 100% 但磁盘仍在刷写”的假卡死。
                        pct = min(99.0, copied / total_size * 100.0)
                        if pct - last_reported >= 2.0 or pct >= 99.0:
                            last_reported = pct
                            self._report_download_progress(
                                file_id, 100.0,
                                downloaded_bytes=total_size, total_bytes=total_size,
                                phase="copying", phase_progress=pct,
                                detail="正在复制到目标目录",
                            )
                dst.flush()
                os.fsync(dst.fileno())
            os.replace(str(copy_path), str(dest_path))
            part_path.unlink(missing_ok=True)
            self._report_download_progress(
                file_id, 100.0, downloaded_bytes=total_size, total_bytes=total_size,
                phase="copying", phase_progress=100.0, detail="已保存到目标目录",
            )
        except Exception:
            try:
                copy_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def _http_client(self) -> httpx.Client:
        base = float(getattr(self._cfg.filetransfer, "http_timeout_sec", 30.0) or 30.0)
        base = max(3.0, min(base, 300.0))
        # 细粒度超时：connect/pool 用基础值，read/write 给 3 倍余量以支持大文件分块传输
        timeout = httpx.Timeout(
            connect=min(base, 30.0),
            read=base * 3,
            write=base * 3,
            pool=min(base, 30.0),
        )
        return httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False, verify=False)

    def _can_use_native_upload(self) -> bool:
        if type(self)._http_client is not FileTransferClientModule._http_client:
            return False
        if "_http_client" in self.__dict__:
            return False
        try:
            from . import xfer_native_client as _xfer_native
            return bool(_xfer_native.is_available(getattr(self, "_cfg", None)))
        except Exception:
            return False

    def _download_dir(self) -> Path:
        raw = getattr(self._cfg.filetransfer, "download_dir", "desktop") or "desktop"
        resolved = self._resolve_save_dir(raw)
        return resolved if resolved else _resolve_dir(raw)

    def _homework_dir(self) -> Path:
        raw = getattr(self._cfg.filetransfer, "homework_dir", "desktop") or "desktop"
        resolved = self._resolve_save_dir(raw)
        return resolved if resolved else _resolve_dir(raw)

    def _temp_dir(self) -> Path:
        return _resolve_dir(getattr(self._cfg.filetransfer, "temp_dir", "tmp/filetransfer") or "tmp/filetransfer")

    def _max_download_bytes(self, origin: str = "", declared_size: int = 0, *, external_url: bool = False) -> int:
        """返回下载大小上限（字节）。0 表示不限制。

        跟随服务端：下发指令里若已声明文件大小（declared_size>0），即以服务端
        声明的大小为准 —— 服务端能下发多大，客户端就接收多大。服务端未声明
        大小时分两种：外部直链（external_url=True，教师明确指定的第三方 URL，
        服务端本来就不知道大小）不设上限；其余情况用配置项
        ``filetransfer.max_download_bytes`` 兜底。local 连接（局域网）始终不限制。

        注：上限取“声明大小 + 4MB 余量”，吸收断点续传/分片边界误差；服务端
        真实流量若仍超出，说明服务端异常，仍会被拦截，不会无限写盘。
        """
        if origin == "local":
            return 0
        try:
            sz = int(declared_size or 0)
        except Exception:
            sz = 0
        if sz > 0:
            return sz + 4 * 1024 * 1024
        if external_url:
            return 0
        try:
            return max(1, int(getattr(self._cfg.filetransfer, "max_download_bytes", 50 * 1024 * 1024) or (50 * 1024 * 1024)))
        except Exception:
            return 50 * 1024 * 1024

    # 说明：作业回收上传不再由客户端自身设上限，改由服务端 submit-status 返回的
    # max_bytes(= max_submission_file_bytes)统一把关(见 _upload_chunked 里的
    # "zip too large for server")。原 _max_upload_bytes 已移除;config 里的
    # max_upload_bytes 字段仍保留以兼容旧配置文件,但不再参与拦截。

    def _chunk_size_bytes(self) -> int:
        try:
            v = int(getattr(self._cfg.filetransfer, "chunk_size_bytes", 1024 * 1024) or (1024 * 1024))
        except Exception:
            v = 1024 * 1024
        return max(64 * 1024, min(v, 4 * 1024 * 1024))

    def _download_retry_attempts(self) -> int:
        try:
            return max(1, min(int(getattr(self._cfg.filetransfer, "download_retry_attempts", 3) or 3), 10))
        except Exception:
            return 3

    def _upload_retry_attempts(self) -> int:
        try:
            return max(1, min(int(getattr(self._cfg.filetransfer, "upload_retry_attempts", 3) or 3), 10))
        except Exception:
            return 3

    def _retry_backoff(self) -> tuple[float, float, float]:
        try:
            base = float(getattr(self._cfg.filetransfer, "retry_backoff_base_sec", 1.0) or 1.0)
        except Exception:
            base = 1.0
        try:
            factor = float(getattr(self._cfg.filetransfer, "retry_backoff_factor", 2.0) or 2.0)
        except Exception:
            factor = 2.0
        try:
            jitter = float(getattr(self._cfg.filetransfer, "retry_backoff_jitter", 0.2) or 0.2)
        except Exception:
            jitter = 0.2
        return max(0.1, base), max(1.0, factor), max(0.0, min(jitter, 1.0))

    def _try_refresh_download_token(self, payload: dict, http_base: str) -> str:
        """尝试刷新过期的下载 token，返回新的完整下载 URL 或空字符串。"""
        token_refresh_path = str(payload.get("token_refresh_path", "") or "").strip()
        if not token_refresh_path:
            return ""
        device_id = str(getattr(self._cfg, "device_id", "") or "").strip()
        if not device_id:
            return ""
        sep = "&" if "?" in token_refresh_path else "?"
        refresh_url = f"{token_refresh_path}{sep}device_id={device_id}"
        if refresh_url.startswith("/"):
            refresh_url = urljoin(http_base, refresh_url)
        try:
            with self._http_client() as client:
                resp = client.get(refresh_url)
                if resp.status_code == 200:
                    data = resp.json()
                    new_path = str(data.get("download_path", "") or "").strip()
                    if new_path:
                        if new_path.startswith("/"):
                            return urljoin(http_base, new_path)
                        return new_path
        except Exception as exc:
            logger.warning("token refresh failed: %s", exc)
        return ""

    @staticmethod
    def _find_7z() -> Optional[str]:
        """查找 7z 可执行文件。优先级：自带 tools → 系统安装 → PATH。"""
        from ..config import BASE_DIR
        import shutil

        # 1) 自带 tools 目录（独立版 7za.exe）
        bundled = BASE_DIR / "tools" / "7za.exe"
        if bundled.is_file():
            return str(bundled)

        # 2) 系统安装的完整版 7z.exe
        system = Path(r"C:\Program Files\7-Zip\7z.exe")
        if system.is_file():
            return str(system)

        # 3) PATH 中查找（7z 或 7za）
        for name in ("7z", "7za"):
            found = shutil.which(name)
            if found:
                return found

        return None

    @staticmethod
    def _run_7z(seven_zip: str, archive_path: str, target_dir) -> None:
        """调用 7z 命令行解压。"""
        import subprocess
        result = subprocess.run(
            [seven_zip, "x", archive_path, f"-o{target_dir}", "-y"],
            capture_output=True, text=True, timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            raise RuntimeError(f"7z 解压失败 (code={result.returncode}): {result.stderr[:200]}")

    def _report_post_action_result(
        self,
        file_id: str,
        post_action: str,
        ok: bool,
        error: str = "",
        detail: str = "",
    ) -> None:
        """向服务器报告下发后操作执行结果。"""
        if not self._event_reporter:
            return
        try:
            self._event_reporter({
                "type": "event",
                "module": "filetransfer",
                "action": "post_action_result",
                "data": {
                    "file_id": file_id,
                    "post_action": post_action,
                    "ok": ok,
                    "error": error,
                    "detail": detail,
                },
            })
        except Exception as exc:
            logger.debug("报告 post_action 结果失败: %s", exc)

    def _execute_post_action(self, payload: dict, download_result: dict) -> None:
        """下载完成后执行后续操作。

        调用方本身就是每个下载任务的后台线程；这里不再额外派生 daemon 线程，
        避免下载线程刚结束或客户端切换状态时把尚未启动的后续操作丢掉。
        """
        import subprocess

        post_action = str(payload.get("post_action", "none") or "none").strip().lower()
        if post_action == "none" or not post_action:
            return

        # 运行参数：仅 run / run_admin 生效，用于批量静默安装（如 /S、/qn、
        # /VERYSILENT /SUPPRESSMSGBOXES /NORESTART）。以命令行参数形式传给程序。
        run_args = str(payload.get("run_args", "") or "").strip()

        file_id = str(payload.get("file_id", "") or "")
        saved_path = str(download_result.get("saved_path", "") or "")
        if not saved_path or not Path(saved_path).exists():
            self._report_post_action_result(file_id, post_action, False, "下载的文件不存在")
            return

        def _run():
            try:
                if post_action in ("run", "run_admin"):
                    is_admin = (post_action == "run_admin")
                    is_msi = saved_path.lower().endswith(".msi")
                    workdir = str(Path(saved_path).parent)
                    logger.info(
                        "post_action %s: %s args=%r msi=%s",
                        post_action, saved_path, run_args, is_msi,
                    )

                    if is_msi:
                        # MSI 必须经 msiexec 安装；保留 run_args 的原始 Windows
                        # 命令行，并从活动用户 token 启动，避免继承服务的 SYSTEM 身份。
                        executable = "msiexec.exe"
                        params = f'/i "{saved_path}"'
                        if run_args:
                            params += f" {run_args}"
                    else:
                        executable = saved_path
                        params = run_args

                    # 显式使用下载目录作为工作目录。管理员分支在活动用户会话中
                    # 请求 UAC，得到该用户的提升令牌，而不是客户端服务的 SYSTEM token。
                    launch_result = launch_as_active_user(
                        executable, params, workdir, elevate=is_admin,
                    )
                    launched = bool(launch_result.get("ok"))
                    fail_reason = str(launch_result.get("error", "") or "启动失败")

                    if launched:
                        prefix = "已以管理员权限启动" if is_admin else "已启动"
                        detail = f"{prefix}: {saved_path}"
                        if run_args:
                            detail += f" {run_args}"
                        self._report_post_action_result(file_id, post_action, True, detail=detail)
                    else:
                        self._report_post_action_result(
                            file_id, post_action, False, fail_reason,
                            detail=(f"参数: {run_args}" if run_args else ""),
                        )

                elif post_action == "open_dir":
                    dir_path = str(Path(saved_path).parent)
                    logger.info("post_action open_dir: %s", dir_path)
                    subprocess.Popen(["explorer", "/select,", saved_path])
                    self._report_post_action_result(file_id, post_action, True, detail=f"已打开目录: {dir_path}")

                elif post_action == "extract":
                    extract_dir_raw = str(payload.get("extract_dir", "") or "").strip()
                    if not extract_dir_raw:
                        extract_dir_raw = str(Path(saved_path).parent)

                    extract_target = self._resolve_save_dir(extract_dir_raw)
                    if not extract_target:
                        extract_target = Path(extract_dir_raw) if Path(extract_dir_raw).is_absolute() else Path(saved_path).parent
                    extract_target.mkdir(parents=True, exist_ok=True)

                    logger.info("post_action extract: %s -> %s", saved_path, extract_target)

                    lower = saved_path.lower()
                    seven_zip = self._find_7z()

                    if lower.endswith((".zip", ".rar", ".7z")):
                        if seven_zip:
                            # 优先使用 7z，兼容所有压缩方式
                            self._run_7z(seven_zip, saved_path, extract_target)
                        elif lower.endswith(".zip"):
                            # 没有 7z 时，zip 格式回退到 Python 内置模块（含 Zip Slip 路径越界检查）
                            import zipfile as zf
                            try:
                                resolved_root = extract_target.resolve()
                                with zf.ZipFile(saved_path, "r") as z:
                                    for info in z.infolist():
                                        dest = (resolved_root / info.filename).resolve()
                                        try:
                                            dest.relative_to(resolved_root)
                                        except ValueError:
                                            raise RuntimeError(f"压缩包包含越界路径: {info.filename}")
                                    z.extractall(str(resolved_root))
                            except NotImplementedError:
                                raise RuntimeError(
                                    "该 zip 使用了 Python 不支持的压缩方式（如 Deflate64），"
                                    "请将 7za.exe 放入 tools 目录或安装 7-Zip"
                                )
                        else:
                            raise RuntimeError(
                                f"解压 {Path(saved_path).suffix} 需要 7-Zip，"
                                f"请将 7z.exe 放入 tools 目录或安装 7-Zip"
                            )
                    elif lower.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")):
                        if seven_zip:
                            self._run_7z(seven_zip, saved_path, extract_target)
                        else:
                            import tarfile
                            with tarfile.open(saved_path, "r:*") as t:
                                t.extractall(str(extract_target))
                    else:
                        self._report_post_action_result(
                            file_id, post_action, False,
                            f"不支持的压缩格式: {Path(saved_path).suffix}",
                        )
                        return

                    # 跨机文件夹复制等临时压缩包：解压完成后自动清理临时 zip
                    if bool(payload.get("cleanup_archive", False)):
                        try:
                            Path(saved_path).unlink(missing_ok=True)
                        except Exception:
                            pass

                    self._report_post_action_result(
                        file_id, post_action, True,
                        detail=f"已解压到: {extract_target}",
                    )
                else:
                    self._report_post_action_result(file_id, post_action, False, f"未知操作: {post_action}")

            except Exception as exc:
                logger.exception("post_action %s failed", post_action)
                self._report_post_action_result(file_id, post_action, False, f"{type(exc).__name__}: {exc}")

        _run()

    # ------------------------------------------------------------------
    # 下载结果上报（异步下载完成后通知服务器）
    # ------------------------------------------------------------------
    def _report_download_result(
        self,
        file_id: str,
        ok: bool,
        error: str = "",
        detail: str = "",
        extra: dict | None = None,
    ) -> None:
        """向服务器报告文件下载最终结果。"""
        if not self._event_reporter:
            return
        try:
            payload: dict = {
                "file_id": file_id,
                "ok": ok,
                "error": error,
                "detail": detail,
            }
            if extra:
                payload.update(extra)
            self._event_reporter({
                "type": "event",
                "module": "filetransfer",
                "action": "download_result",
                "data": payload,
            })
        except Exception as exc:
            logger.debug("报告 download_result 失败: %s", exc)

    def _report_upload_result(
        self,
        collection: str,
        ok: bool,
        error: str = "",
        detail: str = "",
        extra: dict | None = None,
    ) -> None:
        """向服务器报告作业上传最终结果。"""
        if not self._event_reporter:
            return
        try:
            payload: dict = {
                "collection": collection,
                "ok": ok,
                "error": error,
                "detail": detail,
            }
            if extra:
                payload.update(extra)
            self._event_reporter({
                "type": "event",
                "module": "filetransfer",
                "action": "upload_result",
                "data": payload,
            })
        except Exception as exc:
            logger.debug("报告 upload_result 失败: %s", exc)

    def _background_upload(self, payload: dict) -> None:
        """后台线程：执行作业上传，完成后上报结果。"""
        collection = str(payload.get("collection", "") or "").strip()
        try:
            result = self._handle_upload_homework(payload)
            if result.get("ok"):
                self._report_upload_result(
                    collection, True,
                    detail=f"已上传: {result.get('zip_name', '')}",
                    extra={
                        "zip_name": result.get("zip_name", ""),
                        "zip_size": result.get("zip_size", 0),
                    },
                )
            else:
                self._report_upload_result(
                    collection, False,
                    error=result.get("error", "upload failed"),
                )
        except Exception as exc:
            logger.exception("background upload failed: collection=%s", collection)
            self._report_upload_result(
                collection, False,
                error=f"{type(exc).__name__}: {exc}",
            )

    def _background_download(self, payload: dict) -> None:
        """后台线程：执行下载 + post_action，完成后上报结果。"""
        file_id = str(payload.get("file_id", "") or "").strip()
        cancel_evt = self._register_download_cancel(file_id)
        acquired = False
        try:
            while not acquired:
                if cancel_evt.is_set():
                    self._report_download_result(file_id, False, error="cancelled")
                    return
                acquired = self._download_sem.acquire(timeout=0.2)
            if cancel_evt.is_set():
                self._report_download_result(file_id, False, error="cancelled")
                return
            result = self._handle_download(payload)
            if result.get("ok"):
                self._report_download_result(
                    file_id, True,
                    detail=f"已保存: {result.get('saved_path', '')}",
                    extra={
                        "saved_as": result.get("saved_as", ""),
                        "saved_path": result.get("saved_path", ""),
                        "size": result.get("size", 0),
                        "sha256": result.get("sha256", ""),
                    },
                )
                # relay 角色：下载完成后对下游提供文件服务并上报 relay_ready
                if payload.get("relay_serve") and self._relay_module is not None:
                    try:
                        self._relay_module.register_served_file(
                            file_id=file_id,
                            path=result.get("saved_path", ""),
                            sha256=result.get("sha256", ""),
                            size=int(result.get("size", 0) or 0),
                            session_key=str(payload.get("relay_session_key", "") or ""),
                            ttl_sec=int(payload.get("relay_ttl_sec", 3600) or 3600),
                            port=payload.get("relay_port"),
                        )
                    except Exception:
                        logger.exception("register relay served file failed: file_id=%s", file_id)
                self._execute_post_action(payload, result)
            else:
                self._report_download_result(
                    file_id, False,
                    error=result.get("error", "download failed"),
                )
                # relay 角色下载失败：立即上报 relay_ready(ok=false)，让服务端尽快
                # 把下游切到直连，而不必等满超时
                if payload.get("relay_serve") and self._relay_module is not None:
                    try:
                        self._relay_module._report_relay_ready(
                            file_id, {"ok": False, "error": result.get("error", "relay download failed")}
                        )
                    except Exception:
                        pass
        except Exception as exc:
            logger.exception("background download failed: file_id=%s", file_id)
            self._report_download_result(
                file_id, False,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            if acquired:
                self._download_sem.release()
            self._unregister_download_cancel(file_id)
            gc.collect()

    def handle_command(self, action: str, data: dict) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "filetransfer is disabled by config"}

        payload = data if isinstance(data, dict) else {}
        try:
            if action == "download_file":
                import threading

                file_id = str(payload.get("file_id", "") or "").strip()
                download_path = str(payload.get("download_path", "") or "").strip()
                if not file_id:
                    return {"ok": False, "error": "missing file_id"}
                if not download_path:
                    return {"ok": False, "error": "missing download_path"}

                # 在线暂停命令可能紧跟在 accepted 之后到达；先注册控制标志再启动
                # 线程，避免这个极短窗口里 pause_download 找不到任务。
                self._register_download_cancel(file_id)
                # 立即返回 accepted，后台线程执行实际下载
                t = threading.Thread(
                    target=self._background_download,
                    args=(payload,),
                    daemon=True,
                )
                t.start()
                return {"ok": True, "status": "accepted", "file_id": file_id}
            if action == "cancel_download":
                file_id = str(payload.get("file_id", "") or "").strip()
                if not file_id:
                    return {"ok": False, "error": "missing file_id"}
                # 对已经结束/未注册的下载来说是幂等 no-op
                existed = self._signal_download_cancel(file_id)
                return {"ok": True, "file_id": file_id, "cancelled": existed}
            if action in ("pause_download", "resume_download"):
                file_id = str(payload.get("file_id", "") or "").strip()
                if not file_id:
                    return {"ok": False, "error": "missing file_id"}
                paused = action == "pause_download"
                existed = self._signal_download_pause(file_id, paused)
                return {
                    "ok": True,
                    "file_id": file_id,
                    "paused": paused,
                    "active": existed,
                }
            if action == "upload_homework":
                import threading

                collection = str(payload.get("collection", "") or "").strip()
                upload_path = str(payload.get("upload_path", "") or "").strip()
                upload_chunk_path = str(payload.get("upload_chunk_path", "") or "").strip()
                if not collection:
                    return {"ok": False, "error": "missing collection"}
                if not upload_path and not upload_chunk_path:
                    return {"ok": False, "error": "missing upload_path"}

                # 立即返回 accepted，后台线程执行实际上传
                t = threading.Thread(
                    target=self._background_upload,
                    args=(payload,),
                    daemon=True,
                )
                t.start()
                return {"ok": True, "status": "accepted", "collection": collection}
            return {"ok": False, "error": f"Unknown action: {action}"}
        except Exception as exc:
            self._last_error = str(exc)
            logger.exception("handle_command failed: action=%s", action)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        _ = data
        return {"ok": False, "error": f"sync not supported: {action}"}

    @staticmethod
    def _resolve_save_dir(save_dir: str) -> Optional[Path]:
        """将预设保存目录标识或可移植路径（~desktop/sub 等）解析为实际路径。"""
        raw = str(save_dir or "").strip()
        if not raw:
            return None
        # 预设路径快捷方式 — 走活跃登录用户的 profile,避免 SYSTEM 服务下
        # Path.home() 落到 C:\Windows\System32\config\systemprofile
        home = get_user_profile_dir()
        presets = {
            "desktop": home / "Desktop",
            "documents": home / "Documents",
            "downloads_system": home / "Downloads",
        }
        if raw.lower() in presets:
            return presets[raw.lower()]
        # 支持可移植路径前缀（~desktop/课件、~documents/作业、~home/...）
        if raw.startswith("~"):
            try:
                expanded = expand_portable_path(raw, profile_dir=home)
                p = Path(expanded)
                if p.is_absolute():
                    return p
            except ValueError:
                return None
        # 允许绝对路径（如 D:\）
        p = Path(raw)
        if p.is_absolute():
            return p
        return None

    @staticmethod
    def _resolve_source_paths(raw_paths: list) -> List[Path]:
        """将远程浏览选定的路径列表解析为实际文件列表。
        如果路径是目录则递归收集其中所有文件。"""
        files: List[Path] = []
        seen: set = set()
        for raw in (raw_paths or []):
            s = str(raw or "").strip()
            if not s:
                continue
            p = Path(s)
            if not p.exists():
                continue
            if p.is_file():
                rp = p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    files.append(rp)
            elif p.is_dir():
                for child in _list_files_recursive(p):
                    rp = child.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        files.append(rp)
        return files

    @staticmethod
    def _find_common_parent(files: List[Path]) -> Path:
        """找到一组文件的公共父目录，用于生成 zip 内的相对路径。"""
        if not files:
            return Path(".")
        parents = [f.parent for f in files]
        common = parents[0]
        for p in parents[1:]:
            # 逐级向上找公共前缀
            while common != p and common not in p.parents:
                common = common.parent
        return common

    def _handle_download(self, payload: Dict[str, Any]) -> dict:
        file_id = str(payload.get("file_id", "") or "").strip()
        filename = str(payload.get("filename", "") or "").strip()
        save_as = str(payload.get("save_as", "") or "").strip()
        save_dir_raw = str(payload.get("save_dir", "") or "").strip()
        overwrite = bool(payload.get("overwrite", False))
        sha256_expected = str(payload.get("sha256", "") or "").strip().lower()
        download_path = str(payload.get("download_path", "") or "").strip()

        if not file_id:
            return {"ok": False, "error": "missing file_id"}
        if not download_path:
            return {"ok": False, "error": "missing download_path"}

        final_name = _safe_filename(save_as or filename or f"{file_id}.bin")

        # 确定保存目录：优先使用服务端指定的 save_dir，否则使用默认 download_dir
        custom_dir = self._resolve_save_dir(save_dir_raw)
        dest_dir = custom_dir if custom_dir else self._download_dir()
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return {"ok": False, "error": self._friendly_io_error(exc, "目标目录")}
        dest_path = dest_dir / final_name
        if dest_path.exists() and not overwrite:
            stem = dest_path.stem
            suffix = dest_path.suffix
            dest_path = dest_dir / f"{stem}__{file_id[:8]}{suffix}"

        # 秒传：目标文件已存在且 sha256 吻合 → 跳过下载直接上报成功
        # （重复下发同文件 / WinPE 镜像重复部署时免拉整包）
        if overwrite and sha256_expected and dest_path.exists():
            try:
                if self._sha256_of(dest_path) == sha256_expected:
                    size = int(dest_path.stat().st_size)
                    self._report_download_progress(
                        file_id, 100.0, downloaded_bytes=size, total_bytes=size)
                    self._last_download_at = self._now_iso()
                    self._last_error = ""
                    logger.info("下载秒传命中，跳过下载: %s (%d bytes)", dest_path, size)
                    return {
                        "ok": True,
                        "file_id": file_id,
                        "saved_as": dest_path.name,
                        "saved_path": str(dest_path),
                        "size": size,
                        "sha256": sha256_expected,
                        "downloaded_at": self._last_download_at,
                        "skipped_download": True,
                    }
            except Exception as exc:
                logger.warning("秒传预检失败，转正常下载: %s", exc)

        origin = str(payload.get("origin", "") or payload.get("__origin__", "") or "").strip()
        http_base = self._get_http_base(origin)
        url = download_path
        if url.startswith("/"):
            url = urljoin(http_base, url)
        elif not (url.startswith("http://") or url.startswith("https://")):
            url = urljoin(http_base + "/", url)

        # P2P 中继：download_path 指向 relay 客户端（绝对地址）。失败时回落到
        # fallback_download_path（指向服务器），由现有重试循环切换 URL。
        relay_mode = bool(payload.get("relay_mode", False))
        fallback_path = str(payload.get("fallback_download_path", "") or "").strip()
        fallback_url = ""
        if fallback_path:
            fallback_url = fallback_path
            if fallback_url.startswith("/"):
                fallback_url = urljoin(http_base, fallback_url)
            elif not (fallback_url.startswith("http://") or fallback_url.startswith("https://")):
                fallback_url = urljoin(http_base + "/", fallback_url)
        relay_failed_over = False

        expected_size = 0
        try:
            expected_size = int(payload.get("size", 0) or 0)
        except Exception:
            expected_size = 0

        # 外部直链：download_path 本身就是绝对 http(s) URL（直链下发时服务端
        # 声明不了大小，size=0）。relay 的绝对 URL 不算——它带 relay_mode 标记
        # 且 size 已声明，仍走“声明大小 + 余量”上限。
        is_external_url = not relay_mode and (
            download_path.startswith("http://") or download_path.startswith("https://")
        )
        # 跟随服务端声明的文件大小：服务端能下发多大，客户端就接收多大
        max_bytes = self._max_download_bytes(origin, expected_size, external_url=is_external_url)
        tmp_dir = self._temp_dir()
        try:
            tmp_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return {"ok": False, "error": self._friendly_io_error(exc, "临时目录")}

        # Prefer staging .ccpart inside dest_dir (same volume -> zero-copy atomic os.replace).
        # Fall back to tmp_dir only if dest_dir cannot be probed/written.
        part_path = dest_dir / f".{dest_path.name}.{file_id[:8]}.ccpart"
        legacy_part = tmp_dir / f"{dest_path.name}__{file_id[:8]}.part"
        if legacy_part.exists() and not part_path.exists():
            part_path = legacy_part
        else:
            try:
                probe = dest_dir / f".{file_id[:8]}.ccprobe"
                with open(probe, "wb"):
                    pass
                probe.unlink(missing_ok=True)
            except OSError:
                part_path = legacy_part

        if expected_size > 0:
            existing_part_size = 0
            try:
                existing_part_size = int(part_path.stat().st_size) if part_path.exists() else 0
            except Exception:
                existing_part_size = 0
            stage_dir = part_path.parent
            temp_space_error = self._check_free_space(
                stage_dir, max(0, expected_size - existing_part_size), "临时目录" if stage_dir == tmp_dir else "目标目录",
            )
            if temp_space_error:
                return {"ok": False, "error": temp_space_error}
            if not self._same_storage_volume(stage_dir, dest_dir):
                dest_space_error = self._check_free_space(dest_dir, expected_size, "目标目录")
                if dest_space_error:
                    return {"ok": False, "error": dest_space_error}

        base, factor, jitter = self._retry_backoff()
        attempts = self._download_retry_attempts()

        cancel_evt = self._register_download_cancel(file_id)
        pause_evt = self._download_pause_event(file_id)

        # Native C++20 WinHTTP + inline CNG SHA-256 + atomic commit fast path
        # (only when no paused state is already requested and native engine is enabled/built).
        try:
            from . import xfer_native_client as _xfer_native
        except Exception:
            _xfer_native = None
        if (
            _xfer_native is not None
            and _xfer_native.is_available(self._cfg)
            and not pause_evt.is_set()
            and not cancel_evt.is_set()
        ):
            sources = [{"url": url}]
            if relay_mode and fallback_url:
                sources.append({"url": fallback_url})
            try:
                def _on_native_progress(ev: dict) -> None:
                    done = int(ev.get("downloaded_bytes", 0) or 0)
                    tot = int(ev.get("total_bytes", 0) or expected_size or 0)
                    pct = float(ev.get("progress", 0.0) or 0.0)
                    phase = str(ev.get("phase", "downloading") or "downloading")
                    self._report_download_progress(
                        file_id, min(pct, 100.0),
                        downloaded_bytes=done,
                        total_bytes=tot,
                        phase=phase,
                        phase_progress=min(pct, 100.0),
                        detail="正在下载" if phase == "downloading" else "正在保存",
                    )

                native_res = _xfer_native.download_file(
                    task_id=file_id,
                    sources=sources,
                    dest_path=str(dest_path),
                    temp_dir=str(tmp_dir),
                    expected_sha256=sha256_expected,
                    expected_size=expected_size,
                    max_bytes=max_bytes,
                    resume=True,
                    timeout_ms=int(max(10.0, float(getattr(self._cfg.filetransfer, "http_timeout_sec", 30.0))) * 1000),
                    progress_cb=_on_native_progress,
                    cancel_event=cancel_evt,
                )
                if native_res.get("ok"):
                    final_size = int(native_res.get("bytes", 0) or (dest_path.stat().st_size if dest_path.exists() else 0))
                    sha_got = str(native_res.get("sha256", "") or sha256_expected)
                    self._report_download_progress(
                        file_id, 100.0, downloaded_bytes=final_size,
                        total_bytes=final_size or expected_size,
                        phase="completed", phase_progress=100.0, detail="下发完成",
                    )
                    self._last_download_at = self._now_iso()
                    self._last_error = ""
                    return {
                        "ok": True,
                        "file_id": file_id,
                        "saved_as": dest_path.name,
                        "saved_path": str(dest_path),
                        "size": final_size,
                        "sha256": sha_got,
                        "downloaded_at": self._last_download_at,
                    }
                if cancel_evt.is_set() or native_res.get("error") == "cancelled":
                    return {"ok": False, "error": "cancelled"}
                logger.info(
                    "native xfer download returned %s (status=%s), falling back to Python path: file_id=%s",
                    native_res.get("error"), native_res.get("status_code"), file_id,
                )
            except Exception as exc:
                logger.warning("native xfer unavailable during download (%s), falling back to Python path", exc)

        def _check_cancelled(phase: str = "downloading", phase_progress: float = 0.0):
            if cancel_evt.is_set():
                # 清理临时文件，下次重新开始
                try:
                    part_path.unlink(missing_ok=True)
                except Exception:
                    pass
                raise RuntimeError("cancelled")
            if pause_evt.is_set():
                self._report_download_progress(
                    file_id,
                    min(100.0, phase_progress if phase == "downloading" else 100.0),
                    downloaded_bytes=(int(part_path.stat().st_size) if part_path.exists() else 0),
                    total_bytes=expected_size,
                    phase="paused",
                    phase_progress=phase_progress,
                    detail="下发已暂停",
                )
                while pause_evt.is_set():
                    if cancel_evt.is_set():
                        try:
                            part_path.unlink(missing_ok=True)
                        except Exception:
                            pass
                        raise RuntimeError("cancelled")
                    time.sleep(0.2)
                self._report_download_progress(
                    file_id,
                    min(100.0, phase_progress if phase == "downloading" else 100.0),
                    downloaded_bytes=(int(part_path.stat().st_size) if part_path.exists() else 0),
                    total_bytes=expected_size,
                    phase=phase,
                    phase_progress=phase_progress,
                    detail="下载已恢复" if phase == "downloading" else "任务已恢复",
                )

        token_refreshed = False
        last_err = ""
        inline_sha256: Optional[str] = None
        for attempt in range(1, attempts + 1):
            _check_cancelled()
            # 断点续传：从 part 文件大小作为 offset
            try:
                offset = int(part_path.stat().st_size) if part_path.exists() else 0
            except Exception:
                offset = 0

            headers = {}
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"

            try:
                with self._http_client() as client:
                    with client.stream("GET", url, headers=headers) as resp:
                        # 200=全量；206=Range
                        if resp.status_code not in (200, 206):
                            # relay 返回错误（如 token 失效/会话过期）→ 优先回落服务器
                            if relay_mode and fallback_url and not relay_failed_over:
                                logger.info(
                                    "relay status=%s, fail over to server: file_id=%s",
                                    resp.status_code, file_id,
                                )
                                url = fallback_url
                                relay_failed_over = True
                                continue
                            # Token 过期时尝试刷新（仅一次）
                            if resp.status_code in (401, 403) and not token_refreshed:
                                new_url = self._try_refresh_download_token(payload, http_base)
                                if new_url:
                                    url = new_url
                                    token_refreshed = True
                                    continue  # 用新 URL 重试
                            try:
                                text = resp.text
                            except Exception:
                                text = ""
                            last_err = f"download failed: status={resp.status_code} {text[:200]}".strip()
                            raise RuntimeError(last_err)

                        if resp.status_code == 200 and offset > 0:
                            # 服务端不支持 range 或忽略 Range：重新下载
                            try:
                                part_path.unlink(missing_ok=True)
                            except Exception:
                                pass
                            offset = 0

                        try:
                            content_len = int(resp.headers.get("content-length", "0") or "0")
                        except Exception:
                            content_len = 0
                        if max_bytes > 0 and content_len and (offset + content_len) > max_bytes:
                            return {"ok": False, "error": f"file too large: {offset + content_len} > {max_bytes}"}

                        # 追加写入：offset==0 时边下边算 SHA-256（省掉第 2 遍全盘读盘校验），
                        # 且去掉逐块 f.flush() 以避免把 ReadDirectoryChangesW 64KB 缓冲打爆。
                        full_size = (offset + content_len) if content_len else expected_size
                        part_path.parent.mkdir(parents=True, exist_ok=True)
                        last_progress_report = 0.0
                        inline_hasher = hashlib.sha256() if offset == 0 else None
                        inline_sha256 = None
                        with open(part_path, "wb" if offset == 0 else "ab") as f:
                            total = offset
                            for chunk in resp.iter_bytes(chunk_size=self._chunk_size_bytes()):
                                current_pct = (total / full_size * 100.0) if full_size else 0.0
                                _check_cancelled("downloading", current_pct)
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if max_bytes > 0 and total > max_bytes:
                                    raise RuntimeError(f"file too large: > {max_bytes}")
                                f.write(chunk)
                                if inline_hasher is not None:
                                    inline_hasher.update(chunk)
                                # 每 2% 上报一次进度
                                if full_size and full_size > 0:
                                    pct = total / full_size * 100
                                    if pct - last_progress_report >= 2 or pct >= 100:
                                        last_progress_report = pct
                                        self._report_download_progress(
                                            file_id, min(pct, 99.9),
                                            downloaded_bytes=total,
                                            total_bytes=full_size,
                                            phase="downloading",
                                            phase_progress=min(pct, 100.0),
                                            detail="正在下载",
                                        )
                        if inline_hasher is not None:
                            inline_sha256 = inline_hasher.hexdigest()
            except Exception as exc:
                if isinstance(exc, OSError):
                    last_err = self._friendly_io_error(exc, "临时目录")
                else:
                    last_err = str(exc) or last_err or "download failed"
                if last_err == "cancelled":
                    return {"ok": False, "error": "cancelled"}
                if isinstance(exc, OSError) and (
                    int(getattr(exc, "errno", 0) or 0) in (errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS)
                    or int(getattr(exc, "winerror", 0) or 0) in (5, 19, 112)
                ):
                    break
                # relay 连不上/超时/重置 → 回落服务器（同一文件内容，已下载的 part 可继续续传）
                if relay_mode and fallback_url and not relay_failed_over:
                    logger.info("relay unreachable (%s), fail over to server: file_id=%s", last_err, file_id)
                    url = fallback_url
                    relay_failed_over = True
                    continue
                if attempt < attempts:
                    time.sleep(_retry_delay(attempt, base=base, factor=factor, jitter=jitter))
                    continue
                break
            else:
                # 下载完成
                break

        # 循环结束后再检查一次取消状态
        if cancel_evt.is_set():
            return {"ok": False, "error": "cancelled"}

        if not part_path.exists():
            return {"ok": False, "error": last_err or "download failed"}

        # 下载流已结束，但任务尚未完成：大文件校验和跨盘复制仍可能耗时。
        try:
            dl_size = int(part_path.stat().st_size)
        except Exception:
            dl_size = 0
        self._report_download_progress(
            file_id, 100.0, downloaded_bytes=dl_size, total_bytes=dl_size or expected_size,
            phase="verifying", phase_progress=0.0, detail="下载完成，正在校验文件",
        )

        # 校验 size / sha256
        try:
            final_size = int(part_path.stat().st_size)
        except Exception:
            final_size = 0
        if expected_size > 0 and final_size != expected_size:
            if relay_mode and fallback_path and not relay_failed_over:
                logger.info("relay size mismatch, retry via server: file_id=%s", file_id)
                return self._handle_download(self._fallback_payload(payload))
            return {"ok": False, "error": f"size mismatch: expected={expected_size} actual={final_size}"}

        sha256_got = ""
        if inline_sha256:
            sha256_got = inline_sha256
        else:
            try:
                last_verify_report = -1.0

                def _on_hash_chunk(done: int, total: int) -> None:
                    nonlocal last_verify_report
                    pct = min(100.0, done / total * 100.0) if total > 0 else 0.0
                    _check_cancelled("verifying", pct)
                    if pct - last_verify_report >= 5.0 or pct >= 100.0:
                        last_verify_report = pct
                        self._report_download_progress(
                            file_id, 100.0, downloaded_bytes=dl_size,
                            total_bytes=dl_size or expected_size,
                            phase="verifying", phase_progress=pct,
                            detail="正在校验文件",
                        )

                sha256_got = self._sha256_of(part_path, _on_hash_chunk)
            except Exception as exc:
                if str(exc) == "cancelled":
                    return {"ok": False, "error": "cancelled"}
                return {"ok": False, "error": f"sha256 calc failed: {type(exc).__name__}: {exc}"}

        if sha256_expected and sha256_got != sha256_expected:
            try:
                part_path.unlink(missing_ok=True)
            except Exception:
                pass
            if relay_mode and fallback_path and not relay_failed_over:
                logger.info("relay sha256 mismatch, retry via server: file_id=%s", file_id)
                return self._handle_download(self._fallback_payload(payload))
            return {"ok": False, "error": "sha256 mismatch"}

        try:
            self._report_download_progress(
                file_id, 100.0, downloaded_bytes=final_size,
                total_bytes=final_size or expected_size,
                phase="copying", phase_progress=0.0,
                detail=("正在复制到目标目录" if final_size >= _COPY_PROGRESS_THRESHOLD else "正在保存到目标目录"),
            )
            _check_cancelled("copying", 0.0)
            self._move_download_into_place(
                part_path,
                dest_path,
                file_id=file_id,
                total_size=final_size,
                check_control=_check_cancelled,
            )
        except Exception as exc:
            if str(exc) == "cancelled":
                return {"ok": False, "error": "cancelled"}
            if isinstance(exc, OSError):
                return {"ok": False, "error": self._friendly_io_error(exc, "目标目录")}
            return {"ok": False, "error": f"保存失败: {type(exc).__name__}: {exc}"}

        self._report_download_progress(
            file_id, 100.0, downloaded_bytes=final_size,
            total_bytes=final_size or expected_size,
            phase="completed", phase_progress=100.0, detail="下发完成",
        )

        self._last_download_at = self._now_iso()
        self._last_error = ""
        return {
            "ok": True,
            "file_id": file_id,
            "saved_as": dest_path.name,
            "saved_path": str(dest_path),
            "size": final_size,
            "sha256": sha256_got,
            "downloaded_at": self._last_download_at,
        }

    def _handle_upload_homework(self, payload: Dict[str, Any]) -> dict:
        collection = str(payload.get("collection", "") or "").strip()
        upload_path = str(payload.get("upload_path", "") or "").strip()
        upload_chunk_path = str(payload.get("upload_chunk_path", "") or "").strip()
        upload_status_path = str(payload.get("upload_status_path", "") or "").strip()
        upload_complete_path = str(payload.get("upload_complete_path", "") or "").strip()
        raw_scope = payload.get("scope", {}) if isinstance(payload, dict) else {}
        scope = raw_scope if isinstance(raw_scope, dict) else {}
        source_dir_raw = str(payload.get("source_dir", "") or "").strip()
        source_paths_raw = payload.get("source_paths", None)
        if not collection:
            return {"ok": False, "error": "missing collection"}
        if not upload_path and not (upload_chunk_path and upload_status_path and upload_complete_path):
            return {"ok": False, "error": "missing upload_path"}

        # 报告准备状态
        self._report_upload_progress(collection, 0.0, "preparing")

        # 确定回收来源：source_paths > source_dir > 默认 homework_dir
        if isinstance(source_paths_raw, list) and source_paths_raw:
            # 远程浏览指定了具体路径列表
            files = self._resolve_source_paths(source_paths_raw)
            if not files:
                self._report_upload_progress(collection, 0.0, "failed", "指定的路径中未找到可回收的文件")
                return {"ok": False, "error": "no files found in specified source_paths"}
            # source_paths 模式下，homework_dir 使用第一个文件的公共父目录，用于 zip 内相对路径
            homework_dir = self._find_common_parent(files)
            logger.info(
                "upload_homework start (source_paths): collection=%s paths=%s files=%s",
                collection, len(source_paths_raw), len(files),
            )
        else:
            # 确定回收源目录
            custom_dir = self._resolve_save_dir(source_dir_raw)
            homework_dir = custom_dir if custom_dir else self._homework_dir()
            if not homework_dir.exists() or not homework_dir.is_dir():
                self._report_upload_progress(collection, 0.0, "failed", f"回收源目录不存在: {homework_dir}")
                return {"ok": False, "error": f"source dir not found: {homework_dir}"}

            files = _select_homework_files(homework_dir, scope)
            if not files:
                self._report_upload_progress(collection, 0.0, "failed", "no homework files matched by scope")
                return {"ok": False, "error": "no homework files matched by scope"}
            logger.info(
                "upload_homework start: collection=%s source_dir=%s scope_mode=%s files=%s",
                collection, homework_dir,
                str((scope or {}).get("mode", "all") or "all"),
                len(files),
            )

        tmp_dir = self._temp_dir()
        tmp_dir.mkdir(parents=True, exist_ok=True)

        device_id = str(getattr(self._cfg, "device_id", "") or "").strip() or "device"
        sig = _scope_signature(scope)
        # 临时 zip 文件名保持稳定，便于断点续传复用（实际落盘文件名由服务端追加 upload_id 区分）。
        zip_name = _safe_filename(f"homework_{device_id}_{collection}_{sig}.zip", fallback="homework.zip")
        zip_path = tmp_dir / zip_name

        # 打包
        try:
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                base = homework_dir.resolve()
                for p in files:
                    try:
                        rp = p.resolve()
                    except Exception:
                        continue
                    try:
                        rel = rp.relative_to(base)
                    except Exception:
                        continue
                    arcname = str(rel).replace("\\", "/")
                    if not arcname or arcname.startswith("../"):
                        continue
                    try:
                        zf.write(rp, arcname=arcname)
                    except Exception:
                        continue
        except Exception as exc:
            try:
                zip_path.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "error": f"zip failed: {type(exc).__name__}: {exc}"}

        # 限制大小
        origin = str(payload.get("origin", "") or payload.get("__origin__", "") or "").strip()
        try:
            zip_size = int(zip_path.stat().st_size)
        except Exception:
            zip_size = 0
        if zip_size <= 0:
            try:
                zip_path.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "error": "zip is empty"}
        # 大小上限统一交给服务端把关：submit-status 会返回 max_bytes(= 服务端
        # max_submission_file_bytes),下方 _upload_chunked 按 server_max 校验(见
        # "zip too large for server")。客户端不再用自身 max_upload_bytes 提前硬拦——
        # 否则老客户端 client_config.yaml 里被固化的低上限(如 50MB)会拒掉服务端本可
        # 接收的大作业包,而这个值无法在不逐台改配置的情况下下发。
        logger.info("upload_homework zip prepared: path=%s size=%s", str(zip_path), zip_size)

        http_base = self._get_http_base(origin)
        base, factor, jitter = self._retry_backoff()
        attempts = self._upload_retry_attempts()
        chunk_size = self._chunk_size_bytes()

        def _sha256_file(path: Path) -> str:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    b = f.read(1024 * 1024)
                    if not b:
                        break
                    h.update(b)
            return h.hexdigest()

        def _on_native_upload_progress(ev: dict) -> None:
            done_b = int(ev.get("done_bytes", 0) or 0)
            tot_b = int(ev.get("total_bytes", 0) or zip_size or 0)
            pct = (done_b / tot_b * 100.0) if tot_b > 0 else float(ev.get("progress", 0.0) or 0.0)
            self._emit_throttled_upload_progress(
                collection,
                filename=zip_name,
                uploaded_bytes=done_b,
                total_bytes=tot_b,
                progress_pct=pct,
            )

        def _native_upload_timeout_ms() -> int:
            http_base_to = float(
                getattr(getattr(self._cfg, "filetransfer", None), "http_timeout_sec", 30.0) or 30.0
            )
            return int(max(30.0, min(300.0, http_base_to * 3.0)) * 1000)

        def _upload_chunked() -> dict:
            # upload_id 使用 zip 内容 sha256 前缀，保证重试/重启后可稳定续传。
            sha256_hex = _sha256_file(zip_path)
            upload_id = sha256_hex[:16]

            status_url = _normalize_http_url(http_base, upload_status_path)
            chunk_url = _normalize_http_url(http_base, upload_chunk_path)
            complete_url = _normalize_http_url(http_base, upload_complete_path)
            if not (status_url and chunk_url and complete_url):
                return {"ok": False, "error": "chunk upload endpoints missing"}

            status_base, status_q = _split_url_query(status_url)
            chunk_base, chunk_q = _split_url_query(chunk_url)
            complete_base, complete_q = _split_url_query(complete_url)

            def _get_status(client: httpx.Client) -> dict:
                resp = client.get(
                    status_base,
                    params={**status_q, "upload_id": upload_id, "filename": zip_name},
                )
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                if resp.status_code != 200 or not (isinstance(data, dict) and bool(data.get("ok"))):
                    msg = ""
                    if isinstance(data, dict):
                        msg = str(data.get("error", "") or data.get("detail", "") or "")
                    raise RuntimeError(msg or f"status failed: status={resp.status_code}")
                return data

            with self._http_client() as client:
                st = _get_status(client)
                try:
                    offset = int(st.get("offset", 0) or 0)
                except Exception:
                    offset = 0
                try:
                    server_max = int(st.get("max_bytes", 0) or 0)
                except Exception:
                    server_max = 0
                if server_max > 0 and zip_size > server_max:
                    return {"ok": False, "error": f"zip too large for server: {zip_size} > {server_max}"}
                if offset < 0:
                    offset = 0
                if offset > zip_size:
                    return {"ok": False, "error": f"server offset invalid: {offset} > {zip_size}"}
                logger.info(
                    "upload_homework chunked: upload_id=%s offset=%s total=%s chunk=%s",
                    upload_id,
                    offset,
                    zip_size,
                    chunk_size,
                )

                if offset < zip_size and self._can_use_native_upload():
                    try:
                        from . import xfer_native_client as _xfer_native
                        native_chunk_url = (
                            f"{chunk_base}?{urlencode({**chunk_q, 'upload_id': upload_id, 'filename': zip_name})}"
                        )
                        native_status_url = (
                            f"{status_base}?{urlencode({**status_q, 'upload_id': upload_id, 'filename': zip_name})}"
                        )
                        native_res = _xfer_native.upload_chunked(
                            native_chunk_url,
                            str(zip_path),
                            status_url=native_status_url,
                            chunk_size=chunk_size,
                            start_offset=offset,
                            timeout_ms=_native_upload_timeout_ms(),
                            max_retries=attempts,
                            progress_cb=_on_native_upload_progress,
                        )
                        if native_res.get("ok"):
                            offset = zip_size
                        else:
                            sc = int(native_res.get("status_code", 0) or 0)
                            ec = str(native_res.get("error_code", "") or "")
                            if sc in (403, 413) or ec in ("forbidden", "payload_too_large", "cancelled"):
                                fail_off = int(native_res.get("offset", offset) or offset)
                                err_msg = str(
                                    native_res.get("error", "")
                                    or (f"chunk failed: status={sc}" if sc else ec or "chunk upload failed")
                                )
                                self._report_upload_progress(
                                    collection,
                                    (fail_off / zip_size * 100.0) if zip_size > 0 else 0.0,
                                    "failed",
                                    err_msg,
                                    filename=zip_name,
                                    uploaded_bytes=fail_off,
                                    total_bytes=zip_size,
                                )
                                return {"ok": False, "error": err_msg}
                            logger.info(
                                "native xfer chunked upload returned %s (status=%s), falling back to Python path: upload_id=%s",
                                native_res.get("error"),
                                sc,
                                upload_id,
                            )
                            try:
                                st2 = _get_status(client)
                                off2 = int(st2.get("offset", offset) or offset)
                                if 0 <= off2 <= zip_size:
                                    offset = off2
                            except Exception:
                                pass
                    except Exception as exc:
                        logger.warning("native xfer chunked upload errored (%s), falling back to Python path", exc)
                        try:
                            st2 = _get_status(client)
                            off2 = int(st2.get("offset", offset) or offset)
                            if 0 <= off2 <= zip_size:
                                offset = off2
                        except Exception:
                            pass

                if offset < zip_size:
                    with open(zip_path, "rb") as f:
                        while offset < zip_size:
                            f.seek(offset)
                            chunk = f.read(chunk_size)
                            if not chunk:
                                break

                            sent_ok = False
                            last_err = ""
                            for attempt in range(1, attempts + 1):
                                try:
                                    resp = client.post(
                                        chunk_base,
                                        params={**chunk_q, "upload_id": upload_id, "offset": offset, "filename": zip_name},
                                        content=chunk,
                                        headers={"Content-Type": "application/octet-stream"},
                                    )
                                    if resp.status_code == 409:
                                        try:
                                            data = resp.json()
                                        except Exception:
                                            data = {}
                                        try:
                                            expected = int((data or {}).get("expected_offset", 0) or 0)
                                        except Exception:
                                            expected = 0
                                        offset = max(0, expected)
                                        sent_ok = True  # 继续 while 循环
                                        break

                                    if resp.status_code != 200:
                                        try:
                                            text = resp.text
                                        except Exception:
                                            text = ""
                                        raise RuntimeError(f"chunk failed: status={resp.status_code} {text[:200]}".strip())

                                    try:
                                        data = resp.json()
                                    except Exception:
                                        data = {}
                                    if not (isinstance(data, dict) and bool(data.get("ok"))):
                                        raise RuntimeError(str((data or {}).get("error", "") or "chunk failed"))

                                    try:
                                        offset = int(data.get("offset", offset) or offset)
                                    except Exception:
                                        offset = offset + len(chunk)
                                    sent_ok = True
                                    self._emit_throttled_upload_progress(
                                        collection,
                                        filename=zip_name,
                                        uploaded_bytes=offset,
                                        total_bytes=zip_size,
                                    )
                                    break
                                except Exception as exc:
                                    last_err = str(exc) or last_err or "chunk upload failed"
                                    if attempt < attempts:
                                        time.sleep(_retry_delay(attempt, base=base, factor=factor, jitter=jitter))
                                        try:
                                            st2 = _get_status(client)
                                            offset = int(st2.get("offset", offset) or offset)
                                            offset = max(0, offset)
                                        except Exception:
                                            pass
                                        continue
                                    break

                            if not sent_ok:
                                self._report_upload_progress(
                                    collection, (offset / zip_size * 100.0) if zip_size > 0 else 0.0, "failed",
                                    last_err or "chunk upload failed",
                                    filename=zip_name, uploaded_bytes=offset, total_bytes=zip_size
                                )
                                return {"ok": False, "error": last_err or "chunk upload failed"}

                # 报告上传即将完成
                self._report_upload_progress(
                    collection, 99.0, "completing",
                    filename=zip_name, uploaded_bytes=zip_size, total_bytes=zip_size
                )

                # 完成
                resp = client.post(
                    complete_base,
                    params={**complete_q, "upload_id": upload_id, "filename": zip_name},
                    json={"total_size": zip_size, "sha256": sha256_hex},
                )
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                if resp.status_code != 200:
                    msg = ""
                    if isinstance(data, dict):
                        msg = str(data.get("error", "") or data.get("detail", "") or "")
                    return {"ok": False, "error": msg or f"complete failed: status={resp.status_code}"}
                if not (isinstance(data, dict) and bool(data.get("ok"))):
                    return {"ok": False, "error": str((data or {}).get("error", "") or "complete failed")}
                return data

        def _upload_multipart() -> dict:
            url = upload_path
            if url.startswith("/"):
                url = urljoin(http_base, url)
            elif not (url.startswith("http://") or url.startswith("https://")):
                url = urljoin(http_base + "/", url)
            logger.info("upload_homework multipart fallback: url=%s", url)

            # 报告开始上传
            self._report_upload_progress(
                collection, 0.0, "uploading",
                filename=zip_name, uploaded_bytes=0, total_bytes=zip_size
            )

            if self._can_use_native_upload():
                try:
                    from . import xfer_native_client as _xfer_native
                    native_res = _xfer_native.upload_multipart(
                        url,
                        str(zip_path),
                        file_field="file",
                        filename=zip_name,
                        content_type="application/zip",
                        timeout_ms=_native_upload_timeout_ms(),
                        max_retries=attempts,
                        progress_cb=_on_native_upload_progress,
                    )
                    sc = int(native_res.get("status_code", 0) or 0)
                    if sc > 0:
                        body_text = str(native_res.get("body", "") or "")
                        try:
                            data = json.loads(body_text) if body_text else {}
                        except Exception:
                            data = {}
                        if native_res.get("ok"):
                            if isinstance(data, dict) and bool(data.get("ok")):
                                self._report_upload_progress(
                                    collection, 100.0, "completing",
                                    filename=zip_name, uploaded_bytes=zip_size, total_bytes=zip_size
                                )
                                return data
                            msg = (
                                str(data.get("error", "") or data.get("detail", "") or "upload failed")
                                if isinstance(data, dict)
                                else "upload failed"
                            )
                            self._report_upload_progress(
                                collection, 0.0, "failed", msg,
                                filename=zip_name, uploaded_bytes=0, total_bytes=zip_size
                            )
                            return {"ok": False, "error": msg}

                        msg = (
                            str(data.get("error", "") or data.get("detail", "") or "")
                            if isinstance(data, dict)
                            else ""
                        )
                        msg = msg or str(native_res.get("error", "") or f"upload failed: status={sc}")
                        self._report_upload_progress(
                            collection, 0.0, "failed", msg,
                            filename=zip_name, uploaded_bytes=0, total_bytes=zip_size
                        )
                        return {"ok": False, "error": msg}

                    if str(native_res.get("error_code", "") or "") == "cancelled":
                        msg = str(native_res.get("error", "") or "cancelled")
                        self._report_upload_progress(
                            collection, 0.0, "failed", msg,
                            filename=zip_name, uploaded_bytes=0, total_bytes=zip_size
                        )
                        return {"ok": False, "error": msg}

                    logger.info(
                        "native xfer multipart upload returned no HTTP status (%s), falling back to httpx",
                        native_res.get("error"),
                    )
                except Exception as exc:
                    logger.warning("native xfer multipart upload errored (%s), falling back to httpx", exc)

            last_err = ""
            for attempt in range(1, attempts + 1):
                try:
                    with self._http_client() as client, open(zip_path, "rb") as f:
                        resp = client.post(url, files={"file": (zip_name, f, "application/zip")})
                    try:
                        data = resp.json()
                    except Exception:
                        data = {}
                    if resp.status_code != 200:
                        msg = str((data or {}).get("error", "") or (data or {}).get("detail", "") or "")
                        raise RuntimeError(msg or f"upload failed: status={resp.status_code}")
                    if not (isinstance(data, dict) and bool(data.get("ok"))):
                        raise RuntimeError(str((data or {}).get("error", "") or "upload failed"))
                    # 报告上传完成
                    self._report_upload_progress(
                        collection, 100.0, "completing",
                        filename=zip_name, uploaded_bytes=zip_size, total_bytes=zip_size
                    )
                    return data
                except Exception as exc:
                    last_err = str(exc) or last_err or "upload failed"
                    if attempt < attempts:
                        time.sleep(_retry_delay(attempt, base=base, factor=factor, jitter=jitter))
                        continue
                    break
            # 报告上传失败
            self._report_upload_progress(
                collection, 0.0, "failed", last_err or "upload failed",
                filename=zip_name, uploaded_bytes=0, total_bytes=zip_size
            )
            return {"ok": False, "error": last_err or "upload failed"}

        # 优先使用分片上传；若服务端未下发 chunk endpoints，则回退到 multipart（兼容旧服务端）
        if upload_chunk_path and upload_status_path and upload_complete_path:
            resp_json = _upload_chunked()
        else:
            resp_json = _upload_multipart()

        if not (isinstance(resp_json, dict) and bool(resp_json.get("ok"))):
            msg = str((resp_json or {}).get("error", "") or "upload failed")
            self._report_upload_progress(collection, 0.0, "failed", msg, filename=zip_name)
            return {"ok": False, "error": msg}

        self._last_upload_at = self._now_iso()
        self._last_error = ""
        # 上传成功后清理临时 zip；失败则保留便于断点续传/排查
        try:
            zip_path.unlink(missing_ok=True)
        except Exception:
            pass

        # 报告上传成功
        self._report_upload_progress(
            collection, 100.0, "done",
            filename=zip_name, uploaded_bytes=zip_size, total_bytes=zip_size
        )

        return {
            "ok": True,
            "collection": collection,
            "zip_name": zip_name,
            "zip_size": zip_size,
            "uploaded_at": self._last_upload_at,
            "server": resp_json,
        }

    def get_status(self) -> dict:
        return {
            "enabled": self._enabled,
            "download_dir": str(self._download_dir()),
            "homework_dir": str(self._homework_dir()),
            "last_download_at": self._last_download_at,
            "last_upload_at": self._last_upload_at,
            "last_error": self._last_error,
        }

    def get_config(self) -> dict:
        # 仅返回与 filetransfer 相关的配置快照（避免暴露 secret_key 等敏感信息）
        try:
            return {"module": self.module_name, "config": asdict(self._cfg.filetransfer)}
        except Exception:
            return {"module": self.module_name, "config": {}}
