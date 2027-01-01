"""实时统计聚合 —— 内存计数器 + 定期持久化到 stats_hourly / stats_daily

用法
----
1. 请求处理路径调用 bump(domain, blocked)
2. 后台任务每 N 秒把内存计数器写入 DB 并清零
3. 查询 top 域名时直接 DB 聚合 SQL
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime

from .. import db

logger = logging.getLogger("netguard.audit.stats")

_PERSIST_INTERVAL_SEC = 30


class Stats:
    def __init__(self) -> None:
        # (bucket, domain) → [queries, blocked]
        self._hourly: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        self._daily: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

    def bump(self, domain: str, blocked: bool) -> None:
        if not domain:
            return
        now = datetime.now()
        hour = now.strftime("%Y-%m-%dT%H")
        day = now.strftime("%Y-%m-%d")
        h_key = (hour, domain)
        d_key = (day, domain)
        self._hourly[h_key][0] += 1
        self._daily[d_key][0] += 1
        if blocked:
            self._hourly[h_key][1] += 1
            self._daily[d_key][1] += 1

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._persist_loop(), name="netguard.audit.stats")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self._persist_once()

    async def _persist_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=_PERSIST_INTERVAL_SEC)
            except asyncio.TimeoutError:
                pass
            await self._persist_once()

    async def _persist_once(self) -> None:
        async with self._lock:
            hourly = self._hourly
            daily = self._daily
            self._hourly = defaultdict(lambda: [0, 0])
            self._daily = defaultdict(lambda: [0, 0])
        if not hourly and not daily:
            return
        try:
            await asyncio.to_thread(_persist, hourly, daily)
        except Exception as e:
            logger.warning("stats persist failed: %s", e)


def _persist(
    hourly: dict[tuple[str, str], list[int]],
    daily: dict[tuple[str, str], list[int]],
) -> None:
    with db.get_conn() as conn:
        conn.execute("BEGIN")
        try:
            for (bucket, domain), (queries, blocked) in hourly.items():
                conn.execute(
                    "INSERT INTO stats_hourly(hour_bucket, domain, queries, blocked) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(hour_bucket, domain) DO UPDATE SET "
                    "queries = queries + excluded.queries, "
                    "blocked = blocked + excluded.blocked",
                    (bucket, domain, queries, blocked),
                )
            for (bucket, domain), (queries, blocked) in daily.items():
                conn.execute(
                    "INSERT INTO stats_daily(day_bucket, domain, queries, blocked) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(day_bucket, domain) DO UPDATE SET "
                    "queries = queries + excluded.queries, "
                    "blocked = blocked + excluded.blocked",
                    (bucket, domain, queries, blocked),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


_default_stats: Stats | None = None


def get_stats() -> Stats:
    global _default_stats
    if _default_stats is None:
        _default_stats = Stats()
    return _default_stats


# ---------------------------------------------------------------------------
# 查询 API
# ---------------------------------------------------------------------------
def query_top_domains(limit: int = 20, since_hours: int = 24, blocked_only: bool = False) -> list[dict]:
    sql = (
        "SELECT domain, SUM(queries) AS q, SUM(blocked) AS b "
        "FROM stats_hourly "
        "WHERE hour_bucket >= strftime('%Y-%m-%dT%H', datetime('now', ?)) "
    )
    params: list = [f"-{int(since_hours)} hours"]
    if blocked_only:
        sql += "AND blocked > 0 "
    sql += "GROUP BY domain ORDER BY " + ("b" if blocked_only else "q") + " DESC LIMIT ?"
    params.append(int(limit))
    with db.get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"domain": r[0], "queries": r[1], "blocked": r[2]} for r in rows]


def query_hourly(since_hours: int = 24) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT hour_bucket, SUM(queries), SUM(blocked) FROM stats_hourly "
            "WHERE hour_bucket >= strftime('%Y-%m-%dT%H', datetime('now', ?)) "
            "GROUP BY hour_bucket ORDER BY hour_bucket",
            (f"-{int(since_hours)} hours",),
        ).fetchall()
    return [{"hour": r[0], "queries": r[1], "blocked": r[2]} for r in rows]


def query_daily(since_days: int = 7) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT day_bucket, SUM(queries), SUM(blocked) FROM stats_daily "
            "WHERE day_bucket >= strftime('%Y-%m-%d', datetime('now', ?)) "
            "GROUP BY day_bucket ORDER BY day_bucket",
            (f"-{int(since_days)} days",),
        ).fetchall()
    return [{"day": r[0], "queries": r[1], "blocked": r[2]} for r in rows]


def query_summary(since_hours: int = 24) -> dict:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT SUM(queries), SUM(blocked) FROM stats_hourly "
            "WHERE hour_bucket >= strftime('%Y-%m-%dT%H', datetime('now', ?))",
            (f"-{int(since_hours)} hours",),
        ).fetchone()
    total = int(row[0] or 0)
    blocked = int(row[1] or 0)
    return {
        "total": total,
        "blocked": blocked,
        "passed": total - blocked,
        "block_rate": round(100 * blocked / total, 2) if total > 0 else 0.0,
    }
