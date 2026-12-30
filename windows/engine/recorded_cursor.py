"""Bounded decoding of optional Windows cursor sprites in the normal event log."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from functools import lru_cache
import math
import zlib

import cv2
import numpy as np
from PySide6.QtGui import QImage


@dataclass(frozen=True, eq=False)
class Sprite:
    hotspot: tuple[float, float]
    image: QImage
    invert: QImage | None

    @lru_cache(maxsize=32)
    def scaled(self, width, height):
        if (width, height) == (self.image.width(), self.image.height()):
            return self
        if not 0 < width <= 768 or not 0 < height <= 768:
            return self

        def scale(image):
            if image is None:
                return None
            pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)
            method = cv2.INTER_AREA if height < image.height() else cv2.INTER_LANCZOS4
            resized = cv2.resize(pixels, (width, height), interpolation=method)
            # A ringing filter must not introduce color outside the alpha edge.
            np.minimum(resized[:, :, :3], resized[:, :, 3:], out=resized[:, :, :3])
            return _image(resized)

        return Sprite(self.hotspot, scale(self.image), scale(self.invert))


@dataclass(frozen=True)
class Cursor:
    original: Sprite
    height: int
    frames: tuple
    steps: tuple

    def at(self, seconds, height):
        if not self.frames:
            return self.original
        frame = 0
        if self.steps:
            tick = int(max(0.,seconds) * 60 + 1e-7) % self.steps[-1][1]
            frame = next(index for index, end in self.steps if tick < end)
        choices = self.frames[frame]
        return next((v for v in choices if v.image.height() >= height), choices[-1])


def _image(bgra):
    h, w, _ = bgra.shape
    return QImage(bgra.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()


def _decode(entry, budget):
    if not isinstance(entry, dict):
        return None
    width, height, x, y = (entry.get(k) for k in ("width", "height", "x", "y"))
    if not all(type(value) is int for value in (width, height, x, y)):
        return None
    if not (0 <= x < width <= 512 and 0 <= y < height <= 512):
        return None
    amount = width * height * 4
    text = entry.get("bgra")
    if amount > budget or not isinstance(text, str) or len(text) > 2 * amount + 128:
        return None
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(base64.b64decode(text, validate=True), amount + 1)
    except (binascii.Error, ValueError, zlib.error):
        return None
    if len(raw) != amount or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        return None
    pixels = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4).copy()
    inverted = (pixels[:, :, 3] == 0) & (pixels[:, :, :3] == 255).all(axis=2)
    mask = None
    if inverted.any():
        colored = np.zeros_like(pixels)
        colored[inverted] = 255
        mask = _image(colored)
        pixels[inverted] = 0
    if not mask and not pixels[:, :, 3].any():
        return None
    if (pixels[:, :, :3] > pixels[:, :, 3:]).any():
        return None
    return Sprite((x / width, y / height), _image(pixels), mask)


class RecordedCursors:
    def __init__(self):
        self.sprites = {}
        self.budget = 4 * 1024 * 1024
        self.extra = 12 * 1024 * 1024
        self.attempted = set()

    def _frames(self, entry):
        frames = entry.get("frames")
        if not isinstance(frames,list) or not 1 <= len(frames) <= 128:
            return (), ()
        decoded = []
        for variants in frames:
            if not isinstance(variants,list) or not 1 <= len(variants) <= 32:
                return (), ()
            group = []
            for data in variants:
                sprite = _decode(data,self.extra)
                if not sprite:
                    return (), ()
                self.extra -= sprite.image.sizeInBytes()
                group.append(sprite)
            decoded.append(tuple(sorted(group,key=lambda v:v.image.height())))
        times = entry.get("steps", [])
        if not isinstance(times,list) or len(times) > 1024:
            return (), ()
        steps, total = [], 0
        for step in times:
            if not (isinstance(step,(list,tuple)) and len(step)==2 and
                    all(type(v) is int for v in step) and
                    0 <= step[0] < len(decoded) and 1 <= step[1] <= 65535):
                return (), ()
            total += step[1]
            steps.append((step[0],total))
        return tuple(decoded), tuple(steps)

    def event(self, event):
        index, span = event.get("windowsCursor"), event.get("windowsHeight")
        if (type(index) is not int or not 0 <= index < 128 or
                type(span) not in (int, float) or not 2 <= span <= 131072):
            return -1, 0.
        if index not in self.attempted and "windowsImage" in event:
            self.attempted.add(index)
            entry = event["windowsImage"]
            sprite = _decode(entry, self.budget)
            if sprite:
                height = entry.get("displayHeight")
                if type(height) is not int or not 1 <= height <= 512:
                    height = sprite.image.height()
                self.sprites[index] = Cursor(sprite,height,*self._frames(entry))
                self.budget -= sprite.image.sizeInBytes()
        return index, span

    def resolve(self, index, span, layout, shape, *, elapsed=0., size=1.3):
        cursor = self.sprites.get(index)
        if not cursor or not span:
            return shape
        source, base = layout.source, layout.base
        rotated = source.rotation % 180 != 0
        height = base.width() if rotated else base.height()
        cover = source.cover.width() if rotated else source.cover.height()
        scale = height / max(.00001, span * source.h * cover)
        if not math.isfinite(scale) or scale <= 0:
            return shape
        # Use the original 1.3 recording-size point on the inspector slider as
        # native size. Swift still applies its slider bounds, hotspot and click
        # geometry, and the same evaluated motion is used for preview and export.
        edge = min(layout.width, layout.height)
        reference = edge * 44. / 1080. * 1.3 / scale
        # Match a native resource to the final pixel footprint. Its resolution
        # is independent of the Windows size captured on this display.
        pixels = cursor.height * scale * min(6.,max(.25,size)) / 1.3
        sprite = cursor.at(elapsed,round(pixels))
        width = cursor.height * sprite.image.width() / sprite.image.height()
        sprite = sprite.scaled(round(width * pixels / cursor.height), round(pixels))
        return dict(hotspot=sprite.hotspot, size=(width, cursor.height),
                    reference=reference, rgb=shape["rgb"], image=sprite.image, invert=sprite.invert)
