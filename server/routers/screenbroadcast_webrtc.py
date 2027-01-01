"""
屏幕广播 WebRTC SFU（实验性 / experimental）
============================================

目标
----
对标 Screego / rustdesk 的"一对多 SFU"模式：
  教师浏览器 ──WebRTC──► 服务端(aiortc) ──WebRTC fan-out──► 各学生客户端
                                  └─ 浏览器内编码 (H.264/VP8)，零 Python 编解码
                                  └─ 内置 RTCP / NACK / FEC，丢包/抖动天然处理
                                  └─ 拥塞控制由 WebRTC 协议栈负责，不需要自己写自适应

这是 Stage 1-5 (JPEG 路径) 的**长期替代方案**。两者并存：
  - JPEG 路径：稳定、零部署、低 FPS 教学场景够用
  - WebRTC 路径：高 FPS / 高分辨率 / 大班级 时启用

当前实现状态
------------
✅ 服务端：教师 publish SDP 协商 + 接收 video track
✅ 服务端：学生 subscribe SDP 协商 + 出向 video track 复用 (SFU fan-out 雏形)
✅ 信令路由：/api/screenbroadcast/webrtc/{publish,subscribe,stop}
⚠️  学生客户端解码 + tkinter 渲染：见 client/modules/screenbroadcast_webrtc.py 的 TODO
⚠️  ICE/TURN：默认仅 host candidates，跨网段需要部署 coturn
⚠️  Track 关闭/重协商/掉线重连：仅基础处理，需要打磨
⚠️  License 校验：复用 screenbroadcast feature key

仅借鉴公开设计文档（aiortc examples / Screego architecture），未复制代码。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException

from ..auth import require_password_changed
from ..db.crud import list_devices_for_teacher, get_device
from ..license_guard import require_feature
from ..scoping import is_admin
from ..websocket import device_hub

router = APIRouter(
    prefix="/api/screenbroadcast/webrtc",
    tags=["screenbroadcast-webrtc"],
    dependencies=[Depends(require_feature("screenbroadcast"))],
)
_logger = logging.getLogger(__name__)


# ── 延迟导入 aiortc：失败不应阻止其他路由加载 ──
_AIORTC_OK = False
try:
    from aiortc import (
        RTCPeerConnection, RTCSessionDescription, RTCRtpSender,
        MediaStreamTrack,
    )
    from aiortc.contrib.media import MediaRelay
    _AIORTC_OK = True
except Exception as _exc:  # pragma: no cover
    _logger.warning("aiortc unavailable, webrtc broadcast disabled: %s", _exc)


# ── SFU 会话状态 ──────────────────────────────────────────────


@dataclass
class _WebRtcSession:
    session_id: str = ""
    publisher_pc: Optional["RTCPeerConnection"] = None
    publisher_track: Optional["MediaStreamTrack"] = None
    publisher_tracks: List["MediaStreamTrack"] = field(default_factory=list)
    relay: Optional["MediaRelay"] = None
    # subscriber_id → pc
    subscribers: Dict[str, "RTCPeerConnection"] = field(default_factory=dict)
    # 学生投屏元数据
    source_device_id: str = ""
    publisher_kind: str = "teacher"   # "teacher" | "student"
    notify_source: bool = True
    lock_input: bool = False
    # offer 到达时 publisher tracks 尚未就绪的订阅者队列；每项为 (subscriber_id, sdp, typ)
    pending_subscribers: List[Tuple[str, str, str]] = field(default_factory=list)
    # 防止 on("track") 对 video+audio 两条轨各自调度一次 drain
    _drain_scheduled: bool = False


_session: Optional[_WebRtcSession] = None
_present_config: Optional[dict] = None
_lock = asyncio.Lock()

_PRESENT_DEFAULT_FPS = 12
_PRESENT_DEFAULT_MAX_WIDTH = 1280
_PRESENT_DEFAULT_MAX_HEIGHT = 720
_PRESENT_DEFAULT_HW_ENCODE = "auto"


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except Exception:
        n = int(default)
    return max(lo, min(hi, n))


def _bool_opt(body: dict, key: str, default: bool) -> bool:
    if key not in body:
        return default
    v = body.get(key)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(v)


def _student_present_publish_profile(body: dict) -> dict:
    hw = str(body.get("hw_encode", _PRESENT_DEFAULT_HW_ENCODE) or "").strip().lower()
    if hw not in ("auto", "off", "h264_nvenc", "h264_qsv", "h264_amf"):
        hw = _PRESENT_DEFAULT_HW_ENCODE
    return {
        "fps": _clamp_int(body.get("fps", _PRESENT_DEFAULT_FPS), _PRESENT_DEFAULT_FPS, 1, 60),
        "max_width": _clamp_int(body.get("max_width", _PRESENT_DEFAULT_MAX_WIDTH), _PRESENT_DEFAULT_MAX_WIDTH, 320, 1920),
        "max_height": _clamp_int(body.get("max_height", _PRESENT_DEFAULT_MAX_HEIGHT), _PRESENT_DEFAULT_MAX_HEIGHT, 180, 1080),
        "hw_encode": hw,
        "audio_enabled": _bool_opt(body, "audio_enabled", False),
        "exact_skip": _bool_opt(body, "exact_skip", True),
    }


def _ensure_aiortc():
    if not _AIORTC_OK:
        raise RuntimeError("aiortc not available; install aiortc>=1.8.0")


# ── 目标集合 ──


def _build_targets(source_device_id: str, raw_ids: list) -> list:
    """返回接收端设备列表，始终排除 source。raw_ids 为空则取所有在线设备。"""
    if raw_ids:
        return [d for d in raw_ids if d != source_device_id]
    online = device_hub.get_online_devices()
    return [d for d in online if d != source_device_id]


async def _send_device_command(device_ids: list, message: dict) -> None:
    """向一批设备发送 WS 命令（薄封装，便于测试 mock）。"""
    if device_ids:
        await device_hub.send_to_devices(device_ids, message)


# ── Scoping 占位 ──


def _assert_present_scope(user: dict, source_device_id: str, target_ids: list) -> None:
    """非 admin 时，source 与所有 target 必须属于老师的可见设备集，否则 403。"""
    if is_admin(user):
        return
    user_id = user.get("user_id")
    if user_id is None:
        raise HTTPException(status_code=403, detail="teacher identity required")
    allowed = set(list_devices_for_teacher(int(user_id)))
    if source_device_id not in allowed:
        raise HTTPException(status_code=403, detail="source device not in your classes")
    for t in target_ids:
        if t not in allowed:
            raise HTTPException(status_code=403, detail="target device not in your classes")


def _resolve_source_label(body_label: str, source: str) -> str:
    """优先用前端传入的展示名(计算机名/学生姓名);为空则退化为设备名→device_id。"""
    lbl = str(body_label or "").strip()
    if lbl:
        return lbl
    try:
        dev = get_device(source)
        name = str(getattr(dev, "name", "") or "").strip() if dev else ""
        if name:
            return name
    except Exception as exc:
        _logger.debug("source_label device lookup failed: %s", exc)
    return source


# ── ICE 服务器 ──


def _ice_servers_for_clients() -> list:
    """把服务端配置的 STUN/TURN 下发给学生投屏两端（发布端 + 接收端）。

    未配置时返回空列表（仅 host candidate，同网段可用）。跨网段 / 过 NAT 部署
    需在 server_config.yaml 的 `remote_desktop.ice_servers` 填 coturn —— 与远程桌面
    的 GET /api/remotedesktop/ice-servers 读同一份配置，避免两处各配一遍。
    """
    try:
        from ..config import get_config
        cfg = get_config()
        rd = getattr(cfg, "remote_desktop", None)
        return list(getattr(rd, "ice_servers", []) or []) if rd else []
    except Exception as exc:
        _logger.warning("读取 remote_desktop.ice_servers 失败，回退空列表: %s", exc)
        return []


# ── 广播互斥 ──


async def _stop_any_active_broadcast() -> None:
    """启动学生投屏前，停掉教师 JPEG 广播 + 任何旧的 WebRTC 会话，避免覆盖层叠加。"""
    global _present_config
    try:
        from . import screenbroadcast as _jpeg
        await _jpeg._stop_broadcast_internal()  # 幂等；无活动会话直接返回
    except Exception as exc:
        _logger.warning("stop jpeg broadcast before student-present failed: %s", exc)
    async with _lock:
        await _close_session_locked()
    _present_config = None


# ── 学生投屏端点 ──


@router.post("/student-present/start")
async def student_present_start(body: dict, _user=Depends(require_password_changed)):
    """老师指定一台学生设备投屏给全班。"""
    global _present_config
    _ensure_aiortc()
    source = str(body.get("source_device_id", "") or "").strip()
    if not source:
        return {"ok": False, "error": "missing source_device_id"}
    notify_source = bool(body.get("notify_source", True))
    lock_input = bool(body.get("lock_input", False))
    raw_ids = body.get("target_device_ids") or []

    # 作用域（Task A3 注入真实校验；此处先调用占位 hook）
    _assert_present_scope(_user, source, raw_ids)

    await _stop_any_active_broadcast()

    import uuid
    session_id = str(uuid.uuid4())[:8]
    targets = _build_targets(source, raw_ids)
    _present_config = {
        "session_id": session_id,
        "source_device_id": source,
        "notify_source": notify_source,
        "lock_input": lock_input,
        "targets": list(targets),
    }

    source_label = _resolve_source_label(body.get("source_label", ""), source)
    ice_servers = _ice_servers_for_clients()
    publish_profile = _student_present_publish_profile(body)
    await _send_device_command([source], {
        "type": "command", "module": "screenbroadcast_publish", "action": "publish",
        "data": {"session_id": session_id, "ice_servers": ice_servers,
                 "notify_source": notify_source, **publish_profile},
    })
    await _send_device_command(targets, {
        "type": "command", "module": "screenbroadcast_webrtc", "action": "start",
        "data": {"session_id": session_id, "ice_servers": ice_servers,
                 "lock_input": lock_input, "source_kind": "student", "mode": "fullscreen",
                 "source_label": source_label},
    })
    _logger.info("student-present start: session=%s source=%s targets=%d",
                 session_id, source, len(targets))
    return {"ok": True, "session_id": session_id,
            "source_device_id": source, "target_count": len(targets)}


@router.post("/student-present/stop")
async def student_present_stop(_user=Depends(require_password_changed)):
    """停止学生投屏。"""
    global _present_config
    cfg = _present_config
    if cfg:
        stop_msg = {"type": "command", "action": "stop",
                    "data": {"session_id": cfg["session_id"]}}
        await _send_device_command(
            [cfg["source_device_id"]], {**stop_msg, "module": "screenbroadcast_publish"})
        await _send_device_command(
            list(cfg["targets"]), {**stop_msg, "module": "screenbroadcast_webrtc"})
    async with _lock:
        await _close_session_locked()
    _present_config = None
    _logger.info("student-present stop")
    return {"ok": True}


@router.post("/student-present/display")
async def student_present_display(body: dict, _user=Depends(require_password_changed)):
    """投屏进行中,切换接收端全屏/窗口显示。"""
    cfg = _present_config
    if not cfg:
        return {"ok": False, "error": "no active student-present"}
    mode = str(body.get("mode", "") or "").strip()
    if mode not in ("fullscreen", "windowed"):
        return {"ok": False, "error": "invalid mode"}
    _assert_present_scope(_user, cfg["source_device_id"], cfg["targets"])
    await _send_device_command(list(cfg["targets"]), {
        "type": "command", "module": "screenbroadcast_webrtc", "action": "display_control",
        "data": {
            "session_id": cfg["session_id"],
            "action": "set_mode", "value": mode,
        },
    })
    _logger.info("student-present display: mode=%s targets=%d", mode, len(cfg["targets"]))
    return {"ok": True, "mode": mode}


# ── WS 信令核心协程 ─────────────────────────────────────────────


async def _send_webrtc_answer(device_id: str, session_id: str, answer: dict, module: str) -> None:
    """通过 WS 向设备推送 WebRTC answer。成功 INFO，失败 DEBUG（不抛异常）。"""
    try:
        sent = await device_hub.send_to_device(device_id, {
            "type": "command",
            "module": module,
            "action": "webrtc_answer",
            "data": {
                "session_id": session_id,
                "sdp": answer["sdp"],
                "type": answer["type"],
            },
        })
        if sent:
            _logger.info("webrtc_answer sent: device=%s session=%s module=%s",
                         device_id, session_id, module)
        else:
            _logger.debug("webrtc_answer not sent (device offline?): device=%s", device_id)
    except Exception as exc:
        _logger.debug("webrtc_answer send failed device=%s: %s", device_id, exc)


async def process_publish_offer(sdp: str, typ: str) -> dict:
    """
    publisher SDP offer → answer（核心协程；HTTP 端点和 WS 事件均调用此函数）。
    返回 {"ok": True, "session_id", "sdp", "type"} 或 {"ok": False, "error": ...}。
    """
    global _session
    if not _AIORTC_OK:
        return {"ok": False, "error": "aiortc not available"}
    async with _lock:
        # 保留 shell 会话中已排队的早到订阅者，避免替换 shell 时丢失
        old_pending = list(_session.pending_subscribers) if _session is not None else []
        if _session is not None:
            await _close_session_locked()

        import uuid
        # Orchestrated student-present path: adopt the orchestration session_id so
        # publisher AND subscriber answers carry the same id the clients were told.
        # Teacher-browser HTTP /publish has no _present_config → falls back to a fresh
        # uuid (browser JS has no session guard, so any id is fine).
        session_id = (_present_config or {}).get("session_id") or str(uuid.uuid4())[:8]
        sess = _WebRtcSession(session_id=session_id)
        sess.relay = MediaRelay()
        pc = RTCPeerConnection()
        sess.publisher_pc = pc

        @pc.on("track")
        def _on_track(track: "MediaStreamTrack"):
            _logger.info("webrtc publisher track: kind=%s", track.kind)
            sess.publisher_tracks.append(track)
            if track.kind == "video" and sess.publisher_track is None:
                sess.publisher_track = track  # 兼容旧 status 字段

            @track.on("ended")
            async def _on_end():
                _logger.info("webrtc publisher track ended: kind=%s", track.kind)

            # ⚠ 不在 on_track 内直接调用 _drain_pending_subscribers（持锁会死锁）。
            # 调度为独立 task，在 process_publish_offer 释放 _lock 后才运行。
            # video+audio 两条轨各触发一次 on_track；用 _drain_scheduled 去重，只调度一次。
            if not sess._drain_scheduled:
                sess._drain_scheduled = True
                asyncio.ensure_future(_drain_pending_subscribers())

        @pc.on("connectionstatechange")
        async def _on_state():
            _logger.info("publisher pc state: %s", pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                async with _lock:
                    if _session is not None and _session.publisher_pc is pc:
                        await _close_session_locked()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=typ))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)

        _session = sess
        # 恢复 shell 会话中已排队的订阅者（I1 修复：publisher 替换 shell 时不丢 pending 队列）
        sess.pending_subscribers = old_pending
        if _present_config:
            sess.source_device_id = _present_config.get("source_device_id", "")
            sess.publisher_kind = "student"
            sess.notify_source = _present_config.get("notify_source", True)
            sess.lock_input = _present_config.get("lock_input", False)

        return {
            "ok": True,
            "session_id": session_id,
            "sdp": pc.localDescription.sdp,
            "type": pc.localDescription.type,
        }


async def process_subscribe_offer(sdp: str, typ: str, subscriber_id: str) -> dict:
    """
    subscriber SDP offer → answer 或 pending（核心协程；HTTP 端点和 WS 事件均调用此函数）。

    无 publisher tracks 时：
      · _session 已存在 → 入队 pending_subscribers，返回 {"ok": True, "pending": True}
      · _session 为 None 但 _present_config 已设 → 建立 session shell + 入队，同上
      · 否则 → {"ok": False, "error": "no active publisher"}

    有 publisher tracks 时：创建订阅者 PC，扇出轨，返回 answer。
    """
    global _session
    async with _lock:
        if _session is None or not _session.publisher_tracks or _session.relay is None:
            if _session is not None:
                # 已有 session 但 tracks 尚未到达 → 入队
                _session.pending_subscribers.append((subscriber_id, sdp, typ))
                _logger.info("subscribe offer queued (no tracks yet): sub=%s", subscriber_id)
                return {"ok": True, "pending": True}
            if _present_config is not None:
                # present 已配置但 session 尚未建立 → 建 shell + 入队
                import uuid as _uuid
                sid = _present_config.get("session_id", str(_uuid.uuid4())[:8])
                shell = _WebRtcSession(session_id=sid)
                shell.source_device_id = _present_config.get("source_device_id", "")
                shell.publisher_kind = "student"
                shell.notify_source = _present_config.get("notify_source", True)
                shell.lock_input = _present_config.get("lock_input", False)
                shell.pending_subscribers.append((subscriber_id, sdp, typ))
                _session = shell
                _logger.info("session shell created for pending sub: sub=%s", subscriber_id)
                return {"ok": True, "pending": True}
            return {"ok": False, "error": "no active publisher"}

        sess = _session
        old_pc = sess.subscribers.pop(subscriber_id, None)
        if old_pc is not None:
            try:
                await old_pc.close()
            except Exception as exc:
                _logger.debug("close old subscriber pc sub=%s: %s", subscriber_id, exc)

        pc = RTCPeerConnection()

        @pc.on("connectionstatechange")
        async def _on_state():
            if pc.connectionState in ("failed", "closed"):
                async with _lock:
                    sess.subscribers.pop(subscriber_id, None)
                    try:
                        await pc.close()
                    except Exception as exc:
                        _logger.debug("close subscriber pc on state change sub=%s: %s",
                                      subscriber_id, exc)

        _add_relayed_tracks(sess, pc)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=typ))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)

        sess.subscribers[subscriber_id] = pc
        return {
            "ok": True,
            "session_id": sess.session_id,
            "subscriber_id": subscriber_id,
            "sdp": pc.localDescription.sdp,
            "type": pc.localDescription.type,
        }


async def _drain_pending_subscribers() -> None:
    """将 pending_subscribers 中积压的 offer 逐一接入（publisher tracks 就绪后调用）。

    ⚠ 竞态修复：本任务由 pc.on("track") 经 asyncio.ensure_future 调度，而 on("track")
    是在 process_publish_offer 仍持有 _lock、`await setRemoteDescription` 过程中触发的
    —— 此刻 process_publish_offer 尚未把新 session 赋给全局 `_session`、也尚未把早到
    订阅者的 pending 队列恢复回去（这些赋值在 setLocalDescription 之后）。这些 await 会
    让出事件循环，本任务因而可能在"中间态"下运行：`_session` 仍是刚被关闭的 None、
    pending 为空。旧实现不加锁直接读，于是空转返回、被排队的订阅者永远收不到 answer，
    卡在"正在等待同学投屏"。

    因此快照 `_session`/pending 必须在 `_lock` 内进行：本任务会阻塞到
    process_publish_offer 释放锁、状态完全就绪后才拿到锁，从而读到完整 session。
    快照后立即释放锁，再逐一 process_subscribe_offer（后者自行获取 _lock），
    避免重入死锁。
    """
    global _session
    async with _lock:
        sess = _session
        # publisher tracks 未就绪就被调度到（理论上不会，防御）→ 空转，等真正就绪的调度。
        if sess is None or not sess.publisher_tracks:
            return
        # 快照并清空（持锁，安全）
        pending = list(sess.pending_subscribers)
        sess.pending_subscribers.clear()
    if not pending:
        return
    _logger.info("draining %d pending subscriber(s)", len(pending))
    for sid, sdp, typ in pending:
        try:
            ans = await process_subscribe_offer(sdp, typ, sid)
            if ans.get("ok") and not ans.get("pending") and ans.get("sdp"):
                sess = _session
                if sess is not None:
                    await _send_webrtc_answer(
                        sid,
                        ans.get("session_id") or sess.session_id,
                        ans,
                        "screenbroadcast_webrtc",
                    )
        except Exception as exc:
            _logger.debug("drain pending subscriber sid=%s failed: %s", sid, exc)


# ── 信令端点 ──


@router.post("/publish")
async def publish(body: dict, _user=Depends(require_password_changed)):
    """
    教师浏览器调用：上传 SDP offer，建立 publisher PeerConnection。

    body: { sdp: str, type: "offer" }
    返回: { sdp, type: "answer", session_id }
    """
    _ensure_aiortc()
    sdp = body.get("sdp")
    typ = body.get("type")
    if not sdp or typ != "offer":
        return {"ok": False, "error": "invalid offer"}
    return await process_publish_offer(sdp, typ)


@router.post("/subscribe")
async def subscribe(body: dict, _user=Depends(require_password_changed)):
    """
    学生（或预览端）调用：上传 SDP offer，加入广播。
    HTTP 路径：pending → 兼容旧行为返回 "no active publisher"（浏览器不支持排队）。

    body: { sdp, type: "offer", subscriber_id }
    返回: { sdp, type: "answer" }
    """
    _ensure_aiortc()
    sdp = body.get("sdp")
    typ = body.get("type")
    sub_id = body.get("subscriber_id")
    if not sdp or typ != "offer" or not sub_id:
        return {"ok": False, "error": "invalid offer / missing subscriber_id"}
    result = await process_subscribe_offer(sdp, typ, sub_id)
    # HTTP 路径：浏览器调用者不支持 pending 队列，回退为旧错误格式
    if result.get("pending"):
        return {"ok": False, "error": "no active publisher"}
    return result


@router.post("/stop")
async def stop(_user=Depends(require_password_changed)):
    """关闭整个 SFU 会话（publisher + 所有 subscribers）。"""
    if not _AIORTC_OK:
        return {"ok": True}
    async with _lock:
        await _close_session_locked()
    return {"ok": True}


@router.get("/status")
async def status(_user=Depends(require_password_changed)):
    if _session is None:
        return {"ok": True, "active": False}
    return {
        "ok": True,
        "active": True,
        "session_id": _session.session_id,
        "subscribers": len(_session.subscribers),
        "has_track": _session.publisher_track is not None,
    }


def _add_relayed_tracks(sess: "_WebRtcSession", pc) -> int:
    """把 publisher 的每条轨经 MediaRelay 扇出到订阅者 pc，返回加入轨数。"""
    count = 0
    for track in sess.publisher_tracks:
        relayed = sess.relay.subscribe(track)
        pc.addTrack(relayed)
        count += 1
    return count


async def _close_session_locked() -> None:
    global _session
    if _session is None:
        return
    sess = _session
    _session = None
    # 关闭所有 subscriber pc
    for sub_id, pc in list(sess.subscribers.items()):
        try:
            await pc.close()
        except Exception:
            pass
    sess.subscribers.clear()
    if sess.publisher_pc is not None:
        try:
            await sess.publisher_pc.close()
        except Exception:
            pass
    sess.publisher_pc = None
    sess.publisher_track = None
    sess.publisher_tracks.clear()
    sess.relay = None
    _logger.info("webrtc session closed")
