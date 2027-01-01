"""统一课堂签到：开课/下课/签到管理。"""
from __future__ import annotations

import asyncio

from urllib.parse import quote

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..audit import get_request_meta
from ..auth import require_password_changed
from ..classroom import sessions as session_service
from ..classroom.checkin_auth import build_checkin_command_data, build_checkout_command_data
from ..scoping import creator_filter_for, current_username, is_admin
from ..db import (
    create_class_session,
    close_class_session,
    cancel_session_force_checkin,
    update_session_checkin_secret,
    start_session_checkout,
    close_session_checkout,
    find_sessions_due_for_auto_checkout,
    teacher_proxy_checkout,
    delete_class_sessions,
    edit_class_session,
    export_class_session_csv,
    find_expired_unfinalized_class_sessions,
    get_active_class_session,
    get_class_session_detail,
    get_command_target_ids_by_group_ids,
    list_bindings_by_device,
    list_bindings_by_student,
    list_class_sessions,
    count_class_sessions,
    list_class_session_class_names,
    mark_class_session_finalized,
    teacher_assign_checkin,
    teacher_unbind_student,
    mark_session_attendance,
    set_session_roster_note,
    add_students_to_session_roster,
    add_temp_student_to_session_roster,
    assign_seat_binding,
    remove_student_from_session_roster,
    remove_session_member,
    list_makeup_candidates,
    list_common_makeup_candidates,
    mark_makeup,
    unmark_makeup,
    unmark_makeup_link,
    list_student_attendance_history,
    attendance_overview,
    count_active_students_for_classes,
)
from ..websocket.handlers import batch_send_command, batch_send_command_or_enqueue, send_command_to_device
from ..db.aio import run_db

import json as _json
import logging as _logging
_logger = _logging.getLogger(__name__)

router = APIRouter(prefix="/api/class-session", tags=["课堂签到"])


# ── Request Models ──

class StartSessionRequest(BaseModel):
    title: str = Field("", max_length=100)
    class_name: str = Field("", max_length=100)
    class_names: Optional[List[str]] = Field(None, max_length=50)  # 并班：多班级；非 None 时优先于 class_name
    expires_in_sec: int = Field(5400, ge=60, le=28800)  # 1分钟 ~ 8小时
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    require_password: bool = True  # False = 客户端隐藏密码框,服务端跳过密码校验
    checkin_mode: str = Field("", max_length=20)  # none | password | passcode | gesture
    checkin_secret: str = Field("", max_length=64)
    late_after_min: int = Field(0, ge=0, le=480)
    force_checkin: bool = False
    force_topmost_interval_sec: int = Field(3, ge=1, le=30)
    force_emergency_code: str = Field("", max_length=32)
    checkout_enabled: bool = False
    checkout_trigger: str = Field("manual", max_length=16)  # manual | auto
    checkout_before_end_min: int = Field(5, ge=1, le=120)
    checkout_mode: str = Field("button", max_length=20)  # button | password | passcode | gesture
    checkout_secret: str = Field("", max_length=64)
    checkout_force: bool = False
    force: bool = False  # 并班人数超设备数时须 force=True 才继续开课


class CloseSessionRequest(BaseModel):
    reason: str = Field("下课", min_length=1, max_length=200)


class UnbindRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field("", max_length=200)


class AssignCheckinRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    student_id: str = Field(..., min_length=1, max_length=64)


class ResendCheckinRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)


class EditSessionRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=100)
    class_name: Optional[str] = Field(None, max_length=100)
    class_names: Optional[List[str]] = Field(None, max_length=50)
    started_at: Optional[str] = Field(None, max_length=64)
    expires_at: Optional[str] = Field(None, max_length=64)


class ForceCancelRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    cancel_all: bool = False


class UpdateCheckinSecretRequest(BaseModel):
    checkin_mode: Optional[str] = Field(None, max_length=20)
    checkin_secret: Optional[str] = Field(None, max_length=64)


class StartCheckoutRequest(BaseModel):
    checkout_mode: Optional[str] = Field(None, max_length=20)
    checkout_secret: Optional[str] = Field(None, max_length=64)
    checkout_force: Optional[bool] = None


class ProxyCheckoutRequest(BaseModel):
    student_ids: List[str] = Field(..., min_length=1, max_length=500)


# ── Helpers ──

def _device_identities(device_ids: List[str], session_id: int) -> dict:
    from ..db import crud
    with crud.get_db() as conn:
        return {did:crud._device_classroom_identity(conn,device_id=did,session_id=session_id) for did in device_ids}


async def _push_identity_clear(device_ids: List[str], *, session_id: int, action: str,
                               ttl_sec: int, log_message: str, student_id: str = "") -> None:
    identities = await run_db(_device_identities,device_ids,session_id)
    await asyncio.gather(*(batch_send_command_or_enqueue(
        [did], module="classroom",action=action,
        data={**identity,"removed_student_id":student_id},timeout=3.0,
        ttl_sec=ttl_sec,log_message=log_message,
    ) for did,identity in identities.items() if not identity["identity_valid"]))


async def _push_signout_cleanup(
    device_ids: List[str],
    *,
    session_id: int,
    student_id: str = "",
    log_tag: str = "",
) -> None:
    """解绑/移除签到后通知设备执行学生登出清退。

    两条指令，均 best-effort（失败不影响解绑结果）：
    - ``student_toolbar.set_signin_state``：兼容旧客户端的签到态同步（仅在线设备）。
    - ``classroom.class_checkin_unbound``：新客户端的完整清退（还原壁纸/指针、
      关闭商城/积分/聊天/网盘窗口与身份缓存——否则已解绑学生仍可购买商品、用网盘，
      隐私泄漏）。or_enqueue：设备离线时上线补投；TTL 取课堂时长上限 8h，
      下课后的清退由 class_session_close（7 天入队）兜底，无需更久。
    """
    targets = [str(d) for d in device_ids if str(d or "").strip()]
    if not targets:
        return
    try:
        await _push_identity_clear(targets,session_id=int(session_id),action="class_checkin_unbound",
            student_id=str(student_id or ""),ttl_sec=8*3600,log_message=f"class_session:checkin_unbound:{log_tag}")
    except Exception:
        _logger.exception("push class_checkin_unbound failed (%s)", log_tag)


def _effective_class_names(class_name, class_names) -> List[str]:
    """请求里的班级归一化成列表：class_names 非 None 优先；否则退回单值 class_name。"""
    source = class_names if class_names is not None else (
        [class_name] if str(class_name or "").strip() else [])
    out: List[str] = []
    seen = set()
    for raw in source or []:
        v = str(raw or "").strip()[:100]
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _capacity_warning_sync(classes: List[str], targets: List[str]):
    """并班容量校验（sync，run_db 里调）：去重后学生数 > 目标设备数 → 警告 dict。"""
    if not classes or not targets:
        return None
    n = count_active_students_for_classes(classes)
    if n > len(targets):
        return {"student_count": n, "device_count": len(targets), "overflow": n - len(targets)}
    return None


def _resolve_device_ids(device_ids: List[str], group_ids: List[int]) -> List[str]:
    targets: List[str] = []
    seen = set()
    for did in device_ids or []:
        v = str(did or "").strip()
        if v and v not in seen and len(v) <= 64:
            seen.add(v)
            targets.append(v)
    for did in get_command_target_ids_by_group_ids([gid for gid in group_ids or [] if isinstance(gid, int) and gid > 0]):
        v = str(did or "").strip()
        if v and v not in seen:
            seen.add(v)
            targets.append(v)
    return targets


# ── Endpoints ──

@router.post("/start")
async def start_session(req: StartSessionRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """教师开课：共享服务负责当前账号授权与目标校验。"""
    ip, ua = get_request_meta(request)
    return await session_service.start_session_legacy(
        current_user, arguments=req.model_dump(), ip=ip, user_agent=ua,
        dispatch=batch_send_command_or_enqueue,
    )


@router.get("/active")
async def get_active(current_user: dict = Depends(require_password_changed)):
    """原页面的到期生命周期入口，按稳定创建者和当前范围筛选。"""
    return await session_service.get_active_session_legacy(current_user)


@router.get("/list")
async def list_sessions(
    limit: int = 20,
    offset: int = 0,
    keyword: str = "",
    start_date: str = "",
    end_date: str = "",
    status: str = "",
    class_name: str = "",
    current_user: dict = Depends(require_password_changed),
):
    """历史课堂列表。教师只看自己发起的;admin 看全部。

    可选过滤：keyword(标题/班级模糊) / start_date,end_date(created_at 范围) / status /
    class_name(班级精确过滤)。响应包含 total 字段（当前过滤条件下的总行数）。
    """
    return await session_service.list_sessions(
        current_user, limit=limit, offset=offset,
        filters=dict(keyword=keyword, start_date=start_date, end_date=end_date, status=status, class_name=class_name),
    )


@router.get("/class-names")
async def list_class_names(current_user: dict = Depends(require_password_changed)):
    """历史课堂出现过的班级名（去重排序），班级下拉筛选用。教师只看自己课堂的班级。"""
    return await session_service.list_class_names(current_user)


@router.get("/makeup/candidates")
async def makeup_candidates(
    student_id: str,
    exclude_session_id: int = 0,
    keyword: str = "",
    limit: int = 200,
    offset: int = 0,
    current_user: dict = Depends(require_password_changed),
):
    """补课候选：**跨老师**列出该生未被补的非已签到课（受控只读例外，不按 created_by 过滤）。"""
    res = list_makeup_candidates(
        student_id=str(student_id or "").strip(),
        exclude_session_id=int(exclude_session_id) or None,
        keyword=str(keyword or "").strip() or None,
        limit=int(limit or 200),
        offset=int(offset or 0),
    )
    return {"ok": True, **res}


class CommonMakeupCandidatesRequest(BaseModel):
    session_id: int = 0
    student_ids: List[str] = Field(..., min_length=1, max_length=500)
    keyword: str = Field("", max_length=100)


@router.post("/makeup/common-candidates")
async def common_makeup_candidates(
    req: CommonMakeupCandidatesRequest,
    current_user: dict = Depends(require_password_changed),
):
    """多名学生的共同可补漏课（交集）。跨老师只读受控例外，与单生候选一致。"""
    res = await run_db(
        list_common_makeup_candidates,
        student_ids=req.student_ids,
        exclude_session_id=int(req.session_id) or None,
        keyword=str(req.keyword or "").strip() or None,
    )
    return {"ok": True, **res}


@router.get("/student-history")
async def student_history(
    student_id: str,
    start_date: str = "",
    end_date: str = "",
    status: str = "",
    unmade_only: bool = False,
    limit: int = 200,
    offset: int = 0,
    current_user: dict = Depends(require_password_changed),
):
    """以学生为中心的考勤历史（按 created_by 范围；admin 全看）。"""
    sid = str(student_id or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="student_id is required")
    res = await run_db(
        list_student_attendance_history,
        student_id=sid,
        created_by=creator_filter_for(current_user),
        start_date=str(start_date or "").strip() or None,
        end_date=str(end_date or "").strip() or None,
        status=str(status or "").strip() or None,
        unmade_only=bool(unmade_only),
        limit=int(limit or 200),
        offset=int(offset or 0),
    )
    return {"ok": True, **res}


@router.get("/attendance-overview")
async def attendance_overview_endpoint(
    group_by: str = "class_name",
    start_date: str = "",
    end_date: str = "",
    current_user: dict = Depends(require_password_changed),
):
    """班级/分组考勤聚合（按 created_by 范围；admin 全看）。"""
    res = await run_db(
        attendance_overview,
        group_by=str(group_by or "class_name"),
        created_by=creator_filter_for(current_user),
        start_date=str(start_date or "").strip() or None,
        end_date=str(end_date or "").strip() or None,
    )
    return {"ok": True, **res}


@router.get("/bindings/by-device")
async def list_bindings_by_device_endpoint(
    device_id: str,
    start_time: str = "",
    end_time: str = "",
    class_name: str = "",
    limit: int = 200,
    offset: int = 0,
    current_user: dict = Depends(require_password_changed),
):
    """以设备查找该设备上所有签到学生的历史记录。

    Query params:
      - device_id (required): 设备 ID
      - start_time / end_time: ISO 时间字符串,过滤 bound_at 范围 (闭区间)
      - class_name: 按学生当时签到时的班级过滤
      - limit / offset: 分页 (limit 上限 500)

    教师只看自己创建的课堂下的签到 (通过 cs.created_by scoping);admin 看全部。
    """
    did = str(device_id or "").strip()
    if not did:
        raise HTTPException(status_code=400, detail="device_id is required")
    if len(did) > 64:
        raise HTTPException(status_code=400, detail="device_id too long")

    res = list_bindings_by_device(
        device_id=did,
        start_time=str(start_time or "").strip(),
        end_time=str(end_time or "").strip(),
        class_name=str(class_name or "").strip(),
        created_by=creator_filter_for(current_user),
        limit=int(limit or 200),
        offset=int(offset or 0),
    )
    return {"ok": True, **res}


@router.get("/bindings/by-student")
async def list_bindings_by_student_endpoint(
    keyword: str,
    start_time: str = "",
    end_time: str = "",
    class_name: str = "",
    limit: int = 200,
    offset: int = 0,
    current_user: dict = Depends(require_password_changed),
):
    """以学生查找该学生跨课堂的所有签到历史记录。

    Query params:
      - keyword (required): 学号(精确)或姓名(模糊)
      - start_time / end_time: ISO 时间字符串，过滤 bound_at 范围 (闭区间)
      - class_name: 按学生当时签到时的班级过滤
      - limit / offset: 分页 (limit 上限 500)

    教师只看自己创建的课堂下的签到 (通过 cs.created_by scoping)；admin 看全部。
    """
    kw = str(keyword or "").strip()
    if not kw:
        raise HTTPException(status_code=400, detail="keyword is required")
    if len(kw) > 64:
        raise HTTPException(status_code=400, detail="keyword too long")

    res = list_bindings_by_student(
        keyword=kw,
        start_time=str(start_time or "").strip(),
        end_time=str(end_time or "").strip(),
        class_name=str(class_name or "").strip(),
        created_by=creator_filter_for(current_user),
        limit=int(limit or 200),
        offset=int(offset or 0),
    )
    return {"ok": True, **res}


@router.get("/{session_id}")
async def get_session_detail(session_id: int, current_user: dict = Depends(require_password_changed)):
    """原页面显式保留到期收尾；助教安全查询使用纯只读入口。"""
    return await session_service.query_session_legacy(current_user, session_id=int(session_id))


async def _finalize_session_close(
    *,
    session_id: int,
    reason: str = "",
    actor: str = "",
    ip: str = "",
    user_agent: str = "",
    auto: bool = False,
) -> dict:
    """统一的下课收尾流程: 关闭 → 给出勤学生加分 → 通知客户端 → 写收尾标记。

    教师手动下课和后台到时自动下课走同一条路,确保「课程结束」触发式加分
    钩子在两种场景下都触发。多次调用同一 session 是幂等的:
      - close_class_session 见 status='closed' 直接返回 already_closed
      - 加分按 (student, session, reason_code) 去重(apply_trigger_reasons 内部)
      - WS 关弹窗指令本身就是幂等的
      - session_finalized 标记多写一条无害

    auto=True 时由 class_session_expiry_checker 触发,reason 固定为 "session expired"。
    """
    attended_student_ids: List[str] = []
    try:
        # 用 attended_bindings = 当前仍绑定 OR 下课时被 system 自动解绑(含惰性 auto-close
        # 已经解绑的)——这样即便 _cs_auto_close_if_expired 已经先一步跑了,我们仍能
        # 拿到出勤名单。只有教师手动解绑(unbound_by='teacher')的不计入。
        # 注意:get_class_session_detail 内部本身就会触发 _cs_auto_close_if_expired,
        # 等价于 auto 路径下"主动关闭过期会话"。
        detail_before = await run_db(get_class_session_detail,int(session_id))
        if detail_before:
            bindings = (
                detail_before.get("attended_bindings")
                or detail_before.get("active_bindings")
                or []
            )
            seen: set[str] = set()
            for b in bindings:
                sid = str(b.get("student_id", "")).strip()
                if sid and sid not in seen:
                    seen.add(sid)
                    attended_student_ids.append(sid)
    except Exception:
        _logger.exception("points: failed to snapshot attended students before close")

    # 关闭会话(若已被惰性 auto-close 关掉则幂等返回 already_closed)
    res = await run_db(close_class_session,
        session_id=int(session_id),
        reason=reason,
        actor=actor or ("system" if auto else ""),
        ip=ip,
        user_agent=user_agent,
    )

    # 给出勤学生批量加分(best-effort)。
    # 触发式发放：遍历「课程结束」时机下全部启用规则，逐条按各自币种发放
    # （积分 + 金币 + …）。幂等粒度 (student, session, reason_code) 在
    # apply_trigger_reasons 内部处理；没有任何启用规则时静默跳过。
    awarded_count = 0
    # 通知学生端关闭签到弹窗。
    # 用 _or_enqueue:离线学生机上线后也能拿到关闭指令,否则老的签到弹窗
    # 会一直挂在屏幕上,直到学生重启客户端。
    detail = await run_db(get_class_session_detail,int(session_id))
    if detail:
        targets = [str(did) for did in _get_target_devices(detail)]
        if targets:
            await _push_identity_clear(targets,session_id=int(session_id),action="class_session_close",
                ttl_sec=7*24*3600,log_message=f"class_session:close:{session_id}")

    # 写入幂等标记,后台到时检查器据此跳过本会话。
    try:
        await run_db(mark_class_session_finalized,
            session_id=int(session_id),
            auto=auto,
            attended_count=len(attended_student_ids),
            points_awarded_count=awarded_count,
        )
    except Exception:
        _logger.exception("class_session %s: failed to write session_finalized marker", session_id)

    return res


@router.post("/{session_id}/close")
async def close_session(session_id: int, req: CloseSessionRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """教师下课。"""
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = await _finalize_session_close(
            session_id=int(session_id),
            reason=req.reason,
            actor=actor,
            ip=ip,
            user_agent=ua,
            auto=False,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, **res}


@router.post("/{session_id}/unbind")
async def unbind_student(session_id: int, req: UnbindRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """教师手动解绑某学生。"""
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        res = await run_db(teacher_unbind_student,
            session_id=int(session_id),
            student_id=req.student_id,
            reason=req.reason,
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 通知该学生原绑定设备执行登出清退
    device_id = str(res.get("device_id") or "") if isinstance(res, dict) else ""
    if device_id:
        await _push_signout_cleanup(
            [device_id], session_id=int(session_id), student_id=req.student_id,
            log_tag=f"unbind:{session_id}",
        )

    # 通知教师端（admin WS）学生已解绑——WebUI 可据此刷新会话列表
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "unbind",
            "device_id": str(res.get("device_id") or "") if isinstance(res, dict) else "",
            "student_id": req.student_id,
        })
    except Exception:
        pass

    return res


@router.post("/{session_id}/assign")
async def assign_checkin(session_id: int, req: AssignCheckinRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """教师指定签到：将指定学生绑定到指定设备，无需学生输入密码。"""
    actor_user = await session_service._authorize(current_user)
    actor = actor_user["sub"]
    ip, ua = get_request_meta(request)
    def work():
        from ..db import crud
        detail = crud.get_class_session_snapshot(int(session_id),
            created_by_user_id=None if actor_user["role"] == "admin" else actor_user["user_id"],
            authorize=lambda row: session_service._assert_scope(actor_user,row))
        if not detail:
            raise HTTPException(404,"session not found")
        if req.device_id not in crud._cs_json_loads_list(detail["session"].get("target_device_ids_json", "[]")):
            raise HTTPException(400,"device outside session targets")
        return teacher_assign_checkin(
            session_id=int(session_id), device_id=req.device_id,
            student_id=req.student_id, actor=actor, ip=ip, user_agent=ua,
        )
    res = await run_db(work)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "操作失败"))

    # 通知客户端关闭签到弹窗
    try:
        await send_command_to_device(
            req.device_id,
            module="classroom",
            action="class_checkin_assigned",
            data={
                **{key:res[key] for key in ("server_instance_id","binding_revision","expires_at_utc","identity_valid")},
                "session_id": res.get("session_id", 0),
                "student_id": req.student_id,
                "student_name": res.get("student_name", ""),
            },
            timeout=3.0,
        )
    except Exception:
        pass  # 通知失败不影响签到结果

    # 教师指定签到也触发自动加分（与学生自助签到保持一致）。
    # 触发式发放：遍历「签到」时机下全部启用规则，逐条按各自币种发放；
    # 幂等粒度 (student, session, reason_code) 在 apply_trigger_reasons 内处理。
    # 通知教师端（admin WS）
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "checkin",
            "device_id": req.device_id,
            "student_id": req.student_id,
            "student_name": res.get("student_name", ""),
            "session_id": res.get("session_id"),
        })
    except Exception:
        pass

    return res


@router.post("/{session_id}/resend")
async def resend_checkin(session_id: int, req: ResendCheckinRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """重发现有课堂的签到指令；共享服务限制到课堂内未签到设备。"""
    return await session_service.resend_checkin_legacy(
        current_user, session_id=int(session_id), device_ids=req.device_ids,
        dispatch=batch_send_command_or_enqueue,
    )


def _remaining_ttl_sec(session: dict, default_sec: int = 1800) -> int:
    from datetime import datetime as _dt, timezone as _tz
    raw = str(session.get("expires_at_utc") or session.get("expires_at") or "").strip()
    if not raw:
        return default_sec
    try:
        end = _dt.fromisoformat(raw)
        now = _dt.now(_tz.utc) if end.tzinfo is not None else _dt.now()
        return max(30, min(28800, int((end - now).total_seconds())))
    except Exception:
        return default_sec


async def _dispatch_checkout_to_bindings(session: dict, targets: list[dict], *, log_prefix: str) -> dict:
    """按绑定逐台下发 class_checkout_start（每台带自己的学生信息与强制豁免状态）。"""
    if not targets:
        return {}
    ttl = _remaining_ttl_sec(session, default_sec=1800)
    sid = int(session.get("id", 0) or 0)
    results: dict = {}

    async def _send_one(t: dict):
        did = str(t.get("device_id") or "").strip()
        if not did:
            return
        payload = build_checkout_command_data(
            session,
            device_id=did,
            student_id=str(t.get("student_id") or ""),
            student_name=str(t.get("student_name") or ""),
        )
        r = await batch_send_command_or_enqueue(
            [did],
            module="classroom",
            action="class_checkout_start",
            data=payload,
            timeout=5.0,
            ttl_sec=ttl,
            log_message=f"{log_prefix}:{sid}",
        )
        if isinstance(r, dict):
            results.update(r)

    await asyncio.gather(*(_send_one(t) for t in targets), return_exceptions=True)
    return results


@router.post("/{session_id}/force-checkin/cancel")
async def cancel_force_checkin(
    session_id: int,
    req: ForceCancelRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """后门解除：取消指定电脑或全课堂的强制签到/强制签退。"""
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            return cancel_session_force_checkin(
                session_id=int(session_id),
                device_ids=req.device_ids,
                cancel_all=bool(req.cancel_all),
                actor=actor,
                ip=ip,
                user_agent=ua,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res = await run_db(_work)
    notify_devices = res.get("device_ids") or []
    session = res.get("session") or {}
    send_results: dict = {}
    if notify_devices:
        send_results = await batch_send_command_or_enqueue(
            notify_devices,
            module="classroom",
            action="class_checkin_force_cancel",
            data={"session_id": int(session_id), "cancel_all": bool(req.cancel_all)},
            timeout=3.0,
            ttl_sec=_remaining_ttl_sec(session, default_sec=1800),
            log_message=f"class_session:force_cancel:{session_id}",
        )
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "force_cancel",
            "session_id": int(session_id),
            "cancel_all": bool(req.cancel_all),
            "device_ids": notify_devices,
        })
    except Exception:
        pass
    return {**res, "send_results": send_results}


@router.post("/{session_id}/checkin-secret")
async def update_checkin_secret(
    session_id: int,
    req: UpdateCheckinSecretRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """上课中途更新签到验证方式/口令/九宫格图案。"""
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            res = update_session_checkin_secret(
                session_id=int(session_id),
                checkin_mode=req.checkin_mode,
                checkin_secret=req.checkin_secret,
                actor=actor,
                ip=ip,
                user_agent=ua,
            )
            return res, detail.get("unbound_device_ids") or []
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res, unbound_ids = await run_db(_work)
    session = res.get("session") or {}
    if unbound_ids and session:
        # 同步未签到设备的验证模式（绝不下发答案）
        try:
            await batch_send_command(
                unbound_ids,
                "classroom",
                "class_session_update",
                {
                    "session_id": int(session_id),
                    "title": str(session.get("title", "")),
                    "class_name": str(session.get("class_name", "")),
                    "expires_at": str(session.get("expires_at", "")),
                    "checkin_mode": str(session.get("checkin_mode", "") or ""),
                    "require_password": bool(int(session.get("require_password", 1) or 0)),
                },
                timeout=3.0,
            )
        except Exception:
            _logger.exception("push checkin mode update failed: session=%s", session_id)
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "secret_update",
            "session_id": int(session_id),
        })
    except Exception:
        pass
    return res


@router.post("/{session_id}/checkout/start")
async def start_checkout(
    session_id: int,
    req: StartCheckoutRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """教师手动发起（或重新开启）课堂签退，下发签退弹窗给已签到且未签退的设备。"""
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            return start_session_checkout(
                session_id=int(session_id),
                checkout_mode=req.checkout_mode,
                checkout_secret=req.checkout_secret,
                checkout_force=req.checkout_force,
                actor=actor,
                auto=False,
                ip=ip,
                user_agent=ua,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res = await run_db(_work)
    session = res.get("session") or {}
    targets = res.get("targets") or []
    send_results = await _dispatch_checkout_to_bindings(
        session, targets, log_prefix="class_session:checkout_start",
    )
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "checkout_start",
            "session_id": int(session_id),
            "target_count": len(targets),
        })
    except Exception:
        pass
    return {**res, "target_count": len(targets), "send_results": send_results}


@router.post("/{session_id}/checkout/close")
async def close_checkout(
    session_id: int,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """教师手动结束签退窗口（不下课），关闭未签退设备的签退弹窗。"""
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            return close_session_checkout(
                session_id=int(session_id), actor=actor, ip=ip, user_agent=ua,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res = await run_db(_work)
    pending = res.get("pending_device_ids") or []
    if pending:
        await batch_send_command_or_enqueue(
            pending,
            module="classroom",
            action="class_checkout_close",
            data={"session_id": int(session_id), "reason": "签退已结束"},
            timeout=3.0,
            ttl_sec=1800,
            log_message=f"class_session:checkout_close:{session_id}",
        )
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "checkout_close",
            "session_id": int(session_id),
        })
    except Exception:
        pass
    return res


@router.post("/{session_id}/checkout/resend")
async def resend_checkout(
    session_id: int,
    req: ResendCheckinRequest,
    current_user: dict = Depends(require_password_changed),
):
    """重发签退弹窗给已签到但未签退的目标设备。"""
    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        session = detail["session"]
        if session.get("status") != "active":
            raise HTTPException(status_code=400, detail="课堂已结束")
        if str(session.get("checkout_status") or "") != "open":
            raise HTTPException(status_code=400, detail="当前未开启签退")
        filter_ids = {str(d or "").strip() for d in (req.device_ids or []) if str(d or "").strip()}
        targets = []
        for b in detail.get("active_bindings") or []:
            if str(b.get("checked_out_at") or "").strip():
                continue
            did = str(b.get("device_id") or "").strip()
            if not did:
                continue
            if filter_ids and did not in filter_ids:
                continue
            targets.append({
                "device_id": did,
                "student_id": str(b.get("student_id") or ""),
                "student_name": str(b.get("student_name") or ""),
            })
        return session, targets

    session, targets = await run_db(_work)
    if not targets:
        return {"ok": True, "message": "没有需要发送的设备", "target_count": 0, "send_results": {}}
    send_results = await _dispatch_checkout_to_bindings(
        session, targets, log_prefix="class_session:checkout_resend",
    )
    return {"ok": True, "target_count": len(targets), "send_results": send_results}


@router.post("/{session_id}/checkout/proxy")
async def proxy_checkout(
    session_id: int,
    req: ProxyCheckoutRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """教师为指定学生代签退（并关闭对应设备的签退弹窗）。"""
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def _work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            return teacher_proxy_checkout(
                session_id=int(session_id),
                student_ids=req.student_ids,
                actor=actor,
                ip=ip,
                user_agent=ua,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res = await run_db(_work)
    if res.get("session_active"):
        for item in res.get("checked_out") or []:
            did = str(item.get("device_id") or "").strip()
            if did and item.get("active_binding"):
                try:
                    await send_command_to_device(
                        did,
                        module="classroom",
                        action="class_checkout_assigned",
                        data={
                            "session_id": int(session_id),
                            "student_id": item.get("student_id", ""),
                            "student_name": item.get("student_name", ""),
                        },
                        timeout=3.0,
                    )
                except Exception:
                    pass
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "checkout",
            "session_id": int(session_id),
        })
    except Exception:
        pass
    return res


@router.post("/{session_id}/edit")
async def edit_session(session_id: int, req: EditSessionRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """编辑进行中的课堂：改标题/班级/上课时间/下课截止时间。

    改班级会重建 roster（保留已签到学生 + 已手动标记的行）；
    改班级或到期时间后，会刷新在线目标设备上的签到弹窗元数据。
    """
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)

    def _edit():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)

        try:
            res = edit_class_session(
                session_id=int(session_id),
                title=req.title,
                class_name=req.class_name,
                class_names=req.class_names,
                started_at=req.started_at,
                expires_at=req.expires_at,
                actor=actor,
                ip=ip,
                user_agent=ua,
                allow_closed=True,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        return res

    res = await run_db(_edit)

    # 课堂信息（标题/班级/上课时间/下课时间）变更后，向「全部」目标设备下发
    # class_session_update，让客户端刷新本地缓存的课堂截止时间：
    #   - 未签到设备：签到弹窗的倒计时/班级名随之更新；
    #   - 已签到设备：课堂模块据此重排「兜底过期定时器」，依赖签到的窗口
    #     （我的积分 / 积分商城 / 聊天）不会再按旧的下课时间提前/延迟失效。
    # class_session_update 不弹出任何窗口，因此对已签到学生无感——不能改用
    # class_checkin_start，否则已签到学生会重新看到签到窗口。
    session = res.get("session", {}) if isinstance(res, dict) else {}
    if res.get("changed") and session:
        detail = await run_db(get_class_session_detail, int(session_id))
        targets = _get_target_devices(detail) if detail else []
        if targets:
            update_data = {
                "session_id": int(session.get("id", 0)),
                "title": str(session.get("title", "")),
                "class_name": str(session.get("class_name", "")),
                "started_at": str(session.get("started_at", "")),
                "expires_at": str(session.get("expires_at", "")),
            }
            try:
                identities = await run_db(_device_identities, targets, int(session_id))
                await asyncio.gather(*(batch_send_command(
                    [did], module="classroom", action="class_session_update",
                    data={**update_data, **identity}, timeout=3.0,
                ) for did, identity in identities.items()))
            except Exception:
                _logger.exception("push class_session_update failed: session=%s", session_id)

    # 通知教师端（admin WS）刷新
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "session_edit",
            "session_id": int(session_id),
        })
    except Exception:
        pass

    return res


@router.get("/{session_id}/export.csv")
async def export_csv(session_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    """导出签到 CSV。"""
    actor = str(current_user.get("sub") or "")
    ip, ua = get_request_meta(request)
    try:
        filename, csv_text = await run_db(
            export_class_session_csv,
            session_id=int(session_id),
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )


class MarkAttendanceRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    # present = 手动补签（无设备绑定也计入出勤）
    status: Literal["", "auto", "present", "absent", "leave", "late", "early_leave"] = "auto"
    # None = 保留原备注（只改状态不清空老师写的备注）；传字符串才覆盖写。
    note: Optional[str] = Field(None, max_length=200)


class AttendanceNoteRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    note: str = Field("", max_length=200)


class RosterAddRequest(BaseModel):
    student_ids: List[str] = Field(..., min_length=1)


@router.post("/{session_id}/attendance/mark")
async def mark_attendance(session_id: int, req: MarkAttendanceRequest, current_user: dict = Depends(require_password_changed)):
    """标记学生考勤状态：present=补签，leave=请假，late=迟到，early_leave=早退，absent=缺勤，auto=清除标记。"""
    actor = str(current_user.get("sub") or "")
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = mark_session_attendance(
            session_id=int(session_id),
            student_id=req.student_id,
            status=req.status,
            note=req.note,
            actor=actor,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


@router.post("/{session_id}/attendance/note")
async def set_attendance_note(session_id: int, req: AttendanceNoteRequest, current_user: dict = Depends(require_password_changed)):
    """单独编辑名册学生的备注（不动考勤状态），空字符串即清除。写 note_edit 审计。"""
    actor = str(current_user.get("sub") or "")
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = await run_db(
            set_session_roster_note,
            session_id=int(session_id),
            student_id=req.student_id,
            note=req.note,
            actor=actor,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


@router.post("/{session_id}/roster/add")
async def roster_add(session_id: int, req: RosterAddRequest, current_user: dict = Depends(require_password_changed)):
    """把指定学生加入本课堂名册（例如把临时签到的学生转为正式名册成员）。"""
    actor = str(current_user.get("sub") or "")
    try:
        inserted = add_students_to_session_roster(
            session_id=int(session_id),
            student_ids=req.student_ids,
            actor=actor,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "inserted_count": inserted}


class RosterAddTempRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    note: str = Field("", max_length=200)
    # 默认补签出勤；''/auto = 仅入册待标记
    status: Literal["", "auto", "present", "absent", "leave", "late", "early_leave"] = "present"


@router.post("/{session_id}/roster/add-temp")
async def roster_add_temp(
    session_id: int,
    req: RosterAddTempRequest,
    current_user: dict = Depends(require_password_changed),
):
    """添加临时占位学员：不在学生库中的学生（外班/校外临时来上课），
    只进本课堂名册留出勤记录，不写 students 表、不污染班级名单。"""
    actor = current_username(current_user)
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = await run_db(
            add_temp_student_to_session_roster,
            session_id=int(session_id),
            name=req.name,
            note=req.note,
            status=req.status,
            actor=actor,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


class AssignSeatRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    device_id: str = Field(..., min_length=1, max_length=64)


@router.post("/{session_id}/assign-seat")
async def assign_seat(
    session_id: int,
    req: AssignSeatRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """座位补签：把名册内学生（含临时学员）绑定到指定设备，纯记录修正。

    进行中/已结束课堂都可用；不触发积分/聊天等签到副作用（区别于 /assign）。
    课堂进行中时 best-effort 通知该设备关闭签到弹窗。
    """
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = await run_db(
            assign_seat_binding,
            session_id=int(session_id),
            student_id=req.student_id,
            device_id=req.device_id,
            actor=actor,
            ip=ip,
            user_agent=ua,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 进行中课堂：通知该设备关闭签到弹窗（失败不影响补签结果）
    if res.get("session_active"):
        try:
            await send_command_to_device(
                req.device_id,
                module="classroom",
                action="class_checkin_assigned",
                data={
                    **{key:res[key] for key in ("server_instance_id","binding_revision","expires_at_utc","identity_valid")},
                    "session_id": int(session_id),
                    "student_id": req.student_id,
                    "student_name": res.get("student_name", ""),
                },
                timeout=3.0,
            )
        except Exception:
            pass

    # 通知教师端（admin WS）刷新
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "assign_seat",
            "device_id": req.device_id,
            "student_id": req.student_id,
            "student_name": res.get("student_name", ""),
            "session_id": int(session_id),
        })
    except Exception:
        pass

    return res


@router.delete("/{session_id}/roster/{student_id}")
async def roster_remove(session_id: int, student_id: str, current_user: dict = Depends(require_password_changed)):
    """从本课堂名册中移除某学生。"""
    actor = str(current_user.get("sub") or "")
    found = remove_student_from_session_roster(
        session_id=int(session_id),
        student_id=student_id,
        actor=actor,
    )
    if not found:
        raise HTTPException(status_code=404, detail="roster entry not found")
    return {"ok": True}


class RemoveMemberRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field("", max_length=200)


@router.post("/{session_id}/remove-member")
async def remove_member(
    session_id: int,
    req: RemoveMemberRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """硬移除某学生在本课堂的签到记录 + 名册行（修正误签数据，写审计）。

    与 unbind（软解绑、仅标记）不同：本端点彻底删除该生在本课的 binding + roster 行，
    让历史课堂的列表与出勤统计干净。归属：教师仅能动自己创建的课，admin 任意。
    """
    actor = current_username(current_user)
    ip, ua = get_request_meta(request)

    def work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        try:
            return remove_session_member(
                session_id=int(session_id),
                student_id=req.student_id,
                actor=actor,
                reason=req.reason,
                ip=ip,
                user_agent=ua,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    res = await run_db(work)

    # 移除时该生仍绑定在设备上（进行中的课堂）→ 通知该设备登出清退
    active_device_id = str(res.get("active_device_id") or "") if isinstance(res, dict) else ""
    if active_device_id:
        await _push_signout_cleanup(
            [active_device_id], session_id=int(session_id), student_id=req.student_id,
            log_tag=f"remove_member:{session_id}",
        )

    # best-effort 通知教师端（admin WS），让其它管理端实时刷新课堂列表。失败静默。
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({
            "type": "checkin_update",
            "event": "member_remove",
            "student_id": req.student_id,
        })
    except Exception:
        pass

    return res


class MakeupMarkRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)
    original_session_ids: List[int] = Field(..., min_length=1)
    note: str = Field("", max_length=200)


class MakeupUnmarkRequest(BaseModel):
    student_id: str = Field(..., min_length=1, max_length=64)


@router.post("/{session_id}/makeup/mark")
async def makeup_mark(session_id: int, req: MakeupMarkRequest, current_user: dict = Depends(require_password_changed)):
    """把该生在本课标为补课，并关联其漏掉的若干节课。"""
    actor = current_username(current_user)
    def work():
        detail = get_class_session_detail(int(session_id))
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        _assert_session_owner(detail["session"], current_user)
        in_roster = any(str(r.get("student_id")) == req.student_id for r in (detail.get("roster") or []))
        if not in_roster:
            add_students_to_session_roster(session_id=int(session_id), student_ids=[req.student_id], actor=actor)
        try:
            return mark_makeup(
                session_id=int(session_id),
                student_id=req.student_id,
                original_session_ids=req.original_session_ids,
                note=req.note,
                actor=actor,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    return await run_db(work)


@router.post("/{session_id}/makeup/unmark")
async def makeup_unmark(session_id: int, req: MakeupUnmarkRequest, current_user: dict = Depends(require_password_changed)):
    """取消该生在本课的补课标记（删关联 + 状态回退）。"""
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = unmark_makeup(session_id=int(session_id), student_id=req.student_id,
                            actor=current_username(current_user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


@router.post("/{session_id}/makeup/unmark-origin")
async def makeup_unmark_origin(session_id: int, req: MakeupUnmarkRequest, current_user: dict = Depends(require_password_changed)):
    """从原课(漏课)一侧取消该生补课：session_id = 原课。删 (student, *, original) 链接 +
    （若补课课次不再补任何课）回退那节课该生状态。与 makeup/unmark（按补课课取消）对称。"""
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    try:
        res = await run_db(
            unmark_makeup_link,
            original_session_id=int(session_id),
            student_id=req.student_id,
            actor=current_username(current_user),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


class BatchMakeupMarkRequest(BaseModel):
    student_ids: List[str] = Field(..., min_length=1, max_length=500)
    original_session_ids: List[int] = Field(..., min_length=1)
    note: str = Field("", max_length=200)


@router.post("/{session_id}/makeup/batch-mark")
async def makeup_batch_mark(
    session_id: int,
    req: BatchMakeupMarkRequest,
    current_user: dict = Depends(require_password_changed),
):
    """批量补课：为多名学生把本课标为 makeup 并关联同一批漏课。"""
    actor = current_username(current_user)
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    roster_ids = {str(r.get("student_id")) for r in (detail.get("roster") or [])}

    def _work():
        out = []
        for raw in req.student_ids:
            stu = str(raw or "").strip()
            if not stu:
                continue
            try:
                if stu not in roster_ids:
                    add_students_to_session_roster(session_id=int(session_id), student_ids=[stu], actor=actor)
                r = mark_makeup(
                    session_id=int(session_id), student_id=stu,
                    original_session_ids=req.original_session_ids, note=req.note, actor=actor,
                )
                out.append({"student_id": stu, "created": r.get("created", []), "skipped": r.get("skipped", [])})
            except ValueError as e:
                out.append({"student_id": stu, "error": str(e)})
        return out

    results = await run_db(_work)
    return {"ok": True, "results": results}


class BatchUnbindRequest(BaseModel):
    student_ids: List[str] = Field(..., min_length=1, max_length=500)
    reason: str = Field("", max_length=200)


@router.post("/{session_id}/unbind/batch")
async def unbind_batch(
    session_id: int,
    req: BatchUnbindRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """批量解绑选中的多名学生。"""
    actor = str(current_user.get("sub") or "")
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    ip, ua = get_request_meta(request)

    def _work():
        unbound, skipped = [], []
        for raw in req.student_ids:
            stu = str(raw or "").strip()
            if not stu:
                continue
            try:
                r = teacher_unbind_student(
                    session_id=int(session_id), student_id=stu,
                    reason=req.reason, actor=actor, ip=ip, user_agent=ua,
                )
                unbound.append({"student_id": stu, "device_id": str(r.get("device_id") or "")})
            except ValueError as e:
                skipped.append({"student_id": stu, "error": str(e)})
        return unbound, skipped

    unbound, skipped = await run_db(_work)

    device_ids = [u["device_id"] for u in unbound if u["device_id"]]
    if device_ids:
        await _push_signout_cleanup(
            device_ids, session_id=int(session_id),
            log_tag=f"unbind_batch:{session_id}",
        )
    try:
        from ..websocket import device_hub as _hub
        await _hub._notify_subscribers({"type": "checkin_update", "event": "unbind"})
    except Exception:
        pass

    return {"ok": True, "unbound": unbound, "skipped": skipped}


class BatchAttendanceRequest(BaseModel):
    student_ids: List[str] = Field(..., min_length=1, max_length=500)
    # present = 手动补签（配合前端「添加学员并补签」批量入册+标记一步完成）
    status: Literal["", "auto", "present", "absent", "leave", "late", "early_leave"] = "auto"
    # None = 保留各学生原备注；传字符串才统一覆盖写。
    note: Optional[str] = Field(None, max_length=200)


@router.post("/{session_id}/attendance/batch-mark")
async def attendance_batch_mark(
    session_id: int,
    req: BatchAttendanceRequest,
    current_user: dict = Depends(require_password_changed),
):
    """批量标记考勤状态（请假/缺勤/迟到/早退/清除）。不在名册的学生先入册。"""
    actor = str(current_user.get("sub") or "")
    detail = get_class_session_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_session_owner(detail["session"], current_user)
    roster_ids = {str(r.get("student_id")) for r in (detail.get("roster") or [])}

    def _work():
        marked, skipped = [], []
        for raw in req.student_ids:
            stu = str(raw or "").strip()
            if not stu:
                continue
            try:
                if stu not in roster_ids:
                    add_students_to_session_roster(session_id=int(session_id), student_ids=[stu], actor=actor)
                mark_session_attendance(
                    session_id=int(session_id), student_id=stu,
                    status=req.status, note=req.note, actor=actor,
                )
                marked.append(stu)
            except ValueError as e:
                skipped.append({"student_id": stu, "error": str(e)})
        return marked, skipped

    marked, skipped = await run_db(_work)
    return {"ok": True, "marked": marked, "skipped": skipped}


class DeleteSessionsRequest(BaseModel):
    session_ids: List[int] = Field(..., min_length=1)


@router.post("/delete")
async def delete_sessions(req: DeleteSessionsRequest, current_user: dict = Depends(require_password_changed)):
    """删除历史课堂（不允许删除进行中的课堂）。"""
    try:
        count = delete_class_sessions(req.session_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "deleted_count": count}


def _assert_session_owner(session: dict, current_user: dict) -> None:
    """teacher 仅能改自己创建的课；admin 任意。不通过 → 403。"""
    if is_admin(current_user):
        return
    if str(session.get("created_by") or "") != current_username(current_user):
        raise HTTPException(status_code=403, detail="无权操作该课堂")


def _get_target_devices(detail: dict) -> list[str]:
    session = detail.get("session", {})
    try:
        import json
        return json.loads(session.get("target_device_ids_json", "[]"))
    except Exception:
        return []


# ── 预约上课定时触发器 ──
# 单 tick 抽出来,既便于单测直接驱动 (不需要 asyncio.sleep),也让 app.py 中的循环保持最简。

async def run_checkout_auto_start_tick(now_iso_str: str | None = None) -> dict:
    """扫描已进入快下课自动签退窗口的活跃课堂，自动发起签退并下发给已签到设备。"""
    from datetime import datetime as _dt

    now_iso_str = now_iso_str or _dt.now().isoformat(timespec="seconds")
    started = 0
    errors = 0
    due = await run_db(find_sessions_due_for_auto_checkout, now_iso_str, limit=50)
    for sess in due:
        sid = int(sess.get("id", 0) or 0)
        if sid <= 0:
            continue
        try:
            res = await run_db(start_session_checkout, session_id=sid, auto=True)
            if res.get("already_started"):
                continue
            started += 1
            updated_sess = res.get("session") or sess
            targets = res.get("targets") or []
            await _dispatch_checkout_to_bindings(
                updated_sess, targets, log_prefix="class_session:auto_checkout",
            )
            try:
                from ..websocket import device_hub as _hub
                await _hub._notify_subscribers({
                    "type": "checkin_update",
                    "event": "checkout_start",
                    "session_id": sid,
                    "auto": True,
                    "target_count": len(targets),
                })
            except Exception:
                pass
            _logger.info("auto checkout started for session %d (targets=%d)", sid, len(targets))
        except Exception:
            errors += 1
            _logger.exception("auto checkout start failed for session %s", sid)
    return {"started": started, "errors": errors, "total": len(due)}


