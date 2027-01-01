"""WebSocket 连接管理器"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import secrets
import struct
import sys
import time
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Callable, Dict, Any, Tuple, List
from urllib.parse import urlencode
from .targeted_transport import capture_channel, channel_is_current, request_bound_sync as _request_bound_sync

from community_wire import (
    derive_community_comm_secret,
    sign_challenge as _wire_sign_challenge,
    create_session as _create_hmac_session,
    wrap_message as _wrap_message,
    unwrap_message as _unwrap_message,
    seal_response as _seal_response,
    open_command as _open_command,
    open_response as _open_response,
    MessageIntegrityError,
)

from frame_codec import is_enc_frame, open_enc_frame, seal_enc_frame as _seal_enc_frame, FrameCodecError

# 在导入 websockets 前清除可能导致问题的代理环境变量
_proxy_vars = ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy']
_saved_proxy = {k: os.environ.pop(k, None) for k in _proxy_vars}

try:
    import websockets
    from websockets.client import WebSocketClientProtocol
    WEBSOCKETS_OK = True
except ImportError:
    WEBSOCKETS_OK = False
    websockets = None
    WebSocketClientProtocol = None

from .config import load_config, get_os_info, get_lan_ip, get_wol_targets


@dataclass(frozen=True)
class _ReconnectBackoff:
    base_sec: float
    factor: float
    max_sec: float
    jitter: float = 0.0

    def delay(self, attempt: int) -> float:
        """
        attempt 从 1 开始计数。
        - base_sec * factor^(attempt-1)，并 clamp 到 max_sec
        - jitter 为比例抖动（0~1），最终乘以 [1-jitter, 1+jitter]
        """
        if attempt <= 0:
            attempt = 1
        raw = float(self.base_sec) * (float(self.factor) ** float(attempt - 1))
        raw = min(raw, float(self.max_sec))
        if self.jitter and self.jitter > 0:
            j = float(self.jitter)
            raw = raw * (1.0 + random.uniform(-j, j))
        return max(0.0, float(raw))


def _server_proof_key(comm_secret: str, secret_key: str) -> bytes:
    return hmac.new(
        (comm_secret or "").encode("utf-8"),
        (secret_key or "").encode("utf-8"),
        hashlib.sha256,
    ).digest()


def _make_server_proof(
    *,
    challenge: str,
    client_nonce: str,
    comm_secret: str,
    secret_key: str,
) -> str:
    payload = f"server|{challenge}|{client_nonce}".encode("utf-8")
    return hmac.new(
        _server_proof_key(comm_secret, secret_key),
        payload,
        hashlib.sha256,
    ).hexdigest()


def _verify_server_proof(
    proof: str,
    *,
    challenge: str,
    client_nonce: str,
    comm_secret: str,
    secret_key: str,
) -> bool:
    if not proof:
        return False
    expected = _make_server_proof(
        challenge=challenge,
        client_nonce=client_nonce,
        comm_secret=comm_secret,
        secret_key=secret_key,
    )
    return hmac.compare_digest(str(proof), expected)


def _disable_windows_proxy():
    """禁用 Windows 系统代理（直接操作注册表）"""
    if sys.platform != 'win32':
        return
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)
    except Exception:
        pass


class ServerConnector:
    """服务器连接管理器"""

    def __init__(self, url_override: Optional[str] = None, origin: str = "remote",
                 headless: bool = False):
        """
        Args:
            url_override: 覆盖 config.server.url 的连接地址（用于本地局域网发现的第二条连接）。
            origin: "remote" 或 "local"，标识这条连接的来源；功能互斥锁 / 状态广播会用到。
            headless: 是否为无人登录(登录屏)的 headless 客户端。随连接 query 上报，
                      让服务端/WebUI 知道这台设备处于登录屏状态（只跑看屏/遠控核心模块，
                      classroom 等完整模块未加载），指挥台据此适配而非弹「Unknown module」。
        """
        self.config = load_config()
        self.origin = origin if origin in ("remote", "local") else "remote"
        self._headless = bool(headless)
        self._url_override = url_override
        self._log = logging.getLogger(f"client.connector.{self.origin}")
        self._ws: Optional[WebSocketClientProtocol] = None
        self._connected = False
        self._connection_generation = 0
        self._running = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None

        # 消息处理器
        self._handlers: Dict[str, Callable] = {}
        # 二进制帧处理器: {module: callable(header_dict, payload_bytes)}
        self._binary_handlers: Dict[str, Callable] = {}
        self._pending_requests: Dict[str, asyncio.Future] = {}

        # 状态回调
        self.on_connected: Optional[Callable] = None
        self.on_disconnected: Optional[Callable] = None
        self.on_error: Optional[Callable[[str], None]] = None

        # 断线期间的发送队列（线程安全）
        self._outbox_lock = threading.Lock()
        self._outbox: List[dict] = []
        self._status_cache: Dict[str, dict] = {}
        self._status_providers: Dict[str, Callable[[], dict]] = {}

        # HMAC 会话（每次连接握手后创建）
        self._hmac_session = None
        self._comm_secret: str = (
            derive_community_comm_secret(self.config.server.secret_key)
            if self.config.server.secret_key
            else ""
        )

        # 运行态
        self._connect_attempt = 0

    def register_status_provider(self, module: str, provider: Callable[[], dict]) -> None:
        """
        注册状态提供者，连接建立后会周期性上报。
        provider 必须返回 dict。
        """
        if not module:
            return
        self._status_providers[module] = provider

    def register_handler(self, msg_type: str, handler: Callable):
        """注册消息处理器"""
        self._handlers[msg_type] = handler

    def register_binary_frame_handler(self, module: str, handler: Callable):
        """注册二进制广播帧处理器。

        handler 签名: (header: dict, payload: bytes) -> None
        在 IO 线程内同步调用, handler 应快速入队并返回。
        """
        if not module:
            return
        self._binary_handlers[module] = handler

    async def _dispatch_binary_frame(self, header: dict, payload: bytes) -> None:
        """将解码后的二进制帧派发给对应模块的 handler。"""
        if isinstance(header, dict):
            header["__origin__"] = self.origin
        module = str(header.get("module", "") or header.get("type", "")) if isinstance(header, dict) else ""
        # broadcast_frame 默认路由到 screenbroadcast 模块
        if header.get("type") == "broadcast_frame" or module == "screenbroadcast":
            handler = self._binary_handlers.get("screenbroadcast")
            if handler is None:
                return
            try:
                result = handler(header, payload)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                self._log.warning("binary frame handler error: %s", exc)

    @property
    def connected(self) -> bool:
        return self._connected

    def set_comm_secret(self, comm_secret: str) -> None:
        """设置通信密钥（为空时自动按社区版规则从 secret_key 派生）"""
        self._comm_secret = comm_secret or (
            derive_community_comm_secret(self.config.server.secret_key)
            if self.config.server.secret_key
            else ""
        )

    def reload_comm_secret(self, new_secret: str) -> None:
        """热更新 comm_secret（下次重连生效）"""
        self._comm_secret = new_secret or (
            derive_community_comm_secret(self.config.server.secret_key)
            if self.config.server.secret_key
            else ""
        )
        self._log.info("comm_secret 已更新，等待重连生效")

    def update_url_override(self, new_url: Optional[str]) -> None:
        """热更新连接 URL（local connector 跟随发现到的服务端 IP 切换时使用）"""
        self._url_override = new_url
        self._log.info("connection url override 已更新: %s", new_url)
        # 强制断开当前连接以触发主循环重连到新地址
        try:
            if self._ws and self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self._ws.close(), self._loop)
        except Exception:
            pass

    def _sign_challenge(self, challenge: str) -> str:
        """对挑战码签名"""
        if not self._comm_secret and self.config.server.secret_key:
            self._comm_secret = derive_community_comm_secret(self.config.server.secret_key)
        return _wire_sign_challenge(
            challenge, self._comm_secret, self.config.server.secret_key
        )

    async def _connect(self):
        """建立连接"""
        if not WEBSOCKETS_OK:
            if self.on_error:
                self.on_error("缺少 websockets 库，请运行: pip install websockets")
            return

        # 每次连接前清除代理环境变量
        for var in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'WS_PROXY', 'WSS_PROXY']:
            os.environ.pop(var, None)
        # 设置 no_proxy 以禁用所有代理
        os.environ['NO_PROXY'] = '*'
        os.environ['no_proxy'] = '*'

        # 禁用 Windows 系统代理（直接操作注册表）
        _disable_windows_proxy()

        params = {
            "device_id": self.config.device_id,
            "device_name": self.config.device_name,
            "os_info": get_os_info(),
            "lan_ip": get_lan_ip(),
            "headless": "1" if self._headless else "0",
        }
        # 网络唤醒(WOL)所需的网卡 MAC/IP/掩码;老服务端忽略未知 query 参数
        try:
            wol_targets = get_wol_targets()
            if wol_targets:
                params["wol"] = json.dumps(wol_targets, separators=(",", ":"))
        except Exception:
            pass
        base_url = self._url_override or self.config.server.url
        url = f"{base_url}?{urlencode(params)}"

        try:
            self._log.info(
                "connecting to %s (attempt=%s pid=%s)",
                base_url,
                self._connect_attempt,
                os.getpid(),
            )
            # 使用额外参数禁用代理
            import ssl
            ssl_context = ssl.create_default_context()
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE

            # websockets 连接，根据协议选择是否使用 SSL
            # max_size 设为 5MB 以容纳屏幕广播等大帧加密后的消息
            _ws_opts = dict(ping_interval=None, max_size=5 * 1024 * 1024)
            if url.startswith("wss://"):
                self._ws = await websockets.connect(url, ssl=ssl_context, **_ws_opts)
            else:
                self._ws = await websockets.connect(url, **_ws_opts)

            # 等待认证挑战
            auth_msg = await asyncio.wait_for(self._ws.recv(), timeout=10.0)
            auth_data = json.loads(auth_msg)

            if auth_data.get("type") != "auth_challenge":
                raise Exception("Unexpected auth message")

            challenge = auth_data.get("challenge", "")
            response = self._sign_challenge(challenge)
            client_nonce = secrets.token_hex(16)

            # 发送认证响应
            await self._ws.send(json.dumps({
                "type": "auth_response",
                "response": response,
                "client_nonce": client_nonce,
            }))

            # 等待认证结果
            result_msg = await asyncio.wait_for(self._ws.recv(), timeout=10.0)
            result_data = json.loads(result_msg)

            if result_data.get("type") == "auth_success":
                server_proof = str(result_data.get("server_proof", "") or "")
                if not _verify_server_proof(
                    server_proof,
                    challenge=challenge,
                    client_nonce=client_nonce,
                    comm_secret=self._comm_secret,
                    secret_key=self.config.server.secret_key,
                ):
                    raise Exception("Auth failed: invalid server proof")
                # 派生 HMAC 会话密钥（与服务端相同输入 → 相同密钥）
                self._hmac_session = _create_hmac_session(self._comm_secret, challenge)
                self._connection_generation += 1
                self._connected = True
                self._connect_attempt = 0
                self._log.info(
                    "authenticated (pid=%s origin=%s)",
                    os.getpid(),
                    self.origin,
                )
                if self.on_connected:
                    self.on_connected()
                return True
            else:
                reason = result_data.get("reason", "Unknown")
                raise Exception(f"Auth failed: {reason}")

        except Exception as e:
            self._connected = False
            try:
                if self._ws:
                    await self._ws.close()
            except Exception:
                pass
            self._ws = None
            if self.on_error:
                self.on_error(str(e))
            self._log.warning("connect failed: %s", str(e))
            return False

    async def _heartbeat_loop(self):
        """心跳循环"""
        first = True
        while self._running and self._connected:
            try:
                if first:
                    # 首次立即发送心跳，不等待一个完整间隔
                    first = False
                else:
                    await asyncio.sleep(self.config.server.heartbeat_interval)
                if self._ws and self._connected:
                    hb_payload = json.dumps({"type": "heartbeat"})
                    if self._hmac_session is not None:
                        hb_payload = _wrap_message(self._hmac_session, hb_payload)
                    await self._ws.send(hb_payload)
            except Exception:
                break

    async def _status_loop(self):
        """周期性状态上报（可选）"""
        interval = int(getattr(self.config.server, "status_report_interval", 0) or 0)
        if interval <= 0:
            return

        while self._running and self._connected:
            try:
                await asyncio.sleep(interval)
                if not (self._running and self._connected):
                    break
                for module, provider in list(self._status_providers.items()):
                    try:
                        status = provider()
                        if isinstance(status, dict):
                            self.report_status(module, status)
                    except Exception as e:
                        self._log.debug("status provider failed: module=%s err=%s", module, str(e))
            except Exception:
                break

    def _enqueue_outbox(self, message: dict, *, dedupe_key: Optional[Tuple[str, str]] = None) -> None:
        """
        断线期间缓存消息；dedupe_key 用于只保留最后一条（例如 status_report）。
        """
        max_n = int(getattr(self.config.server, "outbox_max_messages", 200) or 200)
        if max_n < 0:
            max_n = 0
        with self._outbox_lock:
            if dedupe_key is not None:
                k_type, k_mod = dedupe_key
                self._outbox = [
                    m for m in self._outbox
                    if not (m.get("type") == k_type and m.get("module") == k_mod)
                ]
            if max_n == 0:
                return
            self._outbox.append(message)
            if len(self._outbox) > max_n:
                drop = len(self._outbox) - max_n
                if drop > 0:
                    self._outbox = self._outbox[drop:]
                    self._log.warning("outbox overflow: dropped=%s max=%s", drop, max_n)

    async def _flush_outbox(self):
        """连接恢复后，尽力发送缓存消息（失败则保留用于下次重连）"""
        if not (self._ws and self._connected):
            return
        with self._outbox_lock:
            batch = list(self._outbox)
            self._outbox = []

        if not batch:
            return

        self._log.info("flushing outbox: %s messages", len(batch))
        for msg in batch:
            if not (self._ws and self._connected):
                # 回填剩余消息
                self._enqueue_outbox(msg)
                continue
            try:
                payload = json.dumps(msg, ensure_ascii=False)
                if self._hmac_session is not None:
                    wrapped = _wrap_message(self._hmac_session, payload)
                    await self._ws.send(wrapped)
                else:
                    await self._ws.send(payload)
            except Exception as e:
                self._log.warning("flush outbox failed: %s", str(e))
                self._enqueue_outbox(msg)
                break

    async def _receive_loop(self):
        """接收消息循环"""
        while self._running and self._connected:
            try:
                if self._ws is None:
                    break

                try:
                    received_channel = self.capture_channel()
                except Exception:
                    received_channel = None
                raw = await self._ws.recv()

                # 区分加密二进制和 HMAC 文本
                if isinstance(raw, bytes) and self._hmac_session is not None:
                    # 优先识别二进制广播帧 (BCFE magic),
                    # 走专用解码路径, 不经过 JSON
                    if is_enc_frame(raw):
                        try:
                            header, payload = open_enc_frame(
                                self._hmac_session.session_key, raw,
                            )
                        except FrameCodecError as fce:
                            self._log.warning("binary frame decode failed: %s", fce)
                            continue
                        # 派发: header.module/action 路由到 screenbroadcast 模块
                        await self._dispatch_binary_frame(header, payload)
                        continue

                    # AES-GCM 加密通道
                    # 服务端命令/sync 使用 seal_command（短键 t/m/a/d/r/s），
                    # 服务端 ack 响应使用 seal_response（全键 type/request_id/ok/s）。
                    # 先用 open_command 尝试解密（含序号校验），再检查是否为全键格式。
                    try:
                        data = _open_command(self._hmac_session, raw)
                    except MessageIntegrityError as mie:
                        self._log.warning("AES-GCM 解密失败: %s", mie)
                        break
                    if not data.get("type") and not data.get("request_id"):
                        # open_command 解密成功但短键映射为空 → 全键格式（seal_response）
                        # 序号已由 open_command 校验过，只需重新解析 JSON 获取全键字段
                        try:
                            _nonce = raw[:12]
                            _ct = raw[12:]
                            from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AG
                            _plain = _AG(self._hmac_session.session_key).decrypt(_nonce, _ct, None)
                            data = json.loads(_plain.decode("utf-8"))
                        except Exception:
                            pass
                elif isinstance(raw, str) and self._hmac_session is not None:
                    # HMAC 文本通道（控制消息）— 也可能是加密响应
                    try:
                        payload_str = _unwrap_message(self._hmac_session, raw)
                    except MessageIntegrityError as mie:
                        self._log.warning("HMAC 校验失败: %s", mie)
                        break
                    data = json.loads(payload_str)
                else:
                    data = json.loads(raw)

                # Reserved metadata is local authority, never accepted from wire.
                data['__origin__'] = self.origin
                data['__channel__'] = received_channel
                data.pop('__binding__', None)
                msg_type = data.get("type", "")
                request_id = data.get("request_id", "")

                # 检查是否是请求响应
                if request_id and request_id in self._pending_requests:
                    future = self._pending_requests.pop(request_id)
                    if not future.done():
                        future.set_result(data)
                    continue

                # 调用处理器
                handler = self._handlers.get(msg_type)
                if handler:
                    try:
                        # 注入连接来源标识，供 feature_lock 等模块判断 remote/local
                        if isinstance(data, dict):
                            data["__origin__"] = self.origin
                        result = handler(data)
                        if asyncio.iscoroutine(result):
                            result = await result

                        # 发送响应（走加密通道）
                        if result is not None and request_id:
                            response = {"type": "response", "request_id": request_id}
                            response.update(result)
                            if self._hmac_session is not None:
                                sealed = _seal_response(self._hmac_session, response)
                                await self._ws.send(sealed)
                            else:
                                await self._ws.send(json.dumps(response))
                    except Exception as e:
                        self._log.warning(
                            "handler error: type=%s module=%s action=%s err=%s",
                            msg_type,
                            data.get("module", "") if isinstance(data, dict) else "",
                            data.get("action", "") if isinstance(data, dict) else "",
                            e,
                            exc_info=True,
                        )
                        if request_id:
                            err_resp = {
                                "type": "response",
                                "request_id": request_id,
                                "ok": False,
                                "error": str(e),
                            }
                            if self._hmac_session is not None:
                                sealed = _seal_response(self._hmac_session, err_resp)
                                await self._ws.send(sealed)
                            else:
                                await self._ws.send(json.dumps(err_resp))

            except websockets.exceptions.ConnectionClosed as cc:
                # 记录关闭码 / 原因，便于区分"服务端主动 close"与"网络层断开"
                self._log.info(
                    "receive loop closed (pid=%s): code=%s reason=%r",
                    os.getpid(),
                    getattr(cc, "code", None),
                    getattr(cc, "reason", ""),
                )
                break
            except Exception as e:
                # bare except 里之前直接 break 吞掉异常，调试时什么都看不到。
                # 这里把异常打出来（含 traceback），才能定位真正导致退出的原因。
                self._log.warning(
                    "receive loop error (pid=%s): %s",
                    os.getpid(),
                    e,
                    exc_info=True,
                )
                break

        self._connected = False
        self._ws = None
        if self.on_disconnected:
            self.on_disconnected()

    async def _main_loop(self):
        """主循环（连接、重连）"""
        backoff = _ReconnectBackoff(
            base_sec=float(getattr(self.config.server, "reconnect_backoff_base", 1.0) or 1.0),
            factor=float(getattr(self.config.server, "reconnect_backoff_factor", 2.0) or 2.0),
            max_sec=float(getattr(self.config.server, "reconnect_backoff_max", 30.0) or 30.0),
            jitter=float(getattr(self.config.server, "reconnect_backoff_jitter", 0.0) or 0.0),
        )
        max_attempts = int(getattr(self.config.server, "reconnect_max_attempts", 0) or 0)

        while self._running:
            if not self._connected:
                self._connect_attempt += 1
                if max_attempts > 0 and self._connect_attempt > max_attempts:
                    self._log.error("reconnect attempts exceeded: %s", max_attempts)
                    self._running = False
                    break

                success = await self._connect()
                if success:
                    # 连接恢复后，先把缓存状态补发一遍（保证服务端重启后也能尽快恢复状态）
                    for module, status in list(self._status_cache.items()):
                        self._enqueue_outbox(
                            {"type": "status_report", "module": module, "data": status},
                            dedupe_key=("status_report", module),
                        )
                    await self._flush_outbox()

                    # 启动心跳和接收任务
                    heartbeat_task = asyncio.create_task(self._heartbeat_loop())
                    status_task = asyncio.create_task(self._status_loop())
                    receive_task = asyncio.create_task(self._receive_loop())

                    # 等待任意一个任务结束
                    done, pending = await asyncio.wait(
                        [heartbeat_task, status_task, receive_task],
                        return_when=asyncio.FIRST_COMPLETED
                    )

                    # 取消剩余任务
                    for task in pending:
                        task.cancel()
                        try:
                            await task
                        except asyncio.CancelledError:
                            pass

                    self._connected = False

            # 等待重连
            if self._running:
                # 兼容旧字段：如果用户只配置了 reconnect_interval，则作为最小等待
                fixed = float(getattr(self.config.server, "reconnect_interval", 0) or 0)
                delay = max(0.0, backoff.delay(self._connect_attempt))
                if fixed > 0:
                    delay = max(delay, fixed)
                if delay > 0:
                    self._log.info("reconnect in %.2fs", delay)
                    await asyncio.sleep(delay)

    def _run_async_loop(self):
        """在线程中运行异步循环。

        日志初始化已由 main_new.py → client.logging_setup.setup_client_logging 统一完成；
        这里不再做重复配置，避免双写和 handler 重复追加。
        """
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main_loop())
        finally:
            self._loop.close()

    def start(self):
        """启动连接（在后台线程）"""
        if self._running:
            return

        if not self.config.server.secret_key:
            if self.on_error:
                self.on_error("未配置服务器密钥 (secret_key)")
            return

        if not self._comm_secret:
            self._comm_secret = derive_community_comm_secret(self.config.server.secret_key)

        self._running = True
        self._thread = threading.Thread(target=self._run_async_loop, daemon=True)
        self._thread.start()

    def stop(self):
        """停止连接"""
        self._running = False
        if self._ws:
            # 在循环中关闭 WebSocket
            if self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self._ws.close(), self._loop)

    async def send_message(self, message: dict):
        """发送消息（自动 HMAC 签名）。

        失败回灌 outbox：``send_sync`` 在 ``_connected=True`` 时直接 schedule 本
        协程为 fire-and-forget（没拿 future）。如果 ``self._ws.send`` 抛异常
        （典型悬挂 socket：``_connected`` 还是 True 但实际链路已挂），异常无人
        catch → 消息彻底丢失。考试 ``save_answer`` 因此可能在不知不觉间丢答案
        （用户报告"学生交卷后 webui 仍显示未作答"的根因）。
        这里捕获后回灌 outbox，等下次重连 flush_outbox 时再发出去。
        """
        if not self._ws or not self._connected:
            # 中途断了 → 直接入 outbox 不丢
            self._enqueue_outbox(message)
            return
        try:
            payload = json.dumps(message, ensure_ascii=False)
            if self._hmac_session is not None:
                wrapped = _wrap_message(self._hmac_session, payload)
                await self._ws.send(wrapped)
            else:
                await self._ws.send(payload)
        except Exception as exc:
            self._log.warning(
                "send_message failed (%s) → 回灌 outbox 等重连重发: type=%s module=%s",
                exc, message.get("type"), message.get("module"),
            )
            self._enqueue_outbox(message)
            # 标记 WS 不健康，下次 send 走 outbox；监控循环会触发重连
            self._connected = False

    def send_event(self, module: str, action: str, data: Optional[dict] = None) -> bool:
        """从任意线程提交一条 event 消息 (fire-and-forget)。

        用于客户端模块向服务端上报: 屏幕广播 keyframe_request / stats / thumbnail 等。
        线程安全: 内部通过 run_coroutine_threadsafe 投递到 connector 自己的 event loop。
        """
        if not self._loop or not self._running:
            return False
        msg = {
            "type": "event",
            "module": module,
            "action": action,
            "data": data or {},
        }
        try:
            asyncio.run_coroutine_threadsafe(self.send_message(msg), self._loop)
            return True
        except Exception:
            return False

    _MAX_PENDING_BINARY_FRAMES = 16

    def send_binary_frame(self, header: dict, payload: bytes) -> bool:
        """从任意线程提交一条二进制帧 (fire-and-forget, AES-GCM 加密)。

        用于 screenwatch / broadcast 高频帧：绕过 json.dumps(base64) 的大字符串开销
        （那会在事件循环线程上序列化数 MB 文本，阻塞其它命令/心跳），
        直接走 frame_codec 的 BCFE 二进制封包。帧可丢——发送失败或拥塞背压时不入 outbox。
        内置在途帧上限 (默认 16) 防止弱网/Wi-Fi 拥塞时事件循环堆积未发送协程与帧内存。
        返回 True 表示已投递到事件循环（不保证最终送达）。
        """
        if not self._loop or not self._running:
            return False
        if not self._connected or self._hmac_session is None:
            return False

        lock = self.__dict__.get("_binary_send_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_binary_send_lock", threading.Lock())
        stream_key = (
            str(header.get("type", "") or header.get("module", "") or ""),
            str(header.get("stream_id", "") or ""),
        )
        with lock:
            max_pending = max(
                1,
                int(self.__dict__.get("_binary_max_pending", self._MAX_PENDING_BINARY_FRAMES)),
            )
            pending_total = int(self.__dict__.get("_binary_pending_count", 0))
            stream_counts = self.__dict__.get("_binary_stream_pending")
            if stream_counts is None:
                stream_counts = {}
                self._binary_stream_pending = stream_counts
            pending_stream = int(stream_counts.get(stream_key, 0))
            if pending_total >= max_pending or pending_stream >= max_pending:
                self._binary_dropped_frames = int(self.__dict__.get("_binary_dropped_frames", 0)) + 1
                return False
            self._binary_pending_count = pending_total + 1
            stream_counts[stream_key] = pending_stream + 1

        released = False

        def _release_slot(_fut=None) -> None:
            nonlocal released
            with lock:
                if released:
                    return
                released = True
                self._binary_pending_count = max(
                    0, int(self.__dict__.get("_binary_pending_count", 1)) - 1
                )
                sc = self.__dict__.get("_binary_stream_pending")
                if sc is not None:
                    rem = int(sc.get(stream_key, 1)) - 1
                    if rem <= 0:
                        sc.pop(stream_key, None)
                    else:
                        sc[stream_key] = rem

        try:
            fut = asyncio.run_coroutine_threadsafe(
                self._send_binary_frame(header, payload), self._loop
            )
            fut.add_done_callback(_release_slot)
            return True
        except Exception:
            _release_slot()
            return False

    async def _send_binary_frame(self, header: dict, payload: bytes):
        if not self._ws or not self._connected or self._hmac_session is None:
            return
        try:
            sealed = _seal_enc_frame(self._hmac_session.session_key, header, payload)
            await self._ws.send(sealed)
        except Exception as exc:
            self._log.debug("send_binary_frame failed: %s", exc)
            # 链路异常：标记不健康，让监控循环触发重连（帧本身丢弃）
            self._connected = False

    async def request(self, message: dict, timeout: float = 30.0) -> Optional[dict]:
        """发送请求并等待响应"""
        if not self._connected or not self._ws:
            return None

        import uuid
        request_id = str(uuid.uuid4())
        message["request_id"] = request_id

        future = self._loop.create_future()
        self._pending_requests[request_id] = future

        try:
            payload = json.dumps(message, ensure_ascii=False)
            if self._hmac_session is not None:
                wrapped = _wrap_message(self._hmac_session, payload)
                await self._ws.send(wrapped)
            else:
                await self._ws.send(payload)
            result = await asyncio.wait_for(future, timeout=timeout)
            return result
        except asyncio.TimeoutError:
            self._pending_requests.pop(request_id, None)
            return None
        except Exception:
            self._pending_requests.pop(request_id, None)
            return None

    def request_sync(self, message: dict, timeout: float = 30.0) -> dict:
        """
        同步请求：供非异步上下文（例如 GUI 弹窗线程）提交事件并拿到回执。
        注意：禁止在连接器自身线程中调用，否则会造成死锁。
        """
        if not self._loop or not self._running:
            return {"ok": False, "error": "connector not running"}
        if not self._connected or not self._ws:
            return {"ok": False, "error": "not connected"}
        if self._thread and threading.current_thread() == self._thread:
            return {"ok": False, "error": "request_sync cannot be called from connector thread"}

        try:
            fut = asyncio.run_coroutine_threadsafe(self.request(message, timeout=timeout), self._loop)
            res = fut.result(timeout=float(timeout) + 1.0)
            if res is None:
                return {"ok": False, "error": "timeout or disconnected"}
            return res
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def capture_channel(self):
        """Capture this authenticated connection without granting teacher rights."""
        return capture_channel(self)

    def channel_is_current(self, binding) -> bool:
        return channel_is_current(self, binding)

    def request_bound_sync(self, binding, message: dict, *, timeout: float, guard) -> dict:
        """One captured connection only; no outbox or automatic fallback."""
        return _request_bound_sync(self, binding, message, timeout=timeout, guard=guard, encode=_wrap_message)

    def send_sync(self, message: dict):
        """同步发送消息"""
        if not self._loop or not self._running:
            return
        if not self._connected:
            self._enqueue_outbox(message)
            return
        asyncio.run_coroutine_threadsafe(self.send_message(message), self._loop)

    def report_status(self, module: str, status: dict):
        """上报状态"""
        if not module or not isinstance(status, dict):
            return
        self._status_cache[module] = status
        msg = {
            "type": "status_report",
            "module": module,
            "data": status
        }
        # status_report 按模块去重，只保留最后一条
        if not self._connected:
            self._enqueue_outbox(msg, dedupe_key=("status_report", module))
            return
        self.send_sync(msg)

    def report_config(self, module: str, config: dict):
        """上报配置"""
        if not module or not isinstance(config, dict):
            return
        self.send_sync({
            "type": "config_report",
            "module": module,
            "data": config
        })
