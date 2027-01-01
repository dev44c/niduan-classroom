"""远控控制模式 + 会话级失败兜底看门狗的共享逻辑（WebRTC/VNC 复用）。

宿主类约定：
- __init__ 里调用 self._init_control_mode()
- 实现 _session_dead() -> bool（会话是否已死，用于看门狗自动解封）
封锁本身复用 InputInjector 单例（block_local_input/unblock_local_input）。
"""
import logging
import threading

logger = logging.getLogger(__name__)

_VALID_MODES = ("view_only", "shared", "teacher_only")


class ControlModeMixin:
    def _init_control_mode(self) -> None:
        self._control_mode = "shared"
        self._wd_thread = None
        self._wd_stop = threading.Event()

    def _session_dead(self) -> bool:  # pragma: no cover - 宿主类实现
        raise NotImplementedError

    def _set_control_mode(self, data: dict) -> dict:
        mode = str(data.get("mode", "shared")).strip() or "shared"
        if mode not in _VALID_MODES:
            return {"ok": False, "error": f"unknown mode: {mode}"}
        self._control_mode = mode
        block: dict = {"ok": True}
        try:
            from ._input_injector import get_input_injector
            injector = get_input_injector()
            if mode == "teacher_only":
                block = injector.block_local_input()
                self._start_control_watchdog()
            else:
                self._stop_control_watchdog()
                block = injector.unblock_local_input()
        except Exception as exc:
            logger.warning("set_control_mode injector error: %s", exc)
            block = {"ok": False, "error": str(exc)}
        return {"ok": True, "control_mode": mode, "block": block}

    def _start_control_watchdog(self) -> None:
        if self._wd_thread and self._wd_thread.is_alive():
            return
        self._wd_stop.clear()
        self._wd_thread = threading.Thread(
            target=self._control_watchdog_loop, name="rd-control-wd", daemon=True,
        )
        self._wd_thread.start()

    def _stop_control_watchdog(self) -> None:
        self._wd_stop.set()
        t = self._wd_thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2)
        self._wd_thread = None

    def _control_watchdog_loop(self) -> None:
        # 老师静默断线/会话死亡时自动解封，防学生被锁死
        while not self._wd_stop.is_set():
            if self._session_dead():
                try:
                    from ._input_injector import get_input_injector
                    get_input_injector().unblock_local_input()
                except Exception:
                    pass
                self._control_mode = "shared"
                break
            self._wd_stop.wait(2.0)

    def _release_control_block(self) -> None:
        """会话清理时调用：停看门狗 + 解封 + 复位模式。"""
        self._control_mode = "shared"
        self._stop_control_watchdog()
        try:
            from ._input_injector import get_input_injector
            get_input_injector().unblock_local_input()
        except Exception:
            pass
