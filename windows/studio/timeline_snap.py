"""EditorTimelineMagneticSnap in output seconds. A gesture owns one frozen target list."""
from __future__ import annotations

from bisect import bisect_left
from math import isfinite


class MagneticSnap:
    def __init__(self):
        self.reset()

    def reset(self):
        self.targets = None
        self.suppressed = set()
        self.release()

    def release(self):
        self.target = None
        self.offset = 0.

    def validate(self, edges):
        if self.target is not None and not any(abs(t - self.target) < .0001 for t in edges):
            self.release()

    def resolve(self, proposed, offsets, initial, pps, bypass, candidates):
        if not isfinite(proposed) or pps <= 0:
            return proposed
        capture, escape = 7 / pps, 14 / pps
        if self.targets is None:
            self.targets = sorted({t for t in candidates() if isfinite(t)})
            self.suppressed = {t for t in self.targets if any(abs(t - value) < .00001 for value in initial)}
        self.suppressed = {t for t in self.suppressed if any(abs(proposed + v - t) <= escape for v in offsets)}
        if bypass:
            self.release()
            return proposed
        best = None
        for offset in offsets:
            pos = proposed + offset
            lower = bisect_left(self.targets, pos)
            for step in (-1, 1):
                index = lower - 1 if step == -1 else lower
                while 0 <= index < len(self.targets):
                    point = self.targets[index]
                    index += step
                    distance = abs(point - pos)
                    if distance > capture or best and distance >= best[0]:
                        break
                    if point in self.suppressed:
                        continue
                    if initial:
                        diff = point - (initial[0] + offset)
                        if .00001 < abs(diff) <= capture and diff * (proposed - initial[0]) <= 0:
                            continue
                    best = distance, point, offset
                    break
        if self.target is not None and self.offset in offsets:
            held = abs(proposed + self.offset - self.target)
            if held <= escape and not (best and best[0] < held and
                                       (best[0] < .5 / pps or best[0] + 2 / pps < held)):
                return self.target - self.offset
        if not best:
            self.release()
            return proposed
        _, self.target, self.offset = best
        return self.target - self.offset

