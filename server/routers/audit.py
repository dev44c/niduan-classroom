"""审计日志查询路由。"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..auth import require_password_changed
from ..db import query_audit_logs
from ..scoping import creator_filter_for

router = APIRouter(prefix="/api/audit", tags=["审计日志"])


class AuditLogResponse(BaseModel):
    id: int
    actor: str
    action: str
    result: str
    device_id: str
    client_ip: str
    user_agent: str
    detail: str
    created_at: str


class AuditLogListResponse(BaseModel):
    ok: bool = True
    logs: List[AuditLogResponse]


def _validate_iso_datetime(value: str, field_name: str) -> None:
    if not value:
        return
    try:
        datetime.fromisoformat(value)
    except Exception:
        raise HTTPException(status_code=400, detail=f"{field_name} 必须是 ISO 时间格式")


@router.get("/logs", response_model=AuditLogListResponse)
async def list_audit_logs(
    actor: str = Query("", max_length=64),
    action: str = Query("", max_length=128),
    result: str = Query("", pattern="^(|success|failed)$"),
    device_id: str = Query("", max_length=128),
    start_time: str = Query("", max_length=32),
    end_time: str = Query("", max_length=32),
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(require_password_changed),
):
    _validate_iso_datetime(start_time, "start_time")
    _validate_iso_datetime(end_time, "end_time")

    # 教师只能看自己发起的操作; admin 可按可选 actor 过滤,留空则看全部。
    own = creator_filter_for(current_user)
    if own is not None:
        # teacher: 强制 actor = 自己; 即使 query 传了 actor 也以 own 为准
        actor = own

    logs = query_audit_logs(
        actor=actor,
        action=action,
        result=result,
        device_id=device_id,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
    )
    return AuditLogListResponse(
        logs=[
            AuditLogResponse(
                id=log.id,
                actor=log.actor,
                action=log.action,
                result=log.result,
                device_id=log.device_id,
                client_ip=log.client_ip,
                user_agent=log.user_agent,
                detail=log.detail,
                created_at=log.created_at,
            )
            for log in logs
        ]
    )

