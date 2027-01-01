"""桌面嵌入式公告栏控制器。

使用 Windows WorkerW 技术将 Tkinter 窗口嵌入桌面层（壁纸之上、普通窗口之下），
学生打开任何应用自然遮盖公告栏，只有显示桌面时可见。

线程模型与 StudentToolbarController 一致：独立 daemon UI 线程 + queue 调度。
"""

from .branding import brand_window_title
import ctypes
import json
import logging
import queue
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from .ui_utils import apply_window_icon

_log = logging.getLogger("client.desktop_bulletin")

# ── 颜色常量 ──
_BG = "#101522"
_BG_CARD = "#1a2035"
_BG_CARD_UNREAD = "#1e2a45"
_FG = "#e0e0e0"
_FG_DIM = "#888888"
_FG_TITLE = "#ffffff"
_BTN_BG = "#2563eb"
_BTN_FG = "#ffffff"
_LEVEL_COLORS = {
    "info": "#3b82f6",
    "warning": "#f59e0b",
    "error": "#ef4444",
    "success": "#22c55e",
}
_SCROLLBAR_BG = "#1a2035"
_SCROLLBAR_FG = "#334155"
_HEADER_BG = "#0d1117"


# ---------------------------------------------------------------------------
# WorkerW 桌面嵌入 (Windows only)
# ---------------------------------------------------------------------------

def _find_worker_w() -> Optional[int]:
    """找到桌面 WorkerW 并返回句柄；失败返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        progman = user32.FindWindowW("Progman", None)
        if not progman:
            return None
        # 发送 0x052C 触发 WorkerW 创建
        result = ctypes.c_ulong(0)
        user32.SendMessageTimeoutW(
            progman, 0x052C, 0xD, 0x1,
            0x0, 1000, ctypes.byref(result),
        )
        # 枚举顶层窗口，找到不含 SHELLDLL_DefView 的 WorkerW
        target = [None]

        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            p = user32.FindWindowExW(int(hwnd), 0, "SHELLDLL_DefView", None)
            if p:
                # 这个 WorkerW 包含桌面图标，跳过
                return 1
            cls_buf = ctypes.create_unicode_buffer(32)
            user32.GetClassNameW(int(hwnd), cls_buf, 32)
            if cls_buf.value == "WorkerW":
                target[0] = int(hwnd)
                return 0  # 停止枚举
            return 1

        user32.EnumWindows(_enum_cb, 0)
        return target[0]
    except Exception as exc:
        _log.debug("_find_worker_w failed: %s", exc)
        return None


def _get_work_area() -> tuple:
    """返回主屏工作区 (x, y, w, h)，排除任务栏。"""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    try:
        import ctypes.wintypes as wt
        rect = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        x, y = rect.left, rect.top
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w > 0 and h > 0:
            return (x, y, w, h)
    except Exception:
        pass
    return (0, 0, 1920, 1080)


# ---------------------------------------------------------------------------
# 本地 SQLite 持久化
# ---------------------------------------------------------------------------

_LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS local_announcements (
    announce_id TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    message     TEXT NOT NULL DEFAULT '',
    level       TEXT NOT NULL DEFAULT 'info',
    sender      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT '',
    visibility  TEXT NOT NULL DEFAULT 'visible',
    read_at     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS local_announce_reads (
    announce_id TEXT NOT NULL,
    student_id  TEXT NOT NULL,
    read_at     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(announce_id, student_id)
);
CREATE INDEX IF NOT EXISTS idx_reads_student ON local_announce_reads(student_id);
CREATE TABLE IF NOT EXISTS local_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


class _LocalStore:
    """简单的公告本地缓存，基于 SQLite。"""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        conn.executescript(_LOCAL_SCHEMA)
        conn.close()

    def _conn(self):
        c = sqlite3.connect(str(self._db_path), timeout=5)
        c.row_factory = sqlite3.Row
        return c

    def load_all(self) -> List[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM local_announcements WHERE visibility='visible' "
                "ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def upsert(self, ann: dict) -> None:
        conn = self._conn()
        try:
            conn.execute(
                """
                INSERT INTO local_announcements(announce_id, title, message, level, sender, created_at, visibility)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(announce_id) DO UPDATE SET
                    title=excluded.title, message=excluded.message, level=excluded.level,
                    sender=excluded.sender, created_at=excluded.created_at, visibility=excluded.visibility
                """,
                (
                    ann.get("announce_id", ""), ann.get("title", ""),
                    ann.get("message", ""), ann.get("level", "info"),
                    ann.get("sender", ""), ann.get("created_at", ""),
                    ann.get("visibility", "visible"),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def mark_read(self, announce_id: str, student_id: str, ts: str) -> None:
        """标记某条公告被某学生已读。student_id 为空字符串时不写入。"""
        if not student_id:
            return
        conn = self._conn()
        try:
            conn.execute(
                """
                INSERT INTO local_announce_reads(announce_id, student_id, read_at)
                VALUES(?,?,?)
                ON CONFLICT(announce_id, student_id) DO UPDATE SET
                    read_at=excluded.read_at
                WHERE local_announce_reads.read_at=''
                """,
                (announce_id, student_id, ts),
            )
            conn.commit()
        finally:
            conn.close()

    def update_visibility(self, announce_id: str, visibility: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE local_announcements SET visibility=? WHERE announce_id=?",
                (visibility, announce_id),
            )
            conn.commit()
        finally:
            conn.close()

    def sync_replace(self, announcements: List[dict]) -> None:
        """全量同步：替换可见公告列表。每学生的已读记录 (local_announce_reads) 独立保留不动。"""
        conn = self._conn()
        try:
            # 保留旧的设备级 read_at 作兼容兜底（但渲染不再用它）
            old_reads: Dict[str, str] = {}
            for row in conn.execute("SELECT announce_id, read_at FROM local_announcements").fetchall():
                if row["read_at"]:
                    old_reads[row["announce_id"]] = row["read_at"]

            conn.execute("DELETE FROM local_announcements")
            for ann in announcements:
                aid = ann.get("announce_id", "")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO local_announcements
                    (announce_id, title, message, level, sender, created_at, visibility, read_at)
                    VALUES(?,?,?,?,?,?,?,?)
                    """,
                    (
                        aid, ann.get("title", ""), ann.get("message", ""),
                        ann.get("level", "info"), ann.get("sender", ""),
                        ann.get("created_at", ""), ann.get("visibility", "visible"),
                        old_reads.get(aid, ""),
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    def get_setting(self, key: str, default: str = "") -> str:
        """读取本地 KV;键不存在返回 default。"""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT value FROM local_settings WHERE key=?", (key,)
            ).fetchone()
            return row["value"] if row else default
        finally:
            conn.close()

    def set_setting(self, key: str, value: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO local_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()

    def get_read_set(self, student_id: str) -> Set[str]:
        """返回指定学生的已读公告 id 集合。student_id 为空时返回空集（Plan A）。"""
        if not student_id:
            return set()
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT announce_id FROM local_announce_reads WHERE student_id=? AND read_at != ''",
                (student_id,),
            ).fetchall()
            return {r["announce_id"] for r in rows}
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 公告栏 UI 控制器
# ---------------------------------------------------------------------------

class DesktopBulletinController:
    """桌面嵌入式公告栏，独立 daemon UI 线程。"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        width_ratio: float = 0.27,
        position: str = "right",
        db_path: Optional[Path] = None,
    ):
        self._enabled = bool(enabled)
        self._width_ratio = max(0.15, min(float(width_ratio or 0.27), 0.5))
        self._position = position if position in ("left", "right") else "right"

        self._lock = threading.Lock()
        self._announcements: List[dict] = []  # 内存中的公告列表
        self._read_set: Set[str] = set()
        self._checkin_active = False
        self._student_id = ""
        self._student_name = ""

        self._on_read_callback: Optional[Callable[[str], None]] = None

        self._ui_thread: Optional[threading.Thread] = None
        self._ui_ready = threading.Event()
        self._commands: "queue.Queue[tuple[str, dict]]" = queue.Queue()

        self._store: Optional[_LocalStore] = None
        if db_path:
            try:
                self._store = _LocalStore(db_path)
            except Exception as exc:
                _log.warning("failed to init local announce store: %s", exc)

        # 公告栏全局可见性的"本地缓存值"。每次启动优先使用,
        # 服务端 board_visibility sync 到达后会覆盖并写回缓存。
        # None 视为"无缓存",默认为可见。
        self._initial_board_visible: bool = True

    # ── 公开 API (线程安全) ──

    def start(self) -> dict:
        if not self._enabled:
            return {"ok": False, "error": "bulletin board disabled"}
        if sys.platform != "win32":
            return {"ok": False, "error": "only supported on Windows"}
        # 从本地缓存加载
        if self._store:
            try:
                self._announcements = self._store.load_all()
                # 启动时尚无学生签到 → Plan A：read_set 为空
                self._read_set = self._store.get_read_set(self._student_id)
            except Exception as exc:
                _log.warning("failed to load local announcements: %s", exc)
            try:
                cached_visible = self._store.get_setting("board_visible", "")
                if cached_visible == "0":
                    self._initial_board_visible = False
                elif cached_visible == "1":
                    self._initial_board_visible = True
            except Exception as exc:
                _log.debug("load cached board_visible failed: %s", exc)
        if not self._ensure_ui_thread():
            return {"ok": False, "error": "failed to start UI thread"}
        self._commands.put(("refresh", {}))
        return {"ok": True}

    def stop(self):
        self._commands.put(("quit", {}))

    @staticmethod
    def _content_key(ann: dict) -> tuple:
        """计算公告的可见内容指纹，用于判断是否需要重绘。"""
        return (
            ann.get("announce_id", ""),
            ann.get("title", ""),
            ann.get("message", ""),
            ann.get("level", "info"),
            ann.get("sender", ""),
            ann.get("created_at", ""),
            ann.get("visibility", "visible"),
        )

    def add_announcement(self, data: dict) -> None:
        ann = self._normalize(data)
        if not ann.get("announce_id"):
            return
        new_arrival = False
        content_changed = True
        with self._lock:
            # 去重
            existing_idx = -1
            for i, a in enumerate(self._announcements):
                if a["announce_id"] == ann["announce_id"]:
                    existing_idx = i
                    break
            if existing_idx < 0:
                self._announcements.insert(0, ann)
                new_arrival = True
            else:
                old = self._announcements[existing_idx]
                # 内容完全相同 → 跳过重绘，避免重连时的闪烁
                if self._content_key(old) == self._content_key(ann):
                    content_changed = False
                else:
                    ann["read_at"] = old.get("read_at", "")
                    self._announcements[existing_idx] = ann
        if content_changed and self._store:
            try:
                self._store.upsert(ann)
            except Exception:
                pass
        if new_arrival:
            self._commands.put(("new_arrival", {"announce_id": ann["announce_id"]}))
        elif content_changed:
            self._commands.put(("refresh", {}))

    def update_announcements(self, announcements: List[dict]) -> None:
        items = [self._normalize(a) for a in (announcements or [])]
        items = [a for a in items if a.get("announce_id")]
        new_sig = tuple(self._content_key(a) for a in items)
        with self._lock:
            cur_sig = tuple(self._content_key(a) for a in self._announcements)
            if cur_sig == new_sig:
                # 双连接（remote + local）会各自下发一次全量 board_sync，
                # 内容相同的重复同步必须跳过，否则每次重连都会触发清空+重建闪烁
                return
            self._announcements = items
            if self._store:
                try:
                    self._store.sync_replace(items)
                    self._read_set = self._store.get_read_set(self._student_id)
                except Exception:
                    pass
        self._commands.put(("refresh", {}))

    def update_content(self, announce_id: str, *, title: str, message: str, level: str) -> None:
        """修改已存在公告的内容。"""
        aid = str(announce_id or "").strip()
        if not aid:
            return
        with self._lock:
            for a in self._announcements:
                if a["announce_id"] == aid:
                    a["title"] = title
                    a["message"] = message
                    a["level"] = level
                    if self._store:
                        try:
                            self._store.upsert(a)
                        except Exception:
                            pass
                    break
        self._commands.put(("refresh", {}))

    def update_visibility(self, announce_id: str, visibility: str) -> None:
        aid = str(announce_id or "").strip()
        vis = str(visibility or "").strip().lower()
        if not aid:
            return
        changed = False
        with self._lock:
            if vis in ("hidden", "deleted"):
                before = len(self._announcements)
                self._announcements = [a for a in self._announcements if a["announce_id"] != aid]
                changed = len(self._announcements) != before
            else:
                for a in self._announcements:
                    if a["announce_id"] == aid:
                        if a.get("visibility") != vis:
                            a["visibility"] = vis
                            changed = True
                        break
        if self._store:
            try:
                self._store.update_visibility(aid, vis)
            except Exception:
                pass
        if changed:
            self._commands.put(("refresh", {}))

    def set_board_visible(self, visible: bool) -> None:
        """显示或隐藏整个公告栏窗口（全局开关，影响所有公告）。

        UI 线程已退出时是 no-op；UI 线程没启动也是 no-op，等下次 start() 时会重新初始化。
        全局可见性会写入本地缓存,下次启动优先按缓存恢复,服务端 sync 到达后再覆盖。
        """
        want = bool(visible)
        # 同步更新初始值,UI 线程未启动时下次 start() 也能立即按这个值显示
        self._initial_board_visible = want
        if self._store:
            try:
                self._store.set_setting("board_visible", "1" if want else "0")
            except Exception as exc:
                _log.debug("persist board_visible failed: %s", exc)
        self._commands.put(("set_visible", {"visible": want}))

    def set_checkin_state(self, active: bool, student_id: str = "", student_name: str = "") -> None:
        """设置签到状态。切换学生时重新加载该学生的已读集合。"""
        new_sid = str(student_id or "").strip()
        with self._lock:
            self._checkin_active = bool(active)
            self._student_id = new_sid
            self._student_name = str(student_name or "").strip()
            # 切换学生/下线 → 按当前学生重新加载 read_set
            if self._store:
                try:
                    self._read_set = self._store.get_read_set(new_sid)
                except Exception:
                    self._read_set = set()
            else:
                self._read_set = set()
        self._commands.put(("refresh", {}))

    def mark_read(self, announce_id: str) -> None:
        """标记当前签到学生对某条公告为已读。未签到（student_id 空）时不生效（Plan A）。"""
        from datetime import datetime
        with self._lock:
            sid = self._student_id
        if not sid:
            _log.debug("mark_read ignored: no student signed in (aid=%s)", announce_id)
            return
        ts = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            # 再次确认学生未变
            if self._student_id != sid:
                return
            self._read_set.add(announce_id)
        if self._store:
            try:
                self._store.mark_read(announce_id, sid, ts)
            except Exception:
                pass
        self._commands.put(("refresh", {}))
        # 通知外部（announce 模块上报服务端回执）
        cb = self._on_read_callback
        if cb:
            try:
                cb(announce_id)
            except Exception as exc:
                _log.debug("on_read callback error: %s", exc)

    def set_on_read_callback(self, fn: Callable[[str], None]) -> None:
        self._on_read_callback = fn

    def get_status(self) -> dict:
        with self._lock:
            if self._student_id:
                unread = sum(1 for a in self._announcements if a["announce_id"] not in self._read_set)
            else:
                # 未签到：未读概念无意义
                unread = 0
            return {
                "enabled": self._enabled,
                "total": len(self._announcements),
                "unread": unread,
                "checkin_active": self._checkin_active,
                "student_id": self._student_id,
            }

    # ── 内部 ──

    @staticmethod
    def _normalize(data: dict) -> dict:
        return {
            "announce_id": str(data.get("announce_id") or data.get("id") or "").strip(),
            "title": str(data.get("title") or "").strip(),
            "message": str(data.get("message") or "").strip(),
            "level": str(data.get("level") or "info").strip().lower(),
            "sender": str(data.get("sender") or "").strip(),
            "created_at": str(data.get("created_at") or "").strip(),
            "visibility": str(data.get("visibility") or "visible").strip().lower(),
            "read_at": str(data.get("read_at") or "").strip(),
        }

    def _ensure_ui_thread(self) -> bool:
        if self._ui_thread and self._ui_thread.is_alive():
            return True
        self._ui_ready.clear()
        self._ui_thread = threading.Thread(
            target=self._ui_loop, name="desktop-bulletin-ui", daemon=True,
        )
        self._ui_thread.start()
        self._ui_ready.wait(timeout=3.0)
        return self._ui_thread.is_alive()

    def _ui_loop(self) -> None:
        """UI 主线程——创建嵌入桌面的公告栏窗口。"""
        try:
            # DPI 感知
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass

            import tkinter as tk
            import tkinter.font as tkfont

            root = tk.Tk()
            root.withdraw()
            root.title(brand_window_title('桌面公告栏（后台窗口）'))
            apply_window_icon(root, "bulletin")

            # ── 计算位置 ──
            wa_x, wa_y, wa_w, wa_h = _get_work_area()
            board_w = max(280, int(wa_w * self._width_ratio))
            board_h = wa_h
            if self._position == "right":
                board_x = wa_x + wa_w - board_w
            else:
                board_x = wa_x
            board_y = wa_y

            win = tk.Toplevel(root)
            win.withdraw()  # 立即隐藏，避免嵌入前闪烁
            win.title(brand_window_title('桌面公告栏'))
            win.overrideredirect(True)
            win.configure(bg=_BG)
            win.geometry(f"{board_w}x{board_h}+{board_x}+{board_y}")
            try:
                win.attributes("-toolwindow", True)  # 不在 Alt-Tab / 任务栏显示
            except Exception:
                pass
            win.update_idletasks()

            # 获取真正的顶层 Windows HWND（wm_frame 返回外层窗口句柄）
            try:
                hwnd = int(win.wm_frame(), 16)
            except Exception:
                hwnd = int(win.winfo_id())

            user32 = ctypes.windll.user32
            GWL_STYLE = -16
            GWL_EXSTYLE = -20
            WS_CHILD = 0x40000000
            WS_POPUP = 0x80000000
            WS_CAPTION = 0x00C00000
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            LWA_ALPHA = 0x00000002
            SWP_NOACTIVATE = 0x0010
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            SWP_SHOWWINDOW = 0x0040
            SWP_NOSENDCHANGING = 0x0400
            HWND_BOTTOM = 1
            SW_SHOWNOACTIVATE = 4

            # 扩展样式：永不激活 + 工具窗口 + 分层（支持 alpha）+ 默认点击穿透
            # 悬停时会动态去掉 WS_EX_TRANSPARENT 以允许交互
            try:
                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongW(
                    hwnd, GWL_EXSTYLE,
                    ex_style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
                    | WS_EX_LAYERED | WS_EX_TRANSPARENT,
                )
            except Exception:
                pass

            # 初始 alpha 设为"幽灵态"（0.86 * 255 ≈ 219）
            GHOST_ALPHA = 219   # 0.86
            ACTIVE_ALPHA = 245  # 0.96
            try:
                user32.SetLayeredWindowAttributes(hwnd, 0, GHOST_ALPHA, LWA_ALPHA)
            except Exception:
                pass

            # ── 嵌入桌面层 ──
            embedded = False
            try:
                # 优先尝试 wallpaper WorkerW，失败回退到 Progman
                parent_hwnd = _find_worker_w()
                if not parent_hwnd:
                    parent_hwnd = user32.FindWindowW("Progman", None)

                if parent_hwnd:
                    # 必须先把 WS_POPUP 改成 WS_CHILD，否则 SetParent 后渲染异常
                    old_style = user32.GetWindowLongW(hwnd, GWL_STYLE)
                    new_style = (old_style & ~WS_POPUP & ~WS_CAPTION) | WS_CHILD
                    user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
                    # 嵌入到父窗口
                    if user32.SetParent(hwnd, parent_hwnd):
                        user32.MoveWindow(hwnd, board_x, board_y, board_w, board_h, True)
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        embedded = True
                        _log.info("bulletin embedded parent=%s hwnd=%s", parent_hwnd, hwnd)
                    else:
                        _log.warning("SetParent failed, using fallback")
                else:
                    _log.warning("no desktop parent found, using fallback")
            except Exception as exc:
                _log.warning("desktop embed failed: %s", exc)

            if not embedded:
                # Fallback: 普通窗口 + WS_EX_NOACTIVATE + 定时压到最底层
                try:
                    win.attributes("-topmost", False)
                except Exception:
                    pass
                try:
                    user32.SetWindowPos(
                        hwnd, HWND_BOTTOM,
                        board_x, board_y, board_w, board_h,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW,
                    )
                except Exception:
                    pass

                # 定时压到底部，模拟"始终在桌面层"
                def _keep_at_bottom():
                    try:
                        user32.SetWindowPos(
                            hwnd, HWND_BOTTOM, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                        )
                    except Exception:
                        pass
                    root.after(500, _keep_at_bottom)
                root.after(500, _keep_at_bottom)

            # ── 幽灵态：鼠标悬停时激活，离开时点击穿透 ──
            # WS_EX_TRANSPARENT 状态下 Tk 收不到 <Enter>/<Leave>，必须用 GetCursorPos 轮询
            import ctypes.wintypes as _wt
            _pt = _wt.POINT()
            _is_transparent = [True]  # 初始为穿透态

            def _hover_tick():
                try:
                    user32.GetCursorPos(ctypes.byref(_pt))
                    inside = (
                        board_x <= _pt.x < board_x + board_w
                        and board_y <= _pt.y < board_y + board_h
                    )
                    if inside and _is_transparent[0]:
                        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                        user32.SetWindowLongW(
                            hwnd, GWL_EXSTYLE, style & ~WS_EX_TRANSPARENT,
                        )
                        user32.SetLayeredWindowAttributes(
                            hwnd, 0, ACTIVE_ALPHA, LWA_ALPHA,
                        )
                        _is_transparent[0] = False
                    elif (not inside) and (not _is_transparent[0]):
                        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                        user32.SetWindowLongW(
                            hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT,
                        )
                        user32.SetLayeredWindowAttributes(
                            hwnd, 0, GHOST_ALPHA, LWA_ALPHA,
                        )
                        _is_transparent[0] = True
                except Exception:
                    pass
                root.after(100, _hover_tick)

            root.after(150, _hover_tick)

            # ── 构建 UI 布局 ──
            # 标题栏
            header = tk.Frame(win, bg=_HEADER_BG, height=40)
            header.pack(side="top", fill="x")
            header.pack_propagate(False)
            tk.Label(
                header, text="  \u2709  \u8bfe\u5802\u516c\u544a",
                bg=_HEADER_BG, fg=_FG_TITLE,
                font=("Microsoft YaHei UI", 13, "bold"),
                anchor="w",
            ).pack(side="left", fill="both", expand=True, padx=4)

            # 未读计数
            unread_var = tk.StringVar(value="")
            unread_label = tk.Label(
                header, textvariable=unread_var,
                bg=_HEADER_BG, fg="#f59e0b",
                font=("Microsoft YaHei UI", 10),
            )
            unread_label.pack(side="right", padx=8)

            # 滚动区域
            canvas = tk.Canvas(win, bg=_BG, highlightthickness=0, bd=0)
            scrollbar = tk.Scrollbar(
                win, orient="vertical", command=canvas.yview,
                bg=_SCROLLBAR_BG, troughcolor=_SCROLLBAR_BG,
                activebackground=_SCROLLBAR_FG,
            )
            canvas.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)

            inner_frame = tk.Frame(canvas, bg=_BG)
            canvas_window = canvas.create_window((0, 0), window=inner_frame, anchor="nw")

            def _on_frame_configure(_evt=None):
                canvas.configure(scrollregion=canvas.bbox("all"))

            def _on_canvas_configure(evt):
                canvas.itemconfig(canvas_window, width=evt.width)

            inner_frame.bind("<Configure>", _on_frame_configure)
            canvas.bind("<Configure>", _on_canvas_configure)

            # 鼠标滚轮
            def _on_mousewheel(evt):
                canvas.yview_scroll(int(-1 * (evt.delta / 120)), "units")

            canvas.bind_all("<MouseWheel>", _on_mousewheel)

            # 空状态提示
            empty_label = tk.Label(
                inner_frame, text="\u6682\u65e0\u516c\u544a",
                bg=_BG, fg=_FG_DIM,
                font=("Microsoft YaHei UI", 11),
            )

            # ── 渲染函数 ──
            card_widgets: list = []

            def _clear_cards():
                for w in card_widgets:
                    try:
                        w.destroy()
                    except Exception:
                        pass
                card_widgets.clear()

            def _render():
                _clear_cards()
                with self._lock:
                    items = list(self._announcements)
                    read_set = set(self._read_set)
                    cur_sid = self._student_id

                # 未签到（无 student_id） → 已读按钮统一不显示（Plan A）
                can_mark_read = bool(cur_sid)

                if not items:
                    empty_label.pack(pady=40)
                    unread_var.set("")
                    return
                empty_label.pack_forget()

                # 未读计数：只在签到后才有意义；未签到时隐藏
                if can_mark_read:
                    unread_count = sum(1 for a in items if a["announce_id"] not in read_set)
                    unread_var.set(f"{unread_count} \u6761\u672a\u8bfb" if unread_count > 0 else "")
                else:
                    unread_var.set("")

                for ann in items:
                    aid = ann["announce_id"]
                    # Plan A：已读仅看当前学生的记录，不再用设备级 read_at
                    is_read = aid in read_set
                    level = ann.get("level", "info")
                    level_color = _LEVEL_COLORS.get(level, _LEVEL_COLORS["info"])
                    card_bg = _BG_CARD if is_read else _BG_CARD_UNREAD

                    # 卡片容器
                    card = tk.Frame(inner_frame, bg=card_bg, padx=0, pady=0)
                    card._aid = aid  # 标记 announce_id 供动画查找
                    card.pack(fill="x", padx=8, pady=4)
                    card_widgets.append(card)

                    # 内部水平布局：色条 + 内容
                    stripe = tk.Frame(card, bg=level_color, width=4)
                    stripe.pack(side="left", fill="y")

                    content = tk.Frame(card, bg=card_bg, padx=8, pady=8)
                    content.pack(side="left", fill="both", expand=True)

                    # 标题行
                    title_text = ann.get("title") or ""
                    if title_text:
                        tk.Label(
                            content, text=title_text,
                            bg=card_bg, fg=_FG_TITLE,
                            font=("Microsoft YaHei UI", 11, "bold"),
                            anchor="w", wraplength=board_w - 60,
                            justify="left",
                        ).pack(fill="x", anchor="w")

                    # 时间 + 发送者
                    meta_parts = []
                    if ann.get("sender"):
                        meta_parts.append(ann["sender"])
                    if ann.get("created_at"):
                        meta_parts.append(ann["created_at"][:16])
                    if meta_parts:
                        tk.Label(
                            content, text="  \u00b7  ".join(meta_parts),
                            bg=card_bg, fg=_FG_DIM,
                            font=("Microsoft YaHei UI", 9),
                            anchor="w",
                        ).pack(fill="x", anchor="w", pady=(2, 4))

                    # 消息内容
                    msg = ann.get("message", "")
                    msg_label = tk.Label(
                        content, text=msg,
                        bg=card_bg, fg=_FG,
                        font=("Microsoft YaHei UI", 10),
                        anchor="nw", wraplength=board_w - 60,
                        justify="left",
                    )
                    msg_label.pack(fill="x", anchor="w")

                    # 未读指示 + 已读按钮
                    if not is_read and can_mark_read:
                        dot = tk.Label(
                            content, text="\u25cf \u672a\u8bfb",
                            bg=card_bg, fg=level_color,
                            font=("Microsoft YaHei UI", 9),
                            anchor="w",
                        )
                        dot.pack(fill="x", anchor="w", pady=(4, 0))

                    if not is_read and can_mark_read:
                        btn_frame = tk.Frame(content, bg=card_bg)
                        btn_frame.pack(fill="x", anchor="e", pady=(6, 0))
                        _aid = aid  # 闭包捕获

                        def _on_read(a=_aid):
                            self.mark_read(a)

                        btn = tk.Label(
                            btn_frame, text="  \u2714 \u5df2\u8bfb  ",
                            bg=_BTN_BG, fg=_BTN_FG,
                            font=("Microsoft YaHei UI", 9, "bold"),
                            cursor="hand2", padx=8, pady=3,
                        )
                        btn.pack(side="right")
                        btn.bind("<Button-1>", lambda _e, cb=_on_read: cb())

                # 底部留白
                spacer = tk.Frame(inner_frame, bg=_BG, height=20)
                spacer.pack(fill="x")
                card_widgets.append(spacer)

            # ── 新公告到达高亮动画 ──
            _highlight_aid = {"v": ""}  # 当前高亮的 announce_id
            _HIGHLIGHT_BG = "#2a3a5c"  # 高亮背景色

            def _flash_highlight(target_aid: str, step: int = 0):
                """交替闪烁高亮卡片背景，共3次。"""
                if target_aid != _highlight_aid["v"]:
                    return
                if step >= 6:
                    _highlight_aid["v"] = ""
                    _render()  # 最终恢复正常渲染
                    return
                # 奇数步恢复，偶数步高亮
                bg = _HIGHLIGHT_BG if step % 2 == 0 else _BG_CARD_UNREAD
                for w in card_widgets:
                    if isinstance(w, tk.Frame) and hasattr(w, "_aid") and w._aid == target_aid:
                        w.configure(bg=bg)
                        for child in w.winfo_children():
                            try:
                                child.configure(bg=bg)
                                for gc in child.winfo_children():
                                    try:
                                        gc.configure(bg=bg)
                                    except Exception:
                                        pass
                            except Exception:
                                pass
                root.after(300, lambda: _flash_highlight(target_aid, step + 1))

            # ── 公告栏显示/隐藏（教师全局开关） ──
            SW_HIDE = 0
            # 初始 True 与上面 embed/fallback 中已经 ShowWindow 一致;
            # 紧接着会按本地缓存(self._initial_board_visible)再 apply 一次,
            # 服务端的 board_visibility sync 到达后还会覆盖。
            _board_visible = [True]

            def _apply_board_visibility(visible: bool):
                want = bool(visible)
                if want == _board_visible[0]:
                    return
                try:
                    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE if want else SW_HIDE)
                except Exception as exc:
                    _log.debug("ShowWindow(visible=%s) failed: %s", want, exc)
                _board_visible[0] = want
                _log.info("bulletin board %s by global toggle", "shown" if want else "hidden")

            # 优先按本地缓存恢复全局可见性;若没缓存则保持默认显示。
            _apply_board_visibility(bool(self._initial_board_visible))

            # ── 命令轮询 ──
            # 同一轮里把多次 refresh / new_arrival 合并成一次实际 _render，
            # 避免短时间内连续清空+重建造成的闪烁。
            def _poll_commands():
                need_render = False
                new_arrival_aid = ""
                try:
                    while True:
                        op, payload = self._commands.get_nowait()
                        if op == "refresh":
                            need_render = True
                        elif op == "new_arrival":
                            need_render = True
                            aid = payload.get("announce_id", "")
                            if aid:
                                new_arrival_aid = aid
                        elif op == "set_visible":
                            _apply_board_visibility(bool(payload.get("visible", True)))
                        elif op == "quit":
                            root.quit()
                            return
                except queue.Empty:
                    pass
                if need_render:
                    _render()
                    if new_arrival_aid:
                        canvas.yview_moveto(0)
                        _highlight_aid["v"] = new_arrival_aid
                        root.after(100, lambda a=new_arrival_aid: _flash_highlight(a, 0))
                root.after(150, _poll_commands)

            # 初始渲染（窗口已通过 ShowWindow/SetWindowPos 显示，不再 deiconify 避免抢焦点）
            _render()
            self._ui_ready.set()

            root.after(150, _poll_commands)
            root.mainloop()

        except Exception as exc:
            _log.exception("bulletin UI loop crashed: %s", exc)
            self._ui_ready.set()
