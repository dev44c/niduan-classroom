"""文件管理模块 - 客户端适配器

支持远程目录浏览、文件删除、文件锁定等功能。
锁定功能通过 NTFS ACL + 只读属性在操作系统层面强制生效。
"""
import logging
import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
from typing import Dict, Any, List, Optional, Tuple

from .base import BaseClientModule
from ..user_paths import expand_portable_path, get_user_profile_dir, to_portable_path

logger = logging.getLogger("client.filemanager")

# 本地锁定数据库路径
_LOCK_DB_DIR = Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "ClassroomControl" / "client"
_LOCK_DB_PATH = _LOCK_DB_DIR / "file_locks.sqlite"

# 小于此值的文件，提交上传前先快照到临时目录（稳定副本），避免上传中途被改导致 sha256 不一致。
_SNAPSHOT_MAX_BYTES = 50 * 1024 * 1024


def open_shared_read(path):
    """以最大共享模式打开文件用于只读读取（"只读上传"）。

    Windows 默认 open() 在文件被 Word/WPS 等独占时会失败。这里用 CreateFileW 显式带上
    FILE_SHARE_READ|WRITE|DELETE，使被占用的文件仍可读取。读取失败抛 PermissionError。
    非 Windows 退回普通 open。
    """
    if os.name != "nt":
        return open(path, "rb")

    import ctypes
    from ctypes import wintypes
    import msvcrt

    GENERIC_READ = 0x80000000
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # READ | WRITE | DELETE
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p

    handle = kernel32.CreateFileW(
        str(path), GENERIC_READ, FILE_SHARE_ALL, None,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise PermissionError(f"无法以共享方式打开文件 (winerror={err}): {path}")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except Exception:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        raise
    # fd 接管了句柄，os.fdopen 关闭 fd 时会一并关闭句柄
    return os.fdopen(fd, "rb")


def snapshot_to_temp(path) -> Tuple[Path, Path]:
    """用共享只读把文件拷贝到独立临时目录，返回 (临时文件路径, 临时目录)。

    调用方负责在用完后 shutil.rmtree(临时目录)。
    """
    p = Path(path)
    temp_dir = Path(tempfile.mkdtemp(prefix="submit_"))
    dest = temp_dir / p.name
    try:
        with open_shared_read(p) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, length=4 * 1024 * 1024)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return dest, temp_dir


def _init_lock_db():
    """初始化锁定数据库。"""
    _LOCK_DB_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS locked_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                reason TEXT NOT NULL DEFAULT '',
                locked_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_locked_path ON locked_files(path)")
        # v2: 锁强度列（readonly=只读保护 / deny_all=完全禁止）
        try:
            conn.execute(
                "ALTER TABLE locked_files ADD COLUMN level TEXT NOT NULL DEFAULT 'readonly'")
        except sqlite3.OperationalError:
            pass  # 列已存在
        conn.commit()


# ========== OS 级锁定实施 ==========

def _run_icacls(args: List[str], timeout: float = 10.0) -> bool:
    """执行 icacls 命令，静默失败。"""
    try:
        result = subprocess.run(
            ["icacls"] + args,
            capture_output=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if result.returncode != 0:
            err_txt = (result.stderr or result.stdout or b"").decode("gbk", errors="replace").strip()
            logger.warning("icacls rc=%d args=%s msg=%s", result.returncode, args[:3], err_txt[:200])
            return False
        return True
    except Exception as exc:
        logger.warning("icacls failed: %s %s", args[:3], exc)
        return False


def _set_readonly_attr(path: Path, readonly: bool) -> None:
    """设置/清除只读属性。"""
    try:
        if os.name == "nt":
            import ctypes
            FILE_ATTRIBUTE_READONLY = 0x1
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
            if attrs == -1:
                return
            if readonly:
                new_attrs = attrs | FILE_ATTRIBUTE_READONLY
            else:
                new_attrs = attrs & ~FILE_ATTRIBUTE_READONLY
            if new_attrs != attrs:
                ctypes.windll.kernel32.SetFileAttributesW(str(path), new_attrs)
        else:
            current = path.stat().st_mode
            if readonly:
                path.chmod(current & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            else:
                path.chmod(current | stat.S_IWUSR)
    except Exception as exc:
        logger.debug("set readonly attr failed: %s %s", path, exc)


# ========== 删除防护句柄 ==========
#
# 仅靠文件级 icacls deny 无法阻止删除：Windows 允许持有父目录 FILE_DELETE_CHILD
# 权限的用户删除子文件，即便子文件对其 deny 全部权限（学生自己的桌面/下载目录天然
# 授予其 DELETE_CHILD）。可靠的定点做法是对文件常驻一个「共享=仅读」的句柄——只要
# 句柄存活，任何删除/改名/写入都因共享冲突失败（SHARING_VIOLATION），与父目录权限无关。
_DELETE_GUARD_HANDLES: Dict[str, int] = {}
_DELETE_GUARD_LOCK = threading.Lock()


def _guard_key(path_str: str) -> str:
    return os.path.normcase(os.path.abspath(str(path_str)))


def _open_delete_guard(path_str: str) -> bool:
    """常驻只读共享句柄，令文件无法被删除/改名（即便经父目录 DELETE_CHILD）。按路径幂等。"""
    if os.name != "nt":
        return False
    key = _guard_key(path_str)
    with _DELETE_GUARD_LOCK:
        if key in _DELETE_GUARD_HANDLES:
            return True
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return False
    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001                 # 只共享读——不共享删除/写入
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000      # 允许对目录取句柄
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    p = Path(path_str)
    flags = FILE_FLAG_BACKUP_SEMANTICS if p.is_dir() else 0
    handle = k32.CreateFileW(
        str(p), GENERIC_READ, FILE_SHARE_READ, None, OPEN_EXISTING, flags, None)
    if handle == INVALID_HANDLE or handle is None:
        logger.debug("delete guard open failed %s (err=%d)", path_str, k32.GetLastError())
        return False
    with _DELETE_GUARD_LOCK:
        if key in _DELETE_GUARD_HANDLES:         # 竞态：别的线程已开
            k32.CloseHandle(handle)
            return True
        _DELETE_GUARD_HANDLES[key] = handle
    return True


def _close_delete_guard(path_str: str) -> None:
    """释放删除防护句柄（若有）。释放锁定/解除拦截前必须先关，否则文件被自己占用无法操作。"""
    if os.name != "nt":
        return
    key = _guard_key(path_str)
    with _DELETE_GUARD_LOCK:
        handle = _DELETE_GUARD_HANDLES.pop(key, None)
    if handle is not None:
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle(handle)
        except Exception:
            pass


def _close_all_delete_guards() -> None:
    """进程退出时释放全部常驻删除防护句柄。"""
    if os.name != "nt":
        return
    with _DELETE_GUARD_LOCK:
        handles = list(_DELETE_GUARD_HANDLES.values())
        _DELETE_GUARD_HANDLES.clear()
    if not handles:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        for h in handles:
            try:
                k32.CloseHandle(h)
            except Exception:
                pass
    except Exception:
        pass


def _enforce_lock_os(path_str: str, level: str = "readonly") -> bool:
    """在操作系统层面强制锁定文件/目录。

    - readonly: 只读属性 + icacls 拒绝 Users 写入/删除（可看不可改）
    - deny_all: icacls 拒绝 Users 完全控制 + 常驻删除防护句柄（打不开、删不掉、改不了名）
    """
    from .filemanager_intercept import is_fuse_path

    p = Path(path_str)
    if not p.exists():
        return False
    if level == "deny_all" and is_fuse_path(path_str):
        logger.warning("refuse deny_all on system path: %s", path_str)
        return False

    ok = True

    if level != "deny_all":
        # 1. 只读属性（deny_all 由 ACL 全拒，无需属性）
        if p.is_file():
            _set_readonly_attr(p, True)
        elif p.is_dir():
            _set_readonly_attr(p, True)
            try:
                for child in p.iterdir():
                    if child.is_file():
                        _set_readonly_attr(child, True)
            except Exception:
                pass

    # 2. icacls deny（目录附带 (OI)(CI) 继承标志，确保新建子文件同步受控）
    if os.name == "nt":
        is_dir = p.is_dir()
        if level == "deny_all":
            mask = "Users:(OI)(CI)(F)" if is_dir else "Users:(F)"
        else:
            mask = "Users:(OI)(CI)(W,D,DC)" if is_dir else "Users:(W,D,DC)"
        args = [str(p), "/deny", mask]
        if is_dir:
            args.append("/T")
        args.append("/C")
        args.append("/Q")
        if not _run_icacls(args):
            ok = False

    # 3. deny_all：仅在 icacls 成功时才常驻删除防护句柄，避免失败后泄漏未入台账的句柄
    if ok and level == "deny_all" and os.name == "nt":
        _open_delete_guard(path_str)

    return ok


def _release_lock_os(path_str: str) -> bool:
    """移除操作系统层面的锁定保护。
    - 释放删除防护句柄（必须最先，否则文件被自己占用）
    - 清除只读属性
    - 移除 icacls 对 Users 组的 deny 规则
    """
    # 0. 先关删除防护句柄（deny_all 常驻），否则后续操作/文件占用不释放
    _close_delete_guard(path_str)

    p = Path(path_str)
    if not p.exists():
        return True  # 文件不在了，视为成功

    ok = True

    # 1. 移除 icacls deny 规则（必须先于属性修改，否则可能权限不足）
    if os.name == "nt":
        args = [str(p), "/remove:d", "Users"]
        if p.is_dir():
            args.append("/T")
        args.append("/C")
        args.append("/Q")
        if not _run_icacls(args):
            ok = False

    # 2. 清除只读属性
    if p.is_file():
        _set_readonly_attr(p, False)
    elif p.is_dir():
        _set_readonly_attr(p, False)
        try:
            for child in p.iterdir():
                if child.is_file():
                    _set_readonly_attr(child, False)
        except Exception:
            pass

    return ok


class FileManagerClientModule(BaseClientModule):
    """文件管理客户端模块"""

    module_name = "filemanager"

    # 系统目录黑名单（始终禁止访问）
    _SYSTEM_BLOCKED_PATHS = [
        "C:/Windows",
        "C:/Program Files",
        "C:/Program Files (x86)",
        "C:/ProgramData",
        "C:/$Recycle.Bin",
        "C:/System Volume Information",
    ]

    def __init__(self, config: Optional[dict] = None):
        _init_lock_db()
        self._config = config or {}
        self._connector = None  # 用于发送事件到服务器
        self._intercept = None  # 拦截引擎；先置空，_init_intercept_engine 构造成功后覆盖
        self._local_http_base: str = ""
        # 额外配置的禁止路径
        self._blocked_paths: List[str] = self._config.get("blocked_paths", [])
        # 访问模式：full（全盘带禁止）或 restricted（白名单）
        self._access_mode: str = self._config.get("access_mode", "full")
        # 白名单模式下的允许目录
        self._allowed_roots: List[str] = self._config.get("allowed_roots", [])
        # 每页最大条目数
        self._max_entries_per_page: int = self._config.get("max_entries_per_page", 100)
        # 锁定看门狗与同步锁
        self._locks_lock = threading.RLock()
        self._locks_gen = 0
        self._watchdog_thread: Optional[threading.Thread] = None
        self._watchdog_stop = threading.Event()
        # 启动时立即强制执行数据库中已有的锁定
        self._enforce_all_existing_locks()
        self._start_watchdog()
        self._init_intercept_engine()

    def _init_intercept_engine(self) -> None:
        """拦截引擎：规则命中 → deny_all；释放后若仍有精确锁则按锁强度回补。"""
        from .filemanager_intercept import InterceptEngine

        def _post_release(path: str) -> None:
            try:
                norm_target = os.path.normcase(os.path.abspath(str(path)))
                with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
                    rows = conn.execute("SELECT path, level FROM locked_files").fetchall()
                for locked_path, lvl in rows:
                    if os.path.normcase(os.path.abspath(str(locked_path))) == norm_target:
                        _enforce_lock_os(path, level=lvl or "readonly")
                        break
            except Exception as exc:
                logger.debug("post_release relock failed %s: %s", path, exc)

        try:
            self._intercept = InterceptEngine(
                _LOCK_DB_PATH,
                enforce_fn=lambda p: _enforce_lock_os(p, level="deny_all"),
                release_fn=_release_lock_os,
                post_release_fn=_post_release,
            )
            self._intercept.load_from_db()
        except Exception as exc:
            self._intercept = None
            logger.warning("intercept engine boot restore failed: %s", exc)

    def set_connector(self, connector) -> None:
        """设置 connector 引用，用于提交文件时发送事件。"""
        self._connector = connector

    def set_local_http_base(self, ws_url: str) -> None:
        from urllib.parse import urlparse
        if not ws_url:
            self._local_http_base = ""
            return
        p = urlparse(str(ws_url).strip())
        scheme = "https" if (p.scheme or "").lower() == "wss" else "http"
        self._local_http_base = f"{scheme}://{p.netloc}"

    def _get_http_base(self, origin: str = "") -> str:
        if origin == "local" and self._local_http_base:
            return self._local_http_base
        if self._connector:
            server_url = self._connector.config.server.url
            if server_url.startswith("ws://"):
                server_url = "http://" + server_url[5:]
            elif server_url.startswith("wss://"):
                server_url = "https://" + server_url[6:]
            from urllib.parse import urlparse
            parsed = urlparse(server_url)
            return f"{parsed.scheme}://{parsed.netloc}"
        return ""

    def handle_command(self, action: str, data: dict) -> dict:
        """处理来自服务器的命令"""
        try:
            if action == "browse_directory":
                return self._browse_directory(data)
            elif action == "get_file_info":
                return self._get_file_info(data)
            elif action == "probe_paths":
                return self._probe_paths(data)
            elif action == "delete_files":
                return self._delete_files(data)
            elif action == "rename_file":
                return self._rename_file(data)
            elif action == "batch_rename_files":
                return self._batch_rename_files(data)
            elif action == "create_folder":
                return self._create_folder(data)
            elif action == "download_file":
                return self._download_remote_file(data)
            elif action == "pull_file":
                return self._pull_file(data)
            elif action == "upload_file":
                return self._upload_remote_file(data)
            elif action == "write_file":
                return self._write_file(data)
            elif action == "sync_locks":
                return self._sync_locks(data)
            elif action == "sync_intercept_rules":
                if not self._intercept:
                    return {"ok": False, "error": "intercept engine unavailable"}
                return self._intercept.apply_config(
                    data.get("rules", []),
                    data.get("exceptions", []),
                    enabled=bool(data.get("enabled", True)),
                    version=str(data.get("version", "") or ""),
                )
            elif action == "get_locked_files":
                return self._get_locked_files()
            elif action == "get_drives":
                return self._get_drives()
            elif action == "open_submission_popup":
                return self._open_submission_popup(data)
            elif action == "submission_approved":
                return self._handle_submission_approved(data)
            elif action == "submission_rejected":
                return self._handle_submission_rejected(data)
            elif action == "close_submission_popup":
                return self._handle_close_submission_popup(data)
            else:
                return {"ok": False, "error": f"Unknown action: {action}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def handle_sync(self, action: str, data: dict) -> dict:
        """处理配置同步"""
        try:
            if action == "push_locks":
                return self._sync_locks(data)
            elif action == "sync_intercept_rules":
                if not self._intercept:
                    return {"ok": False, "error": "intercept engine unavailable"}
                return self._intercept.apply_config(
                    data.get("rules", []),
                    data.get("exceptions", []),
                    enabled=bool(data.get("enabled", True)),
                    version=str(data.get("version", "") or ""),
                )
            elif action == "pull_locks":
                locks = self._get_all_locks()
                return {"ok": True, "locks": locks}
            else:
                return {"ok": False, "error": f"Unknown sync action: {action}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_applied_version(self) -> str:
        """返回本地已应用的文件管控版本号（供心跳漂移检测自愈拉取）。"""
        if self._intercept is not None:
            return str(getattr(self._intercept, "version", "") or "")
        return ""

    def stop(self) -> None:
        """退出清理：停止看门狗与实时盘监控并释放常驻删除防护句柄。"""
        self._watchdog_stop.set()
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            try:
                self._watchdog_thread.join(timeout=2.0)
            except Exception:
                pass
        if self._intercept is not None:
            try:
                self._intercept.stop()
            except Exception:
                pass
        _close_all_delete_guards()

    def get_status(self) -> dict:
        """获取当前状态"""
        intercept_rules, intercepted = (0, 0)
        if self._intercept:
            try:
                intercept_rules, intercepted = self._intercept.counts()
            except Exception:
                pass
        return {
            "access_mode": self._access_mode,
            "locked_count": self._count_locks(),
            "intercept_rule_count": intercept_rules,
            "intercepted_count": intercepted,
        }

    def get_config(self) -> dict:
        """获取当前配置"""
        return {
            "access_mode": self._access_mode,
            "blocked_paths": self._blocked_paths,
            "allowed_roots": self._allowed_roots,
            "max_entries_per_page": self._max_entries_per_page,
        }

    # ========== 目录浏览 ==========

    _QUICK_LINKS = {
        "desktop": "Desktop",
        "documents": "Documents",
        "downloads": "Downloads",
        "music": "Music",
        "pictures": "Pictures",
        "videos": "Videos",
    }

    def _resolve_target_path(self, path_str: str) -> Path:
        """展开可移植逻辑路径（~desktop/... 等）并规范化为绝对 Path。"""
        expanded = expand_portable_path(path_str)
        return Path(expanded).resolve()

    def _is_protected_root(self, target: Path, *, protect_special: bool = False) -> bool:
        """判断路径是否为盘符根目录、用户主目录根或（可选）顶层常用用户目录本身。"""
        if target.parent == target:
            return True
        try:
            profile = get_user_profile_dir().resolve()
        except Exception:
            return False
        t_cf = str(target).casefold()
        if t_cf == str(profile).casefold():
            return True
        if protect_special:
            for sub in self._QUICK_LINKS.values():
                if t_cf == str((profile / sub).resolve()).casefold():
                    return True
        return False

    def _browse_directory(self, data: dict) -> dict:
        """浏览目录内容。"""
        path_str = data.get("path", "")
        page = max(1, int(data.get("page", 1)))
        page_size = min(self._max_entries_per_page, int(data.get("page_size", 50)))

        # 处理特殊路径
        if not path_str or path_str in ("", "/", "\\"):
            # 返回驱动器列表
            return self._get_drives()

        # 规范化并验证路径（支持 ~desktop / ~desktop/sub / ~home/... 可移植路径）
        try:
            target = self._resolve_target_path(path_str)
        except Exception as e:
            return {"ok": False, "error": f"Invalid path: {e}"}

        # 安全检查
        check_result = self._check_path_access(target)
        if not check_result["ok"]:
            return check_result

        if not target.exists():
            return {"ok": False, "error": "Path does not exist"}

        if not target.is_dir():
            return {"ok": False, "error": "Path is not a directory"}

        # 列出目录内容
        try:
            # 一次性加载全部锁定路径，避免目录下每个文件各查一次 SQLite
            locked_set = self._get_all_locked_paths_set()
            is_windows = os.name == "nt"
            FILE_ATTRIBUTE_READONLY = 0x1
            FILE_ATTRIBUTE_HIDDEN = 0x2

            all_items = []
            with os.scandir(target) as it:
                for entry in it:
                    try:
                        # scandir 的 DirEntry 在 Windows 上已缓存 stat,is_dir/stat 近乎零成本
                        is_dir = entry.is_dir(follow_symlinks=False)
                        st = entry.stat(follow_symlinks=False)
                        if is_windows:
                            attrs = getattr(st, "st_file_attributes", 0) or 0
                            is_hidden = bool(attrs & FILE_ATTRIBUTE_HIDDEN)
                            is_readonly = bool(attrs & FILE_ATTRIBUTE_READONLY)
                        else:
                            is_hidden = entry.name.startswith(".")
                            is_readonly = not os.access(entry.path, os.W_OK)
                        all_items.append({
                            "name": entry.name,
                            "path": entry.path,
                            "is_dir": is_dir,
                            "size": 0 if is_dir else st.st_size,
                            "modified_at": datetime.fromtimestamp(
                                st.st_mtime, tz=timezone.utc
                            ).isoformat(),
                            "is_locked": entry.path.casefold() in locked_set,
                            "is_hidden": is_hidden,
                            "is_readonly": is_readonly,
                        })
                    except (PermissionError, OSError):
                        # 跳过无权访问的项
                        continue

            # 排序：目录在前，然后按名称排序
            all_items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))

            # 分页
            total = len(all_items)
            start = (page - 1) * page_size
            end = start + page_size
            entries = all_items[start:end]

            return {
                "ok": True,
                "path": str(target),
                "parent": str(target.parent) if target.parent != target else None,
                "user_profile": str(get_user_profile_dir()),
                "portable_path": to_portable_path(target),
                "entries": entries,
                "total": total,
                "page": page,
                "page_size": page_size,
                "has_more": end < total,
            }
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _get_drives(self) -> dict:
        """获取可用驱动器列表。"""
        import string

        drives = []
        for letter in string.ascii_uppercase:
            drive = f"{letter}:/"
            if os.path.exists(drive):
                try:
                    # 尝试获取磁盘信息
                    usage = None
                    try:
                        import shutil
                        total, used, free = shutil.disk_usage(drive)
                        usage = {"total": total, "used": used, "free": free}
                    except Exception:
                        pass

                    drives.append({
                        "name": f"{letter}:",
                        "path": drive,
                        "is_dir": True,
                        "size": 0,
                        "modified_at": "",
                        "is_locked": False,
                        "is_hidden": False,
                        "is_readonly": False,
                        "usage": usage,
                    })
                except Exception:
                    continue
        return {
            "ok": True,
            "path": "",
            "parent": None,
            "entries": drives,
            "total": len(drives),
            "page": 1,
            "page_size": len(drives),
            "has_more": False,
        }

    def _get_file_info(self, data: dict) -> dict:
        """获取单个文件/目录的详细信息。"""
        path_str = data.get("path", "")
        if not path_str:
            return {"ok": False, "error": "Path is required"}

        try:
            target = Path(path_str).resolve()
        except Exception as e:
            return {"ok": False, "error": f"Invalid path: {e}"}

        check_result = self._check_path_access(target)
        if not check_result["ok"]:
            return check_result

        if not target.exists():
            return {"ok": False, "error": "Path does not exist"}

        try:
            item_stat = target.stat()
            is_dir = target.is_dir()
            return {
                "ok": True,
                "info": {
                    "name": target.name,
                    "path": str(target),
                    "is_dir": is_dir,
                    "size": 0 if is_dir else item_stat.st_size,
                    "created_at": datetime.fromtimestamp(
                        item_stat.st_ctime, tz=timezone.utc
                    ).isoformat(),
                    "modified_at": datetime.fromtimestamp(
                        item_stat.st_mtime, tz=timezone.utc
                    ).isoformat(),
                    "accessed_at": datetime.fromtimestamp(
                        item_stat.st_atime, tz=timezone.utc
                    ).isoformat(),
                    "is_locked": self._is_path_locked(str(target)),
                    "is_hidden": self._is_hidden(target),
                    "is_readonly": not os.access(target, os.W_OK),
                },
            }
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ========== 批量路径状态探测（Dry-run 预检） ==========

    def _probe_paths(self, data: dict) -> dict:
        """只读探测一批路径的存在性、锁定状态及可选重命名目标冲突。"""
        raw_paths = data.get("paths") or []
        if not isinstance(raw_paths, list) or not raw_paths:
            return {"ok": False, "error": "No paths specified"}

        check_new_name = str(data.get("check_new_name") or "").strip()
        if check_new_name and ("/" in check_new_name or "\\" in check_new_name or "\x00" in check_new_name):
            check_new_name = ""

        locked_set = self._get_all_locked_paths_set()
        items = []
        for raw in raw_paths[:100]:
            path_str = str(raw or "").strip()
            item = {
                "path": path_str,
                "resolved_path": "",
                "ok": True,
                "code": "ok",
                "exists": False,
                "is_dir": False,
                "size": 0,
                "is_locked": False,
                "parent_locked": False,
                "new_name_exists": False,
                "error": "",
            }
            if not path_str:
                item.update({"ok": False, "code": "invalid_path", "error": "Empty path"})
                items.append(item)
                continue
            try:
                target = self._resolve_target_path(path_str)
            except Exception as e:
                item.update({"ok": False, "code": "invalid_path", "error": f"Invalid path: {e}"})
                items.append(item)
                continue

            item["resolved_path"] = str(target)
            check_result = self._check_path_access(target)
            if not check_result.get("ok"):
                item.update({
                    "ok": False,
                    "code": "blocked",
                    "error": check_result.get("error", "Access denied"),
                })
                items.append(item)
                continue

            is_locked = str(target).casefold() in locked_set
            parent_locked = self._is_parent_locked(str(target))
            item["is_locked"] = is_locked
            item["parent_locked"] = parent_locked

            try:
                exists = target.exists()
                item["exists"] = exists
                if exists:
                    is_dir = target.is_dir()
                    item["is_dir"] = is_dir
                    if not is_dir:
                        try:
                            item["size"] = int(target.stat().st_size)
                        except OSError:
                            item["size"] = 0
                    if check_new_name:
                        cand = target.parent / check_new_name
                        same_case_only = (
                            os.name == "nt"
                            and str(cand).casefold() == str(target).casefold()
                        )
                        if not same_case_only and cand.exists():
                            item["new_name_exists"] = True
                            item["code"] = "conflict"
                        elif is_locked:
                            item["code"] = "locked"
                        elif parent_locked:
                            item["code"] = "parent_locked"
                    elif is_locked:
                        item["code"] = "locked"
                    elif parent_locked:
                        item["code"] = "parent_locked"
                else:
                    item["code"] = "not_found"
            except PermissionError:
                item.update({"ok": False, "code": "permission_denied", "error": "Permission denied"})
            except Exception as e:
                item.update({"ok": False, "code": "error", "error": str(e)})
            items.append(item)

        return {"ok": True, "items": items}

    # ========== 文件删除 ==========

    def _delete_files(self, data: dict) -> dict:
        """删除文件或目录。支持可移植路径、根目录保护与细粒度状态码。"""
        paths = data.get("paths", [])
        if not paths:
            return {"ok": False, "error": "No paths specified"}

        skip_missing = bool(data.get("skip_missing", False))
        protect_roots = bool(data.get("protect_roots", False))

        results = []
        skipped_count = 0
        for path_str in paths:
            result = {
                "path": path_str,
                "ok": False,
                "skipped": False,
                "code": "error",
                "error": "",
            }
            try:
                target = self._resolve_target_path(path_str)

                # 根目录保护（盘符根 / 用户目录根始终保护；批量模式额外保护顶层桌面/文档等目录本身）
                if self._is_protected_root(target, protect_special=protect_roots):
                    result["code"] = "protected_root"
                    result["error"] = "Refusing to delete protected root directory"
                    results.append(result)
                    continue

                # 安全检查
                check_result = self._check_path_access(target)
                if not check_result["ok"]:
                    result["code"] = "blocked"
                    result["error"] = check_result.get("error", "Access denied")
                    results.append(result)
                    continue

                # 检查锁定
                if self._is_path_locked(str(target)):
                    result["code"] = "locked"
                    result["error"] = "File is locked"
                    results.append(result)
                    continue

                # 检查父目录是否锁定
                if self._is_parent_locked(str(target)):
                    result["code"] = "parent_locked"
                    result["error"] = "Parent directory is locked"
                    results.append(result)
                    continue

                if not target.exists():
                    result["code"] = "not_found"
                    if skip_missing:
                        result["ok"] = True
                        result["skipped"] = True
                        result["error"] = "Path does not exist"
                        skipped_count += 1
                    else:
                        result["error"] = "Path does not exist"
                    results.append(result)
                    continue

                # 删除
                if target.is_dir():
                    import shutil
                    shutil.rmtree(target)
                else:
                    target.unlink()

                result["ok"] = True
                result["code"] = "ok"
            except PermissionError:
                result["code"] = "permission_denied"
                result["error"] = "Permission denied"
            except ValueError as e:
                result["code"] = "invalid_path"
                result["error"] = str(e)
            except Exception as e:
                result["code"] = "error"
                result["error"] = str(e)
            results.append(result)

        success_count = sum(1 for r in results if r["ok"] and not r.get("skipped"))
        fail_count = sum(1 for r in results if not r["ok"])
        return {
            "ok": fail_count == 0 and (success_count > 0 or skipped_count > 0),
            "results": results,
            "success_count": success_count,
            "skipped_count": skipped_count,
            "fail_count": fail_count,
        }

    # ========== 重命名 ==========

    def _rename_file(self, data: dict) -> dict:
        """重命名文件或目录（仅修改名称，不移动位置）。"""
        old_path_str = data.get("old_path", "")
        new_name = data.get("new_name", "").strip()
        overwrite = bool(data.get("overwrite", False))
        if not old_path_str or not new_name:
            return {"ok": False, "code": "invalid_args", "error": "old_path and new_name are required"}

        # 安全检查：new_name 不能包含路径分隔符
        if "/" in new_name or "\\" in new_name or "\x00" in new_name or new_name in (".", ".."):
            return {"ok": False, "code": "invalid_name", "error": "Invalid new_name"}

        try:
            target = self._resolve_target_path(old_path_str)
        except Exception as e:
            return {"ok": False, "code": "invalid_path", "error": f"Invalid path: {e}"}

        if self._is_protected_root(target, protect_special=True):
            return {"ok": False, "code": "protected_root", "error": "Cannot rename protected root directory"}

        check = self._check_path_access(target)
        if not check["ok"]:
            return {"ok": False, "code": "blocked", "error": check.get("error", "Access denied")}

        if not target.exists():
            return {"ok": False, "code": "not_found", "error": "Path does not exist"}

        if self._is_path_locked(str(target)):
            return {"ok": False, "code": "locked", "error": "File is locked"}

        if self._is_parent_locked(str(target)):
            return {"ok": False, "code": "parent_locked", "error": "Parent directory is locked"}

        new_path = target.parent / new_name
        same_case_only = (
            os.name == "nt"
            and str(new_path).casefold() == str(target).casefold()
        )
        if new_path.exists() and not same_case_only:
            if not overwrite:
                return {"ok": False, "code": "conflict", "error": "Target name already exists"}
            if self._is_path_locked(str(new_path)):
                return {"ok": False, "code": "locked", "error": "Target file is locked"}
            if target.is_dir() != new_path.is_dir():
                return {"ok": False, "code": "conflict", "error": "Cannot overwrite directory with file or vice versa"}

        # 检查目标路径也应该合法
        check2 = self._check_path_access(new_path)
        if not check2["ok"]:
            return {"ok": False, "code": "blocked", "error": check2.get("error", "Access denied")}

        try:
            if new_path.exists() and not same_case_only and overwrite:
                if new_path.is_dir():
                    import shutil
                    shutil.rmtree(new_path)
                    target.rename(new_path)
                else:
                    os.replace(str(target), str(new_path))
            else:
                target.rename(new_path)
        except PermissionError:
            return {"ok": False, "code": "permission_denied", "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "code": "error", "error": str(e)}

        return {"ok": True, "code": "ok", "old_path": str(target), "new_path": str(new_path)}

    def _batch_rename_files(self, data: dict) -> dict:
        """批量重命名多个文件或目录（支持可移植路径、冲突策略与细粒度状态码）。"""
        items = data.get("items") or []
        if not isinstance(items, list) or not items:
            return {"ok": False, "code": "invalid_args", "error": "items are required"}
        overwrite = bool(data.get("overwrite", False))

        results = []
        success_count = 0
        skipped_count = 0
        fail_count = 0
        for entry in items[:100]:
            if not isinstance(entry, dict):
                continue
            old_path = str(entry.get("old_path") or "").strip()
            new_name = str(entry.get("new_name") or "").strip()
            r = self._rename_file({
                "old_path": old_path,
                "new_name": new_name,
                "overwrite": overwrite,
            })
            code = str(r.get("code") or ("ok" if r.get("ok") else "error"))
            if r.get("ok"):
                success_count += 1
                results.append({
                    "old_path": old_path,
                    "new_name": new_name,
                    "new_path": r.get("new_path", ""),
                    "ok": True,
                    "skipped": False,
                    "code": "ok",
                    "error": "",
                })
            elif code == "not_found":
                skipped_count += 1
                results.append({
                    "old_path": old_path,
                    "new_name": new_name,
                    "ok": True,
                    "skipped": True,
                    "code": "not_found",
                    "error": r.get("error", "Path does not exist"),
                })
            else:
                fail_count += 1
                results.append({
                    "old_path": old_path,
                    "new_name": new_name,
                    "ok": False,
                    "skipped": False,
                    "code": code,
                    "error": r.get("error", "Rename failed"),
                })

        return {
            "ok": fail_count == 0 and (success_count > 0 or skipped_count > 0),
            "results": results,
            "success_count": success_count,
            "skipped_count": skipped_count,
            "fail_count": fail_count,
        }

    # ========== 创建文件夹 ==========

    def _create_folder(self, data: dict) -> dict:
        """在指定目录下创建新文件夹。"""
        parent_path_str = data.get("path", "")
        folder_name = data.get("name", "").strip()
        exist_ok = bool(data.get("exist_ok", False))
        if not parent_path_str or not folder_name:
            return {"ok": False, "code": "invalid_args", "error": "path and name are required"}

        if "/" in folder_name or "\\" in folder_name or "\x00" in folder_name or folder_name in (".", ".."):
            return {"ok": False, "code": "invalid_name", "error": "Invalid folder name"}

        try:
            parent = self._resolve_target_path(parent_path_str)
        except Exception as e:
            return {"ok": False, "code": "invalid_path", "error": f"Invalid path: {e}"}

        check = self._check_path_access(parent)
        if not check["ok"]:
            return {"ok": False, "code": "blocked", "error": check.get("error", "Access denied")}

        if not parent.exists() or not parent.is_dir():
            return {"ok": False, "code": "parent_not_found", "error": "Parent directory does not exist"}

        if self._is_path_locked(str(parent)):
            return {"ok": False, "code": "locked", "error": "Parent directory is locked"}

        new_dir = parent / folder_name
        if new_dir.exists():
            if exist_ok and new_dir.is_dir():
                return {"ok": True, "code": "already_exists", "skipped": True, "path": str(new_dir)}
            return {"ok": False, "code": "already_exists", "error": "Folder already exists"}

        try:
            new_dir.mkdir(parents=False, exist_ok=False)
        except PermissionError:
            return {"ok": False, "code": "permission_denied", "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "code": "error", "error": str(e)}

        return {"ok": True, "code": "ok", "path": str(new_dir)}

    # ========== 下载远程文件 ==========

    def _download_remote_file(self, data: dict) -> dict:
        """读取文件内容并以 base64 返回（限制 10MB）。"""
        import base64

        path_str = data.get("path", "")
        if not path_str:
            return {"ok": False, "error": "path is required"}

        try:
            target = Path(path_str).resolve()
        except Exception as e:
            return {"ok": False, "error": f"Invalid path: {e}"}

        check = self._check_path_access(target)
        if not check["ok"]:
            return check

        if not target.exists() or not target.is_file():
            return {"ok": False, "error": "File does not exist"}

        max_size = 10 * 1024 * 1024  # 10MB
        try:
            size = target.stat().st_size
        except Exception:
            size = 0

        if size > max_size:
            return {"ok": False, "error": f"File too large: {size} bytes (max {max_size})"}

        try:
            content = target.read_bytes()
            content_b64 = base64.b64encode(content).decode("ascii")
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

        return {
            "ok": True,
            "path": str(target),
            "filename": target.name,
            "size": len(content),
            "content_base64": content_b64,
        }

    # ========== 远程大文件/文件夹拉取（学生机 → Web / 跨机复制，分块上传到服务端暂存）==========

    _PRECOMPRESSED_EXTS = frozenset({
        ".zip", ".7z", ".rar", ".gz", ".bz2", ".xz", ".tgz",
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".mp3", ".aac", ".flac",
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf",
        ".docx", ".xlsx", ".pptx", ".apk", ".exe", ".msi",
    })

    def _archive_directory_to_zip(self, src_dir: Path, zip_path: Path) -> None:
        """将目录安全打包为 zip（保留顶层文件夹名，包含空目录，不跟随目录符号链接）。"""
        import zipfile

        root_name = src_dir.name or "folder"
        with zipfile.ZipFile(zip_path, "w", allowZip64=True) as zf:
            has_any_entry = False
            for cur_root, dirs, files in os.walk(src_dir, followlinks=False):
                cur_path = Path(cur_root)
                dirs[:] = [d for d in dirs if not (cur_path / d).is_symlink()]
                rel_dir = cur_path.relative_to(src_dir)
                arc_dir = (
                    f"{root_name}/{rel_dir.as_posix()}"
                    if str(rel_dir) not in ("", ".")
                    else root_name
                )
                if not dirs and not files:
                    zf.writestr(f"{arc_dir}/", "")
                    has_any_entry = True
                for fname in files:
                    fpath = cur_path / fname
                    if fpath.is_symlink():
                        continue
                    try:
                        if not self._check_path_access(fpath.resolve()).get("ok"):
                            continue
                    except Exception:
                        continue
                    arc_name = f"{arc_dir}/{fname}"
                    comp = (
                        zipfile.ZIP_STORED
                        if fpath.suffix.lower() in self._PRECOMPRESSED_EXTS
                        else zipfile.ZIP_DEFLATED
                    )
                    try:
                        zf.write(fpath, arcname=arc_name, compress_type=comp)
                        has_any_entry = True
                    except (PermissionError, OSError):
                        continue
            if not has_any_entry:
                zf.writestr(f"{root_name}/", "")

    def _pull_file(self, data: dict) -> dict:
        """发起把本机文件（或开启 archive_dir 时的整个文件夹）分块上传到服务端。立即返回，后台执行。"""
        transfer_id = str(data.get("transfer_id", "") or "").strip()
        path_str = str(data.get("path", "") or "")
        upload_token = str(data.get("upload_token", "") or "")
        if not transfer_id or not path_str or not upload_token:
            return {"ok": False, "error": "transfer_id, path, upload_token are required"}

        status_path = str(data.get("status_path") or "/api/files/remote-pull/status")
        chunk_path = str(data.get("chunk_path") or "/api/files/remote-pull/chunk")
        finish_path = str(data.get("finish_path") or "/api/files/remote-pull/finish")
        archive_dir = bool(data.get("archive_dir", False))
        # __origin__ 标记命令来自哪条连接（本地/远程），决定回传的服务器与分块大小
        origin = str(data.get("__origin__", "") or data.get("origin", "") or "").strip()

        def _worker():
            try:
                self._do_pull_file(
                    transfer_id, path_str, upload_token,
                    status_path, chunk_path, finish_path, origin,
                    archive_dir=archive_dir,
                )
            except Exception as e:
                logger.error("pull_file worker error: %s", e)
                self._emit_pull_result(transfer_id, ok=False, error=str(e))

        threading.Thread(
            target=_worker, daemon=True, name=f"filemanager-pull-{transfer_id[:8]}",
        ).start()
        return {"ok": True, "accepted": True, "transfer_id": transfer_id}

    def _do_pull_file(
        self,
        transfer_id: str,
        path_str: str,
        upload_token: str,
        status_path: str,
        chunk_path: str,
        finish_path: str,
        origin: str,
        *,
        archive_dir: bool = False,
    ) -> None:
        """读取本机文件（或临时打包目录为 zip）并分块上传到服务端（断点续传 + sha256），途中回报进度。"""
        import hashlib
        import shutil
        import tempfile
        import requests

        try:
            target = self._resolve_target_path(path_str)
        except Exception as e:
            self._emit_pull_result(transfer_id, ok=False, error=f"Invalid path: {e}")
            return

        check = self._check_path_access(target)
        if not check.get("ok"):
            self._emit_pull_result(transfer_id, ok=False, error=check.get("error", "access denied"))
            return

        if not target.exists():
            self._emit_pull_result(transfer_id, ok=False, error="File does not exist")
            return

        temp_archive_dir: Optional[Path] = None
        upload_target = target
        filename = target.name
        if target.is_dir():
            if not archive_dir:
                self._emit_pull_result(transfer_id, ok=False, error="File does not exist")
                return
            try:
                self._emit_pull_progress(transfer_id, 1.0, 0, 0)
                temp_archive_dir = Path(tempfile.mkdtemp(prefix="cc_pull_dir_"))
                zip_name = f"{target.name or 'folder'}.zip"
                zip_path = temp_archive_dir / zip_name
                self._archive_directory_to_zip(target, zip_path)
                upload_target = zip_path
                filename = zip_name
            except Exception as e:
                if temp_archive_dir and temp_archive_dir.exists():
                    shutil.rmtree(temp_archive_dir, ignore_errors=True)
                self._emit_pull_result(transfer_id, ok=False, error=f"打包文件夹失败: {e}")
                return
        elif not target.is_file():
            self._emit_pull_result(transfer_id, ok=False, error="File does not exist")
            return

        try:
            base_url = self._get_http_base(origin)
            if not base_url:
                self._emit_pull_result(transfer_id, ok=False, error="无法获取服务器地址")
                return

            try:
                file_size = int(upload_target.stat().st_size)
            except Exception:
                file_size = 0

            # 流式计算 sha256；upload_id 用于断点续传标识
            try:
                h = hashlib.sha256()
                with open(upload_target, "rb") as f:
                    while True:
                        block = f.read(1024 * 1024)
                        if not block:
                            break
                        h.update(block)
                sha256_hex = h.hexdigest()
            except PermissionError:
                self._emit_pull_result(transfer_id, ok=False, error="Permission denied")
                return
            except Exception as e:
                self._emit_pull_result(transfer_id, ok=False, error=str(e))
                return
            upload_id = sha256_hex[:16]

            status_url = base_url + status_path
            chunk_url = base_url + chunk_path
            finish_url = base_url + finish_path
            params_common = {"upload_token": upload_token, "upload_id": upload_id, "filename": filename}

            # 本地连接 8MB 分块（局域网无带宽压力），远程 1MB
            CHUNK_SIZE = 8 * 1024 * 1024 if origin == "local" else 1 * 1024 * 1024
            MAX_RETRIES = 3
            RETRY_DELAY_BASE = 2

            with requests.Session() as sess:
                sess.trust_env = False
                resp = sess.get(status_url, params=params_common, timeout=30, verify=False)
                if resp.status_code != 200:
                    raise RuntimeError(f"status HTTP {resp.status_code}")
                st = resp.json()
                if not st.get("ok"):
                    raise RuntimeError(st.get("error", "status failed"))
                offset = max(0, int(st.get("offset", 0) or 0))
                server_max = int(st.get("max_bytes", 0) or 0)
                if server_max > 0 and file_size > server_max:
                    self._emit_pull_result(
                        transfer_id, ok=False,
                        error=f"文件超出服务端限制: {file_size} > {server_max}",
                    )
                    return

                logger.info("remote-pull 开始: file=%s size=%s offset=%s origin=%s archive_dir=%s",
                            filename, file_size, offset, origin, archive_dir)

                last_pct = -10.0
                with open(upload_target, "rb") as f:
                    while offset < file_size:
                        f.seek(offset)
                        chunk = f.read(CHUNK_SIZE)
                        if not chunk:
                            break

                        sent_ok = False
                        for attempt in range(1, MAX_RETRIES + 1):
                            try:
                                r = sess.post(
                                    chunk_url,
                                    params={"upload_token": upload_token, "upload_id": upload_id,
                                            "offset": offset, "filename": filename},
                                    data=chunk,
                                    headers={"Content-Type": "application/octet-stream"},
                                    timeout=120, verify=False,
                                )
                                if r.status_code == 409:
                                    d = r.json() if r.content else {}
                                    offset = max(0, int(d.get("expected_offset", 0) or 0))
                                    sent_ok = True
                                    break
                                if r.status_code != 200:
                                    raise RuntimeError(f"chunk HTTP {r.status_code}")
                                d = r.json()
                                if not d.get("ok"):
                                    raise RuntimeError(d.get("error", "chunk failed"))
                                offset = int(d.get("offset", offset + len(chunk)))
                                sent_ok = True
                                pct = (offset / file_size * 100.0) if file_size > 0 else 100.0
                                if pct - last_pct >= 2.0 or offset >= file_size:
                                    last_pct = pct
                                    self._emit_pull_progress(transfer_id, min(pct, 99.9), offset, file_size)
                                break
                            except Exception as exc:
                                logger.warning("remote-pull chunk 重试 %d/%d: %s - %s",
                                               attempt, MAX_RETRIES, filename, exc)
                                if attempt < MAX_RETRIES:
                                    time.sleep(RETRY_DELAY_BASE * attempt)
                                    try:
                                        r2 = sess.get(status_url, params=params_common, timeout=30, verify=False)
                                        if r2.status_code == 200:
                                            offset = max(0, int(r2.json().get("offset", offset) or offset))
                                    except Exception:
                                        pass
                                    continue
                        if not sent_ok:
                            raise RuntimeError(f"chunk upload failed after {MAX_RETRIES} retries")

                resp = sess.post(
                    finish_url, params=params_common,
                    json={"total_size": file_size, "sha256": sha256_hex},
                    timeout=120, verify=False,
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"finish HTTP {resp.status_code}")
                d = resp.json()
                if not d.get("ok"):
                    raise RuntimeError(d.get("error", "finish failed"))

            logger.info("remote-pull 完成: %s (%d bytes)", filename, file_size)
            self._emit_pull_result(transfer_id, ok=True, filename=filename,
                                   size=file_size, sha256=sha256_hex)
        except Exception as exc:
            logger.error("remote-pull 失败: %s - %s", filename, exc)
            self._emit_pull_result(transfer_id, ok=False, error=str(exc))
        finally:
            if temp_archive_dir and temp_archive_dir.exists():
                shutil.rmtree(temp_archive_dir, ignore_errors=True)

    def _emit_pull_progress(self, transfer_id: str, progress: float,
                            downloaded_bytes: int, total_bytes: int) -> None:
        if not self._connector:
            return
        try:
            self._connector.send_sync({
                "type": "event",
                "module": "filemanager",
                "action": "remote_pull_progress",
                "data": {
                    "transfer_id": transfer_id,
                    "progress": round(float(progress), 1),
                    "downloaded_bytes": int(downloaded_bytes),
                    "total_bytes": int(total_bytes),
                },
            })
        except Exception:
            pass

    def _emit_pull_result(self, transfer_id: str, ok: bool, error: str = "",
                          filename: str = "", size: int = 0, sha256: str = "") -> None:
        if not self._connector:
            return
        try:
            self._connector.send_sync({
                "type": "event",
                "module": "filemanager",
                "action": "remote_pull_result",
                "data": {
                    "transfer_id": transfer_id,
                    "ok": bool(ok),
                    "error": error,
                    "filename": filename,
                    "size": int(size),
                    "sha256": sha256,
                },
            })
        except Exception:
            pass

    # ========== 上传文件到远程 ==========

    def _upload_remote_file(self, data: dict) -> dict:
        """将 base64 编码的内容写入指定路径。"""
        import base64

        dir_path_str = data.get("path", "")
        filename = data.get("filename", "").strip()
        content_b64 = data.get("content_base64", "")
        overwrite = bool(data.get("overwrite", False))

        if not dir_path_str or not filename or not content_b64:
            return {"ok": False, "error": "path, filename, and content_base64 are required"}

        if "/" in filename or "\\" in filename or "\x00" in filename:
            return {"ok": False, "error": "Invalid filename"}

        try:
            parent = Path(dir_path_str).resolve()
        except Exception as e:
            return {"ok": False, "error": f"Invalid path: {e}"}

        check = self._check_path_access(parent)
        if not check["ok"]:
            return check

        if not parent.exists() or not parent.is_dir():
            return {"ok": False, "error": "Target directory does not exist"}

        if self._is_path_locked(str(parent)):
            return {"ok": False, "error": "Target directory is locked"}

        dest = parent / filename
        if dest.exists() and not overwrite:
            return {"ok": False, "error": "File already exists (set overwrite=true to replace)"}

        if dest.exists() and self._is_path_locked(str(dest)):
            return {"ok": False, "error": "Target file is locked"}

        max_size = 10 * 1024 * 1024  # 10MB
        try:
            content = base64.b64decode(content_b64)
        except Exception:
            return {"ok": False, "error": "Invalid base64 content"}

        if len(content) > max_size:
            return {"ok": False, "error": f"Content too large: {len(content)} bytes (max {max_size})"}

        try:
            dest.write_bytes(content)
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

        return {"ok": True, "path": str(dest), "size": len(content)}

    # ========== 写回文件（原地保存） ==========

    def _write_file(self, data: dict) -> dict:
        """将 base64 内容写回指定路径的已有文件（用于在线编辑保存）。"""
        import base64

        path_str = data.get("path", "")
        content_b64 = data.get("content_base64", "")
        expected_mtime = data.get("expected_modified_at", "")

        if not path_str or not content_b64:
            return {"ok": False, "error": "path and content_base64 are required"}

        try:
            target = Path(path_str).resolve()
        except Exception as e:
            return {"ok": False, "error": f"Invalid path: {e}"}

        check = self._check_path_access(target)
        if not check["ok"]:
            return check

        if not target.exists() or not target.is_file():
            return {"ok": False, "error": "File does not exist"}

        if self._is_path_locked(str(target)):
            return {"ok": False, "error": "File is locked"}

        if not os.access(target, os.W_OK):
            return {"ok": False, "error": "Permission denied (read-only file)"}

        max_size = 10 * 1024 * 1024
        try:
            content = base64.b64decode(content_b64)
        except Exception:
            return {"ok": False, "error": "Invalid base64 content"}

        if len(content) > max_size:
            return {"ok": False, "error": f"Content too large: {len(content)} bytes (max {max_size})"}

        if expected_mtime:
            try:
                current_mtime = datetime.fromtimestamp(
                    target.stat().st_mtime, tz=timezone.utc
                ).isoformat()
                if current_mtime != expected_mtime:
                    return {"ok": False, "error": "File has been modified externally"}
            except Exception:
                pass

        try:
            target.write_bytes(content)
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

        new_mtime = datetime.fromtimestamp(
            target.stat().st_mtime, tz=timezone.utc
        ).isoformat()

        return {
            "ok": True,
            "path": str(target),
            "size": len(content),
            "modified_at": new_mtime,
        }

    # ========== 文件锁定 ==========

    def _sync_locks(self, data: dict) -> dict:
        """全量替换锁列表；展开便携路径，level 变更先释放旧 ACL 再按新强度施加。"""
        from ..user_paths import expand_portable_path

        new_locks = data.get("locks", [])
        new_map: dict = {}
        for lock in new_locks:
            raw = str(lock.get("path", "") or "").strip()
            if not raw:
                continue
            try:
                expanded = expand_portable_path(raw)
            except Exception:
                expanded = raw
            try:
                p = str(Path(expanded).resolve())
            except Exception:
                p = expanded
            level = str(lock.get("level", "readonly") or "readonly")
            if level not in ("readonly", "deny_all"):
                level = "readonly"
            new_map[p] = {"level": level, "reason": lock.get("reason", "")}

        with self._locks_lock:
            self._locks_gen += 1
            with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
                rows = conn.execute("SELECT path, level FROM locked_files").fetchall()
                try:
                    ic_rows = conn.execute("SELECT path FROM intercepted_files").fetchall()
                except Exception:
                    ic_rows = []
            old_map = {r[0]: (r[1] or "readonly") for r in rows}
            intercepted_cf = {os.path.normcase(os.path.abspath(str(r[0]))) for r in ic_rows if r and r[0]}

            old_paths, new_paths = set(old_map), set(new_map)
            to_unlock = old_paths - new_paths
            to_lock = new_paths - old_paths
            level_changed = {
                p for p in (old_paths & new_paths) if old_map[p] != new_map[p]["level"]
            }
            unchanged = (old_paths & new_paths) - level_changed

            now = datetime.now().isoformat()
            with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
                conn.execute("DELETE FROM locked_files")
                for p, item in new_map.items():
                    conn.execute(
                        "INSERT OR REPLACE INTO locked_files (path, reason, locked_at, level)"
                        " VALUES (?, ?, ?, ?)",
                        (p, item["reason"], now, item["level"]),
                    )
                conn.commit()

            released = 0
            for p in to_unlock:
                # 若该路径同时在拦截台账中，不剥离其拦截 deny_all 权限
                if os.path.normcase(os.path.abspath(str(p))) in intercepted_cf:
                    continue
                if _release_lock_os(p):
                    released += 1
            for p in level_changed:
                _release_lock_os(p)
            enforced = 0
            for p in (to_lock | level_changed):
                if _enforce_lock_os(p, level=new_map[p]["level"]):
                    enforced += 1
            for p in unchanged:
                _enforce_lock_os(p, level=new_map[p]["level"])

        logger.info(
            "sync_locks: total=%d new=%d released=%d level_changed=%d re-enforced=%d",
            len(new_map), len(to_lock), released, len(level_changed), len(unchanged),
        )
        return {"ok": True, "count": len(new_map), "enforced": enforced,
                "released": released}

    def _get_locked_files(self) -> dict:
        """获取本地锁定文件列表。"""
        locks = self._get_all_locks()
        return {"ok": True, "locks": locks}

    def _get_all_locks(self) -> List[dict]:
        """获取所有锁定记录。"""
        with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM locked_files ORDER BY locked_at DESC").fetchall()
            return [dict(r) for r in rows]

    def _count_locks(self) -> int:
        """统计锁定数量。"""
        with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
            row = conn.execute("SELECT COUNT(*) FROM locked_files").fetchone()
            return row[0] if row else 0

    def _is_path_locked(self, path: str) -> bool:
        """检查路径是否被锁定。"""
        normalized = str(Path(path).resolve())
        with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
            row = conn.execute(
                "SELECT 1 FROM locked_files WHERE path = ?", (normalized,)
            ).fetchone()
            return row is not None

    def _get_all_locked_paths_set(self) -> set:
        """一次性读出所有锁定路径（大小写折叠后）返回集合，用于目录浏览批量判断。"""
        try:
            with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
                rows = conn.execute("SELECT path FROM locked_files").fetchall()
            return {str(r[0]).casefold() for r in rows if r and r[0]}
        except Exception:
            return set()

    def _is_parent_locked(self, path: str) -> bool:
        """检查父目录是否被锁定（递归）。"""
        target = Path(path).resolve()
        with closing(sqlite3.connect(_LOCK_DB_PATH)) as conn:
            for parent in target.parents:
                row = conn.execute(
                    "SELECT 1 FROM locked_files WHERE path = ?", (str(parent),)
                ).fetchone()
                if row:
                    return True
        return False

    def _enforce_all_existing_locks(self) -> None:
        """启动时对数据库中已存在的锁定重新执行 OS 级保护。"""
        try:
            locks = self._get_all_locks()
            count = 0
            for lock in locks:
                p = lock.get("path", "")
                if p and _enforce_lock_os(p, level=lock.get("level", "readonly")):
                    count += 1
            if count:
                logger.info("enforced %d existing locks on startup", count)
        except Exception as exc:
            logger.warning("enforce existing locks failed: %s", exc)

    # ========== 锁定看门狗 ==========

    def _start_watchdog(self) -> None:
        """启动后台看门狗线程，定期重新执行 OS 级锁定（防止学生手动解除）。"""
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="filemanager-lock-watchdog"
        )
        self._watchdog_thread.start()

    def _watchdog_loop(self) -> None:
        """看门狗主循环：每 30 秒重新强制执行所有锁定（按代数防与解锁竞态）。"""
        interval = 30
        while not self._watchdog_stop.wait(interval):
            try:
                with self._locks_lock:
                    gen = self._locks_gen
                    locks = self._get_all_locks()
                for lock in locks:
                    if self._watchdog_stop.is_set() or self._locks_gen != gen:
                        break
                    p = lock.get("path", "")
                    if p:
                        _enforce_lock_os(p, level=lock.get("level", "readonly"))
                        if self._locks_gen != gen:
                            # 锁列表在 icacls 期间被改动，若该路径已被解锁则立即恢复
                            current_paths = self._get_all_locked_paths_set()
                            if str(Path(p).resolve()).casefold() not in current_paths:
                                _release_lock_os(p)
            except Exception as exc:
                logger.debug("watchdog enforce error: %s", exc)
            try:
                if self._intercept:
                    self._intercept.reenforce_all()
            except Exception as exc:
                logger.debug("watchdog intercept reenforce error: %s", exc)

    # ========== 安全检查 ==========

    def _check_path_access(self, target: Path) -> dict:
        """检查路径访问权限。"""
        target_str = str(target).replace("\\", "/")

        # 检查系统禁止路径
        for blocked in self._SYSTEM_BLOCKED_PATHS:
            blocked_norm = blocked.replace("\\", "/")
            if target_str.lower().startswith(blocked_norm.lower()):
                return {"ok": False, "error": "Access to system directory denied"}

        # 检查配置的禁止路径
        for blocked in self._blocked_paths:
            blocked_expanded = os.path.expandvars(blocked).replace("\\", "/")
            if target_str.lower().startswith(blocked_expanded.lower()):
                return {"ok": False, "error": "Access to blocked path denied"}

        # 白名单模式额外检查
        if self._access_mode == "restricted":
            allowed = False
            for root in self._allowed_roots:
                root_expanded = os.path.expandvars(root).replace("\\", "/")
                if target_str.lower().startswith(root_expanded.lower()):
                    allowed = True
                    break
            if not allowed:
                return {"ok": False, "error": "Path not in allowed roots"}

        return {"ok": True}

    def _is_hidden(self, path: Path) -> bool:
        """检查文件是否为隐藏文件。"""
        try:
            if os.name == "nt":
                import ctypes
                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
                return attrs != -1 and bool(attrs & 2)  # FILE_ATTRIBUTE_HIDDEN
            else:
                return path.name.startswith(".")
        except Exception:
            return False

    # ========== 学生提交弹窗 ==========

    def _open_submission_popup(self, data: dict) -> dict:
        """打开文件提交弹窗。"""
        import logging
        _log = logging.getLogger("client.filemanager")
        _log.info("收到打开提交弹窗命令: %s", data)

        try:
            from ..file_submission_popup import get_popup_controller

            session_id = data.get("session_id", "")
            title = data.get("title", "文件提交")
            allowed_extensions = data.get("allowed_extensions", [])
            max_files = data.get("max_files", 10)
            expires_at = data.get("expires_at", "")
            max_file_bytes = int(data.get("max_file_bytes", 0) or 0)
            # 会话来源（local / remote）。提交回执必须发回同一来源的服务器，
            # 否则会话所在服务器收不到提交、审批链路断掉。
            origin = str(data.get("__origin__", "") or "").strip()

            if not session_id:
                _log.warning("缺少 session_id")
                return {"ok": False, "error": "missing session_id"}

            # 获取弹窗控制器并显示
            _log.info("创建弹窗控制器...")
            popup = get_popup_controller(enabled=True, topmost=True)

            # 捕获 self._connector 引用
            connector = self._connector

            def submit_callback(sid: str, files: list) -> dict:
                """提交回调：将学生选择的文件信息发送到会话来源对应的服务器。"""
                try:
                    if not connector:
                        return {"ok": False, "error": "connector not available"}
                    msg = {
                        "type": "event",
                        "module": "filemanager",
                        "action": "student_submit_files",
                        "data": {
                            "session_id": sid,
                            "files": files,
                        },
                    }
                    # 按来源选定连接器；找不到则回退到 hub 的默认路由
                    target = None
                    if origin and hasattr(connector, "get_by_origin"):
                        target = connector.get_by_origin(origin)
                    result = (target or connector).request_sync(msg, 10.0)
                    return result or {"ok": False, "error": "no response"}
                except Exception as e:
                    _log.error("提交回调出错: %s", e)
                    return {"ok": False, "error": str(e)}

            _log.info("调用 show_submission_dialog...")
            result = popup.show_submission_dialog(
                session_id=session_id,
                title=title,
                allowed_extensions=allowed_extensions,
                max_files=max_files,
                expires_at=expires_at,
                submit_fn=submit_callback,
                max_file_bytes=max_file_bytes,
            )
            _log.info("show_submission_dialog 返回: %s", result)
            return result
        except Exception as e:
            import traceback
            _log.error("打开提交弹窗出错: %s\n%s", e, traceback.format_exc())
            return {"ok": False, "error": str(e)}

    def _handle_submission_approved(self, data: dict) -> dict:
        """处理提交被批准的通知，开始上传文件。"""
        import logging
        import threading
        _log = logging.getLogger("client.filemanager")

        from ..file_submission_popup import get_popup_controller

        session_id = data.get("session_id", "")
        submission_id = data.get("submission_id")
        upload_token = data.get("upload_token", "")

        # 通知弹窗
        popup = get_popup_controller()
        popup.notify_approved(session_id=session_id)

        if not upload_token:
            _log.warning("缺少 upload_token")
            return {"ok": False, "error": "missing upload_token"}

        origin = str(data.get("__origin__", "") or "").strip()

        # 在后台线程中上传文件
        def _upload_files():
            try:
                self._do_upload_files(session_id, submission_id, upload_token, popup, origin=origin)
            except Exception as e:
                _log.error("上传文件出错: %s", e)
                popup._commands.put(("upload_failed", {"error": str(e)}))

        threading.Thread(target=_upload_files, daemon=True).start()

        return {
            "ok": True,
            "message": "Upload started",
            "submission_id": submission_id,
        }

    def _do_upload_files(self, session_id: str, submission_id: int, upload_token: str, popup, origin: str = "") -> None:
        """执行文件上传，使用分块上传 + 断点续传，支持进度显示和重试。"""
        import hashlib
        import logging
        import time
        import requests
        from pathlib import Path

        _log = logging.getLogger("client.filemanager")

        MAX_RETRIES = 3
        # 本地连接：8 MB 分块（局域网无带宽压力）；远程：1 MB
        CHUNK_SIZE = 8 * 1024 * 1024 if origin == "local" else 1 * 1024 * 1024
        RETRY_DELAY_BASE = 2  # 秒

        # 获取服务器地址（根据来源选择正确的服务端）
        base_url = self._get_http_base(origin)
        if not base_url:
            _log.error("无法获取服务器地址")
            popup._commands.put(("upload_failed", {"error": "无法获取服务器地址"}))
            return

        # 获取要上传的文件
        files_to_upload = []
        try:
            with popup._lock:
                for f in popup._state.selected_files:
                    files_to_upload.append({"path": f.path, "name": f.name, "size": f.size})
        except Exception as e:
            _log.warning("获取选中文件列表失败: %s", e)

        if not files_to_upload:
            _log.warning("没有要上传的文件")
            popup._commands.put(("upload_failed", {"error": "没有要上传的文件"}))
            return

        status_url = f"{base_url}/api/files/submission/submit-status"
        chunk_url = f"{base_url}/api/files/submission/submit-chunk"
        complete_url = f"{base_url}/api/files/submission/submit-complete"
        fallback_url = f"{base_url}/api/files/submission/upload"

        total_files = len(files_to_upload)
        uploaded_count = 0
        failed_files = []

        for idx, file_info in enumerate(files_to_upload):
            orig_path = Path(file_info["path"])
            display_name = orig_path.name
            if not orig_path.exists():
                _log.warning("文件不存在: %s", orig_path)
                failed_files.append({"name": display_name, "error": "文件不存在"})
                continue

            # 决定读取路径：小文件先共享只读快照到临时目录（稳定副本），大文件原地共享只读流式读。
            read_path = orig_path
            temp_dir: Optional[Path] = None
            try:
                try:
                    orig_size = orig_path.stat().st_size
                except Exception:
                    orig_size = int(file_info.get("size", 0) or 0)

                if 0 < orig_size < _SNAPSHOT_MAX_BYTES:
                    try:
                        read_path, temp_dir = snapshot_to_temp(orig_path)
                    except PermissionError:
                        _log.error("文件被占用，无法读取: %s", display_name)
                        failed_files.append({"name": display_name, "error": "文件被占用，无法读取"})
                        continue
                    except Exception as e:
                        # 快照失败（如磁盘空间不足）→ 退回原文件共享只读流式读
                        _log.warning("快照失败，改用共享只读读取原文件: %s - %s", display_name, e)
                        read_path, temp_dir = orig_path, None

                try:
                    file_size = read_path.stat().st_size
                except Exception:
                    file_size = orig_size

                # 计算文件 sha256 用于断点续传标识和完整性校验（共享只读）
                try:
                    h = hashlib.sha256()
                    with open_shared_read(read_path) as f:
                        while True:
                            block = f.read(1024 * 1024)
                            if not block:
                                break
                            h.update(block)
                    sha256_hex = h.hexdigest()
                    upload_id = sha256_hex[:16]
                except PermissionError:
                    _log.error("文件被占用，无法读取: %s", display_name)
                    failed_files.append({"name": display_name, "error": "文件被占用，无法读取"})
                    continue
                except Exception as e:
                    _log.error("计算文件 sha256 失败: %s - %s", display_name, e)
                    failed_files.append({"name": display_name, "error": f"读取失败: {e}"})
                    continue

                progress_msg = f"正在上传: {display_name} ({idx + 1}/{total_files})"
                popup._commands.put(("upload_progress", {"message": progress_msg, "file": display_name}))

                success, err_text = self._do_upload_single_chunked(
                    read_path, file_size, sha256_hex, upload_id, upload_token,
                    status_url, chunk_url, complete_url, fallback_url,
                    popup, idx, total_files, CHUNK_SIZE, MAX_RETRIES, RETRY_DELAY_BASE, _log,
                    display_name=display_name,
                )

                if success:
                    uploaded_count += 1
                else:
                    failed_files.append({"name": display_name, "error": err_text or "上传失败，已重试多次"})
            finally:
                if temp_dir is not None:
                    shutil.rmtree(temp_dir, ignore_errors=True)

        # 上传完成，发送结果
        if failed_files:
            error_msg = "部分文件上传失败：" + "；".join(
                f"{f['name']}（{f['error']}）" for f in failed_files
            )
            _log.error(error_msg)
            popup._commands.put(("upload_complete", {
                "success": False,
                "uploaded": uploaded_count,
                "failed": len(failed_files),
                "message": error_msg
            }))
            self._report_upload_status(submission_id, "failed", error_msg, origin=origin)
        else:
            _log.info("所有文件上传成功")
            popup._commands.put(("upload_complete", {
                "success": True,
                "uploaded": uploaded_count,
                "failed": 0,
                "message": "上传成功"
            }))
            self._report_upload_status(submission_id, "success", "", origin=origin)

        # 3秒后关闭弹窗
        time.sleep(3)
        popup.close(session_id=session_id, reason="上传完成")

    def _do_upload_single_chunked(
        self, file_path, file_size: int, sha256_hex: str, upload_id: str,
        upload_token: str, status_url: str, chunk_url: str, complete_url: str,
        fallback_url: str, popup, file_idx: int, total_files: int,
        chunk_size: int, max_retries: int, retry_delay_base: int, _log,
        display_name: str = "",
    ) -> Tuple[bool, str]:
        """分块上传单个文件，失败时回退到一次性 multipart 上传。

        返回 (是否成功, 失败原因文案)。filename 用 display_name（原始文件名），
        与读取路径 file_path 解耦（小文件 file_path 可能是临时副本）。
        """
        import requests
        import time

        filename = display_name or Path(file_path).name
        last_err = ""

        # 1) 尝试分块上传（全程复用持久 Session，消除每分片 TCP/TLS 握手开销）
        with requests.Session() as sess:
            sess.trust_env = False
            try:
                # 查询断点
                resp = sess.get(
                    status_url,
                    params={"upload_token": upload_token, "upload_id": upload_id, "filename": filename},
                    timeout=30, verify=False,
                )
                if resp.status_code == 403:
                    # token 失效，回退 multipart 也会失败，直接返回明确原因
                    return False, "上传凭证失效，请让老师重新批准"
                if resp.status_code != 200:
                    raise RuntimeError(f"submit-status HTTP {resp.status_code}")
                st = resp.json()
                if not st.get("ok"):
                    raise RuntimeError(st.get("error", "submit-status failed"))

                offset = max(0, int(st.get("offset", 0) or 0))
                server_max = int(st.get("max_bytes", 0) or 0)
                if server_max > 0 and file_size > server_max:
                    _log.error("文件超出服务端限制: %s > %s", file_size, server_max)
                    return False, f"超过单文件上限 {server_max // (1024 * 1024)} MB"

                _log.info("分块上传: file=%s upload_id=%s offset=%s total=%s", filename, upload_id, offset, file_size)

                with open_shared_read(file_path) as f:
                    while offset < file_size:
                        f.seek(offset)
                        chunk = f.read(chunk_size)
                        if not chunk:
                            break

                        sent_ok = False
                        for attempt in range(1, max_retries + 1):
                            try:
                                resp = sess.post(
                                    chunk_url,
                                    params={
                                        "upload_token": upload_token,
                                        "upload_id": upload_id,
                                        "offset": offset,
                                        "filename": filename,
                                    },
                                    data=chunk,
                                    headers={"Content-Type": "application/octet-stream"},
                                    timeout=90,
                                    verify=False,
                                )
                                if resp.status_code == 409:
                                    # offset 不匹配，用服务端期望的 offset 续传
                                    data = resp.json() if resp.content else {}
                                    offset = max(0, int(data.get("expected_offset", 0) or 0))
                                    sent_ok = True
                                    break

                                # 不可重试的明确错误：直接返回原因，不走 multipart 回退
                                if resp.status_code == 413:
                                    return False, f"超过单文件上限 {server_max // (1024 * 1024)} MB" if server_max > 0 else "文件超过大小上限"
                                if resp.status_code == 403:
                                    return False, "上传凭证失效，请让老师重新批准"

                                if resp.status_code != 200:
                                    raise RuntimeError(f"submit-chunk HTTP {resp.status_code}")

                                data = resp.json()
                                if not data.get("ok"):
                                    raise RuntimeError(data.get("error", "chunk failed"))

                                offset = int(data.get("offset", offset + len(chunk)))
                                sent_ok = True

                                # 更新进度
                                pct = offset / file_size * 100.0 if file_size > 0 else 0
                                popup._commands.put(("upload_progress", {
                                    "message": f"正在上传: {filename} ({file_idx + 1}/{total_files}) {pct:.0f}%",
                                    "file": filename,
                                }))
                                break
                            except Exception as exc:
                                _log.warning("分块上传重试 %d/%d: %s - %s", attempt, max_retries, filename, exc)
                                if attempt < max_retries:
                                    time.sleep(retry_delay_base * attempt)
                                    # 重查 offset
                                    try:
                                        r2 = sess.get(
                                            status_url,
                                            params={"upload_token": upload_token, "upload_id": upload_id, "filename": filename},
                                            timeout=30, verify=False,
                                        )
                                        if r2.status_code == 200:
                                            offset = max(0, int(r2.json().get("offset", offset) or offset))
                                    except Exception:
                                        pass
                                    continue

                        if not sent_ok:
                            raise RuntimeError(f"chunk upload failed after {max_retries} retries")

                # 完成上传
                resp = sess.post(
                    complete_url,
                    params={"upload_token": upload_token, "upload_id": upload_id, "filename": filename},
                    json={"total_size": file_size, "sha256": sha256_hex},
                    timeout=60,
                    verify=False,
                )
                # size / sha256 不一致：通常是上传中途文件被修改，重试 multipart 也无意义，直接返回
                if resp.status_code in (400, 409):
                    body = resp.json() if resp.content else {}
                    code = str(body.get("error", "")).lower()
                    if "sha256" in code or "size" in code:
                        return False, "文件上传中被修改，请关闭占用程序后重试"
                if resp.status_code != 200:
                    raise RuntimeError(f"submit-complete HTTP {resp.status_code}")
                data = resp.json()
                if not data.get("ok"):
                    raise RuntimeError(data.get("error", "complete failed"))

                _log.info("分块上传成功: %s", filename)
                return True, ""

            except Exception as exc:
                last_err = str(exc)
                _log.warning("分块上传失败，回退到 multipart: %s - %s", filename, exc)

            # 2) 回退：一次性 multipart 上传
            for attempt in range(1, max_retries + 1):
                try:
                    _log.info("multipart 上传 (尝试 %d/%d): %s", attempt, max_retries, filename)
                    popup._commands.put(("upload_progress", {
                        "message": f"正在上传: {filename} ({file_idx + 1}/{total_files})",
                        "file": filename,
                    }))

                    with open_shared_read(file_path) as f:
                        files = {"file": (filename, f, "application/octet-stream")}
                        resp = sess.post(
                            fallback_url,
                            files=files,
                            params={"upload_token": upload_token},
                            timeout=300,
                            verify=False,
                        )

                    # 明确的不可重试错误
                    if resp.status_code == 413:
                        return False, "文件超过大小上限"
                    if resp.status_code == 403:
                        return False, "上传凭证失效，请让老师重新批准"

                    if resp.status_code == 200:
                        result = resp.json()
                        if result.get("ok"):
                            _log.info("multipart 上传成功: %s", filename)
                            return True, ""
                        else:
                            last_err = str(result.get("error") or "上传失败")
                            _log.error("multipart 上传失败: %s - %s", filename, last_err)
                    else:
                        last_err = f"HTTP {resp.status_code}"
                        _log.error("multipart 上传失败: %s - HTTP %s", filename, resp.status_code)

                except PermissionError as e:
                    last_err = "文件被占用，无法读取"
                    _log.error("multipart 读取文件失败: %s - %s", filename, e)
                except Exception as e:
                    last_err = str(e)
                    _log.error("multipart 上传出错 (尝试 %d/%d): %s - %s", attempt, max_retries, filename, e)

                if attempt < max_retries:
                    popup._commands.put(("upload_progress", {
                        "message": f"上传失败，{retry_delay_base}秒后重试... ({attempt + 1}/{max_retries})",
                        "file": filename,
                    }))
                    time.sleep(retry_delay_base * attempt)

        return False, (last_err or "上传失败，已重试多次")

    def _report_upload_status(self, submission_id: int, status: str, error: str, origin: str = "") -> None:
        """向会话来源对应的服务器报告上传状态。"""
        if not self._connector:
            return
        try:
            msg = {
                "type": "event",
                "module": "filemanager",
                "action": "upload_status",
                "data": {
                    "submission_id": submission_id,
                    "status": status,
                    "error": error,
                },
            }
            target = None
            if origin and hasattr(self._connector, "get_by_origin"):
                target = self._connector.get_by_origin(origin)
            (target or self._connector).send_sync(msg)
        except Exception:
            pass

    def _handle_submission_rejected(self, data: dict) -> dict:
        """处理提交被拒绝的通知。"""
        from ..file_submission_popup import get_popup_controller

        session_id = data.get("session_id", "")
        submission_id = data.get("submission_id")
        reason = data.get("reason", "")

        # 通知弹窗
        popup = get_popup_controller()
        popup.notify_rejected(session_id=session_id, reason=reason)

        return {
            "ok": True,
            "message": "Submission rejected notification received",
            "submission_id": submission_id,
            "reason": reason,
        }

    def _handle_close_submission_popup(self, data: dict) -> dict:
        """教师关闭提交会话 → 主动关闭客户端弹窗。"""
        from ..file_submission_popup import get_popup_controller

        session_id = str(data.get("session_id", "") or "").strip()
        reason = str(data.get("reason", "") or "session_closed").strip()
        popup = get_popup_controller()
        popup.close(session_id=session_id, reason=reason)
        return {"ok": True, "session_id": session_id}
