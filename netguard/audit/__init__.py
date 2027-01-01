"""netguard v2 · 审计 + 统计子包(Phase 6 实现)

规划
----
- ``logger.py`` 异步批量写入审计日志(队列 + 定时刷新)
- ``stats.py``  实时聚合到内存,定期持久化到 stats_hourly / stats_daily
"""
