"""远程桌面模块 — WebRTC 方案 (aiortc)

使用 aiortc 建立 WebRTC 连接，推送屏幕视频 + 系统音频。
通过 pyautogui 模拟鼠标键盘输入。

关键设计：屏幕截取在独立线程中运行，通过 asyncio.Queue 喂帧给
VideoStreamTrack.recv()，避免阻塞 aiortc 事件循环导致连接断开。
"""
import asyncio
import collections
import logging
import queue
import struct
import threading
import time
from fractions import Fraction
from typing import Optional

from .base import BaseClientModule
from ._control_mode_mixin import ControlModeMixin

logger = logging.getLogger(__name__)

# aiortc 懒解析:开机不 import,首次建轨(开 WebRTC 会话)才拉入。
_MediaStreamTrack = None            # 懒解析:首次建轨时才 import aiortc
_ScreenCaptureTrackCls = None
_NativeH264VideoTrackCls = None
_SystemAudioTrackCls = None


def _media_stream_track_base():
    """返回 aiortc 的 MediaStreamTrack;不可用时返回 object(保持原降级语义)。"""
    global _MediaStreamTrack
    if _MediaStreamTrack is None:
        try:
            from aiortc.mediastreams import MediaStreamTrack as _base
            _MediaStreamTrack = _base
        except ImportError:
            _MediaStreamTrack = object
    return _MediaStreamTrack


def _to_native_monitor_index(monitor_index) -> int:
    """将 Python 侧归一化显示器索引映射到 classroom_media.exe 的 --monitor 参数。

    Python 约定: None / 1 = 主屏, 0 = 全部合并虚拟桌面, N >= 2 = 第 N 块显示器。
    Native 约定: -1 = 全部合并虚拟桌面, 0 = 主屏, 1+ = 副屏。
    """
    if monitor_index is None or monitor_index == "":
        return 0
    try:
        idx = int(monitor_index)
    except (TypeError, ValueError):
        return 0
    if idx <= 0:
        return -1
    if idx == 1:
        return 0
    return idx - 1


def _quality_to_bitrate_kbps(quality: int, max_width: int, max_height: int, fps: int) -> int:
    """将画质档位参数 (quality, max_width, max_height, fps) 映射为低延迟 H.264 码率 (kbps)。"""
    q = max(10, min(95, int(quality if quality is not None else 70)))
    w = max(160, int(max_width or 1920))
    h = max(120, int(max_height or 1080))
    f = max(1, min(60, int(fps or 15)))
    pixels = float(w * h)
    area_factor = (pixels / (1920.0 * 1080.0)) ** 0.40
    fps_factor = (f / 30.0) ** 0.35
    t = (q - 10.0) / 85.0
    q_factor = 0.42 + 1.38 * (t ** 2.5)
    kbps = int(round(4150.0 * area_factor * fps_factor * q_factor))
    return max(500, min(12000, kbps))


def _prefer_h264_codec(pc, sender) -> bool:
    """将视频 transceiver 的编解码优先级调整为 video/H264 (+ video/rtx) 优先于 VP8。"""
    try:
        from aiortc import RTCRtpSender
        caps = RTCRtpSender.getCapabilities("video")
        codecs = list(getattr(caps, "codecs", None) or [])
        if not codecs:
            return False
        h264 = [c for c in codecs if str(getattr(c, "mimeType", "")).lower() == "video/h264"]
        if not h264:
            return False
        rtx = [c for c in codecs if str(getattr(c, "mimeType", "")).lower() == "video/rtx"]
        others = [
            c for c in codecs
            if str(getattr(c, "mimeType", "")).lower() not in ("video/h264", "video/rtx")
        ]
        ordered = h264 + rtx + others
        for transceiver in pc.getTransceivers():
            if getattr(transceiver, "sender", None) is sender:
                transceiver.setCodecPreferences(ordered)
                logger.info(
                    "WebRTC video codec preferences set: %s",
                    [getattr(c, "mimeType", "") for c in ordered],
                )
                return True
    except Exception as exc:
        logger.debug("setCodecPreferences(H264) skipped: %s", exc)
    return False


def _hook_native_sender(sender, video_track) -> None:
    """将 aiortc RTCRtpSender 的 PLI/FIR 关键帧请求与 REMB 带宽估计转发到原生编码轨。"""
    if sender is None or video_track is None:
        return
    if hasattr(video_track, "request_keyframe") and hasattr(sender, "_send_keyframe"):
        orig_send_keyframe = sender._send_keyframe

        def _patched_send_keyframe():
            try:
                video_track.request_keyframe()
            except Exception as exc:
                logger.debug("native track request_keyframe failed: %s", exc)
            return orig_send_keyframe()

        sender._send_keyframe = _patched_send_keyframe

    if hasattr(video_track, "on_remb_bitrate") and hasattr(sender, "_handle_rtcp_packet"):
        orig_handle_rtcp = sender._handle_rtcp_packet

        async def _patched_handle_rtcp(packet):
            await orig_handle_rtcp(packet)
            try:
                from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, unpack_remb_fci
                if isinstance(packet, RtcpPsfbPacket) and packet.fmt == RTCP_PSFB_APP:
                    bitrate_bps, ssrcs = unpack_remb_fci(packet.fci)
                    if getattr(sender, "_ssrc", None) in ssrcs and bitrate_bps > 0:
                        video_track.on_remb_bitrate(int(bitrate_bps))
            except Exception:
                pass

        sender._handle_rtcp_packet = _patched_handle_rtcp


def _extract_negotiated_video_codec(sdp: str) -> str:
    """从 SDP answer 中解析协商出的首选视频编解码器名称（如 H264 / VP8）。"""
    in_video = False
    first_pt = None
    rtpmap = {}
    for raw_line in (sdp or "").splitlines():
        line = raw_line.strip()
        if line.startswith("m="):
            if line.startswith("m=video "):
                in_video = True
                parts = line.split()
                if len(parts) >= 4:
                    first_pt = parts[3]
            else:
                if in_video:
                    break
                in_video = False
        elif in_video and line.startswith("a=rtpmap:"):
            rest = line[len("a=rtpmap:"):]
            parts = rest.split(" ", 1)
            if len(parts) == 2:
                pt = parts[0].strip()
                codec = parts[1].split("/", 1)[0].strip()
                rtpmap[pt] = codec
    if first_pt and first_pt in rtpmap:
        return rtpmap[first_pt]
    return ""


def _png_dimensions(png: bytes) -> tuple:
    """从 PNG IHDR 头快速读取 (width, height)，无效数据时返回 (0, 0)。"""
    if isinstance(png, (bytes, bytearray)) and len(png) >= 24 and png[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack_from(">II", png, 16)
        if 0 < w <= 4096 and 0 < h <= 4096:
            return int(w), int(h)
    return 0, 0


# 静止画面下,同一帧最多每隔这么久重编码一次(维持 RTP 心跳 / 丢包恢复)。
STATIC_HEARTBEAT_S = 1.0


def _frames_equal(a, b) -> bool:
    """两帧是否逐像素完全相同(仅用于光标解耦模式的安全跳帧)。

    先用低分辨率近邻抽样 O(1) 快速否决运动画面（避免为运动帧分配 6~25MB numpy
    临时数组），仅在抽样相同时执行完整字节比对，保证 100% 精确语义（绝不误判静止）。
    """
    if a is None or b is None:
        return False
    if a is b:
        return True
    if (
        isinstance(getattr(a, "size", None), tuple)
        and isinstance(getattr(b, "size", None), tuple)
        and hasattr(a, "tobytes")
        and hasattr(b, "tobytes")
    ):
        try:
            if a.size != b.size or getattr(a, "mode", None) != getattr(b, "mode", None):
                return False
            w, h = a.size
            if w <= 0 or h <= 0:
                return True
            if hasattr(a, "resize") and hasattr(b, "resize"):
                sw, sh = min(w, 32), min(h, 18)
                if a.resize((sw, sh), 0).tobytes() != b.resize((sw, sh), 0).tobytes():
                    return False
            return a.tobytes() == b.tobytes()
        except Exception:
            return False
    try:
        import numpy as np
        na, nb = np.asarray(a), np.asarray(b)
        if na.shape != nb.shape or na.dtype != nb.dtype:
            return False
        if na.ndim >= 2 and na.shape[0] >= 16 and na.shape[1] >= 16:
            if not np.array_equal(na[::16, ::16], nb[::16, ::16]):
                return False
        return bool(np.array_equal(na, nb))
    except Exception:
        return False


def _should_emit_frame(img, last_img, now, last_emit_t, heartbeat_s, exact_skip=False):
    """是否需要(重新)编码送出当前帧。

    identity(同一帧对象,dxcam 静止时命中)零成本跳过。exact_skip=True(光标解耦模式)
    时,对"新对象但逐像素相同"的桌面帧(纯光标移动会产生这种帧)再做一次精确比对跳过;
    只跳字节完全相同的帧 —— 打字/滚动等真实变化必不相同,绝不漏发。两种跳过都按
    heartbeat_s 低频重发维持 RTP 心跳/丢包恢复。
    """
    if img is None:
        return False
    if img is last_img:
        return (now - last_emit_t) >= heartbeat_s
    if exact_skip and _frames_equal(img, last_img):
        return (now - last_emit_t) >= heartbeat_s
    return True


class RemoteDesktopWebRTCModule(ControlModeMixin, BaseClientModule):
    module_name = "remotedesktop_webrtc"

    def __init__(self):
        self._session_id: Optional[str] = None
        self._pc = None  # RTCPeerConnection
        self._running = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._webrtc_thread: Optional[threading.Thread] = None
        self._screen_width = 1920
        self._screen_height = 1080
        # 默认 15fps:屏幕远控用 15fps 已足够流畅,相比 30fps 直接减半采集/缩放/编码
        # CPU(弱配置/虚拟机尤甚)。可经 config.webrtc_max_fps 或老师端 set_params 调高。
        self._max_fps = 15
        self._monitor_index = None  # None=主屏(dxcam); 0=全部; 1+=指定显示器(mss)
        self._audio_enabled = False
        self._clipboard_enabled = True
        self._audio_track = None
        self._audio_op_lock = threading.Lock()
        self._video_track = None
        self._video_sender = None
        # 光标解耦:默认关(把光标烤进视频,兼容老网页/移动端);浏览器握手后开启。
        self._client_renders_cursor = False
        self._cursor_channel = None      # RTCDataChannel(client→browser 下发光标)
        self._cursor_thread = None
        self._cursor_running = False
        self._last_cursor_handle = 0
        self._input_only = False
        # 输入注入工作线程：把键鼠注入挪出 aiortc 媒体事件循环，避免操作时卡帧/闪屏
        self._input_queue: "queue.Queue" = queue.Queue()
        self._input_worker: Optional[threading.Thread] = None
        self._input_worker_running = False
        self._quality = 70
        self._hw_encode = "auto"
        self._use_native_capture = True
        self._native_cfg = None
        self._ice_servers_cfg = None
        self._init_control_mode()

    def configure(self, config, native_cfg=None):
        self._max_fps = getattr(config, "webrtc_max_fps", 15)
        self._screen_width = getattr(config, "webrtc_max_width", 1920)
        self._screen_height = getattr(config, "webrtc_max_height", 1080)
        self._hw_encode = getattr(config, "webrtc_hw_encode", "auto")
        self._use_native_capture = bool(getattr(config, "webrtc_use_native_capture", True))
        self._native_cfg = native_cfg

    # ------------------------------------------------------------------
    # BaseClientModule interface
    # ------------------------------------------------------------------

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "set_control_mode":
            return self._set_control_mode(data)
        if action == "start_session":
            return self._start_session(data)
        if action == "webrtc_signal":
            return self._handle_signal(data)
        if action == "input_event":
            return self._handle_input(data)
        if action == "set_params":
            return self._set_params(data)
        if action == "list_monitors":
            return self._list_monitors(data)
        if action == "stop_session":
            return self._stop_session(data)
        if action == "start_input_only":
            return self._start_input_only(data)
        if action == "stop_input_only":
            return self._stop_input_only(data)
        if action == "get_clipboard":
            return _get_clipboard_text() if self._clipboard_enabled else {"ok": True, "text": ""}
        return {"ok": False, "error": f"Unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": True}

    def get_status(self) -> dict:
        return {
            "active": self._session_id is not None,
            "session_id": self._session_id,
            "input_only": self._input_only,
            "control_mode": self._control_mode,
        }

    def get_config(self) -> dict:
        return {}

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def _start_session(self, data: dict) -> dict:
        session_id = data.get("session_id", "")
        self._audio_enabled = bool(data.get("enable_audio", False))
        self._clipboard_enabled = bool(data.get("enable_clipboard", True))

        # 会话级画质/显示器参数(可选；缺省沿用 configure 的默认)
        if data.get("fps"):
            self._max_fps = max(1, min(60, int(data["fps"])))
        if data.get("quality"):
            self._quality = max(10, min(95, int(data["quality"])))
        if data.get("max_width"):
            self._screen_width = max(160, int(data["max_width"]))
        if data.get("max_height"):
            self._screen_height = max(120, int(data["max_height"]))
        from ._screen_capture import normalize_monitor_index
        self._monitor_index = normalize_monitor_index(data.get("monitor_index"))
        self._ice_servers_cfg = data.get("ice_servers")

        # 始终清理旧 session（不管 _session_id 是否有值）
        self._cleanup()
        time.sleep(0.3)  # 等待旧线程/资源释放

        try:
            from aiortc import RTCPeerConnection  # noqa: F401
        except ImportError:
            return {"ok": False, "error": "aiortc not installed"}

        self._session_id = session_id
        self._running = True
        self._loop = asyncio.new_event_loop()

        result = {"ok": False}
        ready = threading.Event()

        def _run():
            asyncio.set_event_loop(self._loop)
            try:
                self._loop.run_until_complete(self._setup_webrtc(session_id, result, ready))
            except Exception as exc:
                logger.exception("WebRTC setup failed: %s", exc)
                result["ok"] = False
                result["error"] = str(exc)
                ready.set()

        self._webrtc_thread = threading.Thread(target=_run, daemon=True)
        self._webrtc_thread.start()
        ready.wait(timeout=12)

        if not result.get("ok"):
            self._cleanup()

        return result

    async def _setup_webrtc(self, session_id: str, result: dict, ready: threading.Event):
        from aiortc import RTCPeerConnection, RTCSessionDescription

        config = None
        try:
            from aiortc import RTCConfiguration, RTCIceServer
            ice_list = []
            raw_servers = self._ice_servers_cfg if isinstance(self._ice_servers_cfg, list) else []
            for item in raw_servers:
                if isinstance(item, str) and item.strip():
                    ice_list.append(RTCIceServer(urls=[item.strip()]))
                elif isinstance(item, dict):
                    raw_urls = item.get("urls") or item.get("url")
                    if isinstance(raw_urls, str):
                        urls = [raw_urls.strip()] if raw_urls.strip() else []
                    elif isinstance(raw_urls, list):
                        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
                    else:
                        urls = []
                    if not urls:
                        continue
                    kwargs = {"urls": urls}
                    username = str(item.get("username") or "").strip()
                    credential = str(item.get("credential") or "").strip()
                    if username:
                        kwargs["username"] = username
                    if credential:
                        kwargs["credential"] = credential
                    ice_list.append(RTCIceServer(**kwargs))
            if not ice_list:
                ice_list = [RTCIceServer(urls=["stun:stun.l.google.com:19302"])]
            config = RTCConfiguration(iceServers=ice_list)
        except Exception as exc:
            logger.warning("Failed to build aiortc RTCConfiguration: %s", exc)

        pc = RTCPeerConnection(configuration=config) if config else RTCPeerConnection()
        self._pc = pc

        gathered_candidates = []

        @pc.on("icecandidate")
        def on_ice_candidate(candidate):
            if candidate:
                gathered_candidates.append({
                    "candidate": candidate.candidate,
                    "sdpMid": candidate.sdpMid,
                    "sdpMLineIndex": candidate.sdpMLineIndex,
                })

        @pc.on("connectionstatechange")
        async def on_state_change():
            state = pc.connectionState
            logger.info("WebRTC connection state: %s", state)
            if state == "connected":
                vt = self._video_track
                if vt is not None and hasattr(vt, "request_keyframe"):
                    try:
                        vt.request_keyframe()
                    except Exception:
                        pass
            elif state in ("failed", "closed"):
                self._running = False

        # ICE 诊断 —— 连接卡在 connecting/超时时,这两条状态轨迹能定位 ICE 在哪一步断:
        # iceConnectionState new→checking→(connected|failed),gathering new→gathering→complete。
        @pc.on("iceconnectionstatechange")
        async def on_ice_conn_state():
            logger.info("WebRTC ICE connection state: %s", pc.iceConnectionState)

        @pc.on("icegatheringstatechange")
        async def on_ice_gather_state():
            logger.info("WebRTC ICE gathering state: %s", pc.iceGatheringState)

        # 输入 DataChannel —— 由 offerer(本端)创建，浏览器侧通过 ondatachannel 接收。
        # 鼠标键盘走有序可靠的 DataChannel(替代每 16ms 一次的 HTTP POST)，
        # 消除乱序导致的"按键卡住"，延迟更低。HTTP /input 仍保留为降级路径。
        try:
            input_channel = pc.createDataChannel("input", ordered=True)

            @input_channel.on("message")
            def on_input_message(message):
                try:
                    import json as _json
                    payload = _json.loads(message) if isinstance(message, (str, bytes, bytearray)) else message
                except Exception as exc:
                    logger.debug("input datachannel parse error: %s", exc)
                    return
                if isinstance(payload, dict):
                    try:
                        caps = payload.get("cursor_caps")
                        if isinstance(caps, dict) and "overlay" in caps:
                            if caps.get("overlay"):
                                self._enable_cursor_decouple()
                            else:
                                self._disable_cursor_decouple()
                        if "audio_enable" in payload:
                            self._schedule_audio_enabled(bool(payload.get("audio_enable")))
                        if payload.get("request_keyframe"):
                            self._request_video_keyframe()
                    except Exception as exc:
                        logger.debug("control datachannel parse error: %s", exc)
                    self._process_events(payload.get("events", []))
        except Exception as exc:
            logger.warning("createDataChannel(input) 失败，将仅靠 HTTP /input: %s", exc)

        # 光标 DataChannel —— client→browser 下发光标位置/形状(浏览器握手声明
        # cursor_caps.overlay 后才会真正发数据;创建失败则光标解耦不可用,回落
        # 到默认的"烤进视频"模式(_client_renders_cursor 保持 False)。
        try:
            self._cursor_channel = pc.createDataChannel("cursor", ordered=True)
        except Exception as exc:
            logger.warning("createDataChannel(cursor) 失败,光标解耦不可用: %s", exc)
            self._cursor_channel = None

        video_track = None
        use_native = False
        if getattr(self, "_use_native_capture", True):
            try:
                from .screenbroadcast_capture_native import native_capture_available
                if native_capture_available(self._native_cfg):
                    bitrate_kbps = _quality_to_bitrate_kbps(
                        self._quality, self._screen_width, self._screen_height, self._max_fps
                    )
                    candidate = native_h264_track_cls()(
                        max_fps=self._max_fps,
                        max_width=self._screen_width,
                        max_height=self._screen_height,
                        bitrate_kbps=bitrate_kbps,
                        monitor_index=self._monitor_index,
                        loop=self._loop,
                        owner=self,
                    )
                    if candidate.start():
                        video_track = candidate
                        use_native = True
            except Exception as exc:
                logger.warning("Native H.264 capture unavailable, falling back to Python: %s", exc)

        if video_track is None:
            if str(getattr(self, "_hw_encode", "auto")) not in ("off", ""):
                try:
                    from ._hw_h264 import install_hw_h264
                    install_hw_h264(str(self._hw_encode))
                except Exception as exc:
                    logger.warning("hw h264 install failed, using software: %s", exc)

            # 创建屏幕视频轨道（独立截屏线程 + asyncio.Queue）
            video_track = screen_capture_track_cls()(
                max_fps=self._max_fps,
                max_width=self._screen_width,
                max_height=self._screen_height,
                monitor_index=self._monitor_index,
                loop=self._loop,
                owner=self,
            )

        self._video_track = video_track
        sender = pc.addTrack(video_track)
        self._video_sender = sender
        _prefer_h264_codec(pc, sender)
        if use_native:
            _hook_native_sender(sender, video_track)

        # 音频轨道：始终在初始 Offer 预协商 SendOnly 音轨，默认暂停(零设备占用/零发包)，
        # 会话期间支持通过 DataChannel 或 set_params 毫秒级热开关，无需重连。
        try:
            audio_track = system_audio_track_cls()(
                enabled=self._audio_enabled,
                loop=self._loop,
            )
            self._audio_track = audio_track
            pc.addTrack(audio_track)
            logger.info("Audio track pre-negotiated (initial enabled=%s)", self._audio_enabled)
        except Exception as exc:
            logger.warning("Failed to create audio track: %s", exc)
            self._audio_track = None

        # 创建 offer
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        # 等待 ICE gathering
        await asyncio.sleep(2)

        # 诊断:打印本端 offer 实际带出的候选(host=本机网卡IP / srflx=STUN映射 /
        # relay=TURN)。桥接后仍连不上时,看这里有没有"对端能路由到"的 host 候选,
        # 以及 STUN 是否拿到 srflx。完全没有候选 = 网卡枚举/防火墙出站被拦。
        _log_sdp_candidates("offer", pc.localDescription.sdp)

        result["ok"] = True
        result["sdp_offer"] = {
            "type": pc.localDescription.type,
            "sdp": pc.localDescription.sdp,
        }
        result["ice_candidates"] = gathered_candidates
        result["gathering_done"] = True
        ready.set()

        # 保持事件循环运行（aiortc 内部任务需要）
        while self._running:
            if self._stop_if_unlicensed():
                break
            vt_now = self._video_track
            if getattr(vt_now, "is_native_h264", False) and not getattr(vt_now, "_running", True):
                if not self._swap_to_python_video_track("native H.264 process exited mid-session"):
                    self._running = False
                    break
            await asyncio.sleep(0.5)

        # 清理 —— 先停采集轨道(释放 dxcam + 退出采集线程),再关 pc。
        # 连接自行 closed/failed 时走这里,无需等前端 destroySession 往返,
        # 缩短采集线程泄漏窗口(防 CPU 累积)。force-stop 路径由 _cleanup 兜底。
        vt = self._video_track
        if vt is not None:
            try:
                vt.stop()
            except Exception:
                pass
        at = self._audio_track
        if at is not None:
            try:
                at.stop()
            except Exception:
                pass
        await pc.close()

    def _handle_signal(self, data: dict) -> dict:
        if not self._pc or not self._loop:
            return {"ok": False, "error": "No active session"}

        signal_type = data.get("type", "")

        try:
            if signal_type == "poll":
                return {"ok": True, "gathering_done": True}

            if signal_type == "answer":
                sdp = data.get("sdp", "")
                future = asyncio.run_coroutine_threadsafe(
                    self._set_remote_description(sdp), self._loop
                )
                future.result(timeout=5)
                extra_candidates = data.get("candidates")
                if isinstance(extra_candidates, list):
                    for cand in extra_candidates:
                        if isinstance(cand, dict) and cand.get("candidate"):
                            cfut = asyncio.run_coroutine_threadsafe(
                                self._add_ice_candidate(cand), self._loop
                            )
                            cfut.result(timeout=5)
                return {"ok": True, "gathering_done": True}

            elif signal_type == "candidate":
                candidate = data.get("candidate")
                if candidate:
                    future = asyncio.run_coroutine_threadsafe(
                        self._add_ice_candidate(candidate), self._loop
                    )
                    future.result(timeout=5)
                return {"ok": True, "gathering_done": True}

        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        return {"ok": False, "error": f"Unknown signal type: {signal_type}"}

    def _swap_to_python_video_track(self, reason: str) -> bool:
        """热替换原生 H.264 轨为 Python ScreenCaptureTrack（防非 H264 协商或子进程异常退出导致黑屏）。"""
        sender = self._video_sender
        old_track = self._video_track
        if sender is None or not hasattr(sender, "replaceTrack"):
            return False
        logger.warning("Switching remote desktop video track to Python fallback (%s)", reason)
        if old_track is not None:
            try:
                old_track.stop()
            except Exception:
                pass
        if str(getattr(self, "_hw_encode", "auto")) not in ("off", ""):
            try:
                from ._hw_h264 import install_hw_h264
                install_hw_h264(str(self._hw_encode))
            except Exception:
                pass
        try:
            fallback = screen_capture_track_cls()(
                max_fps=self._max_fps,
                max_width=self._screen_width,
                max_height=self._screen_height,
                monitor_index=self._monitor_index,
                loop=self._loop,
                owner=self,
            )
            self._video_track = fallback
            sender.replaceTrack(fallback)
            return True
        except Exception as exc:
            logger.warning("replaceTrack to Python fallback failed: %s", exc)
            return False

    async def _set_remote_description(self, sdp: str):
        from aiortc import RTCSessionDescription
        answer = RTCSessionDescription(sdp=sdp, type="answer")
        codec = _extract_negotiated_video_codec(sdp)
        track = self._video_track
        if codec and codec.upper() != "H264" and getattr(track, "is_native_h264", False):
            # 在 setRemoteDescription 启动 RTP 发送循环之前替换轨道，绝不把 Annex-B H.264 喂给 VP8 打包器
            self._swap_to_python_video_track(f"browser negotiated {codec} instead of H264")
            track = self._video_track
        await self._pc.setRemoteDescription(answer)
        logger.info("WebRTC remote description set (negotiated video codec=%s)", codec or "unknown")
        if track is not None and hasattr(track, "request_keyframe"):
            try:
                track.request_keyframe()
            except Exception:
                pass

    async def _add_ice_candidate(self, candidate_data: dict):
        candidate_str = candidate_data.get("candidate", "")
        sdp_mid = candidate_data.get("sdpMid", "")
        sdp_mline_index = candidate_data.get("sdpMLineIndex", 0)
        if not candidate_str:
            return
        logger.info("WebRTC remote(browser) ICE candidate: %s", _summ_candidate(candidate_str))
        try:
            from aiortc.sdp import candidate_from_sdp
            candidate = candidate_from_sdp(candidate_str)
            candidate.sdpMid = sdp_mid
            candidate.sdpMLineIndex = sdp_mline_index
            await self._pc.addIceCandidate(candidate)
        except Exception as exc:
            logger.warning("Failed to add ICE candidate: %s", exc)

    def _handle_input(self, data: dict) -> dict:
        """HTTP /input 降级路径(DataChannel 不可用时使用)。"""
        try:
            self._process_events(data.get("events", []))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    def _process_events(self, events) -> None:
        """入队输入事件 —— DataChannel 与 HTTP /input 共用。

        关键：实际注入在独立工作线程里做，绝不在 aiortc 媒体事件循环里同步执行，
        否则鼠标高频移动会阻塞 recv()/编码 → 画面卡顿、闪屏。
        """
        if not events:
            return
        self._ensure_input_worker()
        try:
            self._input_queue.put_nowait(events)
        except Exception:
            pass

    def _ensure_input_worker(self) -> None:
        if self._input_worker and self._input_worker.is_alive():
            return
        self._input_worker_running = True
        self._input_worker = threading.Thread(target=self._input_worker_loop, daemon=True)
        self._input_worker.start()

    def _input_worker_loop(self) -> None:
        while self._input_worker_running:
            try:
                events = self._input_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if events is None:
                break
            try:
                self._inject_events(events)
            except Exception as exc:
                logger.debug("inject error: %s", exc)

    def _inject_events(self, events) -> None:
        """实际键鼠注入（在工作线程中按序执行）。"""
        if not events:
            return

        # 锁屏/登录界面时，把本注入线程绑到 Winlogon 桌面，使 SendInput 打到锁屏桌面
        # （否则注入只落在 default 桌面、锁屏时无效）。Interception 驱动注入不受影响。
        try:
            from ..secure_capture import follow_input_desktop_for_injection
            follow_input_desktop_for_injection()
        except Exception:
            logger.debug("follow input desktop failed", exc_info=True)

        try:
            from ._input_injector import get_input_injector
            injector = get_input_injector()

            # 坐标换算：前端发归一化坐标(0.0~1.0)，按"被采集显示器的真实分辨率 + 偏移"
            # 还原到虚拟桌面绝对像素 —— 与推流缩放(如流畅档 720p)无关，也天然兼容多显示器。
            import ctypes
            user32 = ctypes.windll.user32
            track = self._video_track
            # 优先用采集轨道的真实几何；input-only(广播)无轨道时回退主屏尺寸。
            cap_w = int(getattr(track, "cap_width", 0) or 0) or (user32.GetSystemMetrics(0) or 1920)
            cap_h = int(getattr(track, "cap_height", 0) or 0) or (user32.GetSystemMetrics(1) or 1080)
            off_x = int(getattr(track, "cap_left", 0) or 0)
            off_y = int(getattr(track, "cap_top", 0) or 0)

            def _resolve_coords(evt):
                x, y = evt.get("x", 0), evt.get("y", 0)
                if evt.get("normalized"):
                    return int(x * cap_w) + off_x, int(y * cap_h) + off_y
                # 兼容旧的像素坐标路径
                return int(x) + off_x, int(y) + off_y

            def _btn_name(bn: int) -> str:
                return "left" if bn == 0 else ("right" if bn == 2 else "middle")

            for event in events:
                evt_type = event.get("type", "")

                if evt_type == "mousemove":
                    x, y = _resolve_coords(event)
                    injector.mouse_move(x, y)

                elif evt_type == "mousedown":
                    injector.mouse_button(_btn_name(event.get("button", 0)), True)

                elif evt_type == "mouseup":
                    injector.mouse_button(_btn_name(event.get("button", 0)), False)

                elif evt_type == "click":
                    x, y = _resolve_coords(event)
                    injector.mouse_click(x, y, _btn_name(event.get("button", 0)))

                elif evt_type == "dblclick":
                    x, y = _resolve_coords(event)
                    injector.mouse_click(x, y, "left")
                    injector.mouse_click(x, y, "left")

                elif evt_type == "scroll":
                    clicks = event.get("clicks", 0)
                    if not clicks:
                        # 兼容旧格式
                        dy = event.get("deltaY", 0)
                        clicks = int(-dy / 120) if dy else 0
                    if clicks:
                        injector.scroll(int(clicks))

                elif evt_type == "clipboard_set":
                    if self._clipboard_enabled:
                        text = event.get("text", "")
                        _set_clipboard_text(text)

                elif evt_type == "keydown":
                    mapped = _map_key(event.get("key", ""), event.get("code", ""))
                    if mapped:
                        injector.key_down(mapped)

                elif evt_type == "keyup":
                    mapped = _map_key(event.get("key", ""), event.get("code", ""))
                    if mapped:
                        injector.key_up(mapped)

                elif evt_type == "key_combo":
                    # 组合键(Win / Alt+Tab / Ctrl+Shift+Esc / Alt+F4 / Esc / PrtSc...)
                    # 前端直接下发注入器键名(ctrl/shift/alt/win/tab/escape/f4/...)，
                    # 不走 _map_key(那是 DOM e.key 映射)。
                    injector.key_combo(event.get("keys", []))

                elif evt_type == "text":
                    # 手机软键盘输入的文本(含中文)，Unicode 方式键入
                    injector.type_unicode(event.get("text", ""))

                elif evt_type == "sas":
                    # Ctrl+Alt+Del —— 普通注入无法触发，转交 watchdog(LocalSystem)
                    from ._sas_bridge import request_sas
                    request_sas()

        except Exception as exc:
            logger.debug("process_events error: %s", exc)

    def _schedule_audio_enabled(self, enabled: bool) -> None:
        """在后台线程池串行同步音频开关，绝不阻塞 aiortc 媒体事件循环。"""
        want = bool(enabled)
        self._audio_enabled = want
        loop = self._loop
        if loop is not None:
            try:
                loop.run_in_executor(None, self._sync_desired_audio_enabled)
                return
            except Exception:
                pass
        self._sync_desired_audio_enabled()

    def _sync_desired_audio_enabled(self) -> dict:
        with self._audio_op_lock:
            return self._apply_audio_enabled_locked(bool(self._audio_enabled))

    def _apply_audio_enabled(self, enabled: bool) -> dict:
        """实时热开关系统音频采集与发包（无需重建 WebRTC 连接）。"""
        with self._audio_op_lock:
            self._audio_enabled = bool(enabled)
            return self._apply_audio_enabled_locked(self._audio_enabled)

    def _apply_audio_enabled_locked(self, want: bool) -> dict:
        track = self._audio_track
        if track is None:
            if want:
                self._audio_enabled = False
            return {"ok": True, "audio_enabled": False, "audio_available": False, "audio_reason": "audio track unavailable"}
        try:
            avail, reason = track.set_enabled(want)
            effective = bool(want and avail)
            if want and not avail:
                self._audio_enabled = False
            return {
                "ok": True,
                "audio_enabled": effective,
                "audio_available": bool(avail),
                **({"audio_reason": reason} if reason else {}),
            }
        except Exception as exc:
            logger.warning("audio track set_enabled(%s) failed: %s", want, exc)
            if want:
                self._audio_enabled = False
            return {"ok": True, "audio_enabled": False, "audio_available": False, "audio_reason": str(exc)}

    def _set_params(self, data: dict) -> dict:
        """运行时热改画质/帧率/显示器/远端声音 —— 立即生效。"""
        req_sid = data.get("session_id")
        if req_sid:
            if not self._running or not self._session_id or self._session_id != req_sid:
                return {"ok": True, "ignored": True}
        video_changed = False
        if data.get("fps"):
            self._max_fps = max(1, min(60, int(data["fps"])))
            video_changed = True
        if data.get("quality"):
            self._quality = max(10, min(95, int(data["quality"])))
            video_changed = True
        if data.get("max_width"):
            self._screen_width = max(160, int(data["max_width"]))
            video_changed = True
        if data.get("max_height"):
            self._screen_height = max(120, int(data["max_height"]))
            video_changed = True
        if "monitor_index" in data:
            from ._screen_capture import normalize_monitor_index
            self._monitor_index = normalize_monitor_index(data.get("monitor_index"))
            video_changed = True

        if video_changed:
            track = self._video_track
            if track is not None:
                try:
                    bitrate_kbps = _quality_to_bitrate_kbps(
                        self._quality, self._screen_width, self._screen_height, self._max_fps
                    )
                    reconf_kwargs = dict(
                        max_fps=self._max_fps,
                        max_width=self._screen_width,
                        max_height=self._screen_height,
                        monitor_index=self._monitor_index,
                    )
                    try:
                        track.reconfigure(bitrate_kbps=bitrate_kbps, **reconf_kwargs)
                    except TypeError:
                        track.reconfigure(**reconf_kwargs)
                except Exception as exc:
                    logger.warning("video track reconfigure failed: %s", exc)

        resp = {"ok": True}
        if "enable_audio" in data:
            audio_res = self._apply_audio_enabled(bool(data["enable_audio"]))
            resp.update({k: v for k, v in audio_res.items() if k != "ok"})
        return resp

    def _list_monitors(self, data: dict) -> dict:
        from ._screen_capture import enumerate_monitors
        return {"ok": True, "monitors": enumerate_monitors()}

    # ------------------------------------------------------------------
    # Cursor decouple (浏览器自绘光标: client 只下发位置/形状,不再烤进视频)
    # ------------------------------------------------------------------

    def _enable_cursor_decouple(self) -> None:
        """浏览器声明它会自绘光标 → 停止把光标烤进视频,启动光标下发线程。"""
        if self._client_renders_cursor:
            return
        if self._cursor_channel is None:
            logger.warning("browser requested cursor overlay but cursor channel unavailable; keeping cursor baked in")
            return
        self._client_renders_cursor = True
        self._last_cursor_handle = 0
        track = self._video_track
        if track is not None and hasattr(track, "set_with_cursor"):
            try:
                track.set_with_cursor(False)
            except Exception as exc:
                logger.debug("video track set_with_cursor(False) failed: %s", exc)
        logger.info("cursor decouple enabled (browser will render cursor overlay)")
        self._ensure_cursor_sender()

    def _disable_cursor_decouple(self) -> None:
        """浏览器请求暂时将光标烤进视频流(例如录制期间) → 恢复 with_cursor=True 并隐藏前端覆盖层。"""
        if not self._client_renders_cursor:
            return
        self._client_renders_cursor = False
        self._last_cursor_handle = 0
        track = self._video_track
        if track is not None and hasattr(track, "set_with_cursor"):
            try:
                track.set_with_cursor(True)
            except Exception as exc:
                logger.debug("video track set_with_cursor(True) failed: %s", exc)
        ch = self._cursor_channel
        if ch is not None and getattr(ch, "readyState", None) == "open":
            import json as _json
            self._cursor_send(
                ch,
                _json.dumps({"t": "pos", "x": 0.0, "y": 0.0, "vis": False}),
                require_decoupled=False,
            )
        self._request_video_keyframe()
        logger.info("cursor decouple suspended (client baking cursor into video)")

    def _request_video_keyframe(self) -> None:
        """请求视频编码器立即输出关键帧(录制首帧对齐或光标模式切换)。"""
        vt = self._video_track
        if vt is not None and hasattr(vt, "request_keyframe"):
            try:
                vt.request_keyframe()
                return
            except Exception as exc:
                logger.debug("video track request_keyframe failed: %s", exc)
        sender = self._video_sender
        loop = self._loop
        if sender is not None and hasattr(sender, "_send_keyframe") and loop is not None:
            try:
                loop.call_soon_threadsafe(sender._send_keyframe)
            except Exception:
                pass

    def _ensure_cursor_sender(self) -> None:
        if self._cursor_thread and self._cursor_thread.is_alive():
            return
        self._cursor_running = True
        self._cursor_thread = threading.Thread(target=self._cursor_sender_loop, daemon=True)
        self._cursor_thread.start()

    def _cursor_sender_loop(self) -> None:
        """独立轻量线程:~25fps 读光标 → 归一化坐标 + 形状 PNG 经 DataChannel 下发。

        与视频流水线解耦:即使 dxcam 因纯光标移动不产新帧,光标也照常更新。
        """
        import base64 as _b64
        import json as _json
        from ._cursor_overlay import cursor_snapshot, render_cursor_png
        # GetCursorInfo/GetCursorPos 仅在【调用线程绑定到当前输入桌面】时返回真实光标
        # (MSDN)。客户端常以 LocalSystem 运行,本线程默认桌面未必等于输入桌面 →
        # cursor_snapshot() 读到 visible=False / handle=0 → 浏览器覆盖层拿不到形状/位置
        # → 远控看不到鼠标(且时有时无:取决于默认桌面是否恰好等于输入桌面)。采集线程
        # 与注入线程都已各自跟随输入桌面,本读光标线程必须同样跟随才能读到真实光标。
        try:
            from ..secure_capture import follow_input_desktop_for_injection
        except Exception:
            follow_input_desktop_for_injection = None
        last_state = None
        last_desk_follow = 0.0
        while self._cursor_running and self._running:
            if self._stop_if_unlicensed():
                break
            if not self._client_renders_cursor:
                last_state = None
                self._last_cursor_handle = 0
                time.sleep(0.05)
                continue
            try:
                track = self._video_track
                ch = self._cursor_channel
                if track is None or ch is None or ch.readyState != "open":
                    time.sleep(0.05); continue
                # 跟随输入桌面(节流 0.5s:输入桌面极少变,且 OpenInputDesktop 每帧调用
                # 偏重)。必须在读光标之前——否则 GetCursorInfo 落在错误桌面上读不到光标。
                if follow_input_desktop_for_injection is not None:
                    _now_follow = time.time()
                    if _now_follow - last_desk_follow >= 0.5:
                        last_desk_follow = _now_follow
                        try:
                            follow_input_desktop_for_injection()
                        except Exception:
                            logger.debug("cursor sender follow desktop failed", exc_info=True)
                cw = int(getattr(track, "cap_width", 0) or 0)
                chh = int(getattr(track, "cap_height", 0) or 0)
                ox = int(getattr(track, "cap_left", 0) or 0)
                oy = int(getattr(track, "cap_top", 0) or 0)
                snap = cursor_snapshot()
                if not snap or cw <= 0 or chh <= 0:
                    time.sleep(0.04); continue
                vis = bool(snap["visible"])
                if vis and snap["handle"] != self._last_cursor_handle:
                    blob = render_cursor_png(snap["handle"])
                    if blob:
                        png, hx, hy = blob
                        w, h = _png_dimensions(png)
                        shape_msg = {
                            "t": "shape",
                            "png": _b64.b64encode(png).decode("ascii"),
                            "hx": hx,
                            "hy": hy,
                        }
                        if w > 0 and h > 0:
                            shape_msg["w"] = w
                            shape_msg["h"] = h
                        self._cursor_send(ch, _json.dumps(shape_msg))
                        self._last_cursor_handle = snap["handle"]
                nx = (snap["x"] - ox) / cw
                ny = (snap["y"] - oy) / chh
                cur_state = (nx, ny, vis, cw, chh)
                if cur_state != last_state:
                    last_state = cur_state
                    self._cursor_send(ch, _json.dumps({
                        "t": "pos", "x": nx, "y": ny, "vis": vis, "cw": cw, "ch": chh,
                    }))
            except Exception as exc:
                logger.debug("cursor sender error: %s", exc)
            time.sleep(0.04)   # ~25fps

    def _cursor_send(self, ch, text: str, require_decoupled: bool = True) -> None:
        """在 aiortc 事件循环线程上发送(DataChannel.send 非线程安全)。

        require_decoupled=True 时在事件循环线程上二次核验 _client_renders_cursor，
        避免 _cursor_sender_loop 并发排队的 vis=True 晚于 _disable_cursor_decouple 的
        vis=False 发出，导致录制期间页面残留冻结的 DOM 光标。
        """
        loop = self._loop
        if loop is None:
            return

        def _dispatch():
            if require_decoupled and not self._client_renders_cursor:
                return
            if getattr(ch, "readyState", None) == "open":
                ch.send(text)

        try:
            loop.call_soon_threadsafe(_dispatch)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Input-only mode (广播键鼠: 仅接收输入, 不启动屏幕捕获)
    # ------------------------------------------------------------------

    def _start_input_only(self, data: dict) -> dict:
        """启动 input-only 模式 — 不创建 WebRTC 连接, 仅接收键鼠事件"""
        session_id = data.get("session_id", "")
        self._session_id = session_id
        self._input_only = True
        logger.info("Input-only mode started (session=%s)", session_id)
        return {"ok": True}

    def _stop_input_only(self, data: dict) -> dict:
        """停止 input-only 模式"""
        self._input_only = False
        self._session_id = None
        logger.info("Input-only mode stopped")
        return {"ok": True}

    def _session_dead(self) -> bool:
        if not self._running:
            return True
        t = self._webrtc_thread
        if t is not None and not t.is_alive():
            return True
        return False

    def _remote_desktop_allowed(self) -> bool:
        try:
            from .. import license_guard
            return bool(license_guard.is_allowed(self.module_name, "start_session"))
        except Exception as exc:
            logger.warning("WebRTC license check failed: %s", exc)
            return False

    def _stop_if_unlicensed(self) -> bool:
        if self._remote_desktop_allowed():
            return False
        logger.warning("WebRTC session stopped because license no longer allows remote desktop")
        self._running = False
        self._session_id = None
        self._input_only = False
        self._input_worker_running = False
        self._cursor_running = False
        self._release_control_block()
        try:
            self._input_queue.put_nowait(None)
        except Exception:
            pass
        return True

    def _stop_session(self, data: dict) -> dict:
        self._cleanup()
        return {"ok": True}

    def _cleanup(self):
        self._running = False
        self._session_id = None
        self._input_only = False
        # 释放仅老师封锁 + 停看门狗 + 复位模式
        self._release_control_block()

        # 停止输入工作线程
        self._input_worker_running = False
        try:
            self._input_queue.put_nowait(None)
        except Exception:
            pass
        self._input_worker = None

        # 停止光标下发线程
        self._cursor_running = False
        self._cursor_thread = None
        self._cursor_channel = None
        self._client_renders_cursor = False
        self._last_cursor_handle = 0

        # 停止屏幕采集轨道 —— 关键修复:必须在这里显式 stop()。
        # aiortc 只在 RTP 发送循环的 finally 里 stop track,而连接在 ICE 阶段
        # 就失败时(虚拟机 NAT 网络 connecting→closed)该循环从未启动,pc.close()
        # 不会停轨道。否则采集线程(dxcam grab + 30fps LANCZOS 缩放)永不退出,
        # 也不会经 broker 释放 dxcam 相机 → 前端失败重连每次泄漏一个满载采集线程,
        # 弱配置(虚拟机少 vCPU)CPU 被耗尽 → 整机卡死、客户端掉线。
        track = self._video_track
        if track is not None:
            try:
                track.stop()
            except Exception:
                logger.debug("video track stop failed", exc_info=True)
            cap_t = getattr(track, "_capture_thread", None)
            try:
                if cap_t is not None and cap_t.is_alive():
                    cap_t.join(timeout=3)
            except Exception:
                pass

        # 停止音频轨道（在等待 webrtc 线程退出前先唤醒并关闭，避免 recv 挂起卡死 join）
        audio_track = self._audio_track
        if audio_track is not None:
            try:
                audio_track.stop()
            except Exception:
                logger.debug("audio track stop failed", exc_info=True)

        # 先等待线程自然退出（_setup_webrtc 检测到 _running=False 后会
        # 调用 pc.close() 再返回，run_until_complete 正常结束）
        t = self._webrtc_thread
        if t and t.is_alive():
            t.join(timeout=5)

        # 如果线程仍未退出，强制停止事件循环
        loop = self._loop
        if t and t.is_alive() and loop:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
            t.join(timeout=2)

        self._pc = None
        self._loop = None
        self._webrtc_thread = None
        self._video_track = None
        self._video_sender = None
        self._audio_track = None


# ---------------------------------------------------------------------------
# 屏幕捕获 VideoStreamTrack（独立线程截屏 + asyncio.Queue 传帧）
# ---------------------------------------------------------------------------

def screen_capture_track_cls():
    """首次调用时 import aiortc 并构造 ScreenCaptureTrack,之后复用缓存。"""
    global _ScreenCaptureTrackCls
    if _ScreenCaptureTrackCls is None:
        _base = _media_stream_track_base()

        class ScreenCaptureTrack(_base):
            """将 mss 屏幕截图包装为 aiortc VideoStreamTrack。

            关键：截屏在独立后台线程中运行，不阻塞 aiortc 事件循环。
            """

            kind = "video"

            def __init__(self, max_fps=30, max_width=1920, max_height=1080, monitor_index=None, loop=None, owner=None, exact_skip=False):
                if _base is not object:
                    super().__init__()

                self._max_fps = max_fps
                self._max_width = max_width
                self._max_height = max_height
                self._monitor_index = monitor_index
                self._exact_skip = bool(exact_skip)
                # 拥有该采集轨道的模块(RemoteDesktopWebRTCModule);采集线程借此读取
                # 光标解耦标志(owner._client_renders_cursor)—— 单一真值,不在 track 上
                # 另存一份易失步的副本。owner=None(如独立测试构造)时按未解耦对待。
                self._owner = owner
                # 截屏线程检测到该值变化 → 经摄屏中枢重新 acquire 切换显示器
                self._active_monitor_index = monitor_index
                # 当前采集显示器的真实分辨率与左上角偏移(输入坐标换算用，与推流缩放无关)
                self.cap_left = 0
                self.cap_top = 0
                self.cap_width = 0
                self.cap_height = 0
                self._frame_count = 0
                # 墙钟时间戳基准:静止跳帧后帧间隔不再均匀,pts 必须反映真实流逝时间。
                self._pts_origin = None
                self._last_pts = -1
                self._running = True
                self._loop = loop

                # 线程安全队列：截屏线程 → recv()
                self._queue: queue.Queue = queue.Queue(maxsize=2)

                # 启动截屏线程
                self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
                self._capture_thread.start()

            def _capture_loop(self):
                """独立线程:持续截屏并放入队列(经共享摄屏中枢,避免与录像/其它功能争 dxcam)"""
                import av
                from PIL import Image
                from ._capture_broker import acquire as _acquire_capture

                def _open(mi):
                    return _acquire_capture(monitor_index=mi, target_fps=self._max_fps)

                source = _open(self._monitor_index)
                self._active_monitor_index = self._monitor_index
                active_fps = self._max_fps
                self.cap_left, self.cap_top = source.left, source.top
                self.cap_width, self.cap_height = source.width, source.height
                logger.info("Screen capture thread started: %dx%d @ %dfps (backend=%s, monitor=%s, offset=%d,%d)",
                             source.width, source.height, self._max_fps, source.backend,
                             self._monitor_index, source.left, source.top)
                last_img = None      # 上一次编码送出的原始采集帧对象(identity 判静止)
                last_emit_t = 0.0
                try:
                    while self._running:
                        t0 = time.time()
                        frame_interval = 1.0 / max(1, self._max_fps)
                        if self._monitor_index != self._active_monitor_index:
                            try:
                                source.release()
                            except Exception:
                                pass
                            source = _open(self._monitor_index)
                            self._active_monitor_index = self._monitor_index
                            active_fps = self._max_fps
                            self.cap_left, self.cap_top = source.left, source.top
                            self.cap_width, self.cap_height = source.width, source.height
                            logger.info("Screen capture switched monitor=%s (%dx%d, backend=%s, offset=%d,%d)",
                                        self._monitor_index, source.width, source.height, source.backend,
                                        source.left, source.top)
                        elif self._max_fps != active_fps:
                            try:
                                if hasattr(source, "reconfigure_fps"):
                                    source.reconfigure_fps(self._max_fps)
                            except Exception as exc:
                                logger.debug("Screen capture reconfigure_fps failed: %s", exc)
                            active_fps = self._max_fps
                        try:
                            # 光标解耦模式(浏览器自绘光标,经 owner._client_renders_cursor 得知)下:
                            # ①不再把光标烤进帧(latest_frame(with_cursor=False),光标走独立
                            # DataChannel)②对"新对象但逐像素相同"的帧做精确跳帧(exact_skip=True)——
                            # 纯光标移动会让 dxcam 产出内容相同的新帧对象,不应触发重新编码。
                            decoupled = bool(getattr(self._owner, "_client_renders_cursor", False))
                            img = source.latest_frame(with_cursor=not decoupled)
                            if img is None:
                                time.sleep(0.005)
                                continue
                            # 静止画面跳过重复编码:dxcam(video_mode)在画面不变时复用同一帧
                            # 对象,用 identity 零成本判断 → 不把 CPU 钉在重复编码完全相同的画面
                            # 上(远程控制时屏幕常处于静止)。画面一变即新对象 → 立即全速编码;
                            # 静止时按 STATIC_HEARTBEAT_S 低频重发,维持 RTP 心跳/丢包恢复。
                            if not _should_emit_frame(img, last_img, t0, last_emit_t,
                                                      STATIC_HEARTBEAT_S,
                                                      exact_skip=(decoupled or self._exact_skip)):
                                time.sleep(frame_interval)
                                continue
                            last_img = img
                            last_emit_t = t0
                            w, h = img.size
                            if w > self._max_width or h > self._max_height:
                                ratio = min(self._max_width / w, self._max_height / h)
                                w, h = int(w * ratio), int(h * ratio)
                            w = w - (w % 2)
                            h = h - (h % 2)
                            if (w, h) != img.size:
                                # BILINEAR:推流下采样肉眼与 LANCZOS 无差,CPU 约其 1/5~1/10。
                                img = img.resize((w, h), Image.BILINEAR)
                            frame = av.VideoFrame.from_image(img)
                            frame = frame.reformat(format="yuv420p")
                            try:
                                self._queue.put_nowait(frame)
                            except queue.Full:
                                try:
                                    self._queue.get_nowait()
                                except queue.Empty:
                                    pass
                                self._queue.put_nowait(frame)
                            if self._frame_count == 0:
                                logger.info("First video frame captured: %dx%d yuv420p", w, h)
                            self._frame_count += 1
                        except Exception as exc:
                            logger.error("Screen capture error: %s", exc)
                            time.sleep(0.5)
                        elapsed = time.time() - t0
                        sleep_time = frame_interval - elapsed
                        if sleep_time > 0:
                            time.sleep(sleep_time)
                finally:
                    try:
                        source.release()
                    except Exception:
                        pass
                    logger.info("Screen capture thread stopped after %d frames", self._frame_count)

            async def recv(self):
                import av

                # 非阻塞等待队列中的帧，不阻塞事件循环
                while self._running:
                    try:
                        frame = self._queue.get_nowait()
                        frame.pts = self._next_pts()
                        frame.time_base = Fraction(1, 90000)
                        return frame
                    except queue.Empty:
                        await asyncio.sleep(0.005)  # 5ms 检查间隔，不阻塞事件循环

                # 停止时返回黑帧
                black = av.VideoFrame(width=640, height=480, format="yuv420p")
                black.pts = self._next_pts()
                black.time_base = Fraction(1, 90000)
                return black

            def _next_pts(self) -> int:
                """90kHz 墙钟时间戳,严格单调递增。

                静止跳帧使帧间隔不再均匀,若仍按帧序号计 pts,接收端抖动缓冲会把"迟到很久
                的心跳帧"误判为网络抖动 → 卡顿。用真实流逝时间计 pts 即可消除该问题。
                """
                if self._pts_origin is None:
                    self._pts_origin = time.monotonic()
                pts = int((time.monotonic() - self._pts_origin) * 90000)
                if pts <= self._last_pts:
                    pts = self._last_pts + 1   # 保证严格递增(同一毫秒连取两帧时)
                self._last_pts = pts
                return pts

            def reconfigure(self, max_fps=None, max_width=None, max_height=None, monitor_index="__keep__", bitrate_kbps=None):
                """运行时热改采集参数(由 set_params 调用)。

                fps/分辨率立即在下一帧生效；显示器变化由采集线程检测后重建 capturer。
                """
                if max_fps:
                    self._max_fps = max(1, min(60, int(max_fps)))
                if max_width:
                    self._max_width = max(160, int(max_width))
                if max_height:
                    self._max_height = max(120, int(max_height))
                if monitor_index != "__keep__":
                    self._monitor_index = monitor_index

            def stop(self):
                self._running = False
                if _base is not object:
                    super().stop()
        _ScreenCaptureTrackCls = ScreenCaptureTrack
    return _ScreenCaptureTrackCls


# ---------------------------------------------------------------------------
# 原生 C++20 预编码 H.264 VideoStreamTrack (零 Python 像素拷贝 / 硬件编码快路径)
# ---------------------------------------------------------------------------

def native_h264_track_cls():
    """首次调用时构造 NativeH264VideoTrack，输出预编码 av.Packet 给 aiortc H264Encoder.pack()。"""
    global _NativeH264VideoTrackCls
    if _NativeH264VideoTrackCls is None:
        _base = _media_stream_track_base()

        class NativeH264VideoTrack(_base):
            """由 classroom_media.exe 直接采集并硬件编码 H.264 Annex-B，直接打包进 RTP。"""

            kind = "video"
            is_native_h264 = True

            def __init__(
                self,
                max_fps=15,
                max_width=1920,
                max_height=1080,
                bitrate_kbps=2500,
                monitor_index=None,
                loop=None,
                owner=None,
                native_client_factory=None,
            ):
                if _base is not object:
                    super().__init__()
                self._max_fps = max(1, min(60, int(max_fps or 15)))
                self._max_width = max(160, int(max_width or 1920))
                self._max_height = max(120, int(max_height or 1080))
                self._bitrate_kbps = max(500, min(12000, int(bitrate_kbps or 2500)))
                self._effective_bitrate_kbps = self._bitrate_kbps
                self._last_remb_t = 0.0
                self._monitor_index = monitor_index
                self._loop = loop
                self._owner = owner
                self._native_client_factory = native_client_factory

                self.cap_left = 0
                self.cap_top = 0
                self.cap_width = 0
                self.cap_height = 0
                self._pts_origin = None
                self._last_pts = -1
                self._frame_count = 0
                self._running = False
                self._client = None

                self._max_queue = 4
                self._q_lock = threading.Lock()
                self._pkt_queue = collections.deque()
                self._wake_event: Optional[asyncio.Event] = None
                self._seed_initial_geometry()

            def _seed_initial_geometry(self) -> None:
                if self.cap_width > 0 and self.cap_height > 0:
                    return
                try:
                    import ctypes
                    user32 = ctypes.windll.user32
                    if _to_native_monitor_index(self._monitor_index) == -1:
                        self.cap_left = int(user32.GetSystemMetrics(76) or 0)
                        self.cap_top = int(user32.GetSystemMetrics(77) or 0)
                        self.cap_width = int(user32.GetSystemMetrics(78) or 0) or int(user32.GetSystemMetrics(0) or 1920)
                        self.cap_height = int(user32.GetSystemMetrics(79) or 0) or int(user32.GetSystemMetrics(1) or 1080)
                    else:
                        self.cap_width = int(user32.GetSystemMetrics(0) or 1920)
                        self.cap_height = int(user32.GetSystemMetrics(1) or 1080)
                except Exception:
                    if self.cap_width <= 0:
                        self.cap_width = self._max_width
                    if self.cap_height <= 0:
                        self.cap_height = self._max_height

            def _on_stats(self, st: dict) -> None:
                if not isinstance(st, dict):
                    return
                try:
                    sw = int(st.get("src_w") or 0)
                    sh = int(st.get("src_h") or 0)
                    if sw > 0 and sh > 0:
                        self.cap_width = sw
                        self.cap_height = sh
                        self.cap_left = int(st.get("src_left") or 0)
                        self.cap_top = int(st.get("src_top") or 0)
                    elif self.cap_width <= 0 or self.cap_height <= 0:
                        w = int(st.get("width") or 0)
                        h = int(st.get("height") or 0)
                        if w > 0 and h > 0:
                            self.cap_width = w
                            self.cap_height = h
                except Exception:
                    pass

            def _notify_event(self) -> None:
                ev = self._wake_event
                if ev is None:
                    return
                loop = self._loop
                if loop is not None and not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(ev.set)
                    except Exception:
                        pass

            def _on_h264(self, pkt) -> None:
                if not self._running:
                    return
                if pkt is None or not getattr(pkt, "annexb", b""):
                    return
                with self._q_lock:
                    if getattr(pkt, "is_keyframe", False) and self._frame_count == 0 and self._pkt_queue:
                        self._pkt_queue.clear()
                    elif len(self._pkt_queue) >= self._max_queue:
                        drop_idx = None
                        for idx, queued in enumerate(self._pkt_queue):
                            if not getattr(queued, "is_keyframe", False):
                                drop_idx = idx
                                break
                        if drop_idx is None:
                            self._pkt_queue.popleft()
                        else:
                            del self._pkt_queue[drop_idx]
                    self._pkt_queue.append(pkt)
                self._notify_event()

            def start(self) -> bool:
                if self._client is not None:
                    return self._running
                from .screenbroadcast_capture_native import NativeCaptureClient
                factory = self._native_client_factory or NativeCaptureClient
                decoupled = bool(getattr(self._owner, "_client_renders_cursor", False))
                self._running = True
                client = None
                try:
                    client = factory(
                        monitor_index=_to_native_monitor_index(self._monitor_index),
                        max_width=self._max_width,
                        max_height=self._max_height,
                        fps=self._max_fps,
                        bitrate_kbps=self._bitrate_kbps,
                        fmt="h264",
                        with_cursor=not decoupled,
                        on_h264=self._on_h264,
                        on_stats=self._on_stats,
                    )
                    if not client.start():
                        err = getattr(client, "error", "") or "start_failed"
                        logger.warning("Native H.264 capture start failed (%s), falling back to Python", err)
                        try:
                            client.close()
                        except Exception:
                            pass
                        self._running = False
                        return False
                    self._client = client
                    st = {}
                    try:
                        st = client.stats() or {}
                        self._on_stats(st)
                    except Exception:
                        pass
                    self._seed_initial_geometry()
                    logger.info(
                        "Native H.264 video track started: src=%dx%d+%d,%d out<=%dx%d @ %dfps %dkbps "
                        "(backend=%s, encoder=%s, monitor=%s)",
                        self.cap_width, self.cap_height, self.cap_left, self.cap_top,
                        self._max_width, self._max_height, self._max_fps, self._bitrate_kbps,
                        st.get("capture_backend", "?"), st.get("encoder", "?"), self._monitor_index,
                    )
                    return True
                except Exception as exc:
                    logger.warning("Native H.264 capture init error (%s), falling back to Python", exc)
                    self._running = False
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                    self._client = None
                    return False

            def _next_pts(self) -> int:
                if self._pts_origin is None:
                    self._pts_origin = time.monotonic()
                pts = int((time.monotonic() - self._pts_origin) * 90000)
                if pts <= self._last_pts:
                    pts = self._last_pts + 1
                self._last_pts = pts
                return pts

            async def recv(self):
                import av
                try:
                    from aiortc.mediastreams import MediaStreamError
                except ImportError:
                    MediaStreamError = RuntimeError

                if self._loop is None:
                    self._loop = asyncio.get_running_loop()
                if self._wake_event is None:
                    self._wake_event = asyncio.Event()

                while self._running:
                    self._wake_event.clear()
                    pkt = None
                    with self._q_lock:
                        if self._pkt_queue:
                            pkt = self._pkt_queue.popleft()
                    if pkt is not None:
                        av_pkt = av.Packet(pkt.annexb)
                        av_pkt.pts = self._next_pts()
                        av_pkt.time_base = Fraction(1, 90000)
                        if self._frame_count == 0:
                            logger.info(
                                "First native H.264 packet emitted: %dx%d %d bytes key=%s",
                                pkt.width, pkt.height, len(pkt.annexb), pkt.is_keyframe,
                            )
                        self._frame_count += 1
                        return av_pkt

                    client = self._client
                    if client is not None and not client.alive:
                        logger.warning(
                            "Native H.264 capture exited (error=%s)",
                            getattr(client, "error", ""),
                        )
                        self._running = False
                        break

                    try:
                        await asyncio.wait_for(self._wake_event.wait(), timeout=0.2)
                    except asyncio.TimeoutError:
                        continue

                raise MediaStreamError("NativeH264VideoTrack stopped")

            def request_keyframe(self) -> bool:
                client = self._client
                if client is None or not self._running:
                    return False
                try:
                    return bool(client.request_keyframe())
                except Exception:
                    return False

            def on_remb_bitrate(self, bitrate_bps: int) -> None:
                client = self._client
                if client is None or not self._running:
                    return
                now = time.monotonic()
                if now - self._last_remb_t < 1.0:
                    return
                est_kbps = max(500, min(self._bitrate_kbps, int(bitrate_bps // 1000)))
                cur_kbps = self._effective_bitrate_kbps or self._bitrate_kbps
                if cur_kbps > 0 and abs(est_kbps - cur_kbps) / cur_kbps < 0.15:
                    return
                self._last_remb_t = now
                self._effective_bitrate_kbps = est_kbps
                try:
                    client.reconfigure(bitrate_kbps=est_kbps)
                except Exception:
                    pass

            def set_with_cursor(self, enabled: bool) -> bool:
                client = self._client
                if client is None or not self._running:
                    return False
                try:
                    return bool(client.reconfigure(with_cursor=bool(enabled)))
                except Exception:
                    return False

            def reconfigure(
                self,
                max_fps=None,
                max_width=None,
                max_height=None,
                bitrate_kbps=None,
                monitor_index="__keep__",
            ) -> bool:
                kwargs = {}
                if max_fps:
                    self._max_fps = max(1, min(60, int(max_fps)))
                    kwargs["fps"] = self._max_fps
                if max_width:
                    self._max_width = max(160, int(max_width))
                    kwargs["max_width"] = self._max_width
                if max_height:
                    self._max_height = max(120, int(max_height))
                    kwargs["max_height"] = self._max_height
                if bitrate_kbps:
                    self._bitrate_kbps = max(500, min(12000, int(bitrate_kbps)))
                    self._effective_bitrate_kbps = self._bitrate_kbps
                    kwargs["bitrate_kbps"] = self._bitrate_kbps
                if monitor_index != "__keep__":
                    self._monitor_index = monitor_index
                    kwargs["monitor_index"] = _to_native_monitor_index(monitor_index)
                client = self._client
                if client is None or not self._running or not kwargs:
                    return False
                try:
                    return bool(client.reconfigure(**kwargs))
                except Exception as exc:
                    logger.warning("NativeH264VideoTrack reconfigure failed: %s", exc)
                    return False

            def stop(self):
                self._running = False
                client = self._client
                self._client = None
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                with self._q_lock:
                    self._pkt_queue.clear()
                self._notify_event()
                if _base is not object:
                    try:
                        super().stop()
                    except Exception:
                        pass

        _NativeH264VideoTrackCls = NativeH264VideoTrack
    return _NativeH264VideoTrackCls


# ---------------------------------------------------------------------------
# 系统音频捕获 AudioStreamTrack
# ---------------------------------------------------------------------------

def system_audio_track_cls():
    """首次调用时 import aiortc 并构造 SystemAudioTrack,之后复用缓存。"""
    global _SystemAudioTrackCls
    if _SystemAudioTrackCls is None:
        _base = _media_stream_track_base()

        class SystemAudioTrack(_base):
            """使用 pyaudiowpatch 捕获 Windows 系统音频 (WASAPI loopback)。

            改进点:
            1. 支持运行期热开关 set_enabled(bool)：关闭时不打开音频设备、不占 CPU、不发 RTP 包；
            2. 采用 PortAudio 非阻塞 stream_callback 回调模式，彻底避免 WASAPI 静音时 stream.read()
               永久阻塞导致退出/关闭时并发 teardown 崩溃；
            3. 支持 1/2/多声道 (5.1/7.1) 原生打开，并统一在轨内重采样为标准 48kHz stereo s16
               (960 samples/20ms)，防止设备采样率(44.1k/96k)或耳机插拔热切换触发 OpusEncoder 报错；
            4. 严格按 20ms 墙钟节拍输出，消除静音时 5 倍时间轴漂移问题，设备异常时自动热恢复。
            """

            kind = "audio"
            OUT_SAMPLE_RATE = 48000
            OUT_CHANNELS = 2
            FRAME_DURATION = 0.02  # 20ms
            OUT_SAMPLES_PER_FRAME = 960  # 48000 * 0.02

            def __init__(self, enabled: bool = False, loop=None):
                if _base is not object:
                    super().__init__()

                self._loop = loop
                self._stream = None
                self._audio = None
                self._native_rate = self.OUT_SAMPLE_RATE
                self._native_channels = self.OUT_CHANNELS
                self._stream_gen = 0
                self._recv_gen = -1
                self._resampler = None
                self._resampler_key = None
                self._pts = 0
                self._running = True
                self._enabled = False
                self._last_error = ""
                self._last_reopen_t = 0.0
                self._import_failed = False
                self._reopening = False
                # 仅在 recv() 所在的单线程事件循环内读写，避免与 set_enabled() 跨线程竞态
                self._next_frame_t: Optional[float] = None
                self._state_lock = threading.Lock()
                self._q_lock = threading.Lock()
                self._queue: collections.deque = collections.deque(maxlen=30)
                self._pcm_remainder = bytearray()
                self._wake_event: Optional[asyncio.Event] = None
                if enabled:
                    self.set_enabled(True)

            def _notify_wake(self) -> None:
                ev = self._wake_event
                loop = self._loop
                if ev is None:
                    return
                if loop is not None:
                    try:
                        loop.call_soon_threadsafe(ev.set)
                        return
                    except Exception:
                        pass
                try:
                    ev.set()
                except Exception:
                    pass

            @staticmethod
            def _find_loopback_device(pa, pyaudio_mod) -> dict:
                if hasattr(pa, "get_default_wasapi_loopback"):
                    try:
                        dev = pa.get_default_wasapi_loopback()
                        if dev:
                            return dev
                    except Exception:
                        pass
                wasapi_info = pa.get_host_api_info_by_type(pyaudio_mod.paWASAPI)
                default_speakers = pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
                if default_speakers.get("isLoopbackDevice", False):
                    return default_speakers
                spk_name = str(default_speakers.get("name", ""))
                fallback = None
                for i in range(pa.get_device_count()):
                    dev = pa.get_device_info_by_index(i)
                    if not dev.get("isLoopbackDevice"):
                        continue
                    if fallback is None:
                        fallback = dev
                    dev_name = str(dev.get("name", ""))
                    if spk_name and (dev_name.startswith(spk_name) or spk_name in dev_name):
                        return dev
                if fallback is not None:
                    return fallback
                raise RuntimeError("no WASAPI loopback device found")

            @staticmethod
            def _fold_to_stereo_or_mono(raw: bytes, native_ch: int) -> tuple[bytes, int]:
                """将原生 int16 PCM 规整为 mono(1ch) 或 stereo(2ch)，兼容 5.1/7.1 环绕声卡。"""
                if native_ch <= 2:
                    return raw, max(1, native_ch)
                try:
                    import numpy as np
                    usable = (len(raw) // (2 * native_ch)) * (2 * native_ch)
                    if usable <= 0:
                        return b"", 2
                    arr = np.frombuffer(raw[:usable], dtype=np.int16).reshape(-1, native_ch)
                    # 取前左/前右声道，若有中置(ch 2)则各混入 0.5 防止人声丢失
                    fl = arr[:, 0].astype(np.int32)
                    fr = arr[:, 1].astype(np.int32)
                    if native_ch >= 3:
                        c = arr[:, 2].astype(np.int32) // 2
                        fl = np.clip(fl + c, -32768, 32767)
                        fr = np.clip(fr + c, -32768, 32767)
                    stereo = np.empty((arr.shape[0], 2), dtype=np.int16)
                    stereo[:, 0] = fl
                    stereo[:, 1] = fr
                    return stereo.tobytes(), 2
                except Exception:
                    import array as _array
                    src = _array.array("h", raw)
                    out = _array.array("h")
                    for i in range(0, len(src) - native_ch + 1, native_ch):
                        out.append(src[i])
                        out.append(src[i + 1])
                    return out.tobytes(), 2

            def _open_stream_locked(self) -> bool:
                self._close_stream_locked()
                self._last_reopen_t = time.monotonic()
                self._last_error = ""
                if self._import_failed:
                    self._last_error = "pyaudiowpatch 未安装"
                    return False
                pa = None
                try:
                    import pyaudiowpatch as pyaudio

                    pa = pyaudio.PyAudio()
                    dev = self._find_loopback_device(pa, pyaudio)
                    rate = max(8000, int(round(float(dev.get("defaultSampleRate") or 48000))))
                    native_ch = max(1, int(dev.get("maxInputChannels") or 2))
                    frames_per_buf = max(160, int(round(rate * self.FRAME_DURATION)))

                    self._native_rate = rate
                    self._native_channels = native_ch
                    self._stream_gen += 1
                    cur_gen = self._stream_gen
                    pa_continue = pyaudio.paContinue
                    pa_complete = pyaudio.paComplete

                    def _callback(in_data, _frame_count, _time_info, _status_flags):
                        if not self._enabled or not self._running:
                            return (None, pa_complete)
                        if in_data:
                            with self._q_lock:
                                self._queue.append((cur_gen, rate, native_ch, bytes(in_data)))
                        return (None, pa_continue)

                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=native_ch,
                        rate=rate,
                        input=True,
                        input_device_index=int(dev["index"]),
                        frames_per_buffer=frames_per_buf,
                        stream_callback=_callback,
                    )
                    stream.start_stream()
                    self._audio = pa
                    self._stream = stream
                    logger.info(
                        "Audio loopback opened: %s (%d Hz, %d ch)",
                        dev.get("name", "?"), rate, native_ch,
                    )
                    return True
                except ImportError:
                    self._import_failed = True
                    self._last_error = "pyaudiowpatch 未安装"
                    logger.warning("pyaudiowpatch not installed, audio unavailable")
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.warning("Failed to open WASAPI loopback: %s", exc)
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
                return False

            def _close_stream_locked(self) -> None:
                stream = self._stream
                audio = self._audio
                self._stream = None
                self._audio = None
                if stream is not None:
                    try:
                        if stream.is_active():
                            stream.stop_stream()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
                if audio is not None:
                    try:
                        audio.terminate()
                    except Exception:
                        pass
                self._stream_gen += 1
                with self._q_lock:
                    self._queue.clear()

            def set_enabled(self, enabled: bool) -> tuple[bool, str]:
                want = bool(enabled)
                with self._state_lock:
                    if not self._running:
                        return False, "track stopped"
                    if want == self._enabled:
                        if want and self._stream is None:
                            ok = self._open_stream_locked()
                            if not ok:
                                self._enabled = False
                            return ok, self._last_error
                        return (self._stream is not None if want else True), self._last_error
                    if want:
                        self._enabled = True
                        ok = self._open_stream_locked()
                        if not ok:
                            self._enabled = False
                            return False, self._last_error
                        self._notify_wake()
                        return True, ""
                    else:
                        self._enabled = False
                        self._close_stream_locked()
                        return True, ""

            def _reopen_if_needed(self) -> None:
                try:
                    with self._state_lock:
                        if not self._enabled or not self._running or self._import_failed:
                            return
                        stream = self._stream
                        active = False
                        if stream is not None:
                            try:
                                active = bool(stream.is_active())
                            except Exception:
                                active = False
                        if active:
                            return
                        if (time.monotonic() - self._last_reopen_t) < 1.5:
                            return
                        self._open_stream_locked()
                finally:
                    self._reopening = False

            def _drain_resampled_stereo_bytes(self) -> bytes:
                """从回调队列取原始 PCM 并统一转为 48kHz stereo s16 字节流（仅在事件循环线程调用）。"""
                cur_gen = self._stream_gen
                if cur_gen != self._recv_gen:
                    self._recv_gen = cur_gen
                    self._pcm_remainder.clear()
                    self._resampler = None
                    self._resampler_key = None

                items = []
                with self._q_lock:
                    while self._queue:
                        items.append(self._queue.popleft())
                if not items:
                    return b""

                # 只处理最新一代流的块，避免设备热切时混入旧采样率块
                out_all = []
                for gen, rate, native_ch, raw in items:
                    if gen != cur_gen or not raw:
                        continue
                    folded, ch = self._fold_to_stereo_or_mono(raw, native_ch)
                    if not folded:
                        continue
                    sample_width = 2 * ch
                    n_samples = len(folded) // sample_width
                    if n_samples <= 0:
                        continue
                    folded = folded[: n_samples * sample_width]
                    if rate == self.OUT_SAMPLE_RATE and ch == self.OUT_CHANNELS:
                        out_all.append(folded)
                        continue

                    import av
                    key = (rate, ch)
                    if self._resampler is None or self._resampler_key != key:
                        self._resampler = av.AudioResampler(
                            format="s16",
                            layout="stereo",
                            rate=self.OUT_SAMPLE_RATE,
                        )
                        self._resampler_key = key
                    in_frame = av.AudioFrame(
                        format="s16",
                        layout=("mono" if ch == 1 else "stereo"),
                        samples=n_samples,
                    )
                    in_frame.sample_rate = rate
                    in_frame.planes[0].update(folded)
                    for rf in self._resampler.resample(in_frame):
                        out_all.append(bytes(rf.planes[0]))
                return b"".join(out_all)

            async def recv(self):
                import av
                try:
                    from aiortc.mediastreams import MediaStreamError
                except ImportError:
                    MediaStreamError = RuntimeError

                if self._loop is None:
                    self._loop = asyncio.get_running_loop()
                if self._wake_event is None:
                    self._wake_event = asyncio.Event()
                    if self._enabled:
                        self._wake_event.set()

                expected_bytes = self.OUT_SAMPLES_PER_FRAME * self.OUT_CHANNELS * 2  # 3840B

                while self._running:
                    if not self._enabled:
                        self._next_frame_t = None
                        self._wake_event.clear()
                        if not self._running:
                            break
                        if self._enabled:
                            continue
                        try:
                            await asyncio.wait_for(self._wake_event.wait(), timeout=0.25)
                        except asyncio.TimeoutError:
                            continue
                        continue

                    now = time.monotonic()
                    target_t = self._next_frame_t
                    if target_t is None or (now - target_t) > 0.25:
                        target_t = now
                    wait_s = target_t - now
                    if wait_s > 0.001:
                        await asyncio.sleep(wait_s)
                    if not self._running:
                        break
                    if not self._enabled:
                        self._next_frame_t = None
                        continue
                    self._next_frame_t = target_t + self.FRAME_DURATION

                    # 设备热插拔 / 默认扬声器变更自恢复（持锁非阻塞探活 + 后台线程池重开，节流 1.5s）
                    need_reopen = False
                    if not self._import_failed and not self._reopening:
                        if self._state_lock.acquire(blocking=False):
                            try:
                                stream = self._stream
                                if stream is None:
                                    need_reopen = True
                                else:
                                    try:
                                        if not stream.is_active():
                                            need_reopen = True
                                    except Exception:
                                        need_reopen = True
                            finally:
                                self._state_lock.release()
                    if need_reopen and (time.monotonic() - self._last_reopen_t) >= 1.5:
                        self._reopening = True
                        loop = self._loop
                        if loop is not None:
                            try:
                                loop.run_in_executor(None, self._reopen_if_needed)
                            except Exception:
                                self._reopening = False
                        else:
                            self._reopening = False

                    new_bytes = self._drain_resampled_stereo_bytes()
                    if new_bytes:
                        self._pcm_remainder.extend(new_bytes)
                        # 防缓冲积压超 200ms 延迟
                        max_buf = expected_bytes * 10
                        if len(self._pcm_remainder) > max_buf:
                            del self._pcm_remainder[: len(self._pcm_remainder) - expected_bytes * 2]

                    if len(self._pcm_remainder) >= expected_bytes:
                        pcm = bytes(self._pcm_remainder[:expected_bytes])
                        del self._pcm_remainder[:expected_bytes]
                    else:
                        pcm = b"\x00" * expected_bytes

                    frame = av.AudioFrame(
                        format="s16",
                        layout="stereo",
                        samples=self.OUT_SAMPLES_PER_FRAME,
                    )
                    frame.planes[0].update(pcm)
                    frame.sample_rate = self.OUT_SAMPLE_RATE
                    frame.pts = self._pts
                    frame.time_base = Fraction(1, self.OUT_SAMPLE_RATE)
                    self._pts += self.OUT_SAMPLES_PER_FRAME
                    return frame

                raise MediaStreamError("SystemAudioTrack stopped")

            def stop(self):
                with self._state_lock:
                    self._running = False
                    self._enabled = False
                    self._close_stream_locked()
                self._notify_wake()
                if _base is not object:
                    try:
                        super().stop()
                    except Exception:
                        pass
        _SystemAudioTrackCls = SystemAudioTrack
    return _SystemAudioTrackCls


# ---------------------------------------------------------------------------
# 键盘映射
# ---------------------------------------------------------------------------

# key (e.key) → pyautogui key name
_KEY_MAP = {
    "Enter": "enter", "Backspace": "backspace", "Tab": "tab",
    "Escape": "escape", "Delete": "delete", "Insert": "insert",
    "Home": "home", "End": "end", "PageUp": "pageup", "PageDown": "pagedown",
    "ArrowUp": "up", "ArrowDown": "down", "ArrowLeft": "left", "ArrowRight": "right",
    "Control": "ctrl", "Shift": "shift", "Alt": "alt", "Meta": "win",
    "OS": "win",  # Firefox 用 OS 代替 Meta
    "CapsLock": "capslock", "NumLock": "numlock", "ScrollLock": "scrolllock",
    "PrintScreen": "printscreen", "Pause": "pause",
    "ContextMenu": "apps",
    "F1": "f1", "F2": "f2", "F3": "f3", "F4": "f4",
    "F5": "f5", "F6": "f6", "F7": "f7", "F8": "f8",
    "F9": "f9", "F10": "f10", "F11": "f11", "F12": "f12",
    " ": "space",
}

# code (e.code) → pyautogui key name （用于区分左右修饰键等）
_CODE_MAP = {
    "ShiftLeft": "shiftleft", "ShiftRight": "shiftright",
    "ControlLeft": "ctrlleft", "ControlRight": "ctrlright",
    "AltLeft": "altleft", "AltRight": "altright",
    "MetaLeft": "winleft", "MetaRight": "winright",
    "OSLeft": "winleft", "OSRight": "winright",
    "NumpadEnter": "enter",
    "NumpadAdd": "add", "NumpadSubtract": "subtract",
    "NumpadMultiply": "multiply", "NumpadDivide": "divide",
    "NumpadDecimal": "decimal",
    "Numpad0": "num0", "Numpad1": "num1", "Numpad2": "num2", "Numpad3": "num3",
    "Numpad4": "num4", "Numpad5": "num5", "Numpad6": "num6", "Numpad7": "num7",
    "Numpad8": "num8", "Numpad9": "num9",
}


# ---------------------------------------------------------------------------
# ICE 候选诊断辅助
# ---------------------------------------------------------------------------

def _summ_candidate(cand: str) -> str:
    """把一条 ICE candidate 串压成 '类型 协议 ip:port' 便于排障。

    candidate 串格式: 'candidate:<foundation> <component> <proto> <prio> <ip> <port> typ <type> ...'
    """
    try:
        toks = cand.split()
        ip = toks[4]
        port = toks[5]
        proto = toks[2]
        typ = toks[toks.index("typ") + 1]
        return f"{typ} {proto} {ip}:{port}"
    except Exception:
        return (cand or "")[:80]


def _log_sdp_candidates(label: str, sdp: str) -> None:
    """打印一段 SDP 里的所有 a=candidate 行(本端 offer 用)。"""
    try:
        cands = [ln for ln in (sdp or "").splitlines() if ln.startswith("a=candidate:")]
        if not cands:
            logger.warning("WebRTC %s: NO local ICE candidates gathered (网卡枚举失败/出站被防火墙拦?)", label)
            return
        for ln in cands:
            logger.info("WebRTC %s ICE candidate: %s", label, _summ_candidate(ln.split("a=", 1)[1]))
    except Exception:
        logger.debug("log sdp candidates failed", exc_info=True)


# ---------------------------------------------------------------------------
# 剪贴板辅助 (web ↔ client 双向同步)
# ---------------------------------------------------------------------------

def _get_clipboard_text() -> dict:
    try:
        import pyperclip
        return {"ok": True, "text": pyperclip.paste() or ""}
    except ImportError:
        return {"ok": False, "error": "pyperclip not installed", "text": ""}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "text": ""}


def _set_clipboard_text(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text or "")
        return True
    except Exception as exc:
        logger.debug("Clipboard set failed: %s", exc)
        return False


def _map_key(key: str, code: str = "") -> Optional[str]:
    # 优先用 code 映射（区分左右修饰键、小键盘等）
    if code and code in _CODE_MAP:
        return _CODE_MAP[code]
    if key in _KEY_MAP:
        return _KEY_MAP[key]
    if len(key) == 1:
        return key.lower()
    return None
