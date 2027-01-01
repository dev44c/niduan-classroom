"""
屏幕广播接收模块 — 接收教师屏幕帧并显示。

性能架构（v2）
==============
- 网络线程仅做"收帧 + 入队"，不做任何解码 / 缩放
- 独立 **解码 worker** 线程：base64 → JPEG → PIL → resize → ImageTk.PhotoImage
- **双缓冲** PhotoImage（front/back），UI 主线程只做 swap，零解码
- 按 **帧序号 (seq)** 丢弃过期帧，避免积压追帧
- JPEG 解码优先使用 PyTurboJPEG（4-6× 快于 PIL），import 失败时自动降级 PIL
- 支持 v1 整帧 (image_base64) 与 v2 tile 差分 (frame_v2 / tiles)

控制划分：
  教师（远程）：全屏 ↔ 窗口模式切换
  学生（本地工具栏，仅窗口模式可见）：置顶/取消置顶、截图保存、放大、缩小、适应窗口
"""
from __future__ import annotations

from ..branding import brand_window_title

import base64
from collections import deque
import gc
import logging
import os
import sys
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import BaseClientModule
from .screenbroadcast_mpv import MpvBroadcastRenderer
from .screenbroadcast_native import NativeMediaRenderer, default_media_engine_path
from .screenbroadcast_renderer import BroadcastRenderer, RendererManager
from .screenbroadcast_runtime import BroadcastPlayerRuntime
from .screenbroadcast_stats import SlidingGapP95, SlidingRate
from ..fullscreen_shell_guard import (
    FullscreenShellGuard,
    WindowActivationGuard,
    dismiss_transient_shell_ui,
)
from ..input_lock import InputLockController
from ..ui_theme import get_system_accent
from ..ui_utils import apply_window_icon
from ..user_paths import get_user_profile_dir
from ..win10_loader import Win10FiveDotLoadingIndicator


# ── 可选 turbojpeg 加速（失败时降级到 PIL） —— 懒初始化,开机不拉 numpy ──
_TURBO: Optional[Any] = None
_TURBO_TRIED = False
_TJPF_RGB: Optional[int] = None


def _get_turbo():
    """首次调用时构造 TurboJPEG(会间接 import numpy);失败返回 None,并缓存结果。"""
    global _TURBO, _TURBO_TRIED, _TJPF_RGB
    if not _TURBO_TRIED:
        _TURBO_TRIED = True
        try:
            from turbojpeg import TurboJPEG, TJPF_RGB  # type: ignore
            _TURBO = TurboJPEG()
            _TJPF_RGB = TJPF_RGB
        except Exception:
            _TURBO = None
    return _TURBO


# ── 可选 PyAV 解码 (H.264 / VP8) —— 懒加载,开机不拉 av ──
av = None
_AV_AVAILABLE = None  # None=未探测; True/False=已探测结果

_SESSION_TOMBSTONE_LIMIT = 64


def _ensure_av():
    """首次调用时 import av 并缓存结果。返回 (av_module_or_None, available_bool)。"""
    global av, _AV_AVAILABLE
    if _AV_AVAILABLE is None:
        try:
            import av as _av  # type: ignore
            av = _av
            _AV_AVAILABLE = True
        except Exception:
            av = None
            _AV_AVAILABLE = False
    return av, _AV_AVAILABLE


def _has_av_module() -> bool:
    """Zero-import check for PyAV installation (never loads av/numpy/FFmpeg)."""
    if _AV_AVAILABLE is not None:
        return bool(_AV_AVAILABLE)
    try:
        import importlib.util
        return importlib.util.find_spec("av") is not None
    except Exception:
        return False


def _decode_jpeg_bytes(jpg: bytes):
    """解码 JPEG bytes 为 PIL Image。优先 turbojpeg(直出 RGB,免 BGR 翻转拷贝);失败降级 PIL。"""
    from PIL import Image  # 局部导入：保持模块可在无 GUI 环境下安全 import
    _turbo = _get_turbo()
    if _turbo is not None:
        try:
            arr = _turbo.decode(jpg, pixel_format=_TJPF_RGB)
            return Image.fromarray(arr, mode="RGB")
        except Exception:
            pass
    return Image.open(BytesIO(jpg)).convert("RGB")


def _binary_mjpeg_tile_map(header: dict, payload: bytes) -> Optional[Dict[int, bytes]]:
    if str(header.get("codec", "") or "").lower() != "mjpeg_tiles":
        return None
    tiles = header.get("tiles")
    if not isinstance(tiles, list):
        return None
    raw = bytes(payload)
    offset = 0
    result: Dict[int, bytes] = {}
    try:
        for tile in tiles:
            index = int(tile["i"])
            length = int(tile["len"])
            if index < 0 or length <= 0 or offset + length > len(raw):
                return None
            result[index] = raw[offset:offset + length]
            offset += length
    except (KeyError, TypeError, ValueError):
        return None
    return result if offset == len(raw) else None


def _coalesce_pending_mjpeg_tiles(previous: Any, current: Any) -> Optional[Any]:
    """Collapse pending tile updates without losing changed screen regions.

    The network and UI sides intentionally have a single latest-frame slot for
    latency.  A tile delta is not a replaceable whole frame, though: blindly
    overwriting it loses updates until the next periodic full frame.  Merge the
    newest value for every pending tile so the one slot still represents the
    complete state transition waiting to be decoded.
    """
    if (
        isinstance(previous, tuple) and len(previous) == 3
        and previous[0] == "__binary__"
        and isinstance(current, tuple) and len(current) == 3
        and current[0] == "__binary__"
    ):
        previous_header, previous_payload = previous[1], previous[2]
        current_header, current_payload = current[1], current[2]
        if not isinstance(previous_header, dict) or not isinstance(current_header, dict):
            return None
        try:
            same_surface = bool(
                str(previous_header.get("codec", "") or "").lower() == "mjpeg_tiles"
                and str(current_header.get("codec", "") or "").lower() == "mjpeg_tiles"
                and previous_header.get("session_id", "") == current_header.get("session_id", "")
                and int(previous_header.get("w", 0) or 0) == int(current_header.get("w", 0) or 0)
                and int(previous_header.get("h", 0) or 0) == int(current_header.get("h", 0) or 0)
                and list(previous_header.get("grid") or []) == list(current_header.get("grid") or [])
            )
        except (TypeError, ValueError):
            return None
        if not same_surface:
            return None
        previous_tiles = _binary_mjpeg_tile_map(previous_header, previous_payload)
        current_tiles = _binary_mjpeg_tile_map(current_header, current_payload)
        if previous_tiles is None or current_tiles is None:
            return None
        if bool(current_header.get("full") or current_header.get("key")):
            merged_tiles = current_tiles
            merged_full = True
        else:
            merged_tiles = dict(previous_tiles)
            merged_tiles.update(current_tiles)
            merged_full = bool(previous_header.get("full") or previous_header.get("key"))
        merged_header = dict(current_header)
        merged_header["full"] = merged_full
        merged_header["key"] = merged_full
        merged_header["tiles"] = [
            {"i": index, "len": len(merged_tiles[index])}
            for index in sorted(merged_tiles)
        ]
        merged_payload = b"".join(merged_tiles[index] for index in sorted(merged_tiles))
        return "__binary__", merged_header, merged_payload

    if not isinstance(previous, dict) or not isinstance(current, dict):
        return None
    try:
        same_surface = bool(
            previous.get("frame_v2") and current.get("frame_v2")
            and previous.get("session_id", "") == current.get("session_id", "")
            and int(previous.get("width", 0) or 0) == int(current.get("width", 0) or 0)
            and int(previous.get("height", 0) or 0) == int(current.get("height", 0) or 0)
            and list(previous.get("grid") or []) == list(current.get("grid") or [])
        )
        if not same_surface:
            return None
        previous_tiles = {
            int(tile["i"]): dict(tile) for tile in previous.get("tiles") or []
        }
        current_tiles = {
            int(tile["i"]): dict(tile) for tile in current.get("tiles") or []
        }
    except (KeyError, TypeError, ValueError):
        return None
    if bool(current.get("full") or current.get("key")):
        merged_tiles = current_tiles
        merged_full = True
    else:
        merged_tiles = dict(previous_tiles)
        merged_tiles.update(current_tiles)
        merged_full = bool(previous.get("full") or previous.get("key"))
    merged = dict(current)
    merged["full"] = merged_full
    merged["key"] = merged_full
    merged["tiles"] = [merged_tiles[index] for index in sorted(merged_tiles)]
    return merged


def _choose_resample(dragging: bool, sharp: bool, px_scale: float):
    """渲染重采样策略。

    - 拖拽中 / 视频帧(sharp=False): BILINEAR — 运动画面眼睛看不出差别,
      CPU 减半(720p→1080p 每帧 LANCZOS 上采样曾是收帧→上屏最大单项开销)
    - 静止锐化(sharp=True): 放大或大缩比时 LANCZOS,接近 1:1 仍 BILINEAR
    """
    from PIL import Image
    if dragging or not sharp:
        return Image.BILINEAR
    return Image.LANCZOS if (px_scale > 1.3 or px_scale < 1.0) else Image.BILINEAR


class _NoFrameRecovery:
    """Track a local no-frame fallback without overwriting server mode."""

    def __init__(self) -> None:
        self.active = False

    def enter(self) -> bool:
        if self.active:
            return False
        self.active = True
        return True

    def defer_mode_transition(self) -> bool:
        return self.active

    def consume_rendered_frame(self, desired_mode: str) -> Optional[str]:
        if not self.active:
            return None
        self.active = False
        return desired_mode if desired_mode in ("fullscreen", "windowed") else "windowed"


def _mode_transitions_from_controls(commands: List[dict], recovery: _NoFrameRecovery) -> List[str]:
    """Return queued display mode transitions that are safe to apply now."""
    transitions: List[str] = []
    for command in commands:
        if command.get("action") != "set_mode":
            continue
        mode = command.get("value")
        if mode not in ("fullscreen", "windowed"):
            continue
        if recovery.defer_mode_transition():
            continue
        transitions.append(str(mode))
    return transitions


def _start_no_frame_fallback(recovery: _NoFrameRecovery, loading_indicator,
                             apply_windowed, release_input_lock) -> bool:
    """Enter the one-shot safe fallback and make the recovery wait visible."""
    if not recovery.enter():
        return False
    loading_indicator.show()
    try:
        apply_windowed()
    except Exception:
        release_input_lock()
    return True


def _restore_no_frame_fallback_after_render(recovery: _NoFrameRecovery, desired_mode: str,
                                            apply_fullscreen, apply_windowed,
                                            release_input_lock) -> Optional[str]:
    """Restore the latest server mode only after a frame rendered successfully."""
    restore_mode = recovery.consume_rendered_frame(desired_mode)
    if restore_mode is None:
        return None
    try:
        if restore_mode == "fullscreen":
            apply_fullscreen()
        else:
            apply_windowed()
    except Exception:
        release_input_lock()
    return restore_mode


class _Win10LoadingIndicator(Win10FiveDotLoadingIndicator):
    """Broadcast-owned tag for the shared approved five-dot loader."""

    _TAG = "broadcast_loading"


class _VideoDecoder:
    """H.264 / VP8 视频解码器封装 (PyAV)。

    线程模型: 仅在 decode_loop 线程中调用 push/pull, 不跨线程共享。
    """

    def __init__(self, codec: str = "h264"):
        av_mod, available = _ensure_av()
        if not available:
            raise RuntimeError("PyAV not available")
        self._av = av_mod
        self._codec_name = codec
        self._codec = self._av.CodecContext.create(codec, "r")
        # Cap decoder threads to avoid FFmpeg frame-MT allocating 60-150 MB native pools
        self._codec.options = {"threads": "2"}

    def push_frame(self, payload: bytes, keyframe: bool = False) -> Optional[Any]:
        """Feed one packet and return its latest decoded VideoFrame, if any."""
        if not payload:
            return None
        packet = self._av.Packet(payload)
        if keyframe:
            packet.is_keyframe = True
        try:
            frames = self._codec.decode(packet)
        except self._av.AVError:
            return None
        if not frames:
            return None
        return frames[-1]

    def push(self, payload: bytes, keyframe: bool = False) -> Optional[Any]:
        """喂入一段编码字节, 返回最新解出的 PIL Image (没有就 None)。"""
        avframe = self.push_frame(payload, keyframe=keyframe)
        if avframe is None:
            return None
        try:
            return avframe.to_image()  # PIL.Image, mode=RGB
        except Exception:
            return None

    def close(self) -> None:
        try:
            self._codec.close()
        except Exception:
            pass


# v3 流式帧缓冲上限: 超过说明解码远落后于到达(约 2s @15fps),
# 继续排队只会加延迟 → 清空重来,等关键帧
_V3_BUF_MAX = 30
_STATS_REPORT_INTERVAL_SECONDS = 1.0
_ADAPTIVE_STATS_INTERVAL_SECONDS = 2.0


def _stats_report_due(last_sent: float, now: float) -> bool:
    """Publish truthful one-second evidence without changing adaptive cadence."""
    return float(now) - float(last_sent) >= _STATS_REPORT_INTERVAL_SECONDS


class ScreenBroadcastClientModule(BaseClientModule):
    module_name = "screenbroadcast"

    def __init__(
        self,
        *,
        player_runtime: Optional[BroadcastPlayerRuntime] = None,
        renderer_factory: Optional[Callable[[str], BroadcastRenderer]] = None,
    ):
        self._log = logging.getLogger("client.screenbroadcast")
        self._player_runtime = player_runtime or BroadcastPlayerRuntime()
        self._custom_renderer_factory = renderer_factory is not None
        self._renderer_factory = renderer_factory or (
            lambda mpv_path: MpvBroadcastRenderer(mpv_path)
        )
        self._native_renderer_factory = lambda exe_path: NativeMediaRenderer(exe_path)
        self._renderer_lock = threading.RLock()
        self._renderer_manager: Optional[RendererManager] = None
        self._renderer_generation = -1
        self._renderer_seen_keyframe = False
        self._renderer_name = "software_tk"
        self._hardware_active = False
        self._software_h264_capable = False
        self._native_media_primary = False
        self._native_overlay_hidden = False
        self._software_first_frame_displayed = False
        self._last_hardware_accepted_at = 0.0
        self._last_renderer_state: Optional[tuple] = None
        self._active = False
        self._session_id: str = ""
        self._session_tombstone_order = deque()
        self._session_tombstones = set()
        self._session_history_lock = threading.Lock()
        self._window_thread: Optional[threading.Thread] = None
        self._decode_thread: Optional[threading.Thread] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        # ── 帧入队（网络线程 → 解码 worker） ──
        # 仅保留最新一帧（旧帧直接丢弃)。
        # binary 帧时 _pending_frame 是 ("__binary__", header, payload),
        # JSON 帧时是原始 data dict。
        self._frame_lock = threading.Lock()
        self._pending_frame: Optional[Any] = None
        # v3 流式帧 (h264/vp8) 缓冲: 与 MJPEG 的"单槽最新帧"不同,流式帧
        # 每一帧都要按序喂解码器(丢 delta = 打断参考链花屏),只在显示层丢帧。
        self._v3_buf: List[Any] = []
        self._v3_awaiting_key = False
        self._last_kf_req_ts = 0.0
        self._frame_event = threading.Event()
        self._last_decoded_seq: int = -1
        # 视频解码器 (按 codec 懒构造, 切换 codec 时重建)
        self._video_decoder: Optional[_VideoDecoder] = None
        self._video_codec: str = ""
        # 最近一次解码用的实际通路 ("h264" / "vp8" / "mjpeg_tiles" / "mjpeg")
        # 与 _video_codec 区别: 后者只跟 PyAV 解码器实例的 codec 绑定,
        # JSON 帧路径下不会自动清空, 导致教师切回 MJPEG 后 stats 仍显示 h264。
        # 这里在每帧解码末尾刷新, 给健康面板做准确反馈。
        self._last_codec_used: str = ""
        # connector 引用 (用于回传 keyframe_request / stats / thumbnail)
        self._connector = None
        # 暂停占位状态
        self._paused: bool = False
        # 上一次成功收帧的时间戳 (UI 用于"连接弱"指示)
        self._last_frame_at: float = 0.0
        # 缩略图上报节流
        self._last_thumb_sent: float = 0.0
        # 健康统计
        self._decode_count: int = 0
        self._decode_err_count: int = 0
        self._receive_rate = SlidingRate()
        self._receive_rate_1s = SlidingRate(window_seconds=1.0)
        self._decode_rate = SlidingRate()
        self._display_rate = SlidingRate()
        self._display_rate_1s = SlidingRate(window_seconds=1.0)
        self._display_gap_p95 = SlidingGapP95()
        # 当前显示的源 origin (remote / local) 和备用源列表
        self._active_origin: str = ""
        # alternates: {origin: {"session_id": ..., "data": ...}}
        self._alternates: Dict[str, dict] = {}

        # ── tile 合成画布（用于 v2 差分帧） ──
        self._mosaic_lock = threading.Lock()
        self._mosaic = None              # PIL Image
        self._mosaic_size: Tuple[int, int] = (0, 0)
        self._mosaic_grid: Tuple[int, int] = (0, 0)

        # ── 解码结果（解码 worker → UI 线程） ──
        # back buffer：解码 worker 写入；UI 线程 swap
        self._ready_lock = threading.Lock()
        self._ready_pil = None
        self._ready_seq = -1

        # 教师远程控制指令队列（线程安全，tkinter 线程消费）
        self._ctrl_lock = threading.Lock()
        self._ctrl_queue: List[dict] = []

        # 当前模式
        self._mode = "fullscreen"
        # 广播源类型 (teacher / student) — 决定接收窗标题
        self._source_type: str = "teacher"
        # 广播源显示名 (如 "PC-01/张三") — 接收窗标题显示 "xxx的屏幕广播"
        self._source_label: str = ""

        # ── 全屏投屏输入锁定（键鼠全锁 + 隐藏指针，仅全屏模式生效） ──
        # 由教师在开播前勾选（默认开），随 start 数据下发。
        self._lock_input: bool = True
        # 复用 client/input_lock.py 的 low-level hook 控制器；unlock 幂等、线程安全，
        # 进程退出时 Windows 自动卸载 hook（"意外情况"兜底）。
        self._input_lock: Optional[InputLockController] = None
        self._input_locked: bool = False
        self._secure_lockdown_active = False
        self._fullscreen_shell_guard = FullscreenShellGuard()
        self._fullscreen_shell_active = False
        self._fullscreen_shell_acquired = False
        self._receiver_activation_guard = WindowActivationGuard()
        self._receiver_activation_active = False
        self._shell_lifecycle_lock = threading.RLock()
        self._shell_release_retry_timer: Optional[threading.Timer] = None
        self._receiver_restore_retry_timer: Optional[threading.Timer] = None
        self._shell_retry_epoch = 0
        self._receiver_retry_epoch = 0

        # ── UI 存活监控（看门狗用） ──
        # _ui_tick_ts 每次 update_frame 更新；_tk_root 供看门狗在卡死时强制销毁
        self._ui_tick_ts: float = 0.0
        self._tk_root: Any = None
        self._stop_requested_ts: float = 0.0
        # 当前代际的 root 是否已被 display thread 自己 destroy 完成
        # (避免看门狗对已死的 root 再调一次 destroy 报误警)
        self._tk_destroyed_gen: int = -1

        # 会话代际号：_start 每次自增；后台线程捕获开始时的代际号，
        # 一旦与当前 self._generation 不一致就立即退出。
        # 这样即使上一次 _stop 没来得及 join，旧线程也不会"粘连"到新会话。
        self._generation: int = 0

    # ── BaseClientModule 接口 ──

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "start":
            return self._start(data)
        elif action == "stop":
            return self._stop(data)
        elif action == "frame":
            return self._receive_frame(data)
        elif action == "display_control":
            return self._handle_display_control(data)
        return {"ok": False, "error": f"unknown action: {action}"}

    def set_connector(self, connector) -> None:
        """由 main_new.py 注入, 用于回传 keyframe_request / stats / thumbnail。"""
        self._connector = connector

    def set_local_http_base(self, ws_url: str) -> None:
        self._player_runtime.set_local_http_base(ws_url)

    def ensure_player_runtime(self, origin: str = "") -> Optional[str]:
        """Resolve mpv from the explicit frame origin or current command origin."""
        return self._player_runtime.ensure(origin or self._active_origin)

    def _renderer_capabilities(self, software_h264: bool) -> dict:
        return {
            "supports_binary": True,
            "supports_h264_software": bool(software_h264),
            "hardware_candidate": True,
            "supports_bin_tiles": True,
            "active_renderer": self._renderer_name,
            "hardware_active": self._hardware_active,
            "primary_ready": self._primary_ready(software_h264),
        }

    def _native_renderer_available(self) -> Optional[str]:
        """Return path to client/native/classroom_media.exe when Tier 1 native rendering is enabled."""
        if self._custom_renderer_factory or sys.platform != "win32":
            return None
        try:
            from ..config import load_config
            cfg = load_config()
            native_cfg = getattr(cfg, "native", None)
            if native_cfg is not None and not bool(getattr(native_cfg, "media_renderer_enabled", True)):
                return None
        except Exception:
            pass
        exe = default_media_engine_path()
        return str(exe) if exe.is_file() else None

    def _primary_ready(self, software_h264: Optional[bool] = None) -> bool:
        """Report whether this active receiver can attempt the H.264 primary path.

        Readiness is a capability/runtime statement, not evidence that a frame was
        displayed.  Display truth continues to come only from ``displayed_fps``.
        """
        with self._renderer_lock:
            if not self._active:
                return False
            if self._native_media_primary:
                return True
            software_ready = (
                self._software_h264_capable
                if software_h264 is None
                else bool(software_h264)
            )
            manager = self._renderer_manager
            if software_ready:
                return True
            if manager is None:
                return False
            try:
                return bool(manager.hardware_ready)
            except Exception:
                return False

    def _emit_renderer_state(
        self,
        state: str,
        reason: str = "",
        *,
        expected_generation: Optional[int] = None,
        expected_session_id: Optional[str] = None,
    ) -> None:
        with self._renderer_lock:
            if (
                expected_generation is not None
                and expected_generation != self._generation
            ) or (
                expected_session_id is not None
                and expected_session_id != self._session_id
            ):
                return
            snapshot = (
                self._generation,
                self._session_id,
                str(state),
                self._renderer_name,
                self._hardware_active,
                self._primary_ready(),
                str(reason),
            )
            if snapshot == self._last_renderer_state:
                return
            self._last_renderer_state = snapshot
            conn = self._connector
            data = {
                "session_id": self._session_id,
                "state": str(state),
                "renderer": self._renderer_name,
                "hardware_active": self._hardware_active,
                "primary_ready": self._primary_ready(),
                "reason": str(reason),
            }
        if conn is None:
            return
        try:
            conn.send_event("screenbroadcast", "renderer_state", data)
        except Exception as exc:
            self._log.debug("renderer state send failed: %s", exc)

    def _renderer_context_is_current(self, generation: int, session_id: str) -> bool:
        return (
            self._active
            and self._generation == generation
            and self._session_id == session_id
        )

    def _close_renderer_async(self) -> None:
        with self._renderer_lock:
            manager = self._renderer_manager
            self._renderer_manager = None
            self._renderer_generation = -1
            self._renderer_seen_keyframe = False
            self._renderer_name = "software_tk"
            self._hardware_active = False
            self._native_overlay_hidden = False
        if manager is None:
            return
        try:
            manager.close_async()
        except Exception:
            pass

    def _set_native_overlay_visible(self, visible: bool) -> None:
        """Show/hide the native D3D11 child HWND when switching between H.264 and compat MJPEG."""
        with self._renderer_lock:
            manager = self._renderer_manager
            if manager is None:
                return
            set_vis = getattr(getattr(manager, "_renderer", None), "set_visible", None)
            if not callable(set_vis):
                return
            want_hidden = not bool(visible)
            if self._native_overlay_hidden == want_hidden:
                return
            self._native_overlay_hidden = want_hidden
            if want_hidden and self._hardware_active:
                self._hardware_active = False
                self._renderer_name = "software_tk"
        try:
            set_vis(bool(visible))
        except Exception:
            pass

    def _prepare_renderer(
        self,
        *,
        parent_hwnd: int,
        width: int,
        height: int,
        generation: int,
        session_id: str,
        origin: str,
    ) -> None:
        started_at = time.monotonic()
        manager: Optional[RendererManager] = None
        reason = ""
        native_exe = self._native_renderer_available()
        if native_exe:
            self._log.info(
                "native D3D11/MFT renderer starting (Tier 1): session=%s",
                session_id,
            )
            manager, reason = RendererManager.start_renderer(
                self._native_renderer_factory, native_exe, parent_hwnd, width, height,
            )
            if manager is not None and not reason:
                self._log.info(
                    "native D3D11/MFT renderer connected: session=%s elapsed=%.2fs",
                    session_id, time.monotonic() - started_at,
                )
            else:
                self._log.warning(
                    "native D3D11/MFT renderer unavailable (reason=%s); falling back to Tier 2 mpv",
                    reason or "native_start_failed",
                )
                with self._renderer_lock:
                    self._native_media_primary = False
                manager = None
                reason = ""

        if manager is None:
            self._log.info(
                "hardware renderer runtime preparation started: session=%s origin=%s",
                session_id, origin,
            )
            try:
                mpv_path = self._player_runtime.ensure(origin)
            except Exception:
                mpv_path = None
            elapsed = time.monotonic() - started_at
            if mpv_path:
                self._log.info(
                    "hardware renderer runtime ready: session=%s elapsed=%.1fs",
                    session_id, elapsed,
                )
                manager, reason = RendererManager.start_renderer(
                    self._renderer_factory, mpv_path, parent_hwnd, width, height,
                )
            else:
                self._log.warning(
                    "hardware renderer runtime unavailable: session=%s elapsed=%.1fs",
                    session_id, elapsed,
                )
                manager, reason = None, "runtime_unavailable"

        if reason or manager is None:
            if manager is not None:
                manager.close()
            if self._renderer_context_is_current(generation, session_id):
                with self._renderer_lock:
                    self._native_media_primary = False
                self._log.warning(
                    "hardware renderer unavailable: session=%s reason=%s; "
                    "falling back to software",
                    session_id, reason or "renderer_prepare_failed",
                )
                self._emit_renderer_state(
                    "fallback",
                    reason or "renderer_prepare_failed",
                    expected_generation=generation,
                    expected_session_id=session_id,
                )
            return

        with self._renderer_lock:
            if not self._renderer_context_is_current(generation, session_id):
                stale = True
            else:
                stale = False
                self._renderer_manager = manager
                self._renderer_generation = generation
                self._renderer_seen_keyframe = False
                self._renderer_name = "software_tk"
                self._hardware_active = False
        if stale:
            manager.close()
            return
        self._log.info(
            "hardware renderer process connected: session=%s; "
            "waiting for primary H.264 keyframe",
            session_id,
        )
        self._request_keyframe(
            "renderer_promotion",
            force=True,
            expected_generation=generation,
            expected_session_id=session_id,
        )
        self._emit_renderer_state(
            "preparing",
            expected_generation=generation,
            expected_session_id=session_id,
        )

    def _start_renderer_prepare(
        self,
        *,
        parent_hwnd: int,
        width: int,
        height: int,
        generation: int,
    ) -> None:
        session_id = self._session_id
        origin = self._active_origin
        thread = threading.Thread(
            target=self._prepare_renderer,
            kwargs={
                "parent_hwnd": parent_hwnd,
                "width": max(1, int(width)),
                "height": max(1, int(height)),
                "generation": generation,
                "session_id": session_id,
                "origin": origin,
            },
            daemon=True,
            name="screenbroadcast-renderer-prepare",
        )
        thread.start()

    def _set_renderer_paused_async(self, value: bool) -> None:
        with self._renderer_lock:
            manager = self._renderer_manager
            generation = self._generation
            session_id = self._session_id
        if manager is None:
            return

        manager.set_paused_async(
            bool(value),
            lambda reason: self._fallback_to_software(
                reason,
                expected_manager=manager,
                expected_generation=generation,
                expected_session_id=session_id,
            ),
        )

    def _fallback_to_software(
        self,
        reason: str,
        *,
        expected_manager: Optional[RendererManager] = None,
        expected_generation: Optional[int] = None,
        expected_session_id: Optional[str] = None,
    ) -> bool:
        with self._renderer_lock:
            if (
                expected_manager is not None
                and expected_manager is not self._renderer_manager
            ) or (
                expected_generation is not None
                and expected_generation != self._generation
            ) or (
                expected_session_id is not None
                and expected_session_id != self._session_id
            ):
                return False
            manager = self._renderer_manager
            generation = self._generation
            session_id = self._session_id
            self._renderer_manager = None
            self._renderer_generation = -1
            self._renderer_seen_keyframe = False
            self._renderer_name = "software_tk"
            self._hardware_active = False
            self._native_media_primary = False
            self._native_overlay_hidden = False
        # Lock rule: renderer/frame locks are never nested; connector I/O runs
        # outside both. This keeps WS backlog and async renderer fallback acyclic.
        with self._frame_lock:
            self._v3_buf.clear()
            self._v3_awaiting_key = True
        if manager is not None:
            try:
                manager.close_async()
            except Exception:
                pass
        if session_id or manager is not None:
            self._log.warning(
                "hardware renderer fallback: session=%s reason=%s; "
                "software_h264_ready=%s",
                session_id, reason, self._primary_ready(),
            )
        self._request_keyframe(
            "renderer_fallback",
            force=True,
            expected_generation=generation,
            expected_session_id=session_id,
        )
        self._emit_renderer_state(
            "fallback",
            reason,
            expected_generation=generation,
            expected_session_id=session_id,
        )
        return True

    def _route_hardware_frame(
        self, header: dict, payload: bytes, *, now: Optional[float] = None,
    ) -> bool:
        with self._renderer_lock:
            manager = self._renderer_manager
            if manager is None or self._renderer_generation != self._generation:
                return False
            seen_keyframe = self._renderer_seen_keyframe
            generation = self._generation
            session_id = self._session_id

        is_key = bool(header.get("key", False))
        if not seen_keyframe and not is_key:
            return False
        if is_key and not seen_keyframe:
            with self._renderer_lock:
                if manager is not self._renderer_manager:
                    return False
                self._renderer_seen_keyframe = True

        try:
            accepted = manager.push_h264(header, payload)
        except Exception:
            accepted = False
        if not accepted:
            reason = "renderer_write_failed"
            try:
                reason = manager.fallback_decision().reason or reason
            except Exception:
                pass
            self._fallback_to_software(
                reason,
                expected_manager=manager,
                expected_generation=generation,
                expected_session_id=session_id,
            )
            return True

        accepted_at = time.time() if now is None else float(now)
        with self._renderer_lock:
            if (
                manager is self._renderer_manager
                and generation == self._generation
                and session_id == self._session_id
            ):
                # Accepted backend activity is a liveness signal only. It is not
                # physical display/presentation telemetry.
                self._last_hardware_accepted_at = accepted_at

        try:
            st = manager.stats()
            hardware_ready = bool(st.hardware_active and not st.error)
            renderer_kind = str(st.renderer or "mpv")
        except Exception:
            self._fallback_to_software(
                "renderer_state_failed",
                expected_manager=manager,
                expected_generation=generation,
                expected_session_id=session_id,
            )
            return True

        is_native_renderer = renderer_kind.startswith("native_")
        if is_native_renderer and self._native_overlay_hidden:
            self._set_native_overlay_visible(True)
        if hardware_ready:
            with self._renderer_lock:
                if (
                    manager is self._renderer_manager
                    and self._renderer_generation == self._generation
                    and self._renderer_seen_keyframe
                    and (is_native_renderer or self._software_first_frame_displayed)
                ):
                    promoted = not self._hardware_active
                    self._renderer_name = renderer_kind
                    self._hardware_active = True
                    hardware_active = True
                else:
                    promoted = False
                    hardware_active = False
            if promoted:
                self._log.info(
                    "hardware renderer active: session=%s renderer=%s",
                    session_id, renderer_kind,
                )
                self._emit_renderer_state(
                    "active",
                    expected_generation=generation,
                    expected_session_id=session_id,
                )
            return hardware_active or is_native_renderer
        # For Tier 1 native D3D11/MFT, consume H.264 exclusively right away so Python never
        # imports av/numpy/PIL or runs warm-up dual-decoding.
        return is_native_renderer

    def _deadman_expired(self, *, now: float, threshold: float) -> bool:
        with self._renderer_lock:
            manager = self._renderer_manager if self._hardware_active else None
            hardware_activity = self._last_hardware_accepted_at
        if manager is not None:
            try:
                if manager.hardware_ready:
                    return bool(
                        hardware_activity
                        and float(now) - hardware_activity > float(threshold)
                    )
            except Exception:
                pass
        return bool(
            self._last_frame_at
            and float(now) - self._last_frame_at > float(threshold)
        )

    def _mark_software_canvas_displayed(
        self, *, generation: int, session_id: str, root: Any,
    ) -> bool:
        """Open hardware promotion only for the window that actually rendered."""
        with self._renderer_lock:
            if (
                not self._active
                or generation != self._generation
                or session_id != self._session_id
                or root is not self._tk_root
            ):
                return False
            self._software_first_frame_displayed = True
            return True

    # ── 输入锁定（全屏投屏时锁键鼠 + 隐藏指针） ──

    def _apply_input_lock(self) -> None:
        """锁定学生端键盘 + 鼠标（仅当教师启用 lock_input 时）。

        可从 Tk 线程或任意线程调用；InputLockController 内部自带锁与消息泵线程，
        lock() 幂等。正常情况下 hook 安装在毫秒级完成。
        """
        if not self._lock_input:
            return
        if not InputLockController.supported():
            return
        try:
            if self._input_lock is None:
                self._input_lock = InputLockController()
            result = self._input_lock.lock(keyboard=True, mouse=True)
            if not result.get("ok"):
                self._input_locked = False
                self._log.warning("broadcast input lock unavailable: %s", result.get("error"))
                return
            if not self._input_locked:
                self._log.info("broadcast fullscreen: student input locked (keyboard+mouse)")
            self._input_locked = True
        except Exception as exc:
            self._log.warning("apply input lock failed: %s", exc)

    def _release_input_lock(self) -> None:
        """无条件解除输入锁定。幂等、线程安全；停止 / 切窗口 / 退出 / 异常均调用。"""
        ctrl = self._input_lock
        if ctrl is None:
            return
        try:
            ctrl.unlock()
        except Exception as exc:
            self._log.debug("release input lock failed: %s", exc)
        if self._input_locked:
            self._log.info("broadcast: student input unlocked")
        self._input_locked = False

    def _apply_secure_lockdown(self) -> None:
        if self._secure_lockdown_active:
            return
        try:
            from ..secure_lockdown import apply_lockdown
            apply_lockdown("broadcast")
            self._secure_lockdown_active = True
        except Exception:
            self._log.warning("apply secure lockdown (broadcast) failed", exc_info=True)

    def _release_secure_lockdown(self) -> None:
        if not self._secure_lockdown_active:
            return
        try:
            from ..secure_lockdown import release_lockdown
            release_lockdown("broadcast")
            self._secure_lockdown_active = False
        except Exception:
            self._log.warning("release secure lockdown (broadcast) failed", exc_info=True)

    def _apply_fullscreen_shell_guard(self) -> None:
        """Dismiss transient UI and suppress notification center for fullscreen."""
        with self._shell_lifecycle_lock:
            self._shell_retry_epoch += 1
            if self._shell_release_retry_timer is not None:
                self._shell_release_retry_timer.cancel()
                self._shell_release_retry_timer = None
            if self._fullscreen_shell_active:
                return
            self._fullscreen_shell_active = True
            dismiss_transient_shell_ui()
            try:
                self._fullscreen_shell_acquired = bool(self._fullscreen_shell_guard.acquire())
            except Exception:
                self._fullscreen_shell_acquired = False
                self._log.warning("apply fullscreen shell guard failed", exc_info=True)

    def _release_fullscreen_shell_guard(self, *, expected_retry_epoch: Optional[int] = None) -> bool:
        """Release fullscreen shell suppression; repeated calls are safe."""
        with self._shell_lifecycle_lock:
            if (expected_retry_epoch is not None
                    and expected_retry_epoch != self._shell_retry_epoch):
                return True
            if not self._fullscreen_shell_active:
                return True
            if not self._fullscreen_shell_acquired:
                self._fullscreen_shell_active = False
                return True
            try:
                if self._fullscreen_shell_guard.release():
                    self._fullscreen_shell_acquired = False
                    self._fullscreen_shell_active = False
                    return True
                self._log.warning("fullscreen shell guard release deferred for retry")
            except Exception:
                self._log.warning("release fullscreen shell guard failed", exc_info=True)
            self._schedule_shell_release_retry()
            return False

    def _schedule_shell_release_retry(self) -> None:
        if (self._shell_release_retry_timer is not None
                and self._shell_release_retry_timer.is_alive()):
            return

        retry_epoch = self._shell_retry_epoch

        def _retry():
            with self._shell_lifecycle_lock:
                if retry_epoch != self._shell_retry_epoch:
                    return
                self._shell_release_retry_timer = None
            self._release_fullscreen_shell_guard(expected_retry_epoch=retry_epoch)

        timer = threading.Timer(1.0, _retry)
        timer.daemon = True
        self._shell_release_retry_timer = timer
        timer.start()

    def _enable_fullscreen_receiver(self, hwnd: int) -> None:
        with self._shell_lifecycle_lock:
            self._receiver_retry_epoch += 1
            if self._receiver_restore_retry_timer is not None:
                self._receiver_restore_retry_timer.cancel()
                self._receiver_restore_retry_timer = None
            if self._receiver_activation_active:
                return
            try:
                enabled = bool(self._receiver_activation_guard.enable(hwnd))
                self._receiver_activation_active = (
                    enabled or bool(self._receiver_activation_guard.needs_restore)
                )
            except Exception:
                self._log.warning("make fullscreen receiver non-activating failed", exc_info=True)

    def _restore_windowed_receiver(self, *, expected_retry_epoch: Optional[int] = None) -> None:
        with self._shell_lifecycle_lock:
            if (expected_retry_epoch is not None
                    and expected_retry_epoch != self._receiver_retry_epoch):
                return
            if not self._receiver_activation_active:
                return
            try:
                if self._receiver_activation_guard.restore():
                    self._receiver_activation_active = False
                    return
            except Exception:
                self._log.warning("restore receiver activation style failed", exc_info=True)
            self._schedule_receiver_restore_retry()

    def _schedule_receiver_restore_retry(self) -> None:
        if (self._receiver_restore_retry_timer is not None
                and self._receiver_restore_retry_timer.is_alive()):
            return

        retry_epoch = self._receiver_retry_epoch

        def _retry():
            with self._shell_lifecycle_lock:
                if retry_epoch != self._receiver_retry_epoch:
                    return
                self._receiver_restore_retry_timer = None
            self._restore_windowed_receiver(expected_retry_epoch=retry_epoch)

        timer = threading.Timer(1.0, _retry)
        timer.daemon = True
        self._receiver_restore_retry_timer = timer
        timer.start()

    def handle_binary_frame(self, header: dict, payload: bytes) -> None:
        """二进制广播帧入口 (由 connector 派发)。

        流式编码 (h264/vp8): 全部按序入 _v3_buf,解码线程逐帧喂解码器、
        只显示最新 — 任何 delta 被跳过都会花屏,所以这里绝不按 seq 丢帧。
        积压超过 _V3_BUF_MAX → 清空 + 等关键帧 + 限频请求 IDR。
        其余 codec (mjpeg/mjpeg_tiles): 每帧独立,维持单槽最新帧语义。
        """
        if not self._active:
            return
        sid = str(header.get("session_id", "") or "")
        if sid and self._session_id and sid != self._session_id:
            return  # 不属于当前 session

        codec = str(header.get("codec", "h264") or "h264")
        if codec not in ("h264", "vp8"):
            self._set_native_overlay_visible(False)
            seq = int(header.get("seq", 0) or 0)
            if seq and seq <= self._last_decoded_seq:
                return
            with self._frame_lock:
                incoming = ("__binary__", header, payload)
                merged = _coalesce_pending_mjpeg_tiles(
                    self._pending_frame, incoming,
                )
                self._pending_frame = merged if merged is not None else incoming
            self._record_received_frame()
            self._frame_event.set()
            return

        if codec == "h264" and self._route_hardware_frame(header, payload):
            self._record_received_frame()
            return

        is_key = bool(header.get("key", False))
        request_backlog_keyframe = False
        with self._frame_lock:
            if self._v3_awaiting_key and not is_key:
                return
            if len(self._v3_buf) >= _V3_BUF_MAX:
                self._v3_buf.clear()
                self._v3_awaiting_key = True
                if not is_key:
                    request_backlog_keyframe = True
            if not request_backlog_keyframe:
                self._v3_buf.append(("__binary__", header, payload))
                if is_key:
                    self._v3_awaiting_key = False
        if request_backlog_keyframe:
            self._request_keyframe("client_backlog")
            return
        self._record_received_frame()
        self._frame_event.set()

    def _take_frames(self):
        """解码线程取帧: 返回 (v3 流式帧批量, 单槽最新帧)。"""
        with self._frame_lock:
            batch = self._v3_buf
            self._v3_buf = []
            frame = self._pending_frame
            self._pending_frame = None
        return batch, frame

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": False, "error": "sync not supported"}

    def get_status(self) -> dict:
        _, av_available = _ensure_av()
        return {
            "active": self._active,
            "session_id": self._session_id,
            "mode": self._mode,
            "decoder": "turbojpeg" if _get_turbo() is not None else "pil",
            "video_decoder": "pyav" if av_available else "none",
            "supports_v3": av_available,
            "paused": self._paused,
        }

    def get_config(self, tables: List[str] = None) -> dict:
        return {}

    def stop(self):
        if self._active:
            self._stop({})

    # ── 命令处理 ──

    def _remember_stopped_session(self, session_id: str) -> None:
        session_id = str(session_id or "")
        if not session_id:
            return
        with self._session_history_lock:
            if session_id in self._session_tombstones:
                return
            if len(self._session_tombstone_order) >= _SESSION_TOMBSTONE_LIMIT:
                expired = self._session_tombstone_order.popleft()
                self._session_tombstones.discard(expired)
            self._session_tombstone_order.append(session_id)
            self._session_tombstones.add(session_id)

    def _is_stopped_session(self, session_id: str) -> bool:
        session_id = str(session_id or "")
        if not session_id:
            return False
        with self._session_history_lock:
            return session_id in self._session_tombstones

    def _start(self, data: dict) -> dict:
        native_exe = self._native_renderer_available()
        if native_exe:
            # Keep main Python process completely free of av / numpy / PIL when Tier 1 native
            # classroom_media.exe is available; fall back to lazy import only if fallback occurs.
            # Probe PyAV via find_spec (0-import) for fallback truthfulness, and advertise
            # h264_ready=True (classroom_media.exe provides both D3D11VA HW and SIMD SW MFT)
            # so current and unmodified/remote servers select primary_probe + supports_v3=True.
            av_available = _has_av_module()
            h264_ready = True
            _turbo = None
        else:
            _, av_available = _ensure_av()
            h264_ready = bool(av_available)
            _turbo = _get_turbo()
        session_id = data.get("session_id", "")
        new_origin = str(data.get("__origin__", "") or "remote")
        self._log.info(
            "broadcast start: session=%s origin=%s jpeg_decoder=%s "
            "h264_software=%s hardware_renderer=%s",
            session_id, new_origin,
            "lazy" if native_exe else ("turbojpeg" if _turbo else "pil"),
            bool(av_available),
            "native_d3d11_preparing" if native_exe else "preparing",
        )

        # 幂等：同一 session 且已在运行，跳过（防止 replay + auto_sync 重复触发）
        if self._active and self._session_id == session_id:
            mode = data.get("mode")
            if mode and mode != self._mode:
                self._handle_display_control({"action": "set_mode", "value": mode})
            self._log.info("broadcast already active for session=%s, skipping", session_id)
            # 仍回带能力位：服务端可能在重连/迟到加入时重新探测该设备能力
            return {
                "ok": True,
                "message": "already active",
                "session_id": session_id,
                "supports_v2": True,
                "supports_v3": bool(h264_ready),
                **self._renderer_capabilities(h264_ready),
            }

        if self._is_stopped_session(session_id):
            self._log.info(
                "ignoring stale broadcast start for stopped session=%s",
                session_id,
            )
            return {
                "ok": True,
                "stale_session": True,
                "session_id": session_id,
                "supports_v2": True,
                "supports_v3": bool(h264_ready),
                **self._renderer_capabilities(h264_ready),
            }

        # 多教师场景: 当前已有另一 origin 的活跃广播, 不强制切换, 但记录备选
        if (self._active and self._active_origin
                and new_origin and new_origin != self._active_origin):
            self._alternates[new_origin] = {
                "session_id": session_id,
                "data": dict(data),
            }
            with self._ctrl_lock:
                self._ctrl_queue.append({
                    "action": "alternate_available",
                    "value": new_origin,
                })
            self._log.info(
                "alternate broadcast detected: keeping origin=%s, alternate origin=%s session=%s",
                self._active_origin, new_origin, session_id,
            )
            return {
                "ok": True,
                "alternate_only": True,
                "supports_v2": True,
                "supports_v3": bool(h264_ready),
                **self._renderer_capabilities(h264_ready),
            }

        if self._active:
            self._stop({})

        # 代际号自增：旧线程（如果还在苟延残喘）看到 gen 不匹配会立刻退出
        self._generation += 1
        my_gen = self._generation

        self._session_id = session_id
        self._active = True
        self._software_h264_capable = bool(av_available)
        self._native_media_primary = bool(native_exe)
        self._active_origin = new_origin
        with self._renderer_lock:
            self._renderer_manager = None
            self._renderer_generation = -1
            self._renderer_seen_keyframe = False
            self._renderer_name = "software_tk"
            self._hardware_active = False
            self._native_overlay_hidden = False
            self._software_first_frame_displayed = False
            self._last_hardware_accepted_at = 0.0
            self._last_renderer_state = None
        # 不清空 alternates (其它源仍可能是有效备选), 但移除当前 origin 自己
        self._alternates.pop(new_origin, None)
        self._mode = data.get("mode", "fullscreen") or "fullscreen"
        self._source_type = str(data.get("source_type", "teacher") or "teacher")
        self._source_label = str(data.get("source_label", "") or "").strip()
        self._lock_input = bool(data.get("lock_input", True))
        self._stop_event.clear()
        with self._frame_lock:
            self._pending_frame = None
            self._v3_buf = []
            self._v3_awaiting_key = False
        self._frame_event.clear()
        self._last_decoded_seq = -1
        with self._ready_lock:
            self._ready_pil = None
            self._ready_seq = -1
        with self._mosaic_lock:
            self._mosaic = None
            self._mosaic_size = (0, 0)
            self._mosaic_grid = (0, 0)
        with self._ctrl_lock:
            self._ctrl_queue.clear()
        self._tk_root = None
        self._ui_tick_ts = 0.0
        self._stop_requested_ts = 0.0
        self._reset_telemetry_rates()

        # 解码 worker
        self._decode_thread = threading.Thread(
            target=self._decode_loop,
            args=(my_gen,),
            daemon=True,
            name="screenbroadcast-decode",
        )
        self._decode_thread.start()

        # 显示窗口
        self._window_thread = threading.Thread(
            target=self._display_loop,
            args=(my_gen,),
            daemon=True,
            name="screenbroadcast-display",
        )
        self._window_thread.start()

        # UI 看门狗：stop 被请求后，若 UI 线程卡死（update_frame 长时间没 tick）
        # 则强制销毁窗口；避免"广播已停但客户端窗口不消失"。
        self._watchdog_thread = threading.Thread(
            target=self._ui_watchdog_loop,
            args=(my_gen,),
            daemon=True,
            name="screenbroadcast-watchdog",
        )
        self._watchdog_thread.start()

        return {
            "ok": True,
            "message": "broadcast display started",
            "supports_v2": True,
            "supports_v3": bool(h264_ready),
            **self._renderer_capabilities(h264_ready),
            "decoder": "lazy" if native_exe else ("turbojpeg" if _turbo is not None else "pil"),
            "video_decoder": "native_d3d11" if native_exe else ("pyav" if av_available else "none"),
        }

    def _stop(self, data: dict, *, remember_session: bool = True) -> dict:
        """
        停止广播（非阻塞）。

        不再 join 解码/UI 线程——join 会阻塞 asyncio 接收循环最长数秒，
        而且 UI 卡死时 join 超时也拿不回窗口。改为：
          1. 设 _stop_event —— update_frame 下一次 tick 自然调用 root.destroy
          2. 记录 _stop_requested_ts —— UI 线程卡死时看门狗接手硬销毁
        线程对象让 GC 回收；新一次 start 会重建。
        不跨线程调用 Tk API（after/after_idle 都不是线程安全的）。
        """
        requested_session_id = str(data.get("session_id", "") or "")
        if (
            requested_session_id
            and self._session_id
            and requested_session_id != self._session_id
        ):
            self._remember_stopped_session(requested_session_id)
            self._log.info(
                "ignoring stale broadcast stop: requested=%s active=%s",
                requested_session_id, self._session_id,
            )
            return {"ok": True, "stale_session": True}

        if remember_session:
            self._remember_stopped_session(
                requested_session_id or self._session_id,
            )
        self._log.info("broadcast stop: session=%s", self._session_id)
        self._active = False
        self._software_h264_capable = False
        self._native_media_primary = False
        self._close_renderer_async()
        # 第一时间解除输入锁定 —— 这条在网络/asyncio 线程上同步执行，即使 Tk 线程卡死
        # 也能保证学生键鼠不会被永久锁住（"退出广播自动解除，含意外情况"）。
        self._release_input_lock()
        self._release_fullscreen_shell_guard()
        self._restore_windowed_receiver()
        # 同样在网络线程上同步解除无障碍/Win+L/注销 逃逸锁定，确保即使 UI 卡死也不会永久留住
        self._release_secure_lockdown()
        self._stop_event.set()
        self._stop_requested_ts = time.time()
        self._frame_event.set()  # 唤醒解码线程

        self._session_id = ""
        with self._frame_lock:
            self._pending_frame = None
            self._v3_buf = []
            self._v3_awaiting_key = False
        with self._ready_lock:
            self._ready_pil = None
        with self._mosaic_lock:
            self._mosaic = None
            self._mosaic_size = (0, 0)
            self._mosaic_grid = (0, 0)
        if self._video_decoder is not None:
            try:
                self._video_decoder.close()
            except Exception:
                pass
            self._video_decoder = None
            self._video_codec = ""
        self._paused = False
        self._last_frame_at = 0.0
        self._decode_count = 0
        self._decode_err_count = 0
        self._last_codec_used = ""
        gc.collect()

        return {"ok": True, "message": "broadcast display stopped"}

    # ── UI 看门狗：防止 UI 线程卡死导致窗口挂住 ──

    def _ui_watchdog_loop(self, my_gen: int) -> None:
        """监控 UI 存活状态。

        唯一职责：在以下任一条件成立时，强制销毁本代际的窗口：
          (a) stop 已请求（_stop_event.is_set()），且窗口未及时销毁
          (b) 代际已推进（新会话启动），但本代际的窗口还在，必须让位

        重要：广播**仍在进行**时（未请求 stop 且 gen 未变），看门狗绝不干预，
        哪怕 UI 暂时卡顿——稳定性优先。
        """
        # 温和销毁后的宽限时间；超过就硬销毁。
        # 给 UI 线程留足时间处理当前帧 + Tk event queue。
        FORCE_DESTROY_AFTER = 3.0
        # 本代际窗口的 root 句柄（由 display_loop 赋到 self._tk_root）；
        # 看门狗捕获局部引用，防止后续 self._tk_root 被新会话重写后丢失旧引用。
        my_root = None
        trigger_ts = 0.0

        while True:
            try:
                time.sleep(1.0)

                # 绑定本代际的 root（display_loop 启动稍晚于本线程）
                if my_root is None and self._generation == my_gen:
                    my_root = self._tk_root

                stop_requested = self._stop_event.is_set()
                gen_stale = (self._generation != my_gen)

                if not stop_requested and not gen_stale:
                    # 广播仍在本代际正常运行：不干预
                    trigger_ts = 0.0
                    continue

                # display thread 已自己 destroy 完成 → 看门狗使命完成, 不需要兜底
                if self._tk_destroyed_gen == my_gen:
                    return

                # 需要销毁：记录首次触发时间
                if trigger_ts == 0.0:
                    trigger_ts = (self._stop_requested_ts
                                  if stop_requested and self._stop_requested_ts > 0
                                  else time.time())

                if my_root is None:
                    # 本代际的窗口从未建立（例如非 Windows 环境或创建失败）
                    return

                elapsed = time.time() - trigger_ts
                if elapsed < FORCE_DESTROY_AFTER:
                    continue

                # UI 线程卡死了。跨线程调 destroy 不保证 Tk 内部一致，
                # 但权衡：要么让窗口挂到进程结束（用户看到"广播已停但窗口还在"），
                # 要么冒险硬销毁（最坏结果是 Tk 线程崩掉，daemon 线程不会影响主进程）。
                # 用户明确要求"别让屏幕广播还存在但客户端不显示"——反过来也成立：
                # 广播已停就必须让窗口消失。硬销毁是兜底手段。
                self._log.info(
                    "UI watchdog (gen=%d): force destroy after %.1fs (display thread "
                    "should normally self-destroy in ms; this fallback is best-effort)",
                    my_gen, elapsed,
                )
                try:
                    my_root.destroy()
                except Exception as exc:
                    # Tk 限制: destroy 必须在创建 root 的线程内调用,
                    # 跨线程会抛 "main thread is not in main loop"。
                    # 这是 expected, 不是真实问题; daemon display thread
                    # 会随 Python 进程退出自然清理。降到 debug 级别。
                    self._log.debug("watchdog cross-thread destroy expectedly failed: %s", exc)
                # 如果本代际就是当前代际，顺手清掉 _tk_root
                if self._generation == my_gen:
                    self._tk_root = None
                return
            except Exception:
                # 看门狗自身绝不允许因异常退出——卡死场景正依赖它兜底
                continue

    _frame_recv_count = 0

    def _receive_frame(self, data: dict) -> dict:
        """
        接收帧（网络线程）：仅入队最新一帧，立即返回。
        所有解码工作交给 _decode_loop。
        """
        if not data:
            return {"ok": False, "error": "empty frame"}

        # seq 过期帧直接丢弃
        seq = int(data.get("seq", 0) or 0)
        if seq and seq <= self._last_decoded_seq:
            return {"ok": True, "skipped": "stale"}

        self._set_native_overlay_visible(False)
        with self._frame_lock:
            merged = _coalesce_pending_mjpeg_tiles(self._pending_frame, data)
            self._pending_frame = merged if merged is not None else data
        self._record_received_frame()
        self._frame_event.set()

        self._frame_recv_count += 1
        if self._frame_recv_count <= 3 or self._frame_recv_count % 200 == 0:
            self._log.info("broadcast frame received (#%d, seq=%s)",
                           self._frame_recv_count, seq)
        return {"ok": True}

    def _handle_display_control(self, data: dict) -> dict:
        """教师远程控制：set_mode fullscreen/windowed, set_paused True/False"""
        incoming_session_id = str(data.get("session_id", "") or "")
        if incoming_session_id and incoming_session_id != self._session_id:
            return {"ok": True, "stale_session": True}
        ctrl_action = data.get("action", "")
        ctrl_value = data.get("value")
        origin = str(data.get("__origin__", "") or "unknown")
        previous_mode = self._mode

        if ctrl_action == "set_mode" and ctrl_value in ("fullscreen", "windowed"):
            self._mode = str(ctrl_value)
        elif ctrl_action == "set_paused":
            self._paused = bool(ctrl_value)
            self._set_renderer_paused_async(self._paused)

        with self._ctrl_lock:
            self._ctrl_queue.append({"action": ctrl_action, "value": ctrl_value})

        self._log.info(
            "display control: action=%s value=%s origin=%s previous_mode=%s desired_mode=%s",
            ctrl_action, ctrl_value, origin, previous_mode, self._mode,
        )
        return {"ok": True}

    # ── 解码 worker（独立线程） ──

    def _decode_loop(self, my_gen: int) -> None:
        """
        持续从 _pending_frame 取最新帧，解码后写入 _ready_pil（back buffer）。
        UI 线程仅做 swap，不做任何解码。

        my_gen: 本线程所属的会话代际；若 self._generation 已推进（新会话启动），
        本线程必须立即退出，避免污染新会话的状态。
        """
        while not self._stop_event.is_set() and self._generation == my_gen:
            self._frame_event.wait(timeout=0.5)
            if self._stop_event.is_set() or self._generation != my_gen:
                return
            self._frame_event.clear()

            batch, frame = self._take_frames()
            if batch:
                last_pil, last_seq = self._decode_stream_batch(batch)
                if last_pil is not None:
                    self._last_decoded_seq = last_seq
                    with self._ready_lock:
                        self._ready_pil = last_pil
                        self._ready_seq = last_seq
            if frame is None:
                continue

            try:
                pil_img, seq = self._decode_one(frame)
            except Exception as exc:
                self._log.warning("decode error: %s", exc)
                continue
            if pil_img is None:
                continue

            self._last_decoded_seq = seq
            with self._ready_lock:
                self._ready_pil = pil_img
                self._ready_seq = seq

    def _decode_stream_batch(self, batch) -> Tuple[Optional[Any], int]:
        """Decode every prediction packet but materialize only the newest frame.

        H.264/VP8 deltas must all reach the codec in order.  Converting every
        decoded 1080p frame to a PIL image is unnecessary, however, because the
        UI can display only the newest result from this batch.  On complex
        scenes that conversion used to dominate the worker and build seconds
        of latency despite the network being healthy.
        """
        latest_frame = None
        latest_seq = -1
        for item in batch:
            try:
                decoded_frame, seq = self._decode_one(
                    item, materialize_video=False,
                )
            except Exception as exc:
                self._log.warning("decode error: %s", exc)
                continue
            if decoded_frame is not None:
                latest_frame = decoded_frame
                latest_seq = seq
        if latest_frame is None:
            return None, -1
        try:
            return latest_frame.to_image(), latest_seq
        except Exception as exc:
            self._decode_err_count += 1
            self._log.warning("video frame conversion failed: %s", exc)
            return None, -1

    def _decode_one(self, frame, *, materialize_video: bool = True):
        """
        解码单帧。返回 (PIL.Image | None, seq)。

        支持三种载荷:
          v3 (binary): ("__binary__", header_dict, payload_bytes) — H.264 / VP8
          v2 (json):   { frame_v2: True, full|delta, width, height, grid:[gx,gy], tiles:[{i, b64}] }
          v1 (json):   { image_base64, width, height }
        """
        # v3 binary
        if isinstance(frame, tuple) and len(frame) == 3 and frame[0] == "__binary__":
            _, header, payload = frame
            seq = int(header.get("seq", 0) or 0)
            codec = str(header.get("codec", "h264") or "h264")
            paused = bool(header.get("paused", False))
            self._paused = paused
            if paused or not payload:
                return None, seq
            if codec == "mjpeg_tiles":
                grid = header.get("grid") or [0, 0]
                tiles, off = [], 0
                for t in header.get("tiles") or []:
                    ln = max(0, int(t.get("len", 0) or 0))
                    idx = int(t.get("i", -1))
                    tiles.append((idx, bytes(payload[off:off + ln])))
                    off += ln
                pil = self._apply_tiles(
                    int(header.get("w", 0) or 0), int(header.get("h", 0) or 0),
                    int(grid[0] or 0), int(grid[1] or 0),
                    bool(header.get("full")), tiles)
                self._last_codec_used = "mjpeg_tiles"
                if pil is not None:
                    self._decode_count += 1
                    self._record_decoded_frame()
                return pil, seq
            try:
                if self._video_decoder is None or self._video_codec != codec:
                    if self._video_decoder is not None:
                        self._video_decoder.close()
                    self._video_decoder = _VideoDecoder(codec=codec)
                    self._video_codec = codec
                if materialize_video:
                    decoded = self._video_decoder.push(
                        bytes(payload), keyframe=bool(header.get("key", False)),
                    )
                else:
                    decoded = self._video_decoder.push_frame(
                        bytes(payload), keyframe=bool(header.get("key", False)),
                    )
                if decoded is None:
                    return None, seq
                self._decode_count += 1
                self._record_decoded_frame()
                self._last_codec_used = codec
                return decoded, seq
            except Exception as exc:
                self._decode_err_count += 1
                # 解码失败 → 请求关键帧重发
                self._request_keyframe(f"decode_error: {exc}")
                return None, seq

        # v1 / v2 JSON: 教师 WebUI 选了 MJPEG 兼容模式; 把视频解码器释放
        # 并刷新 _last_codec_used, 避免 stats 仍报 h264 误导健康面板
        if self._video_decoder is not None:
            try:
                self._video_decoder.close()
            except Exception:
                pass
            self._video_decoder = None
            self._video_codec = ""

        seq = int(frame.get("seq", 0) or 0)
        if frame.get("frame_v2"):
            self._last_codec_used = "mjpeg_tiles"
            pil = self._decode_v2(frame)
            if pil is not None:
                self._decode_count += 1
                self._record_decoded_frame()
            return pil, seq

        b64 = frame.get("image_base64", "")
        if not b64:
            return None, seq
        try:
            jpg = base64.b64decode(b64)
        except Exception:
            return None, seq
        self._last_codec_used = "mjpeg"
        pil = _decode_jpeg_bytes(jpg)
        if pil is not None:
            self._decode_count += 1
            self._record_decoded_frame()
        return pil, seq

    def _record_received_frame(self, now=None) -> None:
        self._receive_rate.mark(now=now)
        self._receive_rate_1s.mark(now=now)

    def _record_decoded_frame(self, now=None) -> None:
        self._decode_rate.mark(now=now)

    def _record_displayed_frame(self, now=None) -> None:
        self._display_rate.mark(now=now)
        self._display_rate_1s.mark(now=now)
        self._display_gap_p95.mark(now=now)

    def _reset_telemetry_rates(self) -> None:
        self._receive_rate = SlidingRate()
        self._receive_rate_1s = SlidingRate(window_seconds=1.0)
        self._decode_rate = SlidingRate()
        self._display_rate = SlidingRate()
        self._display_rate_1s = SlidingRate(window_seconds=1.0)
        self._display_gap_p95 = SlidingGapP95()

    def _emit_stats(
        self, now=None, *, displayed_seq: int = -1, adaptive_sample: bool = True,
    ) -> None:
        conn = self._connector
        if conn is None:
            return
        ts = time.monotonic() if now is None else float(now)
        queue_depth = len(self._v3_buf) if self._v3_buf else int(self._pending_frame is not None)
        renderer_name = "software_tk"
        hardware_active = False
        displayed_fps = self._display_rate.snapshot(ts)
        displayed_fps_1s = self._display_rate_1s.snapshot(ts)
        frame_gap_p95_ms = self._display_gap_p95.snapshot(ts)
        with self._renderer_lock:
            manager = self._renderer_manager
            renderer_is_active = self._hardware_active
            renderer_generation = self._generation
            renderer_session_id = self._session_id
        if manager is not None:
            try:
                renderer_stats = manager.stats()
                if renderer_stats.error:
                    self._fallback_to_software(
                        renderer_stats.error,
                        expected_manager=manager,
                        expected_generation=renderer_generation,
                        expected_session_id=renderer_session_id,
                    )
                elif renderer_is_active:
                    renderer_name = renderer_stats.renderer
                    hardware_active = renderer_stats.hardware_active
                    displayed_fps = renderer_stats.displayed_fps
                    displayed_fps_1s = None
                    # mpv owns presentation timing. Until it exposes a truthful
                    # presented-frame clock, do not reuse software-canvas gaps.
                    frame_gap_p95_ms = None
                    queue_depth = renderer_stats.queue_depth
            except Exception:
                self._fallback_to_software(
                    "renderer_state_failed",
                    expected_manager=manager,
                    expected_generation=renderer_generation,
                    expected_session_id=renderer_session_id,
                )
        try:
            conn.send_event("screenbroadcast", "stats", {
                "session_id": self._session_id,
                "received_fps": self._receive_rate.snapshot(ts),
                "received_fps_1s": self._receive_rate_1s.snapshot(ts),
                "decoded_fps": self._decode_rate.snapshot(ts),
                "displayed_fps": displayed_fps,
                "displayed_fps_1s": displayed_fps_1s,
                "adaptive_sample": bool(adaptive_sample),
                "frame_gap_p95_ms": frame_gap_p95_ms,
                "renderer": renderer_name,
                "hardware_active": hardware_active,
                "primary_ready": self._primary_ready(),
                "queue_depth": queue_depth,
                "last_frame_age_ms": int(max(0.0, time.time() - self._last_frame_at) * 1000)
                    if self._last_frame_at else 0,
                "displayed_seq": displayed_seq,
                "decoded": self._decode_count,
                "decode_errors": self._decode_err_count,
                "decoder": self._last_codec_used or ("turbojpeg" if _get_turbo() is not None else "pil"),
            })
        except Exception as exc:
            self._log.debug("stats send failed: %s", exc)

    def _switch_source(self, target_origin: str) -> None:
        """学生点工具栏切换源按钮时调用 (Tk 线程内)。"""
        alt = self._alternates.get(target_origin)
        if not alt:
            return
        new_data = dict(alt.get("data", {}))
        new_data["__origin__"] = target_origin
        # 把当前 origin 反过来放到 alternates 里, 方便随时切回
        if self._active_origin and self._session_id:
            self._alternates[self._active_origin] = {
                "session_id": self._session_id,
                "data": {
                    "__origin__": self._active_origin,
                    "session_id": self._session_id,
                    "mode": self._mode,
                },
            }
        self._stop({}, remember_session=False)
        self._start(new_data)
        self._log.info("switched broadcast source to origin=%s", target_origin)

    def _request_keyframe(
        self,
        reason: str,
        *,
        force: bool = False,
        expected_generation: Optional[int] = None,
        expected_session_id: Optional[str] = None,
    ) -> None:
        """通过 connector 向服务端 (→教师 WebUI/源设备) 请求关键帧,限频 1s。"""
        with self._renderer_lock:
            if (
                expected_generation is not None
                and expected_generation != self._generation
            ) or (
                expected_session_id is not None
                and expected_session_id != self._session_id
            ):
                return
            now = time.time()
            if not force and now - self._last_kf_req_ts < 1.0:
                return
            self._last_kf_req_ts = now
            conn = self._connector
        if conn is None:
            return
        try:
            conn.send_event("screenbroadcast", "keyframe_request", {"reason": reason})
        except Exception as exc:
            self._log.debug("keyframe request send failed: %s", exc)

    def _apply_tiles(self, width, height, gx, gy, is_full, tiles):
        """tile 合成核心: tiles = [(idx, jpeg_bytes), ...]。返回 mosaic 副本。"""
        from PIL import Image
        if width <= 0 or height <= 0 or gx <= 0 or gy <= 0:
            return None
        tile_w = width // gx
        tile_h = height // gy
        with self._mosaic_lock:
            if (is_full
                    or self._mosaic is None
                    or self._mosaic_size != (width, height)
                    or self._mosaic_grid != (gx, gy)):
                self._mosaic = Image.new("RGB", (width, height), (0, 0, 0))
                self._mosaic_size = (width, height)
                self._mosaic_grid = (gx, gy)
            for idx, jpg in tiles:
                if idx < 0 or not jpg:
                    continue
                try:
                    tile_img = _decode_jpeg_bytes(jpg)
                except Exception:
                    continue
                # 末列/末行 tile 可能尺寸略大（向上取整）
                self._mosaic.paste(tile_img, ((idx % gx) * tile_w,
                                              (idx // gx) * tile_h))
            # 返回副本（避免后续 paste 影响 UI 显示）
            return self._mosaic.copy()

    def _decode_v2(self, frame: dict):
        """v2 JSON 差分帧 → base64 解出 tile bytes 后走 _apply_tiles。"""
        grid = frame.get("grid") or [0, 0]
        tiles = []
        for tile in frame.get("tiles") or []:
            idx = int(tile.get("i", -1))
            b64 = tile.get("b64", "")
            if idx < 0 or not b64:
                continue
            try:
                tiles.append((idx, base64.b64decode(b64)))
            except Exception:
                continue
        return self._apply_tiles(
            int(frame.get("width", 0) or 0), int(frame.get("height", 0) or 0),
            int(grid[0] or 0), int(grid[1] or 0),
            bool(frame.get("full")), tiles)

    # ── 显示窗口 ──

    def _display_loop(self, my_gen: int) -> None:
        if sys.platform != "win32":
            self._log.warning("screenbroadcast display only supported on Windows")
            return

        # 新会话已启动（旧线程苟延残喘到这里），直接退出，不要开第二个 Tk root
        if self._generation != my_gen:
            return
        my_session_id = self._session_id

        try:
            import tkinter as tk
            from PIL import Image, ImageTk
        except ImportError as e:
            self._log.error("display requires Pillow and tkinter: %s", e)
            self._active = False
            return

        # customtkinter 用于工具栏 / 提示标签的现代化外观;import 失败则降级到 tk
        # Set DPI awareness before Tk reads screen dimensions or creates its HWND.
        # CTk toolbar initialization must not change coordinate units afterwards.
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            import customtkinter as ctk  # type: ignore
            _USE_CTK = True
            try:
                ctk.set_appearance_mode("dark")
                ctk.set_default_color_theme("dark-blue")
            except Exception:
                pass
        except ImportError:
            ctk = None  # type: ignore
            _USE_CTK = False

        root = tk.Tk()
        root.withdraw()
        apply_window_icon(root, "broadcast")
        root.title(brand_window_title("屏幕广播"))
        root.configure(bg="black")
        # 把 root 暴露给看门狗（只在本代际有效）
        if self._generation == my_gen:
            self._tk_root = root

        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()

        # 画面缩放 — 只影响 canvas 内画面的尺寸, 不改变窗口大小;
        # scale=1.0 即"适应窗口"(等比贴满 canvas), >1.0 放大后可拖拽平移。
        DEFAULT_SCALE = 1.0
        SCALE_STEP = 0.25
        MIN_SCALE = 1.0
        MAX_SCALE = 5.0
        # 窗口模式首次出现时的尺寸 (相对屏幕); 之后用户拖窗自由调整, 缩放不动它
        WINDOWED_INIT_RATIO = 0.7

        state = {
            "is_fullscreen": True,
            # 窗口模式默认置顶:否则学生去操作别的软件时投屏窗会被盖住看不到。
            # 学生可用工具栏「📌 取消置顶」关掉。
            "topmost": True,
            "photo": None,             # 防止 GC
            "scale": DEFAULT_SCALE,
            "offset_x": 0,             # 画面相对 canvas 中心的平移 (像素)
            "offset_y": 0,
            "drag_anchor": None,       # (mx, my, ox0, oy0) 拖拽起点
            "geom_set": False,         # 窗口模式初始几何是否已设过
            "windowed_geometry": None,
            "windowed_state": "normal",
            "latest_pil": None,        # 截图用
            "displayed_seq": -1,
            "resize_after_id": None,   # <Configure> debounce
            "first_frame_shown": False,
            "sharpened": False,
            "no_frame_recovery": _NoFrameRecovery(),
        }

        # ── 学生工具栏 ──
        # 配色:深蓝灰底 + 浅色文字,与积分/互动窗口风格一致
        TB_BG = "#1f2233"
        TB_BTN_BG = "#3a3d56"
        TB_BTN_HOVER = "#50547a"
        TB_BTN_ACTIVE, TB_BTN_ACTIVE_HOVER = get_system_accent()  # 置顶/激活态高亮跟随系统强调色
        TB_FG = "#e0e0e0"
        TB_INFO_FG = "#a0a8d6"
        _info_text = "同学屏幕投屏" if self._source_type == "student" else "教师屏幕广播"
        # 窗口标题栏文案（等待中/已暂停）复用同一份来源判断,避免各处散落 if 分支
        _source_noun = "同学" if self._source_type == "student" else "教师"

        if _USE_CTK:
            toolbar = ctk.CTkFrame(root, fg_color=TB_BG, corner_radius=0, height=44)
            toolbar.pack_propagate(False)

            def _make_btn(parent, text, command):
                btn = ctk.CTkButton(
                    parent, text=text, command=command,
                    fg_color=TB_BTN_BG, hover_color=TB_BTN_HOVER, text_color=TB_FG,
                    corner_radius=8, font=ctk.CTkFont(family="Microsoft YaHei UI", size=12),
                    width=88, height=30,
                )
                btn.pack(side=tk.LEFT, padx=4, pady=7)
                return btn

            info_label = ctk.CTkLabel(
                toolbar, text=_info_text,
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=12, weight="bold"),
                text_color=TB_INFO_FG,
            )
            info_label.pack(side=tk.LEFT, padx=(12, 16))

            btn_topmost = _make_btn(toolbar, "📌 置顶", lambda: toggle_topmost())
            btn_screenshot = _make_btn(toolbar, "📷 截图", lambda: do_screenshot())
            btn_zoom_in = _make_btn(toolbar, "🔍+ 放大", lambda: do_zoom(SCALE_STEP))
            btn_zoom_out = _make_btn(toolbar, "🔍- 缩小", lambda: do_zoom(-SCALE_STEP))
            btn_fit = _make_btn(toolbar, "↺ 适应", lambda: do_fit())

            status_label = ctk.CTkLabel(
                toolbar, text="",
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=11),
                text_color="#66cc66",
            )
            status_label.pack(side=tk.RIGHT, padx=12)
        else:
            toolbar = tk.Frame(root, bg=TB_BG, height=36, padx=4, pady=2)

            BTN_STYLE = dict(
                font=("Microsoft YaHei", 9),
                bg=TB_BTN_BG, fg=TB_FG,
                activebackground=TB_BTN_HOVER, activeforeground="#ffffff",
                relief=tk.FLAT, bd=0, padx=8, pady=2, cursor="hand2",
            )

            def _make_btn(parent, text, command):
                btn = tk.Button(parent, text=text, command=command, **BTN_STYLE)
                btn.pack(side=tk.LEFT, padx=3)
                return btn

            info_label = tk.Label(
                toolbar, text=_info_text,
                font=("Microsoft YaHei", 9, "bold"), fg=TB_INFO_FG, bg=TB_BG,
            )
            info_label.pack(side=tk.LEFT, padx=(4, 12))

            btn_topmost = _make_btn(toolbar, "📌 置顶", lambda: toggle_topmost())
            btn_screenshot = _make_btn(toolbar, "📷 截图", lambda: do_screenshot())
            btn_zoom_in = _make_btn(toolbar, "🔍+ 放大", lambda: do_zoom(SCALE_STEP))
            btn_zoom_out = _make_btn(toolbar, "🔍- 缩小", lambda: do_zoom(-SCALE_STEP))
            btn_fit = _make_btn(toolbar, "↺ 适应", lambda: do_fit())

            status_label = tk.Label(
                toolbar, text="",
                font=("Microsoft YaHei", 9), fg="#66cc66", bg=TB_BG,
            )
            status_label.pack(side=tk.RIGHT, padx=8)

        # ── 图像区域 ──
        # 用 tk.Canvas 显示画面: 支持画面层缩放 + 鼠标拖拽平移, 而不改变窗口尺寸。
        # (废弃了原来 tk.Label 渲染 + hint/weak 浮层的方案 — 浮层挡画面,
        #  全部状态改放窗口标题栏: "屏幕广播 — 网络较弱 …" / "— 教师已暂停" 等)
        img_frame = tk.Frame(root, bg="black")
        img_frame.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(img_frame, bg="black", highlightthickness=0, bd=0,
                           cursor="hand2")
        canvas.pack(fill=tk.BOTH, expand=True)
        image_item_id = canvas.create_image(0, 0, anchor=tk.CENTER, image=None)
        loading_indicator = _Win10LoadingIndicator(canvas, root)
        loading_indicator.show()
        try:
            root.update_idletasks()
            self._start_renderer_prepare(
                parent_hwnd=int(canvas.winfo_id()),
                width=max(1, int(canvas.winfo_width())),
                height=max(1, int(canvas.winfo_height())),
                generation=my_gen,
            )
        except Exception:
            self._log.warning("renderer surface preparation failed", exc_info=True)
            self._emit_renderer_state(
                "fallback",
                "renderer_surface_unavailable",
                expected_generation=my_gen,
                expected_session_id=self._session_id,
            )

        # ── 学生本地操作 ──

        def _set_btn_active(btn, active: bool):
            """统一切换按钮"激活/默认"样式 (tk 用 bg / CTk 用 fg_color)。"""
            try:
                if _USE_CTK:
                    btn.configure(
                        fg_color=TB_BTN_ACTIVE if active else TB_BTN_BG,
                        hover_color=TB_BTN_ACTIVE_HOVER if active else TB_BTN_HOVER,
                    )
                else:
                    btn.configure(bg=TB_BTN_HOVER if active else TB_BTN_BG)
            except Exception:
                pass

        def _set_status_text(text: str, color: str = "#66cc66"):
            try:
                if _USE_CTK:
                    status_label.configure(text=text, text_color=color)
                else:
                    status_label.configure(text=text, fg=color)
            except Exception:
                pass

        def toggle_topmost():
            state["topmost"] = not state["topmost"]
            root.attributes("-topmost", state["topmost"])
            btn_topmost.configure(text="📌 取消置顶" if state["topmost"] else "📌 置顶")
            _set_btn_active(btn_topmost, state["topmost"])
            _update_status()

        def do_screenshot():
            pil_img = state.get("latest_pil")
            with self._renderer_lock:
                screenshot_manager = (
                    self._renderer_manager if self._hardware_active else None
                )
                screenshot_generation = self._generation
                screenshot_session_id = self._session_id
            if pil_img is None and screenshot_manager is None:
                return
            try:
                profile = get_user_profile_dir()
                desktop = profile / "Desktop"
                if not desktop.exists():
                    desktop = profile
                filename = f"屏幕广播截图_{time.strftime('%Y%m%d_%H%M%S')}.png"
                save_path = desktop / filename
                saved = False
                if screenshot_manager is not None:
                    try:
                        saved = bool(screenshot_manager.screenshot(str(save_path)))
                    except Exception:
                        saved = False
                    if not saved:
                        self._fallback_to_software(
                            "renderer_screenshot_failed",
                            expected_manager=screenshot_manager,
                            expected_generation=screenshot_generation,
                            expected_session_id=screenshot_session_id,
                        )
                if not saved:
                    if pil_img is None:
                        return
                    pil_img.save(str(save_path), "PNG")
                _set_status_text(f"已保存: {filename}", "#66ccff")
                root.after(3000, _update_status)
            except Exception as exc:
                self._log.warning("screenshot failed: %s", exc)
                _set_status_text("截图保存失败", "#ff6666")
                root.after(3000, _update_status)

        def do_zoom(delta):
            new_scale = max(MIN_SCALE, min(MAX_SCALE, state["scale"] + delta))
            if abs(new_scale - state["scale"]) < 1e-6:
                return
            state["scale"] = new_scale
            _update_status()
            _redraw_current()

        def do_fit():
            state["scale"] = DEFAULT_SCALE
            state["offset_x"] = 0
            state["offset_y"] = 0
            _update_status()
            _redraw_current()

        def _apply_window_geometry():
            """Restore windowed bounds, or center the first window at its default size."""
            if state["is_fullscreen"]:
                return
            if state.get("windowed_geometry"):
                root.geometry(state["windowed_geometry"])
                return
            w = int(screen_w * WINDOWED_INIT_RATIO)
            h = int(screen_h * WINDOWED_INIT_RATIO)
            x = (screen_w - w) // 2
            y = (screen_h - h) // 2
            root.geometry(f"{w}x{h}+{x}+{y}")
            state["geom_set"] = True

        def _update_status():
            if state["is_fullscreen"]:
                return
            pct = int(state["scale"] * 100)
            top_txt = "置顶" if state["topmost"] else ""
            parts = [f"{pct}%"]
            if top_txt:
                parts.append(top_txt)
            _set_status_text(" | ".join(parts), "#66cc66")

        # ── 教师远程模式切换 ──

        def _set_cursor_hidden(hidden: bool):
            """全屏 + 锁定时隐藏指针；窗口模式恢复正常指针。"""
            try:
                cur = "none" if hidden else ""
                root.configure(cursor=cur)
                img_frame.configure(cursor=cur)
                canvas.configure(cursor=("none" if hidden else "hand2"))
            except Exception:
                pass

        def _sync_native_renderer_size():
            with self._renderer_lock:
                mgr = self._renderer_manager
            if mgr is None:
                return
            resize_fn = getattr(getattr(mgr, "_renderer", None), "resize", None)
            if callable(resize_fn):
                try:
                    cw = int(canvas.winfo_width())
                    ch = int(canvas.winfo_height())
                    if cw > 1 and ch > 1:
                        resize_fn(cw, ch)
                except Exception:
                    pass

        def apply_fullscreen():
            if not state["is_fullscreen"]:
                root.update_idletasks()
                previous_state = root.state()
                state["windowed_state"] = "zoomed" if previous_state == "zoomed" else "normal"
                # Save restored bounds rather than the maximized client area.
                if previous_state != "normal":
                    root.state("normal")
                    root.update_idletasks()
                state["windowed_geometry"] = root.geometry()
            state["is_fullscreen"] = True
            self._apply_secure_lockdown()
            self._apply_fullscreen_shell_guard()
            toolbar.pack_forget()
            root.state("normal")
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.geometry(f"{screen_w}x{screen_h}+0+0")
            # Commit pending Tk bounds before native SWP_FRAMECHANGED refreshes
            # the window style; otherwise Windows can reuse the old position.
            root.update_idletasks()
            try:
                self._enable_fullscreen_receiver(root.winfo_id())
                root.deiconify()
                root.geometry(f"{screen_w}x{screen_h}+0+0")
                root.update_idletasks()
                root.lift()
            except Exception:
                self._restore_windowed_receiver()
                self._release_fullscreen_shell_guard()
                self._release_secure_lockdown()
                raise
            # 全屏 = 学生不可操作：锁键鼠 + 隐藏指针（仅当教师启用 lock_input）。
            if self._lock_input:
                self._apply_input_lock()
                _set_cursor_hidden(True)
            else:
                _set_cursor_hidden(False)
            _sync_native_renderer_size()

        def apply_windowed():
            restore_geometry = state["is_fullscreen"] or not state.get("geom_set")
            state["is_fullscreen"] = False
            # Restore typing before potentially slow registry/shell cleanup.
            self._release_input_lock()
            self._release_secure_lockdown()
            self._release_fullscreen_shell_guard()
            # 切回窗口模式：学生可操作工具栏 → 解除锁定、恢复指针。
            _set_cursor_hidden(False)
            if restore_geometry:
                root.state("normal")
            root.overrideredirect(False)
            try:
                self._restore_windowed_receiver()
            except Exception:
                self._log.debug("restore receiver activation style failed", exc_info=True)
            root.attributes("-topmost", state["topmost"])
            root.title(brand_window_title("屏幕广播"))
            toolbar.pack(side=tk.TOP, fill=tk.X, before=img_frame)
            if restore_geometry:
                _apply_window_geometry()
                root.update_idletasks()
            root.deiconify()
            if restore_geometry and state.get("windowed_state") == "zoomed":
                root.state("zoomed")
            # 置顶按钮文案/高亮跟随当前置顶态(默认置顶,故初次进窗口即为"取消置顶")。
            try:
                btn_topmost.configure(text="📌 取消置顶" if state["topmost"] else "📌 置顶")
                _set_btn_active(btn_topmost, state["topmost"])
            except Exception:
                pass
            # 把窗口抬到最前:进入窗口模式(开播/教师切窗口)时主动置顶,避免它出现在
            # 其它窗口下面。置顶态下 lift 让它稳居顶层;不抢键盘焦点(不打断学生操作)。
            try:
                root.lift()
                root.attributes("-topmost", state["topmost"])
            except Exception:
                pass
            _update_status()
            _sync_native_renderer_size()

        root.protocol("WM_DELETE_WINDOW", lambda: None)

        try:
            if self._mode == "windowed":
                apply_windowed()
            else:
                apply_fullscreen()
        except Exception:
            self._release_secure_lockdown()
            self._release_fullscreen_shell_guard()
            self._restore_windowed_receiver()
            try:
                root.destroy()
            except Exception:
                pass
            self._log.exception("initial broadcast display setup failed")
            return

        # ── 控制指令消费 ──

        def process_controls():
            with self._ctrl_lock:
                cmds = list(self._ctrl_queue)
                self._ctrl_queue.clear()

            mode_changed = False
            recovery = state["no_frame_recovery"]
            for value in _mode_transitions_from_controls(cmds, recovery):
                try:
                    if value == "fullscreen":
                        apply_fullscreen()
                    else:
                        apply_windowed()
                    mode_changed = True
                except Exception as exc:
                    self._log.debug("control error: %s", exc)

            if cmds and recovery.defer_mode_transition():
                self._log.info(
                    "display controls deferred during no-frame fallback: desired_mode=%s "
                    "effective_mode=%s fallback_active=%s",
                    self._mode, "fullscreen" if state["is_fullscreen"] else "windowed",
                    recovery.active,
                )

            if mode_changed:
                # 全屏/窗口切换后 root geometry / toolbar pack 都变了,但教师那边
                # 屏幕静止时不会送新帧。<Configure> 在某些 Windows 场景下(尤其
                # overrideredirect 切换)不一定传播到 canvas,所以这里直接显式重画。
                # 50ms 让 Tk 处理完 pending geometry update 再读 winfo_width。
                root.after(50, _redraw_current)
                root.after(150, _redraw_current)  # 二次兜底,防一次没settle

        # ── 帧显示主循环（仅 swap，不解码） ──

        def _render_pil(pil_img, sharp=False):
            """把 pil_img 按用户缩放/平移贴到 canvas; 不改变窗口大小。

            高放大率性能关键优化 — 只 resize "可见区域":
              一句话: PIL 不要把整张 1920×1080 上采样到 5000×2810 (≈14M 像素,
              LANCZOS 单帧 ~100ms, 拖拽必卡), 而是先从源图 crop 出"将要显示在
              canvas 上的那一块"(≤源图大小), 再 resize 到 canvas 尺寸 (≤cw×ch).
              输出像素数恒定 (canvas 大小), 与放大倍率无关。

            渲染逻辑:
              1. fit_w/fit_h: 当前 canvas 下"适应窗口"等比尺寸
              2. new_w/new_h = fit * scale: 把图想象成被放大到的逻辑尺寸
                 (全屏强制 scale=1.0, offset=0)
              3. 由 (new_w/new_h, offset) 反推出在源图坐标系里要 crop 的矩形
              4. crop + resize 到可见 (vis_w × vis_h) ≤ (cw × ch)
              5. 重采样: 拖拽中用 BILINEAR (足够流畅); 静止时大缩比/放大用 LANCZOS
              6. PhotoImage 尺寸不变时 paste 复用, 避免长时间投屏的 GDI handle 泄漏
            """
            if pil_img is None:
                return False
            cw = canvas.winfo_width()
            ch = canvas.winfo_height()
            if cw <= 1 or ch <= 1:
                return False

            img_ratio = pil_img.width / pil_img.height
            disp_ratio = cw / ch
            if img_ratio > disp_ratio:
                fit_w = cw
                fit_h = max(1, int(cw / img_ratio))
            else:
                fit_h = ch
                fit_w = max(1, int(ch * img_ratio))

            if state["is_fullscreen"]:
                scale = 1.0
                ox = 0
                oy = 0
            else:
                scale = state["scale"]
                ox = state["offset_x"]
                oy = state["offset_y"]
            new_w = max(1, int(fit_w * scale))
            new_h = max(1, int(fit_h * scale))

            # 限制偏移: 画面比 canvas 大时只允许在画面边界内拖动; 小则归零(居中)
            max_ox = max(0, (new_w - cw) // 2)
            max_oy = max(0, (new_h - ch) // 2)
            ox = max(-max_ox, min(max_ox, ox))
            oy = max(-max_oy, min(max_oy, oy))
            if not state["is_fullscreen"]:
                state["offset_x"] = ox
                state["offset_y"] = oy

            # 可见区域 (在 rendered 坐标系) + 在 canvas 上的贴图位置
            if new_w > cw:
                vis_w = cw
                render_left = (new_w - cw) // 2 - ox
                display_x = cw // 2
            else:
                vis_w = new_w
                render_left = 0
                display_x = cw // 2 + ox
            if new_h > ch:
                vis_h = ch
                render_top = (new_h - ch) // 2 - oy
                display_y = ch // 2
            else:
                vis_h = new_h
                render_top = 0
                display_y = ch // 2 + oy
            if vis_w <= 0 or vis_h <= 0:
                return False

            # 源图 → render 缩放比 (按宽算; aspect ratio 已对齐故宽高同比)
            src_to_render = pil_img.width / new_w
            src_left = max(0, int(render_left * src_to_render))
            src_top = max(0, int(render_top * src_to_render))
            src_right = min(pil_img.width,
                            int((render_left + vis_w) * src_to_render + 0.999))
            src_bottom = min(pil_img.height,
                             int((render_top + vis_h) * src_to_render + 0.999))
            if src_right <= src_left or src_bottom <= src_top:
                return False

            px_scale = (src_right - src_left) / max(1, vis_w)
            resample = _choose_resample(
                state.get("drag_anchor") is not None, sharp, px_scale)

            try:
                # Avoid redundant full-frame copy when viewport covers the entire image
                if (src_left == 0 and src_top == 0
                        and src_right == pil_img.width and src_bottom == pil_img.height):
                    cropped = pil_img
                else:
                    cropped = pil_img.crop((src_left, src_top, src_right, src_bottom))
                # Avoid redundant full-frame resample when already 1:1 native pixel size
                if cropped.size == (vis_w, vis_h):
                    resized = cropped
                else:
                    resized = cropped.resize((vis_w, vis_h), resample)
                existing = state.get("photo")
                # PhotoImage 复用: 尺寸不变 paste; 否则重建 + 重新挂 image item
                if (existing is not None
                        and existing.width() == vis_w
                        and existing.height() == vis_h):
                    existing.paste(resized)
                else:
                    photo = ImageTk.PhotoImage(resized, master=root)
                    state["photo"] = photo
                    canvas.itemconfigure(image_item_id, image=photo)
                canvas.coords(image_item_id, display_x, display_y)
                return True
            except Exception as exc:
                self._log.warning("frame display error: %s", exc)
                return False

        def _redraw_current():
            """用当前缓存帧重画 — 模式切换 / 缩放 / 窗口大小变化时走这里 (同步)."""
            state["resize_after_id"] = None
            pil = state.get("latest_pil")
            if pil is not None:
                _render_pil(pil, sharp=True)

        def _schedule_redraw():
            """拖拽时用: 把重绘合并到 Tk idle, 多个连续 motion 事件只渲染一次。

            鼠标 motion 事件可达 ~100Hz, 直接每个事件都 _render_pil 会跑满 CPU 一核。
            after_idle 把多次 schedule 合并成一次执行 (用 redraw_pending 去重),
            实测 60Hz 拖拽时只渲染 ~30-60 次/秒, 既流畅又不抢资源。
            """
            if state.get("redraw_pending"):
                return
            state["redraw_pending"] = True
            try:
                root.after_idle(_perform_scheduled_redraw)
            except Exception:
                state["redraw_pending"] = False

        def _perform_scheduled_redraw():
            state["redraw_pending"] = False
            pil = state.get("latest_pil")
            if pil is not None:
                _render_pil(pil, sharp=True)

        def _on_canvas_configure(_event=None):
            # 用户拖窗 / 教师远程切全屏/窗口 都会改 canvas 尺寸,
            # 但教师那边屏幕静止时不会送新帧 -> seq 不变 -> update_frame 跳过重画。
            # 这里捕获尺寸变化并 debounce 50ms 后用现有帧重画。
            loading_indicator.redraw()
            _sync_native_renderer_size()
            aid = state.get("resize_after_id")
            if aid is not None:
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            state["resize_after_id"] = root.after(50, _redraw_current)

        # ── 鼠标拖拽平移 + 滚轮缩放 + 双击适应 ──

        def _on_drag_start(event):
            if state["is_fullscreen"]:
                return
            state["drag_anchor"] = (event.x, event.y,
                                    state["offset_x"], state["offset_y"])
            canvas.configure(cursor="fleur")

        def _on_drag_motion(event):
            anchor = state.get("drag_anchor")
            if anchor is None:
                return
            mx0, my0, ox0, oy0 = anchor
            state["offset_x"] = ox0 + (event.x - mx0)
            state["offset_y"] = oy0 + (event.y - my0)
            _schedule_redraw()

        def _on_drag_end(_event):
            if state.get("drag_anchor") is None:
                return
            state["drag_anchor"] = None
            canvas.configure(cursor="hand2")
            # 抬手后再渲染一次 — drag_anchor 已清, 这次会走 LANCZOS 锐化
            _redraw_current()

        def _on_mouse_wheel(event):
            # Windows: event.delta = ±120 per notch
            do_zoom(SCALE_STEP if event.delta > 0 else -SCALE_STEP)

        canvas.bind("<Configure>", _on_canvas_configure)
        canvas.bind("<ButtonPress-1>", _on_drag_start)
        canvas.bind("<B1-Motion>", _on_drag_motion)
        canvas.bind("<ButtonRelease-1>", _on_drag_end)
        canvas.bind("<MouseWheel>", _on_mouse_wheel)
        canvas.bind("<Double-Button-1>", lambda _e: do_fit())

        # 上一次标题文本; 仅在变化时 root.title(), 避免 60fps 强制刷新窗口管理器
        state["last_title"] = ""

        def _update_window_title():
            """把"等待中 / 已暂停 / 网络较弱"等状态写到窗口标题, 不再压在画面上。

            全屏模式 overrideredirect=True 没有标题栏 -> 设了也看不到, 这是接受
            的代价 — 全屏时画面铺满, 无作业窗口需要避让, 也不需要状态横幅。
            """
            now = time.time()
            since = now - (self._last_frame_at or now)
            if self._paused:
                suffix = f"  —  ⏸ {_source_noun}已暂停"
            elif not state.get("first_frame_shown"):
                suffix = f"  —  正在等待{_info_text}…"
            elif since > 1.5:
                suffix = f"  —  ⚠ 网络较弱  ({int(since)}s 未收到新帧)"
            else:
                suffix = ""
            # 标题优先显示来源名:"xxx的屏幕广播";无来源名时回退通用文案。
            base_title = (
                f"{self._source_label}的屏幕广播"
                if self._source_label else _info_text
            )
            new_title = base_title + suffix
            if new_title != state.get("last_title"):
                try:
                    root.title(brand_window_title(new_title))
                except Exception:
                    pass
                state["last_title"] = new_title

        def _maybe_send_thumbnail():
            now = time.time()
            if now - self._last_thumb_sent < 5.0:
                return
            pil = state.get("latest_pil")
            if pil is None:
                return
            try:
                small = pil.resize((64, 36), Image.BILINEAR)
                buf = BytesIO()
                try:
                    small.save(buf, "WEBP", quality=55)
                    fmt = "webp"
                except Exception:
                    small.save(buf, "JPEG", quality=60)
                    fmt = "jpeg"
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                conn = self._connector
                if conn is not None:
                    conn.send_event("screenbroadcast", "thumbnail", {
                        "format": fmt,
                        "data": b64,
                        "session_id": self._session_id,
                    })
                    self._last_thumb_sent = now
            except Exception as exc:
                self._log.debug("thumbnail send failed: %s", exc)

        _stats_tick = {"last": time.time(), "report_count": 0}

        def _maybe_send_stats():
            now = time.time()
            if not _stats_report_due(_stats_tick["last"], now):
                return
            _stats_tick["last"] = now
            _stats_tick["report_count"] += 1
            adaptive_every = max(
                1,
                round(
                    _ADAPTIVE_STATS_INTERVAL_SECONDS
                    / _STATS_REPORT_INTERVAL_SECONDS
                ),
            )
            self._emit_stats(
                displayed_seq=state.get("displayed_seq", -1),
                adaptive_sample=(_stats_tick["report_count"] % adaptive_every == 0),
            )

        def update_frame():
            # 看门狗存活信号：每次 tick 刷新时间戳
            self._ui_tick_ts = time.time()
            # 新会话已启动（代际不匹配），本窗口让路
            if self._stop_event.is_set() or self._generation != my_gen:
                try:
                    root.destroy()
                except Exception:
                    pass
                # 标记本代际窗口已自销毁, 看门狗见此跳过兜底, 不再误报
                # "force destroy after 3.9s" + "main thread is not in main loop"
                self._tk_destroyed_gen = my_gen
                return

            process_controls()

            # 取 ready buffer（解码 worker 已写好）
            with self._ready_lock:
                pil_img = self._ready_pil
                seq = self._ready_seq
                self._ready_pil = None  # 消费

            if pil_img is not None and seq != state["displayed_seq"]:
                state["latest_pil"] = pil_img
                state["displayed_seq"] = seq
                state["sharpened"] = False
                if _render_pil(pil_img):
                    if not self._mark_software_canvas_displayed(
                        generation=my_gen,
                        session_id=my_session_id,
                        root=root,
                    ):
                        try:
                            root.destroy()
                        except Exception:
                            pass
                        self._tk_destroyed_gen = my_gen
                        return
                    self._last_frame_at = time.time()
                    self._record_displayed_frame()
                    loading_indicator.hide()
                    if not state.get("first_frame_shown"):
                        state["first_frame_shown"] = True
                        self._log.info("first frame displayed: %dx%d",
                                       pil_img.width, pil_img.height)
                    recovery = state["no_frame_recovery"]
                    was_recovering = recovery.active
                    restore_mode = _restore_no_frame_fallback_after_render(
                        recovery, self._mode, apply_fullscreen, apply_windowed,
                        self._release_input_lock,
                    )
                    if restore_mode is not None:
                        self._log.info(
                            "broadcast dead-man recovered on frame seq=%s; restoring mode=%s "
                            "fallback_active=%s",
                            seq, restore_mode, was_recovering,
                        )
            elif (state.get("latest_pil") is not None
                    and not state.get("sharpened")
                    and self._last_frame_at
                    and (time.time() - self._last_frame_at) > 0.4):
                # 画面静止 >0.4s: 用 LANCZOS 补一帧锐化(只补一次)
                if _render_pil(state["latest_pil"], sharp=True):
                    state["sharpened"] = True
            elif self._hardware_active:
                with self._renderer_lock:
                    mgr = self._renderer_manager
                    hw_renderer_name = self._renderer_name
                    hw_accepted_at = self._last_hardware_accepted_at
                vo_ready = bool(
                    mgr is not None
                    and getattr(getattr(mgr, "_renderer", None), "vo_ready", False)
                )
                if vo_ready:
                    loading_indicator.hide()
                    if hw_accepted_at and hw_accepted_at > self._last_frame_at:
                        self._last_frame_at = hw_accepted_at
                    elif not self._last_frame_at:
                        self._last_frame_at = time.time()
                    if not state.get("first_frame_shown"):
                        state["first_frame_shown"] = True
                        self._log.info(
                            "first frame displayed (%s): session=%s",
                            hw_renderer_name, my_session_id,
                        )
                    recovery = state["no_frame_recovery"]
                    if recovery.active:
                        was_recovering = recovery.active
                        restore_mode = _restore_no_frame_fallback_after_render(
                            recovery, self._mode, apply_fullscreen, apply_windowed,
                            self._release_input_lock,
                        )
                        if restore_mode is not None:
                            self._log.info(
                                "broadcast dead-man recovered on native frame; restoring mode=%s "
                                "fallback_active=%s",
                                restore_mode, was_recovering,
                            )

            # ── 死信兜底：锁定中却长时间收不到新帧（且非教师暂停）说明广播很可能
            # 已悄悄断了（教师端崩溃 / 本机离线期间 stop 丢失、重连后无人再下发 stop）。
            # 绝不能把学生键鼠永久锁死 —— 解锁并降回窗口模式，把控制权还给学生。
            # 服务端每 5s 请求源端重新生成关键帧，静止画面也会刷新。
            # 仍保留 60s 容错窗口覆盖短暂拥塞；只认实际渲染帧，不把请求/旧帧缓存当心跳。
            LOCK_DEADMAN_SECONDS = 60.0
            recovery = state["no_frame_recovery"]
            if (self._input_locked and not self._paused
                    and state.get("first_frame_shown")
                    and self._deadman_expired(
                        now=time.time(), threshold=LOCK_DEADMAN_SECONDS,
                    )):
                if _start_no_frame_fallback(
                        recovery, loading_indicator, apply_windowed, self._release_input_lock,
                ):
                    self._log.warning(
                        "broadcast dead-man: no frame for >%.0fs while locked; "
                        "releasing input lock and dropping to windowed",
                        LOCK_DEADMAN_SECONDS,
                    )

            _update_window_title()
            _maybe_send_thumbnail()
            _maybe_send_stats()

            # Native/hardware renderer owns video presentation; throttle Tk tick to 4 Hz
            # watchdog/stats cadence instead of spinning at 62.5 Hz.
            next_delay_ms = 250 if (self._hardware_active and pil_img is None) else 16
            root.after(next_delay_ms, update_frame)

        root.after(100, update_frame)

        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            loading_indicator.destroy()
            # mainloop 退出 = root 已销毁; 标记给看门狗看, 防 destroy 后兜底误报
            self._tk_destroyed_gen = my_gen
            # 只有本代际才清状态；新会话已接管时不要动它的 _tk_root / _active /
            # 输入锁（新会话已自行重新加锁，这里清会误解锁）。
            if self._generation == my_gen:
                self._release_input_lock()
                self._release_secure_lockdown()
                self._release_fullscreen_shell_guard()
                self._restore_windowed_receiver()
                self._tk_root = None
                self._active = False
