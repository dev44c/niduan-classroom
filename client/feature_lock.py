"""
功能互斥锁（双连接共存防冲突）。

学生端可能同时连着 remote（云端）和 local（局域网老师机）两条服务端连接。
对于互斥型功能（同时只能有一个会话），需要防止两端同时下发冲突命令。

策略：
- 先到先得：第一个 acquire 成功的 origin 占有该功能
- 本地优先：如果 local 端 force_acquire，会踢掉当前持有者（remote）
- 任一连接断开：自动释放该 origin 持有的所有锁

互斥功能集合通过 (module, action) → feature_name 映射定义。
任何不在映射中的命令视为非互斥（无锁判定）。

被踢/被拒时返回 dict 错误响应，由 _handle_command 直接回给请求方。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger("client.feature_lock")

# ---- 互斥功能映射 -----------------------------------------------------------
# (module, action) → feature_name
# - acquire 类动作：在执行前 try_acquire，失败则拒绝
# - release 类动作：执行完成后 release（提前 release 也允许）

# 启动 / 进入态：执行前需要 acquire
ACQUIRE_ACTIONS: dict[tuple[str, str], str] = {
    # 屏幕广播（JPEG / WebRTC 共享同一个 feature）
    ("screenbroadcast", "start"): "screenbroadcast",
    ("screenbroadcast_webrtc", "start"): "screenbroadcast",
    # 远程桌面
    ("remotedesktop_webrtc", "start"): "remotedesktop",
    ("remotedesktop_vnc", "start"): "remotedesktop",
    # 课堂锁屏 / 输入锁 / 桌面锁 / 热键屏蔽
    ("classroom", "lock_screen"): "classroom.lock_screen",
    ("classroom", "input_lock"): "classroom.input_lock",
    ("classroom", "lock_desktop"): "classroom.desktop_lock",
    ("classroom", "block_hotkeys"): "classroom.hotkey_block",
    # 互动弹窗
    ("classroom", "interaction_show"): "classroom.interaction",
    ("classroom", "show_interaction"): "classroom.interaction",
    ("classroom", "rollcall_start"): "classroom.interaction",
}

# 结束 / 退出态：执行后释放锁
RELEASE_ACTIONS: dict[tuple[str, str], str] = {
    ("screenbroadcast", "stop"): "screenbroadcast",
    ("screenbroadcast_webrtc", "stop"): "screenbroadcast",
    ("remotedesktop_webrtc", "stop"): "remotedesktop",
    ("remotedesktop_vnc", "stop"): "remotedesktop",
    ("classroom", "unlock_screen"): "classroom.lock_screen",
    ("classroom", "input_unlock"): "classroom.input_lock",
    ("classroom", "unlock_desktop"): "classroom.desktop_lock",
    ("classroom", "unblock_hotkeys"): "classroom.hotkey_block",
    ("classroom", "interaction_hide"): "classroom.interaction",
    ("classroom", "hide_interaction"): "classroom.interaction",
    ("classroom", "rollcall_stop"): "classroom.interaction",
}


def lookup(module: str, action: str) -> tuple[Optional[str], str]:
    """返回 (feature_name, kind)，kind 为 'acquire' / 'release' / 'none'。"""
    key = (module or "", action or "")
    if key in ACQUIRE_ACTIONS:
        return ACQUIRE_ACTIONS[key], "acquire"
    if key in RELEASE_ACTIONS:
        return RELEASE_ACTIONS[key], "release"
    return None, "none"


class FeatureLock:
    def __init__(self):
        self._lock = threading.RLock()
        # feature_name -> {"owner": origin, "since": ts}
        self._owners: dict[str, dict] = {}
        self._on_change: Optional[Callable[[dict], None]] = None

    def set_on_change(self, cb: Callable[[dict], None]) -> None:
        self._on_change = cb

    def _notify(self) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(self.snapshot())
        except Exception as exc:
            logger.debug("on_change 回调失败: %s", exc)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                feat: {"owner": meta["owner"], "since": meta["since"]}
                for feat, meta in self._owners.items()
            }

    def get_owner(self, feature: str) -> Optional[str]:
        with self._lock:
            entry = self._owners.get(feature)
            return entry["owner"] if entry else None

    def try_acquire(self, feature: str, origin: str) -> tuple[bool, Optional[str]]:
        """普通 acquire：若已被他人占用则失败。返回 (ok, current_owner)"""
        with self._lock:
            cur = self._owners.get(feature)
            if cur is None:
                self._owners[feature] = {"owner": origin, "since": time.time()}
                logger.info("feature %s acquired by %s", feature, origin)
                self._notify()
                return True, origin
            if cur["owner"] == origin:
                # 同源重复 acquire 视为幂等成功
                return True, origin
            return False, cur["owner"]

    def force_acquire(self, feature: str, origin: str) -> tuple[bool, Optional[str]]:
        """强制 acquire（本地端的抢占语义）。返回 (ok, previous_owner)"""
        with self._lock:
            cur = self._owners.get(feature)
            prev = cur["owner"] if cur else None
            self._owners[feature] = {"owner": origin, "since": time.time()}
            if prev and prev != origin:
                logger.warning("feature %s preempted: %s -> %s", feature, prev, origin)
            else:
                logger.info("feature %s acquired by %s (force)", feature, origin)
            self._notify()
            return True, prev

    def apply_guarded(self, feature: str, origin: str, guard, effects) -> bool:
        """Linearize validation, ownership and effects; no delayed owner-only release."""
        with self._lock:
            current = self._owners.get(feature)
            if origin not in ('local', 'remote') or (current and current['owner'] != origin and origin != 'local'):
                return False
            if not guard():
                return False
            # This opaque lease belongs only to this application. On partial
            # failure keep factual ownership; never undo a newer/reentrant lease.
            self._owners[feature] = {'owner':origin, 'since':time.time(), 'lease':object()}
            try:
                effects()
            finally:
                self._notify()
            return True

    def release(self, feature: str, origin: str) -> bool:
        with self._lock:
            cur = self._owners.get(feature)
            if cur is None:
                return False
            if cur["owner"] != origin:
                # 释放者不是当前持有者：拒绝释放（幂等）
                return False
            del self._owners[feature]
            logger.info("feature %s released by %s", feature, origin)
            self._notify()
            return True

    def release_all(self, origin: str) -> list[str]:
        """连接断开时调用，释放该 origin 持有的所有锁。"""
        released: list[str] = []
        with self._lock:
            for feat, meta in list(self._owners.items()):
                if meta["owner"] == origin:
                    del self._owners[feat]
                    released.append(feat)
        if released:
            logger.info("origin=%s 释放所有锁: %s", origin, released)
            self._notify()
        return released


_singleton: Optional[FeatureLock] = None


def get_lock() -> FeatureLock:
    global _singleton
    if _singleton is None:
        _singleton = FeatureLock()
    return _singleton


def reject_response(feature: str, current_owner: str) -> dict:
    return {
        "ok": False,
        "error": "feature_locked",
        "feature": feature,
        "current_owner": current_owner,
        "message": f"功能 {feature} 当前由 {current_owner} 端占用",
    }
