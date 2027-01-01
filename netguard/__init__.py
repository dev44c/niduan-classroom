"""netguard —— 全新的 AdGuard 风格网络管控模块（v2）

架构概览
--------
- ``dns/``       异步 DNS 服务器 + 多上游并发(DoH/UDP, fastest-first)
- ``rules/``    规则引擎(哈希索引+通配符+正则,版本化热加载)
- ``blockpage/`` 拦截页(aiohttp,支持 close_tab / close_browser / show_page / redirect)
- ``audit/``    异步审计日志 + 实时统计
- ``platform/`` Windows netsh / WFP 防绕过
- ``proxy/``    HTTPS MITM 代理(全异步,关键词拦截,网页内容扫描)

硬性设计约束(避免重蹈旧版覆辙)
-----------------------------
1. 全 asyncio,不使用同步阻塞 IO 和 threading pool
2. 所有连接用 ``async with`` 管理,显式 close 所有 reader/writer
3. 缓存严格有界 LRU + TTL,杜绝无界增长
4. 规则使用版本号,仅变更时才重载,避免全量 reload 阻塞
5. HTTP 超时 ≤10s,最大并发连接数硬上限
6. 非 HTML 流量流式透传,不缓冲
7. HTML 扫描上限 512KB

对外 API
--------
"""
from __future__ import annotations

__version__ = "2.0.0-dev"
__all__ = [
    "__version__",
]
