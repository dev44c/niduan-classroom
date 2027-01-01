"""短期 ``mfa_token``：用户输完密码 → 拿到此 token → 调 /mfa/verify 兑换正式 JWT。

签发：``issue_mfa_token(user_id, username)``。
校验：``consume_mfa_token(token)`` 返回 ``(user_id, username)`` 或 None。

不存库：单次使用语义靠 ``purpose='mfa'`` claim + 一个进程内已消费集合。
TTL 在 ``auth.mfa.mfa_token_ttl_sec``（默认 5 分钟）。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Optional, Tuple

from .auth import create_jwt_token, verify_jwt_token
from .config import get_config


# 已消费的 jti 集合（进程内），TTL 时间到自然过期就不需要再记
_CONSUMED: dict[str, float] = {}
_LOCK = threading.Lock()


def _gc() -> None:
    now = time.time()
    expired = [k for k, exp in _CONSUMED.items() if exp < now]
    for k in expired:
        _CONSUMED.pop(k, None)


def issue_mfa_token(user_id: int, username: str, remember_device: bool = False) -> Tuple[str, int]:
    """返回 (token, ttl_sec)。"""
    cfg = get_config()
    ttl = max(60, int(cfg.auth.mfa.mfa_token_ttl_sec))
    jti = secrets.token_urlsafe(16)
    payload = {
        "purpose": "mfa",
        "sub": username,
        "user_id": user_id,
        "jti": jti,
        "remember_device": bool(remember_device),
    }
    token = create_jwt_token(payload, cfg.auth.jwt_secret, expire_seconds=ttl)
    return token, ttl


def consume_mfa_token(token: str) -> Optional[dict]:
    """单次消费：验签 + 检查 purpose + 拒绝重复消费。

    成功返回 payload；失败返回 None。
    """
    cfg = get_config()
    payload = verify_jwt_token(token, cfg.auth.jwt_secret)
    if not payload:
        return None
    if payload.get("purpose") != "mfa":
        return None
    jti = str(payload.get("jti") or "")
    if not jti:
        return None
    with _LOCK:
        _gc()
        if jti in _CONSUMED:
            return None
        # 标记消费，过期时间用 token 本身的 exp + 一点宽限
        _CONSUMED[jti] = float(payload.get("exp") or 0) + 60
    return payload


def peek_mfa_token(token: str) -> Optional[dict]:
    """只验签不消费（用于查询 token 对应的用户信息，调试/重发）。"""
    cfg = get_config()
    payload = verify_jwt_token(token, cfg.auth.jwt_secret)
    if not payload:
        return None
    if payload.get("purpose") != "mfa":
        return None
    return payload
