"""Per-device receiver capability, route, and source-demand model."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


_ROUTES = frozenset(("primary_probe", "primary", "compat"))
_SOURCE_STREAM_MODES = frozenset(("primary_preferred", "compat_only"))


def normalize_source_stream_mode(value: Any) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in _SOURCE_STREAM_MODES else "primary_preferred"


def expected_source_stream(value: Any) -> str:
    return "compat" if normalize_source_stream_mode(value) == "compat_only" else "primary"


@dataclass(frozen=True)
class ReceiverCapabilities:
    supports_binary: bool = False
    supports_h264_software: bool = False
    hardware_candidate: bool = False
    supports_bin_tiles: bool = False

    @classmethod
    def from_start_response(cls, data: Mapping[str, Any] | None):
        response = data or {}
        old_v3 = bool(response.get("supports_v3", False))
        return cls(
            supports_binary=bool(response.get("supports_binary", old_v3)),
            supports_h264_software=bool(
                response.get("supports_h264_software", old_v3)
            ),
            # A legacy supports_v3 bit proves only software H.264 support.
            hardware_candidate=bool(response.get("hardware_candidate", False)),
            supports_bin_tiles=bool(response.get("supports_bin_tiles", False)),
        )


@dataclass
class DeviceRouteState:
    route: str
    reason: str
    changed_at: float
    awaiting_primary_key: bool = False

    def __post_init__(self) -> None:
        if self.route not in _ROUTES:
            raise ValueError(f"invalid screen-broadcast route: {self.route}")


@dataclass(frozen=True)
class StreamDemand:
    compat_required: bool
    compat_fps: int
    compat_quality: int

    def as_payload(self, *, force_keyframe: bool) -> dict:
        return {
            "compat_required": self.compat_required,
            "compat_fps": self.compat_fps,
            "compat_quality": self.compat_quality,
            "force_keyframe": bool(force_keyframe),
        }


def choose_initial_route(capabilities: ReceiverCapabilities) -> str:
    if (
        capabilities.supports_binary
        and capabilities.supports_h264_software
        and capabilities.hardware_candidate
    ):
        return "primary_probe"
    if capabilities.supports_binary and capabilities.supports_h264_software:
        return "primary"
    return "compat"


def initial_route_state(
    capabilities: ReceiverCapabilities, *, now: float | None = None,
) -> DeviceRouteState:
    route = choose_initial_route(capabilities)
    return DeviceRouteState(
        route=route,
        reason=f"initial_{route}",
        changed_at=time.monotonic() if now is None else float(now),
    )


def apply_renderer_state(
    route: DeviceRouteState,
    event: Mapping[str, Any],
    *,
    now: float | None = None,
) -> bool:
    """Apply a current-session renderer event and report a route change."""
    state = str(event.get("state", "") or "")
    hardware_active = bool(event.get("hardware_active", False))
    target = route.route
    awaiting_primary_key = route.awaiting_primary_key

    if state == "active" and hardware_active:
        target = "primary"
        awaiting_primary_key = True
    elif state == "fallback":
        if bool(event.get("primary_ready", False)):
            # Losing mpv must not throw away a still-healthy software H.264
            # decoder. Keep the compact primary stream and let per-device
            # telemetry demote it later only if it is genuinely unhealthy.
            target = "primary"
            awaiting_primary_key = True
        else:
            target = "compat"
            awaiting_primary_key = False
    else:
        return False

    reason = str(event.get("reason", "") or state)
    if (
        target == route.route
        and awaiting_primary_key == route.awaiting_primary_key
        and reason == route.reason
    ):
        return False
    route.route = target
    route.reason = reason
    route.changed_at = time.monotonic() if now is None else float(now)
    route.awaiting_primary_key = awaiting_primary_key
    return True


def compute_stream_demand(
    effective_targets: Iterable[str],
    routes: Mapping[str, DeviceRouteState],
    *,
    compat_fps: int,
    compat_quality: int,
) -> StreamDemand:
    return StreamDemand(
        compat_required=any(
            routes.get(device_id) is None
            or routes[device_id].route == "compat"
            for device_id in effective_targets
        ),
        compat_fps=int(compat_fps),
        compat_quality=int(compat_quality),
    )


def normalize_stream_id(value: Any, *, codec: str) -> str:
    """Preserve valid IDs and give legacy frames a codec-safe default."""
    if value == "compat":
        return "compat"
    if value == "primary":
        return "primary"
    return "primary" if str(codec or "").lower() in ("h264", "vp8") else "compat"
