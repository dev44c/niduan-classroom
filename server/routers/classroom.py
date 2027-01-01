"""课堂管理路由：锁屏/解锁 + 应用黑白名单策略下发。"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..audit import write_audit
from ..classroom.commands import control_devices
from ..auth import require_password_changed
from ..scoping import assert_device_scope, creator_filter_for, is_admin, current_username
from ..random_pick_core import _json_str_list, _decide_random_pick_round, select_draw, PICK_ERROR_MESSAGES
from ..random_pick_public import draw_metadata, validate_binding, persist_reveal, persist_bound_draw
from ..db import (
    get_all_devices,
    get_device_binding_map,
    get_command_target_ids_by_group_ids,
    get_sync_logs_by_module_actions,
    list_classroom_app_policies,
    replace_classroom_app_policies,
    create_classroom_interaction_session,
    list_classroom_interaction_sessions,
    list_quick_quiz_history,
    close_classroom_interaction_session,
    get_classroom_interaction_detail,
    update_classroom_interaction_extras,
    get_classroom_interaction_session,
    get_random_pick_round,
    save_random_pick_round,
    get_student_avatar_file_id_map,
    list_app_policy_templates,
    get_app_policy_template,
    create_app_policy_template,
    update_app_policy_template,
    delete_app_policy_template,
    list_app_policy_schedules,
    get_app_policy_schedule,
    create_app_policy_schedule,
    update_app_policy_schedule,
    delete_app_policy_schedule,
    query_enforcement_logs,
    list_classroom_app_policy_keywords,
    replace_classroom_app_policy_keywords,
    add_classroom_app_policy_keyword,
    delete_classroom_app_policy_keyword,
    get_app_policy_setting,
    set_app_policy_setting,
)
from ..db.crud import (
    _UNSET,
    now_iso,
    list_app_policies,
    insert_app_policy,
    update_app_policy as crud_update_app_policy,  # 别名:避免被本模块 async def update_app_policy(/app-policy 旧端点)遮蔽
    delete_app_policy,
    resolve_app_policy_enabled,
    resolve_app_policy_enabled_detail,
    get_app_policy_enable_overrides,
    upsert_app_policy_enable_override,
    reset_app_policy_enable_overrides,
    list_app_policies_for_device,
    list_app_policy_keywords_for_device,
    is_device_bigscreen,
    get_all_device_ids,
    list_devices_for_teacher,
    list_groups_for_teacher,
    get_app_policy as crud_get_app_policy,
    find_app_policy_dups as crud_find_app_policy_dups,
    get_device_ids_by_group_ids,
    list_students,
    get_student_by_id,
    get_last_student_for_device,
)
from ..db import get_device
from ..db.aio import run_db
from ..rule_dedup import enforce_no_duplicate
from ..websocket import device_hub
from ..websocket.handlers import batch_send_command, batch_sync_config, batch_send_command_or_enqueue, batch_send_command_nowait_or_enqueue, send_command_to_device
from ..websocket.policy_sync import (
    set_policy_version,
    schedule_policy_sync,
    dispatch_policy_sync_now,
)

from ..license_guard import require_any_feature, require_feature

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/classroom", tags=["课堂控制"], dependencies=[Depends(require_any_feature("classroom.lock", "classroom.process", "classroom.checkin"))])

_ACTION_MAP = {
    "lock": "lock_screen",
    "unlock": "unlock_screen",
    "lock_screen": "lock_screen",
    "unlock_screen": "unlock_screen",
}

_PROCESS_NAME_RE = re.compile(r"^[a-zA-Z0-9 ._-]{1,64}$")


class ClassroomCommandRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    action: Literal["lock", "unlock", "lock_screen", "unlock_screen"]
    message: str = ""
    bg_color: str = ""
    text_color: str = ""
    title: str = ""
    lock_input: bool = False
    lock_keyboard: bool = True
    lock_mouse: bool = True
    lock_sound: bool = False


class ClassroomPolicyItem(BaseModel):
    process_name: str
    policy_type: Literal["blacklist", "whitelist"]
    enabled: bool = True
    auto_start: bool = False
    start_command: str = ""


class ClassroomPolicyUpdateRequest(BaseModel):
    items: List[ClassroomPolicyItem] = Field(default_factory=list)


class ClassroomPolicyDispatchRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


class ClassroomPolicyApplyRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    dry_run: bool = False


class ClassroomReceiptResponse(BaseModel):
    id: int
    device_id: str
    module: str
    action: str
    status: str
    message: str
    created_at: str


# ===== App Policy 重构：模板/计划/守护 =====

class ClassroomPolicyPushRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    guardian_enabled: Optional[bool] = None
    guardian_interval_sec: Optional[int] = None


class ClassroomPolicyApplyRequestV2(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    dry_run: bool = False
    guardian_enabled: Optional[bool] = None
    guardian_interval_sec: Optional[int] = None


class AppPolicyTemplateCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    description: str = Field("", max_length=200)
    items: List[ClassroomPolicyItem] = Field(default_factory=list)
    guardian_enabled: bool = False
    guardian_interval_sec: int = Field(5, ge=1, le=60)


class AppPolicyTemplateUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=60)
    description: Optional[str] = Field(None, max_length=200)
    items: Optional[List[ClassroomPolicyItem]] = None
    guardian_enabled: Optional[bool] = None
    guardian_interval_sec: Optional[int] = Field(None, ge=1, le=60)


class AppPolicyTemplateApplyRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


class AppPolicyScheduleCreateRequest(BaseModel):
    name: str = Field("", max_length=60)
    template_id: int = Field(..., ge=1)
    schedule_type: Literal["once", "recurring"] = "once"
    activate_at: str = ""
    deactivate_at: str = ""
    days: str = ""
    start_time: str = ""
    end_time: str = ""
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


class AppPolicyScheduleUpdateRequest(BaseModel):
    name: Optional[str] = None
    template_id: Optional[int] = None
    schedule_type: Optional[Literal["once", "recurring"]] = None
    activate_at: Optional[str] = None
    deactivate_at: Optional[str] = None
    days: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    device_ids: Optional[List[str]] = None
    group_ids: Optional[List[int]] = None
    enabled: Optional[bool] = None


class InteractionTargetRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


class RollcallStartRequest(InteractionTargetRequest):
    title: str = ""
    duration_sec: int = Field(60, ge=5, le=600)


class QuickAnswerStartRequest(InteractionTargetRequest):
    question: str = ""
    duration_sec: int = Field(30, ge=5, le=300)


class PollStartRequest(InteractionTargetRequest):
    question: str = ""
    options: List[str] = Field(default_factory=list)
    duration_sec: int = Field(120, ge=10, le=1800)


class InteractionCloseRequest(BaseModel):
    session_id: int = Field(..., ge=1)
    notify_clients: bool = True


class PollShowResultsRequest(BaseModel):
    session_id: int = Field(..., ge=1)


class RandomPickStartRequest(InteractionTargetRequest):
    teaching_class_id: int = Field(0, ge=0)
    sync_reveal: bool = False
    new_round: bool = False
    title: str = "随机选人"
    pick_count: int = Field(1, ge=1, le=5)
    designated_device_ids: List[str] = Field(default_factory=list)
    skip_animation: bool = False
    # 非空 → 名册抽选（无需设备）：按班级学生名单随机抽取
    class_names: List[str] = Field(default_factory=list)


class RandomPickRevealRequest(BaseModel):
    draw_id: str = Field('', max_length=80)
    session_id: int = Field(..., ge=1)
    draw_no: int = Field(0, ge=0)
    revealed_count: int = Field(0, ge=0, le=5)


class QuizOption(BaseModel):
    text: str = ""
    images: List[str] = Field(default_factory=list)


class QuickQuizStartRequest(InteractionTargetRequest):
    title: str = ""
    question_type: Literal["single", "multiple", "judge"] = "single"
    stem: str = ""
    stem_images: List[str] = Field(default_factory=list)
    options: List[QuizOption] = Field(default_factory=list)
    correct_answer: List[int] = Field(default_factory=list)
    analysis: str = ""
    source_question_id: Optional[int] = None
    source_bank_id: Optional[int] = None
    duration_sec: int = Field(120, ge=10, le=1800)


class QuickQuizShowResultsRequest(BaseModel):
    session_id: int = Field(..., ge=1)


class NumberBombStartRequest(InteractionTargetRequest):
    title: str = ""
    min_val: int = Field(1, ge=0, le=9999)
    max_val: int = Field(100, ge=0, le=9999)
    bomb: Optional[int] = None
    choices_count: int = Field(6, ge=2, le=12)
    turn_timeout_sec: int = Field(12, ge=5, le=60)
    enable_effects: bool = True


class NumberBombSessionRequest(BaseModel):
    session_id: int = Field(..., ge=1)


class InteractionAwardPointsRequest(BaseModel):
    """课堂互动快捷加分：给抢答/随机选人/小测等互动中表现好的学生加积分。"""
    session_id: int = Field(..., ge=1)
    device_ids: List[str] = Field(default_factory=list)
    delta: int = Field(..., ge=1, le=1000)
    reason_text: str = ""
    currency: str = ""


_MAX_INTERACTION_TITLE_LEN = 100
_MAX_INTERACTION_QUESTION_LEN = 200
_MAX_INTERACTION_OPTION_LEN = 60
_MAX_INTERACTION_OPTION_COUNT = 8


def _audit(
    action: str,
    result: str,
    request: Request,
    current_user: dict,
    device_id: str = "",
    detail: str = "",
) -> None:
    write_audit(
        action=action,
        result=result,
        request=request,
        current_user=current_user,
        device_id=device_id,
        detail=detail,
    )


def _sanitize_device_ids(device_ids: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for device_id in device_ids:
        if not isinstance(device_id, str):
            continue
        value = device_id.strip()
        if not value or len(value) > 64:
            continue
        if value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


def _sanitize_group_ids(group_ids: List[int]) -> List[int]:
    cleaned: List[int] = []
    seen = set()
    for group_id in group_ids:
        try:
            value = int(group_id)
        except Exception:
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


def _resolve_target_device_ids(device_ids: List[str], group_ids: List[int]) -> List[str]:
    targets: List[str] = []
    seen = set()

    for device_id in _sanitize_device_ids(device_ids):
        if device_id in seen:
            continue
        seen.add(device_id)
        targets.append(device_id)

    for device_id in get_command_target_ids_by_group_ids(_sanitize_group_ids(group_ids)):
        if device_id in seen:
            continue
        seen.add(device_id)
        targets.append(device_id)

    return targets


def _sanitize_text(raw: str, *, max_len: int) -> str:
    value = str(raw or "").strip()
    if len(value) > max_len:
        value = value[:max_len]
    return value


def _normalize_poll_options(options: List[str]) -> List[str]:
    normalized: List[str] = []
    seen = set()
    for item in options or []:
        v = _sanitize_text(item, max_len=_MAX_INTERACTION_OPTION_LEN)
        if not v:
            continue
        if v in seen:
            continue
        seen.add(v)
        normalized.append(v)
        if len(normalized) >= _MAX_INTERACTION_OPTION_COUNT:
            break
    return normalized


def _validate_process_name(raw: str) -> str:
    value = (raw or "").strip().lower()
    if not value:
        raise ValueError("process_name 不能为空")
    if not _PROCESS_NAME_RE.match(value):
        raise ValueError("process_name 仅允许字母/数字/空格/._-，长度 1-64")
    return value


def _normalize_policy_items(items: List[ClassroomPolicyItem]) -> List[dict]:
    normalized: List[dict] = []
    seen = set()

    if len(items) > 200:
        raise ValueError("策略条目不能超过 200")

    for item in items:
        process_name = _validate_process_name(item.process_name)
        if process_name in seen:
            continue
        seen.add(process_name)

        policy_type = str(item.policy_type).strip().lower()
        start_command = str(item.start_command or "").strip()
        if len(start_command) > 300:
            raise ValueError(f"start_command 过长: {process_name}")

        if policy_type == "blacklist":
            # 黑名单永不自动启动，避免误操作。
            auto_start = False
            start_command = ""
        else:
            auto_start = bool(item.auto_start)
            if auto_start and not start_command:
                raise ValueError(f"白名单自动启动缺少 start_command: {process_name}")

        normalized.append(
            {
                "process_name": process_name,
                "policy_type": policy_type,
                "enabled": bool(item.enabled),
                "auto_start": auto_start,
                "start_command": start_command,
            }
        )

    return normalized


def _resolve_layer_target_devices(layer: str, target_id: str) -> Optional[List[str]]:
    """按分层作用域解析受影响的设备列表（global 返回 None 表示全部在线设备）。"""
    if layer == "device":
        tid = str(target_id or "").strip()
        return [tid] if tid else None
    if layer == "group":
        try:
            gid = int(str(target_id or "").strip())
            return list(get_device_ids_by_group_ids([gid]))
        except Exception:
            return None
    return None


async def _auto_push_if_enabled(target_device_ids: Optional[List[str]] = None) -> dict:
    """声明式"保存即下发"：递增无碰撞版本号并走非阻塞统一同步总线（排除大屏、无超时阻塞）。"""
    await run_db(_bump_policy_version)
    return schedule_policy_sync("app_policy", target_device_ids)


def _build_policy_payload() -> dict:
    rows = list_classroom_app_policies()
    items = [
        {
            "process_name": row.process_name,
            "policy_type": row.policy_type,
            "enabled": bool(row.enabled),
            "auto_start": bool(row.auto_start),
            "start_command": row.start_command,
        }
        for row in rows
    ]
    keyword_rows = list_classroom_app_policy_keywords()
    keywords = [
        {"keyword": r.keyword, "enabled": bool(r.enabled)}
        for r in keyword_rows
    ]
    try:
        blacklist_enabled, whitelist_enabled = resolve_app_policy_enabled("", None)
    except Exception:
        blacklist_enabled = get_app_policy_setting("blacklist_enabled") != "0"
        whitelist_enabled = get_app_policy_setting("whitelist_enabled") == "1"
    ver = get_app_policy_setting("policy_version") or now_iso()
    return {
        "policy_version": ver,
        "version": ver,
        "items": items,
        "keywords": keywords,
        "blacklist_enabled": blacklist_enabled,
        "whitelist_enabled": whitelist_enabled,
    }


# ===== 三层继承：声明式合并 + 保存即下发 (v68，镜像 netguard build_device_config / _bump_and_push) =====


def _device_group_id(device_id: str) -> Optional[int]:
    """查设备所属分组 id（无则 None），用于三层 group 层匹配。镜像 netguard.build_device_config。"""
    try:
        dev = get_device(device_id)
        if dev is not None:
            gid = getattr(dev, "group_id", None)
            if gid:
                return int(gid)
    except Exception:
        pass
    return None


def build_app_policy_config(device_id: str) -> dict:
    """汇总某设备适用的三层合并应用管控策略，作为客户端 sync 与 effective 预演的 payload。

    - 教室大屏设备（is_bigscreen=1）返回空禁用策略，绝不误杀大屏展示软件。
    - 普通学生机按 global→group→device 合并 enabled=1 规则与关键词，启用意图按
      device>group>global 回退解析并附带生效来源（blacklist_source/whitelist_source）。
    """
    ver = get_app_policy_setting("policy_version") or "0"
    if is_device_bigscreen(device_id):
        return {
            "policy_version": ver,
            "version": ver,
            "is_bigscreen": True,
            "items": [],
            "keywords": [],
            "blacklist_enabled": False,
            "blacklist_source": "bigscreen",
            "whitelist_enabled": False,
            "whitelist_source": "bigscreen",
            "protection": [],
        }

    group_id = _device_group_id(device_id)

    items = [
        {
            "match_type": r.match_type,
            "match_value": r.match_value,
            "process_name": r.process_name or (r.match_value if r.match_type == "name" else ""),
            "policy_type": r.policy_type,
            "auto_start": bool(r.auto_start),
            "start_command": r.start_command,
            "source": r.layer,
        }
        for r in list_app_policies_for_device(device_id, group_id)
    ]
    keywords = [
        {
            "keyword": k.keyword,
            "match_type": getattr(k, "match_type", "name") or "name",
            "layer": getattr(k, "layer", "global") or "global",
            "source": getattr(k, "layer", "global") or "global",
            "enabled": bool(getattr(k, "enabled", 1)),
        }
        for k in list_app_policy_keywords_for_device(device_id, group_id)
    ]
    detail = resolve_app_policy_enabled_detail(device_id, group_id)
    from ..db.crud import get_device_process_protection
    protection = get_device_process_protection(device_id) or {}

    return {
        "policy_version": ver,
        "version": ver,  # 兼容旧字段名
        "is_bigscreen": False,
        "items": items,
        "keywords": keywords,
        "blacklist_enabled": bool(detail["blacklist_enabled"]),
        "blacklist_source": detail["blacklist_source"],
        "whitelist_enabled": bool(detail["whitelist_enabled"]),
        "whitelist_source": detail["whitelist_source"],
        "protection": protection.get("processes", []) if isinstance(protection, dict) else [],
    }


def _bump_policy_version() -> str:
    """策略变更后生成无碰撞版本号，写库并同步内存 policy_versions（用于 heartbeat_ack 自愈）。"""
    version = uuid.uuid4().hex[:12]
    set_app_policy_setting("policy_version", version)
    set_policy_version("app_policy", version)
    return version


async def _push_policy_to_all_devices(target_device_ids: Optional[List[str]] = None) -> dict:
    """非阻塞调度策略同步到在线设备（大屏自动排除、离线重连自动收敛、无 sync_logs 超时污染）。"""
    return schedule_policy_sync("app_policy", target_device_ids)


async def _bump_and_push_policy(target_device_ids: Optional[List[str]] = None) -> str:
    """策略变更统一收口：递增无碰撞 policy_version + 非阻塞发后即忘调度（<20ms 返回）。"""
    version = await run_db(_bump_policy_version)
    schedule_policy_sync("app_policy", target_device_ids)
    return version


@router.post("/command")
async def command(req: ClassroomCommandRequest, current_user: dict = Depends(require_password_changed)):
    """批量下发课堂锁屏/解锁命令。离线设备自动入队，上线后补发。"""
    action = _ACTION_MAP.get(req.action)
    if not action:
        raise HTTPException(status_code=400, detail="不支持的 action")
    return await control_devices(
        current_user, action=action, device_ids=req.device_ids,
        options=req.model_dump(exclude={"device_ids", "action"}),
    )


class LockSettingsRequest(BaseModel):
    message: str = ""
    bg_color: str = ""
    text_color: str = ""
    title: str = ""
    lock_input: bool = False
    lock_keyboard: bool = True
    lock_mouse: bool = True
    lock_sound: bool = False


@router.get("/lock-settings")
async def get_lock_settings(current_user: dict = Depends(require_password_changed)):
    """获取已保存的锁屏默认设置。"""
    _ = current_user
    import json as _json
    from ..db import get_app_policy_setting
    try:
        saved = _json.loads(get_app_policy_setting("lock_screen_defaults") or "{}")
    except Exception:
        saved = {}
    return {"ok": True, "settings": saved}


@router.put("/lock-settings")
async def update_lock_settings(req: LockSettingsRequest, current_user: dict = Depends(require_password_changed)):
    """保存锁屏默认设置，下次锁屏时自动应用。"""
    _ = current_user
    import json as _json
    from ..db import set_app_policy_setting
    data: dict = {}
    if req.message:
        data["message"] = req.message.strip()[:200]
    if req.bg_color:
        data["bg_color"] = req.bg_color.strip()[:20]
    if req.text_color:
        data["text_color"] = req.text_color.strip()[:20]
    if req.title:
        data["title"] = req.title.strip()[:50]
    data["lock_input"] = req.lock_input
    data["lock_keyboard"] = req.lock_keyboard
    data["lock_mouse"] = req.lock_mouse
    data["lock_sound"] = req.lock_sound
    set_app_policy_setting("lock_screen_defaults", _json.dumps(data, ensure_ascii=False))
    return {"ok": True, "settings": data}


class InputLockRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    action: Literal["lock", "unlock"]
    lock_keyboard: bool = True
    lock_mouse: bool = True


@router.post("/input-lock")
async def input_lock_command(req: InputLockRequest, current_user: dict = Depends(require_password_changed)):
    """批量锁定/解锁学生键盘鼠标。"""
    device_ids = _sanitize_device_ids(req.device_ids)
    if not device_ids:
        raise HTTPException(status_code=400, detail="device_ids 不能为空")
    from ..authz import assert_user_feature
    from ..scoping import assert_device_scope
    await assert_user_feature(current_user, "classroom.lock")
    await assert_device_scope(current_user, device_ids=device_ids)

    if req.action == "lock":
        action = "lock_input"
        data = {"lock_keyboard": req.lock_keyboard, "lock_mouse": req.lock_mouse}
    else:
        action = "unlock_input"
        data = {}

    results = await batch_send_command_nowait_or_enqueue(
        device_ids,
        module="classroom",
        action=action,
        data=data,
        ttl_sec=3600,
        log_message=f"classroom:{action}",
    )
    # 持久化键鼠锁定状态，以便设备重连时自动同步
    try:
        from ..db.crud import batch_set_device_input_lock
        if req.action == "lock":
            batch_set_device_input_lock(device_ids, {"lock_keyboard": req.lock_keyboard, "lock_mouse": req.lock_mouse})
        else:
            batch_set_device_input_lock(device_ids, {})
    except Exception:
        import logging
        logging.getLogger(__name__).exception("batch_set_device_input_lock failed")

    # 通知 admin WS，让仪表盘设备缩略图实时刷新键鼠锁定徽标
    try:
        from ..websocket import device_hub
        for did in device_ids:
            await device_hub._notify_subscribers({
                "type": "device_state_changed",
                "device_id": did,
                "input_lock": req.action == "lock",
            })
    except Exception:
        import logging
        logging.getLogger(__name__).exception("broadcast input_lock state failed")
    queued_count = sum(1 for r in results.values() if r.get("queued"))
    return {"ok": True, "results": results, "queued_count": queued_count}


class DesktopLockRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    action: Literal["lock", "unlock"]


@router.post("/desktop-lock")
async def desktop_lock_command(req: DesktopLockRequest, current_user: dict = Depends(require_password_changed)):
    """锁定/解锁"到桌面"：非桌面窗口会被立即最小化。"""
    device_ids = _sanitize_device_ids(req.device_ids)
    if not device_ids:
        raise HTTPException(status_code=400, detail="device_ids 不能为空")
    from ..authz import assert_user_feature
    from ..scoping import assert_device_scope
    await assert_user_feature(current_user, "classroom.lock")
    await assert_device_scope(current_user, device_ids=device_ids)
    action = "lock_desktop" if req.action == "lock" else "unlock_desktop"
    results = await batch_send_command_nowait_or_enqueue(
        device_ids,
        module="classroom",
        action=action,
        data={},
        ttl_sec=3600,
        log_message=f"classroom:{action}",
    )
    # 持久化"锁定到桌面"状态，设备重连时由 sync provider 自动重发
    try:
        from ..db.crud import batch_set_device_desktop_lock
        batch_set_device_desktop_lock(device_ids, req.action == "lock")
    except Exception:
        import logging
        logging.getLogger(__name__).exception("batch_set_device_desktop_lock failed")
    # 通知 admin WS，让仪表盘设备缩略图实时刷新"锁定到桌面"徽标
    try:
        from ..websocket import device_hub
        for did in device_ids:
            await device_hub._notify_subscribers({
                "type": "device_state_changed",
                "device_id": did,
                "desktop_lock": req.action == "lock",
            })
    except Exception:
        import logging
        logging.getLogger(__name__).exception("broadcast desktop_lock state failed")
    queued_count = sum(1 for r in results.values() if r.get("queued"))
    return {"ok": True, "results": results, "queued_count": queued_count}


class HotkeyBlockRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    action: Literal["block", "unblock"]


@router.post("/hotkey-block")
async def hotkey_block_command(req: HotkeyBlockRequest, current_user: dict = Depends(require_password_changed)):
    """屏蔽/恢复 Win+L / Alt+Tab / Ctrl+Esc 等系统热键。"""
    device_ids = _sanitize_device_ids(req.device_ids)
    if not device_ids:
        raise HTTPException(status_code=400, detail="device_ids 不能为空")
    from ..authz import assert_user_feature
    from ..scoping import assert_device_scope
    await assert_user_feature(current_user, "classroom.lock")
    await assert_device_scope(current_user, device_ids=device_ids)
    action = "block_hotkeys" if req.action == "block" else "unblock_hotkeys"
    results = await batch_send_command_nowait_or_enqueue(
        device_ids,
        module="classroom",
        action=action,
        data={},
        ttl_sec=3600,
        log_message=f"classroom:{action}",
    )
    # 持久化"屏蔽系统热键"状态，设备重连时由 sync provider 自动重发
    try:
        from ..db.crud import batch_set_device_hotkey_block
        batch_set_device_hotkey_block(device_ids, req.action == "block")
    except Exception:
        import logging
        logging.getLogger(__name__).exception("batch_set_device_hotkey_block failed")
    # 通知 admin WS，让仪表盘设备缩略图实时刷新"屏蔽系统热键"徽标
    try:
        from ..websocket import device_hub
        for did in device_ids:
            await device_hub._notify_subscribers({
                "type": "device_state_changed",
                "device_id": did,
                "hotkey_block": req.action == "block",
            })
    except Exception:
        import logging
        logging.getLogger(__name__).exception("broadcast hotkey_block state failed")
    queued_count = sum(1 for r in results.values() if r.get("queued"))
    return {"ok": True, "results": results, "queued_count": queued_count}


@router.get("/app-policy")
async def get_app_policy(current_user: dict = Depends(require_password_changed)):
    _ = current_user
    return {"ok": True, "policy": _build_policy_payload()}


# DEPRECATED(2026-06): 旧单层规则替换端点。规则编辑统一走三层 /app-policies/*；
# 本端点仅余 back-compat + 测试覆盖，Web UI 不再调用。
@router.put("/app-policy")
async def update_app_policy(req: ClassroomPolicyUpdateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    try:
        normalized = _normalize_policy_items(req.items)
    except ValueError as e:
        _audit("classroom.app_policy.update", "failed", request, current_user, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))

    count = replace_classroom_app_policies(normalized)
    _audit("classroom.app_policy.update", "success", request, current_user, detail=f"items={count}")
    await _auto_push_if_enabled()
    return {"ok": True, "count": count, "policy": _build_policy_payload()}


@router.post("/app-policy/push")
async def push_app_policy(req: ClassroomPolicyPushRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """手动把当前三层合并策略即时发后即忘推送到选中设备（非阻塞，不等待 42s×N 串行回执）。"""
    def _prep():
        targets_list = _resolve_target_device_ids(req.device_ids, req.group_ids)
        if not targets_list:
            return [], ""
        if req.guardian_interval_sec is not None:
            set_app_policy_setting("guardian_interval_sec", str(max(1, int(req.guardian_interval_sec))))
        # 递增版本保证即使客户端曾缓存旧版本也会重新落盘并触发一次即时执行
        ver = _bump_policy_version()
        return targets_list, ver

    targets, version = await run_db(_prep)
    if not targets:
        _audit("classroom.app_policy.push", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    dispatch = await dispatch_policy_sync_now("app_policy", targets)
    notified = int(dispatch.get("notified", 0))
    online_count = int(dispatch.get("online_count", 0))

    _audit(
        "classroom.app_policy.push",
        "success",
        request,
        current_user,
        detail=f"targets={len(targets)} notified={notified}",
    )
    return {
        "ok": True,
        "notified": notified,
        "online_count": online_count,
        "target_count": len(targets),
        "target_device_ids": targets,
        "policy_version": version,
    }


@router.post("/app-policy/apply")
async def apply_app_policy_endpoint(req: ClassroomPolicyApplyRequestV2, request: Request, current_user: dict = Depends(require_password_changed)):
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.app_policy.apply", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    policy_payload = _build_policy_payload()
    command_data: dict = {
        "policy": policy_payload,
        "dry_run": bool(req.dry_run),
    }
    if req.guardian_enabled is not None:
        command_data["guardian_enabled"] = bool(req.guardian_enabled)
    if req.guardian_interval_sec is not None:
        command_data["guardian_interval_sec"] = max(1, int(req.guardian_interval_sec))
    results = await batch_send_command_or_enqueue(
        targets,
        module="classroom",
        action="apply_app_policy",
        data=command_data,
        timeout=12.0,
        ttl_sec=600,
        log_message=f"classroom:apply_app_policy:{policy_payload['version']}",
    )
    _audit(
        "classroom.app_policy.apply",
        "success",
        request,
        current_user,
        detail=f"targets={len(targets)};dry_run={bool(req.dry_run)}",
    )
    return {"ok": True, "results": results, "target_device_ids": targets, "policy_version": policy_payload["version"]}


@router.get("/app-policy/receipts")
async def get_app_policy_receipts(
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    rows = await run_db(
        get_sync_logs_by_module_actions,
        "classroom", ["apply_app_policy", "sync_push"], limit=limit,
    )
    receipts = [
        ClassroomReceiptResponse(
            id=row.id,
            device_id=row.device_id,
            module=row.module,
            action=row.action,
            status=row.status,
            message=row.message,
            created_at=row.created_at,
        )
        for row in rows
    ]
    return {"ok": True, "receipts": receipts}


# ===== 策略模板 =====

@router.get("/app-policy/templates")
async def list_templates(current_user: dict = Depends(require_password_changed)):
    """应用策略模板。教师只看自己创建的;admin 看全部。"""
    templates = list_app_policy_templates(created_by=creator_filter_for(current_user))
    items = []
    for t in templates:
        try:
            parsed = json.loads(t.items_json)
        except Exception:
            parsed = []
        items.append({
            "id": t.id,
            "name": t.name,
            "description": t.description,
            "category": t.category,
            "items": parsed if isinstance(parsed, list) else [],
            "guardian_enabled": bool(t.guardian_enabled),
            "guardian_interval_sec": t.guardian_interval_sec,
            "created_by": t.created_by,
            "created_at": t.created_at,
            "updated_at": t.updated_at,
        })
    return {"ok": True, "templates": items}


@router.post("/app-policy/templates")
async def create_template(req: AppPolicyTemplateCreateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    try:
        normalized = _normalize_policy_items(req.items)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    template = create_app_policy_template(
        name=req.name.strip(),
        description=req.description.strip(),
        items_json=json.dumps(normalized, ensure_ascii=False),
        guardian_enabled=req.guardian_enabled,
        guardian_interval_sec=req.guardian_interval_sec,
        created_by=str(current_user.get("sub") or ""),
    )
    _audit("classroom.template.create", "success", request, current_user, detail=f"name={req.name}")
    return {"ok": True, "template": _template_to_dict(template)}


@router.put("/app-policy/templates/{template_id}")
async def update_template_endpoint(template_id: int, req: AppPolicyTemplateUpdateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    existing = get_app_policy_template(template_id)
    if not existing:
        raise HTTPException(status_code=404, detail="模板不存在")
    if existing.category == "builtin":
        raise HTTPException(status_code=403, detail="内置模板不可修改")

    updates = {}
    if req.name is not None:
        updates["name"] = req.name.strip()
    if req.description is not None:
        updates["description"] = req.description.strip()
    if req.items is not None:
        try:
            normalized = _normalize_policy_items(req.items)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        updates["items_json"] = json.dumps(normalized, ensure_ascii=False)
    if req.guardian_enabled is not None:
        updates["guardian_enabled"] = req.guardian_enabled
    if req.guardian_interval_sec is not None:
        updates["guardian_interval_sec"] = req.guardian_interval_sec

    template = update_app_policy_template(template_id, **updates)
    _audit("classroom.template.update", "success", request, current_user, detail=f"id={template_id}")
    return {"ok": True, "template": _template_to_dict(template)}


@router.delete("/app-policy/templates/{template_id}")
async def delete_template_endpoint(template_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    existing = get_app_policy_template(template_id)
    if not existing:
        raise HTTPException(status_code=404, detail="模板不存在")
    if existing.category == "builtin":
        raise HTTPException(status_code=403, detail="内置模板不可删除")
    delete_app_policy_template(template_id)
    _audit("classroom.template.delete", "success", request, current_user, detail=f"id={template_id};name={existing.name}")
    return {"ok": True}


@router.post("/app-policy/templates/{template_id}/apply")
async def apply_template(template_id: int, req: AppPolicyTemplateApplyRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    def _load():
        tpl = get_app_policy_template(template_id)
        if not tpl:
            return None, []
        tgts = _resolve_target_device_ids(req.device_ids, req.group_ids)
        return tpl, tgts

    template, targets = await run_db(_load)
    if not template:
        raise HTTPException(status_code=404, detail="模板不存在")
    if not targets:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    try:
        raw_items = json.loads(template.items_json)
    except Exception:
        raw_items = []
    items = raw_items if isinstance(raw_items, list) else []

    active_items = [it for it in items if isinstance(it, dict) and it.get("enabled", True)]
    has_bl = any(str(it.get("policy_type", "")).strip().lower() == "blacklist" for it in active_items)
    has_wl = any(str(it.get("policy_type", "")).strip().lower() == "whitelist" for it in active_items)

    # 空模板（如"自由模式"）或无启用项时，显式关闭黑白名单与守护，避免旧快照继续拦截
    if not active_items or (not has_bl and not has_wl):
        blacklist_enabled = False
        whitelist_enabled = False
        guardian_enabled = False
    else:
        blacklist_enabled = has_bl
        whitelist_enabled = has_wl
        guardian_enabled = bool(template.guardian_enabled) and (blacklist_enabled or whitelist_enabled)

    ver = f"tpl:{template_id}:{uuid.uuid4().hex[:8]}"
    policy_payload = {
        "policy_version": ver,
        "version": ver,
        "items": items,
        "keywords": [],
        "blacklist_enabled": blacklist_enabled,
        "whitelist_enabled": whitelist_enabled,
    }
    sync_msg = {
        "type": "sync",
        "module": "classroom",
        "action": "push",
        "data": {
            "app_policy": policy_payload,
            "guardian_enabled": guardian_enabled,
            "guardian_interval_sec": max(1, int(template.guardian_interval_sec or 5)),
        },
    }

    online = set(device_hub.get_online_devices())
    online_targets = [did for did in targets if did in online]

    async def _send_one(did: str) -> Tuple[str, bool]:
        try:
            sent = await device_hub.send_to_device(did, sync_msg)
            return did, bool(sent)
        except Exception:
            return did, False

    sent_pairs = await asyncio.gather(*(_send_one(did) for did in online_targets)) if online_targets else []
    sync_results = {did: {"ok": ok} for did, ok in sent_pairs}
    notified = sum(1 for _, ok in sent_pairs if ok)

    _audit(
        "classroom.template.apply",
        "success",
        request,
        current_user,
        detail=f"template={template_id};targets={len(targets)};notified={notified};bl={blacklist_enabled};wl={whitelist_enabled}",
    )
    return {
        "ok": True,
        "notified": notified,
        "target_count": len(targets),
        "sync_results": sync_results,
        "apply_results": {},
        "target_device_ids": targets,
        "policy_version": ver,
    }


def _template_to_dict(t) -> dict:
    if t is None:
        return {}
    try:
        items = json.loads(t.items_json)
    except Exception:
        items = []
    return {
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "category": t.category,
        "items": items if isinstance(items, list) else [],
        "guardian_enabled": bool(t.guardian_enabled),
        "guardian_interval_sec": t.guardian_interval_sec,
        "created_by": t.created_by,
        "created_at": t.created_at,
        "updated_at": t.updated_at,
    }


# ===== 定时策略 =====

@router.get("/app-policy/schedules")
async def list_schedules(current_user: dict = Depends(require_password_changed)):
    """定时策略。教师只看自己创建的;admin 看全部。"""
    schedules = list_app_policy_schedules(created_by=creator_filter_for(current_user))
    items = []
    for s in schedules:
        template = get_app_policy_template(s.template_id)
        try:
            dids = json.loads(s.device_ids_json)
        except Exception:
            dids = []
        try:
            gids = json.loads(s.group_ids_json)
        except Exception:
            gids = []
        items.append({
            "id": s.id,
            "name": s.name,
            "template_id": s.template_id,
            "template_name": template.name if template else "",
            "schedule_type": s.schedule_type,
            "activate_at": s.activate_at,
            "deactivate_at": s.deactivate_at,
            "days": s.days,
            "start_time": s.start_time,
            "end_time": s.end_time,
            "device_ids": dids if isinstance(dids, list) else [],
            "group_ids": gids if isinstance(gids, list) else [],
            "enabled": bool(s.enabled),
            "last_activated_at": s.last_activated_at,
            "last_deactivated_at": s.last_deactivated_at,
            "created_by": s.created_by,
            "created_at": s.created_at,
        })
    return {"ok": True, "schedules": items}


@router.post("/app-policy/schedules")
async def create_schedule_endpoint(req: AppPolicyScheduleCreateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    template = get_app_policy_template(req.template_id)
    if not template:
        raise HTTPException(status_code=400, detail="模板不存在")

    if req.schedule_type == "recurring":
        if not req.days or not req.start_time or not req.end_time:
            raise HTTPException(status_code=400, detail="周期计划需指定 days/start_time/end_time")
    elif req.schedule_type == "once":
        if not req.activate_at:
            raise HTTPException(status_code=400, detail="单次计划需指定 activate_at")

    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets and not req.group_ids:
        raise HTTPException(status_code=400, detail="请选择至少一个设备或分组")

    schedule = create_app_policy_schedule(
        name=req.name.strip(),
        template_id=req.template_id,
        schedule_type=req.schedule_type,
        activate_at=req.activate_at,
        deactivate_at=req.deactivate_at,
        days=req.days,
        start_time=req.start_time,
        end_time=req.end_time,
        device_ids_json=json.dumps(_sanitize_device_ids(req.device_ids)),
        group_ids_json=json.dumps(_sanitize_group_ids(req.group_ids)),
        created_by=str(current_user.get("sub") or ""),
    )
    _audit("classroom.schedule.create", "success", request, current_user, detail=f"id={schedule.id}")
    return {"ok": True, "schedule": {"id": schedule.id, "name": schedule.name}}


@router.put("/app-policy/schedules/{schedule_id}")
async def update_schedule_endpoint(schedule_id: int, req: AppPolicyScheduleUpdateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    existing = get_app_policy_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="计划不存在")

    updates = {}
    for field in ("name", "template_id", "schedule_type", "activate_at", "deactivate_at", "days", "start_time", "end_time", "enabled"):
        val = getattr(req, field, None)
        if val is not None:
            updates[field] = val
    if req.device_ids is not None:
        updates["device_ids_json"] = json.dumps(_sanitize_device_ids(req.device_ids))
    if req.group_ids is not None:
        updates["group_ids_json"] = json.dumps(_sanitize_group_ids(req.group_ids))

    update_app_policy_schedule(schedule_id, **updates)
    _audit("classroom.schedule.update", "success", request, current_user, detail=f"id={schedule_id}")
    return {"ok": True}


@router.delete("/app-policy/schedules/{schedule_id}")
async def delete_schedule_endpoint(schedule_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    existing = get_app_policy_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="计划不存在")
    delete_app_policy_schedule(schedule_id)
    _audit("classroom.schedule.delete", "success", request, current_user, detail=f"id={schedule_id}")
    return {"ok": True}


@router.post("/app-policy/schedules/{schedule_id}/toggle")
async def toggle_schedule(schedule_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    existing = get_app_policy_schedule(schedule_id)
    if not existing:
        raise HTTPException(status_code=404, detail="计划不存在")
    new_enabled = not bool(existing.enabled)
    update_app_policy_schedule(schedule_id, enabled=new_enabled)
    _audit("classroom.schedule.toggle", "success", request, current_user, detail=f"id={schedule_id};enabled={new_enabled}")
    return {"ok": True, "enabled": new_enabled}


# ===== 拦截审计日志 =====

@router.get("/app-policy/enforcement-logs")
async def get_enforcement_logs(
    device_id: Optional[str] = Query(None),
    process_name: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    start_time: Optional[str] = Query(None),
    end_time: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    current_user: dict = Depends(require_password_changed),
):
    _ = current_user
    logs = query_enforcement_logs(
        device_id=device_id,
        process_name=process_name,
        action=action,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
    )
    items = [
        {
            "id": log.id,
            "device_id": log.device_id,
            "process_name": log.process_name,
            "action": log.action,
            "policy_type": log.policy_type,
            "policy_version": log.policy_version,
            "success": bool(log.success),
            "message": log.message,
            "client_ts": log.client_ts,
            "received_at": log.received_at,
        }
        for log in logs
    ]
    return {"ok": True, "logs": items}


# ===== 关键词拦截（支持 global / group / device 三层作用域） =====


class KeywordItem(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=100)
    enabled: bool = True
    match_type: Literal["name", "title"] = "name"


class KeywordUpdateRequest(BaseModel):
    keywords: List[KeywordItem] = Field(default_factory=list)
    layer: Literal["global", "group", "device"] = "global"
    target_id: str = ""


class KeywordAddRequest(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=100)
    layer: Literal["global", "group", "device"] = "global"
    target_id: str = ""
    match_type: Literal["name", "title"] = "name"


class WhitelistModeRequest(BaseModel):
    enabled: bool


def _list_keywords_3layer(
    layer: Optional[str] = None,
    target_id: Optional[str] = None,
    *,
    is_admin_user: bool = True,
    username: str = "",
) -> List[dict]:
    from ..db import crud as _crud
    clauses: List[str] = []
    params: List[object] = []
    if layer in ("global", "group", "device"):
        clauses.append("layer=?")
        params.append(layer)
        if layer == "global":
            clauses.append("target_id=''")
        elif target_id is not None and str(target_id).strip() != "":
            clauses.append("target_id=?")
            params.append(str(target_id).strip())
    elif target_id is not None and str(target_id).strip() != "":
        clauses.append("target_id=?")
        params.append(str(target_id).strip())

    if not is_admin_user:
        if layer == "global":
            pass  # 全局层对教师只读可见
        elif layer in ("group", "device"):
            clauses.append("created_by=?")
            params.append(username)
        else:
            clauses.append("(layer='global' OR created_by=?)")
            params.append(username)

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with _crud.get_db() as conn:
        rows = conn.execute(
            f"SELECT id, keyword, match_type, layer, target_id, enabled, created_by "
            f"FROM classroom_app_policy_keywords{where} ORDER BY layer ASC, keyword ASC",
            tuple(params),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "keyword": str(r["keyword"]),
            "enabled": bool(r["enabled"]),
            "match_type": str(r["match_type"] or "name"),
            "layer": str(r["layer"] or "global"),
            "target_id": str(r["target_id"] or ""),
        }
        for r in rows
    ]


def _insert_keyword_3layer(
    keyword: str,
    layer: str = "global",
    target_id: str = "",
    match_type: str = "name",
    created_by: str = "",
) -> Optional[int]:
    from ..db import crud as _crud
    text = str(keyword or "").strip().lower()
    if not text or len(text) > 100:
        return None
    tid = "" if layer == "global" else str(target_id or "").strip()
    mtype = match_type if match_type in ("name", "title") else "name"
    now = now_iso()
    with _crud.get_db() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO classroom_app_policy_keywords"
                "(keyword, match_type, layer, target_id, enabled, note, created_by, created_at, updated_at) "
                "VALUES(?,?,?,?,1,'',?,?,?)",
                (text, mtype, layer, tid, created_by, now, now),
            )
            conn.commit()
            return int(cur.lastrowid)  # type: ignore[arg-type]
        except sqlite3.IntegrityError:
            return None


def _replace_keywords_3layer(
    keywords: List[dict],
    layer: str = "global",
    target_id: str = "",
    created_by: str = "",
) -> int:
    from ..db import crud as _crud
    tid = "" if layer == "global" else str(target_id or "").strip()
    now = now_iso()
    normalized: List[tuple] = []
    seen = set()
    for kw in keywords or []:
        if not isinstance(kw, dict):
            continue
        text = str(kw.get("keyword", "") or "").strip().lower()
        if not text or text in seen or len(text) > 100:
            continue
        seen.add(text)
        mtype = str(kw.get("match_type", "name") or "name").strip().lower()
        if mtype not in ("name", "title"):
            mtype = "name"
        normalized.append((
            text,
            mtype,
            layer,
            tid,
            1 if kw.get("enabled", True) else 0,
            created_by,
            now,
            now,
        ))
    with _crud.get_db() as conn:
        conn.execute(
            "DELETE FROM classroom_app_policy_keywords WHERE layer=? AND target_id=?",
            (layer, tid),
        )
        if normalized:
            conn.executemany(
                "INSERT INTO classroom_app_policy_keywords"
                "(keyword, match_type, layer, target_id, enabled, note, created_by, created_at, updated_at) "
                "VALUES(?,?,?,?,?,'',?,?,?)",
                normalized,
            )
        conn.commit()
    return len(normalized)


def _delete_keyword_3layer(keyword_id: int, current_user: dict) -> Optional[Tuple[str, str]]:
    from ..db import crud as _crud
    with _crud.get_db() as conn:
        row = conn.execute(
            "SELECT id, layer, target_id, created_by FROM classroom_app_policy_keywords WHERE id=?",
            (int(keyword_id),),
        ).fetchone()
        if not row:
            return None
        layer = str(row["layer"] or "global")
        tid = str(row["target_id"] or "")
        owner = str(row["created_by"] or "")
    _assert_app_policy_scope(layer, tid, current_user)
    if not is_admin(current_user) and owner and owner != current_username(current_user):
        raise HTTPException(status_code=403, detail="无权删除他人创建的关键词")
    with _crud.get_db() as conn:
        cur = conn.execute("DELETE FROM classroom_app_policy_keywords WHERE id=?", (int(keyword_id),))
        conn.commit()
        if (cur.rowcount or 0) <= 0:
            return None
    return layer, tid


@router.get("/app-policy/keywords")
async def get_keywords(
    layer: Optional[Literal["global", "group", "device"]] = Query(None),
    target_id: Optional[str] = Query(None),
    current_user: dict = Depends(require_password_changed),
):
    rows = await run_db(
        _list_keywords_3layer,
        layer,
        target_id,
        is_admin_user=is_admin(current_user),
        username=current_username(current_user),
    )
    return {"ok": True, "keywords": rows}


@router.put("/app-policy/keywords")
async def update_keywords(req: KeywordUpdateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    tid = "" if req.layer == "global" else str(req.target_id or "").strip()
    if req.layer in ("group", "device") and not tid:
        raise HTTPException(status_code=400, detail="分组或设备层必须提供 target_id")

    def _work():
        _assert_app_policy_scope(req.layer, tid, current_user)
        cnt = _replace_keywords_3layer(
            [{"keyword": k.keyword, "enabled": k.enabled, "match_type": k.match_type} for k in req.keywords],
            layer=req.layer,
            target_id=tid,
            created_by=current_username(current_user),
        )
        rows_after = _list_keywords_3layer(
            req.layer,
            tid if req.layer != "global" else None,
            is_admin_user=is_admin(current_user),
            username=current_username(current_user),
        )
        affected = _resolve_layer_target_devices(req.layer, tid)
        return cnt, rows_after, affected

    count, rows, affected = await run_db(_work)
    _audit("classroom.keywords.update", "success", request, current_user, detail=f"{req.layer}:{tid} count={count}")
    await _bump_and_push_policy(affected)
    return {"ok": True, "count": count, "keywords": rows}


@router.post("/app-policy/keywords/add")
@router.post("/app-policy/keywords")
async def add_keyword(req: KeywordAddRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    tid = "" if req.layer == "global" else str(req.target_id or "").strip()
    if req.layer in ("group", "device") and not tid:
        raise HTTPException(status_code=400, detail="分组或设备层必须提供 target_id")
    fields_set = getattr(req, "model_fields_set", None)
    if fields_set is None:
        fields_set = getattr(req, "__fields_set__", set())
    scoped_list = ("layer" in fields_set) or ("target_id" in fields_set)

    def _work():
        _assert_app_policy_scope(req.layer, tid, current_user)
        kid = _insert_keyword_3layer(
            req.keyword,
            layer=req.layer,
            target_id=tid,
            match_type=req.match_type,
            created_by=current_username(current_user),
        )
        if kid is None:
            return None, [], None
        rows_after = _list_keywords_3layer(
            req.layer if scoped_list else None,
            (tid if req.layer != "global" else None) if scoped_list else None,
            is_admin_user=is_admin(current_user),
            username=current_username(current_user),
        )
        affected = _resolve_layer_target_devices(req.layer, tid)
        return kid, rows_after, affected

    new_id, rows, affected = await run_db(_work)
    if new_id is None:
        raise HTTPException(status_code=409, detail="关键词已存在或格式无效")
    _audit("classroom.keywords.add", "success", request, current_user, detail=f"{req.layer}:{tid} {req.keyword}")
    await _bump_and_push_policy(affected)
    return {"ok": True, "id": new_id, "keywords": rows}


@router.delete("/app-policy/keywords/{keyword_id}")
async def remove_keyword(keyword_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    def _work():
        deleted = _delete_keyword_3layer(keyword_id, current_user)
        if deleted is None:
            return False, None
        layer, tid = deleted
        return True, _resolve_layer_target_devices(layer, tid)

    found, affected = await run_db(_work)
    if not found:
        raise HTTPException(status_code=404, detail="关键词不存在")
    _audit("classroom.keywords.delete", "success", request, current_user, detail=f"id={keyword_id}")
    await _bump_and_push_policy(affected)
    return {"ok": True}


class PolicyModeRequest(BaseModel):
    blacklist_enabled: Optional[bool] = None
    whitelist_enabled: Optional[bool] = None


# 兼容旧端点：统一读写 app_policy_enable_overrides('global', '')，消除与三层开关表脑裂
@router.get("/app-policy/mode")
async def get_policy_mode(current_user: dict = Depends(require_password_changed)):
    _ = current_user
    bl, wl = await run_db(resolve_app_policy_enabled, "", None)
    return {
        "ok": True,
        "blacklist_enabled": bool(bl),
        "whitelist_enabled": bool(wl),
    }


@router.put("/app-policy/mode")
async def update_policy_mode(req: PolicyModeRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    def _work():
        _assert_app_policy_scope("global", "", current_user)
        bl_arg = req.blacklist_enabled if req.blacklist_enabled is not None else _UNSET
        wl_arg = req.whitelist_enabled if req.whitelist_enabled is not None else _UNSET
        upsert_app_policy_enable_override(
            layer="global",
            target_id="",
            blacklist_enabled=bl_arg,
            whitelist_enabled=wl_arg,
            actor=current_username(current_user),
        )
        bl_now, wl_now = resolve_app_policy_enabled("", None)
        set_app_policy_setting("blacklist_enabled", "1" if bl_now else "0")
        set_app_policy_setting("whitelist_enabled", "1" if wl_now else "0")
        _bump_policy_version()
        return bool(bl_now), bool(wl_now)

    bl, wl = await run_db(_work)
    _audit("classroom.policy_mode", "success", request, current_user, detail=f"bl={bl} wl={wl}")
    schedule_policy_sync("app_policy")
    return {"ok": True, "blacklist_enabled": bl, "whitelist_enabled": wl}


@router.get("/app-policy/auto-sync")
async def get_auto_sync(current_user: dict = Depends(require_password_changed)):
    """自动同步（连接时下发）状态。

    声明式模型：策略保存即下发到在线设备、离线设备重连自动补发，始终启用（无开关）。
    仅守护检测间隔可配置。术语对齐 NetGuard 的"自动同步规则"。
    """
    _ = current_user
    guardian_interval = int(get_app_policy_setting("guardian_interval_sec") or "5")
    return {
        "ok": True,
        "enabled": True,            # 声明式始终启用，保留字段供前端兼容
        "guardian_enabled": True,   # 守护常驻
        "guardian_interval_sec": guardian_interval,
    }


class AutoSyncRequest(BaseModel):
    guardian_interval_sec: Optional[int] = Field(None, ge=1, le=60)


@router.put("/app-policy/auto-sync")
async def update_auto_sync(req: AutoSyncRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """更新自动同步配置。声明式模型下仅守护检测间隔可调；保存后立即重新下发。"""
    if req.guardian_interval_sec is not None:
        set_app_policy_setting("guardian_interval_sec", str(max(1, req.guardian_interval_sec)))
    guardian_interval = int(get_app_policy_setting("guardian_interval_sec") or "5")
    _audit("classroom.auto_sync", "success", request, current_user, detail=f"interval={guardian_interval}")
    await _auto_push_if_enabled()
    return {
        "ok": True,
        "enabled": True,
        "guardian_enabled": True,
        "guardian_interval_sec": guardian_interval,
    }


# ===== 三层分层规则 CRUD (v68) — /app-policies (复数) 与旧的 /app-policy 单数并存 =====


def _teacher_user_id(current_user: dict) -> Optional[int]:
    """从 token 的 sub(用户名) 解析教师的数值 user_id，解析不到返回 None。"""
    from ..db.crud import get_user_by_username
    try:
        u = get_user_by_username(current_username(current_user))
        return int(u.id) if u is not None else None
    except Exception:
        return None


def _assert_app_policy_scope(layer: str, target_id: str, current_user: dict) -> None:
    """教师 scoping：admin 不限；teacher 只能写自己可见班级/设备层，global 层仅 admin。

    校验失败抛 403。镜像 CLAUDE.md「Teacher Account Allocation」的写端点约束。
    """
    if is_admin(current_user):
        return
    if layer == "global":
        raise HTTPException(status_code=403, detail="仅管理员可编辑全局策略")
    uid = _teacher_user_id(current_user)
    if uid is None:
        raise HTTPException(status_code=403, detail="无法确定教师身份")
    if layer == "group":
        allowed = {str(g) for g in (list_groups_for_teacher(uid) or [])}
        if str(target_id) not in allowed:
            raise HTTPException(status_code=403, detail="无权操作该班级")
    elif layer == "device":
        if str(target_id) not in set(list_devices_for_teacher(uid) or []):
            raise HTTPException(status_code=403, detail="无权操作该设备")
    else:
        raise HTTPException(status_code=400, detail="非法 layer")


def _dup_group_device_ids(gid: int) -> set:
    try:
        return set(get_device_ids_by_group_ids([int(gid)]))
    except Exception:
        return set()


def _dup_device_group_id(did: str) -> Optional[str]:
    try:
        d = get_device(str(did))
    except Exception:
        return None
    return str(d.group_id) if d and d.group_id is not None else None


def _assert_no_app_policy_dup(*, match_type: str, match_value: str, layer: str,
                              target_id: str, force: bool, current_user: dict,
                              exclude_id: Optional[int] = None) -> None:
    rows = [r.__dict__ for r in crud_find_app_policy_dups(
        match_type, match_value, exclude_id=exclude_id)]
    enforce_no_duplicate(
        kind="rule", rows=rows, layer=layer, target_id=str(target_id or ""),
        force=force, include_note=is_admin(current_user),
        text_of=lambda r: str(r.get("match_value") or ""),
        group_device_ids=_dup_group_device_ids,
        device_group_id=_dup_device_group_id)


class AppPolicyRuleRequest(BaseModel):
    match_type: Literal["name", "path", "publisher", "sha256", "title"] = "name"
    match_value: str = Field(..., min_length=1, max_length=260)
    policy_type: Literal["blacklist", "whitelist"]
    layer: Literal["global", "group", "device"] = "global"
    target_id: str = ""
    enabled: bool = True
    auto_start: bool = False
    start_command: str = ""
    note: str = ""
    force: bool = False  # 跨层重复确认后重试;同作用域重复不受此影响


class AppPolicyRuleUpdateRequest(BaseModel):
    match_type: Optional[Literal["name", "path", "publisher", "sha256", "title"]] = None
    match_value: Optional[str] = Field(None, min_length=1, max_length=260)
    policy_type: Optional[Literal["blacklist", "whitelist"]] = None
    enabled: Optional[bool] = None
    auto_start: Optional[bool] = None
    start_command: Optional[str] = None
    note: Optional[str] = None
    force: bool = False  # 跨层重复确认后重试;同作用域重复不受此影响


class AppPolicyEnableRequest(BaseModel):
    layer: Literal["global", "group", "device"] = "global"
    target_id: str = ""
    blacklist_enabled: Optional[bool] = None
    whitelist_enabled: Optional[bool] = None


@router.get("/app-policies")
async def list_app_policies_endpoint(
    layer: Optional[str] = None,
    target_id: Optional[str] = None,
    current_user: dict = Depends(require_password_changed),
):
    """按层/作用域列出规则。teacher 仅见自己创建的规则；global 层对教师只读全可见。"""
    # admin → 不过滤；teacher 看 global 层 → 不过滤（只读可见）；teacher 看 group/device → 按创建者过滤
    if is_admin(current_user) or layer == "global":
        created_by = None
    else:
        created_by = current_username(current_user)
    rules = list_app_policies(layer=layer, target_id=target_id, created_by=created_by)
    return {"ok": True, "rules": [r.__dict__ for r in rules]}


@router.post("/app-policies")
async def create_app_policy_endpoint(req: AppPolicyRuleRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    _assert_app_policy_scope(req.layer, req.target_id, current_user)
    _assert_no_app_policy_dup(
        match_type=req.match_type, match_value=req.match_value.strip(),
        layer=req.layer, target_id=req.target_id, force=req.force,
        current_user=current_user)
    try:
        rule_id = insert_app_policy(
            match_type=req.match_type, match_value=req.match_value.strip(),
            policy_type=req.policy_type, layer=req.layer, target_id=req.target_id,
            enabled=req.enabled, auto_start=req.auto_start, start_command=req.start_command,
            note=req.note, created_by=current_username(current_user),
        )
    except sqlite3.IntegrityError:
        # 并发兜底:预查通过但 UNIQUE 撞车(极小窗口)。无 existing 详情,前端降级纯文案。
        logger.warning(
            "app policy insert hit UNIQUE after dedup precheck (concurrent create): %s:%s %s=%s",
            req.layer, req.target_id, req.match_type, req.match_value)
        raise HTTPException(status_code=409, detail={
            "code": "duplicate", "message": "同作用域已有相同规则", "existing": []})
    _audit("classroom.app_policy.rule_create", "success", request, current_user, detail=f"id={rule_id} {req.layer}:{req.match_type}:{req.match_value}")
    await _bump_and_push_policy()
    return {"ok": True, "id": rule_id}


@router.put("/app-policies/{rule_id}")
async def update_app_policy_endpoint(rule_id: int, req: AppPolicyRuleUpdateRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    data = req.model_dump(exclude_none=True)
    force = bool(data.pop("force", False))
    if "match_type" in data or "match_value" in data:
        row = crud_get_app_policy(rule_id)
        if row is None:
            raise HTTPException(status_code=404, detail="规则不存在或无权修改")
        mt = data.get("match_type", row.match_type)
        mv = str(data.get("match_value", row.match_value) or "").strip()
        _assert_no_app_policy_dup(
            match_type=mt, match_value=mv, layer=row.layer, target_id=row.target_id,
            force=force, current_user=current_user, exclude_id=rule_id)
    cf = None if is_admin(current_user) else current_username(current_user)
    ok = crud_update_app_policy(rule_id, created_by=cf, **data)
    if not ok:
        raise HTTPException(status_code=404, detail="规则不存在或无权修改")
    _audit("classroom.app_policy.rule_update", "success", request, current_user, detail=f"id={rule_id}")
    await _bump_and_push_policy()
    return {"ok": True}


@router.delete("/app-policies/{rule_id}")
async def delete_app_policy_endpoint(rule_id: int, request: Request, current_user: dict = Depends(require_password_changed)):
    cf = None if is_admin(current_user) else current_username(current_user)
    ok = delete_app_policy(rule_id, created_by=cf)
    if not ok:
        raise HTTPException(status_code=404, detail="规则不存在或无权删除")
    _audit("classroom.app_policy.rule_delete", "success", request, current_user, detail=f"id={rule_id}")
    await _bump_and_push_policy()
    return {"ok": True}


class AppPolicyEnableResetTarget(BaseModel):
    layer: Literal["group", "device"]
    target_id: str = Field(..., min_length=1, max_length=64)


class AppPolicyEnableResetRequest(BaseModel):
    scope: Literal["all", "groups", "devices"] = "all"
    targets: Optional[List[AppPolicyEnableResetTarget]] = None


@router.get("/app-policies/enable-overrides")
async def get_app_policy_enable_overrides_endpoint(
    current_user: dict = Depends(require_password_changed),
):
    """查询三层应用管控启停覆盖表及各设备解析后的生效开关与来源。"""
    _ = current_user
    data = await run_db(get_app_policy_enable_overrides)
    return {"ok": True, **data}


@router.post("/app-policies/enable")
async def set_app_policy_enable_endpoint(req: AppPolicyEnableRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """设置某层的黑/白名单启用意图（三态：省略=保持不变，true/false=显式覆写，null=清除回退继承）。"""
    tid = "" if req.layer == "global" else str(req.target_id or "").strip()
    if req.layer in ("group", "device") and not tid:
        raise HTTPException(status_code=400, detail="分组或设备层必须提供 target_id")

    fields_set = getattr(req, "model_fields_set", None)
    if fields_set is None:
        fields_set = getattr(req, "__fields_set__", set())
    bl_arg = req.blacklist_enabled if "blacklist_enabled" in fields_set else _UNSET
    wl_arg = req.whitelist_enabled if "whitelist_enabled" in fields_set else _UNSET

    def _work():
        _assert_app_policy_scope(req.layer, tid, current_user)
        upsert_app_policy_enable_override(
            layer=req.layer,
            target_id=tid,
            blacklist_enabled=bl_arg,
            whitelist_enabled=wl_arg,
            actor=current_username(current_user),
        )
        # 全局层同步回写旧 settings 键，消除历史只读接口脑裂
        if req.layer == "global":
            g_bl, g_wl = resolve_app_policy_enabled("", None)
            set_app_policy_setting("blacklist_enabled", "1" if g_bl else "0")
            set_app_policy_setting("whitelist_enabled", "1" if g_wl else "0")
        _bump_policy_version()
        return _resolve_layer_target_devices(req.layer, tid)

    affected_targets = await run_db(_work)
    _audit(
        "classroom.app_policy.enable",
        "success",
        request,
        current_user,
        detail=(
            f"{req.layer}:{tid} "
            f"bl={'<unset>' if bl_arg is _UNSET else bl_arg} "
            f"wl={'<unset>' if wl_arg is _UNSET else wl_arg}"
        ),
    )
    sync_info = schedule_policy_sync("app_policy", affected_targets)
    return {
        "ok": True,
        "scheduled": bool(sync_info.get("scheduled", False)),
        "online_count": int(sync_info.get("online_count", 0)),
    }


@router.post("/app-policies/enable-overrides/reset")
async def reset_app_policy_enable_overrides_endpoint(
    req: AppPolicyEnableResetRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """批量或定向清除分组/设备的启停覆写，恢复为继承上层（永不删除 global 行）。"""
    target_dicts = (
        [{"layer": t.layer, "target_id": t.target_id.strip()} for t in req.targets]
        if req.targets
        else None
    )

    def _work():
        if target_dicts:
            for item in target_dicts:
                _assert_app_policy_scope(item["layer"], item["target_id"], current_user)
        else:
            if not is_admin(current_user):
                raise HTTPException(status_code=403, detail="仅管理员可批量重置全部开关覆盖")

        cleared = reset_app_policy_enable_overrides(scope=req.scope, targets=target_dicts)
        _bump_policy_version()

        if target_dicts:
            dev_ids: List[str] = []
            group_ids: List[int] = []
            for item in target_dicts:
                if item["layer"] == "device":
                    dev_ids.append(item["target_id"])
                elif item["layer"] == "group":
                    try:
                        group_ids.append(int(item["target_id"]))
                    except ValueError:
                        pass
            if group_ids:
                dev_ids.extend(get_device_ids_by_group_ids(group_ids))
            affected: Optional[List[str]] = list(dict.fromkeys(dev_ids))
        else:
            affected = None
        return cleared, affected

    cleared, affected = await run_db(_work)
    _audit(
        "classroom.app_policy.enable_reset",
        "success",
        request,
        current_user,
        detail=f"scope={req.scope} targets={len(target_dicts or [])} cleared={cleared}",
    )
    sync_info = schedule_policy_sync("app_policy", affected)
    return {
        "ok": True,
        "cleared": cleared,
        "scheduled": bool(sync_info.get("scheduled", False)),
    }


@router.get("/app-policies/effective")
async def get_effective_app_policy_endpoint(device_id: str, current_user: dict = Depends(require_password_changed)):
    """预演/有效规则视图：返回某设备三层合并后的最终生效策略（含开关来源与大屏豁免标记）。"""
    _ = current_user
    cfg = await run_db(build_app_policy_config, device_id)
    return {"ok": True, "config": cfg}


# 保留旧端点兼容（统一读写 app_policy_enable_overrides('global', '')，消除脑裂）
@router.get("/app-policy/whitelist-mode")
async def get_whitelist_mode(current_user: dict = Depends(require_password_changed)):
    _ = current_user
    _, wl = await run_db(resolve_app_policy_enabled, "", None)
    return {"ok": True, "enabled": bool(wl)}


@router.put("/app-policy/whitelist-mode")
async def update_whitelist_mode(req: WhitelistModeRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    def _work():
        _assert_app_policy_scope("global", "", current_user)
        upsert_app_policy_enable_override(
            layer="global",
            target_id="",
            whitelist_enabled=bool(req.enabled),
            actor=current_username(current_user),
        )
        set_app_policy_setting("whitelist_enabled", "1" if req.enabled else "0")
        _bump_policy_version()

    await run_db(_work)
    _audit("classroom.whitelist_mode", "success", request, current_user, detail=f"enabled={bool(req.enabled)}")
    schedule_policy_sync("app_policy")
    return {"ok": True, "enabled": bool(req.enabled)}


# ===== 进程管理 =====


class ProcessListRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)


class ProcessKillRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    pid: Optional[int] = Field(None, ge=1)
    process_name: Optional[str] = Field(None, max_length=260)


class ProcessAddToPolicyRequest(BaseModel):
    process_name: str = Field(..., min_length=1, max_length=64)
    policy_type: str = Field(..., pattern=r"^(blacklist|whitelist)$")
    layer: Literal["global", "group", "device"] = "global"
    target_id: str = ""


@router.post("/processes/list")
async def list_device_processes(req: ProcessListRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """查询目标学生电脑正在运行什么程序、运行中的应用和进程（running processes / applications）。只读实时查询，body.device_id 指定单台设备；返回客户端进程信息，离线或超时会明确报错。"""
    result = await send_command_to_device(
        req.device_id, "classroom", "list_processes", {},
        timeout=15.0, log_message="classroom:list_processes",
    )
    if result is None:
        raise HTTPException(status_code=504, detail="设备离线或请求超时")
    return result


@router.post("/processes/kill")
async def kill_device_process(req: ProcessKillRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """终止进程：按 PID 终止单台设备，或按进程名批量终止多台设备。"""
    if not req.pid and not req.process_name:
        raise HTTPException(status_code=400, detail="pid 或 process_name 至少提供一个")

    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    cmd_data: dict = {}
    if req.pid is not None:
        cmd_data["pid"] = req.pid
    if req.process_name:
        cmd_data["process_name"] = req.process_name

    results = await batch_send_command(
        targets, "classroom", "kill_process", cmd_data,
        timeout=10.0, log_message=f"classroom:kill_process:{req.process_name or req.pid}",
    )
    _audit("classroom.kill_process", "success", request, current_user,
           detail=f"pid={req.pid} name={req.process_name} targets={len(targets)}")
    return {"ok": True, "results": results, "target_device_ids": targets}


@router.post("/processes/add-to-policy")
async def add_process_to_policy(req: ProcessAddToPolicyRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """将进程名以单行增量方式添加到指定作用域（global/group/device）的黑/白名单策略并立即下发。"""
    process_name = req.process_name.strip().lower()
    if not _PROCESS_NAME_RE.match(process_name):
        raise HTTPException(status_code=400, detail="进程名格式无效")

    tid = "" if req.layer == "global" else str(req.target_id or "").strip()
    if req.layer in ("group", "device") and not tid:
        raise HTTPException(status_code=400, detail="分组或设备层必须提供 target_id")

    def _work():
        _assert_app_policy_scope(req.layer, tid, current_user)
        # 仅检查同一作用域是否已有相同规则（绝不覆盖/污染其他层规则）
        existing = crud_find_app_policy_dups("name", process_name)
        for row in existing:
            if row.layer == req.layer and str(row.target_id or "") == tid:
                raise HTTPException(status_code=409, detail=f"该作用域策略中已存在: {process_name}")
        try:
            rid = insert_app_policy(
                match_type="name",
                match_value=process_name,
                policy_type=req.policy_type,
                layer=req.layer,
                target_id=tid,
                enabled=True,
                auto_start=False,
                start_command="",
                note="",
                created_by=current_username(current_user),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail=f"该作用域策略中已存在: {process_name}")
        affected = _resolve_layer_target_devices(req.layer, tid)
        return rid, affected

    rule_id, affected = await run_db(_work)
    _audit(
        "classroom.add_to_policy",
        "success",
        request,
        current_user,
        detail=f"id={rule_id} {req.layer}:{tid} {process_name}:{req.policy_type}",
    )
    await _bump_and_push_policy(affected)
    return {"ok": True, "id": rule_id, "layer": req.layer, "target_id": tid}


class ProcessControlWindowRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    pid: int = Field(..., ge=1)
    window_action: str = Field(..., pattern=r"^(maximize|minimize|restore)$")
    process_name: str = Field("", max_length=260)


@router.post("/processes/control-window")
async def control_device_window(req: ProcessControlWindowRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """对指定进程窗口执行最大化/最小化/还原。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")
    results = await batch_send_command(
        targets, "classroom", "control_window",
        {"pid": req.pid, "window_action": req.window_action},
        timeout=10.0, log_message=f"classroom:control_window:{req.window_action}:{req.process_name or req.pid}",
    )
    return {"ok": True, "results": results, "target_device_ids": targets}


class ProcessProtectItem(BaseModel):
    process_name: str = Field(..., min_length=1, max_length=260)
    start_command: str = Field("", max_length=500)
    auto_restart: bool = False
    # close: 仅阻止关闭；close_max_top: 阻止关闭+强制最大化+置顶；keep_minimized: 始终最小化
    mode: str = Field("close", pattern=r"^(close|close_max_top|keep_minimized)$")


class ProcessProtectRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    processes: List[ProcessProtectItem] = Field(default_factory=list)


class ProcessUnprotectRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


@router.post("/processes/protect")
async def protect_processes(req: ProcessProtectRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """保护指定进程（禁用关闭按钮 + 可选自动重启；在线即时发后即忘，离线入队重连补发）。"""
    targets = await run_db(_resolve_target_device_ids, req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")
    if not req.processes:
        raise HTTPException(status_code=400, detail="请指定至少一个进程")

    cmd_data = {
        "processes": [
            {
                "process_name": p.process_name,
                "start_command": p.start_command,
                "auto_restart": p.auto_restart,
                "mode": p.mode,
            }
            for p in req.processes
        ]
    }
    names = [p.process_name for p in req.processes]
    # 先持久化再发后即忘/入队，确保重连 sync 与即时命令一致
    from ..db.crud import batch_set_device_process_protection
    await run_db(batch_set_device_process_protection, targets, cmd_data)
    results = await batch_send_command_nowait_or_enqueue(
        targets, "classroom", "protect_processes", cmd_data,
        ttl_sec=600, log_message=f"classroom:protect:{','.join(names[:5])}",
    )
    _audit("classroom.protect_processes", "success", request, current_user,
           detail=f"processes={names} targets={len(targets)}")
    return {"ok": True, "results": results, "target_device_ids": targets}


@router.post("/processes/unprotect")
async def unprotect_processes(req: ProcessUnprotectRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """取消所有进程保护（在线即时解除，离线入队重连解除）。"""
    targets = await run_db(_resolve_target_device_ids, req.device_ids, req.group_ids)
    if not targets:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    from ..db.crud import batch_set_device_process_protection
    await run_db(batch_set_device_process_protection, targets, {})
    results = await batch_send_command_nowait_or_enqueue(
        targets, "classroom", "unprotect_processes", {},
        ttl_sec=600, log_message="classroom:unprotect",
    )
    _audit("classroom.unprotect_processes", "success", request, current_user,
           detail=f"targets={len(targets)}")
    return {"ok": True, "results": results, "target_device_ids": targets}


@router.post("/rollcall/start")
async def start_rollcall(req: RollcallStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """发起点名（学生端收到后弹出 GUI 窗口点击“签到”完成响应）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.rollcall.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    title = _sanitize_text(req.title, max_len=_MAX_INTERACTION_TITLE_LEN)
    duration_sec = int(req.duration_sec or 60)

    try:
        session = create_classroom_interaction_session(
            session_type="rollcall",
            title=title,
            question="",
            options=[],
            target_device_ids=targets,
            target_group_ids=_sanitize_group_ids(req.group_ids),
            created_by=str(current_user.get("sub") or ""),
            duration_sec=duration_sec,
        )
    except Exception as e:
        _audit("classroom.rollcall.start", "failed", request, current_user, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))

    command_data = {
        "session_id": int(session.id),
        "title": title,
        "started_at": session.started_at,
        "expires_at": session.expires_at,
    }
    results = await batch_send_command_nowait_or_enqueue(
        targets,
        module="classroom",
        action="rollcall_start",
        data=command_data,
        log_message=f"classroom:rollcall_start:{session.id}",
    )
    _audit("classroom.rollcall.start", "success", request, current_user, detail=f"session_id={session.id};targets={len(targets)}")

    detail = get_classroom_interaction_detail(int(session.id)) or {}
    return {"ok": True, **detail, "results": results}


@router.post("/quick-answer/start")
async def start_quick_answer(req: QuickAnswerStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """发起抢答（学生端收到后弹出 GUI 窗口点击“抢答”响应）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.quick_answer.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    question = _sanitize_text(req.question, max_len=_MAX_INTERACTION_QUESTION_LEN)
    duration_sec = int(req.duration_sec or 30)

    try:
        session = create_classroom_interaction_session(
            session_type="quick_answer",
            title="",
            question=question,
            options=[],
            target_device_ids=targets,
            target_group_ids=_sanitize_group_ids(req.group_ids),
            created_by=str(current_user.get("sub") or ""),
            duration_sec=duration_sec,
        )
    except Exception as e:
        _audit("classroom.quick_answer.start", "failed", request, current_user, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))

    command_data = {
        "session_id": int(session.id),
        "question": question,
        "started_at": session.started_at,
        "expires_at": session.expires_at,
    }
    results = await batch_send_command_nowait_or_enqueue(
        targets,
        module="classroom",
        action="quick_answer_start",
        data=command_data,
        log_message=f"classroom:quick_answer_start:{session.id}",
    )
    _audit("classroom.quick_answer.start", "success", request, current_user, detail=f"session_id={session.id};targets={len(targets)}")

    detail = get_classroom_interaction_detail(int(session.id)) or {}
    return {"ok": True, **detail, "results": results}


@router.post("/poll/start")
async def start_poll(req: PollStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """发起投票（单选）。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.poll.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    question = _sanitize_text(req.question, max_len=_MAX_INTERACTION_QUESTION_LEN)
    if not question:
        _audit("classroom.poll.start", "failed", request, current_user, detail="empty question")
        raise HTTPException(status_code=400, detail="question 不能为空")

    options = _normalize_poll_options(req.options)
    if len(options) < 2:
        _audit("classroom.poll.start", "failed", request, current_user, detail="options<2")
        raise HTTPException(status_code=400, detail="options 至少需要 2 项")

    duration_sec = int(req.duration_sec or 120)

    try:
        session = create_classroom_interaction_session(
            session_type="poll",
            title="",
            question=question,
            options=options,
            target_device_ids=targets,
            target_group_ids=_sanitize_group_ids(req.group_ids),
            created_by=str(current_user.get("sub") or ""),
            duration_sec=duration_sec,
        )
    except Exception as e:
        _audit("classroom.poll.start", "failed", request, current_user, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))

    command_data = {
        "session_id": int(session.id),
        "question": question,
        "options": options,
        "started_at": session.started_at,
        "expires_at": session.expires_at,
    }
    results = await batch_send_command_nowait_or_enqueue(
        targets,
        module="classroom",
        action="poll_start",
        data=command_data,
        log_message=f"classroom:poll_start:{session.id}",
    )
    _audit("classroom.poll.start", "success", request, current_user, detail=f"session_id={session.id};targets={len(targets)};options={len(options)}")

    detail = get_classroom_interaction_detail(int(session.id)) or {}
    return {"ok": True, **detail, "results": results}


@router.get('/random-pick/public', dependencies=[Depends(require_feature('rollcall'))])
async def teaching_random_pick_snapshot(class_id: int = Query(..., gt=0), current_user: dict = Depends(require_password_changed)):
    from ..random_pick_public import teacher_snapshot
    try:
        return await run_db(teacher_snapshot, class_id, str(current_user.get('sub') or ''))
    except ValueError as exc:
        raise HTTPException(404, detail='课堂不可用') from exc


@router.post("/random-pick/start")
async def start_random_pick(req: RandomPickStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """随机选人（一轮制）：一轮覆盖全部目标，抽一个少一个，抽完自动开新一轮。

    两种抽取范围：
    - 设备（默认）：从在线/签到设备抽，指定选人同样消耗本轮名额，动画同步到学生端；
    - 班级名册（class_names 非空）：无需设备——学生没签到/没机器也能抽，
      目标用伪 id ``stu:{student_id}`` 表示，重名学生显示「姓名(学号)」。

    candidates 附带学生装备的商城头像 file_id 供头像轮盘动画；
    skip_animation 时学生端直接揭晓、跳过滚动。
    """
    title = _sanitize_text(req.title, max_len=_MAX_INTERACTION_TITLE_LEN)
    pick_count = max(1, min(5, int(req.pick_count or 1)))

    try:
        await run_db(validate_binding, req.teaching_class_id, str(current_user.get('sub') or ''))
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc

    # ── 名册模式 ──
    class_names = _sanitize_class_names(req.class_names)
    if class_names:
        if req.designated_device_ids:
            _audit("classroom.random_pick.start", "failed", request, current_user, detail="roster mode does not support designated")
            raise HTTPException(status_code=400, detail="名册抽选不支持指定选人")
        return await _start_random_pick_roster(
            class_names=class_names, title=title, pick_count=pick_count,
            req=req, request=request, current_user=current_user,
        )

    # ── 设备模式 ──
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    # 只保留在线设备
    online_ids = set(device_hub.get_online_devices())
    online_targets = [t for t in targets if t in online_ids]
    if not online_targets:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail="no online targets")
        raise HTTPException(status_code=400, detail="所选设备中没有在线设备")

    # 构建显示名映射：优先使用已签到学生姓名，否则回退到设备名
    all_devices = get_all_devices()
    name_map = {str(d.id): str(d.name or d.id) for d in all_devices}
    try:
        binding_map = get_device_binding_map()
    except Exception:
        binding_map = {}
    for did, binding in (binding_map or {}).items():
        student_name = str((binding or {}).get("student_name", "") or "").strip()
        if student_name:
            name_map[str(did)] = student_name

    # 确定被选中的设备
    designated = [str(d).strip() for d in (req.designated_device_ids or []) if str(d).strip()]
    if designated:
        # 指定模式：先校验指定设备在在线目标中（本轮资格在 _round_work 里再查）
        valid_designated = [d for d in designated if d in set(online_targets)]
        if not valid_designated:
            _audit("classroom.random_pick.start", "failed", request, current_user, detail="designated not in online targets")
            raise HTTPException(status_code=400, detail="指定设备不在在线目标列表中")

    teacher = str(current_user.get("sub") or "")

    # 一轮制状态 + 抽取 + 头像映射，一次性线程卸载（单次跳线）
    def _round_work(connection=None) -> dict:
        db_args = {'connection':connection} if connection is not None else {}
        row = get_random_pick_round(teacher, **db_args)
        selected = select_draw(row, online_targets, pick_count, new_round=req.new_round, designated=designated)
        info, draw_ids, picked_after = selected['info'], selected['draw_ids'], selected['picked_after']
        save_random_pick_round(teacher, round_no=info['round_no'], pool=info['pool'], picked=picked_after, **db_args)

        student_ids = [str((binding_map or {}).get(d, {}).get("student_id", "") or "") for d in online_targets]
        avatar_map = get_student_avatar_file_id_map(student_ids)
        return {"info": info, "draw_ids": draw_ids, "picked_after": picked_after, "avatar_map": avatar_map}

    try:
        if req.teaching_class_id:
            def candidate(did, work):
                sid = str((binding_map or {}).get(did, {}).get('student_id','') or '')
                return {'id':did, 'name':name_map.get(did,did), 'avatar_file_id':work['avatar_map'].get(sid,'')}
            work = await run_db(persist_bound_draw, _round_work, candidate, class_id=req.teaching_class_id,
                owner=teacher, round_key=teacher, title=title, groups=_sanitize_group_ids(req.group_ids), skip=req.skip_animation)
        else:
            work = await run_db(_round_work)
    except ValueError as e:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))
        raise HTTPException(status_code=400, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))

    info = work["info"]
    picked_ids = work["draw_ids"]
    avatar_map = work["avatar_map"]

    def _cand(did: str) -> dict:
        sid = str((binding_map or {}).get(did, {}).get("student_id", "") or "")
        return {"id": did, "name": name_map.get(did, did), "avatar_file_id": avatar_map.get(sid, "")}

    # 候选人列表（本次可抽集合，用于头像轮盘动画）
    candidates = [_cand(t) for t in info["draw_pool"]]
    picked = [_cand(p) for p in picked_ids]

    round_info = {
        "round_no": info["round_no"],
        "pool_count": len(info["pool"]),
        "picked_count": len(work["picked_after"]),
        "reset": bool(info["reset"]),
        "reset_reason": info["reset_reason"],
    }

    # 同一轮复用 session；options_json 保存本轮累计结果。
    public_meta = work.get('public_meta') or draw_metadata(req.teaching_class_id, len(work['picked_after']), picked, req.skip_animation)
    try:
        session = work.get('session') or await run_db(create_classroom_interaction_session,
            session_type="random_pick",
            title=title,
            question="",
            options=work["picked_after"],
            target_device_ids=info["pool"],
            target_group_ids=_sanitize_group_ids(req.group_ids),
            created_by=teacher,
            duration_sec=0,
            extras={"pick_round_key": teacher, "pick_round": round_info,
                    **public_meta,
                    "picked_snapshot": {p["id"]: p for p in picked}},
        )
    except Exception as e:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))
        raise HTTPException(status_code=400, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))


    command_data = {
        "session_id": int(session.id),
        "title": title,
        "candidates": candidates,
        "picked": picked,
        "skip_animation": bool(req.skip_animation),
        "round_no": info["round_no"],
        "draw_no": len(work["picked_after"]),
        "draw_id": public_meta['public_draw']['draw_id'],
        "sync_reveal": bool(req.sync_reveal),
        "started_at": datetime.now().isoformat(timespec="milliseconds"),
        "expires_at": (datetime.now() + timedelta(seconds=30)).isoformat(timespec="milliseconds"),
    }
    results = await batch_send_command_nowait_or_enqueue(
        online_targets,
        module="classroom",
        action="random_pick_start",
        data=command_data,
        log_message=f"classroom:random_pick_start:{session.id}",
    )
    _audit(
        "classroom.random_pick.start", "success", request, current_user,
        detail=f"session_id={session.id};round={info['round_no']};targets={len(online_targets)};picked={','.join(picked_ids)}",
    )

    detail = await run_db(get_classroom_interaction_detail, int(session.id)) or {}
    round_picked = detail.get("picked") or [_cand(p) for p in work["picked_after"]]
    return {"ok": True, **detail, "picked": picked, "round_picked": round_picked,
            "candidates": candidates, "round": round_info,
            "draw_no": len(work["picked_after"]), "draw_id":public_meta['public_draw']['draw_id'], "pool_kind": "devices", "results": results}


def _sanitize_class_names(class_names: List[str]) -> List[str]:
    """班级名去重清洗：去空白、限量。"""
    out: List[str] = []
    seen = set()
    for raw in class_names or []:
        v = str(raw or "").strip()[:100]
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
        if len(out) >= 10:
            break
    return out


async def _start_random_pick_roster(
    *,
    class_names: List[str],
    title: str,
    pick_count: int,
    req: RandomPickStartRequest,
    request: Request,
    current_user: dict,
) -> dict:
    """名册抽选：按班级学生名单随机选人，无需设备/签到。

    目标用伪 id ``stu:{student_id}``；一轮制状态按 ``教师|roster`` 单独记录，
    与设备轮互不干扰。session 的 targets = 本轮名册全量（表格式回看），
    extras.students 存名册元信息（含重名时的 display_name）。
    """
    teacher = str(current_user.get("sub") or "")
    round_key = f"{teacher}|roster"

    def _roster_work(connection=None) -> dict:
        db_args = {'connection':connection} if connection is not None else {}
        # 教师可见范围：自己创建的 OR 已分配班级的学生（与 /api/students 同口径）
        created_by = creator_filter_for(current_user)
        visible: List[str] = []
        if created_by is not None:
            from .students import _assigned_class_names
            visible = _assigned_class_names(current_user)

        students: dict = {}
        for cn in class_names:
            for row in list_students(
                class_name=cn, status="active", limit=1000,
                created_by=created_by, visible_classes=visible,
            ):
                sid = str(row.get("student_id") or "").strip()
                if not sid or sid in students:
                    continue
                students[sid] = {
                    "student_id": sid,
                    "name": str(row.get("name") or sid),
                    "class_name": str(row.get("class_name") or ""),
                }
        if not students:
            raise ValueError("所选班级没有可见的在册学生")

        # 重名学生显示「姓名(学号)」，唯一姓名不显示学号
        name_count: dict = {}
        for s in students.values():
            name_count[s["name"]] = name_count.get(s["name"], 0) + 1
        avatar_map = get_student_avatar_file_id_map(list(students))
        for sid, s in students.items():
            s["avatar_file_id"] = avatar_map.get(sid, "")
            s["display_name"] = s["name"] if name_count[s["name"]] == 1 else f"{s['name']}({sid})"

        pool = [f"stu:{sid}" for sid in students]
        row = get_random_pick_round(round_key, **db_args)
        selected = select_draw(row, pool, pick_count, new_round=req.new_round)
        info, draw_ids, picked_after = selected['info'], selected['draw_ids'], selected['picked_after']
        save_random_pick_round(round_key, round_no=info['round_no'], pool=info['pool'], picked=picked_after, **db_args)

        meta = {f"stu:{sid}": s for sid, s in students.items()}
        return {"info": info, "draw_ids": draw_ids, "picked_after": picked_after, "meta": meta}

    try:
        if req.teaching_class_id:
            def candidate(pid, work):
                student = work['meta'].get(pid) or {}
                return {'id':pid,'name':str(student.get('display_name') or pid), 'avatar_file_id':str(student.get('avatar_file_id') or '')}
            work = await run_db(persist_bound_draw, _roster_work, candidate, class_id=req.teaching_class_id,
                owner=str(current_user.get('sub') or ''), round_key=round_key, title=title, groups=[], skip=req.skip_animation, roster=True)
        else:
            work = await run_db(_roster_work)
    except ValueError as e:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))
        raise HTTPException(status_code=400, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))

    info = work["info"]
    meta = work["meta"]

    def _cand(pid: str) -> dict:
        s = meta.get(pid) or {}
        return {"id": pid, "name": str(s.get("display_name") or pid), "avatar_file_id": str(s.get("avatar_file_id") or "")}

    picked_ids = work["draw_ids"]
    candidates = [_cand(t) for t in info["draw_pool"]]
    picked = [_cand(p) for p in picked_ids]

    round_info = {
        "round_no": info["round_no"],
        "pool_count": len(info["pool"]),
        "picked_count": len(work["picked_after"]),
        "reset": bool(info["reset"]),
        "reset_reason": info["reset_reason"],
    }

    public_meta = work.get('public_meta') or draw_metadata(req.teaching_class_id, len(work['picked_after']), picked, req.skip_animation)
    try:
        session = work.get('session') or await run_db(create_classroom_interaction_session,
            session_type="random_pick",
            title=title,
            question="",
            options=work["picked_after"],
            target_device_ids=info["pool"],
            target_group_ids=[],
            created_by=str(current_user.get("sub") or ""),
            duration_sec=0,
            extras={"roster_pick": True, "students": meta,
                    **public_meta,
                    "pick_round_key": round_key, "pick_round": round_info,
                    "picked_snapshot": {p["id"]: p for p in picked}},
        )
    except Exception as e:
        _audit("classroom.random_pick.start", "failed", request, current_user, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))
        raise HTTPException(status_code=400, detail=PICK_ERROR_MESSAGES.get(str(e), str(e)))

    _audit(
        "classroom.random_pick.start", "success", request, current_user,
        detail=f"session_id={session.id};round={info['round_no']};roster={','.join(class_names)};picked={','.join(picked_ids)}",
    )

    detail = await run_db(get_classroom_interaction_detail, int(session.id)) or {}
    round_picked = detail.get("picked") or [_cand(p) for p in work["picked_after"]]
    return {"ok": True, **detail, "picked": picked, "round_picked": round_picked,
            "candidates": candidates, "round": round_info,
            "draw_no": len(work['picked_after']), "draw_id":public_meta['public_draw']['draw_id'], "pool_kind": "roster", "results": {}}


@router.post("/random-pick/reveal")
async def reveal_random_pick(req: RandomPickRevealRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """教师端手动跳过抽选动画时，通知学生端立即中断动画、直接揭晓选中者。

    名册会话（无设备目标）没有可通知对象，直接返回 ok。
    """
    detail = await run_db(get_classroom_interaction_detail, int(req.session_id))
    if not detail or str((detail.get("session") or {}).get("type") or "") != "random_pick":
        _audit("classroom.random_pick.reveal", "failed", request, current_user, detail="session not found or not random_pick")
        raise HTTPException(status_code=404, detail="随机选人会话不存在")

    session = detail.get("session") or {}
    owner = creator_filter_for(current_user)
    if owner is not None and session.get("created_by") != owner:
        raise HTTPException(status_code=404, detail="随机选人会话不存在")
    extras = session.get("extras") or {}
    latest_draw = (extras.get("pick_round") or {}).get("picked_count", 0)
    if req.draw_no and latest_draw and req.draw_no != latest_draw:
        return {"ok": True, "notified": 0}
    if isinstance(extras, dict) and extras.get('public_draw'):
        await run_db(persist_reveal, req.session_id, session.get('created_by',''), req.draw_no, req.revealed_count, req.draw_id)
    if isinstance(extras, dict) and extras.get("roster_pick"):
        return {"ok": True, "notified": 0}

    targets = [str(t) for t in (session.get("target_device_ids") or [])]
    online_ids = set(device_hub.get_online_devices())
    online_targets = [t for t in targets if t in online_ids]
    results = {}
    if online_targets:
        results = await batch_send_command_nowait_or_enqueue(
            online_targets,
            module="classroom",
            action="random_pick_reveal",
            data={"session_id": int(req.session_id), "draw_no": req.draw_no, "draw_id":req.draw_id,
                  "revealed_count": req.revealed_count},
            log_message=f"classroom:random_pick_reveal:{req.session_id}",
        )
    _audit("classroom.random_pick.reveal", "success", request, current_user,
           detail=f"session_id={req.session_id};notified={len(online_targets)}")
    return {"ok": True, "notified": len(online_targets), "results": results}


_QUIZ_MAX_OPTIONS = 6
_QUIZ_MAX_STEM_LEN = 1000
_QUIZ_MAX_OPTION_LEN = 300
_QUIZ_MAX_IMAGES_PER_FIELD = 6
_QUIZ_ASSET_ID_RE = re.compile(r"^[a-f0-9]{8,64}$")


def _normalize_quiz_images(images: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in images or []:
        if not isinstance(raw, str):
            continue
        v = raw.strip().lower()
        if not v or v in seen:
            continue
        if not _QUIZ_ASSET_ID_RE.match(v):
            continue
        seen.add(v)
        out.append(v)
        if len(out) >= _QUIZ_MAX_IMAGES_PER_FIELD:
            break
    return out


@router.post("/quiz/start")
async def start_quick_quiz(req: QuickQuizStartRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """发起随堂小测。支持单选 / 多选 / 判断题，支持题干和选项图片。"""
    targets = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.quiz.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    online_ids = set(device_hub.get_online_devices())
    online_targets = [t for t in targets if t in online_ids]
    if not online_targets:
        _audit("classroom.quiz.start", "failed", request, current_user, detail="no online targets")
        raise HTTPException(status_code=400, detail="所选设备中没有在线设备")

    title = _sanitize_text(req.title, max_len=_MAX_INTERACTION_TITLE_LEN)
    stem = _sanitize_text(req.stem, max_len=_QUIZ_MAX_STEM_LEN)
    if not stem:
        _audit("classroom.quiz.start", "failed", request, current_user, detail="empty stem")
        raise HTTPException(status_code=400, detail="题干不能为空")

    qtype = req.question_type
    opts_clean: List[dict] = []
    for opt in (req.options or [])[:_QUIZ_MAX_OPTIONS]:
        text = _sanitize_text(opt.text, max_len=_QUIZ_MAX_OPTION_LEN)
        imgs = _normalize_quiz_images(opt.images or [])
        if not text and not imgs:
            continue
        opts_clean.append({"text": text, "images": imgs})

    min_opts = 2 if qtype in ("single", "multiple") else 2
    if len(opts_clean) < min_opts:
        _audit("classroom.quiz.start", "failed", request, current_user, detail="not enough options")
        raise HTTPException(status_code=400, detail="选项不足")

    correct_set = sorted({int(x) for x in (req.correct_answer or []) if 0 <= int(x) < len(opts_clean)})
    if qtype == "single":
        if len(correct_set) != 1:
            raise HTTPException(status_code=400, detail="单选题必须指定 1 个正确答案")
    elif qtype == "multiple":
        if len(correct_set) < 1:
            raise HTTPException(status_code=400, detail="多选题至少指定 1 个正确答案")
    elif qtype == "judge":
        if len(opts_clean) != 2:
            raise HTTPException(status_code=400, detail="判断题必须恰好 2 个选项")
        if len(correct_set) != 1:
            raise HTTPException(status_code=400, detail="判断题必须指定 1 个正确答案")

    extras = {
        "question_type": qtype,
        "stem": stem,
        "stem_images": _normalize_quiz_images(req.stem_images or []),
        "options": opts_clean,
        "correct_answer": correct_set,
        "analysis": _sanitize_text(req.analysis, max_len=_QUIZ_MAX_STEM_LEN),
        "source_question_id": int(req.source_question_id) if req.source_question_id else None,
        "source_bank_id": int(req.source_bank_id) if req.source_bank_id else None,
        "results_revealed": False,
    }

    try:
        session = create_classroom_interaction_session(
            session_type="quick_quiz",
            title=title,
            question=stem,
            options=[],
            target_device_ids=targets,
            target_group_ids=_sanitize_group_ids(req.group_ids),
            created_by=str(current_user.get("sub") or ""),
            duration_sec=int(req.duration_sec or 120),
            extras=extras,
        )
    except Exception as e:
        _audit("classroom.quiz.start", "failed", request, current_user, detail=str(e))
        raise HTTPException(status_code=400, detail=str(e))

    # 下发给学生的 payload 不包含正确答案
    student_payload = {
        "session_id": int(session.id),
        "title": title,
        "question_type": qtype,
        "stem": stem,
        "stem_images": extras["stem_images"],
        "options": opts_clean,
        "started_at": session.started_at,
        "expires_at": session.expires_at,
    }
    results = await batch_send_command_nowait_or_enqueue(
        online_targets,
        module="classroom",
        action="quiz_start",
        data=student_payload,
        log_message=f"classroom:quiz_start:{session.id}",
    )
    _audit(
        "classroom.quiz.start", "success", request, current_user,
        detail=f"session_id={session.id};targets={len(online_targets)};type={qtype};options={len(opts_clean)}",
    )

    detail = get_classroom_interaction_detail(int(session.id)) or {}
    return {"ok": True, **detail, "results": results}


@router.post("/interaction/quiz/show-results")
async def show_quick_quiz_results(req: QuickQuizShowResultsRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """向学生端公布小测结果（含正确答案 + 本人对错）。"""
    detail = get_classroom_interaction_detail(int(req.session_id))
    if not detail:
        _audit("classroom.quiz.show_results", "failed", request, current_user, detail="session not found")
        raise HTTPException(status_code=404, detail="session not found")

    session = detail.get("session", {}) or {}
    if str(session.get("type", "") or "") != "quick_quiz":
        _audit("classroom.quiz.show_results", "failed", request, current_user, detail="type mismatch")
        raise HTTPException(status_code=400, detail="only quick_quiz session supports show-results")

    targets = session.get("target_device_ids", []) or []
    if not isinstance(targets, list) or not targets:
        raise HTTPException(status_code=400, detail="session targets not configured")

    extras = session.get("extras", {}) or {}
    correct_answer = extras.get("correct_answer") or []

    # 构建每个设备的答题映射
    per_device: dict[str, dict] = {}
    for item in detail.get("responses", []) or []:
        did = str(item.get("device_id") or "")
        if not did:
            continue
        per_device[did] = {
            "selected": list(item.get("selected") or []),
            "is_correct": bool(item.get("is_correct", False)),
        }

    stats = (detail.get("stats", {}) or {}).get("quiz", {}) or {}
    base_payload = {
        "session_id": int(session.get("id") or req.session_id),
        "question_type": str(extras.get("question_type", "single") or "single"),
        "stem": str(extras.get("stem", "") or ""),
        "stem_images": list(extras.get("stem_images") or []),
        "options": list(extras.get("options") or []),
        "correct_answer": list(correct_answer),
        "analysis": str(extras.get("analysis", "") or ""),
        "accuracy": float(stats.get("accuracy", 0.0) or 0.0),
        "correct_count": int(stats.get("correct_count", 0) or 0),
        "response_count": int(stats.get("response_count", 0) or len(per_device)),
        "target_count": int(stats.get("target_count", 0) or len(targets)),
    }

    # 为每个设备定制"你的选择"，不泄露其他同学的答题
    import asyncio

    async def _send_one(did: str) -> tuple[str, dict]:
        mine = per_device.get(did, {"selected": [], "is_correct": False})
        payload = {**base_payload, "my_selected": mine.get("selected") or [], "my_correct": bool(mine.get("is_correct", False))}
        try:
            r = await send_command_to_device(
                did,
                module="classroom",
                action="quiz_results_show",
                data=payload,
                timeout=3.0,
                log_message=f"classroom:quiz_results_show:{req.session_id}",
            )
            return did, r
        except Exception as e:
            return did, {"ok": False, "error": str(e)}

    pairs = await asyncio.gather(*(_send_one(d) for d in targets))
    results: dict = {did: r for did, r in pairs}

    update_classroom_interaction_extras(int(req.session_id), {"results_revealed": True})

    _audit(
        "classroom.quiz.show_results", "success", request, current_user,
        detail=f"session_id={req.session_id};targets={len(targets)}",
    )
    detail2 = get_classroom_interaction_detail(int(req.session_id)) or detail
    return {"ok": True, **detail2, "results": results}


@router.get("/interaction/sessions")
async def list_interaction_sessions(
    limit: int = Query(1000, ge=1, le=2000),
    current_user: dict = Depends(require_password_changed),
):
    """课堂互动历史。教师只看自己发起的;admin 看全部。

    返回全部历史（上限 ``limit``，默认拉全），并为每条记录附带涉及的班级
    （``group_ids`` / ``group_names``）与学生姓名（``students``）字段，供前端
    按班级 / 学生筛选。学生姓名来自发起/响应时固化的快照，下课后仍有效。
    """
    sessions = list_classroom_interaction_sessions(
        limit=limit,
        created_by=creator_filter_for(current_user),
    )

    # 一次性构建 设备→(班级id, 班级名) 映射，用于从目标设备反推所属班级
    dev_group: dict[str, tuple] = {}
    group_name_by_id: dict[int, str] = {}
    try:
        for d in get_all_devices():
            gid = getattr(d, "group_id", None)
            gname = str(getattr(d, "group_name", "") or "")
            dev_group[str(d.id)] = (gid, gname)
            if gid is not None and gname:
                group_name_by_id[int(gid)] = gname
    except Exception:
        dev_group = {}

    items = []
    for s in sessions:
        try:
            targets = json.loads(s.target_device_ids_json or "[]")
            if not isinstance(targets, list):
                targets = []
        except Exception:
            targets = []
        try:
            tgroups = json.loads(s.target_group_ids_json or "[]")
            if not isinstance(tgroups, list):
                tgroups = []
        except Exception:
            tgroups = []

        # 班级集合：显式目标班级 ∪ 目标设备所属班级
        gid_set: set = set()
        for g in tgroups:
            try:
                gid_set.add(int(g))
            except Exception:
                continue
        for did in targets:
            info = dev_group.get(str(did))
            if info and info[0] is not None:
                gid_set.add(int(info[0]))
        group_ids = sorted(gid_set)
        group_names = [group_name_by_id.get(g, f"班级{g}") for g in group_ids]

        # 学生姓名 + 班级名快照（班级名取自绑定学生的「学生管理」班级）
        students: list = []
        class_set: set = set(group_names)  # 设备分组名也是「学生管理」班级筛选的来源之一
        try:
            tb = json.loads(getattr(s, "target_bindings_json", "") or "{}")
            if isinstance(tb, dict):
                seen = set()
                for v in tb.values():
                    nm = str((v or {}).get("student_name", "") or "").strip()
                    if nm and nm not in seen:
                        seen.add(nm)
                        students.append(nm)
                    cls = str((v or {}).get("student_class", "") or "").strip()
                    if cls:
                        class_set.add(cls)
        except Exception:
            students = []
        class_names = sorted(class_set)

        items.append(
            {
                "id": int(s.id),
                "type": str(s.session_type),
                "status": str(s.status),
                "title": str(s.title or ""),
                "question": str(s.question or ""),
                "created_at": str(s.created_at or ""),
                "created_by": str(s.created_by or ""),
                "started_at": str(s.started_at or ""),
                "expires_at": str(s.expires_at or ""),
                "closed_at": str(s.closed_at or ""),
                "target_count": len(targets),
                "group_ids": group_ids,
                "group_names": group_names,
                "class_names": class_names,
                "students": students,
                "winner_device_id": str(getattr(s, "winner_device_id", "") or ""),
                "winner_at": str(getattr(s, "winner_at", "") or ""),
            }
        )
    return {"ok": True, "sessions": items}


@router.get("/interaction/{session_id}")
async def get_interaction_detail(session_id: int, current_user: dict = Depends(require_password_changed)):
    _ = current_user
    detail = get_classroom_interaction_detail(int(session_id))
    if not detail:
        raise HTTPException(status_code=404, detail="session not found")
    return {"ok": True, **detail}


@router.post("/interaction/close")
async def close_interaction(req: InteractionCloseRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    detail = get_classroom_interaction_detail(int(req.session_id))
    if not detail:
        _audit("classroom.interaction.close", "failed", request, current_user, detail="session not found")
        raise HTTPException(status_code=404, detail="session not found")

    stype = str((detail.get("session") or {}).get("type", "") or "")
    if stype == "number_bomb":
        from ..number_bomb_service import number_bomb_manager
        await number_bomb_manager.cancel_session(int(req.session_id))

    closed = close_classroom_interaction_session(int(req.session_id))

    results = {}
    if bool(req.notify_clients):
        targets = detail.get("session", {}).get("target_device_ids", []) or []
        if isinstance(targets, list) and targets:
            results = await batch_send_command(
                targets,
                module="classroom",
                action="interaction_close",
                data={"session_id": int(req.session_id)},
                timeout=3.0,
                log_message=f"classroom:interaction_close:{req.session_id}",
            )

    if stype == "number_bomb":
        try:
            await device_hub._notify_subscribers({
                "type": "classroom_interaction_update",
                "session_id": int(req.session_id),
                "session_type": "number_bomb",
            })
        except Exception:
            pass

    _audit("classroom.interaction.close", "success", request, current_user, detail=f"session_id={req.session_id};notify={bool(req.notify_clients)}")
    detail2 = get_classroom_interaction_detail(int(req.session_id)) or detail
    return {"ok": True, **detail2, "closed": closed, "results": results}


@router.post("/number-bomb/start", dependencies=[Depends(require_feature("classroom.checkin"))])
async def start_number_bomb(
    req: NumberBombStartRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """发起数字炸弹活动：支持自定义区间、可选指定炸弹、随机洗牌轮转与多轮自动继续。"""
    from ..number_bomb_service import number_bomb_manager

    await assert_device_scope(current_user, req.device_ids, req.group_ids)
    targets = await run_db(_resolve_target_device_ids, req.device_ids, req.group_ids)
    if not targets:
        _audit("classroom.number_bomb.start", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    online_ids = set(device_hub.get_online_devices())
    online_targets = [t for t in targets if t in online_ids]
    if not online_targets:
        _audit("classroom.number_bomb.start", "failed", request, current_user, detail="no online targets")
        raise HTTPException(status_code=400, detail="所选设备中没有在线设备")

    def _load_player_meta():
        all_devices = get_all_devices()
        name_map = {str(d.id): str(d.name or d.id) for d in all_devices}
        try:
            binding_map = get_device_binding_map()
        except Exception:
            binding_map = {}
        student_ids: List[str] = []
        for did in online_targets:
            b = (binding_map or {}).get(did) or {}
            sname = str(b.get("student_name", "") or "").strip()
            if sname:
                name_map[did] = sname
            sid_str = str(b.get("student_id", "") or "").strip()
            if sid_str:
                student_ids.append(sid_str)
        avatar_map = get_student_avatar_file_id_map(student_ids) if student_ids else {}
        meta: dict[str, dict[str, str]] = {}
        for did in online_targets:
            b = (binding_map or {}).get(did) or {}
            sid_str = str(b.get("student_id", "") or "").strip()
            meta[did] = {
                "name": name_map.get(did, did),
                "avatar_file_id": avatar_map.get(sid_str, "") if sid_str else "",
            }
        return meta

    player_meta = await run_db(_load_player_meta)
    title = _sanitize_text(req.title, max_len=_MAX_INTERACTION_TITLE_LEN)
    try:
        res = await number_bomb_manager.start_session(
            targets=online_targets,
            group_ids=_sanitize_group_ids(req.group_ids),
            created_by=str(current_user.get("sub") or ""),
            title=title,
            min_val=int(req.min_val),
            max_val=int(req.max_val),
            bomb=req.bomb,
            choices_count=int(req.choices_count),
            turn_timeout_sec=int(req.turn_timeout_sec),
            enable_effects=bool(req.enable_effects),
            player_meta=player_meta,
        )
    except ValueError as exc:
        _audit("classroom.number_bomb.start", "failed", request, current_user, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sid = int(res["session"].id)
    _audit(
        "classroom.number_bomb.start",
        "success",
        request,
        current_user,
        detail=f"session_id={sid};targets={len(online_targets)};range={req.min_val}-{req.max_val}",
    )
    detail = await run_db(get_classroom_interaction_detail, sid) or {}
    return {"ok": True, **detail, "results": res["results"]}


@router.post("/number-bomb/peek", dependencies=[Depends(require_feature("classroom.checkin"))])
async def peek_number_bomb(
    req: NumberBombSessionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """教师端手动偷看当前数字炸弹（防投屏剧透，仅发起人/管理员可查看）。"""
    srow = await run_db(get_classroom_interaction_session, int(req.session_id))
    if not srow or srow.session_type != "number_bomb":
        raise HTTPException(status_code=404, detail="互动会话不存在")
    cf = creator_filter_for(current_user)
    if cf is not None and str(srow.created_by or "") != cf:
        raise HTTPException(status_code=404, detail="互动会话不存在")
    try:
        extras = json.loads(str(srow.extras_json or "") or "{}")
    except Exception:
        extras = {}
    bomb = extras.get("bomb")
    _audit("classroom.number_bomb.peek", "success", request, current_user, detail=f"session_id={req.session_id}")
    return {"ok": True, "session_id": int(req.session_id), "bomb": bomb}


@router.post("/number-bomb/force-pick", dependencies=[Depends(require_feature("classroom.checkin"))])
async def force_pick_number_bomb(
    req: NumberBombSessionRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """教师控场：立即替当前玩家随机选一个候选数字继续推进回合。"""
    from ..number_bomb_service import number_bomb_manager

    srow = await run_db(get_classroom_interaction_session, int(req.session_id))
    if not srow or srow.session_type != "number_bomb":
        raise HTTPException(status_code=404, detail="互动会话不存在")
    cf = creator_filter_for(current_user)
    if cf is not None and str(srow.created_by or "") != cf:
        raise HTTPException(status_code=404, detail="互动会话不存在")
    if srow.status != "active":
        raise HTTPException(status_code=400, detail="游戏已结束")

    res = await number_bomb_manager.force_pick(int(req.session_id))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=str(res.get("error") or "替选失败"))
    _audit(
        "classroom.number_bomb.force_pick",
        "success",
        request,
        current_user,
        detail=f"session_id={req.session_id};number={res.get('number')}",
    )
    detail = await run_db(get_classroom_interaction_detail, int(req.session_id)) or {}
    return {"ok": True, **detail, "pick_result": res}


@router.post("/interaction/poll/show-results")
async def show_poll_results(req: PollShowResultsRequest, request: Request, current_user: dict = Depends(require_password_changed)):
    """展示投票统计结果给学生端（仅投票会话，且会话已结束）。"""
    detail = get_classroom_interaction_detail(int(req.session_id))
    if not detail:
        _audit("classroom.poll.show_results", "failed", request, current_user, detail="session not found")
        raise HTTPException(status_code=404, detail="session not found")

    session = detail.get("session", {}) or {}
    if str(session.get("type", "") or "") != "poll":
        _audit("classroom.poll.show_results", "failed", request, current_user, detail="type mismatch")
        raise HTTPException(status_code=400, detail="only poll session supports show-results")

    status = str(session.get("status", "") or "")
    if status == "active":
        _audit("classroom.poll.show_results", "failed", request, current_user, detail="session still active")
        raise HTTPException(status_code=400, detail="session is still active")

    targets = session.get("target_device_ids", []) or []
    if not isinstance(targets, list) or not targets:
        _audit("classroom.poll.show_results", "failed", request, current_user, detail="empty targets")
        raise HTTPException(status_code=400, detail="session targets not configured")

    stats = detail.get("stats", {}) or {}
    command_data = {
        "session_id": int(session.get("id") or req.session_id),
        "question": str(session.get("question", "") or ""),
        "options": session.get("options", []) or [],
        "poll_counts": stats.get("poll_counts", []) or [],
        "target_count": int(stats.get("target_count", 0) or 0),
        "response_count": int(stats.get("response_count", 0) or 0),
        "expires_at": str(session.get("expires_at", "") or ""),
        "closed_at": str(session.get("closed_at", "") or ""),
        "status": status,
    }

    results = await batch_send_command(
        targets,
        module="classroom",
        action="poll_results_show",
        data=command_data,
        timeout=5.0,
        log_message=f"classroom:poll_results_show:{req.session_id}",
    )

    _audit("classroom.poll.show_results", "success", request, current_user, detail=f"session_id={req.session_id};targets={len(targets)}")
    detail2 = get_classroom_interaction_detail(int(req.session_id)) or detail
    return {"ok": True, **detail2, "results": results}


_INTERACTION_TYPE_LABELS = {
    "rollcall": "点名",
    "quick_answer": "抢答",
    "poll": "投票",
    "random_pick": "随机选人",
    "quick_quiz": "随堂小测",
    "number_bomb": "数字炸弹",
}


