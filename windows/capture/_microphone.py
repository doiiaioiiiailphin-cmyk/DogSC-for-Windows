"""Bounded read-only rolling PCM channel for an explicitly enabled prompter."""
from __future__ import annotations

from collections import deque
from threading import Lock


class MicrophoneWindow:
    """The recording writer owns the arrays. Subscribers never touch the endpoint."""
    def __init__(self):
        self._lock = Lock()
        self._parts = deque()
        self._rate = self._length = self._total = self._epoch = 0
        self.closed = False

    def _clear(self):
        self._parts.clear()
        self._length = self._total = 0
        self._epoch += 1

    def reset(self):
        with self._lock:
            self._clear()

    def close(self):
        with self._lock:
            self.closed = True
            self._clear()

    @property
    def epoch(self):
        with self._lock:
            return self._epoch

    def offer(self, rate, samples):
        if self.closed or not len(samples):
            return
        with self._lock:
            if self.closed:
                return
            if self._rate != rate:
                self._rate = rate
                self._clear()
            self._parts.append(samples)
            self._length += len(samples)
            self._total += len(samples)
            while self._length > rate*5 and len(self._parts)>1:
                self._length -= len(self._parts.popleft())

    def snapshot(self, seen=None):
        """Return immutable references. All expensive conversions happen outside the lock."""
        with self._lock:
            token = (self._epoch, self._total)
            if self.closed or self._length < self._rate*.90 or not self._parts:
                return None
            if seen is not None and seen[0] == self._epoch and self._total-seen[1] < self._rate*.75:
                return None
            return token, self._rate, tuple(self._parts)

