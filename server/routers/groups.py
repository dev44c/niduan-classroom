"""班级/分组管理路由。"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
import sqlite3

from ..auth import require_password_changed
from ..db import (
    list_groups,
    create_group,
    update_group_name,
    delete_group,
    set_devices_group,
    get_group_by_id,
    get_device_ids_by_group_ids,
)
from ..db.crud import list_groups_for_teacher, set_group_teachers, get_device_counts_by_group
from ..db.aio import run_db
from ..scoping import assert_device_scope, is_admin

router = APIRouter(prefix="/api/groups", tags=["班级分组"])


def _teacher_group_ids(current_user: dict) -> set:
    """teacher → 本人所属班级 id 集合；其他非 admin 角色 → 空集（默认拒绝）。"""
    if str(current_user.get("role") or "") != "teacher":
        return set()
    user_id = current_user.get("user_id")
    if user_id is None:
        return set()
    return set(list_groups_for_teacher(int(user_id)))


class GroupResponse(BaseModel):
    id: int
    name: str
    created_at: str
    updated_at: str
    device_count: int = 0


class GroupListResponse(BaseModel):
    ok: bool = True
    groups: List[GroupResponse]
    total: int


class GroupCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


class GroupUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


class GroupAssignRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_id: Optional[int] = None


def _normalize_group_name(name: str) -> str:
    value = (name or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="分组名称不能为空")
    if len(value) > 64:
        raise HTTPException(status_code=400, detail="分组名称长度不能超过 64")
    return value


def _sanitize_device_ids(device_ids: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for device_id in device_ids:
        if not isinstance(device_id, str):
            continue
        value = device_id.strip()
        if not value or len(value) > 64 or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


@router.get("", response_model=GroupListResponse)
async def api_list_groups(current_user: dict = Depends(require_password_changed)):
    def _work():
        groups = list_groups()
        if not is_admin(current_user):
            allowed = _teacher_group_ids(current_user)
            groups = [g for g in groups if g.id in allowed]
        counts = get_device_counts_by_group()
        return groups, counts

    groups, counts = await run_db(_work)
    group_items = [
        GroupResponse(
            id=g.id,
            name=g.name,
            created_at=g.created_at,
            updated_at=g.updated_at,
            device_count=counts.get(g.id, 0),
        )
        for g in groups
    ]
    return GroupListResponse(groups=group_items, total=len(group_items))


@router.post("")
async def api_create_group(req: GroupCreateRequest, current_user: dict = Depends(require_password_changed)):
    name = _normalize_group_name(req.name)
    try:
        group = create_group(name)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="分组名称已存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # 教师新建班级自动指派给自己，否则该班级会立即"消失"（未指派班级仅 admin 可见）
    if not is_admin(current_user) and str(current_user.get("role") or "") == "teacher":
        user_id = current_user.get("user_id")
        if user_id is not None:
            try:
                set_group_teachers(group.id, [int(user_id)], assigned_by=int(user_id))
            except Exception:
                import logging
                logging.getLogger(__name__).exception("auto-assign new group to creator failed")

    return {"ok": True, "group": GroupResponse(id=group.id, name=group.name, created_at=group.created_at, updated_at=group.updated_at, device_count=0)}


@router.put("/{group_id}")
async def api_update_group(group_id: int, req: GroupUpdateRequest, current_user: dict = Depends(require_password_changed)):
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="group_id 非法")
    await assert_device_scope(current_user, group_ids=[group_id])

    name = _normalize_group_name(req.name)
    try:
        group = update_group_name(group_id, name)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="分组名称已存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if group is None:
        raise HTTPException(status_code=404, detail="分组不存在")
    return {"ok": True, "group": GroupResponse(id=group.id, name=group.name, created_at=group.created_at, updated_at=group.updated_at, device_count=len(get_device_ids_by_group_ids([group.id])))}


@router.delete("/{group_id}")
async def api_delete_group(group_id: int, current_user: dict = Depends(require_password_changed)):
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="group_id 非法")
    await assert_device_scope(current_user, group_ids=[group_id])

    affected_ids = get_device_ids_by_group_ids([group_id])
    if not delete_group(group_id):
        raise HTTPException(status_code=404, detail="分组不存在")
    # 同步清理 NetGuard 中该分组的孤儿规则/开关并通知原组内在线设备刷新三层策略
    try:
        from .netguard import cleanup_group_data as _ng_cleanup_group
        _ng_cleanup_group(group_id)
    except Exception:
        pass
    try:
        from ..websocket.policy_sync import schedule_all_control_syncs
        if affected_ids:
            schedule_all_control_syncs(affected_ids)
    except Exception:
        pass
    return {"ok": True}


@router.post("/assign")
async def api_assign_group(req: GroupAssignRequest, current_user: dict = Depends(require_password_changed)):
    device_ids = _sanitize_device_ids(req.device_ids)
    if not device_ids:
        raise HTTPException(status_code=400, detail="device_ids 不能为空")

    # 教师只能在自己可见的设备与自己的班级之间调整归属
    await assert_device_scope(
        current_user,
        device_ids=device_ids,
        group_ids=[req.group_id] if req.group_id is not None else [],
    )

    group_id = req.group_id
    if group_id is not None:
        if group_id <= 0:
            raise HTTPException(status_code=400, detail="group_id 非法")
        if get_group_by_id(group_id) is None:
            raise HTTPException(status_code=404, detail="分组不存在")

    try:
        updated = set_devices_group(device_ids, group_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="分组不存在")

    # 调整分组后立即通知目标设备按新分组重新同步网络/应用/文件三层管控策略
    try:
        from ..db.crud import bump_file_control_version
        from .netguard import _bump_rules_version as _ng_bump
        from .classroom import _bump_policy_version as _ap_bump
        from ..websocket.policy_sync import schedule_all_control_syncs
        _ng_bump()
        _ap_bump()
        bump_file_control_version()
        schedule_all_control_syncs(device_ids)
    except Exception:
        pass

    return {"ok": True, "updated": updated}
