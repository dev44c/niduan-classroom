"""BYOD 点名（按人/身份）。"""

from __future__ import annotations

from urllib.parse import quote

import logging
from typing import Literal, List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..audit import get_request_meta
from ..auth import require_password_changed
from ..db.aio import run_db
from ..db import (
    create_rollcall_session,
    export_rollcall_csv,
    get_command_target_ids_by_group_ids,
    get_rollcall_detail,
    guest_rollcall_checkin,
    student_rollcall_checkin,
    teacher_close_rollcall_session,
    teacher_proxy_rollcall_checkin,
    teacher_revoke_rollcall_attendance,
)
from ..student_auth import get_current_student
from ..websocket import device_hub

from ..license_guard import require_feature
router = APIRouter(prefix="/api/rollcall", tags=["BYOD 点名"], dependencies=[Depends(require_feature("rollcall"))])
logger = logging.getLogger(__name__)


class RollcallStartRequest(BaseModel):
    title: str = Field("", max_length=100)
    class_name: str = Field("", max_length=100)
    expires_in_sec: int = Field(120, ge=10, le=86400)
    target_student_ids: list[str] = Field(default_factory=list)
    # 通知学生端弹窗范围（用于受控客户端弹出全屏签到界面）。兼容旧请求：不传则保持全量通知。
    notify_mode: Literal["auto", "all", "targets", "none"] = "auto"
    notify_device_ids: list[str] = Field(default_factory=list)
    notify_group_ids: list[int] = Field(default_factory=list)


class RollcallProxyCheckinRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=200)


class RollcallRevokeRequest(BaseModel):
    identity_type: Literal["student", "guest"]
    identity_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=200)


class RollcallCloseRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=200)


class StudentCheckinRequest(BaseModel):
    session_code: str = Field(..., min_length=4, max_length=16)


class GuestCheckinRequest(BaseModel):
    session_code: str = Field(..., min_length=4, max_length=16)
    name: str = Field(..., min_length=1, max_length=100)


async def _broadcast_byod_rollcall_start(res: dict) -> None:
    """
    BYOD 点名发起后，通知在线客户端弹出全屏签到 GUI。
    不应影响主流程（发送失败直接忽略）。
    """
    _ = await _notify_byod_rollcall_start(res, mode="all", device_ids=[], group_ids=[])
    return


async def _broadcast_byod_rollcall_close(*, session_id: int, reason: str = "") -> None:
    try:
        msg = {
            "type": "command",
            "module": "classroom",
            "action": "byod_rollcall_close",
            "data": {"session_id": int(session_id or 0), "reason": str(reason or "").strip()},
        }
        await device_hub.broadcast(msg)
    except Exception:
        return


def _sanitize_device_ids(device_ids: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for device_id in device_ids or []:
        if not isinstance(device_id, str):
            continue
        v = device_id.strip()
        if not v or len(v) > 64 or v in seen:
            continue
        seen.add(v)
        cleaned.append(v)
    return cleaned


def _sanitize_group_ids(group_ids: List[int]) -> List[int]:
    cleaned: List[int] = []
    seen = set()
    for group_id in group_ids or []:
        try:
            v = int(group_id)
        except Exception:
            continue
        if v <= 0 or v in seen:
            continue
        seen.add(v)
        cleaned.append(v)
    return cleaned


def _resolve_notify_targets(device_ids: List[str], group_ids: List[int]) -> List[str]:
    targets: List[str] = []
    seen = set()
    for did in _sanitize_device_ids(device_ids):
        if did in seen:
            continue
        seen.add(did)
        targets.append(did)
    for did in get_command_target_ids_by_group_ids(_sanitize_group_ids(group_ids)):
        if did in seen:
            continue
        seen.add(did)
        targets.append(did)
    return targets


def _online_targets_excluding_bigscreens() -> List[str]:
    return list(device_hub.get_online_devices() or [])


def _build_byod_rollcall_start_message(res: dict) -> dict | None:
    session = res.get("session") if isinstance(res, dict) else None
    join_url = str(res.get("join_url") or "") if isinstance(res, dict) else ""
    if not isinstance(session, dict):
        return None
    return {
        "type": "command",
        "module": "classroom",
        "action": "byod_rollcall_start",
        "data": {
            "session_id": int(session.get("id") or 0),
            "session_code": str(session.get("session_code") or ""),
            "expires_at": str(session.get("expires_at") or ""),
            "title": str(session.get("title") or ""),
            "class_name_snapshot": str(session.get("class_name_snapshot") or ""),
            "join_url": join_url,
        },
    }


async def _notify_byod_rollcall_start(res: dict, *, mode: str, device_ids: List[str], group_ids: List[int]) -> dict:
    """
    通知学生端弹出 BYOD 点名全屏 GUI。
    - mode=none: 不通知
    - mode=all: 通知所有在线设备
    - mode=targets: 通知指定 device_ids/group_ids 解析到的设备
    - mode=auto: 有 targets 则 targets，否则 all
    返回：{mode,target_device_ids,results,notified_count,failed_count}
    """
    msg = _build_byod_rollcall_start_message(res)
    if msg is None:
        return {"mode": "none", "target_device_ids": [], "results": {}, "notified_count": 0, "failed_count": 0}

    raw_mode = str(mode or "auto").strip().lower()
    if raw_mode not in ("auto", "all", "targets", "none"):
        raw_mode = "auto"

    if raw_mode == "none":
        return {"mode": "none", "target_device_ids": [], "results": {}, "notified_count": 0, "failed_count": 0}

    targets: List[str] = []
    resolved_mode = raw_mode
    if raw_mode == "targets":
        targets = _resolve_notify_targets(device_ids, group_ids)
        resolved_mode = "targets"
    elif raw_mode == "all":
        targets = _online_targets_excluding_bigscreens()
        resolved_mode = "all"
    else:  # auto
        targets = _resolve_notify_targets(device_ids, group_ids)
        if targets:
            resolved_mode = "targets"
        else:
            targets = _online_targets_excluding_bigscreens()
            resolved_mode = "all"

    targets = [str(x) for x in targets if isinstance(x, str) and x.strip()]
    if not targets:
        return {"mode": resolved_mode, "target_device_ids": [], "results": {}, "notified_count": 0, "failed_count": 0}

    try:
        send_results = await device_hub.send_to_devices(targets, msg)
    except Exception as exc:
        logger.warning("byod_rollcall_start notify failed: %s", exc)
        return {"mode": resolved_mode, "target_device_ids": targets, "results": {}, "notified_count": 0, "failed_count": len(targets)}

    results: dict = {}
    ok_count = 0
    for did in targets:
        ok = bool(send_results.get(did, False))
        if ok:
            ok_count += 1
            results[did] = {"ok": True}
        else:
            results[did] = {"ok": False, "error": "device offline or send failed"}
    return {
        "mode": resolved_mode,
        "target_device_ids": targets,
        "results": results,
        "notified_count": ok_count,
        "failed_count": len(targets) - ok_count,
    }


@router.post("/start")
async def start_rollcall(req: RollcallStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """
    发起 BYOD 点名。

    Request 示例：
    {"title":"第1节课点名","class_name":"高一(1)班","expires_in_sec":120,"target_student_ids":["20260001"]}

    Response 示例：
    {"ok":true,"session":{"id":1,"session_code":"A1B2C3","expires_at":"..."},"join_url":"/rollcall/join?code=A1B2C3"}
    """
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = create_rollcall_session(
            title=req.title,
            class_name=req.class_name,
            expires_in_sec=req.expires_in_sec,
            target_student_ids=req.target_student_ids,
            created_by=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # 触发学生端全屏 GUI（不影响发起接口主流程）
    notify_summary = await _notify_byod_rollcall_start(
        res,
        mode=req.notify_mode,
        device_ids=req.notify_device_ids,
        group_ids=req.notify_group_ids,
    )
    return {"ok": True, **res, "notify": notify_summary}


@router.get("/{session_id}")
async def get_rollcall_detail_api(session_id: int, current_user: dict = Depends(require_password_changed)):
    """
    获取点名详情（对课用）。

    Response 示例（节选）：
    {"ok":true,"session":{...},"targets":[...],"attendance":[...],"stats":{...},"audit_events":[...]}
    """
    _ = current_user
    detail = get_rollcall_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    return {"ok": True, **detail}


@router.post("/checkin")
async def student_checkin_api(req: StudentCheckinRequest, request: Request, current_student: dict = Depends(get_current_student)):
    """
    固定学生自助签到（必须携带学生 Token）。

    Request 示例：
    Header: Authorization: Bearer <student_token>
    Body: {"session_code":"A1B2C3"}
    """
    student_id = str(current_student.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = student_rollcall_checkin(session_code=req.session_code, student_id=student_id, ip=ip, user_agent=ua)
    except ValueError as e:
        msg = str(e)
        if msg == "session not found":
            raise HTTPException(status_code=404, detail="session not found")
        raise HTTPException(status_code=400, detail=msg)
    return res


@router.post("/guest/checkin")
async def guest_checkin_api(req: GuestCheckinRequest, request: Request):
    """
    临时学生签到（无需登录，允许重名）。

    Request 示例：
    {"session_code":"A1B2C3","name":"张三"}
    """
    ip, ua = get_request_meta(request)
    try:
        res = guest_rollcall_checkin(session_code=req.session_code, name=req.name, ip=ip, user_agent=ua)
    except ValueError as e:
        msg = str(e)
        if msg == "session not found":
            raise HTTPException(status_code=404, detail="session not found")
        raise HTTPException(status_code=400, detail=msg)
    return res


@router.post("/{session_id}/proxy-checkin")
async def proxy_checkin_api(
    session_id: int,
    req: RollcallProxyCheckinRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    教师代签固定学生（必须填写原因）。

    Request 示例：
    {"student_id":"20260001","reason":"手机没电，现场已到"}
    """
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = teacher_proxy_rollcall_checkin(
            session_id=int(session_id),
            student_id=req.student_id,
            reason=req.reason,
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        msg = str(e)
        if msg == "session not found":
            raise HTTPException(status_code=404, detail="session not found")
        raise HTTPException(status_code=400, detail=msg)
    return res


@router.post("/{session_id}/revoke")
async def revoke_api(
    session_id: int,
    req: RollcallRevokeRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    撤销到场记录（必须填写原因，写入审计事件流）。

    Request 示例：
    {"identity_type":"student","identity_id":"20260001","reason":"误代签，学生未到"}
    """
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = teacher_revoke_rollcall_attendance(
            session_id=int(session_id),
            identity_type=req.identity_type,
            identity_id=req.identity_id,
            reason=req.reason,
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        msg = str(e)
        if msg in ("session not found", "attendance not found"):
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)
    return res


@router.post("/{session_id}/close")
async def close_api(
    session_id: int,
    req: RollcallCloseRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """
    关闭点名（写入 close 事件）。

    Request 示例：
    {"reason":"课堂结束"}
    """
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = teacher_close_rollcall_session(
            session_id=int(session_id),
            reason=req.reason,
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        msg = str(e)
        if msg == "session not found":
            raise HTTPException(status_code=404, detail="session not found")
        raise HTTPException(status_code=400, detail=msg)
    # 关闭后尽量通知学生端收起全屏签到 GUI（不影响主流程）
    await _broadcast_byod_rollcall_close(session_id=int(session_id), reason=req.reason)
    return res


@router.get("/{session_id}/export.csv")
async def export_csv_api(
    session_id: int,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """导出点名 CSV（同时写入 export 事件）。"""
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        filename, csv_text = await run_db(
            export_rollcall_csv,
            session_id=int(session_id),
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        msg = str(e)
        if msg == "session not found":
            raise HTTPException(status_code=404, detail="session not found")
        raise HTTPException(status_code=400, detail=msg)

    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )
