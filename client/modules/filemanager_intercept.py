"""文件拦截引擎：规则匹配纯函数 + 磁盘监控（文件管控）。

规则命中即对文件施加「完全禁止」ACL（由 filemanager 模块注入 enforce/release 回调），
学生打开命中文件时得到 Windows「拒绝访问」。设计文档:
docs/superpowers/specs/2026-07-15-file-control-design.md
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("client.filemanager")

# deny_all 永不施加的系统关键路径（与服务端 files.py::_is_fuse_path 保持一致）
_FUSE_PREFIXES = (
    "c:/windows", "c:/program files", "c:/program files (x86)", "c:/programdata",
)

# 托管传输临时文件后缀：在调用任何 stat/resolve 之前直接过滤，防止下载风暴打爆
# ReadDirectoryChangesW 64 KB 缓冲区并触发全盘重扫。
_MANAGED_TEMP_SUFFIXES = (".ccpart", ".part", ".copying", ".tmp")


def _default_filetransfer_temp_dir() -> str:
    """读取 filetransfer.temp_dir（规范化并 casefold），失败时回退默认目录。"""
    try:
        from ..config import load_config
        cfg = load_config()
        raw = str(getattr(getattr(cfg, "filetransfer", None), "temp_dir", "") or "").strip()
        if raw:
            return _norm(os.path.expandvars(raw)).casefold()
    except Exception:
        pass
    prog_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    return _norm(os.path.join(prog_data, "ClassroomControl", "client", "filetransfer")).casefold()


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").rstrip("/")


def is_fuse_path(path: str) -> bool:
    """盘根 / Windows / Program Files / ProgramData —— 恒不允许完全禁止。"""
    p = _norm(path).casefold()
    if len(p) <= 2:          # "c:" 盘根（rstrip 后）或空
        return True
    return any(p == f or p.startswith(f + "/") for f in _FUSE_PREFIXES)


def _expand_exception_path(raw: str) -> str:
    """展开例外目录路径：支持 ~desktop/~home 等便携路径以及 SYSTEM 服务下的 %USERPROFILE%。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        from ..user_paths import expand_portable_path, get_user_profile_dir
        if text.startswith("~"):
            text = expand_portable_path(text)
        if "%userprofile%" in text.lower():
            profile = str(get_user_profile_dir())
            import re
            text = re.sub(r"%userprofile%", lambda _m: profile, text, flags=re.IGNORECASE)
    except Exception:
        pass
    return _norm(os.path.expandvars(text)).casefold()


def match_path(path: str, rules: List[dict], exceptions: List[str]) -> Optional[str]:
    """判定文件路径是否命中拦截规则。

    返回命中描述（"ext:sb3" / "keyword:植物大战"）；例外目录内、保险丝路径、
    未命中返回 None。只按文件名匹配（关键词不匹配目录段）。
    """
    if not rules:
        return None
    p = _norm(path)
    pl = p.casefold()
    for exc in exceptions or []:
        e = _expand_exception_path(exc)
        if e and (pl == e or pl.startswith(e + "/")):
            return None
    if is_fuse_path(p):
        return None
    name = pl.rsplit("/", 1)[-1]
    for rule in rules:
        rule_type = rule.get("rule_type", "")
        pattern = str(rule.get("pattern", "")).strip().casefold()
        if not pattern:
            continue
        if rule_type == "ext":
            pattern = pattern.lstrip(".")
            if pattern and name.endswith("." + pattern):
                return f"ext:{pattern}"
        elif rule_type == "keyword":
            if pattern in name:
                return f"keyword:{pattern}"
    return None


# ========== InterceptEngine：拦截规则快照 + 台账 + 补扫/监控调度 ==========

_SCAN_INTERVAL_SEC = 600          # 周期补扫
# 台账拦截上限：防过宽规则（ext=exe / 单字关键词）在补扫时刷爆 icacls 子进程与
# 常驻删除防护句柄。达上限后停止拦截新文件（旧的仍受保护），仅告警一次。
_MAX_INTERCEPT_LEDGER = 2000
_SCAN_SKIP_DIRS = {
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information",
}


def _default_scan_roots() -> list:
    """补扫范围：C:/Users 各子目录 + 全部非 C 固定盘根。"""
    roots = []
    users = Path("C:/Users")
    if users.is_dir():
        try:
            roots.extend(str(c) for c in users.iterdir() if c.is_dir())
        except Exception:
            pass
    if os.name == "nt":
        import ctypes
        DRIVE_FIXED = 3
        k32 = ctypes.windll.kernel32
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            if k32.GetDriveTypeW(root) == DRIVE_FIXED:
                roots.append(root)
    return roots


def _is_reparse_point(entry) -> bool:
    try:
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)  # REPARSE_POINT
    except Exception:
        return True


# ========== 实时磁盘监控（ReadDirectoryChangesW，每固定盘一线程） ==========

# root -> HANDLE，供 _stop_watchers 侧 CancelIoEx 打断阻塞调用
_WATCH_HANDLES: dict = {}


def _fixed_drive_roots() -> list:
    if os.name != "nt":
        return []
    import ctypes
    DRIVE_FIXED = 3
    k32 = ctypes.windll.kernel32
    return [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ"
            if k32.GetDriveTypeW(f"{letter}:\\") == DRIVE_FIXED]


def _watch_directory_loop(root: str, stop_event, on_path, on_overflow) -> None:
    """ReadDirectoryChangesW 阻塞循环（每盘一线程）。

    - 新建/改名/写入事件 → on_path(绝对路径)
    - 缓冲溢出（returned==0）→ on_overflow()（事件丢失，触发补扫兜底）
    - 停止：stop_event.set() 后由 CancelIoEx 打断阻塞调用
    """
    import ctypes
    from ctypes import wintypes

    FILE_LIST_DIRECTORY = 0x0001
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    NOTIFY_FLAGS = 0x1 | 0x2 | 0x10   # FILE_NAME | DIR_NAME | LAST_WRITE
    INVALID_HANDLE = ctypes.c_void_p(-1).value

    k32 = ctypes.windll.kernel32
    # 显式声明 argtypes/restype：HANDLE 在 64 位下是 8 字节指针，
    # ctypes 默认 restype 是 c_int（4 字节有符号）——不声明的话，
    # CreateFileW 失败时返回的 INVALID_HANDLE_VALUE（64 位下为
    # 0xFFFFFFFFFFFFFFFF）会被截断/符号扩展成 Python 的 -1，
    # 而下面按 wintypes.HANDLE 语义算出的 INVALID_HANDLE 是
    # 0xFFFFFFFFFFFFFFFF（正数）——两者不相等，失败判断会静默失效，
    # 导致后续用一个无效句柄继续调用 ReadDirectoryChangesW。
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k32.ReadDirectoryChangesW.restype = wintypes.BOOL
    k32.ReadDirectoryChangesW.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID, wintypes.LPVOID,
    ]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = k32.CreateFileW(
        root, FILE_LIST_DIRECTORY, FILE_SHARE_ALL, None,
        OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
    if handle == INVALID_HANDLE or handle is None:
        logger.warning("watch %s: CreateFileW failed (%d)", root, k32.GetLastError())
        return

    # 供 stop 侧 CancelIoEx
    _WATCH_HANDLES[root] = handle
    buf = ctypes.create_string_buffer(64 * 1024)
    try:
        while not stop_event.is_set():
            returned = wintypes.DWORD(0)
            ok = k32.ReadDirectoryChangesW(
                handle, buf, len(buf), True, NOTIFY_FLAGS,
                ctypes.byref(returned), None, None)
            if stop_event.is_set():
                break
            if not ok:
                logger.debug("watch %s: RDCW failed (%d)", root, k32.GetLastError())
                break
            if returned.value == 0:
                on_overflow()               # 缓冲溢出，事件丢失
                continue
            offset = 0
            while True:
                next_off, action, name_len = ctypes.cast(
                    ctypes.byref(buf, offset),
                    ctypes.POINTER(wintypes.DWORD * 3)).contents
                name = ctypes.wstring_at(
                    ctypes.addressof(buf) + offset + 12, name_len // 2)
                # action: 1=created 2=deleted 3=modified 4=rename_old 5=rename_new
                if action in (1, 3, 5):
                    try:
                        on_path(os.path.join(root, name))
                    except Exception as exc:
                        logger.debug("watch %s: handler error: %s", root, exc)
                if next_off == 0:
                    break
                offset += next_off
    finally:
        if _WATCH_HANDLES.get(root) == handle:
            _WATCH_HANDLES.pop(root, None)
        k32.CloseHandle(handle)


class InterceptEngine:
    """拦截规则快照 + 已拦截文件台账 + 补扫/监控调度。

    enforce/release 通过回调注入（生产=deny_all 版 _enforce_lock_os / _release_lock_os），
    引擎本身可用假回调离线单测。线程安全：所有 DB 访问短连接，规则快照拷贝后使用。
    """

    def __init__(self, db_path, enforce_fn, release_fn, post_release_fn=None, *,
                 ignored_temp_dir: Optional[str] = None):
        self._db_path = str(db_path)
        self._enforce = enforce_fn
        self._release = release_fn
        self._post_release = post_release_fn or (lambda p: None)
        self._lock = threading.RLock()
        self._config_gen = 0
        self._enabled = True
        self._version = ""
        self._rules: list = []
        self._exceptions: list = []
        self._watchers_enabled = True       # 测试置 False
        self._watch_threads: list = []
        self._watch_stop = threading.Event()
        self._stopped = False
        self._scan_timer: Optional[threading.Timer] = None
        self._scan_roots_fn = _default_scan_roots
        self._cap_warned = False             # 台账上限告警只打一次
        if ignored_temp_dir is not None:
            self._ignored_temp_dir = _norm(os.path.expandvars(ignored_temp_dir)).casefold()
        else:
            self._ignored_temp_dir = _default_filetransfer_temp_dir()
        self._init_tables()

    @property
    def version(self) -> str:
        with self._lock:
            return self._version

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def _should_ignore_path(self, path: str) -> bool:
        """纯字符串快筛：在触碰任何文件系统 syscall 之前剔除传输临时文件、
        filetransfer.temp_dir 以及系统保险丝目录。"""
        if not path:
            return True
        pl = _norm(path).casefold()
        if not pl:
            return True
        name = pl.rsplit("/", 1)[-1]
        if name.endswith(_MANAGED_TEMP_SUFFIXES):
            return True
        if is_fuse_path(pl):
            return True
        tdir = getattr(self, "_ignored_temp_dir", "")
        if tdir and (pl == tdir or pl.startswith(tdir + "/")):
            return True
        return False

    # ---------- 持久化 ----------

    def _init_tables(self) -> None:
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS intercept_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rule_type TEXT NOT NULL, pattern TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS intercept_exceptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, dir_path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS intercepted_files (
                    path TEXT PRIMARY KEY,
                    matched_rule TEXT NOT NULL DEFAULT '',
                    intercepted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS intercept_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.commit()

    def load_from_db(self) -> None:
        """启动恢复：加载上次快照；启用且有规则则重强制台账并启动监控，停用则释放残留台账。"""
        with closing(sqlite3.connect(self._db_path)) as conn:
            rules = [{"rule_type": r[0], "pattern": r[1]} for r in
                     conn.execute("SELECT rule_type, pattern FROM intercept_rules")]
            excs = [r[0] for r in
                    conn.execute("SELECT dir_path FROM intercept_exceptions")]
            meta = {
                r[0]: r[1]
                for r in conn.execute("SELECT k, v FROM intercept_meta")
            }
        enabled = meta.get("enabled", "1") != "0"
        version = str(meta.get("version", "") or "")
        with self._lock:
            self._enabled = enabled
            self._version = version
            self._rules, self._exceptions = (rules if enabled else []), excs
            self._config_gen += 1
        if enabled and rules:
            self.reenforce_all()
            self._start_background()
        else:
            self._reconcile_ledger()

    # ---------- 配置替换 ----------

    def apply_config(
        self,
        rules: list,
        exceptions: list,
        *,
        enabled: bool = True,
        version: str = "",
    ) -> dict:
        enabled_b = bool(enabled)
        ver_s = str(version or "").strip()
        clean_rules = [
            {"rule_type": str(r.get("rule_type", "")),
             "pattern": str(r.get("pattern", ""))}
            for r in (rules or [])
            if r.get("rule_type") in ("ext", "keyword") and str(r.get("pattern", "")).strip()
        ]
        active_rules = clean_rules if enabled_b else []
        exceptions = [str(e) for e in (exceptions or []) if str(e).strip()]

        with self._lock:
            self._config_gen += 1
            gen = self._config_gen
            self._enabled = enabled_b
            if ver_s:
                self._version = ver_s
            self._rules, self._exceptions = active_rules, exceptions

        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.execute("DELETE FROM intercept_rules")
            conn.executemany(
                "INSERT INTO intercept_rules (rule_type, pattern) VALUES (?, ?)",
                [(r["rule_type"], r["pattern"]) for r in active_rules])
            conn.execute("DELETE FROM intercept_exceptions")
            conn.executemany(
                "INSERT INTO intercept_exceptions (dir_path) VALUES (?)",
                [(e,) for e in exceptions])
            conn.execute(
                "INSERT INTO intercept_meta (k, v) VALUES ('enabled', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                ("1" if enabled_b else "0",))
            if ver_s:
                conn.execute(
                    "INSERT INTO intercept_meta (k, v) VALUES ('version', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (ver_s,))
            conn.commit()

        # 先停掉不再需要的监控，再立即对台账做差集释放（移除/修改/停用规则立即恢复权限，无需重启）
        if not active_rules:
            self._stop_background()
        released = self._reconcile_ledger()
        self._cap_warned = False             # 规则变更后重新计量，允许再次告警

        hits = 0
        if active_rules:
            if self._watchers_enabled:
                # 生产环境异步后台补扫，避免阻塞 WS 接收循环；新配置到来时按 gen 立即取消旧补扫
                self._start_background()
                t = threading.Thread(
                    target=self._scan_once_for_gen,
                    args=(gen,),
                    daemon=True,
                    name=f"fm-intercept-scan-{gen}",
                )
                t.start()
            else:
                hits = self._scan_once_for_gen(gen)

        logger.info("intercept apply_config: enabled=%s ver=%s rules=%d exc=%d released=%d hits=%d",
                    enabled_b, ver_s, len(active_rules), len(exceptions), released, hits)
        return {"ok": True, "enabled": enabled_b, "rule_count": len(active_rules),
                "released": released, "hits": hits}

    def _reconcile_ledger(self) -> int:
        """台账差集：不再命中的已拦截文件恢复权限；释放失败且文件仍在时保留记录以便下次重试。"""
        rules, excs, _gen = self._snapshot_with_gen()
        with closing(sqlite3.connect(self._db_path)) as conn:
            rows = conn.execute("SELECT path FROM intercepted_files").fetchall()
        released = 0
        for (path,) in rows:
            if match_path(path, rules, excs) is None:
                ok = False
                try:
                    ok = bool(self._release(path))
                except Exception as exc:
                    logger.warning("intercept release failed for %s: %s", path, exc)
                if ok or not os.path.exists(path):
                    if ok:
                        released += 1
                    try:
                        self._post_release(path)
                    except Exception as exc:
                        logger.debug("intercept post_release error %s: %s", path, exc)
                    with closing(sqlite3.connect(self._db_path)) as conn:
                        conn.execute("DELETE FROM intercepted_files WHERE path=?", (path,))
                        conn.commit()
                else:
                    logger.warning("intercept release incomplete for %s; will retry on next reconcile", path)
        return released

    def _snapshot(self):
        with self._lock:
            return list(self._rules), list(self._exceptions)

    def _snapshot_with_gen(self):
        with self._lock:
            return list(self._rules), list(self._exceptions), self._config_gen

    # ---------- 命中处理 ----------

    def handle_path_event(self, path: str) -> None:
        """监控事件入口：先快筛临时/保险丝路径，再按文件/目录分派。"""
        if self._should_ignore_path(path):
            return
        try:
            if os.path.isdir(path):
                rules, excs, gen = self._snapshot_with_gen()
                if rules:
                    self._scan_tree(path, rules, excs, gen=gen)
                return
            self._try_intercept(path)
        except Exception as exc:
            logger.debug("intercept event error %s: %s", path, exc)

    def _try_intercept(self, path: str, *, expected_gen: Optional[int] = None) -> bool:
        if self._should_ignore_path(path):
            return False
        rules, excs, gen = self._snapshot_with_gen()
        if expected_gen is not None and gen != expected_gen:
            return False
        if not rules or not os.path.isfile(path):
            return False
        try:
            path = str(Path(path).resolve())
        except Exception:
            pass
        matched = match_path(path, rules, excs)
        if not matched:
            return False
        with closing(sqlite3.connect(self._db_path)) as conn:
            known = conn.execute(
                "SELECT 1 FROM intercepted_files WHERE path=?", (path,)).fetchone()
            if known:
                return False
            n_ledger = conn.execute(
                "SELECT COUNT(*) FROM intercepted_files").fetchone()[0]
        if n_ledger >= _MAX_INTERCEPT_LEDGER:
            if not self._cap_warned:
                logger.warning(
                    "拦截台账达上限 %d，暂停拦截新文件（规则可能过宽：ext=exe / 短关键词）",
                    _MAX_INTERCEPT_LEDGER)
                self._cap_warned = True
            return False
        if not self._enforce(path):
            return False
        # 并发防竞态：慢速 icacls 执行期间若配置已被替换/移除/停用，立即回滚释放，绝不残留孤儿句柄或锁
        with self._lock:
            cur_gen = self._config_gen
            still_valid = (
                cur_gen == gen
                and self._enabled
                and match_path(path, self._rules, self._exceptions) is not None
            )
        if not still_valid:
            try:
                self._release(path)
                self._post_release(path)
            except Exception:
                pass
            return False
        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO intercepted_files (path, matched_rule, intercepted_at)"
                " VALUES (?, ?, ?)",
                (path, matched, datetime.now().isoformat()))
            conn.commit()
        logger.info("intercepted %s (%s)", path, matched)
        return True

    # ---------- 补扫 ----------

    def scan_once(self) -> int:
        _, _, gen = self._snapshot_with_gen()
        return self._scan_once_for_gen(gen)

    def _scan_once_for_gen(self, expected_gen: int) -> int:
        rules, excs, gen = self._snapshot_with_gen()
        if gen != expected_gen or not rules or self._stopped:
            return 0
        hits = 0
        for root in self._scan_roots_fn():
            if self._stopped or self._config_gen != expected_gen:
                break
            hits += self._scan_tree(root, rules, excs, gen=expected_gen)
        return hits

    def _scan_tree(self, root: str, rules: list, excs: list, *, gen: Optional[int] = None) -> int:
        hits = 0
        stack = [root]
        exc_norm = [_expand_exception_path(e)
                    for e in (excs or []) if str(e).strip()]
        exc_norm = [e for e in exc_norm if e]
        while stack:
            if self._stopped or (gen is not None and self._config_gen != gen):
                break
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        if self._stopped or (gen is not None and self._config_gen != gen):
                            return hits
                        name_cf = entry.name.casefold()
                        if entry.is_dir(follow_symlinks=False):
                            if name_cf in _SCAN_SKIP_DIRS or _is_reparse_point(entry):
                                continue
                            # 例外目录及托管传输临时目录子树整体跳过，避免遍历大白名单/临时目录
                            dp = _norm(entry.path).casefold()
                            tdir = getattr(self, "_ignored_temp_dir", "")
                            if tdir and (dp == tdir or dp.startswith(tdir + "/")):
                                continue
                            if any(dp == e or dp.startswith(e + "/") for e in exc_norm):
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if self._should_ignore_path(entry.path):
                                continue
                            if match_path(entry.path, rules, excs):
                                if self._try_intercept(entry.path, expected_gen=gen):
                                    hits += 1
            except (PermissionError, FileNotFoundError, OSError):
                continue
        return hits

    # ---------- 看门狗 ----------

    def reenforce_all(self) -> None:
        # 先补释放上次因瞬时失败而滞留在台账中的不再命中项
        self._reconcile_ledger()
        rules, excs, gen = self._snapshot_with_gen()
        if not rules:
            return
        with closing(sqlite3.connect(self._db_path)) as conn:
            rows = conn.execute("SELECT path FROM intercepted_files").fetchall()
        for (path,) in rows:
            if self._stopped or self._config_gen != gen:
                break
            if match_path(path, rules, excs) is None:
                continue
            try:
                if os.path.exists(path):
                    self._enforce(path)
                    # 执行 icacls 期间若配置发生变更且该路径不再命中，立即释放避免孤儿锁
                    with self._lock:
                        still_match = (
                            self._config_gen == gen
                            and self._enabled
                            and match_path(path, self._rules, self._exceptions) is not None
                        )
                    if not still_match:
                        self._release(path)
                        self._post_release(path)
            except Exception:
                pass

    def counts(self) -> tuple:
        with closing(sqlite3.connect(self._db_path)) as conn:
            n_rules = conn.execute("SELECT COUNT(*) FROM intercept_rules").fetchone()[0]
            n_files = conn.execute("SELECT COUNT(*) FROM intercepted_files").fetchone()[0]
        return (n_rules, n_files)

    # ---------- 后台线程（补扫定时器 + 盘监控，Task 9 填充监控） ----------

    def _start_background(self) -> None:
        if not self._watchers_enabled:
            return
        self._start_scan_timer()
        self._start_watchers()          # Task 9 实现；当前为空

    def _stop_background(self) -> None:
        if self._scan_timer:
            self._scan_timer.cancel()
            self._scan_timer = None
        self._stop_watchers()           # Task 9 实现；当前为空

    def _start_scan_timer(self) -> None:
        if self._scan_timer:
            return

        def _tick():
            try:
                self.scan_once()
            except Exception as exc:
                logger.debug("intercept periodic scan error: %s", exc)
            finally:
                self._scan_timer = None
                rules, _ = self._snapshot()
                if rules and not self._watch_stop.is_set():
                    self._start_scan_timer()

        self._scan_timer = threading.Timer(_SCAN_INTERVAL_SEC, _tick)
        self._scan_timer.daemon = True
        self._scan_timer.start()

    def _start_watchers(self) -> None:
        if os.name != "nt" or self._watch_threads:
            return
        self._watch_stop.clear()
        for root in _fixed_drive_roots():
            t = threading.Thread(
                target=_watch_directory_loop,
                args=(root, self._watch_stop, self.handle_path_event,
                      self._on_watch_overflow),
                daemon=True, name=f"fm-intercept-watch-{root[0]}")
            t.start()
            self._watch_threads.append(t)
        logger.info("intercept watchers started: %d drives", len(self._watch_threads))

    def _on_watch_overflow(self) -> None:
        try:
            self.scan_once()
        except Exception as exc:
            logger.debug("overflow rescan error: %s", exc)

    def _stop_watchers(self) -> None:
        threads = list(self._watch_threads)
        if not threads:
            return
        self._watch_stop.set()
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
            k32.CancelIoEx.restype = wintypes.BOOL
            for handle in list(_WATCH_HANDLES.values()):
                try:
                    k32.CancelIoEx(handle, None)
                except Exception:
                    pass
        for t in threads:
            try:
                t.join(timeout=2.0)
            except Exception:
                pass
        self._watch_threads = []

    def stop(self) -> None:
        self._stopped = True
        self._watch_stop.set()
        self._stop_background()
