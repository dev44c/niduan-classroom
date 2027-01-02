"""屏幕监看客户端模块 v2：推送式流+变化检测+Python原生截图。"""
from __future__ import annotations

import base64
import hashlib
import logging
import sys
import threading
import time
from datetime import datetime
from io import BytesIO
from typing import Callable, Dict, List, Optional, Tuple

from .base import BaseClientModule
from ..config import load_config


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _to_int(value: object, default: int) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return int(default)


def _to_float(value: object, default: float) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return float(default)


def _clamp(value, min_v, max_v):
    return max(min_v, min(max_v, value))


class ScreenWatchClientModule(BaseClientModule):
    module_name = "screenwatch"

    def __init__(self):
        cfg = load_config().screenwatch
        self._log = logging.getLogger("client.screenwatch")
        self._enabled = bool(getattr(cfg, "enabled", True))

        # 流参数默认值
        self._default_width = _to_int(getattr(cfg, "default_width", 320), 320)
        self._default_height = _to_int(getattr(cfg, "default_height", 180), 180)
        self._default_quality = _to_int(getattr(cfg, "default_quality", 45), 45)
        self._default_fps = _to_float(getattr(cfg, "default_fps", 1.0), 1.0)

        # 流参数上限
        self._max_width = max(64, _to_int(getattr(cfg, "max_width", 1920), 1920))
        self._max_height = max(64, _to_int(getattr(cfg, "max_height", 1080), 1080))
        self._max_quality = max(20, _to_int(getattr(cfg, "max_quality", 90), 90))
        self._max_fps = max(0.1, _to_float(getattr(cfg, "max_fps", 5.0), 5.0))

        # 高清截图上限
        self._highres_max_width = _to_int(getattr(cfg, "highres_max_width", 1920), 1920)
        self._highres_max_height = _to_int(getattr(cfg, "highres_max_height", 1080), 1080)
        self._highres_max_quality = _to_int(getattr(cfg, "highres_max_quality", 90), 90)

        # 单帧体积上限：二进制路径按原始字节计，旧 base64 回退路径按 base64 长度计
        self._max_frame_bytes = 6_000_000
        self._max_base64_len = 8_000_000

        # 流状态（用锁 + 世代号隔离每次启停，避免并发 start/stop 或旧线程 finally 误清状态）
        self._lock = threading.RLock()
        self._stream_gen: int = 0
        self._streaming = False
        self._stream_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        # 当前流参数
        self._fps: float = self._default_fps
        self._width: int = self._default_width
        self._height: int = self._default_height
        self._quality: int = self._default_quality
        self._monitor_index: int = 0  # 0 = 所有屏幕合并, 1+ = 单个显示器

        # 变化检测
        self._last_frame_hash: Optional[str] = None

        # 事件推送回调
        self._event_reporter: Optional[Callable] = None
        # 二进制帧推送回调（connector_hub.send_binary_frame）；优先于 base64 JSON
        self._frame_sender: Optional[Callable] = None

    def set_event_reporter(self, reporter: Callable) -> None:
        """注入事件推送函数（connector.send_sync）。"""
        self._event_reporter = reporter

    def set_frame_sender(self, sender: Callable) -> None:
        """注入二进制帧推送函数（connector_hub.send_binary_frame）。"""
        self._frame_sender = sender

    # ── handle_command ──

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "stop_stream":
            return self._stop_stream()
        if not self._enabled:
            return {"ok": False, "error": "screenwatch disabled by config"}
        if sys.platform != "win32":
            return {"ok": False, "error": f"unsupported platform: {sys.platform}"}

        payload = data if isinstance(data, dict) else {}

        if action == "start_stream":
            return self._start_stream(payload)
        elif action == "capture_single":
            return self._capture_single(payload)
        elif action == "list_monitors":
            return self._list_monitors()
        elif action == "capture_thumbnail":
            # 旧接口兼容
            return self._capture_single(payload)
        else:
            return {"ok": False, "error": f"unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": False, "error": "sync not supported"}

    def get_status(self) -> dict:
        return {
            "enabled": self._enabled,
            "supported": sys.platform == "win32",
            "streaming": self._streaming,
            "fps": self._fps,
            "width": self._width,
            "height": self._height,
            "quality": self._quality,
            "monitor_index": self._monitor_index,
            "default_width": self._default_width,
            "default_height": self._default_height,
            "default_quality": self._default_quality,
        }

    def get_config(self, tables: List[str] = None) -> dict:
        _ = tables
        return {
            "enabled": self._enabled,
            "default_fps": self._default_fps,
            "max_fps": self._max_fps,
            "default_width": self._default_width,
            "default_height": self._default_height,
            "default_quality": self._default_quality,
            "max_width": self._max_width,
            "max_height": self._max_height,
            "max_quality": self._max_quality,
            "highres_max_width": self._highres_max_width,
            "highres_max_height": self._highres_max_height,
            "highres_max_quality": self._highres_max_quality,
        }

    def stop(self):
        """模块关闭时无条件停止流（含正在重配过渡期的流）。"""
        self._stop_stream()

    # ── 流控制 ──

    def _start_stream(self, data: dict) -> dict:
        if not self._event_reporter and not self._frame_sender:
            return {"ok": False, "error": "no frame transport set"}

        fps = _clamp(_to_float(data.get("fps"), self._default_fps), 0.1, self._max_fps)
        width = _clamp(_to_int(data.get("max_width"), self._default_width), 64, self._max_width)
        height = _clamp(_to_int(data.get("max_height"), self._default_height), 64, self._max_height)
        quality = _clamp(_to_int(data.get("quality"), self._default_quality), 20, self._max_quality)
        monitor_index = max(0, _to_int(data.get("monitor_index"), 0))

        with self._lock:
            self._stream_gen += 1
            gen = self._stream_gen
            old_thread = self._stream_thread
            old_stop_event = self._stop_event
            self._stream_thread = None
            self._streaming = False
            old_stop_event.set()

        if old_thread and old_thread.is_alive() and old_thread is not threading.current_thread():
            old_thread.join(timeout=2.0)

        with self._lock:
            # 等待旧线程期间若已有更新的 start/stop 请求，当前调用让位
            if self._stream_gen != gen:
                return {"ok": True, "message": "stream superseded"}
            self._fps = fps
            self._width = width
            self._height = height
            self._quality = quality
            self._monitor_index = monitor_index
            self._last_frame_hash = None
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._streaming = True
            t = threading.Thread(
                target=self._stream_loop,
                args=(gen, stop_event, width, height, quality, fps, monitor_index),
                daemon=True,
                name="screenwatch-stream",
            )
            self._stream_thread = t
            t.start()

        self._log.info(
            "stream started: %dx%d q=%d fps=%.1f monitor=%d",
            width, height, quality, fps, monitor_index,
        )
        return {"ok": True, "message": "stream started"}

    def _stop_stream(self) -> dict:
        with self._lock:
            was_streaming = self._streaming
            self._stream_gen += 1
            self._streaming = False
            self._stop_event.set()
            old_thread = self._stream_thread
            self._stream_thread = None
            self._last_frame_hash = None

        if old_thread and old_thread.is_alive() and old_thread is not threading.current_thread():
            old_thread.join(timeout=2.0)

        if not was_streaming:
            return {"ok": True, "message": "stream not running"}

        self._log.info("stream stopped")
        return {"ok": True, "message": "stream stopped"}

    def _screenwatch_stream_allowed(self) -> bool:
        try:
            from ..license_guard import is_allowed
            return bool(is_allowed("screenwatch", "start_stream"))
        except Exception as exc:
            self._log.warning("failed to check screenwatch license during stream: %s", exc)
            return False

    def _stop_stream_due_to_license(self) -> None:
        with self._lock:
            if self._streaming:
                self._log.warning("screenwatch stream stopped because license no longer allows it")
            self._stream_gen += 1
            self._streaming = False
            self._stop_event.set()
            self._last_frame_hash = None

    def _stream_loop(
        self,
        gen: Optional[int] = None,
        stop_event: Optional[threading.Event] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        quality: Optional[int] = None,
        fps: Optional[float] = None,
        monitor_index: Optional[int] = None,
    ) -> None:
        """推送流主循环（在独立线程运行）。"""
        ev = stop_event if stop_event is not None else self._stop_event
        cur_gen = self._stream_gen if gen is None else gen
        cur_width = self._width if width is None else width
        cur_height = self._height if height is None else height
        cur_quality = self._quality if quality is None else quality
        cur_fps = self._fps if fps is None else fps
        cur_mon = self._monitor_index if monitor_index is None else monitor_index

        try:
            import mss
            from PIL import Image
        except ImportError as e:
            self._log.error("stream requires mss and Pillow: %s", e)
            with self._lock:
                if self._stream_gen == cur_gen:
                    self._streaming = False
            return

        interval = 1.0 / max(0.1, cur_fps)
        try:
            from ..secure_capture import is_secure_desktop_active, SecureDesktopGrabber
        except Exception:
            is_secure_desktop_active = None
            SecureDesktopGrabber = None
        grabber = None
        sct = None
        consecutive_grab_errors = 0
        try:
            while not ev.is_set():
                loop_started = time.monotonic()
                if not self._screenwatch_stream_allowed():
                    self._stop_stream_due_to_license()
                    break
                try:
                    # 锁屏/登录界面（安全桌面）时 mss 抓到的是 default 桌面（黑屏）；
                    # 改用绑到 Winlogon 桌面的 GDI 抓屏器。平时仍走 mss，不动正常路径。
                    secure = False
                    if is_secure_desktop_active is not None:
                        try:
                            secure = is_secure_desktop_active()
                        except Exception:
                            secure = False
                    if secure and SecureDesktopGrabber is not None:
                        if grabber is None:
                            grabber = SecureDesktopGrabber(target_fps=max(2.0, cur_fps))
                            grabber.start()
                        shot = grabber.get_frame()
                        if shot is None:
                            ev.wait(interval)
                            continue
                        img = shot.copy()  # 抓屏线程持有原图，thumbnail 原地改 → 必须拷贝
                        mon_idx = cur_mon
                        consecutive_grab_errors = 0
                    else:
                        if grabber is not None:
                            grabber.stop()
                            grabber = None
                        if sct is None:
                            sct = mss.mss()
                        monitors = sct.monitors
                        mon_idx = cur_mon if 0 <= cur_mon < len(monitors) else 0
                        raw = sct.grab(monitors[mon_idx])
                        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                        # 合成鼠标光标（mss 抓图不含硬件光标）。先在全分辨率上画，
                        # 再 thumbnail 缩放，光标随之等比缩小。
                        self._draw_cursor(img, monitors[mon_idx])
                        consecutive_grab_errors = 0

                    # 屏幕监看是持续性实时画面:每帧都缩放+编码,按 md5 去重发送
                    # (仅像素完全相同才跳过)。不做降采样帧差跳帧——否则细微变化
                    # (光标/打字/小幅滚动)会被误判"无变化"漏发,看屏卡成"只在进出
                    # 仪表盘时刷新一次"。
                    frame_bytes, frame_hash, fw, fh = self._encode_frame(
                        img,
                        width=cur_width,
                        height=cur_height,
                        quality=cur_quality,
                    )
                    if ev.is_set():
                        break
                    if frame_hash != self._last_frame_hash:
                        # 仅在实际成功提交发送后才推进去重哈希；网络抖动或背压丢帧时
                        # 保持旧哈希，下一拍会自动重发，避免静止屏幕永久卡死在旧帧。
                        if self._emit_frame(fw, fh, frame_bytes, frame_hash, mon_idx):
                            with self._lock:
                                if self._stream_gen == cur_gen:
                                    self._last_frame_hash = frame_hash
                except Exception as exc:
                    consecutive_grab_errors += 1
                    self._log.debug("stream capture error (%d): %s", consecutive_grab_errors, exc)
                    # 桌面切换/分辨率变更/热插拔导致旧 mss 句柄失效时自动重建
                    if consecutive_grab_errors >= 3 and sct is not None:
                        try:
                            sct.close()
                        except Exception:
                            pass
                        sct = None
                        consecutive_grab_errors = 0

                elapsed = time.monotonic() - loop_started
                ev.wait(max(0.01, interval - elapsed))
        except Exception as exc:
            self._log.error("stream loop fatal error: %s", exc)
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass
            if grabber is not None:
                grabber.stop()
            with self._lock:
                if self._stream_gen == cur_gen:
                    self._streaming = False

    def _encode_frame(self, img, *, width: Optional[int] = None, height: Optional[int] = None, quality: Optional[int] = None):
        """对一帧已抓取的 PIL 图做缩放 + JPEG 编码,返回
        (frame_bytes, frame_hash, width, height)。

        屏幕监看是**持续性实时画面**:每帧都编码,由调用方按 md5 去重(仅像素完全
        相同的帧才跳过发送)。**绝不在此做降采样帧差跳帧**——光标闪烁/打字/小幅滚动
        在 64x64 灰度阈值下会被误判为"无变化"而漏发,看屏会卡成"只在进出仪表盘时
        刷新一次"(曾经的回归)。

        缩略图缩放用 BILINEAR:下采样到监看缩略图尺寸时与 LANCZOS 肉眼无差,但 CPU
        约为其 1/5~1/10(LANCZOS 是 Pillow 最慢的重采样器)。
        """
        from PIL import Image

        tw = self._width if width is None else width
        th = self._height if height is None else height
        tq = self._quality if quality is None else quality
        img.thumbnail((tw, th), Image.BILINEAR)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=tq)
        frame_bytes = buf.getvalue()
        frame_hash = hashlib.md5(frame_bytes).hexdigest()
        return frame_bytes, frame_hash, img.width, img.height

    def _emit_frame(self, width: int, height: int, frame_bytes: bytes, frame_hash: str, mon_idx: int) -> bool:
        """推送一帧：已配置二进制通道时严格走二进制（遵守背压与断线语义，不退回 base64 洪峰）；
        仅在未配置二进制通道时走旧 base64 JSON 通道。

        返回 True 表示本帧已成功提交到底层传输，False 表示被拦截/背压/断线/失败。
        """
        if not self._screenwatch_stream_allowed():
            self._stop_stream_due_to_license()
            return False
        # 二进制路径：若已配置二进制发送器，返回 False 表示离线/背压，直接返回 False 让调用方保留旧 hash 以便下一拍重试
        if self._frame_sender is not None:
            if len(frame_bytes) > self._max_frame_bytes:
                return False
            header = {
                "type": "screenwatch_frame",
                "w": width,
                "h": height,
                "captured_at": _now_iso(),
                "frame_hash": frame_hash,
                "monitor_index": mon_idx,
            }
            try:
                return bool(self._frame_sender(header, frame_bytes))
            except Exception as exc:
                self._log.debug("binary frame send failed: %s", exc)
                return False

        # 回退：未注入二进制发送器时的旧 base64 JSON 通道
        if self._event_reporter is not None:
            image_b64 = base64.b64encode(frame_bytes).decode("ascii")
            if len(image_b64) <= self._max_base64_len:
                try:
                    sent = self._event_reporter({
                        "type": "event",
                        "module": "screenwatch",
                        "action": "frame",
                        "data": {
                            "image_base64": image_b64,
                            "width": width,
                            "height": height,
                            "format": "jpeg",
                            "captured_at": _now_iso(),
                            "frame_hash": frame_hash,
                            "monitor_index": mon_idx,
                        },
                    })
                    return sent is not False
                except Exception as exc:
                    self._log.debug("base64 frame send failed: %s", exc)
        return False

    # ── 单次截图 ──

    def _capture_single(self, data: dict) -> dict:
        """单次截图（用于高清放大或旧接口兼容；支持锁屏/安全桌面回退）。"""
        try:
            import mss
            from PIL import Image
        except ImportError as e:
            return {"ok": False, "error": f"requires mss and Pillow: {e}"}

        width = _clamp(_to_int(data.get("max_width"), self._default_width), 64, self._highres_max_width)
        height = _clamp(_to_int(data.get("max_height"), self._default_height), 64, self._highres_max_height)
        quality = _clamp(_to_int(data.get("quality"), self._default_quality), 20, self._highres_max_quality)
        monitor_index = max(0, _to_int(data.get("monitor_index"), 0))

        try:
            img = None
            mon_idx = monitor_index
            # 锁屏/登录界面下 mss 抓的是黑屏默认桌面，改走安全桌面抓屏器
            secure = False
            try:
                from ..secure_capture import is_secure_desktop_active, SecureDesktopGrabber
                secure = bool(is_secure_desktop_active())
            except Exception:
                SecureDesktopGrabber = None
                secure = False

            if secure and SecureDesktopGrabber is not None:
                grabber = SecureDesktopGrabber(target_fps=8.0)
                grabber.start()
                try:
                    deadline = time.monotonic() + 1.2
                    while time.monotonic() < deadline:
                        shot = grabber.get_frame()
                        if shot is not None:
                            img = shot.copy()
                            mon_idx = 0
                            break
                        time.sleep(0.05)
                finally:
                    grabber.stop()

            if img is None:
                with mss.mss() as sct:
                    monitors = sct.monitors
                    mon_idx = monitor_index if monitor_index < len(monitors) else 0
                    raw = sct.grab(monitors[mon_idx])
                    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                    self._draw_cursor(img, monitors[mon_idx])

            img.thumbnail((width, height), Image.LANCZOS)

            buf = BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            frame_bytes = buf.getvalue()
            image_b64 = base64.b64encode(frame_bytes).decode("ascii")

            return {
                "ok": True,
                "thumbnail": {
                    "format": "jpeg",
                    "width": img.width,
                    "height": img.height,
                    "image_base64": image_b64,
                    "captured_at": _now_iso(),
                    "monitor_index": mon_idx,
                },
            }
        except Exception as exc:
            self._log.warning("capture_single failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _draw_cursor(self, img, monitor) -> None:
        """在全分辨率截图上合成鼠标光标（失败静默降级，绝不影响推流）。

        monitor 是 mss 的 monitor dict，其 left/top 即本帧画面左上角的
        虚拟桌面坐标，用于把屏幕光标坐标换算到图像坐标。
        """
        try:
            from ._cursor_overlay import draw_cursor
            draw_cursor(img, int(monitor.get("left", 0)), int(monitor.get("top", 0)))
        except Exception as exc:
            self._log.debug("cursor overlay error: %s", exc)

    # ── 显示器枚举 ──

    def _list_monitors(self) -> dict:
        """返回可用显示器列表。"""
        try:
            import mss
        except ImportError as e:
            return {"ok": False, "error": f"requires mss: {e}"}

        try:
            with mss.mss() as sct:
                result = []
                for i, mon in enumerate(sct.monitors):
                    result.append({
                        "index": i,
                        "left": mon["left"],
                        "top": mon["top"],
                        "width": mon["width"],
                        "height": mon["height"],
                        "label": "全部屏幕" if i == 0 else f"显示器 {i}",
                    })
                return {"ok": True, "monitors": result}
        except Exception as exc:
            self._log.warning("list_monitors failed: %s", exc)
            return {"ok": False, "error": str(exc)}
