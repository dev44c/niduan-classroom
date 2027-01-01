"""广播键鼠 API — 将鼠标键盘事件同步广播到多台设备

核心思路:
- 对一台"参考设备"建立完整远程桌面会话 (WebRTC 视频流 + 输入)
- 对其余设备只启动 input-only 模式 (仅接收输入, 不启动屏幕捕获)
- 所有键鼠事件使用归一化坐标 (0.0~1.0), 各设备按自身分辨率还原
"""
import asyncio
import logging
import time
import uuid
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..authz import require_user_feature
from ..scoping import assert_device_scope, current_username, is_admin
from ..websocket import device_hub
from ..websocket.handlers import send_command_to_device

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/broadcast-input", tags=["广播键鼠"])

# ---------------------------------------------------------------------------
# 会话管理（内存）
# ---------------------------------------------------------------------------


class BroadcastSession:
    __slots__ = (
        "session_id", "reference_device_id", "device_ids",
        "created_at", "state",
        "rdp_session_id", "sdp_offer", "ice_candidates",
        "input_only_devices", "owner_username",
    )

    def __init__(self, session_id: str, reference_device_id: str, device_ids: List[str]):
        self.session_id = session_id
        self.reference_device_id = reference_device_id
        self.device_ids = device_ids  # 包含参考设备在内的所有目标设备
        self.created_at = time.time()
        self.state = "pending"  # pending -> active -> closed
        self.rdp_session_id: Optional[str] = None  # 参考设备的远程桌面 session_id
        self.sdp_offer: Optional[dict] = None
        self.ice_candidates: list = []
        self.owner_username: str = ""
        self.input_only_devices: List[str] = []  # 成功启动 input-only 的设备


_sessions: Dict[str, BroadcastSession] = {}


def _get_session(session_id: str) -> BroadcastSession:
    s = _sessions.get(session_id)
    if not s:
        raise HTTPException(404, f"Broadcast session {session_id} not found")
    return s


def _cleanup_session(session_id: str):
    s = _sessions.pop(session_id, None)
    if s:
        logger.info("Broadcast session %s cleaned up", session_id)


def _assert_session_owner(session: BroadcastSession, current_user: dict) -> None:
    if is_admin(current_user):
        return
    if session.owner_username != current_username(current_user):
        raise HTTPException(status_code=403, detail="broadcast input session out of scope")


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------


class CreateBroadcastRequest(BaseModel):
    device_ids: List[str]
    reference_device_id: str


class BroadcastSignalRequest(BaseModel):
    type: str  # "answer" | "candidate"
    sdp: Optional[str] = None
    candidate: Optional[dict] = None


class BroadcastInputRequest(BaseModel):
    session_id: str
    events: list  # [{type, x, y, normalized, ...}, ...]


@router.post("/session")
async def create_broadcast_session(
    req: CreateBroadcastRequest,
    current_user: dict = Depends(require_user_feature("screenbroadcast")),
):
    """创建广播键鼠会话"""
    if req.reference_device_id not in req.device_ids:
        req.device_ids.append(req.reference_device_id)
    await assert_device_scope(current_user, req.device_ids, [])

    # 检查参考设备在线
    ref_conn = device_hub.get_connection(req.reference_device_id)
    if not ref_conn:
        raise HTTPException(400, "参考设备不在线")

    session_id = uuid.uuid4().hex[:16]
    session = BroadcastSession(session_id, req.reference_device_id, req.device_ids)
    session.owner_username = current_username(current_user)
    _sessions[session_id] = session

    # 1) 对参考设备启动完整远程桌面 (WebRTC)
    rdp_session_id = uuid.uuid4().hex[:16]
    session.rdp_session_id = rdp_session_id

    try:
        result = await send_command_to_device(
            req.reference_device_id,
            "remotedesktop_webrtc",
            "start_session",
            {"session_id": rdp_session_id},
            timeout=15,
        )
    except Exception as exc:
        _cleanup_session(session_id)
        raise HTTPException(500, f"启动参考设备远程桌面失败: {exc}")

    if not result.get("ok"):
        _cleanup_session(session_id)
        raise HTTPException(500, result.get("error", "参考设备拒绝"))

    session.sdp_offer = result.get("sdp_offer")
    session.ice_candidates = result.get("ice_candidates", [])

    # 2) 对其余设备启动 input-only 模式 (并行)
    other_devices = [d for d in req.device_ids if d != req.reference_device_id]

    async def _start_input_only(device_id: str):
        conn = device_hub.get_connection(device_id)
        if not conn:
            return device_id, False, "离线"
        try:
            r = await send_command_to_device(
                device_id,
                "remotedesktop_webrtc",
                "start_input_only",
                {"session_id": session_id},
                timeout=5,
            )
            return device_id, r.get("ok", False), r.get("error", "")
        except Exception as exc:
            return device_id, False, str(exc)

    tasks = [_start_input_only(d) for d in other_devices]
    results = await asyncio.gather(*tasks) if tasks else []

    device_status = {}
    # 参考设备始终算成功
    session.input_only_devices = [req.reference_device_id]
    device_status[req.reference_device_id] = {"ok": True, "mode": "full"}

    for device_id, ok, error in results:
        if ok:
            session.input_only_devices.append(device_id)
            device_status[device_id] = {"ok": True, "mode": "input_only"}
        else:
            device_status[device_id] = {"ok": False, "error": error}

    session.state = "active"

    return {
        "ok": True,
        "session_id": session_id,
        "rdp_session_id": rdp_session_id,
        "sdp_offer": session.sdp_offer,
        "ice_candidates": session.ice_candidates,
        "devices": device_status,
        "active_count": len(session.input_only_devices),
        "total_count": len(req.device_ids),
    }


@router.post("/session/{session_id}/signal")
async def send_broadcast_signal(
    session_id: str,
    req: BroadcastSignalRequest,
    current_user: dict = Depends(require_user_feature("screenbroadcast")),
):
    """WebRTC 信令转发 (仅参考设备)"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    if session.state == "closed":
        raise HTTPException(400, "Session closed")

    result = await send_command_to_device(
        session.reference_device_id,
        "remotedesktop_webrtc",
        "webrtc_signal",
        {
            "session_id": session.rdp_session_id,
            "type": req.type,
            "sdp": req.sdp,
            "candidate": req.candidate,
        },
        timeout=10,
    )

    resp: dict = {"ok": True}
    if result.get("ice_candidates"):
        resp["ice_candidates"] = result["ice_candidates"]
    return resp


@router.post("/send")
async def broadcast_input_events(
    req: BroadcastInputRequest,
    current_user: dict = Depends(require_user_feature("screenbroadcast")),
):
    """广播键鼠事件到所有活跃设备"""
    session = _get_session(req.session_id)
    _assert_session_owner(session, current_user)
    if session.state != "active":
        raise HTTPException(400, "Session not active")

    if not req.events:
        return {"ok": True}

    # 并行 fire-and-forget 发送到所有设备
    async def _send_to_device(device_id: str):
        try:
            # 参考设备使用原始坐标 (通过 WebRTC 视频流获取), 其余使用归一化坐标
            await device_hub.send_to_device(device_id, {
                "type": "command",
                "module": "remotedesktop_webrtc",
                "action": "input_event",
                "data": {"events": req.events},
            })
        except Exception:
            pass

    tasks = [_send_to_device(d) for d in session.input_only_devices]
    await asyncio.gather(*tasks)

    return {"ok": True}


@router.delete("/session/{session_id}")
async def destroy_broadcast_session(
    session_id: str,
    current_user: dict = Depends(require_user_feature("screenbroadcast")),
):
    """销毁广播键鼠会话"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    session.state = "closed"

    # 1) 停止参考设备的远程桌面
    if session.rdp_session_id:
        try:
            await send_command_to_device(
                session.reference_device_id,
                "remotedesktop_webrtc",
                "stop_session",
                {"session_id": session.rdp_session_id},
                timeout=5,
            )
        except Exception:
            pass

    # 2) 停止所有 input-only 设备
    other_devices = [d for d in session.input_only_devices if d != session.reference_device_id]

    async def _stop_input_only(device_id: str):
        try:
            await send_command_to_device(
                device_id,
                "remotedesktop_webrtc",
                "stop_input_only",
                {"session_id": session_id},
                timeout=3,
            )
        except Exception:
            pass

    if other_devices:
        await asyncio.gather(*[_stop_input_only(d) for d in other_devices])

    _cleanup_session(session_id)
    return {"ok": True}


@router.get("/session/{session_id}/status")
async def get_broadcast_status(
    session_id: str,
    current_user: dict = Depends(require_user_feature("screenbroadcast")),
):
    """获取广播会话状态"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)

    device_status = {}
    for device_id in session.device_ids:
        conn = device_hub.get_connection(device_id)
        is_active = device_id in session.input_only_devices
        device_status[device_id] = {
            "online": conn is not None,
            "active": is_active,
            "mode": "full" if device_id == session.reference_device_id else "input_only",
        }

    return {
        "ok": True,
        "session_id": session_id,
        "state": session.state,
        "reference_device_id": session.reference_device_id,
        "devices": device_status,
        "active_count": len(session.input_only_devices),
        "total_count": len(session.device_ids),
    }


@router.get("/sessions")
async def list_broadcast_sessions(current_user: dict = Depends(require_user_feature("screenbroadcast"))):
    """列出活跃广播会话"""
    sessions = []
    for s in _sessions.values():
        if s.state == "closed":
            continue
        if not is_admin(current_user) and s.owner_username != current_username(current_user):
            continue
        sessions.append({
            "session_id": s.session_id,
            "reference_device_id": s.reference_device_id,
            "device_count": len(s.device_ids),
            "active_count": len(s.input_only_devices),
            "state": s.state,
            "created_at": s.created_at,
        })
    return {"ok": True, "sessions": sessions}
