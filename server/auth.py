"""JWT 认证模块"""
import time
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
import hmac
import hashlib
import base64
import json
import logging

from fastapi import HTTPException, Depends, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from .config import get_config
from .db import get_user_by_id, get_user_by_username, verify_password, User
from .db.aio import run_db

from community_wire import (
    generate_challenge,
    verify_challenge_response,
)

security = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


def create_jwt_token(
    payload: dict,
    secret: str,
    expire_hours: int = 24,
    expire_seconds: Optional[int] = None,
) -> str:
    """创建 JWT Token

    优先使用 ``expire_seconds`` 设置过期（用于 MFA 中间态 token 等短期场景），
    否则按 ``expire_hours`` 计算。
    """
    header = {"alg": "HS256", "typ": "JWT"}
    payload = payload.copy()
    if expire_seconds is not None:
        payload["exp"] = int(time.time()) + int(expire_seconds)
    else:
        payload["exp"] = int(time.time()) + expire_hours * 3600

    def b64encode(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    header_b64 = b64encode(header)
    payload_b64 = b64encode(payload)

    signature = hmac.new(
        secret.encode(),
        f"{header_b64}.{payload_b64}".encode(),
        hashlib.sha256
    ).digest()
    signature_b64 = base64.urlsafe_b64encode(signature).decode().rstrip("=")

    return f"{header_b64}.{payload_b64}.{signature_b64}"


def verify_jwt_token(token: str, secret: str) -> Optional[dict]:
    """验证 JWT Token"""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None

        header_b64, payload_b64, signature_b64 = parts

        # 补齐 base64 padding
        def pad(s):
            return s + "=" * (4 - len(s) % 4) if len(s) % 4 else s

        # 验证签名
        expected_sig = hmac.new(
            secret.encode(),
            f"{header_b64}.{payload_b64}".encode(),
            hashlib.sha256
        ).digest()
        expected_sig_b64 = base64.urlsafe_b64encode(expected_sig).decode().rstrip("=")

        if not hmac.compare_digest(signature_b64, expected_sig_b64):
            return None

        # 解析 payload
        payload = json.loads(base64.urlsafe_b64decode(pad(payload_b64)))

        # 检查过期
        if payload.get("exp", 0) < time.time():
            return None

        return payload
    except Exception:
        return None


def authenticate_user(username: str, password: str) -> Optional[User]:
    """验证用户登录"""
    user = get_user_by_username(username)
    if user is None:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def create_access_token(
    user: User,
    *,
    client_ip: str = "",
    user_agent: str = "",
    extra_claims: Optional[dict] = None,
) -> Tuple[str, str]:
    """为用户创建访问 Token，并注册到 active_sessions（如果启用 jti）。

    返回 (token, jti)。``jti`` 上层不强求保存（除非要立刻吊销）。
    """
    config = get_config()
    jti = secrets.token_urlsafe(16)
    expire_hours = int(config.auth.token_expire_hours)
    payload = {
        "sub": user.username,
        "role": user.role,
        "user_id": user.id,
        "jti": jti,
        # 用于前端提示（例如强制修改默认管理员密码）
        "must_change_password": bool(getattr(user, "must_change_password", 0)),
    }
    if extra_claims:
        payload.update(extra_claims)
    token = create_jwt_token(payload, config.auth.jwt_secret, expire_hours)

    # 注册会话（仅在 jti_enabled 时落地）
    try:
        from . import auth_sessions
        exp_iso = datetime.fromtimestamp(
            time.time() + expire_hours * 3600, tz=timezone.utc
        ).isoformat(timespec="seconds")
        auth_sessions.register_session(
            jti=jti,
            user_id=int(user.id),
            expires_at_iso=exp_iso,
            client_ip=client_ip,
            user_agent=user_agent,
        )
    except Exception as exc:  # 不阻断登录流程
        logger.warning("register_session failed: %s", exc)
    return token, jti


async def get_current_user(credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
                           request: Request = None) -> dict:
    """获取当前登录用户（依赖注入）"""
    config = get_config()
    if credentials is None:
        logger.info("auth failed: missing bearer token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not credentials.credentials:
        logger.info("auth failed: empty bearer token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    payload = verify_jwt_token(token, config.auth.jwt_secret)

    if payload is None:
        logger.info("auth failed: invalid or expired token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效或过期的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Access tokens issued before purpose was explicit remain valid; MFA tokens
    # share the signing key but must only enter their dedicated exchange flow.
    if "purpose" in payload and payload["purpose"] != "access":
        logger.info("auth failed: unsupported token purpose")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Bind to the signed stable ID. A renamed/reused username is never authority.
    # bool is an int subclass, so require the exact JSON integer type.
    user_id = payload.get("user_id")
    if type(user_id) is not int or user_id <= 0:
        logger.warning("auth failed: token missing valid user ID")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await run_db(get_user_by_id, user_id)
    if user is None:
        # 用户已被删除或数据库被重置，视为未登录
        logger.info("auth failed: token user not found user_id=%s", user_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的用户",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 覆盖关键字段（仍保留 exp 等 JWT 字段）
    payload["sub"] = user.username
    payload["role"] = user.role
    payload["user_id"] = user.id
    payload["must_change_password"] = bool(getattr(user, "must_change_password", 0))

    # 吊销列表检查（仅在 jti_enabled 时；mfa 中间态 token 不走这里——它有 purpose=mfa）
    try:
        from . import auth_sessions
        jti = str(payload.get("jti") or "")
        if jti and await run_db(auth_sessions.is_revoked, jti):
            logger.info("auth failed: jti revoked user_id=%s jti=%s", user_id, jti)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="会话已被注销，请重新登录",
                headers={"WWW-Authenticate": "Bearer"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("session revocation check failed: %s", exc)

    return payload


async def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    request: Request = None,
) -> Optional[dict]:
    """宽容版当前用户提取：无 token / 无效 token → None（不抛 401）。

    专供 ``license_guard.require_feature`` 这类"匿名端点也复用"的依赖叠加
    按账号授权检查：端点自身的认证依赖（require_password_changed 等）仍然
    负责拒绝未登录请求，这里绝不代替它做认证。
    """
    if credentials is None or not credentials.credentials:
        return None
    try:
        return await get_current_user(credentials, request)
    except HTTPException:
        return None


async def require_password_changed(current_user: dict = Depends(get_current_user)) -> dict:
    """强制用户先完成改密后再访问受保护功能。"""
    if bool(current_user.get("must_change_password", False)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="检测到默认/初始管理员密码仍在使用，请先前往“系统设置”修改密码",
        )
    return current_user


def verify_device_key(client_key: str) -> bool:
    """验证学生端连接密钥"""
    config = get_config()
    return hmac.compare_digest(client_key, config.server.secret_key)
