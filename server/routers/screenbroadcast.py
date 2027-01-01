"""屏幕广播路由 — 教师屏幕 → 所有学生

分发模型（v2）
================
为解决"客户端一多卡死"问题，采用 **per-device pump** 架构：

  教师帧 ──► broadcast_frame_to_clients() ──► 每设备独立 _DevicePump
                                                  │
                                                  ├─ Queue(maxsize=1, drop-oldest)
                                                  └─ 常驻 sender task

- 每个学生设备一条独立的发送任务 + 容量为 1 的 asyncio.Queue
- 队列满（即上一帧还没发完）时，**丢弃旧帧**，只保留最新帧
- 慢端只丢自己的帧，**不会阻塞其他设备**
- 连续超时 N 次的设备会被标记为 unhealthy（用于后续自适应反馈）
- session 启停时统一管理 pump 的创建/优雅退出

设计参考：rustdesk video_service / Screego room.forwardLoop —— 仅借鉴思路，未复制代码。
"""
import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends

from ..auth import require_password_changed
from ..db.aio import run_db
from ..websocket import device_hub
from ..screenbroadcast_routing import (
    DeviceRouteState,
    ReceiverCapabilities,
    StreamDemand,
    apply_renderer_state,
    compute_stream_demand,
    initial_route_state,
    normalize_stream_id,
    normalize_source_stream_mode,
    expected_source_stream,
)
from ..screenbroadcast_stats import SlidingRate
from ..screenbroadcast_pump import DevicePump, SendResult, UNHEALTHY_THRESHOLD
from ..screenbroadcast_adaptive import (
    DeviceAdaptiveController,
    HealthSample,
)

from ..license_guard import require_feature
router = APIRouter(prefix="/api/screenbroadcast", tags=["screenbroadcast"], dependencies=[Depends(require_feature("screenbroadcast"))])
_logger = logging.getLogger(__name__)


# ── 单设备发送泵 ──────────────────────────────────────────────


_PUMP_UNHEALTHY_THRESHOLD = UNHEALTHY_THRESHOLD


class _DevicePump(DevicePump):
    """Router adapter that binds the generic pump to one session generation."""

    def __init__(
        self,
        device_id: str,
        supports_v2: bool = False,
        supports_v3: bool = False,
        *,
        session=None,
        route_state: Optional[DeviceRouteState] = None,
    ) -> None:
        if route_state is None:
            route_state = DeviceRouteState(
                "primary" if supports_v3 else "compat",
                "pump_default",
                time.monotonic(),
            )
        self.bind_session(session)
        super().__init__(
            device_id,
            device_hub.send_binary_frame_to_device,
            self._send_json_frame,
            self._handle_degrade,
            self._handle_keyframe_request,
            time.monotonic,
            route_state=route_state,
        )
        self.supports_v2 = supports_v2
        self.supports_v3 = supports_v3

    def bind_session(self, session) -> None:
        self._session = session
        self._session_identity = id(session) if session is not None else 0
        self._session_id = session.session_id if session is not None else ""

    async def _send_json_frame(
        self, device_id: str, frame: dict,
    ) -> bool | SendResult:
        data = frame
        if frame.get("frame_v2") and not self.supports_v2:
            data = _transcode_v2_to_v1(frame)
            if data is None:
                return SendResult.SKIPPED
        return await device_hub.send_to_device(device_id, {
            "type": "command",
            "module": "screenbroadcast",
            "action": "frame",
            "data": data,
        })

    def _is_current(self) -> bool:
        session = self._session
        return bool(
            session is not None
            and _active_session is session
            and id(session) == self._session_identity
            and session.session_id == self._session_id
            and session.pumps.get(self.device_id) is self
            and session.device_routes.get(self.device_id) is self.route_state
        )

    def _handle_degrade(self, device_id: str, reason: str) -> None:
        if self._session is None:
            return
        if not self._is_current():
            return
        session = self._session
        _set_desired_stream_demand(session, current_stream_demand(session))
        asyncio.get_running_loop().create_task(
            emit_stream_demand_if_changed(session),
        )

    def _handle_keyframe_request(self, reason: str) -> None:
        if self._session is None:
            _maybe_request_keyframe(reason)
            return
        if self._is_current():
            _maybe_request_keyframe(reason)


# ── 服务端 mosaic（用于 v2 → v1 在线转码） ────────────────────
#
# 仅当 session 中存在不支持 v2 的旧客户端时才会被使用。
# 维护一张 PIL Image，按 v2 tile 增量贴图，必要时整张 re-encode 为 JPEG。

import base64 as _b64  # 避免与外部 base64 名称冲突
from io import BytesIO as _BytesIO


def _ensure_session_mosaic(session: "BroadcastSession", width: int, height: int,
                           grid_x: int, grid_y: int) -> None:
    if (session._mosaic is None
            or session._mosaic_size != (width, height)
            or session._mosaic_grid != (grid_x, grid_y)):
        try:
            from PIL import Image
        except Exception:
            return
        session._mosaic = Image.new("RGB", (width, height), (0, 0, 0))
        session._mosaic_size = (width, height)
        session._mosaic_grid = (grid_x, grid_y)
        session._mosaic_ready = False  # 未收到 keyframe 前不可用


def _apply_v2_tiles_to_session(session: "BroadcastSession", frame: dict) -> None:
    """把 v2 帧 tile 贴到 session.mosaic（仅当存在 v1 客户端时调用）。"""
    width = int(frame.get("width", 0) or 0)
    height = int(frame.get("height", 0) or 0)
    grid = frame.get("grid") or [0, 0]
    gx, gy = int(grid[0] or 0), int(grid[1] or 0)
    if width <= 0 or height <= 0 or gx <= 0 or gy <= 0:
        return
    _ensure_session_mosaic(session, width, height, gx, gy)
    if session._mosaic is None:
        return
    try:
        from PIL import Image
    except Exception:
        return

    is_full = bool(frame.get("full"))
    if is_full:
        session._mosaic_ready = True

    tile_w = width // gx
    tile_h = height // gy
    for tile in frame.get("tiles") or []:
        try:
            idx = int(tile.get("i", -1))
            b64 = tile.get("b64", "")
            if idx < 0 or not b64:
                continue
            jpg = _b64.b64decode(b64)
            tile_img = Image.open(_BytesIO(jpg)).convert("RGB")
            col = idx % gx
            row = idx // gx
            session._mosaic.paste(tile_img, (col * tile_w, row * tile_h))
        except Exception:
            continue


def _transcode_v2_to_v1(frame: dict) -> Optional[dict]:
    """
    把当前 session.mosaic re-encode 成 v1 整帧 dict。
    若 mosaic 还没收到过 keyframe，返回 None。
    """
    session = _active_session
    if session is None or session._mosaic is None or not session._mosaic_ready:
        return None
    try:
        buf = _BytesIO()
        session._mosaic.save(buf, "JPEG", quality=session.quality)
        b64 = _b64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None
    w, h = session._mosaic_size
    return {
        "image_base64": b64,
        "width": w,
        "height": h,
        "format": "jpeg",
        "seq": frame.get("seq"),
        "ts_ms": frame.get("ts_ms"),
    }


# ── 活跃广播会话 ──────────────────────────────────────────────


@dataclass(frozen=True)
class _DemandDeliveryToken:
    session_identity: int
    session_id: str
    owner_epoch: int
    owner_identity: tuple
    demand_version: int
    demand: StreamDemand


@dataclass
class BroadcastSession:
    session_id: str = ""
    started_at: float = 0.0
    source_type: str = "teacher"    # teacher / student
    source_device_id: str = ""      # 学生转播时填写
    source_stream_mode: str = "primary_preferred"
    source_label: str = ""          # 源显示名(如 "PC-01/张三"),下发给接收端做窗口标题
    quality: int = 60
    fps: int = 10
    bitrate_kbps: int = 2000
    max_width: int = 1280
    max_height: int = 720
    target_device_ids: List[str] = field(default_factory=list)
    # 目标模式: "all" = 全部在线设备(含广播开始后才上线的设备); "selected" = 仅 target_device_ids
    target_mode: str = "all"
    mode: str = "fullscreen"  # fullscreen / windowed（教师当前设置的模式）
    # 全屏投屏时是否锁定学生端键鼠 + 隐藏指针（教师可在开播前勾选，默认开）
    lock_input: bool = True
    # 最新帧缓存（供迟到学生加入时立即显示）
    latest_frame: Optional[dict] = None
    # 单调递增的帧序号
    frame_seq: int = 0
    # 每设备发送泵
    pumps: Dict[str, _DevicePump] = field(default_factory=dict)
    receiver_capabilities: Dict[str, ReceiverCapabilities] = field(default_factory=dict)
    device_routes: Dict[str, DeviceRouteState] = field(default_factory=dict)
    desired_stream_demand: Optional[StreamDemand] = None
    delivered_stream_demand_token: Optional[_DemandDeliveryToken] = None
    demand_in_flight_token: Optional[_DemandDeliveryToken] = None
    demand_version: int = 0
    source_owner_epoch: int = 0
    source_owner_ever_bound: bool = False
    initial_teacher_demand_version: int = 0
    topology_effect_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, repr=False,
    )
    mode_effect_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, repr=False,
    )
    mode_epoch: int = 0
    # Bigscreen IDs are loaded off the event loop when the session starts.
    # Keeping the snapshot on the session makes every frame/demand topology
    # check a bounded in-memory operation.
    all_mode_excluded_device_ids: set = field(default_factory=set)
    # 教师端 admin websocket 引用（来源 demand / 性能遥测）
    source_ws: Any = None
    # 最近一次收到教师帧的时间戳（用于判定僵尸会话）
    last_frame_ts: float = 0.0
    # 服务端 mosaic（仅当存在不支持 v2 的旧客户端时使用）
    _mosaic: Any = None              # PIL Image
    _mosaic_size: tuple = (0, 0)
    _mosaic_grid: tuple = (0, 0)
    _mosaic_ready: bool = False
    # 兼容诊断字段；不再用于整场路由决策。
    all_v3_capable: bool = False
    # 编码方式: "h264" / "vp8" / "mjpeg_tiles"
    codec: str = "mjpeg_tiles"
    # 是否暂停 (教师按"暂停", 学生端显示占位)
    paused: bool = False
    refresh_task: Optional[asyncio.Task] = field(default=None, repr=False)
    # 学生端 stats event 缓存 (device_id → 最近一次上报数据 + 时间戳)
    device_stats: Dict[str, dict] = field(default_factory=dict)
    adaptive_controllers: Dict[str, Any] = field(default_factory=dict, repr=False)
    source_stats: Dict[str, Any] = field(default_factory=dict)
    ingress_rate: SlidingRate = field(default_factory=SlidingRate)
    ingress_rate_1s: SlidingRate = field(
        default_factory=lambda: SlidingRate(window_seconds=1.0)
    )
    ingress_rates: Dict[str, SlidingRate] = field(default_factory=lambda: {
        "primary": SlidingRate(), "compat": SlidingRate(),
    })
    ingress_rates_1s: Dict[str, SlidingRate] = field(default_factory=lambda: {
        "primary": SlidingRate(window_seconds=1.0),
        "compat": SlidingRate(window_seconds=1.0),
    })


_active_session: Optional[BroadcastSession] = None

_SOURCE_REFRESH_SECONDS = 5.0


async def _source_refresh_loop(session: BroadcastSession) -> None:
    """Ask the live source for real frames, including unchanged compatibility tiles.

    Never replay cached video or advance last_frame_ts here: a dead source must
    still trigger the receiver's no-frame unlock protection.
    """
    while _active_session is session:
        await asyncio.sleep(_SOURCE_REFRESH_SECONDS)
        if _active_session is not session:
            return
        if session.paused:
            continue
        try:
            await asyncio.wait_for(request_keyframe_from_source(
                reason="periodic_refresh", expected_session=session,
            ), timeout=2.0)
        except Exception:
            _logger.warning("broadcast source refresh failed: session=%s",
                            session.session_id, exc_info=True)


def _start_source_refresh(session: BroadcastSession) -> None:
    if _active_session is not session:
        return
    if session.refresh_task is None or session.refresh_task.done():
        session.refresh_task = asyncio.create_task(_source_refresh_loop(session))


def _mark_ingress(session: BroadcastSession, stream_id: str) -> None:
    """Record aggregate compatibility metrics and the authoritative stream."""
    stream_id = normalize_stream_id(
        stream_id,
        codec="mjpeg_tiles" if stream_id == "compat" else "h264",
    )
    session.ingress_rate.mark()
    session.ingress_rate_1s.mark()
    session.ingress_rates[stream_id].mark()
    session.ingress_rates_1s[stream_id].mark()


def _ingress_by_stream(session: BroadcastSession, *, one_second: bool = False) -> dict:
    rates = session.ingress_rates_1s if one_second else session.ingress_rates
    return {stream_id: rate.snapshot() for stream_id, rate in rates.items()}


@dataclass(frozen=True)
class _ActiveSessionToken:
    session: BroadcastSession
    session_identity: int
    session_id: str


@dataclass(frozen=True)
class _DeviceTopologyToken:
    session: BroadcastSession
    session_identity: int
    session_id: str
    device_id: str
    connection: Any
    connection_identity: int


@dataclass(frozen=True)
class _DeviceAdaptiveToken:
    session: BroadcastSession
    session_identity: int
    session_id: str
    device_id: str
    route_state: DeviceRouteState
    pump: Any
    route_generation: int
    connection: Any
    connection_identity: int


@dataclass
class _AdaptiveControllerBinding:
    controller: DeviceAdaptiveController
    route_state: DeviceRouteState
    pump: Any
    connection: Any
    route_generation: int
    primary_target_fps: int
    compat_target_fps: int


_TOPOLOGY_TOKEN_UNSET = object()


def capture_active_session_token() -> Optional[_ActiveSessionToken]:
    """Capture the exact active generation before an awaited topology action."""
    session = _active_session
    if session is None:
        return None
    return _ActiveSessionToken(session, id(session), session.session_id)


def capture_device_topology_token(
    device_id: str, connection: Any,
) -> Optional[_DeviceTopologyToken]:
    """Bind a queued lifecycle hook to its session and connection generation."""
    session_token = capture_active_session_token()
    if session_token is None:
        return None
    return _DeviceTopologyToken(
        session=session_token.session,
        session_identity=session_token.session_identity,
        session_id=session_token.session_id,
        device_id=device_id,
        connection=connection,
        connection_identity=id(connection),
    )


def capture_device_adaptive_token(
    device_id: str, connection: Any = None,
) -> Optional[_DeviceAdaptiveToken]:
    """Capture the exact receiver route and authenticated connection."""
    session = _active_session
    if session is None:
        return None
    route = session.device_routes.get(device_id)
    pump = session.pumps.get(device_id)
    if route is None or pump is None:
        return None
    current_connection = device_hub.get_connection(device_id)
    if connection is not None and current_connection is not connection:
        return None
    bound_connection = current_connection if connection is None else connection
    return _DeviceAdaptiveToken(
        session=session,
        session_identity=id(session),
        session_id=session.session_id,
        device_id=device_id,
        route_state=route,
        pump=pump,
        route_generation=int(getattr(pump, "route_generation", 0)),
        connection=bound_connection,
        connection_identity=id(bound_connection),
    )


def _matches_device_adaptive_token(token: Any) -> bool:
    session = _active_session
    if not isinstance(token, _DeviceAdaptiveToken) or session is None:
        return False
    route = session.device_routes.get(token.device_id)
    pump = session.pumps.get(token.device_id)
    current_connection = device_hub.get_connection(token.device_id)
    return bool(
        session is token.session
        and id(session) == token.session_identity
        and session.session_id == token.session_id
        and route is token.route_state
        and pump is token.pump
        and int(getattr(pump, "route_generation", 0)) == token.route_generation
        and current_connection is token.connection
        and id(current_connection) == token.connection_identity
    )


def _matches_active_session(token: Any) -> bool:
    session = _active_session
    return bool(
        isinstance(token, _ActiveSessionToken)
        and session is token.session
        and id(session) == token.session_identity
        and session.session_id == token.session_id
    )

# 会话僵尸判定：超过这个秒数没收到教师帧，视为会话已死（教师侧异常断开、进程崩溃等）。
# 取值保守：30s > 最慢可接受心跳 * 数。真正活跃的广播通常每秒 >=1 帧。
_SESSION_STALE_SECONDS = 30.0

# 关键帧请求限频: 多个 pump 同时丢帧只需要一枚 IDR,session 全局 1s 一次
_KEYFRAME_REQ_MIN_INTERVAL = 1.0
_last_keyframe_req_ts = 0.0


def _maybe_request_keyframe(reason: str) -> None:
    global _last_keyframe_req_ts
    now = time.monotonic()
    if now - _last_keyframe_req_ts < _KEYFRAME_REQ_MIN_INTERVAL:
        return
    _last_keyframe_req_ts = now
    try:
        asyncio.get_running_loop().create_task(
            request_keyframe_from_source(reason=reason))
    except RuntimeError:
        pass

# 教师 admin WS 断开后的宽限期：不立即整场停止（否则教师端一次网络抖动 / 反向代理
# 空闲断连就会把所有学生的投屏窗一起关掉）。在此窗口内教师 WebUI 会自动重连 admin WS
# 并继续推帧 → 下一帧重新绑定 source_ws，学生端无感恢复。超过宽限期仍无源 / 无新帧才收尾。
_SOURCE_LOSS_GRACE_SECONDS = 15.0


def get_active_broadcast_session() -> Optional[BroadcastSession]:
    """供 auto_sync 等外部模块查询当前活跃广播。"""
    return _active_session


def is_session_alive(session: Optional[BroadcastSession]) -> bool:
    """判断会话是否仍有效（有源且最近有帧或源遥测心跳活跃）。

    - source_ws is None: 教师 admin WS 从未建立或已断开（仅保留启动宽限期）
    - paused: 教师主动暂停期间不再推帧，只要源连接仍在线即视为有效
    - source_stats 活跃: 源端仍在定时上报遥测（如静止画面未产帧或旧版前端未补帧），
      不应在单台学生重连时把整场广播误判为僵尸
    - 帧与遥测均超时: 疑似浏览器卡死 / 源进程僵死，判定为 stale
    """
    if session is None:
        return False
    now = time.time()
    source_stats_ts = _optional_number(session.source_stats.get("_received_at"))
    has_fresh_source_stats = (
        source_stats_ts is not None
        and (now - source_stats_ts) < _SESSION_STALE_SECONDS
    )
    if session.source_type == "student" and session.source_device_id:
        # 设备源会话没有 source_ws — 以最近收帧时间或在线遥测为准
        source_online = device_hub.get_connection(session.source_device_id) is not None
        if session.paused and source_online:
            return True
        if session.last_frame_ts > 0 and (now - session.last_frame_ts) < _SESSION_STALE_SECONDS:
            return True
        if session.last_frame_ts <= 0 and (now - session.started_at) < _SESSION_STALE_SECONDS:
            return True
        return source_online and has_fresh_source_stats
    if session.source_ws is None:
        # start_broadcast 刚完成但还没有第一帧时 last_frame_ts==0；
        # 此时 source_ws 通常也未绑定（源由 broadcast_frame_to_clients 首次调用时赋值）。
        # 给一个启动宽限期：started_at 后 _SESSION_STALE_SECONDS 内即使没帧也视为 alive。
        return (now - session.started_at) < _SESSION_STALE_SECONDS
    if session.paused:
        return True
    if session.last_frame_ts > 0 and (now - session.last_frame_ts) < _SESSION_STALE_SECONDS:
        return True
    if session.last_frame_ts <= 0 and (now - session.started_at) < _SESSION_STALE_SECONDS:
        return True
    return has_fresh_source_stats


async def cleanup_if_stale() -> bool:
    """若当前会话已僵尸化，主动清理。返回是否清理了。

    供 sync provider / admin WS 断开回调调用。
    """
    global _active_session
    if _active_session is None:
        return False
    if is_session_alive(_active_session):
        return False
    now = time.time()
    stats_ts = _optional_number(_active_session.source_stats.get("_received_at"))
    _logger.warning(
        "broadcast session %s detected as stale "
        "(source_ws=%s, paused=%s, last_frame_age=%.1fs, last_stats_age=%.1fs); cleaning up",
        _active_session.session_id,
        "alive" if _active_session.source_ws else "none",
        _active_session.paused,
        (now - _active_session.last_frame_ts) if _active_session.last_frame_ts else -1.0,
        (now - stats_ts) if stats_ts is not None else -1.0,
    )
    await _stop_broadcast_internal(reason="stale")
    return True


async def stop_if_source_ws(ws) -> bool:
    """教师源 admin WS 断开时调用（admin WS 断开 finally）。

    **不再立即整场停止** —— 这正是"一个学生掉线 / 教师端瞬断 → 所有学生投屏窗全没了，
    但 WebUI 仍显示投屏中"的根因：教师 admin WS 一断，旧逻辑立刻给所有学生发 stop，
    而 WebUI 完全不知情。

    新行为：先解绑 source_ws 让会话进入"无源"宽限态，再起一个延迟收尾任务。
      - 教师 WebUI 自动重连 admin WS 并继续推帧 → 下一帧 broadcast_frame_to_clients
        重新绑定 source_ws + 刷新 last_frame_ts → 收尾任务发现已恢复，放弃收尾，学生无感。
      - 教师确实关页面 / 崩溃 → 宽限期后仍无源且无新帧 → 收尾（含给所有学生发 stop +
        给残留 source_ws 发 broadcast_ended）。
    """
    session = _active_session
    if session is None or session.source_ws is not ws:
        return False
    session.source_ws = None
    session.source_owner_epoch += 1
    session.demand_in_flight_token = None
    _logger.info(
        "broadcast source admin WS disconnected; entering %.0fs sourceless grace for session %s",
        _SOURCE_LOSS_GRACE_SECONDS, session.session_id,
    )
    asyncio.create_task(_teardown_if_still_sourceless(session))
    return True


async def _teardown_if_still_sourceless(session: BroadcastSession) -> None:
    """source WS 丢失宽限期到点后，若教师未重连恢复推帧，则收尾整场广播。"""
    await asyncio.sleep(_SOURCE_LOSS_GRACE_SECONDS)
    # 会话已被替换 / 正常停止
    if _active_session is not session:
        return
    # 教师已重连：source_ws 被新帧重新绑定 → 放弃收尾
    if session.source_ws is not None:
        return
    # 宽限期内仍收到过新帧（极少见：源没了但缓冲尾帧）→ 再给一轮，由后续 sync 的
    # cleanup_if_stale 兜底；这里只在"既无源又无新帧"时收尾。
    if session.last_frame_ts > 0 and (time.time() - session.last_frame_ts) < _SOURCE_LOSS_GRACE_SECONDS:
        return
    _logger.warning(
        "broadcast source still gone after grace; stopping session %s",
        session.session_id,
    )
    await _stop_broadcast_internal(reason="source_disconnected")
    return


def _online_targets_excluding_bigscreens() -> List[str]:
    """"全班"式扇出的在线目标:排除教室大屏。

    供 _compute_effective_targets 的 all 分支和 /start 的 all 模式 start 通知共用;
    显式选中(selected)路径不走这里,可包含大屏。
    """
    online = device_hub.get_online_devices()
    from ..db import crud as _crud
    try:
        bs = _crud.get_bigscreen_device_ids()
    except Exception:
        _logger.exception("load bigscreen ids failed; broadcast targets unfiltered")
        bs = set()
    return [d for d in online if d not in bs]


async def _load_bigscreen_device_ids() -> set:
    """Load the all-mode exclusion snapshot without blocking the event loop."""
    from ..db import crud as _crud
    try:
        return set(await run_db(_crud.get_bigscreen_device_ids))
    except Exception:
        _logger.exception("load bigscreen ids failed; broadcast targets unfiltered")
        return set()


def _compute_effective_targets(session: BroadcastSession) -> List[str]:
    """当前应实际接收广播的【在线】设备列表。

    - "all" 模式：所有在线设备（含广播开始后才上线 / 开机的设备）
    - "selected" 模式：选中列表里的在线设备（离线的成员开机后由 auto_sync 加入）
    """
    if session.target_mode == "all":
        # The exclusion set was loaded through run_db when the session entered
        # all mode; this hot path is intentionally DB-free.
        targets = [
            d for d in device_hub.get_online_devices()
            if d not in session.all_mode_excluded_device_ids
        ]
    else:
        online_set = set(device_hub.get_online_devices())
        targets = [d for d in session.target_device_ids if d in online_set]
    if session.source_device_id:
        # 学生投屏: 源自己不接收(否则窗口套娃)
        targets = [d for d in targets if d != session.source_device_id]
    return targets


def device_is_broadcast_target(device_id: str) -> bool:
    """供 auto_sync 判断某设备上线后是否应加入当前广播。

    "all" 模式下任何设备都加入；"selected" 模式下仅选中的设备加入。
    学生投屏场景下，广播源自己永远不是目标（否则套娃收看自己的画面）。
    """
    session = _active_session
    if session is None:
        return False
    if session.source_device_id and device_id == session.source_device_id:
        return False
    if session.target_mode == "all":
        return device_id not in session.all_mode_excluded_device_ids
    return device_id in session.target_device_ids


def _ensure_pumps(session: BroadcastSession,
                   targets: Optional[List[str]] = None) -> None:
    """根据有效在线目标创建/复用/回收 pump。

    targets 省略时按 _compute_effective_targets 计算。
    """
    if targets is None:
        targets = _compute_effective_targets(session)
    target_set = set(targets)
    # 创建新增的
    for did in target_set:
        if did not in session.receiver_capabilities:
            capabilities = ReceiverCapabilities()
            session.receiver_capabilities[did] = capabilities
        else:
            capabilities = session.receiver_capabilities[did]
        if did not in session.device_routes:
            session.device_routes[did] = initial_route_state(capabilities)
        route = session.device_routes[did]
        pump = session.pumps.get(did)
        if pump is None:
            pump = _DevicePump(did, session=session, route_state=route)
            session.pumps[did] = pump
        else:
            bind_session = getattr(pump, "bind_session", None)
            if bind_session is not None:
                bind_session(session)
            bind_route_state = getattr(pump, "bind_route_state", None)
            if bind_route_state is not None and pump.route_state is not route:
                bind_route_state(route)
        pump.start()
    # 移除不再需要的（设备掉线 / 被取消勾选）
    for did in list(session.pumps.keys()):
        if did not in target_set:
            asyncio.create_task(session.pumps[did].stop())
            session.pumps.pop(did, None)
    for did in list(session.receiver_capabilities.keys()):
        if did not in target_set:
            session.receiver_capabilities.pop(did, None)
    for did in list(session.device_routes.keys()):
        if did not in target_set:
            session.device_routes.pop(did, None)
    for did in list(session.adaptive_controllers.keys()):
        if did not in target_set:
            session.adaptive_controllers.pop(did, None)


async def _shutdown_all_pumps(session: BroadcastSession) -> None:
    task, session.refresh_task = session.refresh_task, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    pumps = list(session.pumps.values())
    session.pumps.clear()
    if not pumps:
        return
    await asyncio.gather(*(p.stop() for p in pumps), return_exceptions=True)


async def _notify_start(
    session: BroadcastSession,
    device_ids: List[str],
    *,
    active_token: Any = None,
) -> dict:
    """向指定设备下发 screenbroadcast/start，并用响应填充对应 pump 的 v2/v3 能力。

    返回 {device_id: ok}。设备应已在 session.pumps 中（调用前先 _ensure_pumps）。
    """
    if not device_ids:
        return {}
    msg = {
        "type": "command",
        "module": "screenbroadcast",
        "action": "start",
        "data": {
            "session_id": session.session_id,
            "source_type": session.source_type,
            "source_device_id": session.source_device_id,
            "source_stream_mode": session.source_stream_mode,
            "max_width": session.max_width,
            "max_height": session.max_height,
            "source_label": session.source_label,
            "mode": session.mode,
            "lock_input": session.lock_input,
        },
    }

    async def _one(did: str):
        if active_token is not None and not _matches_active_session(active_token):
            return did, False
        try:
            resp = await device_hub.request_device(did, dict(msg), timeout=3.0)
        except Exception:
            resp = None
        if active_token is not None and not _matches_active_session(active_token):
            return did, False
        if isinstance(resp, dict):
            pump = session.pumps.get(did)
            if pump is not None:
                pump.supports_v2 = bool(resp.get("supports_v2", False))
                capabilities = ReceiverCapabilities.from_start_response(resp)
                pump.supports_v3 = capabilities.supports_h264_software
                pump.supports_bin_tiles = capabilities.supports_bin_tiles
                session.receiver_capabilities[did] = capabilities
                route = (
                    DeviceRouteState("compat", "source_compat_only", time.monotonic())
                    if session.source_stream_mode == "compat_only"
                    else initial_route_state(capabilities)
                )
                if (
                    session.source_stream_mode != "compat_only"
                    and bool(resp.get("hardware_active", False))
                ):
                    apply_renderer_state(route, {
                        "state": "active",
                        "hardware_active": True,
                        "reason": "start_response_hardware_active",
                    })
                session.device_routes[did] = route
                session.adaptive_controllers.pop(did, None)
                pump.bind_route_state(route)
        return did, (resp.get("ok", False) if isinstance(resp, dict) else False)

    pairs = await asyncio.gather(*(_one(d) for d in device_ids), return_exceptions=True)
    return {p[0]: p[1] for p in pairs if isinstance(p, tuple)}


def _recompute_capabilities(session: BroadcastSession) -> None:
    """刷新旧 API 的全体能力诊断字段；逐设备路由不读取此值。"""
    pumps = session.pumps
    v3 = sum(1 for p in pumps.values() if p.supports_v3)
    session.all_v3_capable = (len(pumps) > 0 and v3 == len(pumps))


def current_stream_demand(session: BroadcastSession) -> StreamDemand:
    if session.source_stream_mode == "compat_only":
        return StreamDemand(True, session.fps, session.quality)
    return compute_stream_demand(
        _compute_effective_targets(session),
        session.device_routes,
        compat_fps=session.fps,
        compat_quality=session.quality,
    )


def _demand_owner_identity(session: BroadcastSession) -> Optional[tuple]:
    if session.source_type == "student" and session.source_device_id:
        return ("student", session.source_device_id)
    if session.source_ws is not None:
        return ("teacher", id(session.source_ws))
    return None


def _demand_token(
    session: BroadcastSession, demand: StreamDemand,
) -> Optional[_DemandDeliveryToken]:
    owner_identity = _demand_owner_identity(session)
    if owner_identity is None:
        return None
    return _DemandDeliveryToken(
        session_identity=id(session),
        session_id=session.session_id,
        owner_epoch=session.source_owner_epoch,
        owner_identity=owner_identity,
        demand_version=session.demand_version,
        demand=demand,
    )


def _set_desired_stream_demand(
    session: BroadcastSession, demand: StreamDemand,
) -> None:
    if demand != session.desired_stream_demand:
        session.desired_stream_demand = demand
        session.demand_version += 1


def _record_initial_teacher_demand(
    session: BroadcastSession, demand: StreamDemand,
) -> None:
    _set_desired_stream_demand(session, demand)
    session.initial_teacher_demand_version = session.demand_version


def _record_initial_student_demand(
    session: BroadcastSession, demand: StreamDemand,
) -> None:
    _set_desired_stream_demand(session, demand)
    session.delivered_stream_demand_token = _demand_token(session, demand)


async def emit_stream_demand_if_changed(session: BroadcastSession) -> bool:
    """Deliver the current demand once per session/owner/version token."""
    if _active_session is not session:
        return False
    demand = current_stream_demand(session)
    _set_desired_stream_demand(session, demand)
    token = _demand_token(session, demand)
    if token is None:
        return False
    if token == session.delivered_stream_demand_token:
        return False
    if token == session.demand_in_flight_token:
        return False
    session.demand_in_flight_token = token
    payload = {
        "session_id": session.session_id,
        **demand.as_payload(force_keyframe=True),
    }
    source_ws = session.source_ws
    source_device_id = session.source_device_id
    delivered = False
    if session.source_type == "student" and source_device_id:
        delivered = bool(await device_hub.send_to_device_nowait(
            source_device_id,
            {
                "type": "command",
                "module": "screenbroadcast_publish",
                "action": "set_stream_demand",
                "data": payload,
            },
        ))
    elif source_ws is not None:
        try:
            await source_ws.send_json({
                "type": "broadcast_stream_demand",
                **payload,
            })
            delivered = True
        except Exception:
            delivered = False
    # An old owner's completion, or an older demand version completing after a
    # newer one, is observational only. It may not commit or roll back current
    # delivery state.
    current_token = _demand_token(session, session.desired_stream_demand or demand)
    if (
        _active_session is session
        and session.demand_in_flight_token == token
        and current_token == token
    ):
        session.demand_in_flight_token = None
        if delivered:
            session.delivered_stream_demand_token = token
        return delivered
    return False


async def handle_device_topology_change(
    device_id: str, *, online: bool, token: Any = _TOPOLOGY_TOKEN_UNSET,
) -> bool:
    """Reconcile pumps/routes and demand after a real device lifecycle change."""
    session = _active_session
    if session is None:
        return False
    if token is not _TOPOLOGY_TOKEN_UNSET:
        if not isinstance(token, _DeviceTopologyToken):
            return False
        if (
            token.device_id != device_id
            or token.session is not session
            or token.session_identity != id(session)
            or token.session_id != session.session_id
            or token.connection_identity != id(token.connection)
        ):
            return False
        current_connection = device_hub.get_connection(device_id)
        if online:
            if current_connection is not token.connection:
                return False
        elif current_connection is not None:
            # unregister may have awaited DB work while a replacement arrived.
            return False
    if session.source_type == "student" and device_id == session.source_device_id:
        # A device reconnect starts a fresh publisher process/command state.
        # Invalidate the previous source owner's delivery token even when the
        # desired demand value itself did not change.
        session.source_owner_epoch += 1
        session.demand_in_flight_token = None
    targets = _compute_effective_targets(session)
    _ensure_pumps(session, targets)
    await emit_stream_demand_if_changed(session)
    return device_id in targets if online else device_id not in targets


async def handle_bigscreen_flag_change(
    device_id: str, *, is_bigscreen: bool, token: Any,
) -> bool:
    """Apply a persisted bigscreen change to the matching in-memory session."""
    if not _matches_active_session(token):
        return False
    session = token.session
    if session.target_mode != "all":
        # Explicit selections retain their existing semantics.
        return False

    if is_bigscreen:
        if device_id in session.all_mode_excluded_device_ids:
            return False
        session.all_mode_excluded_device_ids.add(device_id)
        was_target = device_id in session.pumps or device_id in session.device_routes
        _ensure_pumps(session, _compute_effective_targets(session))
        _recompute_capabilities(session)
        _set_desired_stream_demand(session, current_stream_demand(session))
        asyncio.create_task(emit_stream_demand_if_changed(session))
        if was_target:
            async def _stop_removed_target() -> None:
                async with session.topology_effect_lock:
                    if not _matches_active_session(token):
                        return
                    try:
                        await device_hub.send_to_device_nowait(device_id, {
                            "type": "command",
                            "module": "screenbroadcast",
                            "action": "stop",
                            "data": {"session_id": session.session_id},
                        })
                    except Exception:
                        _logger.debug(
                            "bigscreen stop failed for %s", device_id, exc_info=True,
                        )

            asyncio.create_task(_stop_removed_target())
        await asyncio.sleep(0)
        return True

    if device_id not in session.all_mode_excluded_device_ids:
        return False
    session.all_mode_excluded_device_ids.discard(device_id)
    targets = _compute_effective_targets(session)
    if device_id not in targets:
        return True
    _ensure_pumps(session, targets)
    _recompute_capabilities(session)
    _set_desired_stream_demand(session, current_stream_demand(session))
    asyncio.create_task(emit_stream_demand_if_changed(session))

    async def _finish_rejoin() -> None:
        async with session.topology_effect_lock:
            if not _matches_active_session(token):
                return
            await _notify_start(
                session, [device_id], active_token=token,
            )
            if not _matches_active_session(token):
                return
            _recompute_capabilities(session)
            await emit_stream_demand_if_changed(session)
            if _matches_active_session(token):
                _maybe_request_keyframe("bigscreen_rejoin")

    asyncio.create_task(_finish_rejoin())
    await asyncio.sleep(0)
    return True


async def handle_renderer_state_event(
    device_id: str,
    data: dict,
    *,
    connection: Any = None,
    token: Any = None,
) -> bool:
    """Apply a receiver event only to its current active-session route."""
    session = _active_session
    if session is None:
        return False
    if str(data.get("session_id", "") or "") != session.session_id:
        return False
    observation = token or capture_device_adaptive_token(device_id, connection)
    if not _matches_device_adaptive_token(observation):
        return False
    route = observation.route_state
    if session.source_stream_mode == "compat_only":
        changed = route.route != "compat" or route.reason != "source_compat_only"
        route.route = "compat"
        route.reason = "source_compat_only"
        route.awaiting_primary_key = False
        if changed:
            observation.pump.bind_route_state(route)
        return False
    changed = apply_renderer_state(route, data)
    if changed:
        session.adaptive_controllers.pop(device_id, None)
        bind_route_state = getattr(observation.pump, "bind_route_state", None)
        if bind_route_state is not None:
            bind_route_state(route)
        effect_token = capture_device_adaptive_token(
            device_id, observation.connection,
        )
        if effect_token is not None:
            await _emit_adaptive_demand_if_current(effect_token)
    return changed


async def register_autojoin_device(device_id: str) -> bool:
    """设备上线 / 开机后加入当前广播。

    供 auto_sync 的 screenbroadcast provider 调用：
    - 校验设备确属当前广播目标（"all" 模式恒真；"selected" 模式需在选中列表内）
    - 建好该设备的 pump
    - 下发 start 并探测 v2/v3 能力，填充 pump

    探测能力是必须的：迟到加入 H.264 广播的设备若 supports_v3 未知，pump 会跳过
    所有二进制帧导致黑屏。返回是否成功加入。
    """
    session = _active_session
    if session is None or not device_is_broadcast_target(device_id):
        return False
    if session.source_device_id and device_id == session.source_device_id:
        # 广播源自己永不作为接收端加入（否则重连时套娃收看自己的画面）。
        # device_is_broadcast_target 已经排除了这种情况，这里是显式兜底。
        return False
    if not is_session_alive(session):
        return False
    if device_id not in session.pumps:
        # A reconnecting receiver may not answer the capability probe.  Keep
        # it in the conservative compat route until a response proves that it
        # can consume the primary stream.
        capabilities = ReceiverCapabilities()
        session.receiver_capabilities[device_id] = capabilities
        route = initial_route_state(capabilities)
        session.device_routes[device_id] = route
        pump = _DevicePump(
            device_id, session=session, route_state=route,
        )
        session.pumps[device_id] = pump
        pump.start()
    await _notify_start(session, [device_id])
    if _active_session is session:
        _recompute_capabilities(session)
        await emit_stream_demand_if_changed(session)
        # 迟到加入: 主动要一帧关键帧 — H.264 需要 IDR 才能起解,
        # MJPEG tile 差分否则要等 keyframeEvery(最长 ~6s)才有完整画面
        _maybe_request_keyframe("late_join")
    return _active_session is session


# ── API ──


@router.post("/start")
async def start_broadcast(body: dict, _user=Depends(require_password_changed)):
    """
    开始屏幕广播。

    body:
      source_type: "teacher" | "student"
      source_device_id: 学生转播时必填
      device_ids: [] 目标学生设备列表（空 = 全部在线，且未开机设备开机后自动加入）
      quality / fps / max_width / max_height: 可选
    """
    global _active_session

    # 如果已有广播，先停掉
    if _active_session:
        await _stop_broadcast_internal()

    import uuid
    session_id = str(uuid.uuid4())[:8]

    # device_ids 为空 → "all" 动态模式：所有在线设备接收，广播开始后才开机的
    # 设备也会由 auto_sync 自动加入；非空 → "selected" 模式：仅列表内设备。
    raw_ids = body.get("device_ids") or []
    target_mode = "selected" if raw_ids else "all"

    quality = max(20, min(90, int(body.get("quality", 60) or 60)))
    fps = max(1, min(60, int(body.get("fps", 10) or 10)))
    max_width = max(320, min(1920, int(body.get("max_width", 1280) or 1280)))
    max_height = max(180, min(1080, int(body.get("max_height", 720) or 720)))
    # 教师开播前选择的初始显示模式（默认全屏）+ 是否锁定学生端输入（默认开）
    mode = body.get("mode")
    mode = str(mode) if mode in ("fullscreen", "windowed") else "fullscreen"
    lock_input = bool(body.get("lock_input", True))
    all_mode_excluded = (
        await _load_bigscreen_device_ids() if target_mode == "all" else set()
    )

    _active_session = BroadcastSession(
        session_id=session_id,
        started_at=time.time(),
        source_type=body.get("source_type", "teacher"),
        source_device_id=body.get("source_device_id", ""),
        source_stream_mode=normalize_source_stream_mode(body.get("source_stream_mode")),
        source_label=str(body.get("source_label", "") or "").strip(),
        quality=quality,
        fps=fps,
        max_width=max_width,
        max_height=max_height,
        target_mode=target_mode,
        target_device_ids=list(raw_ids) if target_mode == "selected" else [],
        mode=mode,
        lock_input=lock_input,
        all_mode_excluded_device_ids=all_mode_excluded,
    )
    starting_session = _active_session
    _ensure_pumps(starting_session)

    # 通知目标学生客户端开始接收广播（"all" 模式 = 当前所有在线设备）；
    # 并发收集 supports_v2 / supports_v3 能力。
    # "all" 模式排除教室大屏:否则大屏会收到 start(全屏窗口/可能锁输入)却收不到帧,
    # 且 stop 只通知 pumps∪effective_targets,永远不会给它收尾。
    start_targets = _compute_effective_targets(_active_session)
    results = await _notify_start(_active_session, start_targets)

    if _active_session is not starting_session:
        # 极小概率：startup 的 await 期间被并发 stop 清掉了
        return {"ok": False, "error": "broadcast cancelled during startup"}

    _recompute_capabilities(_active_session)
    v2_count = sum(1 for p in _active_session.pumps.values() if p.supports_v2)
    v3_count = sum(1 for p in _active_session.pumps.values() if p.supports_v3)
    _logger.info("broadcast targets v2-capable: %d / %d, v3-capable: %d / %d",
                 v2_count, len(_active_session.pumps),
                 v3_count, len(_active_session.pumps))

    eff_count = len(_compute_effective_targets(_active_session))
    route_counts = {
        route_name: sum(
            1 for route in _active_session.device_routes.values()
            if route.route == route_name
        )
        for route_name in ("primary", "primary_probe", "compat")
    }
    _logger.info(
        "broadcast started: session=%s mode=%s targets=%d quality=%d fps=%d "
        "source_stream=%s routes=%s",
        session_id, target_mode, eff_count, quality, fps,
        _active_session.source_stream_mode, route_counts,
    )
    initial_demand = current_stream_demand(_active_session)
    _start_source_refresh(starting_session)
    # The teacher source consumes this value from the REST start response.
    # Adopt it for the first WS owner so binding does not duplicate it.
    _record_initial_teacher_demand(_active_session, initial_demand)
    return {
        "ok": True,
        "session_id": session_id,
        "target_mode": target_mode,
        "target_count": eff_count,
        "send_results": results,
        "all_v3_capable": _active_session.all_v3_capable,
        "v3_count": v3_count,
        "client_count": len(_active_session.pumps),
        "stream_demand": initial_demand.as_payload(
            force_keyframe=True,
        ),
    }


@router.post("/stop")
async def stop_broadcast(_user=Depends(require_password_changed)):
    """停止屏幕广播。"""
    global _active_session
    if not _active_session:
        return {"ok": True, "message": "no active broadcast"}

    result = await _stop_broadcast_internal()
    return {"ok": True, **result}


@router.post("/update-targets")
async def update_broadcast_targets(body: dict, _user=Depends(require_password_changed)):
    """广播进行中实时调整接收设备（跟随教师端设备选择器）。

    body:
      device_ids: [] 为空 → "all" 模式：所有在线设备接收，未开机设备开机后自动加入；
                  非空 → "selected" 模式：仅列表内设备接收。

    与当前有效目标对比：新增的设备下发 start（并探测能力），移除的设备下发 stop。
    """
    session = _active_session
    if not session:
        return {"ok": False, "error": "no active broadcast"}

    raw_ids = body.get("device_ids") or []
    new_mode = "selected" if raw_ids else "all"

    old_targets = set(_compute_effective_targets(session))

    if new_mode == "all":
        session.all_mode_excluded_device_ids = await _load_bigscreen_device_ids()
    session.target_mode = new_mode
    session.target_device_ids = list(raw_ids) if new_mode == "selected" else []

    new_targets = set(_compute_effective_targets(session))
    added = sorted(new_targets - old_targets)
    removed = sorted(old_targets - new_targets)

    # 先通知被移除的设备停止接收（关掉投屏覆盖层）
    if removed:
        stop_msg = {
            "type": "command",
            "module": "screenbroadcast",
            "action": "stop",
            "data": {"session_id": session.session_id},
        }
        await device_hub.send_to_devices(removed, stop_msg)

    # 同步 pump：移除的销毁、新增的创建
    _ensure_pumps(session)

    # 给新增设备下发 start 并探测 v2/v3 能力（pump 已由上一步创建）
    if added and _active_session is session:
        await _notify_start(session, added)
        if _active_session is session:
            _recompute_capabilities(session)
    if _active_session is session:
        await emit_stream_demand_if_changed(session)

    eff_count = len(_compute_effective_targets(session)) if _active_session is session else 0
    _logger.info(
        "broadcast targets updated: session=%s mode=%s effective=%d (+%d/-%d)",
        session.session_id, new_mode, eff_count, len(added), len(removed),
    )
    return {
        "ok": True,
        "target_mode": new_mode,
        "target_count": eff_count,
        "added": len(added),
        "removed": len(removed),
    }


@router.get("/status")
async def get_broadcast_status(_user=Depends(require_password_changed)):
    """查询当前广播状态。"""
    if not _active_session:
        return {"ok": True, "active": False}
    pumps = _active_session.pumps
    now = time.time()
    effective_targets = _compute_effective_targets(_active_session)
    source_received_at = _optional_number(_active_session.source_stats.get("_received_at"))
    source_stats = {
        key: value
        for key, value in _active_session.source_stats.items()
        if not str(key).startswith("_")
    }
    pump_stats = {
        "total": len(pumps),
        "unhealthy": sum(1 for p in pumps.values() if p.unhealthy),
        "sent_ok": sum(p.sent_ok for p in pumps.values()),
        "dropped": sum(p.dropped for p in pumps.values()),
        "send_fps": sum(p.send_rate.snapshot() for p in pumps.values()),
    }
    return {
        "ok": True,
        "active": True,
        "session_id": _active_session.session_id,
        "source_type": _active_session.source_type,
        "source_stream_mode": _active_session.source_stream_mode,
        "source_device_id": _active_session.source_device_id,
        "target_mode": _active_session.target_mode,
        "target_count": len(effective_targets),
        "configured_target_device_ids": list(_active_session.target_device_ids),
        "effective_target_device_ids": sorted(effective_targets),
        "mode": _active_session.mode,
        "lock_input": _active_session.lock_input,
        "quality": _active_session.quality,
        "fps": _active_session.fps,
        "max_width": _active_session.max_width,
        "max_height": _active_session.max_height,
        "started_at": _active_session.started_at,
        "has_frame": _active_session.latest_frame is not None,
        "frame_seq": _active_session.frame_seq,
        "pumps": pump_stats,
        "source_stats": source_stats,
        "source_telemetry_updated_at": source_received_at,
        "source_telemetry_age_ms": (
            max(0.0, (now - source_received_at) * 1000.0)
            if source_received_at is not None
            else None
        ),
        "devices": _device_performance_rows(_active_session, now=now),
        "ingress_fps": _active_session.ingress_rate.snapshot(),
        "ingress_fps_1s": _active_session.ingress_rate_1s.snapshot(),
        "ingress_fps_by_stream": _ingress_by_stream(_active_session),
        "ingress_fps_1s_by_stream": _ingress_by_stream(
            _active_session, one_second=True,
        ),
    }


@router.post("/control")
async def broadcast_control(body: dict, _user=Depends(require_password_changed)):
    """
    向学生端发送显示控制指令。

    body:
      action: "set_mode"
      value:  "fullscreen" | "windowed"
    """
    if not _active_session:
        return {"ok": False, "error": "no active broadcast"}

    ctrl_action = body.get("action", "")
    ctrl_value = body.get("value")

    # set_params 更新 session；学生 v3 会话还会将实时编码参数下发给源发布端。
    if ctrl_action == "set_params":
        result = await update_session_params(
            quality=body.get("quality"),
            fps=body.get("fps"),
            bitrate_kbps=body.get("bitrate_kbps"),
        )
        session = _active_session
        if session and session.source_type == "student" and session.source_device_id:
            publisher_params = {}
            if body.get("fps") is not None:
                publisher_params["fps"] = session.fps
            if body.get("bitrate_kbps") is not None:
                publisher_params["bitrate_kbps"] = session.bitrate_kbps
            if publisher_params:
                await device_hub.send_to_device_nowait(session.source_device_id, {
                    "type": "command",
                    "module": "screenbroadcast_publish",
                    "action": "set_params",
                    "data": publisher_params,
                })
        return result
    if ctrl_action == "pause":
        await update_session_params(paused=True)
        # 通知学生显示"已暂停"占位
        msg = {
            "type": "command",
            "module": "screenbroadcast",
            "action": "display_control",
            "data": {
                "session_id": _active_session.session_id,
                "action": "set_paused", "value": True,
            },
        }
        await device_hub.send_to_devices(_compute_effective_targets(_active_session), msg)
        return {"ok": True, "action": "pause"}
    if ctrl_action == "resume":
        await update_session_params(paused=False)
        msg = {
            "type": "command",
            "module": "screenbroadcast",
            "action": "display_control",
            "data": {
                "session_id": _active_session.session_id,
                "action": "set_paused", "value": False,
            },
        }
        await device_hub.send_to_devices(_compute_effective_targets(_active_session), msg)
        return {"ok": True, "action": "resume"}

    # set_mode 既可以整班也可以单台 (body.target_ids)
    if ctrl_action == "set_mode" and ctrl_value in ("fullscreen", "windowed"):
        session = _active_session
        async with session.mode_effect_lock:
            if _active_session is not session:
                return {"ok": False, "error": "broadcast session changed", "failed_ids": []}
            session.mode_epoch += 1
            transaction_epoch = session.mode_epoch
            token = capture_active_session_token()
            old_mode = session.mode
            target_ids = body.get("target_ids")
            scoped = bool(target_ids)
            if not target_ids:
                # 整班切, 持久化到 session (供迟到学生 auto_sync 使用)
                session.mode = str(ctrl_value)
                target_ids = _compute_effective_targets(session)
            msg = {
                "type": "command",
                "module": "screenbroadcast",
                "action": "display_control",
                "data": {
                    "session_id": session.session_id,
                    "action": "set_mode", "value": ctrl_value,
                },
            }
            results = await device_hub.send_to_devices(list(target_ids), msg)
            failed_ids = sorted(did for did in target_ids if not results.get(did, False))
            succeeded_ids = sorted(did for did in target_ids if results.get(did, False))
            if (
                token is None
                or not _matches_active_session(token)
                or session.mode_epoch != transaction_epoch
            ):
                return {"ok": False, "error": "broadcast session changed", "failed_ids": failed_ids}
            compensation_results = {}
            if failed_ids and not scoped:
                session.mode = old_mode
                if succeeded_ids and _matches_active_session(token):
                    compensation_results = await device_hub.send_to_devices(succeeded_ids, {
                        "type": "command",
                        "module": "screenbroadcast",
                        "action": "display_control",
                        "data": {
                            "session_id": session.session_id,
                            "action": "set_mode", "value": old_mode,
                        },
                    })
        actor = (
            str(_user.get("username") or _user.get("id") or "unknown")
            if isinstance(_user, dict)
            else str(getattr(_user, "username", None) or getattr(_user, "id", None) or "unknown")
        )
        _logger.info(
            "broadcast set_mode=%s targets=%d actor=%s scoped=%s",
            ctrl_value, len(target_ids), actor, scoped,
        )
        return {
            "ok": not failed_ids,
            "partial": bool(failed_ids and succeeded_ids),
            "action": "set_mode", "value": ctrl_value,
            "send_results": results, "failed_ids": failed_ids,
            "compensation_results": compensation_results,
        }

    return {"ok": False, "error": f"unknown control action: {ctrl_action}"}


@router.post("/encoder-event")
async def report_encoder_event(body: dict, _user=Depends(require_password_changed)):
    """教师端上报 WebCodecs 编码器状态变化(降级/恢复),仅记服务端日志留痕。

    WebCodecs 硬件 H.264 编码器在广播控制页切到后台时会被浏览器回收
    (`QuotaExceededError: Codec reclaimed due to inactivity`),教师端据此
    降级(软件 H.264 → 兜底 MJPEG);这类降级是纯前端事件,服务端此前完全
    看不到,导致"选 H.264 却全班 MJPEG/卡"极难诊断。此端点把这些事件落到
    服务端日志,便于事后一眼定位。只记日志,不改任何广播状态。
    """
    event = str(body.get("event", "") or "")[:64]
    detail = body.get("detail")
    if isinstance(detail, dict):
        # 只保留浅层、有界的键值,避免超大/异常 payload 撑爆日志
        detail = {str(k)[:32]: str(v)[:200] for k, v in list(detail.items())[:10]}
    sid = _active_session.session_id if _active_session else ""
    if any(t in event for t in ("degrad", "error", "fail")):
        _logger.warning("broadcast encoder event: session=%s event=%s detail=%s",
                        sid, event, detail)
    else:
        _logger.info("broadcast encoder event: session=%s event=%s detail=%s",
                     sid, event, detail)
    return {"ok": True, "event": event}


@router.post("/keyframe")
async def request_keyframe(_user=Depends(require_password_changed)):
    """手动触发关键帧请求 (诊断用 / 学生卡花时调用)。"""
    if not _active_session:
        return {"ok": False, "error": "no active broadcast"}
    ok = await request_keyframe_from_source(reason="manual")
    return {"ok": ok}


@router.get("/latest-frame")
async def get_latest_frame(_user=Depends(require_password_changed)):
    """获取最新缓存帧（供调试或迟到加入）。"""
    if not _active_session or not _active_session.latest_frame:
        return {"ok": False, "error": "no frame available"}
    return {"ok": True, "frame": _active_session.latest_frame}


@router.post("/student-present/start")
async def student_present_v3_start(body: dict, _user=Depends(require_password_changed)):
    """学生投屏 (v3 二进制管道): 源端编一次 → pump 零转码扇出。

    源端不支持 publish_v3(老客户端/无 PyAV)→ 返回 publisher_unavailable,
    前端回退旧 aiortc WebRTC 路径。
    """
    global _active_session
    source = str(body.get("source_device_id", "") or "").strip()
    if not source:
        return {"ok": False, "error": "missing source_device_id"}
    raw_ids = [d for d in (body.get("target_device_ids") or []) if d != source]

    import uuid
    session_id = str(uuid.uuid4())[:8]
    fps = max(1, min(60, int(body.get("fps", 12) or 12)))
    quality = max(20, min(90, int(body.get("quality", 60) or 60)))
    max_width = max(320, min(1920, int(body.get("max_width", 1280) or 1280)))
    max_height = max(180, min(1080, int(body.get("max_height", 720) or 720)))
    bitrate_kbps = max(300, min(20000, int(body.get("bitrate_kbps", 2000) or 2000)))
    mode = str(body.get("mode", "fullscreen") or "fullscreen")
    if mode not in ("fullscreen", "windowed"):
        mode = "fullscreen"
    lock_input = bool(body.get("lock_input", False))
    if _active_session:
        await _stop_broadcast_internal()

    # 源显示名:优先用 WebUI 传来的 source_label(如 "PC-01/张三"),缺省回退设备名 ——
    # 接收端窗口标题据此显示 "xxx的屏幕广播"。
    source_label = str(body.get("source_label", "") or "").strip()
    if not source_label:
        try:
            from ..db import crud as _crud
            dev = _crud.get_device(source)
            if dev is not None:
                source_label = str(getattr(dev, "name", "") or "").strip()
        except Exception:
            source_label = ""

    student_target_mode = "selected" if raw_ids else "all"
    all_mode_excluded = (
        await _load_bigscreen_device_ids()
        if student_target_mode == "all" else set()
    )
    _active_session = BroadcastSession(
        session_id=session_id,
        started_at=time.time(),
        source_type="student",
        source_device_id=source,
        source_stream_mode=normalize_source_stream_mode(body.get("source_stream_mode")),
        source_label=source_label,
        quality=quality,
        fps=fps,
        bitrate_kbps=bitrate_kbps,
        max_width=max_width,
        max_height=max_height,
        target_mode=student_target_mode,
        target_device_ids=list(raw_ids),
        mode=mode,
        lock_input=lock_input,
        codec="h264",
        all_mode_excluded_device_ids=all_mode_excluded,
    )
    provisional_session = _active_session
    _ensure_pumps(provisional_session)
    start_targets = _compute_effective_targets(provisional_session)
    active_token = capture_active_session_token()
    await _notify_start(
        provisional_session, start_targets, active_token=active_token,
    )
    if _active_session is not provisional_session:
        await _shutdown_all_pumps(provisional_session)
        if start_targets:
            await device_hub.send_to_devices(start_targets, {
                "type": "command",
                "module": "screenbroadcast",
                "action": "stop",
                "data": {"session_id": session_id},
            })
        return {"ok": False, "error": "broadcast cancelled during startup"}
    _recompute_capabilities(provisional_session)
    initial_demand_model = current_stream_demand(provisional_session)
    initial_stream_demand = initial_demand_model.as_payload(force_keyframe=True)
    _record_initial_student_demand(provisional_session, initial_demand_model)

    resp = await device_hub.request_device(source, {
        "type": "command", "module": "screenbroadcast_publish",
        "action": "publish_v3",
        "data": {
            "session_id": session_id,
            "source_stream_mode": provisional_session.source_stream_mode,
            "hw_encode": (
                "auto"
                if provisional_session.source_stream_mode == "primary_preferred"
                else "off"
            ),
            "fps": fps,
            "max_width": max_width,
            "max_height": max_height,
            "quality": quality,
            "bitrate_kbps": bitrate_kbps,
            "mode": mode,
            "lock_input": lock_input,
            "notify_source": bool(body.get("notify_source", True)),
            "stream_demand": initial_stream_demand,
        },
    }, timeout=5.0)
    if not (isinstance(resp, dict) and resp.get("ok") and resp.get("mode") == "v3"):
        detail = (resp or {}).get("error", "") if isinstance(resp, dict) else "no response"
        if _active_session is provisional_session:
            _active_session = None
        await _shutdown_all_pumps(provisional_session)
        if start_targets:
            await device_hub.send_to_devices(start_targets, {
                "type": "command",
                "module": "screenbroadcast",
                "action": "stop",
                "data": {"session_id": session_id},
            })
        return {"ok": False, "error": "publisher_unavailable", "detail": detail}
    if _active_session is not provisional_session:
        await device_hub.send_to_device_nowait(source, {
            "type": "command",
            "module": "screenbroadcast_publish",
            "action": "stop",
            "data": {"session_id": session_id},
        })
        if start_targets:
            await device_hub.send_to_devices(start_targets, {
                "type": "command",
                "module": "screenbroadcast",
                "action": "stop",
                "data": {"session_id": session_id},
            })
        await _shutdown_all_pumps(provisional_session)
        return {"ok": False, "error": "broadcast cancelled during startup"}

    _maybe_request_keyframe("present_start")
    _start_source_refresh(provisional_session)
    _logger.info("student-present v3 started: session=%s source=%s targets=%d",
                 session_id, source, len(start_targets))
    return {"ok": True, "session_id": session_id, "transport": "v3",
            "source_device_id": source, "target_count": len(start_targets),
            "all_v3_capable": provisional_session.all_v3_capable,
            "stream_demand": current_stream_demand(provisional_session).as_payload(
                force_keyframe=True,
            )}


@router.post("/student-present/stop")
async def student_present_v3_stop(_user=Depends(require_password_changed)):
    """停止学生投屏 (v3 管道)。"""
    session = _active_session
    if not session or session.source_type != "student":
        return {"ok": True, "message": "no active student-present"}
    result = await _stop_broadcast_internal()
    return {"ok": True, **result}


# ── 内部函数 ──


async def _stop_broadcast_internal(reason: str = "") -> dict:
    """停止广播并通知所有学生。

    reason 非空时，会额外给仍存活的教师源 admin WS 推一条 broadcast_ended，
    让 WebUI 能感知"服务端已结束广播"并复位界面 —— 否则会停在"投屏中"的假象
    （教师手动点停止时 reason 留空，WebUI 自己已经在 cleanup，无需再推）。
    """
    global _active_session
    if not _active_session:
        return {"message": "no active broadcast"}

    # 先原子性清空全局引用：避免 "await send_to_devices 期间离线设备上线"
    # 竞态——此时 auto_sync 的 _sync_screenbroadcast 仍会看到活跃会话而误下发 start。
    session = _active_session
    _active_session = None

    session_id = session.session_id

    # 通知教师源（若仍连着）：服务端已结束本场广播，请复位 UI。
    if reason and session.source_ws is not None:
        try:
            await session.source_ws.send_json({
                "type": "broadcast_ended",
                "session_id": session_id,
                "reason": reason,
            })
        except Exception:
            pass
    if session.source_type == "student" and session.source_device_id:
        try:
            await device_hub.send_to_device(session.source_device_id, {
                "type": "command", "module": "screenbroadcast_publish",
                "action": "stop", "data": {"session_id": session_id},
            })
        except Exception:
            pass
    # "all" 模式下 target_device_ids 为空 —— 须按"建过 pump 的设备 ∪ 当前有效在线目标"
    # 来通知停止，否则全员投屏时没人收到 stop。
    device_ids = sorted(set(session.pumps.keys()) | set(_compute_effective_targets(session)))

    msg = {
        "type": "command",
        "module": "screenbroadcast",
        "action": "stop",
        "data": {"session_id": session_id},
    }

    results = await device_hub.send_to_devices(device_ids, msg)

    # 优雅关闭所有 pump
    await _shutdown_all_pumps(session)

    _logger.info("broadcast stopped: session=%s", session_id)
    return {"session_id": session_id, "notified": len(device_ids), "send_results": results}


# ── 帧分发入口 ──
#
# 由 server/app.py 的 websocket 处理函数在收到教师 broadcast_frame 时调用。
# 实际发送由 per-device pump 异步执行；此函数本身只做轻量的入队操作。


def _bind_or_validate_source_ws(session: BroadcastSession, source_ws) -> bool:
    """Bind an admin source once; only rebind after the owner disconnects."""
    if source_ws is None:
        return True
    if session.source_ws is None:
        first_owner = not session.source_owner_ever_bound
        session.source_ws = source_ws
        session.source_owner_epoch += 1
        session.source_owner_ever_bound = True
        session.demand_in_flight_token = None
        if (
            first_owner
            and session.initial_teacher_demand_version > 0
            and session.initial_teacher_demand_version == session.demand_version
        ):
            # The REST start response delivered this exact demand before the
            # first frame. Adopt it for the first WS owner without duplicating.
            demand = session.desired_stream_demand or current_stream_demand(session)
            _set_desired_stream_demand(session, demand)
            session.delivered_stream_demand_token = _demand_token(session, demand)
            session.initial_teacher_demand_version = 0
        else:
            session.initial_teacher_demand_version = 0
            # Every rebind is a new owner generation and must receive current
            # demand even when its value is unchanged.
            asyncio.get_running_loop().create_task(
                emit_stream_demand_if_changed(session),
            )
        return True
    return session.source_ws is source_ws


def _frame_matches_session(session: BroadcastSession, frame: dict) -> bool:
    incoming = str(frame.get("session_id", "") or "")
    return not incoming or incoming == session.session_id


async def broadcast_frame_to_clients(frame_data: dict, source_ws=None) -> int:
    """
    提交一帧到所有学生的 per-device pump。

    立即返回；真正的发送由各 pump 的常驻 task 异步完成。
    单个慢设备只会让自己丢帧，不会阻塞其他设备。

    接收端健康仅影响自己的 route；服务端不因慢接收端改写来源配置。
    """
    if not _active_session:
        return 0

    session = _active_session
    if not _frame_matches_session(session, frame_data):
        return 0
    if not _bind_or_validate_source_ws(session, source_ws):
        _logger.warning(
            "rejecting JSON broadcast frame from non-owner source session=%s",
            session.session_id,
        )
        return 0

    # 注入帧序号（用于客户端按序丢弃过期帧）
    session.frame_seq += 1
    frame_data = dict(frame_data)
    frame_data["stream_id"] = normalize_stream_id(
        frame_data.get("stream_id"),
        codec=str(frame_data.get("codec", "mjpeg") or "mjpeg"),
    )
    session.last_frame_ts = time.time()
    _mark_ingress(session, frame_data["stream_id"])
    frame_data["seq"] = session.frame_seq
    frame_data["ts_ms"] = int(time.time() * 1000)

    session.latest_frame = frame_data

    # 若有 v1 旧客户端 → 在分发前把 v2 tile 应用到 server-side mosaic
    if frame_data.get("frame_v2") and any(
        not p.supports_v2 for p in session.pumps.values()
    ):
        _apply_v2_tiles_to_session(session, frame_data)

    # 计算当前有效在线目标（"all" 模式含广播开始后才上线/开机的设备）；
    # 设备掉线、重连、被勾选/取消勾选都会在此自然反映。
    targets = _compute_effective_targets(session)
    if not targets:
        return 0

    # 按需懒同步 pump（开销很小：dict 比较）
    pumps = session.pumps
    need_resync = (len(pumps) != len(targets)
                   or any(did not in pumps for did in targets))
    if need_resync:
        _ensure_pumps(session, targets)

    submitted = 0
    for did in targets:
        pump = session.pumps.get(did)
        if pump is None:
            continue
        pump.submit(frame_data)
        submitted += 1

    return submitted


async def broadcast_binary_frame_to_clients(
    header: dict, payload: bytes, source_ws=None,
) -> int:
    """
    二进制帧入口 (教师 WebUI → 服务端 admin WS, BCFR magic)。

    - header 含 codec / key / w / h / ts 等
    - payload 是 NALU / 压缩字节
    - 服务端注入 seq 与 session_id 后透传给所有学生 pump
    - 不支持 v3 的学生 pump 会直接跳过 (没有 H.264 → JPEG 的转码路径,
      session 启动时已校验所有学生 v3 能力, 教师 UI 应据此关闭硬编码模式)
    """
    if not _active_session:
        return 0
    session = _active_session
    if not _frame_matches_session(session, header):
        return 0
    if not _bind_or_validate_source_ws(session, source_ws):
        _logger.warning(
            "rejecting binary broadcast frame from non-owner source session=%s",
            session.session_id,
        )
        return 0
    session.frame_seq += 1
    session.codec = str(header.get("codec", "h264"))

    full_header = dict(header)
    full_header["stream_id"] = normalize_stream_id(
        header.get("stream_id"),
        codec=str(header.get("codec", "h264") or "h264"),
    )
    session.last_frame_ts = time.time()
    _mark_ingress(session, full_header["stream_id"])
    full_header["type"] = "broadcast_frame"
    full_header["seq"] = session.frame_seq
    full_header["ts"] = int(time.time() * 1000)
    full_header["session_id"] = session.session_id
    # 不在 session.latest_frame 缓存二进制帧 (体积大, 用关键帧请求重发更省)

    return await _submit_binary_to_pumps(session, full_header, payload)


async def _submit_binary_to_pumps(session: "BroadcastSession",
                                  full_header: dict, payload: bytes) -> int:
    """把已构建好 header(含 type/seq/ts/session_id)的二进制帧扇出到该 session 的
    所有 per-device pump。教师 admin WS 二进制帧与学生设备源二进制帧共用此逻辑
    (仅上游构建 full_header 的方式不同)。"""
    targets = _compute_effective_targets(session)
    if not targets:
        return 0

    pumps = session.pumps
    need_resync = (len(pumps) != len(targets)
                   or any(did not in pumps for did in targets))
    if need_resync:
        _ensure_pumps(session, targets)

    codec = str(full_header.get("codec", "h264") or "h264")
    json_frame = None

    def _tiles_as_json_frame() -> dict:
        """老客户端回退: 二进制 tile → v2 JSON 帧。整场每帧只构建一次(闭包缓存),
        避免旧版"每设备重复 base64+json"的 O(N) 序列化。"""
        nonlocal json_frame
        if json_frame is None:
            tiles_json, off = [], 0
            for t in full_header.get("tiles") or []:
                ln = int(t.get("len", 0) or 0)
                idx = int(t.get("i", -1))
                tiles_json.append({
                    "i": idx,
                    "b64": _b64.b64encode(payload[off:off + ln]).decode("ascii"),
                })
                off += ln
            json_frame = {
                "frame_v2": True,
                "full": bool(full_header.get("full")),
                "width": full_header.get("w"),
                "height": full_header.get("h"),
                "grid": full_header.get("grid"),
                "tiles": tiles_json,
                "format": "jpeg",
                "seq": full_header["seq"],
                "ts_ms": full_header["ts"],
            }
        return json_frame

    if codec == "mjpeg_tiles" and any(
            not p.supports_v2 for p in session.pumps.values()):
        # v1-only 老客户端: 维护服务端 mosaic(复用 JSON 路径同一套转码)
        _apply_v2_tiles_to_session(session, _tiles_as_json_frame())

    submitted = 0
    for did in targets:
        pump = session.pumps.get(did)
        if pump is None:
            continue
        if codec == "mjpeg_tiles" and not pump.supports_bin_tiles:
            pump.submit(_tiles_as_json_frame())
        else:
            pump.submit(("__binary__", full_header, payload))
        submitted += 1

    return submitted


# ── 学生投屏「来源预览」订阅者(教师 WebUI admin WS) ─────────────────
# 仅 v3(H.264/VP8)投屏:把源设备推来的编码帧额外复制一份给订阅预览的 admin WS,
# 教师 WebUI 用 WebCodecs 解码显示(与学生看到同帧)。教师广播本身有本地预览,
# 故只在 handle_device_source_frame(学生源)转发,不碰教师广播热路径。
# 每订阅者只保留 1 帧在途(drop-oldest):预览可丢帧,绝不给源帧扇出制造背压。
_preview_subscribers: "Dict[Any, dict]" = {}
# 持有在途发送任务的强引用:否则 create_task 结果可能被 GC 中途取消,
# 让 st["sending"] 永远停在 True → 该订阅者永久收不到后续帧。
_preview_tasks: "set" = set()


def add_preview_subscriber(ws: Any) -> None:
    _preview_subscribers[ws] = {"sending": False}


def remove_preview_subscriber(ws: Any) -> None:
    _preview_subscribers.pop(ws, None)


async def _send_preview_frame(ws: Any, packed: bytes, st: dict) -> None:
    try:
        await ws.send_bytes(packed)
    except Exception:
        _preview_subscribers.pop(ws, None)
    finally:
        st["sending"] = False


def _forward_frame_to_preview(full_header: dict, payload: bytes) -> None:
    """把一帧转发给所有预览订阅者。非阻塞:仅登记 create_task,不 await 实际发送,
    源帧扇出路径永不被预览 WS 的背压拖慢。"""
    if not _preview_subscribers:
        return
    codec = str(full_header.get("codec", "") or "")
    if codec not in ("h264", "vp8"):
        return  # 浏览器 WebCodecs 只解 H.264/VP8;mjpeg_tiles 预览暂不支持
    try:
        from frame_codec import pack_raw_frame
        packed = pack_raw_frame(full_header, payload)
    except Exception:
        return
    for ws, st in list(_preview_subscribers.items()):
        if st.get("sending"):
            continue  # 上一帧还在发 → 丢这帧(预览容忍丢帧,不给源路背压)
        st["sending"] = True
        task = asyncio.create_task(_send_preview_frame(ws, packed, st))
        _preview_tasks.add(task)
        task.add_done_callback(_preview_tasks.discard)


async def handle_device_source_frame(device_id: str, header: dict,
                                     payload: bytes) -> int:
    """学生投屏源设备经 device WS 推来的编码帧 → 全班 pump 扇出。

    信任边界: 只接受当前活跃学生投屏会话的 source_device_id 本人。
    """
    session = _active_session
    if (session is None or session.source_type != "student"
            or session.source_device_id != device_id):
        return 0
    if not _frame_matches_session(session, header):
        return 0
    session.frame_seq += 1
    session.codec = str(header.get("codec", "h264"))
    full_header = dict(header)
    full_header["stream_id"] = normalize_stream_id(
        header.get("stream_id"),
        codec=str(header.get("codec", "h264") or "h264"),
    )
    session.last_frame_ts = time.time()
    _mark_ingress(session, full_header["stream_id"])
    full_header["type"] = "broadcast_frame"
    full_header["seq"] = session.frame_seq
    full_header.setdefault("ts", int(time.time() * 1000))
    full_header["session_id"] = session.session_id
    submitted = await _submit_binary_to_pumps(session, full_header, payload)
    # 源帧扇出后再复制一份给教师预览(登记 create_task,几乎不耗时)。
    _forward_frame_to_preview(full_header, payload)
    return submitted


async def request_keyframe_from_source(
    reason: str = "", *, expected_session: Optional[BroadcastSession] = None,
) -> bool:
    """
    向广播源请求关键帧 (学生掉包/新加入/解码失败时调用)。

    教师源: 通过 admin WS 的源连接发送 JSON 控制消息, 教师 WebUI 收到后强制下一帧 IDR。
    学生源 (设备发布端): 通过 device WS 下发 screenbroadcast_publish/request_keyframe 命令。
    返回是否成功投递。
    """
    session = _active_session
    if session is None or (expected_session is not None and session is not expected_session):
        return False
    if expected_session is not None and session.paused:
        return False
    if session.source_type == "student" and session.source_device_id:
        return await device_hub.send_to_device_nowait(session.source_device_id, {
            "type": "command",
            "module": "screenbroadcast_publish",
            "action": "request_keyframe",
            "data": {"session_id": session.session_id,
                     "reason": reason or "student_request"},
        })
    if session.source_ws is None:
        return False
    try:
        await session.source_ws.send_json({
            "type": "broadcast_keyframe_request",
            "session_id": session.session_id,
            "reason": reason or "student_request",
        })
        return True
    except Exception:
        return False


async def update_session_params(quality: Optional[int] = None,
                                  fps: Optional[int] = None,
                                  bitrate_kbps: Optional[int] = None,
                                  paused: Optional[bool] = None) -> dict:
    """教师热改广播参数 (FPS / 画质 / 暂停)。仅维护 session 状态,
    教师 WebUI 自己已经在本地应用了新参数, 这里主要负责持久化用于
    迟到学生 auto_sync 与诊断面板显示。"""
    session = _active_session
    if session is None:
        return {"ok": False, "error": "no active broadcast"}
    if quality is not None:
        session.quality = max(20, min(90, int(quality)))
    if fps is not None:
        session.fps = max(1, min(60, int(fps)))
    if bitrate_kbps is not None:
        session.bitrate_kbps = max(300, min(20000, int(bitrate_kbps)))
    if paused is not None:
        session.paused = bool(paused)
    await emit_stream_demand_if_changed(session)
    return {
        "ok": True,
        "quality": session.quality,
        "fps": session.fps,
        "bitrate_kbps": session.bitrate_kbps,
        "paused": session.paused,
    }


def _optional_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _device_performance_row(
    session: BroadcastSession, device_id: str, *, now: Optional[float] = None,
) -> dict:
    stats = dict(session.device_stats.get(device_id) or {})
    route = session.device_routes.get(device_id)
    pump = session.pumps.get(device_id)
    capabilities = session.receiver_capabilities.get(device_id)
    pump_stats = None
    if pump is not None:
        try:
            pump_stats = pump.snapshot()
        except Exception:
            pump_stats = None
    queue_depth = _optional_number(stats.get("queue_depth"))
    if queue_depth is None and pump_stats is not None:
        queue_depth = getattr(pump_stats, "queue_depth", None)
    received_at = _optional_number(stats.get("_received_at"))
    observed_at = time.time() if now is None else now
    return {
        "id": device_id,
        "target_fps": session.fps,
        "source_stream_mode": session.source_stream_mode,
        "received_fps": _optional_number(stats.get("received_fps")),
        "received_fps_1s": _optional_number(stats.get("received_fps_1s")),
        "displayed_fps": _optional_number(stats.get("displayed_fps")),
        "displayed_fps_1s": _optional_number(stats.get("displayed_fps_1s")),
        "frame_gap_p95_ms": _optional_number(stats.get("frame_gap_p95_ms")),
        "renderer": str(stats.get("renderer", "") or ""),
        "route": route.route if route is not None else "",
        "queue_depth": queue_depth,
        "frame_age_ms": _optional_number(stats.get("last_frame_age_ms")),
        "telemetry_updated_at": received_at,
        "telemetry_age_ms": (
            max(0.0, (observed_at - received_at) * 1000.0)
            if received_at is not None
            else None
        ),
        "static_mode": bool(
            stats.get("static_mode", False)
            or session.source_stats.get("static_mode", False)
        ),
        "reason": route.reason if route is not None else "",
        "primary_ready": (
            bool(stats.get("primary_ready"))
            if "primary_ready" in stats
            else None
        ),
        "primary_capable": (
            bool(capabilities.supports_h264_software)
            if capabilities is not None else None
        ),
    }


def _device_performance_rows(
    session: BroadcastSession, *, now: Optional[float] = None,
) -> List[dict]:
    device_ids = set(session.device_routes) | set(session.device_stats)
    return [
        _device_performance_row(session, device_id, now=now)
        for device_id in sorted(device_ids)
    ]


def _adaptive_binding(
    session: BroadcastSession,
    device_id: str,
    token: _DeviceAdaptiveToken,
    now: float,
) -> _AdaptiveControllerBinding:
    primary_target_fps = max(1, int(session.fps))
    compat_target_fps = max(1, int(current_stream_demand(session).compat_fps))
    existing = session.adaptive_controllers.get(device_id)
    if (
        isinstance(existing, _AdaptiveControllerBinding)
        and existing.route_state is token.route_state
        and existing.pump is token.pump
        and existing.connection is token.connection
        and existing.route_generation == token.route_generation
        and existing.controller.route == token.route_state.route
        and existing.primary_target_fps == primary_target_fps
        and existing.compat_target_fps == compat_target_fps
    ):
        return existing
    binding = _AdaptiveControllerBinding(
        controller=DeviceAdaptiveController(
            primary_target_fps=primary_target_fps,
            compat_target_fps=compat_target_fps,
            now=now,
            route=token.route_state.route,
        ),
        route_state=token.route_state,
        pump=token.pump,
        connection=token.connection,
        route_generation=token.route_generation,
        primary_target_fps=primary_target_fps,
        compat_target_fps=compat_target_fps,
    )
    session.adaptive_controllers[device_id] = binding
    return binding


async def _emit_adaptive_demand_if_current(token: _DeviceAdaptiveToken) -> None:
    if not _matches_device_adaptive_token(token):
        return
    await emit_stream_demand_if_changed(token.session)


def record_device_stats(
    device_id: str,
    stats: dict,
    *,
    connection: Any = None,
    token: Any = None,
    now: Optional[float] = None,
) -> Optional[dict]:
    """Apply one authenticated, generation-bound receiver health sample."""
    session = _active_session
    if session is None:
        return None
    if str((stats or {}).get("session_id", "") or "") != session.session_id:
        return None
    observation = token or capture_device_adaptive_token(device_id, connection)
    if not _matches_device_adaptive_token(observation):
        return None
    observed_at = time.monotonic() if now is None else float(now)
    binding = _adaptive_binding(session, device_id, observation, observed_at)
    capabilities = session.receiver_capabilities.get(device_id)
    sample = HealthSample(
        received_fps=_optional_number(stats.get("received_fps")),
        displayed_fps=_optional_number(stats.get("displayed_fps")),
        queue_depth=_optional_number(stats.get("queue_depth")),
        frame_age_ms=_optional_number(stats.get("last_frame_age_ms")),
        renderer_error=str(stats.get("renderer_error", "") or ""),
        terminal_renderer_failure=bool(stats.get("renderer_terminal_failure", False)),
        primary_capable=bool(
            capabilities.supports_h264_software
            if capabilities is not None
            else stats.get("primary_capable", False)
        ),
        primary_ready=bool(stats.get("primary_ready", False)),
        static_mode=bool(
            stats.get("static_mode", False)
            or session.source_stats.get("static_mode", False)
        ),
    )
    has_one_second_contract = (
        "received_fps_1s" in stats or "displayed_fps_1s" in stats
    )
    should_observe = (
        session.source_stream_mode != "compat_only"
        and (not has_one_second_contract or stats.get("adaptive_sample") is True)
    )
    decision = binding.controller.observe(sample, observed_at) if should_observe else None
    route = observation.route_state
    if decision is not None and decision.action == "demote":
        route.route = "compat"
        route.reason = decision.reason
        route.changed_at = observed_at
        route.awaiting_primary_key = False
    elif decision is not None and decision.action == "probe_primary":
        route.route = "primary_probe"
        route.reason = decision.reason
        route.changed_at = observed_at
        route.awaiting_primary_key = True
    if decision is not None and decision.action != "hold":
        observation.pump.bind_route_state(route)
        binding.route_generation = int(
            getattr(observation.pump, "route_generation", 0)
        )
        effect_token = capture_device_adaptive_token(
            device_id, observation.connection,
        )
        if effect_token is not None:
            asyncio.get_running_loop().create_task(
                _emit_adaptive_demand_if_current(effect_token),
            )
        _maybe_request_keyframe(decision.reason)

    rec = dict(stats or {})
    rec["_received_at"] = time.time()
    session.device_stats[device_id] = rec
    return _device_performance_row(session, device_id)


def record_source_stats(source_ws: Any, stats: dict) -> bool:
    """Cache stats only from the admin WS that owns the active source session."""
    if not _active_session:
        return False
    if str(stats.get("session_id", "") or "") != _active_session.session_id:
        return False
    if _active_session.source_ws is not source_ws:
        return False
    allowed = (
        "capture_fps", "encode_fps", "capture_fps_1s", "encode_fps_1s",
        "send_fps", "encode_queue_size", "static_mode",
    )
    rec = {key: stats[key] for key in allowed if key in stats}
    rec["_received_at"] = time.time()
    _active_session.source_stats = rec
    session = _active_session
    message = {
        "type": "broadcast_source_telemetry",
        "session_id": session.session_id,
        "target_fps": session.fps,
        "source_stream_mode": session.source_stream_mode,
        "expected_stream_id": expected_source_stream(session.source_stream_mode),
        "capture_fps": rec.get("capture_fps"),
        "encode_fps": rec.get("encode_fps"),
        "capture_fps_1s": rec.get("capture_fps_1s"),
        "encode_fps_1s": rec.get("encode_fps_1s"),
        "ingress_fps": session.ingress_rate.snapshot(),
        "ingress_fps_1s": session.ingress_rate_1s.snapshot(),
        "ingress_fps_by_stream": _ingress_by_stream(session),
        "ingress_fps_1s_by_stream": _ingress_by_stream(session, one_second=True),
        "static_mode": bool(rec.get("static_mode", False)),
    }

    async def _send_if_current() -> None:
        if _active_session is not session or session.source_ws is not source_ws:
            return
        try:
            await source_ws.send_json(message)
        except Exception:
            if _active_session is session and session.source_ws is source_ws:
                session.source_ws = None

    try:
        asyncio.get_running_loop().create_task(_send_if_current())
    except RuntimeError:
        pass
    return True


def record_student_source_stats(
    device_id: str, stats: dict, *, connection: Any = None,
) -> bool:
    """Accept publisher telemetry only from the current student source owner."""
    session = _active_session
    if (
        session is None
        or session.source_type != "student"
        or session.source_device_id != device_id
        or str((stats or {}).get("session_id", "") or "") != session.session_id
        or connection is None
        or device_hub.get_connection(device_id) is not connection
    ):
        return False
    stream_id = normalize_stream_id(
        stats.get("stream_id"),
        codec="mjpeg_tiles" if stats.get("stream_id") == "compat" else "h264",
    )
    if stream_id != expected_source_stream(session.source_stream_mode):
        return False
    allowed = (
        "capture_fps", "encode_fps", "capture_fps_1s", "encode_fps_1s",
        "send_fps", "send_fps_1s", "encode_queue_size", "static_mode",
    )
    rec: Dict[str, Any] = {"stream_id": stream_id}
    for key in allowed:
        if key not in stats:
            continue
        value = stats[key]
        if key == "static_mode":
            rec[key] = bool(value)
        else:
            number = _optional_number(value)
            if number is not None and math.isfinite(number):
                rec[key] = number
    rec["_received_at"] = time.time()
    session.source_stats = rec
    return True
