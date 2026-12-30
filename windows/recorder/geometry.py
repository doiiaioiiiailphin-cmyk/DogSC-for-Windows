"""Geometry in physical desktop pixels. Right and bottom are exclusive."""
from __future__ import annotations

from dataclasses import dataclass
from math import floor, ceil

RATIOS = (None, 16 / 9, 1., 9 / 16, 4 / 3)
MIN_SIZE = 64


def clamp(value, lower, upper):
    return min(upper, max(lower, value))


def even(value: float) -> int:
    return int(round(value / 2)) * 2


@dataclass(frozen=True, slots=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    @property
    def rect(self):
        return self.x, self.y, self.w, self.h

    @property
    def cx(self):
        return self.x + self.w // 2

    @property
    def cy(self):
        return self.y + self.h // 2

    def intersect(self, other: "Box"):
        left = max(self.x, other.x)
        top = max(self.y, other.y)
        return Box(left, top, max(0, min(self.right, other.right) - left),
                   max(0, min(self.bottom, other.bottom) - top))

    def move(self, dx: int, dy: int, bounds: "Box") -> "Box":
        return Box(clamp(self.x + dx, bounds.x, bounds.right - self.w),
                   clamp(self.y + dy, bounds.y, bounds.bottom - self.h), self.w, self.h)

    def resize(self, w: float, h: float, bounds: "Box", ratio=None, primary="width"):
        w, h = _size(w, h, bounds.w, bounds.h, ratio, primary)
        return Box(self.cx - w // 2, self.cy - h // 2, w, h).move(0, 0, bounds)

    def hit(self, x: int, y: int, tolerance: int):
        if not (self.x - tolerance <= x <= self.right + tolerance
                and self.y - tolerance <= y <= self.bottom + tolerance):
            return ""
        horizontal = "l" if abs(x - self.x) <= tolerance else "r" if abs(x - self.right) <= tolerance else ""
        vertical = "t" if abs(y - self.y) <= tolerance else "b" if abs(y - self.bottom) <= tolerance else ""
        return horizontal + vertical or "move"


def _size(width, height, max_width, max_height, ratio=None, primary="width"):
    mw = int(max_width) // 2 * 2
    mh = int(max_height) // 2 * 2
    if not ratio:
        return (clamp(even(width), MIN_SIZE, mw),
                clamp(even(height), MIN_SIZE, mh))
    desired_h = width / ratio if primary == "width" else height
    min_h = max(MIN_SIZE, MIN_SIZE / ratio)
    max_h = min(mh, mw / ratio)
    if max_h < min_h:
        return clamp(even(min_h * ratio), MIN_SIZE, mw), clamp(even(min_h), MIN_SIZE, mh)
    h = clamp(desired_h, min_h, max_h)
    return clamp(even(h * ratio), MIN_SIZE, mw), clamp(even(h), MIN_SIZE, mh)


def drag_box(bounds: Box, origin: tuple[int, int], point: tuple[int, int],
             base: Box | None, handle: str = "", ratio: float | None = None) -> Box:
    """Perform a constrained drag, anchoring a corner or an opposite edge midpoint."""
    x0, y0 = origin
    x, y = point
    if handle == "move" and base:
        return base.move(x - x0, y - y0, bounds)
    new_box = not handle or base is None
    if new_box:
        handle = ("l" if x < x0 else "r") + ("t" if y < y0 else "b")
        anchor_x, anchor_y = x0, y0
        width, height = abs(x - x0), abs(y - y0)
    else:
        anchor_x = base.right if "l" in handle else base.x if "r" in handle else base.cx
        anchor_y = base.bottom if "t" in handle else base.y if "b" in handle else base.cy
        width = base.w + ((x0 - x) if "l" in handle else (x - x0) if "r" in handle else 0)
        height = base.h + ((y0 - y) if "t" in handle else (y - y0) if "b" in handle else 0)
    changing_width = "l" in handle or "r" in handle
    changing_height = "t" in handle or "b" in handle
    max_width = (anchor_x - bounds.x if "l" in handle else bounds.right - anchor_x
                 if "r" in handle else 2 * min(anchor_x - bounds.x, bounds.right - anchor_x))
    max_height = (anchor_y - bounds.y if "t" in handle else bounds.bottom - anchor_y
                  if "b" in handle else 2 * min(anchor_y - bounds.y, bounds.bottom - anchor_y))
    # A press beside a screen edge still creates a minimum-size selectable area.
    min_width = ceil(max(64, 64 * ratio) / 2) * 2 if ratio else MIN_SIZE
    min_height = ceil(max(64, 64 / ratio) / 2) * 2 if ratio else MIN_SIZE
    max_width = min(bounds.w, max(min_width, max_width))
    max_height = min(bounds.h, max(min_height, max_height))
    primary = ("height" if not changing_width or
               (ratio and changing_height and height * ratio > width) else "width")
    w, h = _size(width, height, max_width, max_height, ratio, primary)
    x = anchor_x - w if "l" in handle else anchor_x if changing_width else anchor_x - w // 2
    y = anchor_y - h if "t" in handle else anchor_y if changing_height else anchor_y - h // 2
    return Box(x, y, w, h).move(0, 0, bounds)


@dataclass(frozen=True, slots=True)
class DisplayMapping:
    """Qt and Win32 monitor origins need not scale alike on a mixed-DPI desktop."""
    native: Box
    logical: Box

    @property
    def sx(self): return self.native.w / self.logical.w

    @property
    def sy(self): return self.native.h / self.logical.h

    def local_to_screen(self, x, y):
        return (self.native.x + round(x * self.sx),
                self.native.y + round(y * self.sy))

    def screen_to_local(self, rect: Box):
        return ((rect.x - self.native.x) / self.sx, (rect.y - self.native.y) / self.sy,
                rect.w / self.sx, rect.h / self.sy)
