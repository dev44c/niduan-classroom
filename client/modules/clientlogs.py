"""客户端日志上传与实时 tail 模块。

- upload: 收到服务端 command 后，收集本地日志文件上传到服务端
- start_tail / stop_tail: 实时追踪日志文件新增内容，通过 WebSocket event 推送

日志存放位置（由 client/logging_setup.py 统一管理）:
    {PROGRAMDATA}/ClassroomControl/client/
    ├── client-startup.log / client-startup.log.1   (main_new.py 自己的 stdout/stderr 捕获)
    ├── client-all.log(.1..)                         (聚合 WARN+)
    ├── watchdog.log(.1..)
    ├── watchdog-main-stdout.log(.log.1..)
    ├── service-stdout.log / service-stderr.log     (nssm 服务模式)
    └── modules/<name>.log(.1..)
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from .base import BaseClientModule
from ..config import BASE_DIR, load_config

logger = logging.getLogger("client.clientlogs")

# 客户端日志根目录（与 client.logging_setup 保持一致）
_CLIENT_LOG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "ClassroomControl" / "client"
_MODULES_DIR = _CLIENT_LOG_DIR / "modules"
# NetGuard 数据库（含 audit_log 表）
_NETGUARD_DB = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "NetGuard" / "netguard.sqlite"


def _module_log_glob(short_name: str) -> List[Path]:
    """返回 modules/<short_name>.log + 所有滚转备份（.log.1 .log.2 ...）"""
    result: List[Path] = []
    try:
        if not _MODULES_DIR.exists():
            return result
        for f in sorted(_MODULES_DIR.glob(f"{short_name}.log*")):
            if f.is_file():
                result.append(f)
    except Exception:
        pass
    return result


# 日志类别 → 收集函数，返回 [(filename, Path)] 列表。
# 动态生成（例如 audit_log 导出）的类别也通过这里表达。
def _collect_by_modules(*names: str) -> List[Tuple[str, Path]]:
    """从 modules/ 目录收集若干短名对应的日志文件。"""
    out: List[Tuple[str, Path]] = []
    for n in names:
        for p in _module_log_glob(n):
            if p.stat().st_size > 0:
                out.append((p.name, p))
    return out


def _collect_startup() -> List[Tuple[str, Path]]:
    out: List[Tuple[str, Path]] = []
    for p in [_CLIENT_LOG_DIR / "client-startup.log", _CLIENT_LOG_DIR / "client-startup.log.1"]:
        if p.exists() and p.is_file() and p.stat().st_size > 0:
            out.append((p.name, p))
    return out


def _collect_aggregate() -> List[Tuple[str, Path]]:
    out: List[Tuple[str, Path]] = []
    if _CLIENT_LOG_DIR.exists():
        for p in sorted(_CLIENT_LOG_DIR.glob("client-all.log*")):
            if p.is_file() and p.stat().st_size > 0:
                out.append((p.name, p))
    return out


def _collect_watchdog() -> List[Tuple[str, Path]]:
    out: List[Tuple[str, Path]] = []
    if not _CLIENT_LOG_DIR.exists():
        return out
    patterns = [
        "watchdog.log*",
        "watchdog-main-stdout.log*",
        "service-stdout.log*",
        "service-stderr.log*",
    ]
    for pat in patterns:
        for p in sorted(_CLIENT_LOG_DIR.glob(pat)):
            if p.is_file() and p.stat().st_size > 0:
                out.append((p.name, p))
    return out


def _export_netguard_audit() -> List[Tuple[str, Path]]:
    """从 NetGuard SQLite 的 audit_log 表导出最近 7 天记录到 JSONL 临时文件。

    直接上传 sqlite 文件会和 netguard 进程争锁；用 ro+immutable 只读连接更稳，
    并把结果落到一个临时文件，调用方用完后负责删除。
    """
    if not _NETGUARD_DB.exists():
        return []
    try:
        # 只读模式打开（file:...?mode=ro&immutable=1）避免写锁竞争
        uri = f"file:{_NETGUARD_DB.as_posix()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            # 判表存在性（容错：老版本可能无此表）
            row = cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='audit_log'"
            ).fetchone()
            if not row:
                return []
            since = int(time.time()) - 7 * 24 * 3600
            # audit_log 的时间列名可能是 ts 或 created_at；优先检查
            cols = {r[1] for r in cur.execute("PRAGMA table_info(audit_log)").fetchall()}
            time_col = "ts" if "ts" in cols else ("created_at" if "created_at" in cols else None)
            if time_col:
                sql = f"SELECT * FROM audit_log WHERE {time_col} >= ? ORDER BY {time_col} DESC LIMIT 50000"
                rows = cur.execute(sql, (since,)).fetchall()
            else:
                rows = cur.execute("SELECT * FROM audit_log ORDER BY rowid DESC LIMIT 50000").fetchall()
        finally:
            conn.close()
    except Exception as e:
        logger.warning("netguard audit export failed: %s", e)
        return []

    if not rows:
        return []

    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix="netguard-audit-", suffix=".jsonl", dir=str(_CLIENT_LOG_DIR if _CLIENT_LOG_DIR.exists() else None)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps({k: r[k] for k in r.keys()}, ensure_ascii=False, default=str))
                fh.write("\n")
        p = Path(tmp_path)
        return [(p.name, p)]
    except Exception as e:
        logger.warning("netguard audit temp file failed: %s", e)
        return []


# 类别名 → 收集函数
# 已被下面具名类别覆盖的模块短名；其余 modules/*.log 由 "other" 兜底类别统一上传。
_GROUPED_MODULE_SHORTS = {
    "connector", "connector_hub", "discovery",
    "announce", "message", "desktop_bulletin",
    "netguard",
    "filetransfer", "p2p_relay", "filemanager",
    "classroom", "feature_lock", "input_lock", "interaction_popup", "file_submission_popup",
    "screenbroadcast", "screenbroadcast_webrtc", "screenbroadcast_publish",
    "screenwatch",
    "remotedesktop_vnc", "remotedesktop_webrtc",
    "sysctl",
    "license_guard",
    "process_policy", "process_protect", "clientlogs",
}


def _collect_other_modules() -> List[Tuple[str, Path]]:
    """收集所有未被具名类别覆盖的 modules/<name>.log（+ 滚转备份）。

    日志已改为按 logger 名自动路由，新模块无需登记即生成专属文件；本兜底确保它们也能上传。
    """
    out: List[Tuple[str, Path]] = []
    if not _MODULES_DIR.exists():
        return out
    for p in sorted(_MODULES_DIR.glob("*.log*")):
        if not p.is_file() or p.stat().st_size == 0:
            continue
        short = p.name.split(".log")[0]
        if short in _GROUPED_MODULE_SHORTS:
            continue
        out.append((p.name, p))
    return out


_LOG_COLLECTORS: Dict[str, Callable[[], List[Tuple[str, Path]]]] = {
    "startup": _collect_startup,
    "aggregate": _collect_aggregate,
    "watchdog": _collect_watchdog,
    "netguard_audit": _export_netguard_audit,
    # 下面都是按 modules/<name>.log 汇总
    "connector": lambda: _collect_by_modules("connector", "connector_hub", "discovery"),
    "announce": lambda: _collect_by_modules("announce", "message", "desktop_bulletin"),
    "netguard": lambda: _collect_by_modules("netguard"),
    "filetransfer": lambda: _collect_by_modules("filetransfer", "p2p_relay", "filemanager"),
    "classroom": lambda: _collect_by_modules(
        "classroom", "feature_lock", "input_lock", "interaction_popup", "file_submission_popup"
    ),
    "screenbroadcast": lambda: _collect_by_modules(
        "screenbroadcast", "screenbroadcast_webrtc", "screenbroadcast_publish"
    ),
    "screenwatch": lambda: _collect_by_modules("screenwatch"),
    "remotedesktop": lambda: _collect_by_modules("remotedesktop_vnc", "remotedesktop_webrtc"),
    "sysctl": lambda: _collect_by_modules("sysctl"),
    "misc": lambda: _collect_by_modules(
        "license_guard", "process_policy", "process_protect", "clientlogs",
    ),
    # 兜底：日志已改为按 logger 名自动路由（client/logging_setup.py），未被上面具名类别
    # 覆盖的 modules/*.log 也要能上传，否则新模块日志会"有文件但传不出去"。
    "other": lambda: _collect_other_modules(),
}

# ===== 本地日志清理相关 =====

# 标准 logging 格式 "%Y-%m-%d %H:%M:%S" 开头（`_FORMATTER` in logging_setup.py）
_LINE_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")

# 读取末尾多少字节用于找最后一条可解析时间戳
_TAIL_READ_BYTES = 16 * 1024

# 历史备份文件名：foo.log.1 / foo.log.2 等；.log 主文件不带结尾数字
_BACKUP_SUFFIX_RE = re.compile(r"\.log\.\d+$")

# 客户端日志本地设置（retention 等）
_CLIENTLOGS_SETTINGS_FILE = _CLIENT_LOG_DIR / "clientlogs_settings.json"
_DEFAULT_RETENTION_DAYS = 30
# retention 后台清理周期
_RETENTION_LOOP_INTERVAL_SEC = 6 * 3600
# 即使 last-line 解析失败，文件 mtime 超过 "retention_days + MTIME_SLACK_DAYS" 才作为兜底删除
# 给一个宽限，避免把"最近才轮转但内部只有老内容"的文件误杀
_MTIME_SLACK_DAYS = 3


def _load_retention_days() -> int:
    """读取本地持久化的 retention_days；缺省 30。"""
    try:
        if _CLIENTLOGS_SETTINGS_FILE.exists():
            data = json.loads(_CLIENTLOGS_SETTINGS_FILE.read_text(encoding="utf-8"))
            val = int(data.get("retention_days") or _DEFAULT_RETENTION_DAYS)
            if val < 1:
                return _DEFAULT_RETENTION_DAYS
            if val > 3650:
                return 3650
            return val
    except Exception as exc:
        logger.warning("load retention settings failed: %s", exc)
    return _DEFAULT_RETENTION_DAYS


def _save_retention_days(days: int) -> None:
    """持久化 retention_days 到本地 JSON。"""
    try:
        _CLIENT_LOG_DIR.mkdir(parents=True, exist_ok=True)
        _CLIENTLOGS_SETTINGS_FILE.write_text(
            json.dumps({"retention_days": int(days)}, ensure_ascii=False),
            encoding="utf-8",
        )
        logger.info("retention_days saved: %d", days)
    except Exception as exc:
        logger.error("save retention settings failed: %s", exc, exc_info=True)


def _parse_line_ts(line: str) -> Optional[float]:
    """解析日志行开头 "YYYY-MM-DD HH:MM:SS" 为 epoch 秒；无法解析返回 None。"""
    m = _LINE_TS_RE.match(line.lstrip("﻿ \t"))
    if not m:
        return None
    try:
        dt = datetime(
            int(m.group(1)), int(m.group(2)), int(m.group(3)),
            int(m.group(4)), int(m.group(5)), int(m.group(6)),
        )
        return dt.timestamp()
    except Exception:
        return None


def _read_last_log_ts(path: Path) -> Optional[float]:
    """从文件尾部读回若干 KB，反向扫描每行首的时间戳，返回能解析到的最晚一个。

    格式不规范（无 asctime）的文件（例如 updater/apply-helper.log 可能有 print 原样输出）
    可能解析不到；调用方需自行 fallback。
    """
    try:
        size = path.stat().st_size
    except Exception:
        return None
    if size <= 0:
        return None
    try:
        with open(path, "rb") as fh:
            start = max(0, size - _TAIL_READ_BYTES)
            fh.seek(start)
            chunk = fh.read(size - start)
    except Exception as exc:
        logger.debug("read tail of %s failed: %s", path, exc)
        return None
    try:
        text = chunk.decode("utf-8", errors="replace")
    except Exception:
        return None
    lines = text.splitlines()
    # 从后往前找第一条能解析的时间戳
    for ln in reversed(lines):
        ts = _parse_line_ts(ln)
        if ts is not None:
            return ts
    return None


def _is_backup_log_file(path: Path) -> bool:
    """判断是否为轮转备份文件（.log.N 或老式 .log.1 等）。"""
    return bool(_BACKUP_SUFFIX_RE.search(path.name))


def _enumerate_all_log_files() -> List[Path]:
    """枚举客户端日志目录下所有 .log*/.jsonl 文件（含 modules/ 子目录）。"""
    result: List[Path] = []
    if not _CLIENT_LOG_DIR.exists():
        return result
    patterns = ("*.log", "*.log.*", "*.jsonl")
    try:
        for pat in patterns:
            for p in _CLIENT_LOG_DIR.glob(pat):
                if p.is_file():
                    result.append(p)
        if _MODULES_DIR.exists():
            for pat in patterns:
                for p in _MODULES_DIR.glob(pat):
                    if p.is_file():
                        result.append(p)
    except Exception as exc:
        logger.warning("enumerate log files failed: %s", exc)
    return result


def _find_handler_for_path(path: Path) -> Optional[logging.Handler]:
    """在当前进程的 root logger 及所有命名 logger 中，查找写入该 path 的 RotatingFileHandler。

    找到后可通过 handler.acquire()/release() 在截断时短暂阻塞同进程并发写。
    外部进程（watchdog/nssm）写入的文件无法通过这种方式同步；对那些文件做 best-effort。
    """
    try:
        target = str(path.resolve())
    except Exception:
        target = str(path)
    # 遍历所有已注册 logger + root
    try:
        root = logging.getLogger()
        candidates = [root] + [logging.getLogger(n) for n in list(logging.root.manager.loggerDict)]
    except Exception:
        candidates = [logging.getLogger()]
    for lg in candidates:
        handlers = getattr(lg, "handlers", None) or []
        for h in handlers:
            fn = getattr(h, "baseFilename", None)
            if not fn:
                continue
            try:
                if os.path.normcase(os.path.abspath(fn)) == os.path.normcase(os.path.abspath(target)):
                    return h
            except Exception:
                continue
    return None


def _rewrite_keep_recent(path: Path, cutoff_ts: float) -> Tuple[bool, int, int]:
    """就地重写 path，保留行首时间戳 >= cutoff_ts 的内容；解析不到时间戳的行整块丢弃。

    对由当前进程 RotatingFileHandler 管理的文件，先 acquire 其锁，避免与并发写竞争。
    外部进程持有的文件句柄（watchdog.log 等）会有微小竞争：rewrite 期间外部进程写入的字节
    可能被覆盖/截断，但权衡可接受（清空操作本就是管理员显式触发）。

    返回 (success, kept_bytes, removed_bytes)。
    """
    handler = _find_handler_for_path(path)
    if handler is not None:
        try:
            handler.acquire()
        except Exception:
            handler = None

    removed = 0
    kept = 0
    try:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except FileNotFoundError:
            return (True, 0, 0)
        except Exception as exc:
            logger.warning("read %s for rewrite failed: %s", path, exc)
            return (False, 0, 0)

        original_size = len(data)
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            logger.warning("decode %s for rewrite failed, truncating", path)
            text = ""

        lines = text.splitlines(keepends=True)
        keep_from_idx: Optional[int] = None
        for i, ln in enumerate(lines):
            ts = _parse_line_ts(ln)
            if ts is not None and ts >= cutoff_ts:
                keep_from_idx = i
                break

        if keep_from_idx is None:
            new_content = b""
        else:
            new_content = "".join(lines[keep_from_idx:]).encode("utf-8", errors="replace")

        # 如果 handler 是 RotatingFileHandler：关闭它的流，截断，让下次 emit 重新打开
        rotating_handler = None
        if handler is not None and hasattr(handler, "stream") and hasattr(handler, "_open"):
            rotating_handler = handler
            try:
                if rotating_handler.stream is not None:
                    rotating_handler.stream.flush()
                    rotating_handler.stream.close()
                    rotating_handler.stream = None
            except Exception as exc:
                logger.debug("close handler stream for %s failed: %s", path, exc)
                rotating_handler = None

        try:
            with open(path, "wb") as fh:
                fh.write(new_content)
            kept = len(new_content)
            removed = max(0, original_size - kept)
        except PermissionError as exc:
            logger.warning("rewrite %s blocked (file locked by other process?): %s", path, exc)
            return (False, 0, 0)
        except Exception as exc:
            logger.error("rewrite %s failed: %s", path, exc, exc_info=True)
            return (False, 0, 0)

        # 让 handler 下次写入时重新打开，避免 fd 仍指向旧 inode（虽然 Windows 上 truncate 不换 inode）
        if rotating_handler is not None:
            try:
                rotating_handler.stream = rotating_handler._open()
            except Exception as exc:
                logger.debug("reopen handler stream for %s failed: %s", path, exc)

        return (True, kept, removed)
    finally:
        if handler is not None:
            try:
                handler.release()
            except Exception:
                pass


def _delete_if_locked_gracefully(path: Path) -> bool:
    """删除文件；Windows 下被占用返回 False。"""
    try:
        path.unlink(missing_ok=True)
        return True
    except PermissionError as exc:
        logger.warning("delete %s blocked (in use?): %s", path, exc)
        return False
    except Exception as exc:
        logger.warning("delete %s failed: %s", path, exc)
        return False


# 每个文件最大上传大小
_MAX_FILE_BYTES = 10 * 1024 * 1024  # 10MB
# 上传重试策略
_UPLOAD_RETRIES = 3
_UPLOAD_BACKOFF_BASE = 1.0
_UPLOAD_BACKOFF_FACTOR = 4.0
_UPLOAD_BACKOFF_JITTER = 0.2


def _http_base_from_ws_url(ws_url: str) -> str:
    p = urlparse(str(ws_url or "").strip())
    scheme = "https" if (p.scheme or "").lower() == "wss" else "http"
    return f"{scheme}://{p.netloc}"


class ClientLogsModule(BaseClientModule):
    module_name = "clientlogs"

    def __init__(self):
        self._uploading = False
        self._tailing = False
        self._tail_stop = threading.Event()
        self._tail_thread: Optional[threading.Thread] = None
        self._event_reporter: Optional[Callable] = None
        self._local_http_base: str = ""
        self._upload_timeout_sec: float = 30.0
        self._retention_days: int = _load_retention_days()
        self._retention_stop = threading.Event()
        self._retention_thread: Optional[threading.Thread] = None
        self._start_retention_loop()

    def set_local_http_base(self, ws_url: str) -> None:
        self._local_http_base = _http_base_from_ws_url(ws_url) if ws_url else ""

    def _get_http_base(self, origin: str = "") -> str:
        if origin == "local" and self._local_http_base:
            return self._local_http_base
        config = load_config()
        return _http_base_from_ws_url(config.server.url)

    def set_event_reporter(self, fn: Callable):
        """注入 connector.send_sync 用于推送 tail 数据。"""
        self._event_reporter = fn

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "upload":
            return self._do_upload(data)
        if action == "list_categories":
            return {"ok": True, "categories": sorted(_LOG_COLLECTORS.keys())}
        if action == "start_tail":
            return self._start_tail(data)
        if action == "stop_tail":
            return self._stop_tail()
        if action == "clear_local_logs":
            return self._clear_local_logs(data)
        return {"ok": False, "error": f"Unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        if action == "set_retention":
            return self._apply_retention_sync(data)
        return {"ok": True}

    def get_status(self) -> dict:
        return {
            "uploading": self._uploading,
            "tailing": self._tailing,
            "retention_days": self._retention_days,
        }

    def get_config(self) -> dict:
        return {
            "categories": sorted(_LOG_COLLECTORS.keys()),
            "retention_days": self._retention_days,
        }

    # ===== 清空本地日志 =====

    def _clear_local_logs(self, data: dict) -> dict:
        """清空客户端本地日志，保留最近 keep_recent_hours 小时内的内容。

        实现要点：
          - 备份文件（.log.N / .jsonl）：最后一条可解析的时间戳早于 cutoff → 删除；
            解析不到时间戳又 mtime < cutoff - slack → 兜底删除；其余保留
          - 活跃 .log 主文件：acquire RotatingFileHandler 锁后重写，保留行首 ts >= cutoff 的行
          - 无法定位 handler 的活跃文件（watchdog.log 等外部进程写入）：best-effort 重写
        """
        try:
            keep_hours = float(data.get("keep_recent_hours", 1) or 0)
        except Exception:
            keep_hours = 1.0
        if keep_hours < 0:
            keep_hours = 0.0
        if keep_hours > 24 * 365:
            keep_hours = 24 * 365

        now = time.time()
        cutoff = now - keep_hours * 3600
        mtime_cutoff = now - keep_hours * 3600 - _MTIME_SLACK_DAYS * 86400

        files = _enumerate_all_log_files()
        deleted: List[str] = []
        rewritten: List[str] = []
        skipped: List[str] = []
        total_removed = 0
        total_kept = 0

        for fp in files:
            try:
                is_backup = _is_backup_log_file(fp)
                if is_backup:
                    last_ts = _read_last_log_ts(fp)
                    try:
                        fmtime = fp.stat().st_mtime
                    except Exception:
                        fmtime = now
                    if last_ts is not None:
                        if last_ts < cutoff:
                            if _delete_if_locked_gracefully(fp):
                                deleted.append(fp.name)
                            else:
                                skipped.append(fp.name)
                        else:
                            # 备份文件里还有较新内容：保守起见整个文件保留
                            skipped.append(fp.name)
                    else:
                        # 无时间戳：用 mtime 兜底（带 slack）
                        if fmtime < mtime_cutoff:
                            if _delete_if_locked_gracefully(fp):
                                deleted.append(fp.name)
                                logger.warning(
                                    "backup %s deleted via mtime fallback (no parseable timestamps; "
                                    "please ensure logs include asctime)",
                                    fp.name,
                                )
                            else:
                                skipped.append(fp.name)
                        else:
                            skipped.append(fp.name)
                    continue

                # 活跃日志 / .jsonl：就地重写（keep_hours=0 等价于整体清空）
                ok, kept, removed = _rewrite_keep_recent(fp, cutoff)
                if ok:
                    rewritten.append(fp.name)
                    total_kept += kept
                    total_removed += removed
                else:
                    skipped.append(fp.name)
            except Exception as exc:
                logger.warning("clear_local_logs: handle %s failed: %s", fp, exc)
                skipped.append(fp.name)

        logger.info(
            "clear_local_logs done: keep_hours=%s deleted=%d rewritten=%d skipped=%d "
            "removed_bytes=%d kept_bytes=%d",
            keep_hours, len(deleted), len(rewritten), len(skipped), total_removed, total_kept,
        )
        return {
            "ok": True,
            "keep_recent_hours": keep_hours,
            "deleted": deleted,
            "rewritten": rewritten,
            "skipped": skipped,
            "removed_bytes": total_removed,
            "kept_bytes": total_kept,
        }

    # ===== 有效期配置 =====

    def _apply_retention_sync(self, data: dict) -> dict:
        """接收服务端推送的 retention_days。"""
        try:
            days = int(data.get("retention_days") or _DEFAULT_RETENTION_DAYS)
        except Exception:
            days = _DEFAULT_RETENTION_DAYS
        if days < 1:
            days = 1
        if days > 3650:
            days = 3650
        if days != self._retention_days:
            self._retention_days = days
            _save_retention_days(days)
            logger.info("retention_days updated to %d via sync", days)
        else:
            logger.info("retention_days unchanged (%d)", days)
        return {"ok": True, "retention_days": self._retention_days}

    def _start_retention_loop(self) -> None:
        if self._retention_thread is not None:
            return
        self._retention_stop.clear()
        self._retention_thread = threading.Thread(
            target=self._retention_loop,
            daemon=True,
            name="clientlogs-retention",
        )
        self._retention_thread.start()
        logger.info("retention cleanup thread started (interval=%ds)", _RETENTION_LOOP_INTERVAL_SEC)

    def stop(self) -> None:
        """模块生命周期停止钩子：终止后台清理线程。"""
        self._retention_stop.set()
        self._tail_stop.set()

    def _retention_loop(self) -> None:
        # 启动后先等 60s，避免与 client 初始化高峰挤在一起
        if self._retention_stop.wait(60.0):
            return
        while not self._retention_stop.is_set():
            try:
                self._run_retention_sweep()
            except Exception as exc:
                logger.error("retention sweep crashed: %s", exc, exc_info=True)
            if self._retention_stop.wait(_RETENTION_LOOP_INTERVAL_SEC):
                break

    def _run_retention_sweep(self) -> None:
        """按 retention_days 清理过期备份文件（不碰活跃主文件）。"""
        days = max(1, int(self._retention_days or _DEFAULT_RETENTION_DAYS))
        now = time.time()
        cutoff = now - days * 86400
        mtime_cutoff = cutoff - _MTIME_SLACK_DAYS * 86400

        deleted = 0
        skipped_unparseable = 0
        scanned = 0
        for fp in _enumerate_all_log_files():
            if not _is_backup_log_file(fp) and fp.suffix != ".jsonl":
                # 活跃 .log 主文件不做自动删除（依赖 RotatingFileHandler 自身轮转）
                continue
            scanned += 1
            try:
                last_ts = _read_last_log_ts(fp)
                if last_ts is not None:
                    if last_ts < cutoff:
                        if _delete_if_locked_gracefully(fp):
                            deleted += 1
                else:
                    # 无法解析时间戳：仅在 mtime 也明显老（带 slack）时才兜底删除
                    try:
                        fmtime = fp.stat().st_mtime
                    except Exception:
                        continue
                    if fmtime < mtime_cutoff:
                        if _delete_if_locked_gracefully(fp):
                            deleted += 1
                            logger.warning(
                                "retention: backup %s deleted via mtime fallback — log format "
                                "lacks asctime; please fix",
                                fp.name,
                            )
                    else:
                        skipped_unparseable += 1
            except Exception as exc:
                logger.debug("retention sweep on %s failed: %s", fp, exc)

        if deleted or skipped_unparseable:
            logger.info(
                "retention sweep: retention_days=%d scanned=%d deleted=%d skipped_unparseable=%d",
                days, scanned, deleted, skipped_unparseable,
            )

    # ------------------------------------------------------------------

    def _collect_files(self, categories: List[str]) -> Tuple[List[Tuple[str, str, Path]], List[Path]]:
        """收集要上传的日志文件列表。

        返回 (files, temp_files):
            files:      [(category, filename, path), ...]
            temp_files: 导出期间产生的临时文件（如 netguard audit JSONL），上传完成后应删除
        """
        targets = categories if categories else list(_LOG_COLLECTORS.keys())
        result: List[Tuple[str, str, Path]] = []
        temp_files: List[Path] = []
        for cat in targets:
            fn = _LOG_COLLECTORS.get(cat)
            if fn is None:
                continue
            try:
                items = fn()
            except Exception as e:
                logger.warning("collect %s failed: %s", cat, e)
                continue
            for name, path in items:
                if path.exists() and path.is_file() and path.stat().st_size > 0:
                    result.append((cat, name, path))
                    # 识别临时导出文件（放在 _CLIENT_LOG_DIR 下，前缀 netguard-audit-）
                    if path.name.startswith("netguard-audit-") and path.suffix == ".jsonl":
                        temp_files.append(path)
        return result, temp_files

    def _upload_with_retry(
        self, client: httpx.Client, upload_url: str, token: str, cat: str, fp: Path, content: bytes
    ) -> Optional[str]:
        """上传单个文件，失败时指数退避重试；返回 None 表示成功，否则返回错误字符串。"""
        last_err = ""
        for attempt in range(1, _UPLOAD_RETRIES + 1):
            try:
                resp = client.post(
                    upload_url,
                    data={"token": token, "category": cat, "filename": fp.name},
                    files={"file": (fp.name, content, "application/octet-stream")},
                )
                if resp.status_code == 200:
                    return None
                # 4xx 非 429 不重试（token 失效 / 文件过大 / 授权缺失等，重试无意义）
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    return f"HTTP {resp.status_code}"
                last_err = f"HTTP {resp.status_code}"
            except Exception as e:
                last_err = str(e)

            if attempt < _UPLOAD_RETRIES:
                delay = _UPLOAD_BACKOFF_BASE * (_UPLOAD_BACKOFF_FACTOR ** (attempt - 1))
                delay *= 1.0 + random.uniform(-_UPLOAD_BACKOFF_JITTER, _UPLOAD_BACKOFF_JITTER)
                logger.info("upload %s retry %d/%d in %.1fs (err=%s)", cat, attempt, _UPLOAD_RETRIES, delay, last_err)
                time.sleep(max(0.1, delay))
        return last_err or "retry exhausted"

    def _upload_stream_with_retry(self, client, upload_url, token, cat, name, fp,
                                  size, offset, index, count, total, completed):
        """Stream a fixed snapshot length; retries reopen and reset file progress."""
        last_err = ""
        for attempt in range(_UPLOAD_RETRIES):
            try:
                with fp.open("rb") as source:
                    source.seek(offset)

                    def chunks():
                        remaining = size
                        while remaining:
                            chunk = source.read(min(64 * 1024, remaining))
                            if not chunk:
                                raise IOError("日志在传输过程中被截断，请重新获取")
                            remaining -= len(chunk)
                            yield chunk

                    response = client.post(
                        upload_url + "-stream", content=chunks(),
                        headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
                        params={"token": token, "category": cat, "filename": name,
                                "file_index": index, "file_count": count,
                                "total_bytes": total, "completed_bytes": completed},
                    )
                if response.status_code == 200:
                    return None
                last_err = f"HTTP {response.status_code}"
                if 400 <= response.status_code < 500 and response.status_code != 429:
                    return last_err
            except Exception as exc:
                last_err = str(exc)
            if attempt + 1 < _UPLOAD_RETRIES:
                time.sleep(_UPLOAD_BACKOFF_BASE * (_UPLOAD_BACKOFF_FACTOR ** attempt))
        return last_err

    def _do_upload(self, data: dict) -> dict:
        if self._uploading:
            return {"ok": False, "error": "正在上传中"}

        token = data.get("token", "")
        categories = data.get("categories", [])

        if not token:
            return {"ok": False, "error": "缺少 upload token"}

        origin = str(data.get("__origin__", "") or "").strip()
        http_base = self._get_http_base(origin)
        upload_url = f"{http_base}/api/client-logs/upload"

        timeout = float(data.get("timeout") or self._upload_timeout_sec or 30.0)

        self._uploading = True
        uploaded: List[str] = []
        errors: List[str] = []
        temp_files: List[Path] = []
        try:
            files, temp_files = self._collect_files(categories)
            if not files:
                return {"ok": True, "uploaded": 0, "message": "无可用日志文件"}

            logger.info("Uploading %d log files to %s", len(files), upload_url)

            snapshots = []
            for cat, name, fp in files:
                try:
                    actual_size = fp.stat().st_size
                    size = actual_size if origin == "local" else min(actual_size, _MAX_FILE_BYTES)
                    snapshots.append((cat, name, fp, size, actual_size - size))
                except OSError as exc:
                    errors.append(f"{cat}/{name}: {exc}")
            total = sum(item[3] for item in snapshots)
            completed = 0
            with httpx.Client(timeout=timeout, verify=False) as client:
                for index, (cat, name, fp, size, offset) in enumerate(snapshots, 1):
                    try:
                        if data.get("stream_upload"):
                            err = self._upload_stream_with_retry(
                                client, upload_url, token, cat, name, fp, size, offset,
                                index, len(snapshots), total, completed)
                            if err is None:
                                uploaded.append(f"{cat}/{name}")
                                completed += size
                            else:
                                errors.append(f"{cat}/{name}: {err}")
                            continue
                        file_size = fp.stat().st_size
                        if origin != "local" and file_size > _MAX_FILE_BYTES:
                            # 远程连接：只上传最后 10MB 以节省带宽
                            with open(fp, "rb") as fh:
                                fh.seek(max(0, file_size - _MAX_FILE_BYTES))
                                content = fh.read()
                        else:
                            content = fp.read_bytes()

                        err = self._upload_with_retry(client, upload_url, token, cat, fp, content)
                        if err is None:
                            uploaded.append(f"{cat}/{name}")
                            logger.info("Uploaded %s/%s (%d bytes)", cat, name, len(content))
                        else:
                            errors.append(f"{cat}/{name}: {err}")
                            logger.warning("Upload failed: %s/%s — %s", cat, name, err)
                    except Exception as e:
                        errors.append(f"{cat}/{name}: {e}")
                        logger.warning("Upload error: %s/%s — %s", cat, name, e)
        finally:
            # 清理临时导出文件
            for tf in temp_files:
                try:
                    tf.unlink(missing_ok=True)
                except Exception:
                    pass
            self._uploading = False

        return {
            "ok": True,
            "uploaded": len(uploaded),
            "files": uploaded,
            "errors": errors,
        }

    # ===== 实时 tail =====

    def _resolve_tail_files(self, category: str) -> List[Path]:
        """获取 tail 对应类别的可追踪主文件（只取最新的一个，不含备份）。"""
        fn = _LOG_COLLECTORS.get(category)
        if not fn:
            return []
        try:
            items = fn()
        except Exception:
            return []
        # 取每个 collector 里名字不带 .log.N 后缀的主文件
        primary: List[Path] = []
        for _, p in items:
            if p.name.endswith(".log"):
                primary.append(p)
        return primary

    def _start_tail(self, data: dict) -> dict:
        if self._tailing:
            return {"ok": True, "message": "already tailing"}

        categories = data.get("categories", [])
        interval = max(1.0, min(float(data.get("interval", 2.0)), 10.0))

        targets = categories if categories else list(_LOG_COLLECTORS.keys())
        tail_files: Dict[str, Path] = {}
        for cat in targets:
            for fp in self._resolve_tail_files(cat):
                # 一个类别可能对应多个文件，用 "cat:filename" 做 key 区分
                key = f"{cat}:{fp.name}" if len(self._resolve_tail_files(cat)) > 1 else cat
                tail_files[key] = fp

        if not tail_files:
            return {"ok": False, "error": "无可追踪的日志文件"}

        self._tailing = True
        self._tail_stop.clear()
        self._tail_thread = threading.Thread(
            target=self._tail_loop,
            args=(tail_files, interval),
            daemon=True,
        )
        self._tail_thread.start()
        logger.info("Started tailing %d log files", len(tail_files))
        return {"ok": True, "tailing": list(tail_files.keys())}

    def _stop_tail(self) -> dict:
        if not self._tailing:
            return {"ok": True, "message": "not tailing"}
        self._tail_stop.set()
        self._tailing = False
        logger.info("Stopped tailing")
        return {"ok": True}

    def _tail_loop(self, tail_files: Dict[str, Path], interval: float):
        """后台线程：追踪日志文件新增内容并推送。"""
        offsets: Dict[str, int] = {}
        for cat, fp in tail_files.items():
            try:
                if fp.exists():
                    offsets[cat] = fp.stat().st_size
                else:
                    offsets[cat] = 0
            except Exception:
                offsets[cat] = 0

        while not self._tail_stop.is_set():
            self._tail_stop.wait(interval)
            if self._tail_stop.is_set():
                break

            for cat, fp in tail_files.items():
                try:
                    if not fp.exists():
                        continue
                    current_size = fp.stat().st_size
                    prev_offset = offsets.get(cat, 0)

                    if current_size < prev_offset:
                        prev_offset = 0

                    if current_size <= prev_offset:
                        continue

                    try:
                        with open(fp, "r", encoding="utf-8") as fh:
                            fh.seek(prev_offset)
                            new_content = fh.read(512 * 1024)
                            new_offset = fh.tell()
                    except UnicodeDecodeError:
                        with open(fp, "r", encoding="gbk", errors="replace") as fh:
                            fh.seek(prev_offset)
                            new_content = fh.read(512 * 1024)
                            new_offset = fh.tell()

                    offsets[cat] = new_offset

                    new_lines = new_content.splitlines()
                    if not new_lines:
                        continue

                    if self._event_reporter:
                        try:
                            self._event_reporter({
                                "type": "event",
                                "module": "clientlogs",
                                "action": "tail_lines",
                                "data": {
                                    "category": cat,
                                    "lines": new_lines[-200:],
                                },
                            })
                        except Exception as e:
                            logger.debug("Failed to send tail data: %s", e)
                except Exception as e:
                    logger.debug("Tail error for %s: %s", cat, e)

        self._tailing = False
