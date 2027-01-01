"""应用管控策略的客户端持久化快照（声明式版本收敛）。

服务端自 v68 起以声明式模型下发：每次策略变更递增 ``policy_version``，sync provider
在设备连接时无条件下发当前三层合并后的有效策略。客户端据此做**版本收敛**：

- 收到的 ``policy_version`` 与已应用的相同 → 跳过（避免重复查杀/启动，等价 netguard
  rules_version 不变就不 reload）。
- 版本变化 → 原子写入快照 + 触发执行。

快照持久化到磁盘，**冷启动可直接恢复**（不必等服务端下一次 sync 才有策略），
镜像 netguard 客户端"断连后用本地快照继续执行"的能力。

为何用原子 JSON 文件而非 SQLite：应用管控快照是单个小体量 blob，守护线程每轮整体
读进内存遍历，没有 netguard 规则引擎那种索引查询 / 审计日志的需求；JSON + ``os.replace``
原子替换即满足"持久化 + 原子交换 + 版本比对"三项要求，且无 schema/迁移负担。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

_log = logging.getLogger("client.classroom")

_SNAPSHOT_PATH = (
    Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    / "ClassroomControl" / "client" / "app_policy_snapshot.json"
)

_lock = threading.Lock()

_EMPTY_POLICY = {
    "policy_version": "",
    "version": "",
    "items": [],
    "keywords": [],
    "blacklist_enabled": True,
    "whitelist_enabled": False,
}


def _normalize(policy: dict) -> dict:
    """把任意来源的 policy dict 归一化成稳定结构（兼容旧 ``version`` 与新 ``policy_version``）。"""
    p = policy if isinstance(policy, dict) else {}
    version = str(p.get("policy_version") or p.get("version") or "").strip()
    raw_items = p.get("items") or []
    items = [dict(it) for it in raw_items if isinstance(it, dict)]
    raw_keywords = p.get("keywords") or []
    keywords = []
    for kw in raw_keywords:
        if isinstance(kw, dict):
            keywords.append(dict(kw))
        elif isinstance(kw, str) and kw.strip():
            keywords.append({"keyword": kw.strip(), "enabled": True})
    return {
        "policy_version": version,
        "version": version,
        "items": items,
        "keywords": keywords,
        "blacklist_enabled": bool(p.get("blacklist_enabled", True)),
        "whitelist_enabled": bool(p.get("whitelist_enabled", False)),
    }


def load_policy() -> dict:
    """从磁盘恢复上次保存的策略快照；不存在/损坏则返回空策略（不抛异常）。"""
    with _lock:
        try:
            if _SNAPSHOT_PATH.exists():
                with open(_SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                    return _normalize(json.load(f))
        except Exception:
            _log.warning("load app_policy snapshot failed; falling back to empty", exc_info=True)
        return _normalize(_EMPTY_POLICY)


def get_saved_version() -> str:
    """返回磁盘快照中已保存的 policy_version（无快照时返回空串）。"""
    snap = load_policy()
    return str(snap.get("policy_version") or snap.get("version") or "")


def save_policy(policy: dict) -> dict:
    """原子写入策略快照（temp 文件 + os.replace）。返回归一化后的策略 dict。

    写盘失败不抛异常（内存里的策略仍是权威）——只记日志，避免下发链路被磁盘问题中断。
    """
    normalized = _normalize(policy)
    with _lock:
        try:
            _SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _SNAPSHOT_PATH.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(normalized, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _SNAPSHOT_PATH)  # 原子替换
        except Exception:
            _log.warning("save app_policy snapshot failed (non-fatal)", exc_info=True)
    return normalized
