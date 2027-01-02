"""设备管理路由"""
import base64
import json
import logging
import re
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import require_password_changed
from ..license_guard import require_feature
from ..audit import write_audit
from ..config import get_config
from ..db import (
    Device,
    SyncLog,
    delete_device,
    get_all_devices,
    get_device,
    get_device_binding_map,
    get_command_target_ids_by_group_ids,
    get_sync_logs,
    merge_device_extra,
    find_device_identity_merge_candidate,
    merge_device_identity,
)
from ..db.aio import run_db
from ..scoping import assert_device_scope, visible_device_ids
from ..websocket import device_hub
from ..websocket.handlers import (
    batch_send_command,
    get_screenwatch_frame_cache,
    clear_screenwatch_frame_cache,
    remember_screenwatch_stream,
    forget_screenwatch_stream,
    send_command_to_device,
)

router = APIRouter(prefix="/api/devices", tags=["设备管理"])
logger = logging.getLogger(__name__)
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=]+$")


class DeviceResponse(BaseModel):
    id: str
    name: str
    ip: str
    status: str
    last_seen: Optional[str]
    created_at: str
    group_id: Optional[int] = None
    group_name: str = ""
    os_info: str = ""
    online: bool = False
    last_status: Optional[dict] = None
    last_status_module: str = ""
    last_status_at: Optional[str] = None
    battery_has: bool = False
    battery_percent: int = -1
    battery_plugged: bool = False
    screenwatch_last_capture_at: Optional[str] = None
    screenwatch_last_width: int = 0
    screenwatch_last_height: int = 0
    bound_student_name: str = ""
    bound_student_id: str = ""
    lock_screen: bool = False
    input_lock: bool = False
    desktop_lock: bool = False
    hotkey_block: bool = False
    in_exam: bool = False
    foreground_app: str = ""
    foreground_title: str = ""
    foreground_at: Optional[str] = None
    headless: bool = False  # 无人登录(登录屏)的 headless 客户端：仅看屏/遠控可用
    message_open_windows: int = 0  # 学生端仍打开的教师消息窗口数（远程关闭入口据此显示）
    is_bigscreen: bool = False  # 教室大屏:范围指令默认排除,悬浮面板单独控制
    webview2_available: Optional[bool] = None  # None=旧版客户端未上报/未知; True=已安装; False=缺失已降级
    webview2_version: str = ""
    ui_mode: str = ""  # "webview2" | "legacy_tk" | ""
    ui_fallback_reason: str = ""


class DeviceListResponse(BaseModel):
    ok: bool = True
    devices: List[DeviceResponse]
    online_count: int
    total_count: int


class SyncLogResponse(BaseModel):
    id: int
    device_id: str
    module: str
    action: str
    status: str
    message: str
    created_at: str


class ScreenWatchPollRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    max_width: Optional[int] = None
    max_height: Optional[int] = None
    quality: Optional[int] = None
    timeout_sec: Optional[float] = None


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

    grouped_device_ids = get_command_target_ids_by_group_ids(_sanitize_group_ids(group_ids))
    for device_id in grouped_device_ids:
        if device_id in seen:
            continue
        seen.add(device_id)
        targets.append(device_id)

    return targets


def _to_int(value: object, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return int(default)


@router.get("", response_model=DeviceListResponse)
async def list_devices(current_user: dict = Depends(require_password_changed)):
    """获取设备列表（admin 全量；teacher 仅本人所属班级的设备）"""
    visible = await visible_device_ids(current_user)  # None=admin 全量
    online_ids = set(device_hub.get_online_devices())
    # headless 标志取自当前在线连接（模式切换=新连接置换时自动翻转）
    connections = device_hub.get_all_connections()

    # 仪表盘高频轮询：把这一串同步 DB 查询合并成一次线程池调用，避免独占事件循环。
    def _fetch():
        from ..db.crud import (
            get_all_device_lock_states,
            get_all_device_input_locks,
            get_all_device_desktop_locks,
            get_all_device_hotkey_blocks,
        )
        in_exam = set()
        return (
            get_all_devices(),
            get_device_binding_map(),
            get_all_device_lock_states(),
            get_all_device_input_locks(),
            get_all_device_desktop_locks(),
            get_all_device_hotkey_blocks(),
            in_exam,
        )

    (
        devices,
        binding_map,
        lock_states,
        input_locks,
        desktop_locks,
        hotkey_blocks,
        in_exam_ids,
    ) = await run_db(_fetch)

    if visible is not None:
        allowed = set(visible)
        devices = [d for d in devices if d.id in allowed]
        online_ids = online_ids & allowed

    device_list = []
    for d in devices:
        extra = {}
        try:
            extra = json.loads(d.extra or "{}") if isinstance(d.extra, str) else {}
        except Exception:
            extra = {}

        binding = binding_map.get(d.id, {})
        fg = (extra.get("foreground") or {}) if isinstance(extra, dict) else {}
        if not isinstance(fg, dict):
            fg = {}
        nui = (extra.get("native_ui_status") or {}) if isinstance(extra, dict) else {}
        if not isinstance(nui, dict):
            nui = {}
        raw_wv2 = nui.get("webview2_available")
        wv2_avail = bool(raw_wv2) if isinstance(raw_wv2, bool) else None
        device_list.append(
            DeviceResponse(
                id=d.id,
                name=d.name,
                ip=d.ip,
                status="online" if d.id in online_ids else "offline",
                last_seen=d.last_seen,
                created_at=d.created_at,
                group_id=d.group_id,
                group_name=d.group_name,
                os_info=d.os_info,
                online=d.id in online_ids,
                last_status=extra.get("last_status") if isinstance(extra, dict) else None,
                last_status_module=(extra.get("last_status_module") or "") if isinstance(extra, dict) else "",
                last_status_at=extra.get("last_status_at") if isinstance(extra, dict) else None,
                battery_has=bool((extra.get("battery_status") or {}).get("has_battery", False)) if isinstance(extra, dict) else False,
                battery_percent=_to_int((extra.get("battery_status") or {}).get("percent", -1), -1) if isinstance(extra, dict) else -1,
                battery_plugged=bool((extra.get("battery_status") or {}).get("plugged", False)) if isinstance(extra, dict) else False,
                screenwatch_last_capture_at=extra.get("screenwatch_last_capture_at") if isinstance(extra, dict) else None,
                screenwatch_last_width=_to_int(extra.get("screenwatch_last_width", 0), 0) if isinstance(extra, dict) else 0,
                screenwatch_last_height=_to_int(extra.get("screenwatch_last_height", 0), 0) if isinstance(extra, dict) else 0,
                bound_student_name=str(binding.get("student_name", "")),
                bound_student_id=str(binding.get("student_id", "")),
                lock_screen=lock_states.get(d.id) == "locked",
                input_lock=bool(input_locks.get(d.id, False)),
                desktop_lock=bool(desktop_locks.get(d.id, False)),
                hotkey_block=bool(hotkey_blocks.get(d.id, False)),
                in_exam=d.id in in_exam_ids,
                foreground_app=str(fg.get("process_name", "") or ""),
                foreground_title=str(fg.get("window_title", "") or ""),
                foreground_at=(extra.get("foreground_at") if isinstance(extra, dict) else None),
                headless=bool(getattr(connections.get(d.id), "headless", False)),
                message_open_windows=_to_int((extra.get("message_windows") or {}).get("open_count", 0), 0) if isinstance(extra, dict) else 0,
                is_bigscreen=bool(getattr(d, "is_bigscreen", 0)),
                webview2_available=wv2_avail,
                webview2_version=str(nui.get("webview2_version", "") or ""),
                ui_mode=str(nui.get("ui_mode", "") or ""),
                ui_fallback_reason=str(nui.get("fallback_reason", "") or ""),
            )
        )

    return DeviceListResponse(devices=device_list, online_count=len(online_ids), total_count=len(devices))


@router.get("/online")
async def list_online_devices(current_user: dict = Depends(require_password_changed)):
    """获取在线设备列表"""
    visible = await visible_device_ids(current_user)
    online_ids = device_hub.get_online_devices()
    if visible is not None:
        allowed = set(visible)
        online_ids = [d for d in online_ids if d in allowed]
    connections = device_hub.get_all_connections()

    devices = []
    for device_id in online_ids:
        conn = connections.get(device_id)
        if conn:
            devices.append(
                {
                    "id": device_id,
                    "name": conn.device_name,
                    "ip": conn.ip,
                    "os_info": conn.os_info,
                    "connected_at": conn.connected_at,
                }
            )

    return {"ok": True, "devices": devices, "count": len(devices)}


@router.get("/{device_id}")
async def get_device_detail(device_id: str, current_user: dict = Depends(require_password_changed)):
    """获取单个设备详情"""
    visible = await visible_device_ids(current_user)
    device = get_device(device_id)
    if device is None or (visible is not None and device_id not in set(visible)):
        # 越权访问返回 404 而非 403，避免教师探测他人设备存在性
        raise HTTPException(status_code=404, detail="设备不存在")

    online = device_id in device_hub.get_online_devices()
    conn = device_hub.get_connection(device_id)
    extra = {}
    try:
        extra = json.loads(device.extra or "{}") if isinstance(device.extra, str) else {}
    except Exception:
        extra = {}

    nui = (extra.get("native_ui_status") or {}) if isinstance(extra, dict) else {}
    if not isinstance(nui, dict):
        nui = {}
    raw_wv2 = nui.get("webview2_available")
    return {
        "ok": True,
        "device": {
            "id": device.id,
            "name": device.name,
            "ip": conn.ip if conn else device.ip,
            "status": "online" if online else "offline",
            "last_seen": device.last_seen,
            "created_at": device.created_at,
            "group_id": device.group_id,
            "group_name": device.group_name,
            "os_info": conn.os_info if conn else device.os_info,
            "online": online,
            "last_status": extra.get("last_status") if isinstance(extra, dict) else None,
            "last_status_module": (extra.get("last_status_module") or "") if isinstance(extra, dict) else "",
            "last_status_at": extra.get("last_status_at") if isinstance(extra, dict) else None,
            "screenwatch_last_capture_at": extra.get("screenwatch_last_capture_at") if isinstance(extra, dict) else None,
            "screenwatch_last_width": _to_int(extra.get("screenwatch_last_width", 0), 0) if isinstance(extra, dict) else 0,
            "screenwatch_last_height": _to_int(extra.get("screenwatch_last_height", 0), 0) if isinstance(extra, dict) else 0,
            "webview2_available": bool(raw_wv2) if isinstance(raw_wv2, bool) else None,
            "webview2_version": str(nui.get("webview2_version", "") or ""),
            "ui_mode": str(nui.get("ui_mode", "") or ""),
            "ui_fallback_reason": str(nui.get("fallback_reason", "") or ""),
        },
    }


@router.delete("/{device_id}")
async def remove_device(device_id: str, request: Request, current_user: dict = Depends(require_password_changed)):
    """删除设备"""
    connection = device_hub.get_connection(device_id)
    from . import screenbroadcast as _screenbroadcast
    topology_token = _screenbroadcast.capture_device_topology_token(
        device_id, connection,
    )
    await assert_device_scope(current_user, device_ids=[device_id])
    device = await run_db(get_device, device_id)
    if device is None:
        await run_db(
            write_audit,
            action="devices.remove",
            result="failed",
            request=request,
            current_user=current_user,
            device_id=device_id,
            detail="device not found",
        )
        raise HTTPException(status_code=404, detail="设备不存在")

    removed_connection = None
    if connection is not None:
        removed_connection = await device_hub.unregister(
            device_id, expected_connection=connection,
        )

    # 删除同名重复设备时，把旧 device_id 的课堂绑定/目标并入保留设备。
    # 只删主记录会留下“学生签到挂在一个已消失设备上”的视图；合并不影响历史事实。
    merge_target = await run_db(
        find_device_identity_merge_candidate,
        str(getattr(device, "name", "") or ""),
        exclude_device_id=device_id,
    )
    if merge_target:
        try:
            await assert_device_scope(current_user, device_ids=[merge_target])
        except HTTPException:
            # 同名设备不在当前教师范围内时不跨班合并；普通删除仍保留考勤绑定。
            merge_target = None
    merge_result = None
    if merge_target:
        merge_result = await run_db(
            merge_device_identity,
            device_id,
            merge_target,
            actor=str(current_user.get("sub") or ""),
            reason="delete duplicate device",
        )

    def _delete_and_audit() -> None:
        if not (merge_result or {}).get("ok"):
            delete_device(device_id)
        write_audit(
            action="devices.remove",
            result="success",
            request=request,
            current_user=current_user,
            device_id=device_id,
            detail=(
                f"merged into {merge_target}"
                if (merge_result or {}).get("ok") else ""
            ),
        )

    await run_db(_delete_and_audit)
    if (
        removed_connection is connection
        and device_hub.get_connection(device_id) is None
    ):
        await _screenbroadcast.handle_device_topology_change(
            device_id, online=False, token=topology_token,
        )

    if (merge_result or {}).get("ok"):
        return {"ok": True, "message": f"设备已删除，考勤记录已合并到 {merge_target}"}
    return {"ok": True, "message": "设备已删除"}


@router.get("/{device_id}/logs")
async def get_device_logs(device_id: str, limit: int = 50, current_user: dict = Depends(require_password_changed)):
    """获取设备同步日志"""
    await assert_device_scope(current_user, device_ids=[device_id])
    logs = get_sync_logs(device_id, limit)
    return {
        "ok": True,
        "logs": [
            SyncLogResponse(
                id=log.id,
                device_id=log.device_id,
                module=log.module,
                action=log.action,
                status=log.status,
                message=log.message,
                created_at=log.created_at,
            )
            for log in logs
        ],
    }


# ===== 待下发命令查询 / 取消 =====


@router.get("/{device_id}/pending-commands")
async def get_device_pending_commands(
    device_id: str, status: str = "", current_user: dict = Depends(require_password_changed)
):
    """获取设备的命令队列（可按 status 筛选：pending/delivered/expired）"""
    await assert_device_scope(current_user, device_ids=[device_id])
    from ..db import get_device_command_history
    commands = get_device_command_history(device_id, status=status)
    return {"ok": True, "commands": commands}


class CancelCommandsRequest(BaseModel):
    command_ids: list[int]


@router.post("/{device_id}/pending-commands/cancel")
async def cancel_device_pending_commands(
    device_id: str, body: CancelCommandsRequest, current_user: dict = Depends(require_password_changed)
):
    """取消该设备的待发命令（仅 pending 状态可取消）"""
    await assert_device_scope(current_user, device_ids=[device_id])
    from ..db import cancel_pending_commands_by_ids
    cancelled = cancel_pending_commands_by_ids(body.command_ids)
    return {"ok": True, "cancelled": cancelled}


# ===== 屏幕监看 v2（推送式流） =====


class ScreenWatchStartRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)
    fps: Optional[float] = None
    max_width: Optional[int] = None
    max_height: Optional[int] = None
    quality: Optional[int] = None
    monitor_index: Optional[int] = None


class ScreenWatchStopRequest(BaseModel):
    device_ids: List[str] = Field(default_factory=list)
    group_ids: List[int] = Field(default_factory=list)


class ScreenWatchHiresRequest(BaseModel):
    device_id: str
    max_width: int = 1920
    max_height: int = 1080
    quality: int = 85
    monitor_index: int = 0


class ScreenWatchListMonitorsRequest(BaseModel):
    device_id: str


def _check_screenwatch_enabled(request: Request, current_user: dict):
    cfg = get_config()
    sw_cfg = getattr(cfg, "screenwatch", None)
    if not bool(getattr(sw_cfg, "enabled", True)):
        write_audit(
            action="devices.screenwatch",
            result="failed",
            request=request,
            current_user=current_user,
            detail="disabled by config",
        )
        raise HTTPException(status_code=403, detail="屏幕监看功能已禁用")
    return cfg, sw_cfg


@router.post("/screenwatch/start", dependencies=[Depends(require_feature("screenwatch"))])
async def start_screenwatch_stream(
    req: ScreenWatchStartRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """向选中设备发送 start_stream 命令，客户端将开始推送帧。"""
    cfg, sw_cfg = _check_screenwatch_enabled(request, current_user)
    await assert_device_scope(current_user, req.device_ids, req.group_ids)

    target_ids = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not target_ids:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    fps = float(req.fps if req.fps is not None else getattr(sw_cfg, "default_fps", 1.0))
    width = int(req.max_width if req.max_width is not None else getattr(sw_cfg, "default_width", 320))
    height = int(req.max_height if req.max_height is not None else getattr(sw_cfg, "default_height", 180))
    quality = int(req.quality if req.quality is not None else getattr(sw_cfg, "default_quality", 45))
    monitor_index = int(req.monitor_index if req.monitor_index is not None else 0)

    max_fps = float(getattr(sw_cfg, "max_fps", 5.0))
    max_w = int(getattr(sw_cfg, "max_width", 1920))
    max_h = int(getattr(sw_cfg, "max_height", 1080))
    max_q = int(getattr(sw_cfg, "max_quality", 90))

    fps = max(0.1, min(max_fps, fps))
    width = max(64, min(max_w, width))
    height = max(64, min(max_h, height))
    quality = max(20, min(max_q, quality))
    monitor_index = max(0, monitor_index)

    payload = {
        "fps": fps,
        "max_width": width,
        "max_height": height,
        "quality": quality,
        "monitor_index": monitor_index,
    }
    timeout = float(getattr(sw_cfg, "command_timeout_sec", 6.0))

    results = await batch_send_command(
        target_ids, "screenwatch", "start_stream", payload,
        timeout=timeout,
        log_message=f"screenwatch start {width}x{height} q={quality} fps={fps}",
    )
    for did in target_ids:
        remember_screenwatch_stream(did, payload)

    write_audit(
        action="devices.screenwatch.start",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"targets={len(target_ids)};fps={fps};size={width}x{height};q={quality}",
    )

    return {"ok": True, "results": results, "target_device_ids": target_ids, "options": payload}


@router.post("/screenwatch/stop")
async def stop_screenwatch_stream(
    req: ScreenWatchStopRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """停止选中设备的屏幕流并清除帧缓存。"""
    sw_cfg = getattr(get_config(), "screenwatch", None)
    await assert_device_scope(current_user, req.device_ids, req.group_ids)

    target_ids = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not target_ids:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    timeout = float(getattr(sw_cfg, "command_timeout_sec", 6.0))
    results = await batch_send_command(
        target_ids, "screenwatch", "stop_stream", {},
        timeout=timeout,
        log_message="screenwatch stop",
    )

    for did in target_ids:
        forget_screenwatch_stream(did)
        clear_screenwatch_frame_cache(did)

    write_audit(
        action="devices.screenwatch.stop",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"targets={len(target_ids)}",
    )

    return {"ok": True, "results": results, "target_device_ids": target_ids}


@router.get("/screenwatch/cached-frames", dependencies=[Depends(require_feature("screenwatch"))])
async def get_cached_frames(
    current_user: dict = Depends(require_password_changed),
    device_ids: Optional[str] = None,
):
    """返回缓存的最新帧（页面刷新/初始加载时恢复用；教师仅本班设备，可选 device_ids 逗号过滤）。"""
    # 在事件循环上原子快照缓存（dict.items() 期间不能让 WS 帧处理器并发改动），
    # 再把可能上百张 JPEG 的 base64 编码（纯 CPU）卸到线程池。
    items = list(get_screenwatch_frame_cache().items())
    visible = await visible_device_ids(current_user)
    if visible is not None:
        allowed = set(visible)
        items = [(did, frame) for did, frame in items if did in allowed]
    if isinstance(device_ids, str) and device_ids.strip():
        requested = set(_sanitize_device_ids(device_ids.split(",")))
        items = [(did, frame) for did, frame in items if did in requested]

    def _encode():
        out = {}
        for did, frame in items:
            jpeg = frame.get("jpeg") or b""
            b64 = base64.b64encode(jpeg).decode("ascii") if jpeg else ""
            out[did] = {
                "ok": True,
                "thumbnail": {
                    "format": "jpeg",
                    "width": frame.get("width", 0),
                    "height": frame.get("height", 0),
                    "captured_at": frame.get("captured_at", ""),
                    "image_data_url": f"data:image/jpeg;base64,{b64}",
                    "monitor_index": frame.get("monitor_index", 0),
                    "frame_hash": frame.get("frame_hash", ""),
                },
            }
        return out

    frames = await run_db(_encode)
    return {"ok": True, "frames": frames, "count": len(frames)}


@router.post("/screenwatch/hires", dependencies=[Depends(require_feature("screenwatch"))])
async def request_hires_capture(
    req: ScreenWatchHiresRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """单设备高清单次截图（点击缩略图放大时使用）。"""
    cfg, sw_cfg = _check_screenwatch_enabled(request, current_user)
    await assert_device_scope(current_user, device_ids=[req.device_id])

    max_w = int(getattr(sw_cfg, "highres_max_width", 1920))
    max_h = int(getattr(sw_cfg, "highres_max_height", 1080))
    max_q = int(getattr(sw_cfg, "highres_max_quality", 90))

    width = max(64, min(max_w, req.max_width))
    height = max(64, min(max_h, req.max_height))
    quality = max(20, min(max_q, req.quality))
    monitor_index = max(0, req.monitor_index)

    timeout = float(getattr(sw_cfg, "command_timeout_sec", 6.0)) + 4.0  # 高清截图给更多时间

    result = await send_command_to_device(
        req.device_id, "screenwatch", "capture_single",
        {"max_width": width, "max_height": height, "quality": quality, "monitor_index": monitor_index},
        timeout=timeout,
        log_message=f"screenwatch hires {width}x{height} q={quality}",
    )

    if not result.get("ok"):
        write_audit(
            action="devices.screenwatch.hires",
            result="failed",
            request=request,
            current_user=current_user,
            device_id=req.device_id,
            detail=str(result.get("error", "")),
        )
        return result

    # 将 image_base64 转为 data URL
    thumbnail = result.get("thumbnail", {})
    if isinstance(thumbnail, dict) and thumbnail.get("image_base64"):
        thumbnail["image_data_url"] = f"data:image/jpeg;base64,{thumbnail['image_base64']}"
        del thumbnail["image_base64"]

    write_audit(
        action="devices.screenwatch.hires",
        result="success",
        request=request,
        current_user=current_user,
        device_id=req.device_id,
        detail=f"size={width}x{height};q={quality}",
    )

    return result


@router.post("/screenwatch/list-monitors", dependencies=[Depends(require_feature("screenwatch"))])
async def list_device_monitors(
    req: ScreenWatchListMonitorsRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """查询设备的可用显示器列表。"""
    cfg, sw_cfg = _check_screenwatch_enabled(request, current_user)
    await assert_device_scope(current_user, device_ids=[req.device_id])

    timeout = float(getattr(sw_cfg, "command_timeout_sec", 6.0))
    result = await send_command_to_device(
        req.device_id, "screenwatch", "list_monitors", {},
        timeout=timeout,
        log_message="screenwatch list_monitors",
    )
    return result


@router.post("/screenwatch/poll", deprecated=True, dependencies=[Depends(require_feature("screenwatch"))])
async def poll_screenwatch(
    req: ScreenWatchPollRequest,
    request: Request,
    current_user: dict = Depends(require_password_changed),
):
    """（已废弃）旧版轮询接口，请使用 /screenwatch/start + WebSocket 推送。"""
    cfg, sw_cfg = _check_screenwatch_enabled(request, current_user)
    await assert_device_scope(current_user, req.device_ids, req.group_ids)

    target_device_ids = _resolve_target_device_ids(req.device_ids, req.group_ids)
    if not target_device_ids:
        raise HTTPException(status_code=400, detail="请选择至少一个设备")

    width = int(req.max_width if req.max_width is not None else getattr(sw_cfg, "default_width", 320))
    height = int(req.max_height if req.max_height is not None else getattr(sw_cfg, "default_height", 180))
    quality = int(req.quality if req.quality is not None else getattr(sw_cfg, "default_quality", 45))
    timeout_sec = float(req.timeout_sec if req.timeout_sec is not None else getattr(sw_cfg, "command_timeout_sec", 6.0))

    payload = {"max_width": width, "max_height": height, "quality": quality}

    raw_results = await batch_send_command(
        target_device_ids, "screenwatch", "capture_thumbnail", payload,
        timeout=timeout_sec,
        log_message=f"screenwatch poll {width}x{height} q={quality}",
    )

    max_b64_len = max(2048, int(getattr(sw_cfg, "max_image_base64_length", 900000) or 900000))
    results = {}
    ok_count = 0

    for device_id in target_device_ids:
        raw = raw_results.get(device_id, {"ok": False, "error": "no response"})
        item = raw if isinstance(raw, dict) else {"ok": False, "error": "invalid response payload"}
        if not bool(item.get("ok")):
            results[device_id] = {"ok": False, "error": str(item.get("error", "capture failed"))}
            continue

        thumbnail = item.get("thumbnail")
        if not isinstance(thumbnail, dict):
            results[device_id] = {"ok": False, "error": "invalid thumbnail payload"}
            continue

        image_base64 = str(thumbnail.get("image_base64", "") or "").strip()
        captured_at = str(thumbnail.get("captured_at", "") or "")
        img_width = int(thumbnail.get("width", 0) or 0)
        img_height = int(thumbnail.get("height", 0) or 0)

        if not image_base64 or img_width <= 0 or img_height <= 0:
            results[device_id] = {"ok": False, "error": "invalid thumbnail"}
            continue
        if len(image_base64) > max_b64_len:
            results[device_id] = {"ok": False, "error": "thumbnail payload too large"}
            continue

        ok_count += 1
        results[device_id] = {
            "ok": True,
            "thumbnail": {
                "format": "jpeg",
                "width": img_width,
                "height": img_height,
                "captured_at": captured_at,
                "image_data_url": f"data:image/jpeg;base64,{image_base64}",
            },
        }

    write_audit(
        action="devices.screenwatch.poll",
        result="success",
        request=request,
        current_user=current_user,
        detail=f"targets={len(target_device_ids)};ok={ok_count};size={width}x{height};q={quality}",
    )

    return {
        "ok": True,
        "results": results,
        "target_device_ids": target_device_ids,
        "options": {"max_width": width, "max_height": height, "quality": quality, "timeout_sec": timeout_sec},
    }


