"""Renderer boundary for the student screen-broadcast window.

Renderers own only their decoding/output resources.  The broadcast window,
input lock, fullscreen guard, toolbar, and recovery lifecycle stay with the
screen-broadcast module.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Callable, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class RendererStats:
    renderer: str
    hardware_active: bool
    received_fps: float
    displayed_fps: Optional[float]
    queue_depth: int
    error: str = ""


@runtime_checkable
class BroadcastRenderer(Protocol):
    def start(self, parent_hwnd: int, width: int, height: int) -> bool: ...

    def push_h264(self, header: dict, payload: bytes) -> bool: ...

    def set_paused(self, value: bool) -> None: ...

    def screenshot(self, path: str) -> bool: ...

    def close(self) -> None: ...

    def stats(self) -> RendererStats: ...


@dataclass(frozen=True)
class RendererFallbackDecision:
    required: bool
    renderer: str = "software_tk"
    reason: str = ""


class RendererManager:
    """Expose backend health without taking ownership of the broadcast window."""

    def __init__(self, renderer: BroadcastRenderer) -> None:
        self._renderer = renderer

    @classmethod
    def start_renderer(
        cls,
        renderer_factory: Callable[[str], BroadcastRenderer],
        runtime_path: str,
        parent_hwnd: int,
        width: int,
        height: int,
    ) -> tuple[Optional["RendererManager"], str]:
        """Construct and start one backend, returning a stable failure reason."""
        manager = None
        try:
            manager = cls(renderer_factory(runtime_path))
            if manager.start(parent_hwnd, width, height):
                return manager, ""
            reason = manager.fallback_decision().reason or "renderer_start_failed"
        except Exception:
            reason = "renderer_prepare_failed"
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        return None, reason

    @property
    def hardware_ready(self) -> bool:
        stats = self._renderer.stats()
        return stats.hardware_active and not bool(stats.error)

    def start(self, parent_hwnd: int, width: int, height: int) -> bool:
        return self._renderer.start(parent_hwnd, width, height)

    def push_h264(self, header: dict, payload: bytes) -> bool:
        return self._renderer.push_h264(header, payload)

    def set_paused(self, value: bool) -> None:
        self._renderer.set_paused(value)

    def screenshot(self, path: str) -> bool:
        return self._renderer.screenshot(path)

    def stats(self) -> RendererStats:
        return self._renderer.stats()

    def fallback_decision(self) -> RendererFallbackDecision:
        stats = self._renderer.stats()
        if stats.error:
            return RendererFallbackDecision(required=True, reason=stats.error)
        return RendererFallbackDecision(required=False)

    def close(self) -> None:
        self._renderer.close()

    def close_async(self) -> threading.Thread:
        thread = threading.Thread(
            target=self.close,
            daemon=True,
            name="screenbroadcast-renderer-close",
        )
        thread.start()
        return thread

    def set_paused_async(
        self,
        value: bool,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> threading.Thread:
        def _set_paused() -> None:
            try:
                self.set_paused(value)
                reason = self.fallback_decision().reason
            except Exception:
                reason = "renderer_pause_failed"
            if reason and on_error is not None:
                on_error(reason)

        thread = threading.Thread(
            target=_set_paused,
            daemon=True,
            name="screenbroadcast-renderer-pause",
        )
        thread.start()
        return thread
