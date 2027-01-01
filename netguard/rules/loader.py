"""规则热加载器 —— 按 rules_version 增量重建索引。

策略
----
- 后台任务每 N 秒检查一次 ``settings.rules_version``
- 版本号没变 → 不动(重点: 避免旧版那种每次全量 reload 阻塞匹配)
- 版本号变了 → 从 DB 拉规则, 构造新 RuleEngine, 原子替换
- 读取端始终用 ``current()`` 拿到当前快照, 无锁, 无竞争
"""
from __future__ import annotations

import asyncio
import logging

from .. import db
from ..config import RULE_RELOAD_INTERVAL_SEC
from .engine import EMPTY_ENGINE, RuleEngine

logger = logging.getLogger("netguard.rules.loader")


class RuleLoader:
    def __init__(self, poll_interval: float = RULE_RELOAD_INTERVAL_SEC) -> None:
        self._engine: RuleEngine = EMPTY_ENGINE
        self._last_version: str = ""
        self._poll = float(poll_interval)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------
    def current(self) -> RuleEngine:
        """读取端一直调这个; 返回原子快照。"""
        return self._engine

    async def force_reload(self) -> None:
        """无视版本号强制重建(用于启动首次加载、或手动刷新)。"""
        await asyncio.to_thread(self._reload_from_db, force=True)

    async def start(self) -> None:
        """启动后台监视任务。"""
        await self.force_reload()
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._watch_loop(), name="netguard.rules.loader")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    async def _watch_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self._reload_from_db, force=False)
            except Exception as e:
                logger.warning("rule reload failed: %s", e)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll)
            except asyncio.TimeoutError:
                pass

    def _reload_from_db(self, force: bool) -> None:
        version = db.get_rules_version()
        if not force and version == self._last_version:
            return  # 无变更, 零开销
        block = db.list_enabled_block_rules()   # (pattern, path_prefix) 元组,路径黑名单感知
        allow = db.list_enabled_allow_patterns()
        keywords = db.list_enabled_keywords_detailed()
        scan = db.list_enabled_scan_rules()
        scan_all = db.get_setting("scan_all", "0") == "1"
        engine = RuleEngine.from_raw(
            block, allow, keywords, version=version, scan_patterns=scan,
            scan_all=scan_all,
        )
        # 原子替换引用(Python 单赋值是原子操作)
        self._engine = engine
        self._last_version = version
        logger.info(
            "rules reloaded: version=%s stats=%s",
            version, engine.stats(),
        )


# 模块级单实例(由 server/client 模块在启动时持有)
_default_loader: RuleLoader | None = None


def get_default_loader() -> RuleLoader:
    global _default_loader
    if _default_loader is None:
        _default_loader = RuleLoader()
    return _default_loader
