"""DNS 响应缓存 —— 有界 LRU + TTL 过期

设计要点:
- 容量硬上限(默认 20000 条), 满则淘汰最久未访问项, 不会无界增长
- 每条记录携带绝对过期时间, 访问时检查 TTL
- asyncio 环境下用 asyncio.Lock 保护(单事件循环,实际竞争少, Lock 轻量)
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass

from ..config import DNS_CACHE_MAX_ENTRIES, DNS_CACHE_DEFAULT_TTL


@dataclass
class CacheEntry:
    payload: bytes         # 已编码的 DNS 响应包
    expires_at: float      # 绝对时间戳


class DNSCache:
    """按 (qname, qtype) 缓存 DNS 响应包。"""

    def __init__(self, max_entries: int = DNS_CACHE_MAX_ENTRIES) -> None:
        self._max = int(max_entries)
        self._store: OrderedDict[tuple[str, int], CacheEntry] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, qname: str, qtype: int) -> bytes | None:
        key = (qname.lower().rstrip("."), int(qtype))
        now = time.time()
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._store.pop(key, None)
                return None
            self._store.move_to_end(key)
            return entry.payload

    async def put(self, qname: str, qtype: int, payload: bytes, ttl: int | None = None) -> None:
        key = (qname.lower().rstrip("."), int(qtype))
        if ttl is None or ttl <= 0:
            ttl = DNS_CACHE_DEFAULT_TTL
        expires_at = time.time() + ttl
        async with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = CacheEntry(payload=payload, expires_at=expires_at)
            while len(self._store) > self._max:
                self._store.popitem(last=False)

    async def invalidate_all(self) -> None:
        async with self._lock:
            self._store.clear()

    def stats(self) -> dict:
        return {"size": len(self._store), "max": self._max}
