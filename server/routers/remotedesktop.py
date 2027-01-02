"""远程桌面 API — 会话管理 + WebRTC 信令 + VNC WebSocket 代理"""
import asyncio
import logging
import time
import uuid
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from ..license_guard import require_feature
from pydantic import BaseModel

from ..authz import require_user_feature
from ..config import get_config
from ..scoping import assert_device_scope, current_username, is_admin
from ..websocket import device_hub
from ..websocket.handlers import send_command_to_device
from ..ws_tickets import consume_ws_ticket

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/remote-desktop", tags=["远程桌面"], dependencies=[Depends(require_feature("remotedesktop"))])

# ---------------------------------------------------------------------------
# 会话管理（内存）
# ---------------------------------------------------------------------------

class SessionInfo:
    __slots__ = (
        "session_id", "device_id", "method", "created_at", "state",
        "sdp_offer", "ice_candidates",
        "admin_vnc_ws", "client_vnc_ws",
        "enable_audio", "enable_clipboard",
        "control_mode", "owner_username",
    )

    def __init__(self, session_id: str, device_id: str, method: str):
        self.session_id = session_id
        self.device_id = device_id
        self.method = method  # "webrtc" | "vnc"
        self.created_at = time.time()
        self.state = "pending"  # pending -> active -> closed
        self.sdp_offer: Optional[dict] = None
        self.ice_candidates: list = []
        # VNC 代理用
        self.admin_vnc_ws: Optional[WebSocket] = None
        self.client_vnc_ws: Optional[WebSocket] = None
        self.enable_audio: bool = False
        self.enable_clipboard: bool = True
        self.control_mode: str = "shared"  # view_only | shared | teacher_only
        self.owner_username: str = ""


_sessions: Dict[str, SessionInfo] = {}
_device_session: Dict[str, str] = {}  # device_id -> session_id (一个设备只允许一个活跃会话)


def _get_session(session_id: str) -> SessionInfo:
    s = _sessions.get(session_id)
    if not s:
        raise HTTPException(404, f"Session {session_id} not found")
    return s


def _cleanup_session(session_id: str):
    s = _sessions.pop(session_id, None)
    if s:
        _device_session.pop(s.device_id, None)
        logger.info("Session %s cleaned up (device=%s)", session_id, s.device_id)


def _assert_session_owner(session: SessionInfo, current_user: dict) -> None:
    if is_admin(current_user):
        return
    if session.owner_username != current_username(current_user):
        raise HTTPException(status_code=403, detail="remote desktop session out of scope")


def _remotedesktop_allowed() -> bool:
    try:
        from .. import license_guard
        return bool(license_guard.has_feature("remotedesktop"))
    except Exception as exc:
        logger.warning("remote desktop license check failed: %s", exc)
        return False


async def _close_ws_safely(
    ws: Optional[WebSocket],
    code: int = 4003,
    reason: str = "Remote desktop license unavailable",
) -> None:
    if ws is None:
        return
    try:
        await ws.close(code=code, reason=reason)
    except Exception:
        pass


async def _close_session_due_to_remotedesktop_license(session: SessionInfo) -> None:
    session.state = "closed"
    try:
        await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "stop_session",
            {"session_id": session.session_id},
            timeout=5,
        )
    except Exception:
        pass
    await _close_ws_safely(session.admin_vnc_ws)
    await _close_ws_safely(session.client_vnc_ws)
    _cleanup_session(session.session_id)


async def _close_existing_vnc_session_due_to_license(session_id: str) -> None:
    session = _sessions.get(session_id)
    if not session or session.state == "closed" or session.method != "vnc":
        return
    await _close_session_due_to_remotedesktop_license(session)


async def _wait_until_remotedesktop_unlicensed(session_id: str, interval: float = 1.0) -> None:
    while True:
        session = _sessions.get(session_id)
        if not session or session.state == "closed":
            return
        if not _remotedesktop_allowed():
            return
        await asyncio.sleep(interval)


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------

class CreateSessionRequest(BaseModel):
    device_id: str
    method: Literal["webrtc", "vnc"] = "webrtc"
    enable_audio: bool = False
    enable_clipboard: bool = True
    control_mode: Literal["view_only", "shared", "teacher_only"] = "shared"
    # 可选的初始画质/显示器(缺省由客户端默认决定)
    fps: Optional[int] = None
    quality: Optional[int] = None          # VNC JPEG 质量
    max_width: Optional[int] = None         # WebRTC 目标分辨率
    max_height: Optional[int] = None
    monitor_index: Optional[int] = None


def _normalize_ice_servers(raw: list) -> list:
    """规范化 STUN/TURN 列表：去除首尾空白并省略空的 username/credential，避免 stun 项携带空凭据字段。"""
    out = []
    for item in raw or []:
        if isinstance(item, str):
            u = item.strip()
            if u:
                out.append({"urls": u})
            continue
        if not isinstance(item, dict):
            continue
        raw_urls = item.get("urls")
        if isinstance(raw_urls, str):
            urls = raw_urls.strip()
            if not urls:
                continue
        elif isinstance(raw_urls, list):
            urls = [str(u).strip() for u in raw_urls if str(u).strip()]
            if not urls:
                continue
        else:
            continue
        entry: dict = {"urls": urls}
        username = str(item.get("username") or "").strip()
        credential = str(item.get("credential") or "").strip()
        if username:
            entry["username"] = username
        if credential:
            entry["credential"] = credential
        out.append(entry)
    return out


class SignalRequest(BaseModel):
    type: str  # "answer" | "candidate" | "poll"
    sdp: Optional[str] = None
    candidate: Optional[dict] = None
    candidates: Optional[list] = None


class SetParamsRequest(BaseModel):
    fps: Optional[int] = None
    quality: Optional[int] = None
    max_width: Optional[int] = None
    max_height: Optional[int] = None
    monitor_index: Optional[int] = None
    enable_audio: Optional[bool] = None


class ControlModeRequest(BaseModel):
    mode: Literal["view_only", "shared", "teacher_only"]


@router.post("/session")
async def create_session(
    req: CreateSessionRequest,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """创建远程桌面会话"""
    # 检查设备在线
    await assert_device_scope(current_user, [req.device_id], [])
    conn = device_hub.get_connection(req.device_id)
    if not conn:
        raise HTTPException(400, "设备不在线")

    # 同一设备只允许一个会话
    if req.device_id in _device_session:
        old_id = _device_session[req.device_id]
        old_s = _sessions.get(old_id)
        if old_s and old_s.state != "closed":
            _assert_session_owner(old_s, current_user)
            # 同为 WebRTC 时由客户端 start_session 原子接管并异步销毁旧 Peer，免去阻塞停流往返
            if not (old_s.method == "webrtc" and req.method == "webrtc"):
                try:
                    await send_command_to_device(
                        req.device_id,
                        f"remotedesktop_{old_s.method}",
                        "stop_session",
                        {"session_id": old_id},
                        timeout=5,
                    )
                except Exception:
                    pass
            _cleanup_session(old_id)

    session_id = uuid.uuid4().hex[:16]
    session = SessionInfo(session_id, req.device_id, req.method)
    session.enable_audio = req.enable_audio
    session.enable_clipboard = req.enable_clipboard
    session.control_mode = req.control_mode
    session.owner_username = current_username(current_user)
    _sessions[session_id] = session
    _device_session[req.device_id] = session_id

    module_name = f"remotedesktop_{req.method}"

    start_data = {
        "session_id": session_id,
        "enable_audio": req.enable_audio,
        "enable_clipboard": req.enable_clipboard,
        "control_mode": req.control_mode,
    }
    # 透传可选初始画质/显示器
    for k in ("fps", "quality", "max_width", "max_height", "monitor_index"):
        v = getattr(req, k, None)
        if v is not None:
            start_data[k] = v

    ice_servers: list = []
    if req.method == "webrtc":
        rd = getattr(get_config(), "remote_desktop", None)
        ice_servers = _normalize_ice_servers(list(getattr(rd, "ice_servers", []) or []) if rd else [])
        if ice_servers:
            start_data["ice_servers"] = ice_servers

    try:
        result = await send_command_to_device(
            req.device_id,
            module_name,
            "start_session",
            start_data,
            timeout=15,
        )
    except Exception as exc:
        _cleanup_session(session_id)
        raise HTTPException(500, f"启动远程桌面失败: {exc}")

    if not result.get("ok"):
        _cleanup_session(session_id)
        raise HTTPException(500, result.get("error", "客户端拒绝"))

    session.state = "active"

    resp: dict = {
        "ok": True,
        "session_id": session_id,
        "method": req.method,
    }

    # WebRTC: 返回 SDP offer
    if req.method == "webrtc":
        session.sdp_offer = result.get("sdp_offer")
        session.ice_candidates = result.get("ice_candidates", [])
        resp["sdp_offer"] = session.sdp_offer
        resp["ice_candidates"] = session.ice_candidates
        if "gathering_done" in result:
            resp["gathering_done"] = bool(result["gathering_done"])
        logger.info(
            "WebRTC session %s created (device=%s, ice_servers=%d, candidates=%d, gathering_done=%s)",
            session_id,
            req.device_id,
            len(ice_servers),
            len(session.ice_candidates),
            result.get("gathering_done"),
        )

    return resp


@router.post("/session/{session_id}/signal")
async def send_signal(
    session_id: str,
    req: SignalRequest,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """WebRTC 信令转发（Web → Client）；高频 ICE/Answer 直接走 WS RPC，避免每条写同步日志库。"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    if session.method != "webrtc":
        raise HTTPException(400, "Not a WebRTC session")

    signal_data = {
        "session_id": session_id,
        "type": req.type,
        "sdp": req.sdp,
        "candidate": req.candidate,
    }
    if req.candidates:
        signal_data["candidates"] = req.candidates

    result = await device_hub.request_device(
        session.device_id,
        {
            "type": "command",
            "module": "remotedesktop_webrtc",
            "action": "webrtc_signal",
            "data": signal_data,
            "request_id": str(uuid.uuid4()),
        },
        timeout=10,
    )
    if result is None:
        return {"ok": False, "error": "请求超时或设备离线"}

    resp: dict = {"ok": bool(result.get("ok", True))}
    if result.get("ice_candidates"):
        resp["ice_candidates"] = result["ice_candidates"]
    if "gathering_done" in result:
        resp["gathering_done"] = bool(result["gathering_done"])
    return resp


@router.delete("/session/{session_id}")
async def destroy_session(
    session_id: str,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """销毁远程桌面会话"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    session.state = "closed"

    try:
        await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "stop_session",
            {"session_id": session_id},
            timeout=5,
        )
    except Exception:
        pass

    # 关闭 VNC WebSocket
    for ws in (session.admin_vnc_ws, session.client_vnc_ws):
        if ws:
            try:
                await ws.close()
            except Exception:
                pass

    _cleanup_session(session_id)
    return {"ok": True}


@router.get("/sessions")
async def list_sessions(current_user: dict = Depends(require_user_feature("remotedesktop"))):
    """列出活跃会话"""
    sessions = []
    for s in _sessions.values():
        if s.state == "closed":
            continue
        if not is_admin(current_user) and s.owner_username != current_username(current_user):
            continue
        sessions.append({
            "session_id": s.session_id,
            "device_id": s.device_id,
            "method": s.method,
            "state": s.state,
            "created_at": s.created_at,
        })
    return {"ok": True, "sessions": sessions}


# ---------------------------------------------------------------------------
# WebRTC: 输入事件转发 (Web → Server → Client)
# ---------------------------------------------------------------------------

class InputEventRequest(BaseModel):
    session_id: str
    events: list  # [{type: "mousemove", x, y}, {type: "mousedown", button}, ...]


@router.post("/input")
async def send_input_events(
    req: InputEventRequest,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """转发鼠标键盘事件到客户端"""
    session = _get_session(req.session_id)
    _assert_session_owner(session, current_user)
    if session.state != "active":
        raise HTTPException(400, "Session not active")

    # 不等待响应, fire-and-forget 以降低延迟
    try:
        await device_hub.send_to_device(session.device_id, {
            "type": "command",
            "module": f"remotedesktop_{session.method}",
            "action": "input_event",
            "data": {"events": req.events},
        })
    except Exception:
        pass

    return {"ok": True}


# ---------------------------------------------------------------------------
# 画质热改 / 显示器枚举 / ICE 服务器
# ---------------------------------------------------------------------------


@router.post("/session/{session_id}/params")
async def set_session_params(
    session_id: str,
    req: SetParamsRequest,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """运行时热改画质/帧率/分辨率/显示器(参照 screenbroadcast 的 set_params 范式)。"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    if session.state != "active":
        raise HTTPException(400, "Session not active")

    data: dict = {}
    if req.fps is not None:
        data["fps"] = max(1, min(60, int(req.fps)))
    if req.quality is not None:
        data["quality"] = max(10, min(95, int(req.quality)))
    if req.max_width is not None:
        data["max_width"] = max(160, min(3840, int(req.max_width)))
    if req.max_height is not None:
        data["max_height"] = max(120, min(2160, int(req.max_height)))
    if req.monitor_index is not None:
        data["monitor_index"] = max(0, int(req.monitor_index))
    if req.enable_audio is not None and session.method == "webrtc":
        data["enable_audio"] = bool(req.enable_audio)

    if not data:
        return {"ok": True}

    data["session_id"] = session_id

    try:
        result = await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "set_params",
            data,
            timeout=5,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if result.get("ok") and not result.get("ignored") and "enable_audio" in data:
        want_audio = bool(data["enable_audio"])
        if want_audio and result.get("audio_available", True) is False:
            session.enable_audio = False
        else:
            session.enable_audio = want_audio
    return {"ok": bool(result.get("ok")), **{k: v for k, v in result.items() if k != "ok"}}


@router.post("/session/{session_id}/control-mode")
async def set_control_mode(
    session_id: str,
    req: ControlModeRequest,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """切换控制模式：view_only / shared / teacher_only。

    teacher_only 会让客户端封住学生本地键鼠(老师仍可操作)；模式只存活于会话期，
    会话结束 + 客户端看门狗自动解封，不入同步队列。
    """
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    if session.state != "active":
        raise HTTPException(400, "Session not active")
    try:
        result = await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "set_control_mode",
            {"session_id": session_id, "mode": req.mode},
            timeout=5,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    session.control_mode = req.mode
    return {"ok": bool(result.get("ok", True)), "control_mode": req.mode}


@router.post("/session/{session_id}/list-monitors")
async def list_session_monitors(
    session_id: str,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """枚举目标设备的显示器列表。"""
    session = _get_session(session_id)
    _assert_session_owner(session, current_user)
    try:
        result = await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "list_monitors",
            {},
            timeout=6,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "monitors": []}
    return {"ok": bool(result.get("ok")), "monitors": result.get("monitors", [])}


@router.get("/ice-servers")
async def get_ice_servers(current_user: dict = Depends(require_user_feature("remotedesktop"))):
    """返回服务端配置的 ICE 服务器(STUN/TURN)。"""
    from ..config import get_config
    cfg = get_config()
    rd = getattr(cfg, "remote_desktop", None)
    servers = _normalize_ice_servers(list(getattr(rd, "ice_servers", []) or []) if rd else [])
    return {"ok": True, "ice_servers": servers}


# ---------------------------------------------------------------------------
# 剪贴板同步 (Client → Web，按需拉取)
# ---------------------------------------------------------------------------


@router.get("/session/{session_id}/clipboard")
async def get_remote_clipboard(
    session_id: str,
    current_user: dict = Depends(require_user_feature("remotedesktop")),
):
    """从客户端拉取当前剪贴板内容（web 轮询用）。

    连接不稳定/会话尚未就绪时返回空文本而不是 4xx，避免前端控制台刷错误。
    """
    session = _sessions.get(session_id)
    if not session or session.state != "active" or not session.enable_clipboard:
        return {"ok": True, "text": ""}
    _assert_session_owner(session, current_user)

    try:
        result = await send_command_to_device(
            session.device_id,
            f"remotedesktop_{session.method}",
            "get_clipboard",
            {"session_id": session_id},
            timeout=3,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": bool(result.get("ok")), "text": result.get("text", "")}


# ---------------------------------------------------------------------------
# VNC WebSocket 代理
# ---------------------------------------------------------------------------

async def _vnc_bridge(ws_a: WebSocket, ws_b: WebSocket, label: str = ""):
    """双向桥接 — RFB 全部走 binary 帧"""
    try:
        while True:
            data = await ws_a.receive_bytes()
            await ws_b.send_bytes(data)
    except WebSocketDisconnect:
        logger.debug("VNC bridge %s: peer disconnected", label)
    except Exception as exc:
        logger.debug("VNC bridge %s ended: %s", label, exc)


async def websocket_vnc_admin(websocket: WebSocket, session_id: str, ticket: str = Query(...)):
    """noVNC 从这里连接 (Admin 侧)"""
    closed = False
    try:
        current_user = consume_ws_ticket(ticket, "vnc_ws")
        if current_user is None:
            await websocket.close(code=4001, reason="Invalid token")
            closed = True
            return

        if not _remotedesktop_allowed():
            await _close_existing_vnc_session_due_to_license(session_id)
            await websocket.close(code=4003, reason="Remote desktop license unavailable")
            closed = True
            return

        session = _sessions.get(session_id)
        if not session or session.state == "closed" or session.method != "vnc":
            await websocket.close(code=4004, reason="Invalid session")
            closed = True
            return
        _assert_session_owner(session, current_user)

        # noVNC 请求 'binary' 子协议, 必须匹配接受
        await websocket.accept(subprotocol="binary")
        session.admin_vnc_ws = websocket
        logger.info("VNC admin connected for session %s", session_id)

        # 等待客户端侧连接（最多 15 秒）
        for _ in range(150):
            if not _remotedesktop_allowed():
                await _close_existing_vnc_session_due_to_license(session_id)
                closed = True
                return
            if session.client_vnc_ws is not None:
                break
            await asyncio.sleep(0.1)
        else:
            logger.warning("VNC client tunnel timeout for session %s", session_id)
            await websocket.close(code=4005, reason="Client VNC tunnel timeout")
            closed = True
            return

        logger.info("VNC bridge starting for session %s", session_id)

        # 开始双向桥接
        task_a2c = asyncio.create_task(_vnc_bridge(websocket, session.client_vnc_ws, "admin→client"))
        task_c2a = asyncio.create_task(_vnc_bridge(session.client_vnc_ws, websocket, "client→admin"))

        license_task = asyncio.create_task(_wait_until_remotedesktop_unlicensed(session_id))

        try:
            done, pending = await asyncio.wait(
                [task_a2c, task_c2a, license_task], return_when=asyncio.FIRST_COMPLETED
            )
            if license_task in done and not _remotedesktop_allowed():
                await _close_session_due_to_remotedesktop_license(session)
                closed = True
            for t in pending:
                t.cancel()
        except Exception:
            pass

    except Exception as exc:
        logger.exception("VNC admin handler error for session %s: %s", session_id, exc)
    finally:
        if _sessions.get(session_id):
            _sessions[session_id].admin_vnc_ws = None
        logger.info("VNC admin disconnected for session %s", session_id)
        if not closed:
            try:
                await websocket.close()
            except Exception:
                pass


async def websocket_vnc_client(websocket: WebSocket, session_id: str, secret: str = Query(...)):
    """客户端 VNC 隧道从这里连接"""
    closed = False
    try:
        config = get_config()
        if secret != config.server.secret_key:
            await websocket.close(code=4001, reason="Invalid secret")
            closed = True
            return

        if not _remotedesktop_allowed():
            await _close_existing_vnc_session_due_to_license(session_id)
            await websocket.close(code=4003, reason="Remote desktop license unavailable")
            closed = True
            return

        session = _sessions.get(session_id)
        if not session or session.state == "closed" or session.method != "vnc":
            await websocket.close(code=4004, reason="Invalid session")
            closed = True
            return

        await websocket.accept()
        session.client_vnc_ws = websocket
        logger.info("VNC client tunnel connected for session %s", session_id)

        # 保持连接存活 — 实际数据读写由 admin 端的桥接任务处理
        try:
            while session.state != "closed":
                if not _remotedesktop_allowed():
                    await _close_session_due_to_remotedesktop_license(session)
                    closed = True
                    return
                await asyncio.sleep(1)
        except Exception:
            pass

    except (WebSocketDisconnect, Exception) as exc:
        logger.debug("VNC client tunnel handler ended: %s", exc)
    finally:
        if _sessions.get(session_id):
            _sessions[session_id].client_vnc_ws = None
        logger.info("VNC client tunnel disconnected for session %s", session_id)
        if not closed:
            try:
                await websocket.close()
            except Exception:
                pass


def mount_vnc_websockets(app):
    """将 VNC WebSocket 端点挂载到 FastAPI app"""
    app.websocket("/ws/vnc/{session_id}")(websocket_vnc_admin)
    app.websocket("/ws/vnc-tunnel/{session_id}")(websocket_vnc_client)
