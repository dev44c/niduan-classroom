"""远程桌面模块 — VNC-over-WebSocket 方案

实现最小 RFB 3.8 协议服务端，通过 WebSocket 隧道与 noVNC 通信。
使用 mss 截屏 + JPEG Tight 编码推送帧，pyautogui 处理输入。
"""
import asyncio
import io
import logging
import struct
import threading
import time
from typing import Optional

from .base import BaseClientModule
from ._control_mode_mixin import ControlModeMixin

logger = logging.getLogger(__name__)

# RFB 协议常量
RFB_VERSION = b"RFB 003.008\n"

# Client-to-Server 消息类型
MSG_SET_PIXEL_FORMAT = 0
MSG_SET_ENCODINGS = 2
MSG_FB_UPDATE_REQUEST = 3
MSG_KEY_EVENT = 4
MSG_POINTER_EVENT = 5
MSG_CLIENT_CUT_TEXT = 6

# Server-to-Client 消息类型
MSG_FB_UPDATE = 0

# 编码类型
ENC_RAW = 0
ENC_TIGHT = 7
ENC_CURSOR = -239        # 0xFFFFFF11 (pseudo)
ENC_DESKTOP_SIZE = -223  # 0xFFFFFF21 (pseudo)
ENC_JPEG_QUALITY_LO = -23  # Tight JPEG quality
ENC_JPEG_QUALITY_HI = -32

# Tight 子编码 (compression type goes in bits 4-7 of control byte)
TIGHT_JPEG = 0x90  # JpegCompression: type 9 << 4

# Python 降级路径下，静止画面增量刷新心跳间隔（秒）
VNC_STATIC_HEARTBEAT_S = 1.0


def _encode_compact_length(length: int) -> bytes:
    """RFB Tight compact length encoding"""
    buf = bytearray()
    buf.append(length & 0x7F)
    if length > 0x7F:
        buf[0] |= 0x80
        buf.append((length >> 7) & 0x7F)
        if length > 0x3FFF:
            buf[1] |= 0x80
            buf.append((length >> 14) & 0xFF)
    return bytes(buf)


def _wrap_tight_jpeg_bytes(jpeg_data: bytes, width: int, height: int) -> bytes:
    """将已编码的 JPEG 字节流直接封装为 RFB Tight JPEG FramebufferUpdate 报文。"""
    header = struct.pack("!BxH", MSG_FB_UPDATE, 1)  # msg type, padding, 1 rect
    rect_header = struct.pack("!HHHHi", 0, 0, int(width), int(height), ENC_TIGHT)
    tight_ctl = struct.pack("!B", TIGHT_JPEG)
    compact_len = _encode_compact_length(len(jpeg_data))
    return header + rect_header + tight_ctl + compact_len + jpeg_data


def _vnc_cursor_key():
    """读取当前光标轻量指纹 (x, y, handle, visible)，用于 VNC 静止帧跳过判断。"""
    try:
        from ._cursor_overlay import cursor_snapshot
        snap = cursor_snapshot()
        if not snap:
            return None
        return (snap.get("x"), snap.get("y"), snap.get("handle"), bool(snap.get("visible")))
    except Exception:
        return None


def _vnc_should_emit_frame(
    seq,
    last_seq,
    cursor_key,
    last_cursor_key,
    incremental: bool,
    now: float,
    last_emit_t: float,
    heartbeat_s: float = VNC_STATIC_HEARTBEAT_S,
) -> bool:
    """判断 VNC Python 降级路径是否需要编码并发送当前帧。

    非增量请求、首帧、桌面序列号变化、光标状态变化或超过心跳间隔时返回 True；
    增量请求且画面与光标均未变化且未到心跳时返回 False（避免重复全屏 JPEG 编码）。
    """
    if not incremental:
        return True
    if seq is None or last_seq is None:
        return True
    if seq != last_seq:
        return True
    if cursor_key != last_cursor_key:
        return True
    return (now - last_emit_t) >= heartbeat_s


class _NativeGeo:
    """代理 NativeCaptureClient 的实时源屏几何，供 VNC 指针坐标映射使用。"""

    def __init__(self, client, fallback_w: int = 1920, fallback_h: int = 1080):
        self._client = client
        self._fb_w = int(fallback_w or 1920)
        self._fb_h = int(fallback_h or 1080)

    def _stats(self) -> dict:
        try:
            return self._client.stats() or {}
        except Exception:
            return {}

    @property
    def left(self) -> int:
        return int(self._stats().get("src_left") or 0)

    @property
    def top(self) -> int:
        return int(self._stats().get("src_top") or 0)

    @property
    def width(self) -> int:
        st = self._stats()
        return int(st.get("src_w") or st.get("width") or 0) or self._fb_w

    @property
    def height(self) -> int:
        st = self._stats()
        return int(st.get("src_h") or st.get("height") or 0) or self._fb_h


def _map_pointer_to_screen(x: int, y: int, fb_w: int, fb_h: int,
                           screen_w: int, screen_h: int,
                           left: int, top: int) -> tuple:
    """把 RFB 帧缓冲坐标(x∈[0,fb_w], y∈[0,fb_h])映射回屏幕绝对坐标。

    帧缓冲尺寸 fb_w×fb_h 在握手时固定;screen_w/h/left/top 是采集源的**当前(实时)**
    几何 —— 安全桌面(登录屏/锁屏)时会从单显示器变为虚拟屏(不同尺寸/偏移)。按实时
    源几何反算,使锁屏切到虚拟屏后坐标仍然对齐。纯函数,便于单测。
    """
    fb_w = max(1, int(fb_w))
    fb_h = max(1, int(fb_h))
    rx = int(int(x) * int(screen_w) / fb_w) + int(left)
    ry = int(int(y) * int(screen_h) / fb_h) + int(top)
    return rx, ry


class RemoteDesktopVNCModule(ControlModeMixin, BaseClientModule):
    module_name = "remotedesktop_vnc"

    def __init__(self):
        self._session_id: Optional[str] = None
        self._connector = None  # ServerConnector reference
        self._tunnel_thread: Optional[threading.Thread] = None
        self._running = False
        self._max_fps = 15
        self._jpeg_quality = 60
        self._max_width = 1920
        self._max_height = 1080
        self._monitor_index = None
        self._input_enabled = True
        self._clipboard_enabled = True
        self._use_native_capture = True
        self._native_cfg = None
        self._active_native_client = None
        self._active_capture_source = None
        self._server_url = ""
        self._secret_key = ""
        self._init_control_mode()

    def configure(self, config, server_url: str = "", secret_key: str = "", native_cfg=None):
        self._max_fps = getattr(config, "vnc_max_fps", 15)
        self._jpeg_quality = getattr(config, "vnc_jpeg_quality", 60)
        self._max_width = getattr(config, "vnc_max_width", 1920)
        self._max_height = getattr(config, "vnc_max_height", 1080)
        self._input_enabled = getattr(config, "input_enabled", True)
        self._use_native_capture = bool(getattr(config, "vnc_use_native_capture", True))
        self._server_url = server_url
        self._secret_key = secret_key
        self._native_cfg = native_cfg

    def set_connector(self, connector):
        self._connector = connector

    # ------------------------------------------------------------------
    # BaseClientModule interface
    # ------------------------------------------------------------------

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "set_control_mode":
            return self._set_control_mode(data)
        if action == "start_session":
            return self._start_session(data)
        if action == "input_event":
            return self._handle_input_via_command(data)
        if action == "set_params":
            return self._set_params(data)
        if action == "list_monitors":
            return self._list_monitors(data)
        if action == "stop_session":
            return self._stop_session(data)
        if action == "get_clipboard":
            from .remotedesktop_webrtc import _get_clipboard_text
            return _get_clipboard_text() if self._clipboard_enabled else {"ok": True, "text": ""}
        return {"ok": False, "error": f"Unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": True}

    def get_status(self) -> dict:
        return {
            "active": self._session_id is not None,
            "session_id": self._session_id,
            "control_mode": self._control_mode,
        }

    def get_config(self) -> dict:
        return {}

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def _start_session(self, data: dict) -> dict:
        session_id = data.get("session_id", "")
        self._clipboard_enabled = bool(data.get("enable_clipboard", True))

        # 会话级画质/显示器参数(可选)
        if data.get("fps"):
            self._max_fps = max(1, min(30, int(data["fps"])))
        if data.get("quality"):
            self._jpeg_quality = max(10, min(95, int(data["quality"])))
        from ._screen_capture import normalize_monitor_index
        self._monitor_index = normalize_monitor_index(data.get("monitor_index"))

        if self._session_id:
            self._stop_session({})

        self._session_id = session_id
        self._running = True

        # 构建隧道 WebSocket URL
        if not self._server_url:
            return {"ok": False, "error": "Server URL not configured"}

        # ws://host:port/ws/client → ws://host:port/ws/vnc-tunnel/{session_id}
        base_url = self._server_url.rsplit("/ws/client", 1)[0]
        tunnel_url = f"{base_url}/ws/vnc-tunnel/{session_id}?secret={self._secret_key}"

        self._tunnel_thread = threading.Thread(
            target=self._run_vnc_tunnel, args=(tunnel_url,), daemon=True
        )
        self._tunnel_thread.start()

        return {"ok": True}

    def _run_vnc_tunnel(self, tunnel_url: str):
        """在独立线程运行 VNC 隧道"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._vnc_tunnel_main(tunnel_url))
        except Exception as exc:
            logger.exception("VNC tunnel error: %s", exc)
        finally:
            loop.close()
            self._session_id = None
            self._running = False

    async def _vnc_tunnel_main(self, tunnel_url: str):
        """连接到服务器 VNC 隧道并运行 RFB 服务端"""
        import websockets
        import ssl

        ssl_ctx = None
        if tunnel_url.startswith("wss://"):
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE

        try:
            async with websockets.connect(
                tunnel_url, ssl=ssl_ctx, max_size=16 * 1024 * 1024,
                ping_interval=30, ping_timeout=10,
            ) as ws:
                logger.info("VNC tunnel connected for session %s", self._session_id)
                await self._rfb_server(ws)
        except Exception as exc:
            logger.error("VNC tunnel connection failed: %s", exc)

    async def _rfb_server(self, ws):
        """RFB 3.8 协议服务端实现"""
        # 采集走共享摄屏中枢:①锁屏/登录屏自动切 SecureDesktopGrabber(否则黑屏)
        # ②与 screenwatch/录像/WebRTC 共用一个 dxcam,不再争抢单例。
        from ._capture_broker import acquire as _acquire_capture

        # === 握手 ===
        # 1. 发送版本
        await ws.send(RFB_VERSION)

        # 2. 接收客户端版本
        client_version = await ws.recv()
        logger.debug("RFB client version: %r", client_version)

        # 3. 发送安全类型 (1 = None)
        await ws.send(struct.pack("!B", 1) + struct.pack("!B", 1))  # 1 type, type=None(1)

        # 4. 接收客户端选择的安全类型
        sec_type = await ws.recv()
        logger.debug("RFB client security type: %r", sec_type)

        # 5. SecurityResult: OK
        await ws.send(struct.pack("!I", 0))

        # 6. 接收 ClientInit (shared flag)
        client_init = await ws.recv()
        logger.debug("RFB ClientInit: %r", client_init)

        # 7. 获取屏幕尺寸: 优先 C++ 原生 GPU WIC JPEG 快路径, 失败回退共享摄屏中枢
        native_client = None
        source = None
        pointer_source = None

        if getattr(self, "_use_native_capture", True):
            try:
                from .screenbroadcast_capture_native import NativeCaptureClient, native_capture_available
                from .remotedesktop_webrtc import _to_native_monitor_index
                if native_capture_available(self._native_cfg):
                    factory = getattr(self, "_native_capture_factory", None) or NativeCaptureClient
                    cand = factory(
                        monitor_index=_to_native_monitor_index(self._monitor_index),
                        max_width=self._max_width,
                        max_height=self._max_height,
                        fps=self._max_fps,
                        quality=self._jpeg_quality,
                        fmt="jpeg",
                        with_cursor=True,
                        max_queue_size=2,
                    )
                    if cand.start():
                        native_client = cand
                    else:
                        logger.warning(
                            "VNC native JPEG capture start failed (%s), falling back to Python broker",
                            getattr(cand, "error", ""),
                        )
                        try:
                            cand.close()
                        except Exception:
                            pass
            except Exception as exc:
                logger.warning("VNC native JPEG capture init failed (%s), falling back to Python broker", exc)

        if native_client is not None:
            st = {}
            try:
                st = native_client.stats() or {}
            except Exception:
                pass
            screen_w = int(st.get("src_w") or st.get("width") or 0)
            screen_h = int(st.get("src_h") or st.get("height") or 0)
            if screen_w <= 0 or screen_h <= 0:
                try:
                    import ctypes
                    user32 = ctypes.windll.user32
                    if self._monitor_index == 0:
                        screen_w = int(user32.GetSystemMetrics(78) or 0) or int(user32.GetSystemMetrics(0) or 1920)
                        screen_h = int(user32.GetSystemMetrics(79) or 0) or int(user32.GetSystemMetrics(1) or 1080)
                    else:
                        screen_w = int(user32.GetSystemMetrics(0) or 1920)
                        screen_h = int(user32.GetSystemMetrics(1) or 1080)
                except Exception:
                    screen_w, screen_h = 1920, 1080
            out_w = int(st.get("width") or 0)
            out_h = int(st.get("height") or 0)
            if out_w > 0 and out_h > 0:
                fb_w, fb_h = out_w, out_h
            else:
                scale = 1.0
                if screen_w > self._max_width or screen_h > self._max_height:
                    scale = min(self._max_width / screen_w, self._max_height / screen_h)
                fb_w = max(2, int(screen_w * scale))
                fb_h = max(2, int(screen_h * scale))
            pointer_source = _NativeGeo(native_client, screen_w, screen_h)
            self._active_native_client = native_client
            logger.info(
                "VNC capture backend=native(%s) src=%dx%d fb=%dx%d (monitor=%s)",
                st.get("capture_backend", "?"), screen_w, screen_h, fb_w, fb_h, self._monitor_index,
            )
        else:
            source = _acquire_capture(monitor_index=self._monitor_index, target_fps=self._max_fps)
            self._active_capture_source = source
            pointer_source = source
            screen_w = int(source.width or 0) or 1920
            screen_h = int(source.height or 0) or 1080
            logger.info("VNC capture backend=%s %dx%d (broker, monitor=%s)",
                        source.backend, screen_w, screen_h, self._monitor_index)

            # 缩放
            scale = 1.0
            if screen_w > self._max_width or screen_h > self._max_height:
                scale = min(self._max_width / screen_w, self._max_height / screen_h)
            fb_w = int(screen_w * scale)
            fb_h = int(screen_h * scale)

        # 8. ServerInit
        name = b"ClassroomVNC"
        # pixel format: 32bpp, depth=24, big-endian=0, true-color=1, r/g/b max=255, r/g/b shift=16/8/0
        pixel_format = struct.pack("!BBBBHHHBBBxxx",
            32, 24, 0, 1,  # bpp, depth, big-endian, true-color
            255, 255, 255,  # r/g/b max
            16, 8, 0,       # r/g/b shift
        )
        server_init = struct.pack("!HH", fb_w, fb_h) + pixel_format + struct.pack("!I", len(name)) + name
        await ws.send(server_init)

        # === 主循环 ===
        client_encodings = {ENC_RAW}
        update_requested = asyncio.Event()
        incremental = False

        def _fallback_to_python(reason: str):
            nonlocal native_client, source, pointer_source
            if native_client is not None:
                logger.info("VNC switching from native JPEG to Python broker (%s)", reason)
                try:
                    native_client.close()
                except Exception:
                    pass
                native_client = None
                self._active_native_client = None
            if source is None:
                source = _acquire_capture(monitor_index=self._monitor_index, target_fps=self._max_fps)
                self._active_capture_source = source
            pointer_source = source
            return source

        async def _reader():
            nonlocal incremental, client_encodings
            try:
                while self._running:
                    if self._stop_if_unlicensed():
                        break
                    data = await ws.recv()
                    if isinstance(data, str):
                        data = data.encode("latin-1")
                    if not data:
                        continue

                    pos = 0
                    while pos < len(data):
                        msg_type = data[pos]
                        pos += 1

                        if msg_type == MSG_SET_PIXEL_FORMAT:
                            # 3 bytes padding + 16 bytes pixel format
                            pos += 3 + 16

                        elif msg_type == MSG_SET_ENCODINGS:
                            # 1 byte padding + 2 bytes count
                            if pos + 3 > len(data):
                                break
                            (n_enc,) = struct.unpack_from("!xH", data, pos)
                            pos += 3
                            client_encodings = set()
                            for _ in range(n_enc):
                                if pos + 4 > len(data):
                                    break
                                enc, = struct.unpack_from("!i", data, pos)
                                pos += 4
                                client_encodings.add(enc)
                                # Tight JPEG quality hint
                                if ENC_JPEG_QUALITY_HI <= enc <= ENC_JPEG_QUALITY_LO:
                                    self._jpeg_quality = (enc - ENC_JPEG_QUALITY_HI) * 10 + 10
                                    if native_client is not None:
                                        try:
                                            native_client.reconfigure(quality=self._jpeg_quality)
                                        except Exception:
                                            pass
                            logger.debug("Client encodings: %s, jpeg_quality=%d", client_encodings, self._jpeg_quality)

                        elif msg_type == MSG_FB_UPDATE_REQUEST:
                            if pos + 9 > len(data):
                                break
                            inc, x, y, w, h = struct.unpack_from("!BHHHH", data, pos)
                            pos += 9
                            incremental = bool(inc)
                            update_requested.set()

                        elif msg_type == MSG_KEY_EVENT:
                            if pos + 7 > len(data):
                                break
                            down_flag, _, key = struct.unpack_from("!BHI", data, pos)
                            pos += 7
                            if self._input_enabled:
                                self._handle_key_event(bool(down_flag), key)

                        elif msg_type == MSG_POINTER_EVENT:
                            if pos + 5 > len(data):
                                break
                            button_mask, x, y = struct.unpack_from("!BHH", data, pos)
                            pos += 5
                            if self._input_enabled:
                                self._handle_pointer_event(button_mask, x, y, pointer_source, fb_w, fb_h)

                        elif msg_type == MSG_CLIENT_CUT_TEXT:
                            if pos + 7 > len(data):
                                break
                            (length,) = struct.unpack_from("!3xI", data, pos)
                            pos += 7
                            pos += length  # skip text

                        else:
                            logger.warning("Unknown RFB message type: %d", msg_type)
                            break

            except Exception as exc:
                logger.debug("RFB reader ended: %s", exc)

        async def _writer():
            from PIL import Image

            last_seq = None
            last_cursor_key = None
            last_emit_t = 0.0
            last_native_frame_data = None
            active_py_fps = self._max_fps

            try:
                while self._running:
                    if self._stop_if_unlicensed():
                        break
                    # 帧率可热改(set_params)：每轮按当前值算间隔
                    frame_interval = 1.0 / max(1, self._max_fps)
                    # 等待客户端请求更新
                    try:
                        await asyncio.wait_for(update_requested.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    update_requested.clear()

                    # 原生 C++ GPU WIC JPEG 快路径(客户端支持 Tight JPEG 时零解码直通)
                    if native_client is not None:
                        if ENC_TIGHT not in client_encodings:
                            _fallback_to_python("client does not advertise ENC_TIGHT")
                        elif not native_client.alive:
                            _fallback_to_python(f"native capture exited ({getattr(native_client, 'error', '')})")
                        else:
                            # 先非阻塞排空队列只保留最新一帧，避免弱网下积压旧帧造成画面延迟
                            jpg = None
                            while True:
                                drained = native_client.read_jpeg(0.0)
                                if drained is None:
                                    break
                                jpg = drained
                            if jpg is None:
                                if not incremental:
                                    try:
                                        native_client.request_keyframe()
                                    except Exception:
                                        pass
                                read_timeout = min(0.15, max(0.05, frame_interval))
                                jpg = await asyncio.to_thread(native_client.read_jpeg, read_timeout)
                            if jpg is None:
                                if not native_client.alive:
                                    _fallback_to_python(f"native capture exited ({getattr(native_client, 'error', '')})")
                                    update_requested.set()
                                    continue
                                if not incremental and last_native_frame_data is not None:
                                    await ws.send(last_native_frame_data)
                                    last_emit_t = time.monotonic()
                                    continue
                                update_requested.set()
                                continue
                            if (jpg.width, jpg.height) in ((fb_w, fb_h), (0, 0)):
                                frame_data = _wrap_tight_jpeg_bytes(jpg.jpeg, fb_w, fb_h)
                            else:
                                # 安全桌面/分辨率切换导致输出尺寸与 RFB 固定帧缓冲不一致时按需缩放
                                with Image.open(io.BytesIO(jpg.jpeg)) as decoded:
                                    rgb = decoded.convert("RGB").resize((fb_w, fb_h), Image.BILINEAR)
                                frame_data = self._encode_tight_jpeg(rgb, fb_w, fb_h, self._jpeg_quality)
                            last_native_frame_data = frame_data
                            await ws.send(frame_data)
                            now = time.monotonic()
                            if last_emit_t > 0.0:
                                remain = frame_interval - (now - last_emit_t)
                                if remain > 0.002:
                                    await asyncio.sleep(remain)
                            last_emit_t = time.monotonic()
                            continue

                    # Python 降级路径（经 _capture_broker）
                    if source is None:
                        _fallback_to_python("source missing")
                    if self._max_fps != active_py_fps:
                        try:
                            if hasattr(source, "reconfigure_fps"):
                                source.reconfigure_fps(self._max_fps)
                        except Exception:
                            pass
                        active_py_fps = self._max_fps

                    # 增量刷新静止跳帧：桌面 seq 与光标均未变且在 1s 心跳内时跳过重复 JPEG 编码
                    if incremental and last_seq is not None and hasattr(source, "frame_seq"):
                        now = time.monotonic()
                        cur_seq = source.frame_seq
                        cur_cursor = _vnc_cursor_key()
                        if not _vnc_should_emit_frame(
                            cur_seq, last_seq, cur_cursor, last_cursor_key,
                            incremental, now, last_emit_t, VNC_STATIC_HEARTBEAT_S,
                        ):
                            update_requested.set()
                            await asyncio.sleep(min(0.05, frame_interval))
                            continue

                    # 取最新帧(broker 内部按 is_secure_desktop_active 自动切换
                    # 普通桌面 / 安全桌面 GDI 抓屏)
                    if hasattr(source, "latest_frame_with_seq"):
                        img, seq = source.latest_frame_with_seq(with_cursor=True)
                    else:
                        img, seq = source.latest_frame(with_cursor=True), None
                    cur_cursor = _vnc_cursor_key()

                    if img is None:
                        # 帧未就绪,短暂等一下再重新标记 pending 并继续
                        update_requested.set()
                        await asyncio.sleep(0.01)
                        continue

                    if seq is not None and not _vnc_should_emit_frame(
                        seq, last_seq, cur_cursor, last_cursor_key,
                        incremental, time.monotonic(), last_emit_t, VNC_STATIC_HEARTBEAT_S,
                    ):
                        update_requested.set()
                        await asyncio.sleep(min(0.05, frame_interval))
                        continue

                    # RFB 帧缓冲尺寸握手时固定:不管源是普通屏还是安全桌面虚拟屏,
                    # 一律缩放到 fb_w×fb_h 填满已宣告的帧缓冲(安全桌面分辨率可能不同)。
                    # BILINEAR:下采样肉眼与 LANCZOS 无差,CPU 约其 1/5~1/10。
                    if img.size != (fb_w, fb_h):
                        img = img.resize((fb_w, fb_h), Image.BILINEAR)

                    # 编码为 JPEG (Tight encoding);质量可热改(set_params)
                    if ENC_TIGHT in client_encodings:
                        frame_data = self._encode_tight_jpeg(img, fb_w, fb_h, self._jpeg_quality)
                    else:
                        frame_data = self._encode_raw(img, fb_w, fb_h)

                    await ws.send(frame_data)
                    last_seq = seq
                    last_cursor_key = cur_cursor
                    last_emit_t = time.monotonic()
                    await asyncio.sleep(frame_interval)

            except Exception as exc:
                logger.debug("RFB writer ended: %s", exc)

        # 启动读写协程
        reader_task = asyncio.create_task(_reader())
        writer_task = asyncio.create_task(_writer())

        try:
            done, pending = await asyncio.wait(
                [reader_task, writer_task], return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
        finally:
            self._active_native_client = None
            self._active_capture_source = None
            if native_client is not None:
                try:
                    native_client.close()
                except Exception:
                    pass
            if source is not None:
                try:
                    source.release()
                except Exception:
                    pass

    @staticmethod
    def _wrap_tight_jpeg_bytes(jpeg_data: bytes, width: int, height: int) -> bytes:
        return _wrap_tight_jpeg_bytes(jpeg_data, width, height)

    def _encode_tight_jpeg(self, img, width, height, quality) -> bytes:
        """编码为 Tight JPEG 格式"""
        # 将 RGB 图像编码为 JPEG
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return _wrap_tight_jpeg_bytes(buf.getvalue(), width, height)

    def _encode_raw(self, img, width, height) -> bytes:
        """编码为 Raw 格式 (无 numpy 依赖)"""
        # pixel format: 32bpp, R shift=16, G shift=8, B shift=0
        # 即每个像素 4 字节: [R, G, B, 0] (big-endian) 或按我们定义的 pixel format
        raw_pixels = img.tobytes("raw", "BGRX")

        header = struct.pack("!BxH", MSG_FB_UPDATE, 1)
        rect_header = struct.pack("!HHHHi", 0, 0, width, height, ENC_RAW)

        return header + rect_header + raw_pixels

    @staticmethod
    def _encode_compact_length(length: int) -> bytes:
        """RFB Tight compact length encoding"""
        return _encode_compact_length(length)

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    _prev_button_mask = 0

    def _handle_pointer_event(self, button_mask: int, x: int, y: int, source, fb_w: int, fb_h: int):
        try:
            # 锁屏/登录界面时把本线程绑到 Winlogon 桌面，使注入打到锁屏桌面
            from ..secure_capture import follow_input_desktop_for_injection
            follow_input_desktop_for_injection()
            from ._input_injector import get_input_injector
            injector = get_input_injector()

            # 按采集源的**实时**几何把帧缓冲坐标反算到屏幕绝对坐标。安全桌面时
            # source 几何自动变为虚拟屏(不同尺寸/偏移)→ 坐标自动跟随,锁屏也点得准。
            sw = int(getattr(source, "width", 0) or 0) or fb_w
            sh = int(getattr(source, "height", 0) or 0) or fb_h
            off_x = int(getattr(source, "left", 0) or 0)
            off_y = int(getattr(source, "top", 0) or 0)
            real_x, real_y = _map_pointer_to_screen(x, y, fb_w, fb_h, sw, sh, off_x, off_y)

            injector.mouse_move(real_x, real_y)

            prev = self._prev_button_mask
            for bit, btn in [(1, "left"), (2, "middle"), (4, "right")]:
                was_down = prev & bit
                is_down = button_mask & bit
                if is_down and not was_down:
                    injector.mouse_button(btn, True)
                elif not is_down and was_down:
                    injector.mouse_button(btn, False)

            # 滚轮 (button 4=up, 5=down)
            if button_mask & 8:
                injector.scroll(8)
            if button_mask & 16:
                injector.scroll(-8)

            self._prev_button_mask = button_mask

        except Exception as exc:
            logger.debug("Pointer event error: %s", exc)

    def _handle_key_event(self, down: bool, keysym: int):
        try:
            from ..secure_capture import follow_input_desktop_for_injection
            follow_input_desktop_for_injection()
            from ._input_injector import get_input_injector
            injector = get_input_injector()

            key = _keysym_to_pyautogui(keysym)
            if key:
                if down:
                    injector.key_down(key)
                else:
                    injector.key_up(key)

        except Exception as exc:
            logger.debug("Key event error: %s", exc)

    def _handle_input_via_command(self, data: dict) -> dict:
        """通过 command 通道接收输入事件(WebRTC 方案复用)"""
        from ._input_injector import get_input_injector
        injector = get_input_injector()

        events = data.get("events", [])
        for event in events:
            evt_type = event.get("type", "")
            if evt_type in ("keydown", "keyup"):
                keysym = event.get("keysym", 0)
                self._handle_key_event(evt_type == "keydown", keysym)
            elif evt_type in ("mousemove", "mousedown", "mouseup"):
                try:
                    x, y = event.get("x", 0), event.get("y", 0)
                    injector.mouse_move(int(x), int(y))
                except Exception:
                    pass
            elif evt_type == "clipboard_set" and self._clipboard_enabled:
                from .remotedesktop_webrtc import _set_clipboard_text
                _set_clipboard_text(event.get("text", ""))
            elif evt_type == "key_combo":
                injector.key_combo(event.get("keys", []))
            elif evt_type == "text":
                injector.type_unicode(event.get("text", ""))
            elif evt_type == "sas":
                from ._sas_bridge import request_sas
                request_sas()
        return {"ok": True}

    def _set_params(self, data: dict) -> dict:
        """运行时热改画质/帧率(立即生效)。显示器切换需重连(RFB 帧缓冲尺寸固定)。"""
        fps_given = bool(data.get("fps"))
        quality_given = bool(data.get("quality"))
        if fps_given:
            self._max_fps = max(1, min(30, int(data["fps"])))
        if quality_given:
            self._jpeg_quality = max(10, min(95, int(data["quality"])))

        nc = self._active_native_client
        if nc is not None and (fps_given or quality_given):
            try:
                nc.reconfigure(
                    fps=self._max_fps if fps_given else None,
                    quality=self._jpeg_quality if quality_given else None,
                )
            except Exception as exc:
                logger.debug("VNC native reconfigure failed: %s", exc)

        src = self._active_capture_source
        if src is not None and fps_given and hasattr(src, "reconfigure_fps"):
            try:
                src.reconfigure_fps(self._max_fps)
            except Exception as exc:
                logger.debug("VNC capture source reconfigure_fps failed: %s", exc)

        resp = {"ok": True}
        if "monitor_index" in data:
            from ._screen_capture import normalize_monitor_index
            new_mi = normalize_monitor_index(data.get("monitor_index"))
            if new_mi != self._monitor_index:
                self._monitor_index = new_mi
                resp["monitor_requires_reconnect"] = True
        return resp

    def _list_monitors(self, data: dict) -> dict:
        from ._screen_capture import enumerate_monitors
        return {"ok": True, "monitors": enumerate_monitors()}

    def _session_dead(self) -> bool:
        if not self._running:
            return True
        t = self._tunnel_thread
        if t is not None and not t.is_alive():
            return True
        return False

    def _remote_desktop_allowed(self) -> bool:
        try:
            from .. import license_guard
            return bool(license_guard.is_allowed(self.module_name, "start_session"))
        except Exception as exc:
            logger.warning("VNC license check failed: %s", exc)
            return False

    def _stop_if_unlicensed(self) -> bool:
        if self._remote_desktop_allowed():
            return False
        logger.warning("VNC session stopped because license no longer allows remote desktop")
        self._running = False
        self._release_control_block()
        self._session_id = None
        return True

    def _stop_session(self, data: dict) -> dict:
        self._running = False
        self._release_control_block()
        self._session_id = None
        return {"ok": True}


# ---------------------------------------------------------------------------
# X11 Keysym → pyautogui key mapping
# ---------------------------------------------------------------------------

_KEYSYM_MAP = {
    0xFF08: "backspace", 0xFF09: "tab", 0xFF0D: "enter", 0xFF1B: "escape",
    0xFF63: "insert", 0xFFFF: "delete", 0xFF50: "home", 0xFF57: "end",
    0xFF55: "pageup", 0xFF56: "pagedown",
    0xFF51: "left", 0xFF52: "up", 0xFF53: "right", 0xFF54: "down",
    0xFFBE: "f1", 0xFFBF: "f2", 0xFFC0: "f3", 0xFFC1: "f4",
    0xFFC2: "f5", 0xFFC3: "f6", 0xFFC4: "f7", 0xFFC5: "f8",
    0xFFC6: "f9", 0xFFC7: "f10", 0xFFC8: "f11", 0xFFC9: "f12",
    0xFFE1: "shiftleft", 0xFFE2: "shiftright",
    0xFFE3: "ctrlleft", 0xFFE4: "ctrlright",
    0xFFE9: "altleft", 0xFFEA: "altright",
    0xFFEB: "winleft", 0xFFEC: "winright",
    0xFFE5: "capslock", 0xFF7F: "numlock", 0xFF14: "scrolllock",
    0xFF61: "printscreen", 0xFF13: "pause",
    0x0020: "space",
}


def _keysym_to_pyautogui(keysym: int) -> Optional[str]:
    if keysym in _KEYSYM_MAP:
        return _KEYSYM_MAP[keysym]
    # ASCII 可打印字符
    if 0x20 <= keysym <= 0x7E:
        return chr(keysym).lower()
    return None
