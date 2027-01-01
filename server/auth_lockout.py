"""登录失败锁定与 IP 限流。

设计：
- 每次登录失败（密码错 / MFA 错 / 用户不存在）都通过 ``record_failure`` 写入
  ``login_failures`` 表，记录 (username, client_ip, failed_at, reason)。
- 登录端点在调用 ``authenticate_user`` 之前先调 ``check_locked``：
  * 该用户在 user_window_minutes 内失败次数 ≥ user_max_failures
    → 拒绝登录到 user_lockout_minutes 之后。
  * 同一 client_ip 在 ip_window_minutes 内失败次数 ≥ ip_max_failures
    → 拒绝该 IP 任何登录到 ip_block_minutes 之后。
- 登录成功要 ``clear_failures_for_user``，避免一次正常登录被历史失败拖累。
- 后台周期任务 ``cleanup_old_failures`` 按 retention_days 清理老记录。

Passkey 登录走的是非对称密码学，本质不受密码爆破威胁；调用方决定是否对
Passkey 失败也计入 —— 默认不计（避免攻击者用错误的 credential_id 把合法
用户锁住）。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from .config import get_config
from .db.models import get_db

logger = logging.getLogger(__name__)


@dataclass
class LockoutStatus:
    locked: bool
    reason: str = ""              # "user" | "ip" | ""
    retry_after_sec: int = 0      # 距离解锁还有多少秒
    detail: str = ""              # 给前端展示的中文说明


def _now() -> datetime:
    return datetime.now()


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def record_failure(username: str, client_ip: str, reason: str = "bad_password") -> None:
    """记录一次登录失败。

    ``username`` 可空（例如用户名都没传），``client_ip`` 拿到啥写啥，
    没拿到就写空串；空串与空串不会被同 IP 限流锁定（条件里要求 client_ip!=''）。
    """
    cfg = get_config().auth.lockout
    if not cfg.enabled:
        return
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO login_failures(username, client_ip, failed_at, reason) "
                "VALUES (?, ?, ?, ?)",
                (username or "", client_ip or "", _iso(_now()), reason or ""),
            )
            conn.commit()
    except (sqlite3.Error, RuntimeError) as exc:
        # RuntimeError: DB 尚未初始化（典型于单元测试），失败开放
        logger.warning("record_failure failed: %s", exc)


def clear_failures_for_user(username: str) -> None:
    """登录成功后清除该用户的失败记录（IP 维度的不清）。"""
    if not username:
        return
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM login_failures WHERE username=?", (username,))
            conn.commit()
    except (sqlite3.Error, RuntimeError) as exc:
        logger.warning("clear_failures_for_user failed: %s", exc)


def _count_failures(
    conn: sqlite3.Connection, where: str, params: tuple, since: datetime
) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) AS c FROM login_failures WHERE {where} AND failed_at>=?",
        (*params, _iso(since)),
    ).fetchone()
    return int(row["c"] if row else 0)


def _last_failure_at(
    conn: sqlite3.Connection, where: str, params: tuple, since: datetime
) -> Optional[datetime]:
    row = conn.execute(
        f"SELECT MAX(failed_at) AS m FROM login_failures WHERE {where} AND failed_at>=?",
        (*params, _iso(since)),
    ).fetchone()
    if not row or not row["m"]:
        return None
    try:
        return datetime.fromisoformat(str(row["m"]))
    except ValueError:
        return None


def check_locked(username: str, client_ip: str) -> LockoutStatus:
    """登录前调：返回当前用户/IP 是否被锁。"""
    cfg = get_config().auth.lockout
    if not cfg.enabled:
        return LockoutStatus(locked=False)

    now = _now()
    try:
        with get_db() as conn:
            # 1) 用户维度
            if username:
                window_start = now - timedelta(minutes=cfg.user_window_minutes)
                count = _count_failures(
                    conn, "username=?", (username,), window_start
                )
                if count >= cfg.user_max_failures:
                    last = _last_failure_at(
                        conn, "username=?", (username,), window_start
                    )
                    if last is not None:
                        unlock_at = last + timedelta(minutes=cfg.user_lockout_minutes)
                        if unlock_at > now:
                            retry = int((unlock_at - now).total_seconds())
                            return LockoutStatus(
                                locked=True,
                                reason="user",
                                retry_after_sec=retry,
                                detail=f"账号已被临时锁定，请 {retry // 60 + 1} 分钟后再试",
                            )

            # 2) IP 维度（仅当 IP 非空时）
            if client_ip:
                window_start = now - timedelta(minutes=cfg.ip_window_minutes)
                count = _count_failures(
                    conn, "client_ip=?", (client_ip,), window_start
                )
                if count >= cfg.ip_max_failures:
                    last = _last_failure_at(
                        conn, "client_ip=?", (client_ip,), window_start
                    )
                    if last is not None:
                        unlock_at = last + timedelta(minutes=cfg.ip_block_minutes)
                        if unlock_at > now:
                            retry = int((unlock_at - now).total_seconds())
                            return LockoutStatus(
                                locked=True,
                                reason="ip",
                                retry_after_sec=retry,
                                detail=f"来源 IP 触发风控，请 {retry // 60 + 1} 分钟后再试",
                            )
    except (sqlite3.Error, RuntimeError) as exc:
        logger.warning("check_locked failed: %s", exc)

    return LockoutStatus(locked=False)


def cleanup_old_failures() -> int:
    """周期清理：删除 retention_days 之前的失败记录，返回删除的行数。"""
    cfg = get_config().auth.lockout
    threshold = _now() - timedelta(days=max(1, cfg.retention_days))
    try:
        with get_db() as conn:
            cur = conn.execute(
                "DELETE FROM login_failures WHERE failed_at<?", (_iso(threshold),)
            )
            conn.commit()
            return cur.rowcount or 0
    except sqlite3.Error as exc:
        logger.warning("cleanup_old_failures failed: %s", exc)
        return 0


def get_client_ip(request) -> str:
    """从 FastAPI Request 抽取客户端 IP（优先 X-Forwarded-For，回退 client.host）。"""
    if request is None:
        return ""
    try:
        # 反代场景：取 XFF 的第一个；没有反代时 client.host 就是真实 IP
        xff = request.headers.get("x-forwarded-for", "") or ""
        if xff:
            return xff.split(",")[0].strip()
        client = getattr(request, "client", None)
        if client is not None:
            return getattr(client, "host", "") or ""
    except Exception:
        pass
    return ""
