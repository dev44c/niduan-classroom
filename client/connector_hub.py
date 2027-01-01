"""
ConnectorHub —— 多连接管理器。

学生客户端可能同时连接到 1) 远程云端服务器 和 2) 本地老师机服务端。
本类对外暴露与单个 ServerConnector 兼容的接口：
    - send_sync / request_sync / report_status / report_config
    - register_handler / register_status_provider
传统发送 API 会"扇出"到当前注册的所有连接器；
bind_origin/request_bound 提供显式绑定、无回退的定向请求。
入站消息处理器和状态提供者在新连接器加入时会自动重放注册。

阶段 4 (feature_lock) 会进一步利用 connector.origin 字段
判断命令来自 remote 还是 local，以实现互斥。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional
from .targeted_transport import BindingUnavailable, ChannelBinding, failure

logger = logging.getLogger("client.connector_hub")


@dataclass(frozen=True, eq=False)
class OriginBinding:
    origin: str
    generation: int
    _hub: object = field(repr=False)
    _connector: object = field(repr=False)
    _channel: ChannelBinding = field(repr=False)
    _registration: object = field(repr=False)
    _released: threading.Event = field(default_factory=threading.Event, repr=False)


class ConnectorHub:
    def __init__(self):
        self._connectors: List = []
        self._handlers: Dict[str, Callable] = {}
        self._binary_handlers: Dict[str, Callable] = {}
        self._status_providers: Dict[str, Callable] = {}
        self._on_connected_cb: Optional[Callable] = None
        self._on_disconnected_cb: Optional[Callable] = None
        self._on_error_cb: Optional[Callable[[str], None]] = None
        self._lock = threading.RLock()
        self._registrations: dict[int, object] = {}
        self._origin_status_providers = {}

    # ---- 注册 ----
    def add(self, connector) -> None:
        with self._lock:
            if connector in self._connectors:
                return
            for msg_type, handler in self._handlers.items():
                connector.register_handler(msg_type, self._inbound(connector, handler))
            for module, bhandler in self._binary_handlers.items():
                try:
                    connector.register_binary_frame_handler(module, bhandler)
                except AttributeError:
                    # 老 connector 无此方法; 跳过
                    pass
            for module, provider in self._status_providers.items():
                connector.register_status_provider(module, provider)
            for module, provider in self._origin_status_providers.items():
                connector.register_status_provider(module, self._origin_provider(connector, provider))
            if self._on_connected_cb:
                connector.on_connected = self._on_connected_cb
            if self._on_disconnected_cb:
                connector.on_disconnected = self._on_disconnected_cb
            if self._on_error_cb:
                connector.on_error = self._on_error_cb
            for existing in self._connectors:
                if getattr(existing, 'origin', None) == getattr(connector, 'origin', None):
                    # Once an origin becomes ambiguous, old bindings stay
                    # invalid even if one of the duplicate connections leaves.
                    self._registrations[id(existing)] = object()
            self._connectors.append(connector)
            self._registrations[id(connector)] = object()
            logger.info("connector 已加入 hub: origin=%s, total=%d",
                        getattr(connector, "origin", "?"), len(self._connectors))

    def remove(self, connector) -> None:
        with self._lock:
            if connector in self._connectors:
                self._connectors.remove(connector)
                self._registrations.pop(id(connector), None)

    def bind_origin(self, origin: str) -> OriginBinding:
        """Explicit selection; duplicate origins are ambiguous, never first-wins."""
        if origin not in ('local', 'remote'):
            raise BindingUnavailable('invalid_origin')
        with self._lock:
            candidates = [c for c in self._connectors if getattr(c, 'origin', None) == origin]
            if len(candidates) != 1:
                raise BindingUnavailable('ambiguous_origin' if candidates else 'origin_unavailable')
            connector = candidates[0]
            if not all(callable(getattr(connector, name, None)) for name in ('capture_channel', 'channel_is_current', 'request_bound_sync')):
                raise BindingUnavailable('targeted_transport_unsupported')
            channel = connector.capture_channel()
            return OriginBinding(origin, channel.generation, self, connector, channel, self._registrations[id(connector)])

    def binding_is_current(self, binding) -> bool:
        if not isinstance(binding, OriginBinding) or binding._hub is not self or binding._released.is_set():
            return False
        with self._lock:
            candidates = [c for c in self._connectors if getattr(c, 'origin', None) == binding.origin]
            return (not binding._released.is_set() and len(candidates) == 1 and candidates[0] is binding._connector
                    and self._registrations.get(id(binding._connector)) is binding._registration
                    and binding._connector.channel_is_current(binding._channel))

    def release_binding(self, binding) -> None:
        """Revoke one lease without disconnecting the shared device channel."""
        if isinstance(binding, OriginBinding) and binding._hub is self:
            with self._lock:
                binding._released.set()

    def request_bound(self, binding: OriginBinding, message: dict, timeout: float = 10.0) -> dict:
        """Do not interpret transport acknowledgement as business success.

        The service response remains nested in `response`; `delivery=unknown`
        means callers must reconcile/retry their original business request ID.
        """
        if not self.binding_is_current(binding):
            return failure('binding_expired')
        try:
            result = binding._connector.request_bound_sync(binding._channel, message, timeout=timeout,
                                                           guard=lambda: self.binding_is_current(binding))
        except Exception:
            result = failure('transport_error', 'unknown')
        if not isinstance(result, dict):
            result = failure('invalid_response', 'unknown')
        if not self.binding_is_current(binding):
            result = failure('binding_expired', 'unknown' if result.get('delivery') != 'not_sent' else 'not_sent')
        return {**result, 'origin': binding.origin, 'connection_generation': binding.generation}

    def binding_for_channel(self, connector, channel):
        with self._lock:
            if not isinstance(channel, ChannelBinding) or not connector.channel_is_current(channel):
                return None
            if connector not in self._connectors:
                return None
            binding = OriginBinding(connector.origin, channel.generation, self, connector,
                                    channel, self._registrations[id(connector)])
            return binding if self.binding_is_current(binding) else None

    def same_binding(self, first, second):
        return (self.binding_is_current(first) and self.binding_is_current(second)
                and first._connector is second._connector
                and first._registration is second._registration
                and first._channel._socket is second._channel._socket
                and first._channel._session is second._channel._session
                and first.generation == second.generation)

    def _inbound(self, connector, handler):
        def receive(data):
            data = dict(data)
            data['__origin__'] = connector.origin
            data['__binding__'] = self.binding_for_channel(connector, data.pop('__channel__', None))
            return handler(data)
        return receive

    def _origin_provider(self, connector, provider):
        def report():
            try:
                binding = self.binding_for_channel(connector, connector.capture_channel())
            except Exception:
                binding = None
            return provider(connector.origin, binding)
        return report

    def register_origin_status_provider(self, module, provider):
        with self._lock:
            self._origin_status_providers[module] = provider
            for connector in self._connectors:
                connector.register_status_provider(module, self._origin_provider(connector, provider))

    def get_by_origin(self, origin: str):
        with self._lock:
            for c in self._connectors:
                if getattr(c, "origin", None) == origin:
                    return c
        return None

    def all_connectors(self) -> list:
        with self._lock:
            return list(self._connectors)

    def has_origin(self, origin: str) -> bool:
        return self.get_by_origin(origin) is not None

    # ---- 设置回调（应用到所有现有 + 新加入的 connector） ----
    def set_on_connected(self, cb: Callable) -> None:
        self._on_connected_cb = cb
        with self._lock:
            for c in self._connectors:
                c.on_connected = cb

    def set_on_disconnected(self, cb: Callable) -> None:
        self._on_disconnected_cb = cb
        with self._lock:
            for c in self._connectors:
                c.on_disconnected = cb

    def set_on_error(self, cb: Callable[[str], None]) -> None:
        self._on_error_cb = cb
        with self._lock:
            for c in self._connectors:
                c.on_error = cb

    # ---- 与 ServerConnector 兼容的 API ----
    def register_handler(self, msg_type: str, handler: Callable) -> None:
        self._handlers[msg_type] = handler
        with self._lock:
            for c in self._connectors:
                c.register_handler(msg_type, self._inbound(c, handler))

    def register_binary_frame_handler(self, module: str, handler: Callable) -> None:
        """注册二进制广播帧处理器, 自动扇出到所有 (含未来加入的) connector。"""
        if not module:
            return
        self._binary_handlers[module] = handler
        with self._lock:
            for c in self._connectors:
                try:
                    c.register_binary_frame_handler(module, handler)
                except AttributeError:
                    pass

    def register_status_provider(self, module: str, provider: Callable) -> None:
        if not module:
            return
        self._status_providers[module] = provider
        with self._lock:
            for c in self._connectors:
                c.register_status_provider(module, provider)

    @property
    def connected(self) -> bool:
        with self._lock:
            return any(getattr(c, "connected", False) for c in self._connectors)

    def send_sync(self, message: dict) -> None:
        """扇出到所有连接器（每个连接器内部决定是发送还是缓存到 outbox）"""
        with self._lock:
            connectors = list(self._connectors)
        for c in connectors:
            try:
                c.send_sync(message)
            except Exception as exc:
                logger.debug("send_sync 到 %s 失败: %s", getattr(c, "origin", "?"), exc)

    def send_binary_frame(self, header: dict, payload: bytes) -> bool:
        """把二进制帧扇出给所有连接器 (fire-and-forget)。任一连接器投递成功即返回 True。"""
        with self._lock:
            connectors = list(self._connectors)
        ok = False
        for c in connectors:
            try:
                if c.send_binary_frame(header, payload):
                    ok = True
            except AttributeError:
                # 老版本 connector 没此方法; 跳过
                pass
            except Exception as exc:
                logger.debug("send_binary_frame 到 %s 失败: %s", getattr(c, "origin", "?"), exc)
        return ok

    def request_sync(self, message: dict, timeout: float = 30.0) -> dict:
        """带 __origin__ 时仅请求指定服务器；否则保留 local 优先的行为。"""
        message = dict(message)
        origin = message.pop("__origin__", "")
        with self._lock:
            ordered = sorted(
                [c for c in self._connectors if not origin or getattr(c, "origin", "") == origin],
                key=lambda c: 0 if getattr(c, "origin", "") == "local" else 1,
            )
        # A classroom belongs to its issuing server; never retry it elsewhere.
        if origin and len(ordered) != 1:
            return {"ok": False, "error": "签到服务器连接不可用，请稍后重试"}
        last_err = "no connector available"
        for c in ordered:
            if not getattr(c, "connected", False):
                continue
            try:
                try:
                    channel = c.capture_channel()
                except Exception:
                    channel = None
                res = c.request_sync(dict(message), timeout=timeout)
                if isinstance(res, dict):
                    # 打标来源，调用方（如 points 模块签到 ack 回调）需要它
                    # 来决定后续下载用哪个服务器的 HTTP base
                    res = dict(res)
                    res['__origin__'] = getattr(c, 'origin', '')
                    res['__binding__'] = self.binding_for_channel(c, channel)
                    res.pop('__channel__', None)
                    return res
            except Exception as exc:
                last_err = str(exc)
        return {"ok": False, "error": last_err}

    def send_event(self, module: str, action: str, data: Optional[dict] = None) -> bool:
        """从任意线程把 event 消息扇出给所有连接器 (fire-and-forget)。

        - module/action/data 与 ServerConnector.send_event 一致
        - 返回是否有任一连接器接受 (至少一处 enqueue 成功)
        """
        with self._lock:
            connectors = list(self._connectors)
        ok = False
        for c in connectors:
            try:
                if c.send_event(module, action, data):
                    ok = True
            except AttributeError:
                # 老版本 connector 没此方法; 跳过
                pass
            except Exception as exc:
                logger.debug("send_event 到 %s 失败: %s", getattr(c, "origin", "?"), exc)
        return ok

    def send_event_to_origin(
        self,
        origin: str,
        module: str,
        action: str,
        data: Optional[dict] = None,
    ) -> bool:
        """只向指定 origin（remote/local）发送 event；origin 为空时回退全扇出。"""
        target = str(origin or "").strip()
        if not target:
            return self.send_event(module, action, data)
        with self._lock:
            connectors = [c for c in self._connectors if getattr(c, "origin", "") == target]
        if not connectors:
            return False
        ok = False
        for c in connectors:
            try:
                if c.send_event(module, action, data):
                    ok = True
            except AttributeError:
                pass
            except Exception as exc:
                logger.debug("send_event_to_origin(%s) 失败: %s", target, exc)
        return ok
        with self._lock:
            connectors = list(self._connectors)
        for c in connectors:
            try:
                c.report_status(module, status)
            except Exception:
                pass

    def report_config(self, module: str, config: dict) -> None:
        with self._lock:
            connectors = list(self._connectors)
        for c in connectors:
            try:
                c.report_config(module, config)
            except Exception:
                pass

    def stop_all(self) -> None:
        with self._lock:
            connectors = list(self._connectors)
            self._connectors.clear()
            self._registrations.clear()
        for c in connectors:
            try:
                c.stop()
            except Exception:
                pass
