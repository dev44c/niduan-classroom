"""JWT 会话注册表（active_sessions）+ 吊销列表 + 内存缓存。

JWT 本身是无状态的；加 jti + active_sessions 表后变成半状态化：
- 签发 token 时调 ``register_session`` 写入一行。
- 每次受保护的请求验完 JWT 之后调 ``is_revoked`` 校验该 jti 还活着。
- 用户主动 logout / 改密 / admin 强制下线 → ``revoke`` 或 ``revoke_all_for_user``。

为避免每次 API 都查库，吊销集合维护在内存里：
- 启动时把 revoked=1 的 jti 全部装进 ``_REVOKED_CACHE``。
- 之后任何吊销操作 ``revoke()`` 同时更新内存集合 + 落库。
- 校验 ``is_revoked(jti)`` 只读内存，不打库。

注意：分布式部署（多台 server 共用一份 DB）下，A 上吊销 → B 上的内存集合
未感知 → B 仍会放行该 token。当前部署是单机模式，问题不大；如需横向扩展
要在两台 server 间通过 SQLite WAL 监听或加 Redis 共享。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, List, Optional, Set

from .config import get_config
from .db.crud import now_iso
from .db.models import get_db

logger = logging.getLogger(__name__)


# 全局内存吊销集合（jti 字符串集合）
_REVOKED_CACHE: Set[str] = set()
_CACHE_LOCK = threading.Lock()
_CACHE_LOADED = False


@dataclass
class SessionInfo:
    jti: str
    user_id: int
    issued_at: str
    expires_at: str
    last_seen: str
    client_ip: str
    user_agent: str
    revoked: bool


def _load_cache(conn: sqlite3.Connection) -> None:
    """启动时调一次：把所有 revoked=1 的 jti 装进内存。"""
    global _CACHE_LOADED
    rows = conn.execute(
        "SELECT jti FROM active_sessions WHERE revoked=1"
    ).fetchall()
    with _CACHE_LOCK:
        _REVOKED_CACHE.clear()
        for r in rows:
            _REVOKED_CACHE.add(str(r["jti"]))
        _CACHE_LOADED = True


def ensure_cache_loaded() -> None:
    """惰性加载吊销集合。每个用到吊销检查的进程启动后第一次访问会触发一次。"""
    global _CACHE_LOADED
    if _CACHE_LOADED:
        return
    try:
        with get_db() as conn:
            _load_cache(conn)
    except sqlite3.Error as exc:
        logger.warning("ensure_cache_loaded failed: %s", exc)
        _CACHE_LOADED = True  # 失败也别反复重试，避免每个请求都打库


def reload_cache() -> None:
    """强制重载吊销缓存(数据备份导入 accounts 域后调用,防内存集合与 DB 脱节)。"""
    global _CACHE_LOADED
    with _CACHE_LOCK:
        _CACHE_LOADED = False
    ensure_cache_loaded()


def register_session(
    *,
    jti: str,
    user_id: int,
    expires_at_iso: str,
    client_ip: str = "",
    user_agent: str = "",
) -> None:
    """JWT 签发后写一条 active_sessions 记录。"""
    cfg = get_config().auth.session
    now = now_iso()
    try:
        with get_db() as conn:
            if not cfg.jti_enabled:
                return
            conn.execute(
                "INSERT OR REPLACE INTO active_sessions"
                "(jti, user_id, issued_at, expires_at, last_seen, client_ip, user_agent,"
                " revoked, revoked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, '')",
                (jti, user_id, now, expires_at_iso, now, client_ip or "", user_agent or ""),
            )
            conn.commit()

            # 超过单用户上限 → 把最旧的多余 session 吊销（推老的）
            if cfg.max_sessions_per_user > 0:
                _enforce_per_user_limit(conn, user_id, cfg.max_sessions_per_user)
    except sqlite3.Error as exc:
        logger.warning("register_session failed: %s", exc)


def _enforce_per_user_limit(
    conn: sqlite3.Connection, user_id: int, limit: int
) -> None:
    rows = conn.execute(
        "SELECT jti FROM active_sessions "
        "WHERE user_id=? AND revoked=0 ORDER BY issued_at DESC",
        (user_id,),
    ).fetchall()
    if len(rows) <= limit:
        return
    overflow = [str(r["jti"]) for r in rows[limit:]]
    placeholders = ",".join("?" for _ in overflow)
    conn.execute(
        f"UPDATE active_sessions SET revoked=1, revoked_at=? WHERE jti IN ({placeholders})",
        (now_iso(), *overflow),
    )
    conn.commit()
    with _CACHE_LOCK:
        _REVOKED_CACHE.update(overflow)


def is_revoked(jti: str) -> bool:
    """快速校验：jti 是否在吊销集合里。"""
    if not jti:
        return False
    cfg = get_config().auth.session
    if not cfg.jti_enabled:
        return False
    ensure_cache_loaded()
    with _CACHE_LOCK:
        return jti in _REVOKED_CACHE


def revoke(jti: str) -> bool:
    """吊销单个 session（logout 走这里）。"""
    if not jti:
        return False
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE active_sessions SET revoked=1, revoked_at=? WHERE jti=?",
                (now_iso(), jti),
            )
            conn.commit()
            ok = (cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("revoke failed: %s", exc)
        return False
    if ok:
        with _CACHE_LOCK:
            _REVOKED_CACHE.add(jti)
    return ok


def revoke_all_for_user(user_id: int, except_jti: Optional[str] = None) -> int:
    """吊销该用户的所有 session（改密 / admin 强制下线）。"""
    try:
        with get_db() as conn:
            params: tuple
            sql = "SELECT jti FROM active_sessions WHERE user_id=? AND revoked=0"
            params = (user_id,)
            if except_jti:
                sql += " AND jti != ?"
                params = (*params, except_jti)
            rows = conn.execute(sql, params).fetchall()
            jtis = [str(r["jti"]) for r in rows]
            if not jtis:
                return 0
            placeholders = ",".join("?" for _ in jtis)
            conn.execute(
                f"UPDATE active_sessions SET revoked=1, revoked_at=? WHERE jti IN ({placeholders})",
                (now_iso(), *jtis),
            )
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("revoke_all_for_user failed: %s", exc)
        return 0
    with _CACHE_LOCK:
        _REVOKED_CACHE.update(jtis)
    return len(jtis)


def touch(jti: str, client_ip: str = "", user_agent: str = "") -> None:
    """更新 last_seen / client_ip / user_agent。调用方应自行做节流。"""
    if not jti:
        return
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE active_sessions SET last_seen=?, client_ip=?, user_agent=? "
                "WHERE jti=? AND revoked=0",
                (now_iso(), client_ip or "", user_agent or "", jti),
            )
            conn.commit()
    except sqlite3.Error:
        pass


def list_sessions(user_id: int, include_revoked: bool = False) -> List[SessionInfo]:
    sql = "SELECT * FROM active_sessions WHERE user_id=?"
    params: tuple = (user_id,)
    if not include_revoked:
        sql += " AND revoked=0"
    sql += " ORDER BY issued_at DESC"
    try:
        with get_db() as conn:
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        logger.warning("list_sessions failed: %s", exc)
        return []
    return [
        SessionInfo(
            jti=str(r["jti"]),
            user_id=int(r["user_id"]),
            issued_at=str(r["issued_at"] or ""),
            expires_at=str(r["expires_at"] or ""),
            last_seen=str(r["last_seen"] or ""),
            client_ip=str(r["client_ip"] or ""),
            user_agent=str(r["user_agent"] or ""),
            revoked=bool(r["revoked"]),
        )
        for r in rows
    ]


def cleanup_expired_sessions() -> int:
    """周期清理：删除 expires_at 已过的行。"""
    threshold = now_iso()
    try:
        with get_db() as conn:
            cur = conn.execute(
                "DELETE FROM active_sessions WHERE expires_at<?", (threshold,)
            )
            conn.commit()
            return cur.rowcount or 0
    except sqlite3.Error as exc:
        logger.warning("cleanup_expired_sessions failed: %s", exc)
        return 0
