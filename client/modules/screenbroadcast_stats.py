import collections
import math
import threading
import time


class SlidingRate:
    """Bounded monotonic event counter expressed as events per second."""

    def __init__(self, window_seconds: float = 2.0):
        self.window_seconds = float(window_seconds)
        self._samples = collections.deque()

    def _trim(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def mark(self, count: int = 1, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        self._samples.append((ts, int(count)))
        self._trim(ts)

    def snapshot(self, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else float(now)
        self._trim(ts)
        return sum(count for _, count in self._samples) / self.window_seconds


class SlidingGapP95:
    """Bounded, monotonic P95 of gaps between truthfully displayed frames."""

    def __init__(self, window_seconds: float = 2.0):
        self.window_seconds = float(window_seconds)
        self._samples = collections.deque()
        self._last_mark = None
        self._lock = threading.Lock()

    def _trim(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def mark(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            previous = self._last_mark
            self._last_mark = ts
            self._trim(ts)
            if previous is None or ts < previous:
                return
            self._samples.append((ts, (ts - previous) * 1000.0))

    def snapshot(self, now: float | None = None) -> float | None:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            self._trim(ts)
            if not self._samples:
                return None
            ordered = sorted(value for _, value in self._samples)
        rank = max(0, math.ceil(0.95 * len(ordered)) - 1)
        return ordered[rank]
