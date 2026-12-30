"""DogSC v0.4.3 timeline geometry shared by drawing and pointer input.

Original definitions live in EditorTimelineView (ruler), EditorTimelineFilmstrip,
EditorTimelineOverview, EditorTimelineInteraction and EditorTimelineClipGeometry.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from PySide6.QtCore import QRectF

from .document import clamp


MAX_ZOOM = 4096.0
WAVE_BAND = 0.32
PICTURE_INSET = 5.0
CORNER = 6.0


def nearest(n):
    """Swift rounded() uses nearest with midpoint ties away from zero."""
    return math.floor(n + .5) if n >= 0 else math.ceil(n - .5)


def ruler_label(t):
    minutes, partial = divmod(max(nearest(t * 100), 0), 6000)
    seconds, fraction = divmod(partial, 100)
    return f"{minutes:02}:{seconds:02}" + (f".{fraction:02}" if fraction else "")


def ruler_layers(duration, width):
    if not (math.isfinite(width) and width > 0 and math.isfinite(duration) and duration > 0):
        return []
    raw = duration / max(width / 128, 1)
    magnitude = 10 ** math.floor(math.log10(max(raw, 1e-4)))
    nice = next(v for v in (1, 2, 5, 10) if raw <= v * magnitude)
    coarse = nice * magnitude
    fine = {1: .5, 2: 1, 5: 2, 10: 5}[nice] * magnitude
    level = clamp(math.log(coarse / max(raw, fine)) / math.log(coarse / fine), 0, 1)
    if level <= .001:
        return [(coarse, 1.)]
    if level >= .999:
        return [(fine, 1.)]
    return [(coarse, 1-level), (fine, level)]


def ticks(major, duration, start, end):
    minor = major / 2
    first = max(0, math.floor(start / minor) - 1)
    last = min(math.floor(duration / minor), math.ceil(end / minor) + 1)
    for index in range(first, last + 1):
        yield min(index * minor, duration), index % 2 == 0


def duration_label(t):
    if t < 10:
        return f"{t:.1f}s"
    if t < 60:
        return f"{nearest(t)}s"
    minutes, seconds = divmod(nearest(t), 60)
    return f"{minutes}:{seconds:02}"


def face(frame):
    inset = min(1., max(0., (frame.width() - 1.) / 2))
    return frame.adjusted(inset, 0., -inset, 0.)


def film_tiles(width, height, aspect, source_start, length, left, right, inserted=False):
    """Yield only the visible cells of DogSC's nested 600-tick source grid."""
    if width <= 0 or height <= 0 or right <= 0 or left >= width:
        return
    if inserted:
        tile_width = max(1., width / max(1, math.ceil(width / max(height * 16/9, 24))))
    else:
        tile_width = max(height * (aspect if aspect > 0 else 16/9), 40.)
    first = max(0, math.floor(max(0, left) / tile_width))
    stop = math.ceil(min(right, width) / tile_width)
    begin_tick = math.ceil(source_start * 600)
    end_tick = max(begin_tick, math.floor((source_start + length) * 600) - 1)
    target = max(length * tile_width / width * .75, .25)
    grid = nearest(600 * next(grid for grid in (32, 16, 8, 4, 2, 1, .5, .25) if grid <= target))
    for i in range(first, stop):
        offset = i * tile_width
        size = min(tile_width, width - offset)
        t = source_start + length * ((offset + size/2) / width)
        if not inserted and length > 0:
            raw = nearest(t * 600)
            tick = raw if width <= tile_width else nearest(raw / grid) * grid
            t = clamp(tick, begin_tick, end_tick) / 600
        yield offset, size, t


@dataclass(frozen=True)
class Overview:
    rail: QRectF
    start: float
    fraction: float
    thumb: QRectF

    @classmethod
    def layout(cls, left, top, span, height, zoom, offset):
        fraction = clamp(1. / zoom, 1. / MAX_ZOOM, 1.)
        start = clamp(offset, 0., 1.-fraction)
        size = min(span, max(span*fraction, 26.))
        x = (span-size)*start/(1.-fraction) if fraction < 1. else 0.
        h = min(height, 15.)
        y = top + height - nearest((height-h)/2) - h  # NSView is unflipped
        return cls(QRectF(left,y,span,h), start, fraction, QRectF(left+x,y,size,h))

    def part(self, x):
        if x < self.thumb.left()-1 or x > self.thumb.right()+1:
            return "outside"
        if x <= self.thumb.left()+8:
            return "leading"
        if x >= self.thumb.right()-8:
            return "trailing"
        return "body"

    def pan(self, delta):
        travel = 1. - self.fraction
        return clamp(self.start + delta*travel/max(1.,self.rail.width()-self.thumb.width()), 0., travel)

    def resized(self, part, delta):
        change = delta / max(self.rail.width(), 1.)
        end = self.start + self.fraction
        if part == "leading":
            return clamp(self.start + change, 0., end - 1./MAX_ZOOM), end
        if part == "trailing":
            return self.start, clamp(end + change, self.start + 1./MAX_ZOOM, 1.)
        return self.start, end

