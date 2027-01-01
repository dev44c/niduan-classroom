"""可信设备 (Remember this browser)。

下发的 cookie / localStorage value（这里取浏览器存 localStorage 的方式，
通过普通 header 上传，跟 JWT 走一起）实际是个高熵随机 token；服务端只存它
的 SHA-256 hash，做"是否信任过这个设备"的比对。

绑定：MFA 通过后用户勾选了"信任 30 天" → 服务端生成 token、写 hash 入库、
通过响应体返回明文 token；前端存到 localStorage，每次登录时一并上传。

校验：用户进入登录第一步成功后，如果上传了 device_token 且它的 hash 命中
未过期的 ``trusted_devices`` 行，登录可以**跳过 MFA**。

注意：可信设备只跳过 MFA，不跳过密码——这是设计选择（密码 + 可信设备 ≈
2 个因子，已经满足"知道你密码不一定能登"）。
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional

from .config import get_config
from .db.crud import now_iso
from .db.models import get_db

logger = logging.getLogger(__name__)


def _hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


@dataclass
class TrustedDevice:
    id: int
    user_id: int
    user_agent: str
    client_ip: str
    created_at: str
    expires_at: str


def issue_token(user_id: int, *, user_agent: str = "", client_ip: str = "") -> str:
    """绑定一个新的可信设备，返回明文 token（仅此一次）。"""
    cfg = get_config().auth.session
    days = max(1, int(cfg.trusted_device_days))
    token = secrets.token_urlsafe(32)
    token_hash = _hash(token)
    expires = (datetime.now() + timedelta(days=days)).isoformat(timespec="seconds")
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO trusted_devices"
                "(user_id, device_token_hash, user_agent, client_ip, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, token_hash, (user_agent or "")[:256], client_ip or "", now_iso(), expires),
            )
            conn.commit()
    except sqlite3.Error as exc:
        logger.warning("trusted device issue_token failed: %s", exc)
    return token


def is_trusted(user_id: int, token: str) -> bool:
    """登录第一步走完后调：上传 token 命中且未过期 → 可跳 MFA。"""
    if not token or not user_id:
        return False
    token_hash = _hash(token)
    now = now_iso()
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT id, expires_at FROM trusted_devices "
                "WHERE user_id=? AND device_token_hash=?",
                (user_id, token_hash),
            ).fetchone()
            if row is None:
                return False
            if str(row["expires_at"]) < now:
                conn.execute(
                    "DELETE FROM trusted_devices WHERE id=?", (int(row["id"]),)
                )
                conn.commit()
                return False
            return True
    except sqlite3.Error as exc:
        logger.warning("trusted device is_trusted failed: %s", exc)
        return False


def list_devices(user_id: int) -> List[TrustedDevice]:
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, user_id, user_agent, client_ip, created_at, expires_at "
                "FROM trusted_devices WHERE user_id=? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("trusted device list failed: %s", exc)
        return []
    return [
        TrustedDevice(
            id=int(r["id"]),
            user_id=int(r["user_id"]),
            user_agent=str(r["user_agent"] or ""),
            client_ip=str(r["client_ip"] or ""),
            created_at=str(r["created_at"] or ""),
            expires_at=str(r["expires_at"] or ""),
        )
        for r in rows
    ]


def revoke(user_id: int, device_id: int) -> bool:
    try:
        with get_db() as conn:
            cur = conn.execute(
                "DELETE FROM trusted_devices WHERE id=? AND user_id=?",
                (device_id, user_id),
            )
            conn.commit()
            return (cur.rowcount or 0) > 0
    except sqlite3.Error as exc:
        logger.warning("trusted device revoke failed: %s", exc)
        return False


def revoke_all_for_user(user_id: int) -> int:
    try:
        with get_db() as conn:
            cur = conn.execute("DELETE FROM trusted_devices WHERE user_id=?", (user_id,))
            conn.commit()
            return cur.rowcount or 0
    except sqlite3.Error as exc:
        logger.warning("trusted device revoke_all_for_user failed: %s", exc)
        return 0


def cleanup_expired() -> int:
    try:
        with get_db() as conn:
            cur = conn.execute(
                "DELETE FROM trusted_devices WHERE expires_at<?", (now_iso(),)
            )
            conn.commit()
            return cur.rowcount or 0
    except sqlite3.Error as exc:
        logger.warning("trusted device cleanup_expired failed: %s", exc)
        return 0
