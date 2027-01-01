"""文件下发/作业回收的短期 token 管理（内存存储）。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import threading
from dataclasses import dataclass
from typing import Optional


def make_relay_download_token(session_key: str, file_id: str, ttl_sec: float) -> str:
    """生成下游从 relay 客户端拉取文件的鉴权 token。

    无状态 HMAC（relay 用同一 session_key 本地校验，不回连服务器）。格式与算法必须
    与 ``client/modules/p2p_relay.py`` 的 ``make_relay_token`` / ``_validate_token`` 完全一致：

        exp = int(now + ttl)
        token = "<exp>.<HMAC-SHA256(session_key, '<file_id>|<exp>')>"
    """
    exp = int(time.time()) + int(ttl_sec)
    msg = f"{file_id}|{exp}".encode("utf-8")
    sig = hmac.new(str(session_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


@dataclass(frozen=True)
class FileTransferToken:
    token: str
    purpose: str  # "download" | "upload"
    device_id: str
    file_id: str = ""
    collection: str = ""
    expires_at: float = 0.0

    def expired(self, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else float(now)
        return self.expires_at > 0 and ts >= float(self.expires_at)


class FileTransferTokenStore:
    """
    简单 token store（进程内内存）。
    - 用于 client 通过 HTTP 下载/上传时的鉴权
    - token 通过 WebSocket 下发给指定设备
    - 服务端重启会丢失 token（MVP 可接受；教师可重新下发/回收）
    """

    def __init__(self, *, max_tokens: int = 5000, purge_grace_sec: float = 0.0):
        self._max_tokens = max(100, int(max_tokens))
        self._purge_grace_sec = max(0.0, float(purge_grace_sec))
        self._lock = threading.Lock()
        self._items: dict[str, FileTransferToken] = {}

    def configure(self, *, max_tokens: int) -> None:
        with self._lock:
            self._max_tokens = max(100, int(max_tokens))
            self._cleanup_locked(time.time())

    def _cleanup_locked(self, now: float) -> None:
        grace = self._purge_grace_sec
        expired_keys = [
            k for k, v in self._items.items()
            if v.expires_at > 0 and now >= float(v.expires_at) + grace
        ]
        for k in expired_keys:
            self._items.pop(k, None)
        # 防止异常增长：超过上限时，优先丢弃最早过期的
        overflow = len(self._items) - int(self._max_tokens)
        if overflow <= 0:
            return
        victims = sorted(self._items.items(), key=lambda kv: float(kv[1].expires_at or 0.0))[:overflow]
        for k, _v in victims:
            self._items.pop(k, None)

    def issue_download_token(self, *, device_id: str, file_id: str, ttl_sec: float) -> str:
        if not device_id or not file_id:
            raise ValueError("device_id/file_id required")
        ttl = max(1.0, float(ttl_sec))
        token = secrets.token_urlsafe(32)
        now = time.time()
        item = FileTransferToken(
            token=token,
            purpose="download",
            device_id=str(device_id),
            file_id=str(file_id),
            expires_at=now + ttl,
        )
        with self._lock:
            self._cleanup_locked(now)
            self._items[token] = item
        return token

    def issue_upload_token(self, *, device_id: str, collection: str, ttl_sec: float) -> str:
        if not device_id or not collection:
            raise ValueError("device_id/collection required")
        ttl = max(1.0, float(ttl_sec))
        token = secrets.token_urlsafe(32)
        now = time.time()
        item = FileTransferToken(
            token=token,
            purpose="upload",
            device_id=str(device_id),
            collection=str(collection),
            expires_at=now + ttl,
        )
        with self._lock:
            self._cleanup_locked(now)
            self._items[token] = item
        return token

    def revoke(self, token: str) -> None:
        if not token:
            return
        with self._lock:
            self._items.pop(token, None)

    def validate(self, *, token: str, purpose: str, consume: bool = False,
                 allow_expired_within_sec: float = 0.0) -> Optional[FileTransferToken]:
        """验证 token。allow_expired_within_sec>0 时,过期但在该宽限窗内的 token
        对本次调用仍视为有效(用于换发新 token,不用于下载)。"""
        if not token:
            return None
        now = time.time()
        with self._lock:
            self._cleanup_locked(now)
            item = self._items.get(token)
            if item is None:
                return None
            if item.expired(now):
                within = (allow_expired_within_sec > 0 and item.expires_at > 0
                          and now < float(item.expires_at) + float(allow_expired_within_sec))
                if not within:
                    # Only physically remove if beyond purge_grace; otherwise keep for future refresh
                    if item.expires_at > 0 and now >= float(item.expires_at) + self._purge_grace_sec:
                        self._items.pop(token, None)
                    return None
            if str(item.purpose) != str(purpose):
                return None
            if consume:
                self._items.pop(token, None)
            return item

    def consume(self, *, token: str, purpose: str) -> Optional[FileTransferToken]:
        """兼容旧调用：验证并消费 token。"""
        return self.validate(token=token, purpose=purpose, consume=True)


# 全局单例
file_transfer_tokens = FileTransferTokenStore()
