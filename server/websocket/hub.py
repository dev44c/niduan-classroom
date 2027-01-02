"""WebSocket 连接管理中心"""
import asyncio
import json
import logging
import time
import secrets
from datetime import datetime
from typing import Dict, Optional, Set, List, Any
from dataclasses import dataclass, field

from fastapi import WebSocket

from community_wire import (
    Session as HmacSession,
    wrap_message, unwrap_message,
    seal_command, open_response,
    MessageIntegrityError,
)

from ..license_guard import assert_command_allowed, FeatureBlocked
from frame_codec import seal_enc_frame

_logger = logging.getLogger(__name__)


# 单条 WS 发送的超时。
# 防止 TCP 发送缓冲区满（慢/卡死客户端）把批量发送调用（如广播 stop/control）拖垮。
# 正常网络下 3s 足够；真正卡死的客户端会快速被判失败并注销。
_WS_SEND_TIMEOUT = 3.0

# 判定"已在线连接是否仍存活"的窗口:heartbeat_checker 在 >60s 无心跳时踢连接,
# 故 last_heartbeat 在此窗口内即视为另一台真实在线机器(而非待回收的死 socket)。
_CLONE_LIVE_WINDOW = 60.0

# request_device 响应超时后的僵尸判定窗口:超时本身可能只是客户端处理慢(连接健康),
# 但若整条连接同时 >60s 没有任何入站消息(对齐 heartbeat_checker 的踢线阈值),
# 判定为半死 TCP(客户端断电/拔线,服务端不知情),立即注销——否则后续每个批量请求
# (如规则全量下发)都要在它身上各烧一个完整超时(2026-07-09 加关键词无响应事故)。
_REQUEST_STALE_WINDOW = 60.0


def _gate_outbound(message: dict) -> Optional[str]:
    """命令/同步消息的授权前置检查。

    返回 None 表示放行，返回 feature key 表示被拦截（调用方应丢弃消息）。
    """
    msg_type = message.get("type", "")
    if msg_type not in ("command", "sync"):
        return None
    try:
        assert_command_allowed(message.get("module", ""), message.get("action", ""))
        return None
    except FeatureBlocked as exc:
        return exc.feature


@dataclass(frozen=True)
class GuardedLockReceipt:
    server_instance_id: str
    action_id: str
    status: str
    applied: Optional[bool]
    error_code: str


@dataclass(frozen=True)
class GuardedLockStatus:
    capable: bool = False
    results: tuple[GuardedLockReceipt, ...] = ()
    reported_at: float = 0.0

    @classmethod
    def parse(cls, data):
        # Malformed/oversized reports revoke advertised support, never retain
        # stale capability on a currently connected peer.
        if not isinstance(data, dict) or set(data) != {'capabilities', 'results'}:
            return cls()
        if data['capabilities'] != ['classroom.guarded_lock.v1'] or not isinstance(data['results'], list) or len(data['results']) > 256:
            return cls()
        results = []
        keys = {'server_instance_id','action_id','status','applied','error_code'}
        seen = set()
        for item in data['results']:
            if not isinstance(item, dict) or set(item) != keys:
                return cls()
            if any(not isinstance(item[k], str) or len(item[k]) > 200 for k in keys - {'applied'}):
                return cls()
            if not item['action_id'].strip() or not item['server_instance_id'].strip():
                return cls()
            if item['status'] not in ('pending','confirmed','skipped','failed','unknown'):
                return cls()
            expected = None if item['status']=='unknown' else item['status']=='confirmed'
            if item['applied'] is not expected:
                return cls()
            key = (item['server_instance_id'], item['action_id'])
            if key in seen:
                return cls()
            seen.add(key)
            results.append(GuardedLockReceipt(**item))
        return cls(True, tuple(results), time.monotonic())


@dataclass(frozen=True)
class CurrentRequestResult:
    delivery: str
    response: Optional[dict] = None
    reason: str = ""


@dataclass
class DeviceConnection:
    device_id: str
    websocket: WebSocket
    device_name: str = ""
    ip: str = ""
    os_info: str = ""
    headless: bool = False  # 无人登录(登录屏)的 headless 客户端：只跑看屏/遠控核心模块
    conn_epoch: int = 0     # 单调递增连接代数：每次新 WS 注册递增；原地 update_headless 不递增
    connected_at: float = field(default_factory=time.time)
    last_heartbeat: float = field(default_factory=time.time)
    pending_requests: Dict[str, asyncio.Future] = field(default_factory=dict)
    hmac_session: Optional[HmacSession] = field(default=None, repr=False)
    guarded_lock: GuardedLockStatus = field(default_factory=GuardedLockStatus)


@dataclass
class _DeviceTopologyLane:
    publisher_active: bool = False
    pending: Optional[tuple] = None


class DeviceHub:
    """设备连接管理中心"""

    def __init__(self):
        self.connections: Dict[str, DeviceConnection] = {}
        self._lock = asyncio.Lock()
        self._topology_epochs: Dict[str, int] = {}
        self._conn_epochs: Dict[str, int] = {}
        self._topology_lanes: Dict[str, _DeviceTopologyLane] = {}
        self._subscribers: Set[WebSocket] = set()  # 订阅设备状态变化的管理端
        # 屏幕监看帧订阅者：只有显式 subscribe_screenwatch 的 admin WS 才收高频帧，
        # 避免把大体积帧灌进 Terminal/ClientLogs/fileTransfer 等其它 admin 连接。
        self._frame_subscribers: Set[WebSocket] = set()
        # 连续二进制帧发送超时计数（防瞬时抖动误杀；连续超限后主动关连接触发前端重连）
        self._frame_send_timeouts: Dict[WebSocket, int] = {}
        # 订阅者可见设备集（教师作用域）：ws → frozenset(device_id) 或 None(=admin 全量)。
        # 在 subscribe() 时由路由层算好传入（hub 自身不做 DB 查询，不感知 user）。
        # 快照语义：班级指派/设备归属变化后需重连 admin WS 才生效（与 JWT 刷新一致）。
        self._subscriber_scopes: Dict[WebSocket, Optional[frozenset]] = {}
        # 订阅者用户身份信息：ws -> {"user_id": int|None, "username": str, "role": str}
        # 用于定向推送给特定创建教师/管理员（fail-closed：无身份信息时不推送定向用户事件）。
        self._subscriber_users: Dict[WebSocket, Dict[str, Any]] = {}

    async def register(self, device_id: str, websocket: WebSocket,
                       device_name: str = "", ip: str = "", os_info: str = "",
                       hmac_session: Optional[HmacSession] = None,
                       headless: bool = False) -> DeviceConnection:
        """注册设备连接"""
        async with self._lock:
            old_conn = self.connections.get(device_id)
            conn_epoch = self._conn_epochs.get(device_id, 0) + 1
            self._conn_epochs[device_id] = conn_epoch
            conn = DeviceConnection(
                device_id=device_id,
                websocket=websocket,
                device_name=device_name,
                ip=ip,
                os_info=os_info,
                headless=bool(headless),
                conn_epoch=conn_epoch,
                hmac_session=hmac_session,
            )
            self.connections[device_id] = conn
            lane, publish = self._reserve_topology_publish_locked(
                device_id,
                conn,
                {
                    "type": "device_status",
                    "device_id": device_id,
                    "status": "online",
                    "device_name": device_name,
                    "ip": ip,
                    "headless": bool(headless),
                    "conn_epoch": conn_epoch,
                },
            )

        try:
            if old_conn is not None:
                try:
                    await old_conn.websocket.close(code=1000, reason="new connection")
                except Exception:
                    pass
        finally:
            if publish:
                await self._publish_topology_status(device_id, lane)
        return conn

    async def update_headless(
        self,
        device_id: str,
        headless: bool,
        *,
        expected_connection: Optional[DeviceConnection] = None,
    ) -> bool:
        """原地更新在线设备的 headless（登录屏）态并广播 device_status（不递增 conn_epoch、不断连）。"""
        new_val = bool(headless)
        async with self._lock:
            current = self.connections.get(device_id)
            if current is None:
                return False
            if expected_connection is not None and current is not expected_connection:
                return False
            if current.headless == new_val:
                return False
            current.headless = new_val
            lane, publish = self._reserve_topology_publish_locked(
                device_id,
                current,
                {
                    "type": "device_status",
                    "device_id": device_id,
                    "status": "online",
                    "device_name": current.device_name,
                    "ip": current.ip,
                    "headless": current.headless,
                    "conn_epoch": current.conn_epoch,
                },
            )
        if publish:
            await self._publish_topology_status(device_id, lane)
        return True

    async def unregister(
        self, device_id: str, *, expected_websocket=None,
        expected_connection: Optional[DeviceConnection] = None,
    ) -> Optional[DeviceConnection]:
        """Compare-and-remove one exact connection generation.

        Existing callers may omit both guards for unconditional removal.
        The removed connection is returned; absent/replaced generations return
        ``None``. Socket closure remains the caller's responsibility.
        """
        async with self._lock:
            current = self.connections.get(device_id)
            if current is None:
                return None
            if expected_connection is not None and current is not expected_connection:
                return None
            if expected_websocket is not None and current.websocket is not expected_websocket:
                return None
            removed = self.connections.pop(device_id)
            lane, publish = self._reserve_topology_publish_locked(
                device_id,
                None,
                {
                    "type": "device_status",
                    "device_id": device_id,
                    "status": "offline",
                },
            )

        # No cache callback or subscriber/network await may hold the hub lock.
        try:
            from .handlers import clear_screenwatch_frame_cache
            clear_screenwatch_frame_cache(device_id)
        finally:
            if publish:
                await self._publish_topology_status(device_id, lane)
        return removed

    def _reserve_topology_publish_locked(
        self,
        device_id: str,
        expected_connection: Optional[DeviceConnection],
        message: dict,
    ) -> tuple[_DeviceTopologyLane, bool]:
        epoch = self._topology_epochs.get(device_id, 0) + 1
        self._topology_epochs[device_id] = epoch
        lane = self._topology_lanes.get(device_id)
        if lane is None:
            lane = _DeviceTopologyLane()
            self._topology_lanes[device_id] = lane
        lane.pending = (epoch, expected_connection, message)
        if lane.publisher_active:
            return lane, False
        lane.publisher_active = True
        return lane, True

    async def _publish_topology_status(
        self,
        device_id: str,
        lane: _DeviceTopologyLane,
    ) -> bool:
        """Publish the latest current state through one per-device publisher."""
        published = False
        cancelled_error = None
        try:
            while True:
                async with self._lock:
                    pending = lane.pending
                    if pending is None:
                        lane.publisher_active = False
                        self._topology_lanes.pop(device_id, None)
                        if self.connections.get(device_id) is None:
                            self._topology_epochs.pop(device_id, None)
                        if cancelled_error is not None:
                            raise cancelled_error
                        return published
                    epoch, expected_connection, message = pending
                    is_current = (
                        self._topology_epochs.get(device_id) == epoch
                        and self.connections.get(device_id) is expected_connection
                    )
                if not is_current:
                    async with self._lock:
                        if lane.pending is pending:
                            lane.pending = None
                    continue
                try:
                    await self._notify_subscribers(message)
                except asyncio.CancelledError as exc:
                    cancelled_error = exc
                    async with self._lock:
                        if lane.pending is pending:
                            lane.pending = None
                    continue
                published = True
                async with self._lock:
                    if lane.pending is pending:
                        lane.pending = None
        except BaseException:
            async with self._lock:
                if self._topology_lanes.get(device_id) is lane:
                    lane.publisher_active = False
                    lane.pending = None
                    self._topology_lanes.pop(device_id, None)
                    if self.connections.get(device_id) is None:
                        self._topology_epochs.pop(device_id, None)
            raise

    async def _reap_on_send_timeout(self, device_id: str, conn: "DeviceConnection", *, ctx: str) -> None:
        """WS 发送超时(_WS_SEND_TIMEOUT)的统一处置。

        一次 send 超时**本身不能证明客户端已死**——屏幕广播期间,某台接收端的每连接
        发送缓冲会因广播帧短暂顶满,合法地把这条 send 拖过 _WS_SEND_TIMEOUT。此时若
        直接 unregister,会把一台活着的设备从注册表删掉并给仪表盘推 offline,而 socket
        并没关——客户端毫不知情不会重连,于是**永久假离线**(2026-07-13 学生投屏停止
        撞 volume-lock 状态查询批量 request_device → 7 台假离线事故)。

        因此只有当该连接**同时**心跳过期(> _REQUEST_STALE_WINDOW 无入站消息)才判定
        为真僵尸 TCP,注销并关闭;否则保留连接,仅本次发送失败。判据与 request_device
        的响应超时路径一致。
        """
        idle = time.time() - conn.last_heartbeat
        if idle > _REQUEST_STALE_WINDOW:
            _logger.warning("%s send timeout + stale (%.0fs no inbound), unregistering %s",
                            ctx, idle, device_id)
            await self.unregister(device_id, expected_websocket=conn.websocket)
            try:
                await asyncio.wait_for(
                    conn.websocket.close(code=4002, reason="unresponsive"),
                    timeout=_WS_SEND_TIMEOUT,
                )
            except Exception:
                pass
        else:
            _logger.warning("%s send timeout but heartbeat fresh (%.0fs idle), keeping %s "
                            "online (transient send backpressure, e.g. broadcast)",
                            ctx, idle, device_id)

    def get_connection(self, device_id: str) -> Optional[DeviceConnection]:
        """获取设备连接"""
        return self.connections.get(device_id)

    def detect_clone_collision(
        self, device_id: str, device_name: str, ip: str = "",
    ) -> Optional[DeviceConnection]:
        """检测镜像克隆导致的 device_id 冲突。

        返回已存在的那条连接表示判定为冲突;上层应判定新连入的是"冒名顶替者",
        给它下发 reset_device_id 命令并关闭 ws,保留已在线的那条连接。
        几乎只会发生在学校机房"从一台电脑 Ghost 镜像到多台"的场景。

        两条独立判据,命中任一即冲突:

        1. **异名**: 同 device_id 已有在线连接,且新进来的 device_name 与其
           不一致(大小写/空白归一化后)。

        2. **同名 + 异 IP**: 镜像没改主机名时多台克隆机名字相同,判据 1 会瞎。
           此时若已在线那条连接仍存活(心跳在 ``_CLONE_LIVE_WINDOW`` 内)且来源
           IP 与新连接不同,说明是两台不同物理机在抢同一 device_id。
           同一台机器正常重连用的是同一个 IP,不会误伤。

        信息不足时(任一关键字段为空)保守不判冲突,交给 register() 正常替换。
        """
        conn = self.connections.get(device_id)
        if conn is None:
            return None

        existing_name = (conn.device_name or "").strip()
        incoming_name = (device_name or "").strip()
        if existing_name and incoming_name and existing_name.casefold() != incoming_name.casefold():
            return conn

        existing_ip = (conn.ip or "").strip()
        incoming_ip = (ip or "").strip()
        if (
            existing_ip and incoming_ip and existing_ip != incoming_ip
            and (time.time() - conn.last_heartbeat) < _CLONE_LIVE_WINDOW
        ):
            return conn

        return None

    def get_online_devices(self) -> List[str]:
        """获取所有在线设备ID"""
        return list(self.connections.keys())

    def get_all_connections(self) -> Dict[str, DeviceConnection]:
        """获取所有连接"""
        return self.connections.copy()

    async def send_to_device(self, device_id: str, message: dict) -> bool:
        """发送消息到指定设备（命令/同步走 AES-GCM 加密，控制消息走 HMAC 签名）"""
        blocked = _gate_outbound(message)
        if blocked:
            return False
        conn = self.connections.get(device_id)
        if conn is None:
            return False
        try:
            msg_type = message.get("type", "")
            if msg_type in ("command", "sync") and conn.hmac_session is not None:
                # 加密通道：AES-GCM
                sealed = seal_command(
                    conn.hmac_session,
                    message.get("module", ""),
                    message.get("action", ""),
                    message.get("data", {}),
                    msg_type=msg_type,
                    request_id=message.get("request_id", ""),
                )
                await asyncio.wait_for(conn.websocket.send_bytes(sealed), timeout=_WS_SEND_TIMEOUT)
            elif conn.hmac_session is not None:
                # 控制消息：HMAC 签名
                payload = json.dumps(message, ensure_ascii=False)
                wrapped = wrap_message(conn.hmac_session, payload)
                await asyncio.wait_for(conn.websocket.send_text(wrapped), timeout=_WS_SEND_TIMEOUT)
            else:
                await asyncio.wait_for(conn.websocket.send_json(message), timeout=_WS_SEND_TIMEOUT)
            return True
        except asyncio.TimeoutError:
            # 发送超时:仅在心跳也过期(真僵尸)时才注销,否则保留(见 _reap_on_send_timeout)。
            await self._reap_on_send_timeout(device_id, conn, ctx="send_to_device")
            return False
        except Exception:
            await self.unregister(device_id)
            return False

    async def send_binary_frame_to_device(
        self, device_id: str, header: dict, payload: bytes,
    ) -> bool:
        """向单台设备发送二进制广播帧 (AES-GCM 加密包装)。

        相比 send_to_device:
          - 不走 JSON 序列化 + base64
          - header 含必要元数据 (codec/key/seq/w/h/ts/session_id 等)
          - payload 直接是 NALU / MJPEG 字节流

        仅用于 screenbroadcast 高频帧。失败/无 session 时返回 False, 不触发注销
        (单帧失败正常, 注销会引发雪崩)。
        """
        conn = self.connections.get(device_id)
        if conn is None or conn.hmac_session is None:
            return False
        try:
            sealed = seal_enc_frame(conn.hmac_session.session_key, header, payload)
            await asyncio.wait_for(conn.websocket.send_bytes(sealed), timeout=_WS_SEND_TIMEOUT)
            return True
        except asyncio.TimeoutError:
            # 单帧发送超时同样不足以判死(接收端缓冲被广播帧顶满属正常),
            # 仅在心跳过期时才注销,避免误杀活着的接收端引发雪崩。
            await self._reap_on_send_timeout(device_id, conn, ctx="binary_frame")
            return False
        except Exception:
            return False

    async def send_to_devices(self, device_ids: List[str], message: dict) -> Dict[str, bool]:
        """批量发送消息到多个设备"""
        results = {}
        tasks = []
        for device_id in device_ids:
            tasks.append(self.send_to_device(device_id, message))

        if tasks:
            task_results = await asyncio.gather(*tasks, return_exceptions=True)
            for device_id, result in zip(device_ids, task_results):
                if isinstance(result, Exception):
                    results[device_id] = False
                else:
                    results[device_id] = result

        return results

    async def broadcast(self, message: dict, exclude: Set[str] = None):
        """广播消息到所有设备"""
        exclude = exclude or set()
        device_ids = [d for d in self.connections.keys() if d not in exclude]
        await self.send_to_devices(device_ids, message)

    async def request_current_device(self, device_id: str, message: dict, *,
                                     expected_connection: DeviceConnection,
                                     timeout: float = 10.0) -> CurrentRequestResult:
        """One attempt on an exact connection. Socket entry makes delivery uncertain."""
        conn = expected_connection
        request_id = secrets.token_urlsafe(24)
        message = {**message, "request_id": request_id}
        future = asyncio.get_running_loop().create_future()
        entered = False

        def admitted():
            return (self.connections.get(device_id) is conn and conn.guarded_lock.capable
                    and not _gate_outbound(message))

        if not admitted():
            return CurrentRequestResult("not_sent", reason="connection_unavailable")
        conn.pending_requests[request_id] = future
        async def send():
            nonlocal entered
            if not admitted():
                return
            if conn.hmac_session is not None:
                payload = seal_command(conn.hmac_session, message.get("module", ""),
                    message.get("action", ""), message.get("data", {}),
                    msg_type=message.get("type", "command"), request_id=request_id)
                entered = True
                await conn.websocket.send_bytes(payload)
            else:
                entered = True
                await conn.websocket.send_json(message)
        try:
            await asyncio.wait_for(send(), timeout=_WS_SEND_TIMEOUT)
            if not entered:
                return CurrentRequestResult("not_sent", reason="connection_changed")
            response = await asyncio.wait_for(future, timeout=timeout)
            return CurrentRequestResult("possibly_sent", response=response)
        except asyncio.CancelledError:
            raise
        except Exception:
            return CurrentRequestResult("possibly_sent" if entered else "not_sent", reason="receipt_unavailable")
        finally:
            conn.pending_requests.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def request_device(self, device_id: str, message: dict, timeout: float = 30.0) -> Optional[dict]:
        """向设备发送请求并等待响应（命令/同步走 AES-GCM，控制消息走 HMAC）"""
        blocked = _gate_outbound(message)
        if blocked:
            return {"ok": False, "error": f"feature_not_licensed:{blocked}"}
        conn = self.connections.get(device_id)
        if conn is None:
            return None

        request_id = message.get("request_id")
        if not request_id:
            import uuid
            request_id = str(uuid.uuid4())
            message["request_id"] = request_id

        # 创建 Future 等待响应
        future = asyncio.get_event_loop().create_future()
        conn.pending_requests[request_id] = future

        try:
            # ── 第一段:发送(短超时) ────────────────────────────────
            try:
                msg_type = message.get("type", "")
                if msg_type in ("command", "sync") and conn.hmac_session is not None:
                    sealed = seal_command(
                        conn.hmac_session,
                        message.get("module", ""),
                        message.get("action", ""),
                        message.get("data", {}),
                        msg_type=msg_type,
                        request_id=request_id,
                    )
                    await asyncio.wait_for(conn.websocket.send_bytes(sealed), timeout=_WS_SEND_TIMEOUT)
                elif conn.hmac_session is not None:
                    payload = json.dumps(message, ensure_ascii=False)
                    wrapped = wrap_message(conn.hmac_session, payload)
                    await asyncio.wait_for(conn.websocket.send_text(wrapped), timeout=_WS_SEND_TIMEOUT)
                else:
                    await asyncio.wait_for(conn.websocket.send_json(message), timeout=_WS_SEND_TIMEOUT)
            except asyncio.TimeoutError:
                # 发送超时:与 send_to_device 一致,仅在心跳也过期(真僵尸)时才注销,
                # 否则保留(广播拥塞下的瞬时背压不等于设备离线)。
                await self._reap_on_send_timeout(device_id, conn, ctx="request_device")
                return None
            except Exception:
                return None

            # ── 第二段:等响应 ─────────────────────────────────────
            try:
                return await asyncio.wait_for(future, timeout=timeout)
            except asyncio.TimeoutError:
                # 响应超时 + 整条连接心跳过期 = 半死 TCP(僵尸),立即注销并关闭,
                # 别等 heartbeat_checker 的下个周期——期间的批量请求会逐台烧满超时
                if time.time() - conn.last_heartbeat > _REQUEST_STALE_WINDOW:
                    _logger.warning(
                        "request_device response timeout on stale connection "
                        "(no inbound for %.0fs), unregistering %s",
                        time.time() - conn.last_heartbeat, device_id,
                    )
                    await self.unregister(device_id, expected_websocket=conn.websocket)
                    try:
                        await asyncio.wait_for(
                            conn.websocket.close(code=4002, reason="unresponsive"),
                            timeout=_WS_SEND_TIMEOUT,
                        )
                    except Exception:
                        pass
                return None
            except Exception:
                return None
        finally:
            conn.pending_requests.pop(request_id, None)

    async def send_to_device_nowait(self, device_id: str, message: dict) -> bool:
        """向设备发送命令但不等待响应。适用于结果通过异步事件返回的场景（如文件下发）。

        返回 True 表示发送成功，False 表示设备不在线或发送失败。
        """
        if _gate_outbound(message):
            return False
        conn = self.connections.get(device_id)
        if conn is None:
            return False

        request_id = message.get("request_id")
        if not request_id:
            import uuid
            request_id = str(uuid.uuid4())
            message["request_id"] = request_id

        try:
            msg_type = message.get("type", "")
            if msg_type in ("command", "sync") and conn.hmac_session is not None:
                sealed = seal_command(
                    conn.hmac_session,
                    message.get("module", ""),
                    message.get("action", ""),
                    message.get("data", {}),
                    msg_type=msg_type,
                    request_id=request_id,
                )
                await asyncio.wait_for(conn.websocket.send_bytes(sealed), timeout=_WS_SEND_TIMEOUT)
            elif conn.hmac_session is not None:
                payload = json.dumps(message, ensure_ascii=False)
                wrapped = wrap_message(conn.hmac_session, payload)
                await asyncio.wait_for(conn.websocket.send_text(wrapped), timeout=_WS_SEND_TIMEOUT)
            else:
                await asyncio.wait_for(conn.websocket.send_json(message), timeout=_WS_SEND_TIMEOUT)
            return True
        except asyncio.TimeoutError:
            # 无超时的裸 send 会被背压/僵尸连接无界阻塞——批量下发(如课堂互动
            # poll_start)在它身上耗掉的每一秒都直接从倒计时里扣。判死口径与
            # send_to_device 一致:仅心跳也过期才注销(见 _reap_on_send_timeout)。
            await self._reap_on_send_timeout(device_id, conn, ctx="send_to_device_nowait")
            return False
        except Exception:
            return False

    def handle_response(self, device_id: str, request_id: str, response: dict, *, expected_connection=None):
        """处理设备响应"""
        conn = self.connections.get(device_id)
        if conn and (expected_connection is None or conn is expected_connection) and request_id in conn.pending_requests:
            future = conn.pending_requests[request_id]
            if not future.done():
                future.set_result(response)

    def update_heartbeat(self, device_id: str):
        """更新设备心跳时间"""
        conn = self.connections.get(device_id)
        if conn:
            conn.last_heartbeat = time.time()

    # ===== 管理端订阅 =====

    async def subscribe(
        self,
        websocket: WebSocket,
        allowed_device_ids=None,
        user_info: Optional[Dict[str, Any]] = None,
    ):
        """订阅设备状态变化及定向教师事件。

        allowed_device_ids: None=不过滤（admin）；iterable=仅推送这些设备的
        带 device_id 事件（教师作用域，路由层预先算好）。
        user_info: 可选的管理员/教师身份快照，用于 notify_user_event 定向过滤。
        """
        self._subscribers.add(websocket)
        self._subscriber_scopes[websocket] = (
            None if allowed_device_ids is None else frozenset(str(d) for d in allowed_device_ids)
        )
        if isinstance(user_info, dict):
            self._subscriber_users[websocket] = {
                "user_id": user_info.get("user_id"),
                "username": str(user_info.get("username") or "").strip(),
                "role": str(user_info.get("role") or "").strip().lower(),
            }

    async def unsubscribe(self, websocket: WebSocket) -> bool:
        """取消订阅，返回该连接此前是否订阅了屏幕监看帧。"""
        was_frame_sub = websocket in self._frame_subscribers
        self._subscribers.discard(websocket)
        self._frame_subscribers.discard(websocket)
        self._frame_send_timeouts.pop(websocket, None)
        self._subscriber_scopes.pop(websocket, None)
        self._subscriber_users.pop(websocket, None)
        return was_frame_sub

    def _scope_allows(self, websocket: WebSocket, device_id: str) -> bool:
        """该订阅者是否可见此设备（无 device_id 的消息一律可见）。"""
        if not device_id:
            return True
        scope = self._subscriber_scopes.get(websocket)
        return scope is None or device_id in scope

    # ===== 屏幕监看帧订阅 =====

    def subscribe_frames(self, websocket: WebSocket):
        """登记为屏幕监看帧订阅者（只有这些连接才会收到二进制帧）。"""
        self._frame_subscribers.add(websocket)
        self._frame_send_timeouts.pop(websocket, None)

    def unsubscribe_frames(self, websocket: WebSocket) -> bool:
        """取消屏幕监看帧订阅，返回该连接此前是否在订阅集合中。"""
        was_sub = websocket in self._frame_subscribers
        self._frame_subscribers.discard(websocket)
        self._frame_send_timeouts.pop(websocket, None)
        return was_sub

    def has_frame_subscribers(self) -> bool:
        return len(self._frame_subscribers) > 0

    async def notify_frame_subscribers_binary(self, data: bytes, device_id: str = ""):
        """把同一份二进制帧 send_bytes 给所有帧订阅者（只序列化一次）。

        与 _notify_subscribers 一样用快照迭代，避免 await 期间集合被改动。
        device_id 非空时按订阅者作用域过滤（教师收不到他班设备的帧）。
        为单连接发送加短超时并并发扇出，防止单个慢速管理端阻塞全部屏幕帧；
        连续超时剔除时主动关闭该连接促使前端重连恢复，若无剩余订阅者则调度空闲停流。
        """
        if not self._frame_subscribers:
            return
        targets = [
            ws for ws in list(self._frame_subscribers)
            if self._scope_allows(ws, device_id)
        ]
        if not targets:
            return

        async def _send_one(ws: WebSocket):
            try:
                await asyncio.wait_for(ws.send_bytes(data), timeout=2.0)
                self._frame_send_timeouts.pop(ws, None)
                return None
            except asyncio.TimeoutError:
                strikes = self._frame_send_timeouts.get(ws, 0) + 1
                self._frame_send_timeouts[ws] = strikes
                if strikes >= 2:
                    return (ws, "timeout")
                return None
            except Exception:
                return (ws, "error")

        if len(targets) == 1:
            results = [await _send_one(targets[0])]
        else:
            results = await asyncio.gather(*(_send_one(ws) for ws in targets))

        removed_any = False
        to_close: List[WebSocket] = []
        for item in results:
            if item is None:
                continue
            ws, reason = item
            if ws in self._frame_subscribers:
                removed_any = True
            self._frame_subscribers.discard(ws)
            self._frame_send_timeouts.pop(ws, None)
            if ws not in self._subscribers:
                self._subscriber_scopes.pop(ws, None)
                self._subscriber_users.pop(ws, None)
            if reason == "timeout":
                to_close.append(ws)

        for ws in to_close:
            try:
                await asyncio.wait_for(
                    ws.close(code=4008, reason="Screenwatch frame send timeout"),
                    timeout=1.0,
                )
            except Exception:
                pass

        if removed_any and not self._frame_subscribers:
            try:
                from .handlers import schedule_idle_screenwatch_cleanup
                schedule_idle_screenwatch_cleanup()
            except Exception:
                pass

    async def _notify_subscribers(self, message: dict):
        """通知所有订阅者

        用快照迭代：每个 await ws.send_json 都会让出控制权，期间若有
        admin WS subscribe/unsubscribe 或其他协程再次调用本方法并修改
        _subscribers，直接 `for ws in self._subscribers` 会触发
        RuntimeError("Set changed size during iteration")。

        带 device_id 的事件按订阅者作用域过滤（教师只收本班设备的状态）。
        """
        dead_subs = []
        subs_snapshot = list(self._subscribers)
        device_id = str(message.get("device_id", "") or "")
        for ws in subs_snapshot:
            if not self._scope_allows(ws, device_id):
                continue
            try:
                await ws.send_json(message)
            except Exception:
                dead_subs.append(ws)

        for ws in dead_subs:
            self._subscribers.discard(ws)
            if ws not in self._frame_subscribers:
                self._subscriber_scopes.pop(ws, None)
                self._subscriber_users.pop(ws, None)

    async def notify_user_event(
        self,
        message: dict,
        *,
        target_username: str = "",
        target_user_id: Optional[int] = None,
        include_admins: bool = True,
    ) -> int:
        """向特定创建教师（及可选管理员）的管理端 WS 连接定向推送事件（fail-closed）。"""
        want_user = str(target_username or "").strip()
        want_uid: Optional[int] = None
        if target_user_id is not None:
            try:
                want_uid = int(target_user_id)
            except (TypeError, ValueError):
                want_uid = None

        dead_subs = []
        sent = 0
        for ws in list(self._subscribers):
            uinfo = self._subscriber_users.get(ws)
            if not uinfo:
                continue
            role = str(uinfo.get("role") or "").lower()
            allowed = False
            if include_admins and role == "admin":
                allowed = True
            elif want_user and str(uinfo.get("username") or "") == want_user:
                sub_uid = uinfo.get("user_id")
                if want_uid is not None and sub_uid is not None:
                    try:
                        allowed = int(sub_uid) == want_uid
                    except (TypeError, ValueError):
                        allowed = False
            if not allowed:
                continue
            try:
                await ws.send_json(message)
                sent += 1
            except Exception:
                dead_subs.append(ws)

        for ws in dead_subs:
            self._subscribers.discard(ws)
            if ws not in self._frame_subscribers:
                self._subscriber_scopes.pop(ws, None)
                self._subscriber_users.pop(ws, None)
        return sent


# 全局单例
device_hub = DeviceHub()
