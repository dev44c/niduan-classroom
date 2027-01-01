"""Secure-desktop agent core loop and managed-state machine.

Thin executor: polls the input desktop, serves the IPC control channel, and
(when a managed period is active AND the secure desktop is showing) draws a
banner. No server connection, no business logic.
"""
from __future__ import annotations

import logging
import threading
import time

from client.secure_agent import desktop, ipc

logger = logging.getLogger("secure_agent.agent")

_POLL_INTERVAL_SEC = 0.2


class AgentState:
    def __init__(self) -> None:
        self.mode = "none"          # none | lock | broadcast | exam
        self.desktop = "Unknown"
        self.live_session_id = -1      # console session from the desktop poll (authoritative for get_desktop_state)
        self.managed_session_id = -1   # session a managed command targets (set via IPC; for later banner wiring)
        self.user_present = False
        self._lock = threading.Lock()

    def get_desktop_state(self) -> dict:
        return {
            "desktop": self.desktop,
            "session_id": self.live_session_id,
            "user_present": self.user_present,
        }

    def set_managed_state(self, mode: str, session_id: int) -> None:
        with self._lock:
            self.mode = mode
            self.managed_session_id = session_id
        logger.info("managed state: mode=%s session=%s", mode, session_id)

    def banner_should_show(self) -> bool:
        return self.mode != "none" and self.desktop == "Winlogon"


def run(stop_event) -> None:
    state = AgentState()

    ipc_thread = threading.Thread(
        target=ipc.serve, args=(state, stop_event), daemon=True, name="secure-agent-ipc")
    ipc_thread.start()
    logger.info("secure agent started")

    banner = None
    try:
        from client.secure_agent import banner as banner_mod  # Task 6
        banner = banner_mod.Banner()
    except Exception:
        logger.warning("banner unavailable; running headless", exc_info=True)

    prev_desktop = None
    while not stop_event.is_set():
        live = desktop.get_desktop_state()
        if live["desktop"] != prev_desktop:
            logger.info("input desktop -> %s (session=%s, user_present=%s)",
                        live["desktop"], live["session_id"], live["user_present"])
            prev_desktop = live["desktop"]
        state.desktop = live["desktop"]
        state.live_session_id = live["session_id"]
        state.user_present = live["user_present"]
        if banner is not None:
            try:
                banner.set_visible(state.banner_should_show())
            except Exception:
                logger.exception("banner update failed")
        time.sleep(_POLL_INTERVAL_SEC)

    if banner is not None:
        try:
            banner.destroy()
        except Exception:
            logger.error("banner destroy failed", exc_info=True)
    logger.info("secure agent stopped")
