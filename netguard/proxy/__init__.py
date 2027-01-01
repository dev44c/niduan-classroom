"""netguard v2 · HTTPS MITM 代理子包(Phase 4 实现)

规划
----
- ``server.py`` 全 asyncio 代理,URL/标题/正文关键词扫描,SPA JS 注入

硬性避坑
--------
- 全 ``async with``, 所有 reader/writer 显式 close
- 非 HTML 流式透传(32KB chunk), 不缓冲整 body
- HTML 上限 512KB, 超过部分不扫描
- 上游超时 10s (不是 30s)
- 连接池最大 200 并发
- 标题缓存有界 LRU(10K 条, 120s TTL)
"""
