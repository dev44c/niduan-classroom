"""审计日志辅助方法。"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import Request

from .db import create_audit_log

logger = logging.getLogger(__name__)


def _safe_text(value: str, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def get_actor_from_user(current_user: Optional[dict]) -> str:
    if not isinstance(current_user, dict):
        return "anonymous"
    username = _safe_text(str(current_user.get("sub", "")), 64)
    return username or "anonymous"


def get_request_meta(request: Optional[Request]) -> tuple[str, str]:
    if request is None:
        return "", ""

    ip = ""
    try:
        if request.client is not None and request.client.host:
            ip = str(request.client.host)
    except Exception:
        ip = ""

    ua = ""
    try:
        ua = str(request.headers.get("user-agent", ""))
    except Exception:
        ua = ""
    return _safe_text(ip, 64), _safe_text(ua, 256)


def write_audit(
    action: str,
    result: str,
    current_user: Optional[dict] = None,
    request: Optional[Request] = None,
    device_id: str = "",
    detail: str = "",
) -> None:
    actor = get_actor_from_user(current_user)
    client_ip, user_agent = get_request_meta(request)
    try:
        create_audit_log(
            actor=actor,
            action=action,
            result=result,
            device_id=_safe_text(device_id, 128),
            client_ip=client_ip,
            user_agent=user_agent,
            detail=_safe_text(detail, 1000),
        )
    except Exception as exc:
        # 审计写入失败不应影响业务主流程。
        logger.warning("write_audit failed: action=%s error=%s", action, exc)
