"""The one timeline used by WGC, WASAPI, camera, mouse, progress and stop."""
from __future__ import annotations

from bisect import bisect_right
from threading import RLock
from time import perf_counter_ns

TICKS = 10_000_000  # 100 ns, the unit used by Windows Graphics Capture and WASAPI


def ticks() -> int:
    # CPython 3.11+ on Windows uses QueryPerformanceCounter for perf_counter.
    return perf_counter_ns() // 100


class Timeline:
    """Translate wall-clock intervals to a contiguous media timeline.

    Accumulated pause duration alone is insufficient. Audio already queued by
    WASAPI when a user hits pause may cross either edge after the UI resumes.
    """
    def __init__(self):
        self._lock = RLock()
        self._starts: list[int] = []
        self._ends: list[int] = []
        self._offsets: list[int] = []
        self._stopped = False

    def start(self, at: int | None = None):
        with self._lock:
            if self._starts or self._stopped:
                raise RuntimeError("录制时钟已启动。")
            self._starts.append(ticks() if at is None else at)
            self._offsets.append(0)

    def pause(self, at: int | None = None):
        with self._lock:
            if self._stopped or len(self._starts) == len(self._ends):
                return
            self._ends.append(max(self._starts[-1], ticks() if at is None else at))

    def resume(self, at: int | None = None):
        with self._lock:
            if self._stopped or not self._starts or len(self._starts) != len(self._ends):
                return
            self._offsets.append(self._offsets[-1] + self._ends[-1] - self._starts[-1])
            self._starts.append(max(self._ends[-1], ticks() if at is None else at))

    def stop(self, at: int | None = None):
        with self._lock:
            self.pause(at)
            self._stopped = True

    def snapshot(self) -> tuple[int, int | None]:
        """Return current logical ticks and the current unpaused start, if active."""
        with self._lock:
            if not self._starts:
                return 0, None
            recording = len(self._starts) > len(self._ends)
            end = ticks() if recording else self._ends[-1]
            return (self._offsets[-1] + max(0, end - self._starts[-1]),
                    self._starts[-1] if recording else None)

    def slices(self, first: int, last: int) -> list[tuple[int, int, int]]:
        """Intersect [first,last) with recorded intervals, returning (start,end,PTS)."""
        with self._lock:
            pos = max(0, bisect_right(self._starts, first) - 1)
            result = []
            while pos < len(self._starts) and self._starts[pos] < last:
                wall = self._starts[pos]
                a = max(first, wall)
                b = min(last, self._ends[pos]) if pos < len(self._ends) else last
                if b > a:
                    result.append((a, b, self._offsets[pos] + a - wall))
                pos += 1
            return result

    @property
    def elapsed(self) -> float:
        return self.snapshot()[0] / TICKS
