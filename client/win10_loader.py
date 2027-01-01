"""Self-drawn Windows 10-style five-dot loading indicator for Tk Canvas."""

from __future__ import annotations

import math
import time


_DOT_COUNT = 5
_ANIMATION_MS = 4500
_RESTART_GAP_MS = 180
_CYCLE_MS = _ANIMATION_MS + _RESTART_GAP_MS
_TIMING_UNITS = 12.0
_ENTRY_DURATION_UNITS = 1.35


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _line_y(x1: float, y1: float, x2: float, y2: float, x: float) -> float:
    return y1 if x1 == x2 else (x - x1) * (y2 - y1) / (x2 - x1) + y1


def _bezier_quadratic(p0: float, p1: float, p2: float, progress: float) -> float:
    inverse = 1.0 - progress
    return inverse * inverse * p0 + 2.0 * inverse * progress * p1 + progress * progress * p2


def _remap(value: float, start: float, end: float) -> float:
    return (value - start) / (end - start)


def win10_exit_timing(index: int) -> tuple[float, float]:
    """Return one dot's staggered but fixed-duration final rotation window."""
    if not 0 <= index < _DOT_COUNT:
        raise ValueError("dot index out of range")
    unit = 1.0 / _TIMING_UNITS
    exit_end = (9.0 + index * 0.75) * unit
    return exit_end - 2.0 * unit, exit_end


def win10_dot_progress(index: int, cycle_progress: float) -> float | None:
    """Return a dot's two-turn rotation progress, or ``None`` while hidden."""
    if not 0 <= index < _DOT_COUNT:
        raise ValueError("dot index out of range")
    input_value = _clamp(cycle_progress)
    unit = 1.0 / _TIMING_UNITS
    offset = index * 2.0 * unit / _DOT_COUNT
    exit_start, exit_end = win10_exit_timing(index)
    raw = (
        0.0,
        offset,
        offset + _ENTRY_DURATION_UNITS * unit,
        offset + 2.5 * unit,
        offset + 4.5 * unit,
        offset + 5.5 * unit,
        exit_start,
        exit_end,
    )
    actual = (
        0.0,
        0.0,
        (178 - index * 22) / 720.0,
        (202 - index * 16) / 720.0,
        0.5,
        (538 - index * 22) / 720.0,
        (562 - index * 16) / 720.0,
        1.0,
    )
    if input_value < raw[1] or input_value >= raw[7]:
        return None
    p1_2 = _line_y(raw[2], actual[2], raw[3], actual[3], raw[1])
    p1_4 = _line_y(raw[2], actual[2], raw[3], actual[3], raw[4])
    p1_5 = _line_y(raw[5], actual[5], raw[6], actual[6], raw[4])
    p1_7 = _line_y(raw[5], actual[5], raw[6], actual[6], raw[7])
    if input_value < raw[2]:
        return _bezier_quadratic(actual[1], p1_2, actual[2], _remap(input_value, raw[1], raw[2]))
    if input_value < raw[3]:
        return _line_y(raw[2], actual[2], raw[3], actual[3], input_value)
    if input_value < raw[4]:
        return _bezier_quadratic(actual[3], p1_4, actual[4], _remap(input_value, raw[3], raw[4]))
    if input_value < raw[5]:
        return _bezier_quadratic(actual[4], p1_5, actual[5], _remap(input_value, raw[4], raw[5]))
    if input_value < raw[6]:
        return _line_y(raw[5], actual[5], raw[6], actual[6], input_value)
    return _bezier_quadratic(actual[6], p1_7, actual[7], _remap(input_value, raw[6], raw[7]))


def _orbit_position(index: int, cycle_progress: float) -> tuple[float, float] | None:
    progress = win10_dot_progress(index, cycle_progress)
    if progress is None:
        return None
    angle = progress * 4.0 * math.pi
    return 0.5 - math.sin(angle) * 0.20, 0.5 + math.cos(angle) * 0.20


def win10_five_dot_states(elapsed_ms: int) -> list[tuple[float, float, float, float]]:
    """Return five normalized ``(x, y, radius, opacity)`` states."""
    cycle_elapsed_ms = max(0, elapsed_ms) % _CYCLE_MS
    if cycle_elapsed_ms >= _ANIMATION_MS:
        return [(0.5, 0.7, 0.025, 0.0)] * _DOT_COUNT
    cycle_progress = cycle_elapsed_ms / _ANIMATION_MS
    states = []
    for index in range(_DOT_COUNT):
        position = _orbit_position(index, cycle_progress)
        if position is None:
            states.append((0.5, 0.7, 0.025, 0.0))
        else:
            x, y = position
            states.append((_clamp(x), _clamp(y), 0.025, 1.0))
    return states


class Win10FiveDotLoadingIndicator:
    """Canvas-only renderer with a single UI-thread-owned Tk callback."""

    _TICK_MS = 16
    _TAG = "win10_five_dot_loader"

    def __init__(self, canvas, root) -> None:
        self._canvas = canvas
        self._root = root
        self._after_id = None
        self._visible = False
        self._started_at = 0.0

    @property
    def visible(self) -> bool:
        return self._visible

    def show(self) -> None:
        if self._visible:
            return
        self._visible = True
        self._started_at = time.perf_counter()
        self.redraw()
        self._schedule_tick()

    def hide(self) -> None:
        self._visible = False
        self._cancel_scheduled_tick()
        try:
            self._canvas.delete(self._TAG)
        except Exception:
            pass

    def start(self) -> None:
        self.show()

    def pause(self) -> None:
        self.hide()

    def reset(self) -> None:
        self._started_at = time.perf_counter()
        if self._visible:
            self.redraw()

    def destroy(self) -> None:
        self.hide()

    def redraw(self) -> None:
        if not self._visible:
            return
        try:
            width = max(1, int(self._canvas.winfo_width()))
            height = max(1, int(self._canvas.winfo_height()))
            render_side = min(width, height, 240.0)
            self._canvas.delete(self._TAG)
            for x, y, normalized_radius, opacity in win10_five_dot_states(self._elapsed_ms()):
                if opacity <= 0.0:
                    continue
                radius = max(3.0, render_side * normalized_radius)
                center_x = width / 2.0 + (x - 0.5) * render_side
                center_y = height / 2.0 + (y - 0.5) * render_side
                self._canvas.create_oval(
                    center_x - radius, center_y - radius,
                    center_x + radius, center_y + radius,
                    fill="#ffffff", outline="", tags=(self._TAG,),
                )
        except Exception:
            pass

    def _elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._started_at) * 1000)

    def _schedule_tick(self) -> None:
        if self._visible and self._after_id is None:
            self._after_id = self._root.after(self._TICK_MS, self._tick)

    def _cancel_scheduled_tick(self) -> None:
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _tick(self) -> None:
        self._after_id = None
        if not self._visible:
            return
        self.redraw()
        self._schedule_tick()
