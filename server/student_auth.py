"""学生端 JWT 认证（用于 BYOD 点名固定学生登录）。"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .auth import create_jwt_token, verify_jwt_token
from .config import get_config
from .db import get_student_by_id

logger = logging.getLogger(__name__)

student_security = HTTPBearer(auto_error=False)


def create_student_access_token(student_id: str) -> str:
    """创建学生 JWT（aud=student）。"""
    cfg = get_config()
    payload = {
        "sub": str(student_id or "").strip(),
        "role": "student",
        "aud": "student",
    }
    return create_jwt_token(payload, cfg.auth.jwt_secret, cfg.auth.token_expire_hours)


async def get_current_student(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(student_security),
) -> dict:
    """获取当前登录学生（依赖注入）。"""
    cfg = get_config()
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = verify_jwt_token(credentials.credentials, cfg.auth.jwt_secret)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效或过期的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if str(payload.get("aud") or "") != "student":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的学生 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    student_id = str(payload.get("sub") or "").strip()
    if not student_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    student = get_student_by_id(student_id)
    if student is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的学生",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if str(student.get("status") or "") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="学生账号已停用",
        )

    return {
        "sub": student_id,
        "role": "student",
        "aud": "student",
        "student": {
            "student_id": student_id,
            "name": str(student.get("name") or ""),
            "class_name": str(student.get("class_name") or ""),
            "status": str(student.get("status") or ""),
        },
    }

