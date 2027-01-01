"""Deterministic per-device adaptive routing for screen broadcast."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


_ACTIONS = frozenset(("hold", "demote", "probe_primary"))
_PRIMARY_QUEUE_LIMIT = 6
_MAX_FRAME_AGE_MS = 1500.0
_EXPECTED_SAMPLE_SECONDS = 2.0
_MAX_CONSECUTIVE_SAMPLE_GAP = _EXPECTED_SAMPLE_SECONDS * 1.75
_MIN_DISTINCT_SAMPLE_GAP = _EXPECTED_SAMPLE_SECONDS * 0.5
_BAD_WINDOWS_TO_DEMOTE = 3
_RECOVERY_SECONDS = 15.0
_ROUTE_COOLDOWN_SECONDS = 10.0


@dataclass(frozen=True)
class AdaptiveDecision:
    action: str
    reason: str = ""

    def __post_init__(self) -> None:
        if self.action not in _ACTIONS:
            raise ValueError(f"invalid adaptive action: {self.action}")


@dataclass(frozen=True)
class HealthSample:
    received_fps: Optional[float] = None
    displayed_fps: Optional[float] = None
    queue_depth: Optional[int] = None
    frame_age_ms: Optional[float] = None
    renderer_error: str = ""
    terminal_renderer_failure: bool = False
    primary_capable: bool = False
    primary_ready: bool = False
    static_mode: bool = False


class DeviceAdaptiveController:
    """Hysteresis state for exactly one receiver route."""

    def __init__(
        self,
        primary_target_fps: int,
        compat_target_fps: int,
        now: float,
        route: str = "primary",
    ) -> None:
        if route not in ("primary", "primary_probe", "compat"):
            raise ValueError(f"invalid adaptive route: {route}")
        self.primary_target_fps = max(1, int(primary_target_fps))
        self.compat_target_fps = max(1, int(compat_target_fps))
        self.route = route
        self._bad_windows = 0
        self._last_sample_at: Optional[float] = None
        self._last_transition_at = float(now)
        self._healthy_since: Optional[float] = (
            float(now) if route == "compat" else None
        )

    def observe(self, sample: HealthSample, now: float) -> AdaptiveDecision:
        observed_at = float(now)
        if self.route == "compat":
            return self._observe_compat(sample, observed_at)
        return self._observe_primary(sample, observed_at)

    def _observe_primary(
        self, sample: HealthSample, now: float,
    ) -> AdaptiveDecision:
        reason = self._bad_reason(sample, self.primary_target_fps, primary=True)
        if sample.terminal_renderer_failure:
            return self._demote(now, sample.renderer_error or "renderer_terminal_failure")
        if not reason:
            self._bad_windows = 0
            self._last_sample_at = now
            return AdaptiveDecision("hold", "healthy")

        if (
            self._last_sample_at is not None
            and now - self._last_sample_at < _MIN_DISTINCT_SAMPLE_GAP
        ):
            return AdaptiveDecision("hold", reason)

        if (
            self._last_sample_at is None
            or now - self._last_sample_at > _MAX_CONSECUTIVE_SAMPLE_GAP
        ):
            self._bad_windows = 1
        else:
            self._bad_windows += 1
        self._last_sample_at = now
        if self._bad_windows < _BAD_WINDOWS_TO_DEMOTE:
            return AdaptiveDecision("hold", reason)
        return self._demote(now, reason)

    def _observe_compat(
        self, sample: HealthSample, now: float,
    ) -> AdaptiveDecision:
        reason = self._bad_reason(sample, self.compat_target_fps, primary=False)
        has_rate_signal = (
            sample.received_fps is not None or sample.displayed_fps is not None
        )
        if reason or not has_rate_signal:
            self._healthy_since = now
            return AdaptiveDecision("hold", reason or "telemetry_unknown")
        if self._healthy_since is None:
            self._healthy_since = now
        healthy_for = max(0.0, now - self._healthy_since)
        since_transition = max(0.0, now - self._last_transition_at)
        if not (sample.primary_capable and sample.primary_ready):
            return AdaptiveDecision("hold", "primary_not_ready")
        if healthy_for < _RECOVERY_SECONDS:
            return AdaptiveDecision("hold", "recovery_observing")
        if since_transition < _ROUTE_COOLDOWN_SECONDS:
            return AdaptiveDecision("hold", "route_cooldown")
        self.route = "primary_probe"
        self._last_transition_at = now
        self._healthy_since = None
        self._bad_windows = 0
        return AdaptiveDecision("probe_primary", "recovery_probe")

    def _demote(self, now: float, reason: str) -> AdaptiveDecision:
        self.route = "compat"
        self._last_transition_at = now
        self._healthy_since = now
        self._bad_windows = 0
        return AdaptiveDecision("demote", reason)

    @staticmethod
    def _bad_reason(
        sample: HealthSample, target_fps: int, *, primary: bool,
    ) -> str:
        if sample.renderer_error:
            return sample.renderer_error
        if primary and sample.queue_depth is not None and sample.queue_depth >= _PRIMARY_QUEUE_LIMIT:
            return "send_backlog"
        if sample.static_mode:
            return ""
        effective_target = max(1, int(target_fps))
        # A 2-second rate window quantizes discrete frames in 0.5 fps steps; at
        # low target fps (1-4 fps), one frame falling across the window boundary
        # would otherwise trip a flat 0.8 * target_fps threshold.
        threshold = (
            max(0.1, float(effective_target) * 0.8 - (1.0 / _EXPECTED_SAMPLE_SECONDS))
            if effective_target < 5
            else float(effective_target) * 0.8
        )
        max_frame_age_ms = max(_MAX_FRAME_AGE_MS, 2500.0 / effective_target)
        if sample.displayed_fps is not None and sample.displayed_fps < threshold:
            return "display_fps_low"
        if sample.received_fps is not None and sample.received_fps < threshold:
            return "receive_fps_low"
        if sample.frame_age_ms is not None and sample.frame_age_ms > max_frame_age_ms:
            return "frame_stale"
        return ""
