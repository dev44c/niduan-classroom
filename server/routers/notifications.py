"""管理端全局通知中心路由：近 7 天历史拉取、标记已读、按账号清空。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..auth import require_password_changed
from ..db.aio import run_db
from ..db.notifications_crud import (
    RETENTION_DAYS,
    clear_user_notifications,
    list_admin_notifications_for_user,
    mark_all_notifications_read,
    mark_notification_read,
    mark_notifications_read_batch,
)

router = APIRouter(prefix="/api/notifications", tags=["通知中心"])


class MarkReadRequest(BaseModel):
    notification_id: Optional[int] = None
    notification_ids: Optional[list[int]] = None
    all: bool = False


def _require_user_id(current_user: dict) -> int:
    uid = (current_user or {}).get("user_id")
    if uid is None:
        raise HTTPException(status_code=403, detail="user_id required")
    return int(uid)


@router.get("")
async def api_list_notifications(
    days: int = Query(RETENTION_DAYS, ge=1, le=RETENTION_DAYS),
    limit: int = Query(200, ge=1, le=300),
    current_user: dict = Depends(require_password_changed),
):
    return await run_db(
        list_admin_notifications_for_user,
        current_user,
        days=days,
        limit=limit,
    )


@router.post("/read")
async def api_mark_notification_read(
    req: MarkReadRequest,
    current_user: dict = Depends(require_password_changed),
):
    uid = _require_user_id(current_user)
    if req.all:
        read_before_ms = await run_db(mark_all_notifications_read, uid)
        return {"ok": True, "read_all_before_ms": read_before_ms}
    if req.notification_ids is not None:
        valid_ids = [i for i in req.notification_ids if type(i) is int and i > 0]
        if not valid_ids:
            raise HTTPException(status_code=400, detail="notification_ids must contain positive integers")
        await run_db(mark_notifications_read_batch, uid, valid_ids)
        return {"ok": True}
    if req.notification_id is None or int(req.notification_id) <= 0:
        raise HTTPException(status_code=400, detail="notification_id, notification_ids, or all=true required")
    await run_db(mark_notification_read, uid, int(req.notification_id))
    return {"ok": True}


@router.post("/clear")
async def api_clear_notifications(
    current_user: dict = Depends(require_password_changed),
):
    uid = _require_user_id(current_user)
    cleared_before_ms = await run_db(clear_user_notifications, uid)
    return {"ok": True, "cleared_before_ms": cleared_before_ms}
