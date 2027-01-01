"""Supervised persistent native WebView2 user-session host for Interaction Popup."""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid

from .branding import brand_window_title
from .interaction_ui_broker import InteractionUiBroker
from .interactive_process import launch_in_active_user_session_owned
from .student_ui_host import (
    UiForegroundTracker,
    build_native_ui_argv,
    find_surface_icon,
    launch_same_user_process,
    mark_native_ui_unavailable,
    resolve_launch_identity,
    should_use_native_webview_ui,
)
from .ui_process_transport import active_user_identity, create_ui_pipe

logger = logging.getLogger("client.interaction_ui")


def should_use_native_interaction(cfg=None) -> bool:
    try:
        return should_use_native_webview_ui(cfg)
    except Exception:
        return False


class InteractionUserProcessController:
    """Supervises one persistent keep-alive classroom_ui_host.exe (--surface interaction)."""

    def __init__(
        self,
        *,
        controller=None,
        topmost: bool = True,
        auto_close_sec: float = 0.0,
        unlock_token: str = "",
        on_fallback=None,
        on_error=None,
        fetch_bytes_fn=None,
    ):
        self.controller = controller
        self.topmost = bool(topmost)
        self.auto_close_sec = max(0.0, float(auto_close_sec or 0.0))
        self.unlock_token = str(unlock_token or "").strip()
        self.on_fallback = on_fallback
        self.on_error = on_error

        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.retry_after = 0.0
        self.failure = ""
        self.reopen_requested = False
        self._native_disabled = False
        self._ready_event = threading.Event()
        self._auto_reopen_count = 0
        self._fg = UiForegroundTracker()

        self.broker = InteractionUiBroker(
            controller=controller,
            auto_close_sec=self.auto_close_sec,
            topmost=self.topmost,
            unlock_token=self.unlock_token,
            on_force_focus=self._fg.request_show,
            fetch_bytes_fn=fetch_bytes_fn,
        )

    def is_native_disabled(self) -> bool:
        with self.lock:
            return self._native_disabled

    def is_host_alive(self) -> bool:
        with self.lock:
            if self.stop.is_set() or self._native_disabled:
                return False
            if not (self.thread and self.thread.is_alive()):
                return False
            if self._ready_event.is_set():
                return self.broker.is_connected()
            return True

    def preload(self) -> None:
        """Warm up the hidden keep-alive WebView2 host process in the background."""
        with self.lock:
            if self.stop.is_set() or self._native_disabled:
                return
            if self.thread and self.thread.is_alive():
                return
            if time.monotonic() < self.retry_after:
                return
            self._start_locked()

    def show(self, payload: dict) -> bool:
        """Display an interaction session. Returns False if native is disabled/stopped."""
        with self.lock:
            if self.stop.is_set() or self._native_disabled:
                return False
            self._auto_reopen_count = 0
            self._fg.request_show()
            self.broker.show_session(payload)
            if self.thread and self.thread.is_alive():
                conn = self.broker.connection
                if conn is None or conn.closed.is_set():
                    self.reopen_requested = True
                return True
            if time.monotonic() < self.retry_after:
                return False
            self._start_locked()
            return True

    def close_session(self, *, session_id: int = 0, reason: str = "", session_type: str = "", origin: str = "") -> None:
        self.broker.close_session(
            session_id=session_id,
            reason=reason,
            session_type=session_type,
            origin=origin,
        )
        if not self.broker.has_pending_visible_session():
            self._fg.cancel_show()

    def reveal(self, *, session_id: int, session_type: str, origin: str = "") -> None:
        matched = self.broker.reveal_session(
            session_id=session_id,
            session_type=session_type,
            origin=origin,
        )
        if not matched:
            return
        self._fg.request_show()
        with self.lock:
            if self.stop.is_set() or self._native_disabled:
                return
            if self.thread and self.thread.is_alive():
                if not self.broker.is_connected():
                    self.reopen_requested = True
                return
            self._auto_reopen_count = 0
            self.retry_after = 0.0
            self._start_locked()

    def reveal_random_pick(self, *, session_id: int, draw_no: int = 0, revealed_count: int = 0, draw_id: str = "") -> None:
        self.broker.reveal_random_pick(
            session_id=session_id,
            draw_no=draw_no,
            revealed_count=revealed_count,
            draw_id=draw_id,
        )

    def update_number_bomb(self, payload: dict) -> bool:
        return self.broker.update_number_bomb(payload)

    def update_session_meta(
        self,
        *,
        session_id: int,
        title: str = "",
        class_name: str = "",
        expires_at: str = "",
        checkin_mode: str = "",
        require_password: bool | None = None,
    ) -> None:
        self.broker.update_session_meta(
            session_id=session_id,
            title=title,
            class_name=class_name,
            expires_at=expires_at,
            checkin_mode=checkin_mode,
            require_password=require_password,
        )

    def cancel_force(self, *, session_id: int = 0, allow_close: bool = True, reason: str = "") -> None:
        self.broker.cancel_force(session_id=session_id, allow_close=allow_close, reason=reason)

    def _start_locked(self) -> None:
        self._ready_event.clear()
        self.thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="interaction-user-supervisor",
        )
        self.thread.start()

    def _finish_generation(self, *, ready: bool) -> None:
        with self.lock:
            self.retry_after = time.monotonic() + (0 if ready else 5)
            should_auto_reopen = (
                ready
                and not self.stop.is_set()
                and not self._native_disabled
                and self.broker.has_pending_visible_session()
                and self._auto_reopen_count < 5
            )
            if self.reopen_requested and not self.stop.is_set() and not self._native_disabled:
                self.reopen_requested = False
                self._start_locked()
            elif should_auto_reopen:
                self._auto_reopen_count += 1
                logger.warning(
                    "interaction_ui_unexpected_exit_reopening attempt=%d",
                    self._auto_reopen_count,
                )
                self._start_locked()

    def _error(self) -> None:
        if self.on_error:
            try:
                self.on_error("课堂互动窗口无法启动：" + self.failure)
            except Exception:
                pass

    def _trigger_fallback(self) -> None:
        cb = self.on_fallback
        if callable(cb):
            try:
                cb(self.failure)
            except Exception as exc:
                logger.warning("interaction_ui_fallback_callback_failed: %s", exc)

    def _build_argv(self, *, pipe_name: str, generation: str, expected_server_sid: str) -> list[str]:
        return build_native_ui_argv(
            "interaction",
            pipe_name=pipe_name,
            generation=generation,
            server_pid=os.getpid(),
            expected_server_sid=expected_server_sid,
            icon_path=find_surface_icon("interaction"),
            title=brand_window_title("课堂互动"),
            width=500,
            height=420,
            min_width=360,
            min_height=260,
            keep_alive=True,
            topmost=self.topmost,
            start_hidden=True,
            block_close=True,
        )

    def _get_process_exit_code(self, process) -> int | None:
        if process is None:
            return None
        if hasattr(process, "exit_code"):
            try:
                return process.exit_code()
            except Exception:
                return None
        try:
            import win32process
            return win32process.GetExitCodeProcess(process.handle)
        except Exception:
            return None

    def _run_once(self) -> tuple[bool, bool]:
        """Run one keep-alive native WebView2 host generation. Returns (was_ready, should_fallback)."""
        process = pipe = None
        generation = uuid.uuid4().hex
        stage = "query_active_user"
        ready = threading.Event()
        launch_as_user = True
        try:
            session, sid, expected_server_sid, launch_as_user = resolve_launch_identity(use_native=True)
            stage = "create_pipe"
            pipe = create_ui_pipe(sid, generation)
            stage = "launch_user_process"
            argv = self._build_argv(
                pipe_name=pipe.name,
                generation=generation,
                expected_server_sid=expected_server_sid,
            )
            if launch_as_user:
                process, reason = launch_in_active_user_session_owned(
                    argv, expected_session=session, expected_sid=sid
                )
            else:
                process, reason = launch_same_user_process(argv, session=session, sid=sid)
            if process is None:
                raise RuntimeError("user launch failed: " + str(reason))
            self._fg.on_process_started(
                process.pid,
                want_foreground=self.broker.has_pending_visible_session(),
            )
            stage = "accept_pipe"
            channel = pipe.accept(process, 10)
            if self.stop.is_set():
                return ready.is_set(), False
            stage = "initialize_window"

            host_stage = [""]

            def _on_host_event(data: dict) -> None:
                if isinstance(data.get("stage"), str) and data["stage"]:
                    host_stage[0] = data["stage"]
                self._fg.on_host_status(
                    data,
                    want_foreground=self.broker.has_pending_visible_session(),
                )
                if data.get("ready"):
                    ready.set()
                    self._ready_event.set()

            self.broker.attach(channel, generation, on_event=_on_host_event)
            logger.info(
                "interaction_ui_started mode=native_webview backend_pid=%s ui_pid=%s session=%s sid=%s generation=%s",
                os.getpid(),
                process.pid,
                session,
                sid,
                generation,
            )
            start = time.monotonic()
            while not self.stop.wait(0.2):
                connection = self.broker.connection
                if not process.is_alive() or not connection or connection.closed.is_set():
                    break
                if not ready.is_set() and time.monotonic() - start > 30:
                    raise TimeoutError(f"window not ready stage={host_stage[0] or 'init'}")
                if launch_as_user and active_user_identity() != (session, sid):
                    break
            if not ready.is_set() and not self.stop.is_set():
                raise RuntimeError(f"window initialization failed stage={host_stage[0] or 'init'}")
            return ready.is_set(), False
        except Exception as exc:
            code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
            exit_code = self._get_process_exit_code(process)
            detail = f"({host_stage[0]})" if stage == "initialize_window" and "host_stage" in locals() and host_stage[0] else ""
            self.failure = f"{stage}{detail}: {type(exc).__name__} code={code} child_exit={exit_code}"
            logger.warning("interaction_ui_start_failed generation=%s %s", generation, self.failure)
            can_fallback = (
                not self.stop.is_set()
                and stage in ("launch_user_process", "accept_pipe", "initialize_window")
            )
            if can_fallback:
                with self.lock:
                    self._native_disabled = True
                mark_native_ui_unavailable(self.failure)
                logger.warning("interaction_ui_native_fallback_triggered reason=%s", self.failure)
                return False, True
            if not self.stop.is_set():
                self._error()
            return ready.is_set(), False
        finally:
            self._fg.clear_process()
            self.broker.event("shutdown", {})
            if process:
                deadline = time.monotonic() + 2
                while process.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
            self.broker.detach()
            if pipe:
                pipe.close()
            if process:
                try:
                    process.terminate()
                finally:
                    process.close()

    def _run(self) -> None:
        with self.lock:
            disabled = self._native_disabled
        if disabled or not should_use_native_interaction():
            with self.lock:
                self._native_disabled = True
            self._trigger_fallback()
            self._finish_generation(ready=False)
            return
        was_ready, should_fallback = self._run_once()
        if should_fallback and not self.stop.is_set():
            self._trigger_fallback()
        self._finish_generation(ready=was_ready)

    def close(self) -> None:
        self.stop.set()
        self._fg.clear()
        self.broker.event("shutdown", {})
        self.broker.detach()
        self.broker.resources.close()
