"""netguard v2 · 规则引擎子包(Phase 3 实现)

规划
----
- ``engine.py``  哈希索引(精确域名)+ 通配符 + 正则,O(1) 精确匹配
- ``loader.py``  版本化热加载(只在 rules_version 变化时重建索引)
- ``matcher.py`` 单条规则编译与匹配
"""
