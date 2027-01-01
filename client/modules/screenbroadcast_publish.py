"""学生屏幕共享 — 源发布端(WebRTC publisher)。

收到服务端 screenbroadcast_publish/publish 命令后: 用 aiortc 建 PeerConnection,
addTrack 屏幕轨(复用 remotedesktop_webrtc.ScreenCaptureTrack) + 麦克风轨
(client.audio_capture.MicrophoneTrack), 通过已认证的 WS 事件 (send_event)
发送 SDP offer, 等待服务端通过 webrtc_answer 命令下发 answer 后建连。
notify_source=True 时显示"你正在投屏给全班"非模态角标(不锁定本机)。
"""
from __future__ import annotations

from ..ui_theme import get_system_accent as _brand_colors
from ..branding import brand_window_title

import asyncio
import logging
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from .base import BaseClientModule
from .screenbroadcast_stats import SlidingRate
from ..toast import show_toast

_log = logging.getLogger("client.screenbroadcast_publish")


_DEFAULT_FPS = 12
_DEFAULT_MAX_WIDTH = 1280
_DEFAULT_MAX_HEIGHT = 720
_DEFAULT_HW_ENCODE = "auto"

_V3_HEARTBEAT_SEC = 1.0   # 画面静止时的保活帧间隔(学生端 >1.5s 无帧会提示"网络较弱")


@dataclass(frozen=True)
class _PublishOptions:
    ice_servers: list
    max_fps: int
    max_width: int
    max_height: int
    hw_encode: str
    audio_enabled: bool
    exact_skip: bool


@dataclass(frozen=True)
class _CompatWorkItem:
    image: object
    session_id: str
    generation: int
    reset_version: int
    quality: int
    timestamp_ms: int


class _CompatEncodeWorker:
    """One in-flight + one latest pending compatibility frame."""

    def __init__(
        self,
        owner: "ScreenBroadcastPublishClientModule",
        encoder_factory: Callable[..., object],
    ):
        self._owner = owner
        self._encoder_factory = encoder_factory
        self._condition = threading.Condition()
        self._pending: Optional[_CompatWorkItem] = None
        self._stopped = False
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="sbpublish-compat",
        )
        self._thread.start()

    def submit(self, item: _CompatWorkItem) -> None:
        with self._condition:
            if self._stopped:
                return
            self._pending = item
            self._condition.notify()

    def stop(self, timeout: float = 0.5) -> bool:
        with self._condition:
            self._stopped = True
            self._pending = None
            self._condition.notify()
        self._thread.join(timeout=max(0.0, float(timeout)))
        return not self._thread.is_alive()

    def can_accept(self) -> bool:
        with self._condition:
            return not self._stopped and self._thread.is_alive()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:
            _log.warning("compat worker stopped after callback failure: %s", exc)
        finally:
            self._owner._v3_compat_worker_exited(self)

    def _run_inner(self) -> None:
        encoder = None
        profile_quality = None
        applied_reset_version = -1
        while True:
            with self._condition:
                while self._pending is None and not self._stopped:
                    self._condition.wait()
                if self._stopped:
                    return
                item = self._pending
                self._pending = None
            if item is None:
                continue
            try:
                if encoder is None or profile_quality != item.quality:
                    encoder = self._encoder_factory(quality=item.quality)
                    profile_quality = item.quality
                    applied_reset_version = -1
                force_key = item.reset_version != applied_reset_version
                if force_key:
                    reset = getattr(encoder, "reset", None)
                    if reset is not None:
                        reset()
                frame = encoder.encode(item.image, force_key=force_key)
                applied_reset_version = item.reset_version
            except Exception as exc:
                _log.warning("compat tile encode failed: %s", exc)
                encoder = None
                profile_quality = None
                applied_reset_version = -1
                continue
            if frame is None:
                continue
            owner = self._owner
            with self._condition:
                stopped = self._stopped
            if stopped:
                continue
            header = dict(frame.header)
            header.update({
                "type": "broadcast_frame",
                "codec": "mjpeg_tiles",
                "stream_id": "compat",
                "session_id": item.session_id,
                "ts": item.timestamp_ms,
            })
            with owner._v3_params_lock:
                current_demand = dict(owner._v3_stream_demand)
                current = bool(
                    owner._active
                    and owner._v3_generation == item.generation
                    and owner._session_id == item.session_id
                    and owner._v3_compat_reset_version == item.reset_version
                    and current_demand.get("compat_required", False)
                    and int(current_demand.get("compat_quality", 60)) == item.quality
                )
            # Connector submission is normally a bounded fire-and-forget event-loop
            # enqueue, but it is still an external callback. Never hold the demand
            # lock across it: a slow/faulty connector must not block primary capture,
            # stop, or a newer demand generation. The captured header always retains
            # the item's session_id; the server independently rejects stale sessions.
            if current:
                owner._v3_mark_source_rate("compat_encode", item.session_id, item.generation)
                if owner._connector.send_binary_frame(header, frame.payload):
                    owner._v3_mark_source_rate("compat_send", item.session_id, item.generation)


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except Exception:
        n = int(default)
    return max(lo, min(hi, n))


def _bool_opt(data: dict, key: str, default: bool) -> bool:
    if key not in data:
        return default
    v = data.get(key)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(v)


def _source_stream_mode(value) -> str:
    return "compat_only" if str(value or "").strip() == "compat_only" else "primary_preferred"


def _build_publish_options(data: dict) -> _PublishOptions:
    data = data or {}
    fps_value = data.get("fps", data.get("max_fps", _DEFAULT_FPS))
    hw = str(data.get("hw_encode", _DEFAULT_HW_ENCODE) or "").strip().lower()
    if hw not in ("auto", "off", "h264_nvenc", "h264_qsv", "h264_amf"):
        hw = _DEFAULT_HW_ENCODE
    return _PublishOptions(
        ice_servers=list(data.get("ice_servers") or []),
        max_fps=_clamp_int(fps_value, _DEFAULT_FPS, 1, 60),
        max_width=_clamp_int(data.get("max_width", _DEFAULT_MAX_WIDTH), _DEFAULT_MAX_WIDTH, 320, 1920),
        max_height=_clamp_int(data.get("max_height", _DEFAULT_MAX_HEIGHT), _DEFAULT_MAX_HEIGHT, 180, 1080),
        hw_encode=hw,
        audio_enabled=_bool_opt(data, "audio_enabled", False),
        exact_skip=_bool_opt(data, "exact_skip", True),
    )


def _make_screen_video_track(
    options: _PublishOptions,
    *,
    track_factory=None,
    hw_installer=None,
):
    if options.hw_encode not in ("", "off"):
        try:
            if hw_installer is None:
                from ._hw_h264 import install_hw_h264
                hw_installer = install_hw_h264
            hw_installer(options.hw_encode)
        except Exception as exc:
            _log.warning("student-present hw h264 install failed, using software: %s", exc)

    if track_factory is None:
        from .remotedesktop_webrtc import screen_capture_track_cls
        track_factory = screen_capture_track_cls()

    return track_factory(
        max_fps=options.max_fps,
        max_width=options.max_width,
        max_height=options.max_height,
        monitor_index=None,
        exact_skip=options.exact_skip,
    )


def _make_ice_server(spec):
    from aiortc import RTCIceServer  # type: ignore
    if isinstance(spec, dict):
        allowed = {k: spec.get(k) for k in ("urls", "username", "credential") if k in spec}
        return RTCIceServer(**allowed)
    return RTCIceServer(urls=spec)


class ScreenBroadcastPublishClientModule(BaseClientModule):
    module_name = "screenbroadcast_publish"

    def __init__(self):
        self._active = False
        self._session_id = ""
        self._loop_thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._pc = None
        self._tracks: list = []
        self._dot_thread: Optional[threading.Thread] = None
        self._cfg = None  # injected by main_new via set_config
        self._connector = None  # injected by main_new via set_connector

        # v3 二进制发布路径状态
        self._v3_force_key: Optional[threading.Event] = None
        self._v3_generation = 0
        self._v3_params_lock = threading.Lock()
        self._v3_params: dict = {}
        self._v3_stream_demand: dict = {
            "compat_required": False,
            "compat_fps": _DEFAULT_FPS,
            "compat_quality": 60,
        }
        self._v3_compat_reset_version = 0
        self._v3_compat_worker_lock = threading.Lock()
        self._v3_compat_worker: Optional[_CompatEncodeWorker] = None
        self._v3_test_deps: Optional[dict] = None  # 测试注入 acquire/encoder_factory
        self._v3_stats_lock = threading.Lock()
        self._v3_stats: dict = {}
        self._v3_stats_last_report = 0.0

    def set_config(self, cfg) -> None:
        self._cfg = cfg

    def set_connector(self, connector) -> None:
        """由 main_new.py 注入, 用于通过 WS 发送 WebRTC 信令事件。"""
        self._connector = connector

    def _v3_get_or_create_compat_worker(
        self, encoder_factory: Callable[..., object],
    ) -> Optional[_CompatEncodeWorker]:
        """Return the sole live compat worker, or None while an old one drains."""
        with self._v3_compat_worker_lock:
            worker = self._v3_compat_worker
            if worker is not None:
                if worker.can_accept():
                    return worker
                if worker.is_alive():
                    return None
                self._v3_compat_worker = None
            worker = _CompatEncodeWorker(self, encoder_factory)
            self._v3_compat_worker = worker
            return worker

    def _v3_compat_worker_exited(self, worker: _CompatEncodeWorker) -> None:
        with self._v3_compat_worker_lock:
            if self._v3_compat_worker is worker:
                self._v3_compat_worker = None

    def _v3_reset_source_stats(
        self, session_id: str, generation: int, source_stream_mode: str,
    ) -> None:
        with self._v3_stats_lock:
            self._v3_stats = {
                "session_id": session_id,
                "generation": generation,
                "source_stream_mode": source_stream_mode,
                "capture": (SlidingRate(), SlidingRate(window_seconds=1.0)),
                "primary_encode": (SlidingRate(), SlidingRate(window_seconds=1.0)),
                "primary_send": (SlidingRate(), SlidingRate(window_seconds=1.0)),
                "compat_encode": (SlidingRate(), SlidingRate(window_seconds=1.0)),
                "compat_send": (SlidingRate(), SlidingRate(window_seconds=1.0)),
            }
            self._v3_stats_last_report = 0.0

    def _v3_mark_source_rate(
        self, name: str, session_id: str, generation: int, *, now=None,
    ) -> bool:
        with self._v3_stats_lock:
            state = self._v3_stats
            if (
                state.get("session_id") != session_id
                or state.get("generation") != generation
                or not self._active
                or self._session_id != session_id
                or self._v3_generation != generation
            ):
                return False
            rates = state.get(name)
            if not rates:
                return False
            rates[0].mark(now=now)
            rates[1].mark(now=now)
            return True

    def _v3_source_stats_payload(
        self, session_id: str, generation: int, *, now=None,
    ) -> Optional[dict]:
        with self._v3_stats_lock:
            state = self._v3_stats
            if (
                state.get("session_id") != session_id
                or state.get("generation") != generation
                or not self._active
                or self._session_id != session_id
                or self._v3_generation != generation
            ):
                return None
            mode = state["source_stream_mode"]
            stream_id = "compat" if mode == "compat_only" else "primary"
            encode = state[f"{stream_id}_encode"]
            send = state[f"{stream_id}_send"]
            capture = state["capture"]
            return {
                "session_id": session_id,
                "source_stream_mode": mode,
                "stream_id": stream_id,
                "capture_fps": capture[0].snapshot(now=now),
                "capture_fps_1s": capture[1].snapshot(now=now),
                "encode_fps": encode[0].snapshot(now=now),
                "encode_fps_1s": encode[1].snapshot(now=now),
                "send_fps": send[0].snapshot(now=now),
                "send_fps_1s": send[1].snapshot(now=now),
            }

    def _v3_maybe_report_source_stats(
        self, session_id: str, generation: int, *, now: float,
    ) -> None:
        with self._v3_stats_lock:
            if now - self._v3_stats_last_report < 1.0:
                return
            self._v3_stats_last_report = now
        payload = self._v3_source_stats_payload(session_id, generation, now=now)
        connector = self._connector
        if payload is None or connector is None or not hasattr(connector, "send_event"):
            return
        try:
            connector.send_event("screenbroadcast_publish", "source_stats", payload)
        except Exception as exc:
            _log.debug("source stats report failed: %s", exc)

    # ── BaseClientModule ──────────────────────────────────────────────────────

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "publish":
            return self._publish(data)
        if action == "publish_v3":
            return self._publish_v3(data)
        if action == "request_keyframe":
            ev = self._v3_force_key
            if ev is not None:
                ev.set()
            with self._v3_params_lock:
                self._v3_compat_reset_version += 1
            return {"ok": True}
        if action == "set_params":
            return self._v3_set_params(data or {})
        if action == "set_stream_demand":
            return self._v3_set_stream_demand(data or {})
        if action == "stop":
            return self._stop(data or {})
        if action == "webrtc_answer":
            return self._handle_answer(data)
        return {"ok": False, "error": f"unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": False, "error": "sync not supported"}

    def get_status(self) -> dict:
        return {
            "active": self._active,
            "role": "publisher",
            "session_id": self._session_id,
        }

    def get_config(self) -> dict:
        return {}

    def stop(self):
        if self._active:
            self._stop()

    # ── Publish / Stop ────────────────────────────────────────────────────────

    def _publish(self, data: dict) -> dict:
        new_session = str(data.get("session_id", "") or "")
        # Idempotency: same session already active → no-op
        if self._active and self._session_id == new_session:
            return {"ok": True, "already_active": True}

        # Different session still running → tear it down first
        if self._active:
            self._stop()

        try:
            import aiortc  # noqa: F401 — lazy import; absent on machines without it
        except Exception as exc:
            return {"ok": False, "error": f"aiortc not installed: {exc}"}

        self._active = True
        self._session_id = new_session
        notify = bool(data.get("notify_source", True))
        options = _build_publish_options(data)

        self._spawn_publish(options)

        if notify:
            try:
                show_toast(
                    "你的屏幕正在共享",
                    "老师正在共享你的屏幕",
                    accent=_brand_colors()[0],
                    icon="broadcast",
                    duration_sec=5.0,
                )
            except Exception as exc:
                _log.debug("show_toast failed (best-effort): %s", exc)
            try:
                self._show_dot()
            except Exception as exc:
                _log.debug("_show_dot failed (best-effort): %s", exc)

        _log.info("student-present publish started: session=%s", self._session_id)
        return {"ok": True}

    def _spawn_publish(self, options: _PublishOptions) -> None:
        """Spawn the async WebRTC loop thread. Extracted so tests can stub it out."""
        self._loop_thread = threading.Thread(
            target=self._run_loop,
            args=(options,),
            daemon=True,
            name="sbpublish-loop",
        )
        self._loop_thread.start()

    # ── v3 二进制发布 (采集 → PyAV H.264 → send_binary_frame) ────────────────

    def _publish_v3(self, data: dict) -> dict:
        new_session = str(data.get("session_id", "") or "")
        source_stream_mode = _source_stream_mode(data.get("source_stream_mode"))
        if self._active and self._session_id == new_session:
            demand = data.get("stream_demand")
            if isinstance(demand, dict):
                self._v3_set_stream_demand({"session_id": new_session, **demand})
            return {"ok": True, "already_active": True, "mode": "v3"}

        # Finding 2: check viability BEFORE tearing down a currently-working
        # broadcast — a transient encoder_available()/connector failure must
        # not leave the user with no broadcast at all.
        if source_stream_mode == "primary_preferred":
            native_ok = False
            if self._v3_test_deps is None:
                try:
                    from .screenbroadcast_capture_native import native_capture_available
                    native_ok = bool(native_capture_available(self._cfg))
                except Exception:
                    native_ok = False
            if not native_ok:
                try:
                    from ._h264_stream_encoder import encoder_available
                    if not encoder_available():
                        return {"ok": False, "error": "publisher_unavailable: PyAV missing"}
                except Exception as exc:
                    return {"ok": False, "error": f"publisher_unavailable: {exc}"}
        if self._connector is None:
            return {"ok": False, "error": "publisher_unavailable: no connector"}

        if self._active:
            self._stop()

        self._v3_generation += 1
        generation = self._v3_generation
        self._active = True
        self._session_id = new_session
        self._v3_force_key = threading.Event()
        self._v3_force_key.set()          # 首帧必须关键帧
        with self._v3_params_lock:
            self._v3_params = {
                "source_stream_mode": source_stream_mode,
                "fps": _clamp_int(data.get("fps", _DEFAULT_FPS), _DEFAULT_FPS, 1, 60),
                "max_width": _clamp_int(data.get("max_width", _DEFAULT_MAX_WIDTH),
                                        _DEFAULT_MAX_WIDTH, 320, 1920),
                "max_height": _clamp_int(data.get("max_height", _DEFAULT_MAX_HEIGHT),
                                         _DEFAULT_MAX_HEIGHT, 180, 1080),
                "bitrate_kbps": _clamp_int(data.get("bitrate_kbps", 2000), 2000, 300, 20000),
            }
            demand = data.get("stream_demand") or {}
            self._v3_stream_demand = {
                "compat_required": bool(
                    source_stream_mode == "compat_only"
                    or demand.get("compat_required", False)
                ),
                "compat_fps": _clamp_int(
                    demand.get("compat_fps", self._v3_params["fps"]),
                    self._v3_params["fps"], 1, 60,
                ),
                "compat_quality": _clamp_int(
                    demand.get("compat_quality", data.get("quality", 60)),
                    60, 20, 90,
                ),
            }
            self._v3_compat_reset_version += 1
        self._v3_reset_source_stats(new_session, generation, source_stream_mode)
        self._loop_thread = threading.Thread(
            target=self._v3_loop,
            args=(new_session, generation),
            daemon=True,
            name="sbpublish-v3",
        )
        self._loop_thread.start()

        if bool(data.get("notify_source", True)):
            try:
                show_toast("你的屏幕正在共享", "老师正在共享你的屏幕",
                           accent=_brand_colors()[0], icon="broadcast", duration_sec=5.0)
            except Exception as exc:
                _log.debug("show_toast failed (best-effort): %s", exc)
            try:
                self._show_dot()
            except Exception as exc:
                _log.debug("_show_dot failed (best-effort): %s", exc)

        _log.info("student-present v3 publish started: session=%s", new_session)
        return {"ok": True, "mode": "v3", "source_stream_mode": source_stream_mode}

    def _v3_set_params(self, data: dict) -> dict:
        with self._v3_params_lock:
            if not self._v3_params:
                return {"ok": False, "error": "no active v3 publish"}
            if "fps" in data:
                self._v3_params["fps"] = _clamp_int(
                    data["fps"], self._v3_params["fps"], 1, 60)
            if "bitrate_kbps" in data:
                self._v3_params["bitrate_kbps"] = _clamp_int(
                    data["bitrate_kbps"], self._v3_params["bitrate_kbps"], 300, 20000)
        _log.info("v3 publish set_params: %s", data)
        return {"ok": True}

    def _v3_set_stream_demand(self, data: dict) -> dict:
        session_id = str(data.get("session_id", "") or "")
        if not self._active or not self._v3_params:
            return {"ok": False, "error": "no active v3 publish"}
        if session_id != self._session_id:
            return {"ok": False, "error": "stale session"}
        with self._v3_params_lock:
            previous = dict(self._v3_stream_demand)
            updated = {
                "compat_required": bool(data.get("compat_required", False)),
                "compat_fps": _clamp_int(
                    data.get("compat_fps", self._v3_params.get("fps", _DEFAULT_FPS)),
                    self._v3_params.get("fps", _DEFAULT_FPS), 1, 60,
                ),
                "compat_quality": _clamp_int(
                    data.get("compat_quality", 60), 60, 20, 90,
                ),
            }
            self._v3_stream_demand = updated
            profile_changed = (
                previous.get("compat_required") != updated["compat_required"]
                or previous.get("compat_fps") != updated["compat_fps"]
                or previous.get("compat_quality") != updated["compat_quality"]
            )
            if profile_changed or bool(data.get("force_keyframe", False)):
                self._v3_compat_reset_version += 1
        if bool(data.get("force_keyframe", False)) and self._v3_force_key is not None:
            self._v3_force_key.set()
        return {"ok": True, **updated}

    def _v3_frame_header(
        self, *, session_id: str, key: bool, width: int, height: int,
        timestamp_ms: int,
    ) -> dict:
        return {
            "type": "broadcast_frame",
            "codec": "h264",
            "stream_id": "primary",
            "session_id": session_id,
            "key": bool(key),
            "w": int(width),
            "h": int(height),
            "ts": int(timestamp_ms),
        }

    def _v3_compat_frame_header(
        self, *, session_id: str, width: int, height: int,
        payload_len: int, timestamp_ms: int,
    ) -> dict:
        return {
            "type": "broadcast_frame",
            "codec": "mjpeg_tiles",
            "stream_id": "compat",
            "session_id": session_id,
            "grid": [1, 1],
            "tiles": [{"i": 0, "len": int(payload_len)}],
            "full": True,
            "key": True,
            "w": int(width),
            "h": int(height),
            "ts": int(timestamp_ms),
        }

    def _v3_run_native_capture(
        self, session_id: str, generation: int, deps: dict,
    ) -> str:
        """Run C++20 DXGI/GDI + Media Foundation H.264 / WIC JPEG native capture path.

        Returns:
          - ``"stopped"``: session ended cleanly.
          - ``"switch_to_python"``: legacy non-dual factory requested compat handoff;
            hand off to the Python dual-stream loop.
          - ``"fallback"``: native capture failed to start or died unexpectedly;
            fall back seamlessly to the Python capture+PyAV loop.
        """
        import time as _time

        with self._v3_params_lock:
            params = dict(self._v3_params)
            stream_demand = dict(self._v3_stream_demand)

        factory = deps.get("native_capture_factory")
        if factory is None:
            if deps:
                return "fallback"
            try:
                from .screenbroadcast_capture_native import (
                    NativeCaptureClient,
                    native_capture_available,
                )
            except Exception:
                return "fallback"
            if not native_capture_available(self._cfg):
                return "fallback"

            dual_capable = bool(getattr(NativeCaptureClient, "supports_dual_stream", False))

            def factory(**kwargs):
                return NativeCaptureClient(**kwargs)
        else:
            dual_capable = bool(getattr(factory, "supports_dual_stream", False))

        if not dual_capable and (
            params.get("source_stream_mode") == "compat_only"
            or stream_demand.get("compat_required", False)
        ):
            return "switch_to_python"

        primary_enabled = params.get("source_stream_mode") != "compat_only"
        compat_enabled = bool(
            not primary_enabled or stream_demand.get("compat_required", False)
        )
        compat_fps = int(stream_demand.get("compat_fps", params["fps"]))
        compat_quality = int(stream_demand.get("compat_quality", 60))

        def _on_h264(pkt) -> None:
            if (
                not self._active
                or self._v3_generation != generation
                or self._session_id != session_id
            ):
                return
            if dual_capable:
                with self._v3_params_lock:
                    if self._v3_params.get("source_stream_mode") == "compat_only":
                        return
            now = _time.monotonic()
            self._v3_mark_source_rate("capture", session_id, generation, now=now)
            self._v3_mark_source_rate("primary_encode", session_id, generation, now=now)
            ts_ms = int(_time.time() * 1000)
            sent = bool(self._connector.send_binary_frame(
                self._v3_frame_header(
                    session_id=session_id,
                    key=bool(pkt.is_keyframe),
                    width=int(pkt.width),
                    height=int(pkt.height),
                    timestamp_ms=ts_ms,
                ),
                pkt.annexb,
            ))
            if sent:
                self._v3_mark_source_rate("primary_send", session_id, generation, now=now)

        def _on_jpeg(pkt) -> None:
            if (
                not self._active
                or self._v3_generation != generation
                or self._session_id != session_id
            ):
                return
            with self._v3_params_lock:
                cur_params = dict(self._v3_params)
                cur_demand = dict(self._v3_stream_demand)
                compat_only = cur_params.get("source_stream_mode") == "compat_only"
                compat_active = bool(
                    compat_only or cur_demand.get("compat_required", False)
                )
            if not compat_active:
                return
            now = _time.monotonic()
            if compat_only:
                self._v3_mark_source_rate("capture", session_id, generation, now=now)
            self._v3_mark_source_rate("compat_encode", session_id, generation, now=now)
            ts_ms = int(_time.time() * 1000)
            sent = bool(self._connector.send_binary_frame(
                self._v3_compat_frame_header(
                    session_id=session_id,
                    width=int(pkt.width),
                    height=int(pkt.height),
                    payload_len=len(pkt.jpeg),
                    timestamp_ms=ts_ms,
                ),
                pkt.jpeg,
            ))
            if sent:
                self._v3_mark_source_rate("compat_send", session_id, generation, now=now)

        client = None
        try:
            factory_kwargs = {
                "monitor_index": 0,
                "max_width": params["max_width"],
                "max_height": params["max_height"],
                "fps": params["fps"],
                "bitrate_kbps": params["bitrate_kbps"],
                "fmt": "h264",
                "with_cursor": True,
                "on_h264": _on_h264,
            }
            if dual_capable:
                factory_kwargs.update({
                    "on_jpeg": _on_jpeg,
                    "primary_enabled": primary_enabled,
                    "compat_enabled": compat_enabled,
                    "compat_fps": compat_fps,
                    "compat_quality": compat_quality,
                })
            client = factory(**factory_kwargs)
            if not client.start():
                _log.warning(
                    "native capture start failed (falling back to Python): session=%s err=%s",
                    session_id, getattr(client, "error", ""),
                )
                return "fallback"

            _log.info(
                "v3 native capture active: session=%s stats=%s",
                session_id, client.stats() if hasattr(client, "stats") else {},
            )
            last_cfg = (
                params["max_width"],
                params["max_height"],
                params["fps"],
                params["bitrate_kbps"],
            )
            last_dual_cfg = (
                primary_enabled,
                compat_enabled,
                compat_fps,
                compat_quality,
            )
            if self._v3_force_key is not None and self._v3_force_key.is_set():
                self._v3_force_key.clear()

            while (
                self._active
                and self._v3_generation == generation
                and self._session_id == session_id
            ):
                if not client.alive:
                    _log.warning(
                        "native capture exited unexpectedly (falling back to Python): session=%s err=%s",
                        session_id, getattr(client, "error", ""),
                    )
                    return "fallback"

                with self._v3_params_lock:
                    cur_params = dict(self._v3_params)
                    cur_demand = dict(self._v3_stream_demand)

                if not dual_capable and (
                    cur_params.get("source_stream_mode") == "compat_only"
                    or cur_demand.get("compat_required", False)
                ):
                    _log.info(
                        "v3 native capture handing off to Python dual-stream loop (compat_required): session=%s",
                        session_id,
                    )
                    if self._v3_force_key is not None:
                        self._v3_force_key.set()
                    return "switch_to_python"

                cur_cfg = (
                    cur_params["max_width"],
                    cur_params["max_height"],
                    cur_params["fps"],
                    cur_params["bitrate_kbps"],
                )
                reconfig_kwargs = {}
                if cur_cfg != last_cfg:
                    reconfig_kwargs.update({
                        "max_width": cur_cfg[0],
                        "max_height": cur_cfg[1],
                        "fps": cur_cfg[2],
                        "bitrate_kbps": cur_cfg[3],
                    })
                    last_cfg = cur_cfg
                if dual_capable:
                    cur_primary_enabled = cur_params.get("source_stream_mode") != "compat_only"
                    cur_compat_enabled = bool(
                        not cur_primary_enabled or cur_demand.get("compat_required", False)
                    )
                    cur_compat_fps = int(cur_demand.get("compat_fps", cur_params["fps"]))
                    cur_compat_quality = int(cur_demand.get("compat_quality", 60))
                    cur_dual_cfg = (
                        cur_primary_enabled,
                        cur_compat_enabled,
                        cur_compat_fps,
                        cur_compat_quality,
                    )
                    if cur_dual_cfg != last_dual_cfg:
                        reconfig_kwargs.update({
                            "primary_enabled": cur_primary_enabled,
                            "compat_enabled": cur_compat_enabled,
                            "compat_fps": cur_compat_fps,
                            "compat_quality": cur_compat_quality,
                        })
                        last_dual_cfg = cur_dual_cfg
                if reconfig_kwargs:
                    client.reconfigure(**reconfig_kwargs)

                if self._v3_force_key is not None and self._v3_force_key.is_set():
                    self._v3_force_key.clear()
                    client.request_keyframe()

                self._v3_maybe_report_source_stats(
                    session_id, generation, now=_time.monotonic(),
                )
                _time.sleep(0.05)

            return "stopped"
        except Exception as exc:
            _log.warning("native capture runtime error (falling back to Python): %s", exc)
            return "fallback"
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _v3_loop(self, session_id: str, generation: int) -> None:
        import time as _time
        deps = self._v3_test_deps or {}

        # Native C++20 DXGI/GDI + Media Foundation H.264 fast path (zero PIL/PyAV overhead).
        # Runs whenever primary-only H.264 is active and native capture is available;
        # seamlessly hands off to the Python loop if compat_required turns on or on error.
        if (
            self._active
            and self._v3_generation == generation
            and self._session_id == session_id
        ):
            outcome = self._v3_run_native_capture(session_id, generation, deps)
            if outcome == "stopped":
                _log.info("v3 publish loop exited (native capture): session=%s", session_id)
                return

        try:
            from PIL import Image
        except Exception:
            _log.error("v3 publish: PIL unavailable")
            self._active = False
            return

        # Finding 1: src/enc are resolved *inside* the main try so that ANY
        # failure in setup (dep resolution, acquire(), encoder_factory()) —
        # not just failures inside the while loop — lands in the single
        # except/finally below. This guarantees the invariant: when
        # _v3_loop returns for any reason, self._active is False and the
        # capture source (if acquired) is released. Initialize to None so
        # the finally never NameErrors if acquire() itself raises.
        src = None
        enc = None
        compat_worker = None
        try:
            if "acquire" in deps:
                acquire = deps["acquire"]
            else:
                from ._capture_broker import acquire
            if "compat_encoder_factory" in deps:
                compat_encoder_factory = deps["compat_encoder_factory"]
            else:
                from .mjpeg_tile_encoder import MjpegTileEncoder

                def compat_encoder_factory(**kwargs):
                    return MjpegTileEncoder(**kwargs)

            with self._v3_params_lock:
                params = dict(self._v3_params)
            compat_only = params.get("source_stream_mode") == "compat_only"
            encoder_factory = None
            if not compat_only:
                if "encoder_factory" in deps:
                    encoder_factory = deps["encoder_factory"]
                else:
                    from ._h264_stream_encoder import H264StreamEncoder

                    def encoder_factory(w, h, fps, br):
                        return H264StreamEncoder(w, h, fps, br)
            src = acquire(monitor_index=None, target_fps=params["fps"])
            source_fps = params["fps"]
            enc_key = (0, 0, 0, 0)
            last_raw = None
            last_capture_raw = None
            last_frame_seq = -1
            last_capture_seq = -1
            last_sent = 0.0
            next_deadline = _time.monotonic()
            compat_next_deadline = _time.monotonic()
            observed_compat_reset_version = -1

            while (
                self._active
                and self._v3_generation == generation
                and self._session_id == session_id
            ):
                with self._v3_params_lock:
                    params = dict(self._v3_params)
                    stream_demand = dict(self._v3_stream_demand)
                    compat_reset_version = self._v3_compat_reset_version
                if params["fps"] != source_fps:
                    src.reconfigure_fps(params["fps"])
                    source_fps = params["fps"]
                    next_deadline = _time.monotonic()
                if next_deadline < _time.monotonic():
                    next_deadline = _time.monotonic()
                next_deadline += 1.0 / max(1, params["fps"])
                # Static-screen detection: prefer CaptureSource's content-based monotonic
                # frame_seq (which only advances when sampled desktop pixels actually change),
                # falling back to raw no-cursor object identity for test fakes.
                get_with_seq = getattr(src, "latest_frame_with_seq", None)
                if callable(get_with_seq):
                    raw, frame_seq = get_with_seq(with_cursor=False)
                elif hasattr(src, "frame_seq"):
                    frame_seq = getattr(src, "frame_seq")
                    raw = src.latest_frame(with_cursor=False)
                else:
                    frame_seq = None
                    raw = src.latest_frame(with_cursor=False)
                if raw is None:
                    _time.sleep(max(0.0, next_deadline - _time.monotonic()))
                    continue
                if frame_seq is not None:
                    capture_changed = frame_seq != last_capture_seq
                    frame_changed = frame_seq != last_frame_seq
                else:
                    capture_changed = raw is not last_capture_raw
                    frame_changed = raw is not last_raw
                if capture_changed:
                    self._v3_mark_source_rate(
                        "capture", session_id, generation, now=_time.monotonic(),
                    )
                    last_capture_raw = raw
                    if frame_seq is not None:
                        last_capture_seq = frame_seq
                force_key = self._v3_force_key.is_set()
                now = _time.monotonic()
                self._v3_maybe_report_source_stats(
                    session_id, generation, now=now,
                )
                primary_due = bool(not compat_only and (
                    frame_changed
                    or force_key
                    or (now - last_sent) >= _V3_HEARTBEAT_SEC
                ))
                if compat_reset_version != observed_compat_reset_version:
                    compat_next_deadline = now
                    observed_compat_reset_version = compat_reset_version
                compat_required = bool(
                    compat_only or stream_demand.get("compat_required", False)
                )
                compat_due = bool(compat_required and now >= compat_next_deadline)
                if compat_due:
                    compat_next_deadline = now + 1.0 / max(
                        1, int(stream_demand.get("compat_fps", params["fps"]))
                    )
                elif not compat_required:
                    compat_next_deadline = now
                if not primary_due and not compat_due:
                    # 静止画面(按内容变更序号 / 无光标原始帧比对): 跳过重复编码, 1s 心跳。
                    _time.sleep(max(0.0, next_deadline - _time.monotonic()))
                    continue
                if primary_due:
                    last_raw = raw
                    if frame_seq is not None:
                        last_frame_seq = frame_seq
                img = src.latest_frame(with_cursor=True) or raw
                ratio = min(params["max_width"] / img.width,
                            params["max_height"] / img.height, 1.0)
                w = max(2, int(img.width * ratio) & ~1)
                h = max(2, int(img.height * ratio) & ~1)
                frame_img = img if (w, h) == img.size else img.resize((w, h), Image.BILINEAR)
                timestamp_ms = int(_time.time() * 1000)
                if compat_due:
                    if compat_worker is None or not compat_worker.can_accept():
                        compat_worker = self._v3_get_or_create_compat_worker(
                            compat_encoder_factory,
                        )
                    if compat_worker is not None:
                        compat_worker.submit(_CompatWorkItem(
                            image=frame_img,
                            session_id=session_id,
                            generation=generation,
                            reset_version=compat_reset_version,
                            quality=int(stream_demand.get("compat_quality", 60)),
                            timestamp_ms=timestamp_ms,
                        ))
                if not primary_due:
                    _time.sleep(max(0.0, next_deadline - _time.monotonic()))
                    continue
                if enc is None or enc_key != (w, h, params["fps"], params["bitrate_kbps"]):
                    if enc is not None:
                        enc.close()
                        enc = None  # Finding 3: clear before rebuild — a factory
                        # exception must not leave a stale closed object for
                        # the finally below to double-close.
                    enc = encoder_factory(w, h, params["fps"], params["bitrate_kbps"])
                    enc_key = (w, h, params["fps"], params["bitrate_kbps"])
                    force_key = True
                if force_key:
                    self._v3_force_key.clear()
                try:
                    packets = enc.encode_pil(frame_img, force_key=force_key)
                except Exception as exc:
                    _log.warning("v3 encode failed, rebuilding encoder: %s", exc)
                    try:
                        enc.close()
                    except Exception:
                        pass
                    enc = None
                    _time.sleep(max(0.0, next_deadline - _time.monotonic()))
                    continue
                if packets:
                    self._v3_mark_source_rate(
                        "primary_encode", session_id, generation, now=now,
                    )
                sent_primary = False
                for payload, is_key in packets:
                    if (
                        not self._active
                        or self._v3_generation != generation
                        or self._session_id != session_id
                    ):
                        break
                    sent_primary = bool(self._connector.send_binary_frame(self._v3_frame_header(
                        session_id=session_id,
                        key=bool(is_key),
                        width=w,
                        height=h,
                        timestamp_ms=timestamp_ms,
                    ), payload)) or sent_primary
                if sent_primary:
                    self._v3_mark_source_rate(
                        "primary_send", session_id, generation, now=now,
                    )
                last_sent = now
                _time.sleep(max(0.0, next_deadline - _time.monotonic()))
        except Exception as exc:
            _log.exception("v3 publish loop error: %s", exc)
            if self._v3_generation == generation and self._session_id == session_id:
                self._active = False
        finally:
            if src is not None:
                try:
                    src.release()
                except Exception as exc:
                    _log.debug("capture release error: %s", exc)
            if enc is not None:
                try:
                    enc.close()
                except Exception:
                    pass
            if compat_worker is not None:
                if not compat_worker.stop():
                    _log.warning(
                        "compat worker still draining after stop: session=%s",
                        session_id,
                    )
            _log.info("v3 publish loop exited: session=%s", session_id)

    def _stop(self, data: Optional[dict] = None) -> dict:
        requested_session_id = str((data or {}).get("session_id", "") or "")
        if (
            requested_session_id
            and self._session_id
            and requested_session_id != self._session_id
        ):
            return {"ok": True, "stale_session": True}
        self._v3_generation += 1
        self._active = False
        with self._v3_params_lock:
            self._v3_params = {}
            self._v3_stream_demand = {
                "compat_required": False,
                "compat_fps": _DEFAULT_FPS,
                "compat_quality": 60,
            }
            self._v3_compat_reset_version += 1
        with self._v3_stats_lock:
            self._v3_stats = {}
            self._v3_stats_last_report = 0.0
        # Allow the async loop to detect _active=False and exit naturally
        if self._loop_thread and self._loop_thread.is_alive():
            self._loop_thread.join(timeout=3.0)
        # Force stop if the thread is still alive
        if self._loop_thread and self._loop_thread.is_alive():
            loop = self._loop
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except Exception as exc:
                    _log.debug("loop stop signal error: %s", exc)
            self._loop_thread.join(timeout=2.0)
        self._loop_thread = None
        # Minor 1: always clear _pc after join so callers never see a stale handle.
        # Minor 3: _loop is cleared solely by _run_loop's finally block (the join above
        # guarantees that finally has already run in the normal path); removing the
        # duplicate write here eliminates the double-write race.
        self._pc = None
        self._hide_dot()
        _log.info("student-present publish stopped")
        return {"ok": True}

    def _handle_answer(self, data: dict) -> dict:
        """Apply the server's WebRTC answer (called from the WS dispatch thread).

        Captures pc/loop once at the check site (TOCTOU fix): _stop() running
        concurrently cannot null them out between the None-check and the
        run_coroutine_threadsafe call.
        """
        pc, loop = self._pc, self._loop
        if pc is None or loop is None:
            return {"ok": False, "error": "no active publish session"}
        # Minor 2: reject only when BOTH sides have a session_id and they differ;
        # a missing session_id from older servers is accepted (no-break compat).
        incoming_sid = data.get("session_id")
        if incoming_sid and incoming_sid != self._session_id:
            return {"ok": False, "error": "session mismatch"}
        sdp = data.get("sdp", "")
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._apply_answer(sdp, pc), loop
            )
            future.result(timeout=5)
        except Exception as exc:
            _log.error("apply webrtc answer failed: %s", exc)
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    # ── Async WebRTC loop ─────────────────────────────────────────────────────

    def _run_loop(self, options: _PublishOptions) -> None:
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(
                self._publish_async(options)
            )
        except Exception as exc:
            _log.exception("publish loop error: %s", exc)
        finally:
            try:
                if self._loop and not self._loop.is_closed():
                    self._loop.close()
            except Exception as exc:
                _log.debug("loop close error: %s", exc)
            self._loop = None

    async def _publish_async(self, options: _PublishOptions) -> None:
        from aiortc import (  # type: ignore
            RTCConfiguration,
            RTCPeerConnection,
        )

        if options.ice_servers:
            pc = RTCPeerConnection(
                RTCConfiguration(
                    iceServers=[_make_ice_server(s) for s in options.ice_servers]
                )
            )
        else:
            pc = RTCPeerConnection()
        self._pc = pc

        try:
            # Screen video track (ScreenCaptureTrack.monitor_index=None → primary)
            video = _make_screen_video_track(options)
            self._tracks.append(video)
            pc.addTrack(video)

            # Microphone audio track (optional — graceful degradation)
            if options.audio_enabled:
                try:
                    from ..audio_capture import microphone_track_cls
                    mic = microphone_track_cls()()
                    if mic.available:
                        self._tracks.append(mic)
                        pc.addTrack(mic)
                    else:
                        mic.stop()
                        _log.info("mic unavailable, publishing video only")
                except Exception as exc:
                    _log.info("mic init failed, publishing video only: %s", exc)

            offer = await pc.createOffer()
            await pc.setLocalDescription(offer)

            # Wait for ICE to gather host candidates
            await asyncio.sleep(2)

            if self._connector is None:
                _log.error(
                    "no connector available; cannot send publish offer for session=%s",
                    self._session_id,
                )
                self._active = False
                return

            # Signal the offer over the authenticated WS (fire-and-forget)
            self._connector.send_event(
                "screenbroadcast_webrtc",
                "publish_offer",
                {
                    "session_id": self._session_id,
                    "sdp": pc.localDescription.sdp,
                    "type": pc.localDescription.type,
                },
            )
            _log.info("publish offer sent via WS: session=%s", self._session_id)

            # Keep the loop alive; the answer arrives via handle_command("webrtc_answer")
            # on a different thread and is applied via run_coroutine_threadsafe → _apply_answer.
            while self._active:
                await asyncio.sleep(0.5)

        finally:
            for t in self._tracks:
                try:
                    t.stop()
                except Exception as exc:
                    _log.debug("track stop error: %s", exc)
            self._tracks.clear()
            try:
                await pc.close()
            except Exception as exc:
                _log.debug("pc close error: %s", exc)
            self._pc = None
            self._active = False

    async def _apply_answer(self, sdp: str, pc) -> None:
        """Apply the remote answer; receives pc explicitly to avoid TOCTOU on self._pc."""
        from aiortc import RTCSessionDescription  # type: ignore
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type="answer")
        )
        _log.info(
            "WebRTC remote description (answer) applied: session=%s",
            self._session_id,
        )

    # ── Notification dot (non-modal, non-blocking, top-right) ─────────────────

    def _show_dot(self) -> None:
        if self._dot_thread and self._dot_thread.is_alive():
            return
        self._dot_thread = threading.Thread(
            target=self._dot_loop,
            daemon=True,
            name="sbpublish-dot",
        )
        self._dot_thread.start()

    def _dot_loop(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:
            _log.debug("tkinter unavailable for dot: %s", exc)
            return
        try:
            from ..ui_utils import apply_window_icon
        except Exception as exc:
            _log.debug("ui_utils unavailable for dot: %s", exc)
            apply_window_icon = lambda *a, **kw: None  # noqa: E731

        root = tk.Tk()
        root.withdraw()  # hide immediately — prevent flash of empty "tk" window
        root.title(brand_window_title('屏幕共享指示器（后台窗口）'))
        apply_window_icon(root, "broadcast")

        win = tk.Toplevel(root)
        win.title(brand_window_title('屏幕共享指示器'))
        apply_window_icon(win, "broadcast")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            # 半透明:指示器只作提示用,压低不透明度以少挡视线。
            win.attributes("-alpha", 0.6)
        except Exception as exc:
            _log.debug("dot alpha error: %s", exc)

        BG = "#2b2d31"
        FG = "#ff6b7a"  # red dot feel
        win.configure(bg=BG)

        tk.Label(
            win,
            text="● 共享中",
            bg=BG,
            fg=FG,
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=8,
            pady=4,
        ).pack()

        win.update_idletasks()
        sw = win.winfo_screenwidth()
        win.geometry(f"+{sw - win.winfo_reqwidth() - 16}+16")

        # 点击穿透:让"共享中"指示器不再拦截鼠标 —— 否则这个置顶小窗会挡住
        # 底下界面导致无法操作。加 WS_EX_TRANSPARENT | WS_EX_LAYERED(鼠标事件
        # 直接落到下方窗口)+ NOACTIVATE(不抢焦点)+ TOOLWINDOW(不进任务栏/Alt-Tab)。
        # 仅 Windows 有效,失败静默(指示器仍显示,只是不穿透)。
        try:
            import ctypes
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
            get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
            set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
            cur = get_long(hwnd, GWL_EXSTYLE)
            set_long(
                hwnd, GWL_EXSTYLE,
                cur | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            )
        except Exception as exc:
            _log.debug("dot click-through failed: %s", exc)

        def _tick():
            if not self._active:
                try:
                    root.destroy()
                except Exception as exc:
                    _log.debug("dot root destroy error: %s", exc)
                return
            root.after(300, _tick)

        root.after(300, _tick)
        try:
            root.mainloop()
        except Exception as exc:
            _log.debug("dot mainloop error: %s", exc)

    def _hide_dot(self) -> None:
        # _dot_loop's _tick watches _active and destroys itself.
        # Just clear the thread reference here.
        self._dot_thread = None
