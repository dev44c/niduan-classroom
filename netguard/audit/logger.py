"""异步审计日志 —— 队列 + 批量落盘 + TTL 清理

不会阻塞请求处理:
- log_dns / log_http 只把字典塞进 asyncio.Queue, 立即返回
- 后台任务每 AUDIT_FLUSH_INTERVAL_SEC 或累计 AUDIT_FLUSH_BATCH_SIZE 条刷一次盘
- 定期 purge_old 清理超过保留期的旧日志
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .. import db
from ..config import (
    AUDIT_FLUSH_BATCH_SIZE,
    AUDIT_FLUSH_INTERVAL_SEC,
    AUDIT_LOG_RETENTION_DAYS,
    now_iso,
)

logger = logging.getLogger("netguard.audit")


@dataclass
class AuditEntry:
    ts: str
    kind: str                    # 'dns' / 'http'
    domain: str = ""
    url: str = ""
    title: str = ""
    matched_rule: str = ""
    matched_keyword: str = ""
    blocked: bool = False
    category: str = ""
    extras: dict[str, Any] = field(default_factory=dict)


class AuditLogger:
    """异步批量审计日志写入器(线程安全入队, 事件循环内消费)。"""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[AuditEntry] = asyncio.Queue(maxsize=50_000)
        self._flush_task: asyncio.Task | None = None
        self._purge_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        # 为不在事件循环中的调用(例如 DNS datagram 回调的同步分支)做缓冲
        self._sync_buffer: list[AuditEntry] = []
        self._sync_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------
    def log_dns(
        self,
        qname: str,
        qtype: str,
        blocked: bool = False,
        matched_rule: str = "",
        cached: bool = False,
        error: str = "",
    ) -> None:
        entry = AuditEntry(
            ts=now_iso(),
            kind="dns",
            domain=qname,
            matched_rule=matched_rule,
            blocked=blocked,
            extras={"qtype": qtype, "cached": cached, "error": error},
        )
        self._enqueue(entry)

    def log_http(
        self,
        url: str,
        domain: str,
        title: str = "",
        blocked: bool = False,
        matched_rule: str = "",
        matched_keyword: str = "",
        category: str = "",
        extras: dict[str, Any] | None = None,
    ) -> None:
        entry = AuditEntry(
            ts=now_iso(),
            kind="http",
            url=url,
            domain=domain,
            title=title,
            matched_rule=matched_rule,
            matched_keyword=matched_keyword,
            blocked=blocked,
            category=category,
            extras=dict(extras) if extras else {},
        )
        self._enqueue(entry)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._flush_task is None or self._flush_task.done():
            self._stop.clear()
            self._flush_task = asyncio.create_task(self._flush_loop(), name="netguard.audit.flush")
            self._purge_task = asyncio.create_task(self._purge_loop(), name="netguard.audit.purge")

    async def stop(self) -> None:
        self._stop.set()
        for t in (self._flush_task, self._purge_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        # 最后一次刷盘
        await self._flush_once(drain=True)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _enqueue(self, entry: AuditEntry) -> None:
        try:
            self._queue.put_nowait(entry)
        except asyncio.QueueFull:
            # 队列满 → 丢弃(保证不阻塞请求)
            pass

    async def _flush_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=AUDIT_FLUSH_INTERVAL_SEC)
            except asyncio.TimeoutError:
                pass
            await self._flush_once(drain=False)

    async def _flush_once(self, drain: bool) -> None:
        batch: list[AuditEntry] = []
        try:
            while True:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
                if not drain and len(batch) >= AUDIT_FLUSH_BATCH_SIZE:
                    break
            if not batch:
                return
            await asyncio.to_thread(_bulk_write, batch)
        except Exception as e:
            logger.warning("audit flush failed: %s", e)

    async def _purge_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=3600)  # 1h
            except asyncio.TimeoutError:
                pass
            try:
                n = await asyncio.to_thread(db.purge_old_audit, AUDIT_LOG_RETENTION_DAYS)
                if n:
                    logger.info("purged %d old audit rows", n)
            except Exception as e:
                logger.debug("purge failed: %s", e)


def _bulk_write(batch: list[AuditEntry]) -> None:
    """同步批量写入(运行在 thread pool)。"""
    rows = []
    for e in batch:
        try:
            extras = json.dumps(e.extras, ensure_ascii=False) if e.extras else "{}"
        except (TypeError, ValueError) as ex:
            logger.warning("audit extras not JSON-serializable, dropping: %r (err=%r)", e.extras, ex)
            extras = "{}"
        rows.append((
            e.ts, e.kind, e.domain, e.url, e.title,
            e.matched_rule, e.matched_keyword, 1 if e.blocked else 0, e.category, extras,
        ))
    with db.get_conn() as conn:
        conn.executemany(
            "INSERT INTO audit_log("
            "ts, kind, domain, url, title, matched_rule, matched_keyword, blocked, category, extras_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


# ---------------------------------------------------------------------------
# 单实例
# ---------------------------------------------------------------------------
_default_logger: AuditLogger | None = None


def get_audit_logger() -> AuditLogger:
    global _default_logger
    if _default_logger is None:
        _default_logger = AuditLogger()
    return _default_logger
