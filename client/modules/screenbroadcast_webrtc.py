"""
屏幕广播 WebRTC 接收（实验性 / experimental）
=============================================

替代方案，对应 server/routers/screenbroadcast_webrtc.py。

利用 aiortc 直接订阅服务端 SFU，由 WebRTC 协议栈完成：
  - H.264 / VP8 解码
  - NACK / FEC / 重传
  - 拥塞控制 / 抖动缓冲

相比 JPEG 路径的优势：
  - 同质量带宽 1/5 ~ 1/10
  - 单端慢 / 丢包不影响其他端（WebRTC 自带的 RTCP 反馈）
  - 高 FPS / 高分辨率仍流畅

架构（与 screenbroadcast.py 同构）
----------------------------------
三个线程协作，避免任何阻塞：

  asyncio 事件循环线程
    └─ _consume_video: track.recv() → av.VideoFrame → ndarray → 入队 _pending_pil
  Tk 显示线程
    └─ _display_loop: 仅 swap PhotoImage，~60fps tick
  控制线程
    └─ _stop_event 协调退出

注：aiortc 自带解码（H.264/VP8 → av.VideoFrame），CPU 开销低；
    我们只需要把 ndarray 转 PIL 后丢给 Tk，零额外解码。
"""
from __future__ import annotations

from ..branding import brand_window_title

import asyncio
import logging
import sys
import threading
from typing import Any, List, Optional

from .base import BaseClientModule
from ..ui_theme import get_system_accent
from ..ui_utils import apply_window_icon, load_ready_customtkinter


def _present_title(source_label: str) -> str:
    """Return a window title string for a student screen source.

    Args:
        source_label: e.g. "PC-01/张三" (may be empty/whitespace).

    Returns:
        "<label> 的屏幕" when label is non-empty, else "屏幕共享" as fallback.
    """
    lbl = (source_label or "").strip()
    return f"{lbl} 的屏幕" if lbl else "屏幕共享"


# Canonical impl lives in ui_utils (shared with toast + other CTk windows).
# Aliased here so _display_loop and the existing tests keep their local name.
_load_ready_customtkinter = load_ready_customtkinter


def _make_ice_server(spec):
    from aiortc import RTCIceServer  # type: ignore
    if isinstance(spec, dict):
        allowed = {k: spec.get(k) for k in ("urls", "username", "credential") if k in spec}
        return RTCIceServer(**allowed)
    return RTCIceServer(urls=spec)


class ScreenBroadcastWebRTCClientModule(BaseClientModule):
    """
    通过 WebRTC 订阅服务端 SFU 接收屏幕广播。

    服务端命令格式：
      module: "screenbroadcast_webrtc"
      action: "start" | "stop" | "display_control" | "webrtc_answer"
      data: { ice_servers, mode, lock_input, source_kind, session_id }

    信令走已认证的学生 WebSocket（send_event），不再依赖 server_url/subscriber_id。
    """

    module_name = "screenbroadcast_webrtc"

    def __init__(self):
        self._log = logging.getLogger("client.screenbroadcast_webrtc")
        self._active = False
        self._mode = "fullscreen"
        self._session_id: str = ""

        # C2: source metadata + input lock + audio player
        self._lock_input: bool = False
        self._source_kind: str = "teacher"
        self._source_label: str = ""
        self._audio_player = None
        self._input_lock = None
        self._input_locked: bool = False

        # asyncio loop（信令 + WebRTC 接收）
        self._loop_thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event = threading.Event()
        self._running: bool = False
        self._pc = None  # RTCPeerConnection

        # WS 信令连接器（由 main_new.py 通过 set_connector 注入）
        self._connector = None

        # Tk 显示线程
        self._display_thread: Optional[threading.Thread] = None

        # 帧 back buffer（_consume_video → _display_loop）
        self._ready_lock = threading.Lock()
        self._ready_pil = None
        self._ready_seq = 0

        # 教师远程控制（与 JPEG 版同构）
        self._ctrl_lock = threading.Lock()
        self._ctrl_queue: List[dict] = []

    # ── 连接器注入 ──

    def set_connector(self, connector) -> None:
        """由 main_new.py 注入，用于通过 WS 发送 WebRTC 信令事件。"""
        self._connector = connector

    # ── BaseClientModule 接口 ──

    def handle_command(self, action: str, data: dict) -> dict:
        if action == "start":
            return self._start(data)
        if action == "stop":
            return self._stop()
        if action == "display_control":
            return self._handle_display_control(data)
        if action == "webrtc_answer":
            return self._handle_webrtc_answer(data)
        return {"ok": False, "error": f"unknown action: {action}"}

    def handle_sync(self, action: str, data: dict) -> dict:
        return {"ok": False, "error": "sync not supported"}

    def get_status(self) -> dict:
        return {
            "active": self._active,
            "transport": "webrtc",
            "mode": self._mode,
        }

    def get_config(self, tables: List[str] = None) -> dict:
        return {}

    def stop(self):
        if self._active:
            self._stop()

    # ── 启停 ──

    def _start(self, data: dict) -> dict:
        if self._active:
            return {"ok": True, "message": "already active", "supports_webrtc": True}

        try:
            import aiortc  # noqa: F401
        except Exception as exc:
            return {"ok": False, "error": f"aiortc not installed: {exc}"}

        self._stop_event.clear()
        self._active = True
        self._running = True
        self._session_id = data.get("session_id", "") or ""
        self._mode = data.get("mode", "fullscreen") or "fullscreen"
        self._lock_input = bool(data.get("lock_input", False))
        self._source_kind = data.get("source_kind", "teacher") or "teacher"
        self._source_label = data.get("source_label", "") or ""
        with self._ready_lock:
            self._ready_pil = None
            self._ready_seq = 0
        with self._ctrl_lock:
            self._ctrl_queue.clear()

        ice_servers = data.get("ice_servers") or []

        self._spawn_threads(ice_servers)

        return {"ok": True, "message": "webrtc subscribe started", "supports_webrtc": True}

    def _spawn_threads(self, ice_servers: list) -> None:
        """启动信令事件循环线程和 Tk 显示线程。测试可打桩此方法以避免真实 WebRTC。"""
        # 信令 + WebRTC 事件循环
        self._loop_thread = threading.Thread(
            target=self._run_event_loop,
            args=(ice_servers,),
            daemon=True,
            name="screenbroadcast-webrtc-loop",
        )
        self._loop_thread.start()

        # Tk 显示线程
        self._display_thread = threading.Thread(
            target=self._display_loop,
            daemon=True,
            name="screenbroadcast-webrtc-display",
        )
        self._display_thread.start()

    def _stop(self) -> dict:
        self._active = False
        self._running = False  # signal the keep-alive loop in _subscribe to exit
        self._stop_event.set()
        # C2: release input lock FIRST — before any thread join — so a stalled
        # Tk/asyncio thread cannot keep the student keyboard+mouse locked.
        self._release_input_lock()

        # Graceful shutdown (mirrors screenbroadcast_publish._stop): _subscribe
        # watches self._running, breaks out of its keep-alive loop, and runs its
        # `finally: await pc.close()` cleanup — then run_until_complete returns
        # normally. Joining FIRST is what makes that possible. Calling
        # loop.stop() while run_until_complete is parked mid-await would raise
        # "Event loop stopped before Future completed" AND skip the finally,
        # leaking the RTCPeerConnection + its ICE/DTLS agents every stop.
        if self._loop_thread is not None and self._loop_thread.is_alive():
            self._loop_thread.join(timeout=3.0)
        # Fallback only if the coroutine is genuinely wedged after the grace join.
        if self._loop_thread is not None and self._loop_thread.is_alive():
            loop = self._loop
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except Exception:
                    pass
            self._loop_thread.join(timeout=2.0)
        self._loop_thread = None

        if self._display_thread is not None and self._display_thread.is_alive():
            self._display_thread.join(timeout=3.0)
        self._display_thread = None

        with self._ready_lock:
            self._ready_pil = None

        # C2: stop audio player
        if self._audio_player is not None:
            try:
                self._audio_player.stop()
            except Exception as exc:
                self._log.debug("audio player stop error (ignored): %s", exc)
            self._audio_player = None

        return {"ok": True, "message": "webrtc subscribe stopped"}

    def _handle_display_control(self, data: dict) -> dict:
        incoming_session_id = str(data.get("session_id", "") or "")
        if incoming_session_id and incoming_session_id != self._session_id:
            return {"ok": True, "stale_session": True}
        ctrl_action = data.get("action", "")
        ctrl_value = data.get("value")
        if ctrl_action == "set_mode" and ctrl_value in ("fullscreen", "windowed"):
            self._mode = str(ctrl_value)
        with self._ctrl_lock:
            self._ctrl_queue.append({"action": ctrl_action, "value": ctrl_value})
        return {"ok": True}

    def _handle_webrtc_answer(self, data: dict) -> dict:
        """Apply the server's WebRTC answer (called from the WS dispatch thread).

        Captures pc/loop once at the check site (TOCTOU-safe): _stop() running
        concurrently cannot null them out between the None-check and the
        run_coroutine_threadsafe call.
        """
        pc, loop = self._pc, self._loop
        if pc is None or loop is None:
            return {"ok": False, "error": "no active subscribe session"}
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
            self._log.error("apply webrtc answer failed: %s", exc)
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    async def _apply_answer(self, sdp: str, pc) -> None:
        """Apply the remote answer; receives pc explicitly to avoid TOCTOU on self._pc."""
        from aiortc import RTCSessionDescription  # type: ignore
        await pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type="answer")
        )
        self._log.info(
            "WebRTC remote description (answer) applied: session=%s", self._session_id
        )

    # ── C2: 输入锁定（全屏时锁键鼠；与 screenbroadcast.py 同构） ──

    def _apply_input_lock(self) -> None:
        """锁定学生端键盘 + 鼠标（仅当 lock_input=True 时）。幂等、线程安全。"""
        if not self._lock_input:
            return
        try:
            from ..input_lock import InputLockController
        except Exception as exc:
            self._log.warning("input_lock import failed: %s", exc)
            return
        if not InputLockController.supported():
            return
        try:
            if self._input_lock is None:
                self._input_lock = InputLockController()
            self._input_lock.lock(keyboard=True, mouse=True)
            if not self._input_locked:
                self._log.info("webrtc broadcast fullscreen: student input locked (keyboard+mouse)")
            self._input_locked = True
        except Exception as exc:
            self._log.warning("apply input lock failed: %s", exc)

    def _release_input_lock(self) -> None:
        """无条件解除输入锁定。幂等、线程安全；停止/切窗口/退出均调用。"""
        ctrl = self._input_lock
        if ctrl is None:
            return
        try:
            ctrl.unlock()
        except Exception as exc:
            self._log.debug("release input lock failed: %s", exc)
        if self._input_locked:
            self._log.info("webrtc broadcast: student input unlocked")
        self._input_locked = False

    # ── asyncio 事件循环线程 ──

    def _run_event_loop(self, ice_servers: list):
        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(
                self._subscribe(ice_servers)
            )
        except Exception as exc:
            self._log.exception("webrtc subscribe loop error: %s", exc)
        finally:
            try:
                if self._loop is not None and not self._loop.is_closed():
                    self._loop.close()
            except Exception as exc:
                self._log.debug("loop close error: %s", exc)
            self._loop = None

    async def _subscribe(self, ice_servers: list):
        from aiortc import (
            RTCPeerConnection, RTCSessionDescription,
            RTCConfiguration,
        )

        if ice_servers:
            config = RTCConfiguration(
                iceServers=[_make_ice_server(s) for s in ice_servers]
            )
            pc = RTCPeerConnection(configuration=config)
        else:
            pc = RTCPeerConnection()
        self._pc = pc

        consume_task: Optional[asyncio.Task] = None

        @pc.on("track")
        def _on_track(track):
            nonlocal consume_task
            self._log.info("webrtc track received: %s", track.kind)
            if track.kind == "video" and consume_task is None:
                consume_task = asyncio.ensure_future(self._consume_video(track))
            elif track.kind == "audio":
                asyncio.ensure_future(self._consume_audio(track))

        @pc.on("connectionstatechange")
        async def _on_state():
            self._log.info("webrtc state: %s", pc.connectionState)
            if pc.connectionState in ("failed", "closed", "disconnected"):
                self._running = False  # signal keep-alive loop to exit
                self._stop_event.set()

        # recvonly transceivers：video + audio m-lines
        pc.addTransceiver("video", direction="recvonly")
        pc.addTransceiver("audio", direction="recvonly")

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        # 等待 ICE 候选收集完毕
        await asyncio.sleep(2)

        try:
            if self._connector is None:
                self._log.error(
                    "no connector available; cannot send subscribe offer for session=%s",
                    self._session_id,
                )
                self._running = False
                return

            # 通过已认证的 WS 发送 offer（fire-and-forget）
            self._connector.send_event(
                "screenbroadcast_webrtc",
                "subscribe_offer",
                {
                    "session_id": self._session_id,
                    "sdp": pc.localDescription.sdp,
                    "type": pc.localDescription.type,
                },
            )
            self._log.info("subscribe offer sent via WS: session=%s", self._session_id)

            # 保活直到 stop 信号或连接状态变化；answer 通过 handle_command("webrtc_answer")
            # 由另一个线程经 run_coroutine_threadsafe → _apply_answer 注入。
            while self._running:
                await asyncio.sleep(0.5)

        finally:
            if consume_task is not None:
                consume_task.cancel()
                try:
                    await consume_task
                except Exception as exc:
                    self._log.debug("consume task cancel: %s", exc)
            try:
                await pc.close()
            except Exception as exc:
                self._log.debug("pc close error: %s", exc)
            self._pc = None
            self._active = False

    # ── 视频帧消费：av.VideoFrame → PIL → back buffer ──

    async def _consume_video(self, track):
        """
        从 aiortc track 拉 av.VideoFrame，转 PIL 后写入 back buffer。
        Tk 显示线程会消费它，本协程**不做**任何缩放或显示。
        """
        from PIL import Image  # 局部导入：保持 module import 安全
        seq = 0
        try:
            while not self._stop_event.is_set():
                try:
                    frame = await asyncio.wait_for(track.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    return

                try:
                    # av.VideoFrame → ndarray (rgb24)
                    arr = frame.to_ndarray(format="rgb24")
                    pil_img = Image.fromarray(arr, mode="RGB")
                except Exception:
                    continue

                seq += 1
                with self._ready_lock:
                    self._ready_pil = pil_img
                    self._ready_seq = seq

                if seq <= 3 or seq % 200 == 0:
                    self._log.info("webrtc video frame #%d %dx%d",
                                   seq, pil_img.width, pil_img.height)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self._log.debug("video consume ended: %s", exc)

    # ── C2: 音频帧消费：av.AudioFrame → pyaudiowpatch 输出流 ──

    async def _consume_audio(self, track):
        """从 aiortc audio track 拉 av.AudioFrame，交给 AudioPlayer 播放。

        播放调用是阻塞的（stream.write），用 run_in_executor 卸载，避免阻塞视频 track.recv()。
        """
        from ..audio_playback import AudioPlayer  # 延迟导入：module 级别 import 不需要 pyaudiowpatch
        if self._audio_player is None:
            self._audio_player = AudioPlayer()
            self._audio_player.start(samplerate=48000, channels=1)
        loop = asyncio.get_running_loop()
        try:
            while not self._stop_event.is_set():
                try:
                    frame = await asyncio.wait_for(track.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                except Exception as exc:
                    self._log.debug("audio track ended: %s", exc)
                    return
                # 阻塞写入卸载到线程池，不阻塞 asyncio 事件循环
                await loop.run_in_executor(None, self._audio_player.play, frame)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self._log.debug("audio consume ended: %s", exc)

    # ── Tk 显示线程（与 screenbroadcast.py 同构，去掉解码相关代码） ──

    def _display_loop(self) -> None:
        if sys.platform != "win32":
            self._log.warning("screenbroadcast_webrtc display only supported on Windows")
            return

        try:
            import tkinter as tk
            from PIL import Image, ImageTk
        except ImportError as e:
            self._log.error("display requires Pillow and tkinter: %s", e)
            self._active = False
            return

        ctk = _load_ready_customtkinter()  # None if absent OR partially initialized
        if ctk is not None:
            _USE_CTK = True
            try:
                ctk.set_appearance_mode("dark")
                ctk.set_default_color_theme("dark-blue")
            except Exception:
                pass
        else:
            _USE_CTK = False
            self._log.warning(
                "customtkinter unavailable/partially initialized; "
                "rendering broadcast window with plain tk (video still shows)"
            )

        root = tk.Tk()
        apply_window_icon(root, "broadcast")
        _is_student_src_init = (self._source_kind == "student")
        _win_title_init = _present_title(self._source_label) if (_is_student_src_init and self._source_label) else "屏幕广播 (WebRTC)"
        root.title(brand_window_title(_win_title_init))
        root.configure(bg="black")

        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()

        DEFAULT_SCALE = 0.7
        SCALE_STEP = 0.1
        MIN_SCALE = 0.3
        MAX_SCALE = 0.95

        state = {
            "is_fullscreen": True,
            "topmost": False,
            "photo": None,
            "scale": DEFAULT_SCALE,
            "latest_pil": None,
            "displayed_seq": 0,
        }

        TB_BG = "#1f2233"
        TB_BTN_BG = "#3a3d56"
        TB_BTN_HOVER = "#50547a"
        TB_BTN_ACTIVE, TB_BTN_ACTIVE_HOVER = get_system_accent()  # 跟随系统强调色
        TB_FG = "#e0e0e0"
        TB_INFO_FG = "#a0a8d6"

        # C2: source-kind label
        _is_student_src = (self._source_kind == "student")
        _info_text = f"{_present_title(self._source_label)} · WebRTC" if _is_student_src else "教师屏幕广播 · WebRTC"
        _hint_text = "正在等待同学投屏 (WebRTC)..." if _is_student_src else "正在等待教师屏幕广播 (WebRTC)..."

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
            _make_btn(toolbar, "🔍+ 放大", lambda: do_zoom(SCALE_STEP))
            _make_btn(toolbar, "🔍- 缩小", lambda: do_zoom(-SCALE_STEP))
            _make_btn(toolbar, "↺ 适应", lambda: do_fit())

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
            info_label = tk.Label(toolbar, text=_info_text,
                                   font=("Microsoft YaHei", 9, "bold"), fg=TB_INFO_FG, bg=TB_BG)
            info_label.pack(side=tk.LEFT, padx=(4, 12))
            btn_topmost = _make_btn(toolbar, "📌 置顶", lambda: toggle_topmost())
            _make_btn(toolbar, "🔍+ 放大", lambda: do_zoom(SCALE_STEP))
            _make_btn(toolbar, "🔍- 缩小", lambda: do_zoom(-SCALE_STEP))
            _make_btn(toolbar, "↺ 适应", lambda: do_fit())
            status_label = tk.Label(toolbar, text="",
                                      font=("Microsoft YaHei", 9), fg="#66cc66", bg=TB_BG)
            status_label.pack(side=tk.RIGHT, padx=8)

        img_frame = tk.Frame(root, bg="black")
        img_frame.pack(fill=tk.BOTH, expand=True)
        label = tk.Label(img_frame, bg="black")
        label.pack(fill=tk.BOTH, expand=True)
        if _USE_CTK:
            hint_label = ctk.CTkLabel(
                img_frame, text=_hint_text,
                font=ctk.CTkFont(family="Microsoft YaHei UI", size=22, weight="bold"),
                text_color="white", fg_color="transparent",
            )
        else:
            hint_label = tk.Label(
                img_frame, text=_hint_text,
                font=("Microsoft YaHei", 20), fg="white", bg="black",
            )
        hint_label.place(relx=0.5, rely=0.5, anchor=tk.CENTER)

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
            try:
                if _USE_CTK:
                    btn_topmost.configure(
                        fg_color=TB_BTN_ACTIVE if state["topmost"] else TB_BTN_BG,
                        hover_color=TB_BTN_ACTIVE_HOVER if state["topmost"] else TB_BTN_HOVER,
                    )
                else:
                    btn_topmost.configure(bg=TB_BTN_HOVER if state["topmost"] else TB_BTN_BG)
            except Exception:
                pass
            _update_status()

        def do_zoom(delta):
            state["scale"] = max(MIN_SCALE, min(MAX_SCALE, state["scale"] + delta))
            _apply_window_geometry()
            _update_status()

        def do_fit():
            state["scale"] = DEFAULT_SCALE
            _apply_window_geometry()
            _update_status()

        def _apply_window_geometry():
            if state["is_fullscreen"]:
                return
            w = int(screen_w * state["scale"])
            h = int(screen_h * state["scale"])
            x = (screen_w - w) // 2
            y = (screen_h - h) // 2
            root.geometry(f"{w}x{h}+{x}+{y}")

        def _update_status():
            if state["is_fullscreen"]:
                return
            pct = int(state["scale"] * 100)
            top_txt = "置顶" if state["topmost"] else ""
            parts = [f"{pct}%"]
            if top_txt:
                parts.append(top_txt)
            _set_status_text(" | ".join(parts), "#66cc66")

        def apply_fullscreen():
            state["is_fullscreen"] = True
            toolbar.pack_forget()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.geometry(f"{screen_w}x{screen_h}+0+0")
            self._apply_input_lock()  # C2: lock keyboard+mouse when going fullscreen

        def apply_windowed():
            state["is_fullscreen"] = False
            root.overrideredirect(False)
            root.attributes("-topmost", state["topmost"])
            _is_student_src_w = (self._source_kind == "student")
            _win_title_w = _present_title(self._source_label) if (_is_student_src_w and self._source_label) else "屏幕广播 (WebRTC)"
            root.title(brand_window_title(_win_title_w))
            _apply_window_geometry()
            toolbar.pack(side=tk.TOP, fill=tk.X, before=img_frame)
            _update_status()
            self._release_input_lock()  # C2: unlock keyboard+mouse when going windowed

        root.protocol("WM_DELETE_WINDOW", lambda: None)

        if self._mode == "windowed":
            apply_windowed()
        else:
            apply_fullscreen()

        def process_controls():
            with self._ctrl_lock:
                cmds = list(self._ctrl_queue)
                self._ctrl_queue.clear()
            for cmd in cmds:
                try:
                    if cmd.get("action") == "set_mode":
                        v = cmd.get("value")
                        if v == "fullscreen":
                            apply_fullscreen()
                        elif v == "windowed":
                            apply_windowed()
                except Exception:
                    pass

        def get_display_size():
            if state["is_fullscreen"]:
                return screen_w, screen_h
            lw = label.winfo_width()
            lh = label.winfo_height()
            return max(lw, 320), max(lh, 180)

        def update_frame():
            if self._stop_event.is_set():
                try:
                    root.destroy()
                except Exception:
                    pass
                return

            process_controls()

            with self._ready_lock:
                pil_img = self._ready_pil
                seq = self._ready_seq
                self._ready_pil = None

            if pil_img is not None and seq != state["displayed_seq"]:
                try:
                    state["latest_pil"] = pil_img
                    state["displayed_seq"] = seq
                    dw, dh = get_display_size()
                    img_ratio = pil_img.width / pil_img.height
                    disp_ratio = dw / dh
                    if img_ratio > disp_ratio:
                        new_w = dw
                        new_h = int(dw / img_ratio)
                    else:
                        new_h = dh
                        new_w = int(dh * img_ratio)
                    if new_w > 0 and new_h > 0:
                        resized = pil_img.resize((new_w, new_h), Image.BILINEAR)
                        photo = ImageTk.PhotoImage(resized, master=root)
                        label.configure(image=photo)
                        state["photo"] = photo
                        hint_label.place_forget()
                except Exception as exc:
                    self._log.warning("frame display error: %s", exc)

            root.after(16, update_frame)

        root.after(100, update_frame)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            self._active = False
