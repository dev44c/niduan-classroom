"""netguard v2 · DNS 子包(Phase 3 实现)

规划
----
- ``server.py``   asyncio DNS 服务器(监听 127.0.0.1:53)
- ``upstream.py`` DoH + UDP 并发上游(fastest-first)
- ``cache.py``    带容量上限的 LRU + 正确 TTL 过期
"""
