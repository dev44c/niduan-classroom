"""系统控制路由：关机、重启、注销、睡眠、修改计算机名、音量控制。"""
from __future__ import annotations

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..auth import require_password_changed
from ..authz import require_user_feature
from ..scoping import assert_device_scope
from ..websocket.handlers import batch_send_command, batch_send_command_nowait_or_enqueue

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/sysctl", tags=["系统控制"], dependencies=[Depends(require_user_feature("sysctl"))])


class SysctlCommandRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    action: Literal["shutdown", "restart", "cancel_shutdown", "rename", "logout", "sleep"]
    delay: int = Field(default=0, ge=0, le=3600)
    reason: Optional[str] = Field(default=None, max_length=500)
    new_name: Optional[str] = None


class SendKeysRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    combo: Optional[List[str]] = None      # 组合键名列表，如 ["ctrl", "s"]、["f5"]
    text: Optional[str] = Field(default=None, max_length=2000)  # 键入到当前焦点的文本


@router.post("/command")
async def sysctl_command(req: SysctlCommandRequest, current_user: dict = Depends(require_password_changed)):
    await assert_device_scope(current_user, req.device_ids, [])
    data: dict = {}
    if req.action in ("shutdown", "restart"):
        data["delay"] = req.delay
        if req.reason:
            data["reason"] = req.reason.strip()
    elif req.action == "rename":
        if not req.new_name or not req.new_name.strip():
            return {"ok": False, "error": "new_name is required"}
        name = req.new_name.strip()
        if len(name) > 15:
            return {"ok": False, "error": "计算机名不能超过15个字符"}
        data["new_name"] = name
    # cancel_shutdown / logout / sleep need no extra data

    # rename 需要客户端回传 new_name/need_restart 给前端确认,必须等待响应
    if req.action == "rename":
        results = await batch_send_command(
            device_ids=req.device_ids,
            module="sysctl",
            action=req.action,
            data=data,
            timeout=30,
        )
    else:
        # 关机/重启/取消/注销/睡眠: 仪表盘点击后不需要等待客户端响应,
        # 离线设备入队待上线后执行(TTL 1 小时,超期自动丢弃避免重启后误执行陈旧关机指令)
        results = await batch_send_command_nowait_or_enqueue(
            device_ids=req.device_ids,
            module="sysctl",
            action=req.action,
            data=data,
            ttl_sec=3600,
            log_message=f"sysctl:{req.action}",
        )
    return {"ok": True, "results": results}


class VolumeCommandRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    action: Literal["set", "mute", "unmute"]
    volume: Optional[int] = Field(default=None, ge=0, le=100)


# ===== 开机(网络唤醒 WOL) =====

class WakeRequest(BaseModel):
    # 空 = 当前用户可见的全部设备
    device_ids: List[str] = Field(default_factory=list, max_length=5000)
    # 仅"全部"模式生效:对齐前端 bigscreen_default_include 偏好
    include_bigscreen: bool = False


def _wol_available() -> bool:
    """仅在服务端运行于本地局域网模式(发现应答器已启用)时提供开机。"""
    try:
        from ..discovery_responder import get_responder
        return get_responder() is not None
    except Exception:
        return False


@router.get("/wol/status")
async def sysctl_wol_status(current_user: dict = Depends(require_password_changed)):
    available = _wol_available()
    count = 0
    if available:
        from ..db.crud import get_device_wol_rows
        from ..db.aio import run_db
        from ..scoping import visible_device_ids
        from ..wol import parse_wol_targets
        visible = await visible_device_ids(current_user)
        rows = await run_db(get_device_wol_rows, visible)
        count = sum(1 for r in rows if parse_wol_targets(r["wol_targets"]))
    return {
        "available": available,
        "reason": "" if available else "服务端未运行在本地局域网模式",
        "devices_with_mac": count,
    }


@router.post("/wake")
async def sysctl_wake(req: WakeRequest, current_user: dict = Depends(require_password_changed)):
    from fastapi import HTTPException

    if not _wol_available():
        raise HTTPException(status_code=409, detail="wol_unavailable")

    from ..config import get_config
    from ..db.aio import run_db
    from ..db.crud import get_device_wol_rows
    from ..scoping import visible_device_ids
    from ..websocket import device_hub
    from ..wol import estimate_seconds, parse_wol_targets, wake_scheduler

    explicit = [str(d).strip() for d in req.device_ids if str(d or "").strip()]
    if explicit:
        await assert_device_scope(current_user, explicit, [])
        rows = await run_db(get_device_wol_rows, explicit)
    else:
        visible = await visible_device_ids(current_user)
        rows = await run_db(get_device_wol_rows, visible)
        if not req.include_bigscreen:
            rows = [r for r in rows if not r["is_bigscreen"]]

    online = set(device_hub.get_online_devices())
    skipped_online: list[str] = []
    skipped_no_mac: list[str] = []
    targets: dict[str, list[dict]] = {}
    for r in rows:
        did = r["id"]
        if did in online:
            skipped_online.append(did)
            continue
        wol_targets = parse_wol_targets(r["wol_targets"])
        if not wol_targets:
            skipped_no_mac.append(did)
            continue
        targets[did] = wol_targets

    cfg = get_config().wol
    if targets:
        wake_scheduler.submit(targets, batch_size=cfg.batch_size, batch_interval=cfg.batch_interval_sec)
    logger.info(
        "sysctl:wake user=%s queued=%d skipped_online=%d skipped_no_mac=%d",
        current_user.get("sub", ""), len(targets), len(skipped_online), len(skipped_no_mac),
    )
    return {
        "ok": True,
        "queued": len(targets),
        "skipped_online": skipped_online,
        "skipped_no_mac": skipped_no_mac,
        "est_seconds": estimate_seconds(len(targets), cfg.batch_size, cfg.batch_interval_sec),
    }


@router.post("/send-keys")
async def sysctl_send_keys(req: SendKeysRequest, current_user: dict = Depends(require_password_changed)):
    """向设备发送按键（组合键或文本）。客户端走原生输入注入，无 PowerShell 开销。
    fire-and-forget：不等待回执，离线设备入队。"""
    await assert_device_scope(current_user, req.device_ids, [])
    data: dict = {}
    if req.combo:
        data["combo"] = req.combo
    if req.text is not None:
        data["text"] = req.text
    results = await batch_send_command_nowait_or_enqueue(
        device_ids=req.device_ids,
        module="sysctl",
        action="send_keys",
        data=data,
    )
    return {"ok": True, "results": results}


@router.post("/volume")
async def sysctl_volume(req: VolumeCommandRequest, current_user: dict = Depends(require_password_changed)):
    await assert_device_scope(current_user, req.device_ids, [])
    logger.info("[sysctl/volume] action=%s volume=%s devices=%s",
                req.action, req.volume, req.device_ids)
    data: dict = {"action": req.action}
    if req.action == "set":
        if req.volume is None:
            return {"ok": False, "error": "volume is required for set action"}
        data["volume"] = req.volume

    results = await batch_send_command_nowait_or_enqueue(
        device_ids=req.device_ids,
        module="sysctl",
        action="volume",
        data=data,
        ttl_sec=1800,
        log_message=f"sysctl:volume:{req.action}",
    )
    logger.info("[sysctl/volume] results=%s", results)
    return {"ok": True, "results": results}


class VolumeLockRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    # lock         : 合并 volume/mute 到已有约束
    # unlock       : 清空所有约束
    # unlock_volume: 只清音量约束，保留静音约束（若有）
    # unlock_mute  : 只清静音约束，保留音量约束（若有）
    action: Literal["lock", "unlock", "unlock_volume", "unlock_mute"]
    volume: Optional[int] = Field(default=None, ge=0, le=100)
    mute: Optional[bool] = None


def _merge_volume_lock(existing: dict, req: VolumeLockRequest) -> dict:
    """根据请求动作合并音量锁约束。返回合并后的完整约束字典（空表示无任何锁定）。"""
    cur_volume = existing.get("volume") if isinstance(existing, dict) else None
    cur_mute = existing.get("mute") if isinstance(existing, dict) else None

    if req.action == "unlock":
        return {}
    if req.action == "unlock_volume":
        if cur_mute is None:
            return {}
        return {"action": "lock", "mute": cur_mute}
    if req.action == "unlock_mute":
        if cur_volume is None:
            return {}
        return {"action": "lock", "volume": cur_volume}

    # lock：增量合并
    new_volume = req.volume if req.volume is not None else cur_volume
    new_mute = req.mute if req.mute is not None else cur_mute
    if new_volume is None and new_mute is None:
        return {}
    merged: dict = {"action": "lock"}
    if new_volume is not None:
        merged["volume"] = new_volume
    if new_mute is not None:
        merged["mute"] = new_mute
    return merged


@router.post("/volume-lock")
async def sysctl_volume_lock(req: VolumeLockRequest, current_user: dict = Depends(require_password_changed)):
    await assert_device_scope(current_user, req.device_ids, [])
    logger.info("[sysctl/volume-lock] request action=%s volume=%s mute=%s devices=%s",
                req.action, req.volume, req.mute, req.device_ids)
    from ..db.crud import get_device_volume_lock, set_device_volume_lock

    # 逐台合并、持久化、计算要下发的命令（各设备 merged 状态可能不同）
    results: dict = {}
    merged_states: dict[str, dict] = {}
    for device_id in req.device_ids:
        try:
            existing = get_device_volume_lock(device_id) or {}
        except Exception as e:
            logger.warning("[sysctl/volume-lock] read existing failed device=%s err=%s", device_id, e)
            existing = {}
        merged = _merge_volume_lock(existing, req)
        merged_states[device_id] = merged
        logger.info("[sysctl/volume-lock] merge device=%s existing=%s -> merged=%s",
                    device_id, existing, merged)
        try:
            set_device_volume_lock(device_id, merged)
        except Exception as e:
            logger.warning("[sysctl/volume-lock] persist failed device=%s err=%s", device_id, e)

    # 按 merged 状态分组后批量下发，减少并发任务数
    import json as _json
    groups: dict[str, list[str]] = {}
    group_payload: dict[str, dict] = {}
    for device_id, merged in merged_states.items():
        payload = dict(merged) if merged else {"action": "unlock"}
        key = _json.dumps(payload, sort_keys=True, ensure_ascii=False)
        groups.setdefault(key, []).append(device_id)
        group_payload[key] = payload
    for key, ids in groups.items():
        logger.info("[sysctl/volume-lock] dispatch payload=%s devices=%s", group_payload[key], ids)
        # 合并状态在派发前已持久化到 DB,客户端回执只是确认,无需等待
        # (设备重连时 sync provider 会按持久化状态原样下发,与此次下发等价)
        r = await batch_send_command_nowait_or_enqueue(
            device_ids=ids,
            module="sysctl",
            action="volume_lock",
            data=group_payload[key],
            ttl_sec=3600,
            log_message="sysctl:volume_lock",
        )
        results.update(r)
    ok_count = sum(1 for v in results.values() if isinstance(v, dict) and v.get("ok"))
    logger.info("[sysctl/volume-lock] done ok=%d/%d states=%s",
                ok_count, len(results), merged_states)
    return {"ok": True, "results": results, "states": merged_states}


class VolumeLockStatusRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)


@router.post("/volume-lock/status")
async def sysctl_volume_lock_status(req: VolumeLockStatusRequest, current_user: dict = Depends(require_password_changed)):
    """返回每台设备当前已持久化的音量锁约束（{} 表示未锁定）。

    这是"期望状态"——客户端 daemon 会按此值强制执行，重连时 sync provider
    也会原样下发，因此等同于实际运行状态。
    """
    await assert_device_scope(current_user, req.device_ids, [])
    from ..db.crud import get_device_volume_lock
    states: dict[str, dict] = {}
    for device_id in req.device_ids:
        try:
            states[device_id] = get_device_volume_lock(device_id) or {}
        except Exception:
            states[device_id] = {}
    return {"ok": True, "states": states}


class OpenUrlRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)
    # 向后兼容：旧前端只传 url（单个）。新前端用 urls（多标签批量）。
    url: Optional[str] = None
    urls: List[str] = Field(default_factory=list)
    # normal=默认浏览器开标签；kiosk=Chrome/Edge 全屏锁定
    mode: Literal["normal", "kiosk"] = "normal"


class CloseBrowsersRequest(BaseModel):
    device_ids: List[str] = Field(..., min_length=1)


@router.post("/open-url")
async def sysctl_open_url(req: OpenUrlRequest, current_user: dict = Depends(require_password_changed)):
    await assert_device_scope(current_user, req.device_ids, [])
    # 归一化：合并 url + urls，去空、去重（保序），上限 20 个
    raw = ([req.url] if req.url else []) + list(req.urls or [])
    seen: set[str] = set()
    urls: List[str] = []
    for u in raw:
        u = (u or "").strip()
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
        if len(urls) >= 20:
            break
    if not urls:
        return {"ok": False, "error": "url is required", "results": {}}
    results = await batch_send_command_nowait_or_enqueue(
        device_ids=req.device_ids,
        module="sysctl",
        action="open_url",
        data={"urls": urls, "mode": req.mode},
        ttl_sec=600,
        log_message=f"sysctl:open_url(mode={req.mode},n={len(urls)})",
    )
    return {"ok": True, "results": results}


@router.post("/close-browsers")
async def sysctl_close_browsers(req: CloseBrowsersRequest, current_user: dict = Depends(require_password_changed)):
    """收回引导：结束学生端常见浏览器进程。"""
    await assert_device_scope(current_user, req.device_ids, [])
    results = await batch_send_command_nowait_or_enqueue(
        device_ids=req.device_ids,
        module="sysctl",
        action="close_browsers",
        data={},
        ttl_sec=300,
        log_message="sysctl:close_browsers",
    )
    return {"ok": True, "results": results}
