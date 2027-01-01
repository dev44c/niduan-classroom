"""Prediction-safe per-device screen-broadcast send pumps."""
from __future__ import annotations

import asyncio
import inspect
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Deque, Optional

from .screenbroadcast_routing import DeviceRouteState
from .screenbroadcast_stats import SlidingRate


PRIMARY_MAX_FRAMES = 6
PRIMARY_MAX_AGE_SEC = 0.100
SEND_TIMEOUT_SEC = 0.300
SHUTDOWN_TIMEOUT_SEC = 1.500
UNHEALTHY_THRESHOLD = 5

_WAKE = object()
_STOP = object()


class SendResult(Enum):
    SENT = "sent"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class QueuedFrame:
    data: Any
    received_at: float


@dataclass(frozen=True)
class PumpStats:
    sent_fps: float
    dropped: int
    queue_depth: int
    last_send_ms: float
    route: str
    unhealthy: bool


@dataclass(frozen=True)
class _RouteSendToken:
    route_state: DeviceRouteState
    route_generation: int
    pump_identity: object


def _binary_parts(frame: Any) -> Optional[tuple[dict, bytes]]:
    if (
        isinstance(frame, tuple)
        and len(frame) == 3
        and frame[0] == "__binary__"
        and isinstance(frame[1], dict)
    ):
        return frame[1], frame[2]
    return None


def _frame_stream(frame: Any) -> str:
    binary = _binary_parts(frame)
    if binary is not None:
        header, _payload = binary
        codec = str(header.get("codec", "") or "").lower()
        if header.get("stream_id") == "compat":
            return "compat"
        if header.get("stream_id") == "primary":
            return "primary"
        if codec in ("h264", "vp8"):
            return "primary"
        return "compat"
    if isinstance(frame, dict):
        codec = str(frame.get("codec", "") or "").lower()
        stream_id = frame.get("stream_id")
        if stream_id == "primary" and codec in ("h264", "vp8"):
            return "primary"
    return "compat"


def _is_primary_key(frame: Any) -> bool:
    binary = _binary_parts(frame)
    return bool(binary is not None and binary[0].get("key"))


def _is_independent_compat(frame: Any) -> bool:
    """Conservatively accept only frames that decode without prior state."""
    binary = _binary_parts(frame)
    if binary is not None:
        header, _payload = binary
        codec = str(header.get("codec", "") or "").lower()
        if codec in ("h264", "vp8"):
            return header.get("stream_id") == "compat" and bool(header.get("key"))
        return bool(header.get("key") or header.get("full"))
    if not isinstance(frame, dict):
        return False
    if frame.get("image_base64"):
        return True
    if frame.get("frame_v2"):
        return bool(frame.get("key") or frame.get("full"))
    return bool(frame.get("key") or frame.get("full"))


def _binary_tile_map(header: dict, payload: bytes) -> Optional[dict[int, bytes]]:
    if str(header.get("codec", "") or "").lower() != "mjpeg_tiles":
        return None
    tiles = header.get("tiles")
    if not isinstance(tiles, list):
        return None
    raw = bytes(payload)
    offset = 0
    result: dict[int, bytes] = {}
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


def _same_binary_tile_surface(left: dict, right: dict) -> bool:
    try:
        return bool(
            str(left.get("codec", "") or "").lower() == "mjpeg_tiles"
            and str(right.get("codec", "") or "").lower() == "mjpeg_tiles"
            and left.get("stream_id", "compat") == right.get("stream_id", "compat")
            and left.get("session_id", "") == right.get("session_id", "")
            and int(left.get("w", left.get("width", 0)) or 0)
            == int(right.get("w", right.get("width", 0)) or 0)
            and int(left.get("h", left.get("height", 0)) or 0)
            == int(right.get("h", right.get("height", 0)) or 0)
            and list(left.get("grid") or []) == list(right.get("grid") or [])
        )
    except (TypeError, ValueError):
        return False


def _merge_binary_compat(previous: Any, current: Any) -> Optional[Any]:
    previous_parts = _binary_parts(previous)
    current_parts = _binary_parts(current)
    if previous_parts is None or current_parts is None:
        return None
    previous_header, previous_payload = previous_parts
    current_header, current_payload = current_parts
    if not _same_binary_tile_surface(previous_header, current_header):
        return None
    previous_tiles = _binary_tile_map(previous_header, previous_payload)
    current_tiles = _binary_tile_map(current_header, current_payload)
    if previous_tiles is None or current_tiles is None:
        return None

    # A newer full frame supersedes every queued compatibility update.  For a
    # delta, retain every previously queued tile and overwrite only the tiles
    # changed again by the newer frame.  The queue therefore remains one item
    # without losing parts of the screen when the network sender is busy.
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


def _merge_json_compat(previous: Any, current: Any) -> Optional[Any]:
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return None
    try:
        same_surface = bool(
            previous.get("frame_v2")
            and current.get("frame_v2")
            and int(previous.get("width", 0) or 0) == int(current.get("width", 0) or 0)
            and int(previous.get("height", 0) or 0) == int(current.get("height", 0) or 0)
            and list(previous.get("grid") or []) == list(current.get("grid") or [])
            and previous.get("session_id", "") == current.get("session_id", "")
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


def _merge_compat_frames(previous: Any, current: Any) -> Optional[Any]:
    merged = _merge_binary_compat(previous, current)
    if merged is not None:
        return merged
    return _merge_json_compat(previous, current)


class _QueueView:
    """Compatibility view for legacy router tests while queues stay separate."""

    def __init__(self, pump: "DevicePump") -> None:
        self._pump = pump

    def qsize(self) -> int:
        return len(self._pump._primary) + len(self._pump._compat)

    def empty(self) -> bool:
        return self.qsize() == 0

    def full(self) -> bool:
        if self._pump.route_state.route == "compat":
            return len(self._pump._compat) >= 1
        return len(self._pump._primary) >= PRIMARY_MAX_FRAMES

    def get_nowait(self) -> Any:
        queued = self._pump._pop_for_route(allow_fallback=True)
        if queued is None:
            raise asyncio.QueueEmpty
        return queued.data


class DevicePump:
    """One device, one sender task, with route-specific queue semantics."""

    def __init__(
        self,
        device_id: str,
        send_binary: Callable[[str, dict, bytes], Any],
        send_json: Callable[[str, Any], Any],
        on_degrade: Callable[[str, str], Any],
        request_keyframe: Callable[[str], Any],
        clock: Callable[[], float],
        *,
        route_state: Optional[DeviceRouteState] = None,
    ) -> None:
        self.device_id = device_id
        self._send_binary = send_binary
        self._send_json = send_json
        self._on_degrade = on_degrade
        self._request_keyframe = request_keyframe
        self._clock = clock
        self.route_state = route_state or DeviceRouteState(
            "compat", "pump_default", float(clock()),
        )
        self.route_generation = 0
        self._pump_identity = object()
        self._primary: Deque[QueuedFrame] = deque()
        self._compat: Deque[QueuedFrame] = deque(maxlen=1)
        self._compat_chain_open = False
        self._signals: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._queue = _QueueView(self)
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._primary_age_handle: Optional[asyncio.Handle] = None
        self.fail_streak = 0
        self.unhealthy = False
        self.sent_ok = 0
        self.dropped = 0
        self.skipped = 0
        self.last_send_ms = 0.0
        self.send_rate = SlidingRate()
        self.supports_v2 = False
        self.supports_v3 = False
        self.supports_bin_tiles = False

    @property
    def await_key(self) -> bool:
        return self.route_state.awaiting_primary_key

    @await_key.setter
    def await_key(self, value: bool) -> None:
        self.route_state.awaiting_primary_key = bool(value)

    @property
    def stats(self) -> PumpStats:
        return PumpStats(
            sent_fps=self.send_rate.snapshot(),
            dropped=self.dropped,
            queue_depth=len(self._primary) + len(self._compat),
            last_send_ms=self.last_send_ms,
            route=self.route_state.route,
            unhealthy=self.unhealthy,
        )

    def snapshot(self) -> PumpStats:
        return self.stats

    def bind_route_state(self, route_state: DeviceRouteState) -> None:
        self.route_generation += 1
        self.route_state = route_state
        self._primary.clear()
        self._compat.clear()
        self._compat_chain_open = False
        self._cancel_primary_age_timer()
        self._reset_route_stats()
        self._sync_route()
        self._wake()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(
                self._run(), name=f"sb-pump-{self.device_id}",
            )

    def submit(self, frame: Any) -> None:
        if self._stopping:
            return
        queued = frame if isinstance(frame, QueuedFrame) else QueuedFrame(
            frame, float(self._clock()),
        )
        self._sync_route()
        if _frame_stream(queued.data) == "primary":
            self.submit_primary(queued)
        else:
            self.submit_compat(queued)

    def submit_primary(self, frame: QueuedFrame) -> None:
        route = self.route_state
        if route.route == "compat":
            self.dropped += 1
            return
        is_key = _is_primary_key(frame.data)
        if route.awaiting_primary_key:
            if not is_key:
                self.dropped += 1
                return
            # Promotion begins a new prediction chain. No queued delta from the
            # previous route generation may cross the IDR boundary.
            self.dropped += len(self._primary)
            self._primary.clear()
            self._compat.clear()
            route.route = "primary"
            route.reason = "primary_key_received"
            route.changed_at = float(self._clock())
            route.awaiting_primary_key = False

        if (
            len(self._primary) >= PRIMARY_MAX_FRAMES
            or (
                self._primary
                and frame.received_at - self._primary[0].received_at
                > PRIMARY_MAX_AGE_SEC
            )
        ):
            self.dropped += len(self._primary) + 1
            self._primary.clear()
            self._degrade("send_backlog")
            return
        self._primary.append(frame)
        self._arm_primary_age_timer()
        self._wake()

    def submit_compat(self, frame: QueuedFrame) -> None:
        independent = _is_independent_compat(frame.data)
        if independent:
            self._compat_chain_open = True
        elif not self._compat_chain_open:
            self.dropped += 1
            self._invoke(self._request_keyframe, "compat_base_missing")
            return
        if self._compat:
            previous = self._compat[0]
            if independent:
                merged = frame.data
            else:
                merged = _merge_compat_frames(previous.data, frame.data)
            if merged is None:
                self.dropped += len(self._compat) + 1
                self._compat.clear()
                self._compat_chain_open = False
                self._invoke(self._request_keyframe, "compat_chain_reset")
                return
            self.dropped += 1
            self._compat.clear()
            frame = QueuedFrame(merged, frame.received_at)
        self._compat.append(frame)
        self._wake()

    async def stop(self) -> None:
        self._stopping = True
        self._cancel_primary_age_timer()
        self._primary.clear()
        self._compat.clear()
        self._compat_chain_open = False
        self._signal(_STOP)
        task = self._task
        if task is None:
            return
        try:
            await asyncio.wait_for(
                asyncio.shield(task), timeout=SHUTDOWN_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except asyncio.CancelledError:
            task.cancel()
            raise
        except Exception:
            pass

    async def _run(self) -> None:
        while True:
            signal = await self._signals.get()
            if signal is _STOP or self._stopping:
                return
            while not self._stopping:
                queued = self._pop_for_route()
                if queued is None:
                    break
                stream = _frame_stream(queued.data)
                token = _RouteSendToken(
                    route_state=self.route_state,
                    route_generation=self.route_generation,
                    pump_identity=self._pump_identity,
                )
                await self._send_one(queued.data, stream, token)

    async def _send_one(
        self, frame: Any, stream: str, token: _RouteSendToken,
    ) -> None:
        t0 = float(self._clock())
        outcome = SendResult.FAILED
        try:
            binary = _binary_parts(frame)
            if binary is not None:
                header, payload = binary
                codec = str(header.get("codec", "") or "").lower()
                if codec in ("h264", "vp8") and not self.supports_v3:
                    outcome = SendResult.SKIPPED
                elif codec not in ("h264", "vp8") and not self.supports_bin_tiles:
                    outcome = SendResult.SKIPPED
                else:
                    result = await asyncio.wait_for(
                        self._send_binary(self.device_id, header, payload),
                        timeout=SEND_TIMEOUT_SEC,
                    )
                    outcome = self._normalize_send_result(result)
            else:
                result = await asyncio.wait_for(
                    self._send_json(self.device_id, frame),
                    timeout=SEND_TIMEOUT_SEC,
                )
                outcome = self._normalize_send_result(result)
        except asyncio.CancelledError:
            raise
        except Exception:
            outcome = SendResult.FAILED
        finally:
            elapsed_ms = max(0.0, (float(self._clock()) - t0) * 1000.0)
        if not self._matches_route_send_token(token):
            return
        if outcome is SendResult.SENT:
            self.last_send_ms = elapsed_ms
        self._record_result(outcome)
        if stream == "primary" and outcome is SendResult.FAILED:
            self._degrade("send_timeout")
        elif stream == "compat" and outcome is not SendResult.SENT:
            self.dropped += len(self._compat)
            self._compat.clear()
            self._compat_chain_open = False
            self._invoke(self._request_keyframe, "compat_send_failed")

    @staticmethod
    def _normalize_send_result(result: Any) -> SendResult:
        if isinstance(result, SendResult):
            return result
        return SendResult.SENT if bool(result) else SendResult.FAILED

    def _matches_route_send_token(self, token: _RouteSendToken) -> bool:
        return bool(
            token.pump_identity is self._pump_identity
            and token.route_state is self.route_state
            and token.route_generation == self.route_generation
        )

    def _pop_for_route(self, *, allow_fallback: bool = False) -> Optional[QueuedFrame]:
        self._sync_route()
        route = self.route_state
        if route.route == "compat" or route.awaiting_primary_key:
            if self._compat:
                return self._compat.popleft()
            if not allow_fallback:
                return None
        if self._primary:
            queued = self._primary.popleft()
            self._arm_primary_age_timer()
            return queued
        if allow_fallback and self._compat:
            return self._compat.popleft()
        return None

    def _sync_route(self) -> None:
        if self.route_state.route == "compat" and self._primary:
            self.dropped += len(self._primary)
            self._primary.clear()
            self._cancel_primary_age_timer()

    def _degrade(self, reason: str) -> None:
        route = self.route_state
        if route.route == "compat":
            return
        route.route = "compat"
        route.reason = reason
        route.changed_at = float(self._clock())
        route.awaiting_primary_key = False
        self.dropped += len(self._primary)
        self._primary.clear()
        self._cancel_primary_age_timer()
        self.unhealthy = True
        self._invoke(self._on_degrade, self.device_id, reason)
        self._invoke(self._request_keyframe, reason)
        self._wake()

    def _record_result(self, outcome: SendResult) -> None:
        if outcome is SendResult.SENT:
            self.sent_ok += 1
            self.send_rate.mark()
            self.fail_streak = 0
            self.unhealthy = False
            return
        if outcome is SendResult.SKIPPED:
            self.skipped += 1
            self.dropped += 1
            return
        self.fail_streak += 1
        if self.fail_streak >= UNHEALTHY_THRESHOLD:
            self.unhealthy = True

    def _reset_route_stats(self) -> None:
        self.fail_streak = 0
        self.unhealthy = False
        self.sent_ok = 0
        self.dropped = 0
        self.skipped = 0
        self.last_send_ms = 0.0
        self.send_rate = SlidingRate()

    def _arm_primary_age_timer(self) -> None:
        self._cancel_primary_age_timer()
        if not self._primary or self.route_state.route == "compat":
            return
        delay = max(
            0.0,
            self._primary[0].received_at
            + PRIMARY_MAX_AGE_SEC
            - float(self._clock()),
        )
        try:
            self._primary_age_handle = asyncio.get_running_loop().call_later(
                delay, self._expire_primary_queue,
            )
        except RuntimeError:
            self._primary_age_handle = None

    def _expire_primary_queue(self) -> None:
        self._primary_age_handle = None
        if not self._primary or self.route_state.route == "compat":
            return
        age = float(self._clock()) - self._primary[0].received_at
        if age >= PRIMARY_MAX_AGE_SEC:
            self._degrade("send_backlog")
        else:
            self._arm_primary_age_timer()

    def _cancel_primary_age_timer(self) -> None:
        if self._primary_age_handle is not None:
            self._primary_age_handle.cancel()
            self._primary_age_handle = None

    def _wake(self) -> None:
        self._signal(_WAKE)

    def _signal(self, signal: object) -> None:
        if self._signals.full():
            if signal is not _STOP:
                return
            try:
                self._signals.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._signals.put_nowait(signal)
        except asyncio.QueueFull:
            pass

    @staticmethod
    def _invoke(callback: Callable[..., Any], *args: Any) -> None:
        try:
            result = callback(*args)
            if inspect.isawaitable(result):
                asyncio.get_running_loop().create_task(result)
        except Exception:
            return
