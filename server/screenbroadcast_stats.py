import collections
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
