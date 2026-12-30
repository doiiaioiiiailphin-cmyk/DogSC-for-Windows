"""Scoped pointer events in DogSC's event format. No keystrokes or global hooks."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic

from . import devices
from ._clock import TICKS, Timeline
from ._cursor_image import CursorImages
from ._hints import activity
from ._media import fit_rect
from .model import CaptureConfig, Device, Rect


class _Info(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("cursor", w.HANDLE), ("pos", w.POINT)]


def normalize(point: tuple[int, int], rect: Rect, canvas: tuple[int, int]) -> tuple[float, float] | None:
    x, y = point[0] - rect[0], point[1] - rect[1]
    w, h = rect[2:]
    if not 0 <= x < w or not 0 <= y < h:
        return None
    left, top, dw, dh = fit_rect((w, h), canvas)
    return (left + x * dw / w) / canvas[0], (top + y * dh / h) / canvas[1]


class _Mouse:
    def __init__(self, hwnd: int | None):
        user = devices.user
        user.GetCursorInfo.argtypes = [c.POINTER(_Info)]
        user.WindowFromPoint.argtypes = [w.POINT]
        user.WindowFromPoint.restype = w.HWND
        user.GetAncestor.argtypes = [w.HWND, w.UINT]
        user.GetAncestor.restype = w.HWND
        user.GetAsyncKeyState.argtypes = [c.c_int]
        user.GetAsyncKeyState.restype = c.c_short
        user.LoadCursorW.argtypes = [w.HINSTANCE, c.c_void_p]
        user.LoadCursorW.restype = w.HANDLE
        self.hwnd = hwnd
        self.assets = {user.LoadCursorW(None, key): "system." + value for key, value in (
            (32512, "arrow"), (32513, "ibeam"), (32515, "crosshair"),
            (32648, "not-allowed"), (32649, "pointing-hand"), (32646, "open-hand"))}
        self.info = _Info()
        self.images = CursorImages()
        self.sprite = None

    def read(self, bounds: Rect, canvas: tuple[int, int]):
        user, point = devices.user, self.info
        self.sprite = None
        # cbSize is input for *each* call. On Windows it may be cleared as
        # part of writing CURSORINFO. Reusing that zero yields error 87 on
        # every subsequent poll and turns a whole take into one hidden event.
        point.size = c.sizeof(point)
        if not user.GetCursorInfo(c.byref(point)) or (point.flags & 3) != 1:
            return None
        rect = devices.window_rect(self.hwnd) if self.hwnd else bounds
        if not rect:
            return None
        location = normalize((point.pos.x, point.pos.y), rect, canvas)
        if location is None:
            return None
        hit = user.WindowFromPoint(point.pos)
        root = user.GetAncestor(hit, 2) if hit else None
        if (self.hwnd and root != self.hwnd) or (root and devices._pid(root) == os.getpid()):
            return None
        # These are the two mouse button states. No keyboard, text, program
        # name, external coordinate or clipboard data is sampled or persisted.
        left = bool(user.GetAsyncKeyState(1) & 0x8000)
        right = bool(user.GetAsyncKeyState(2) & 0x8000)
        asset = self.assets.get(point.cursor, "system.arrow")
        # In automatic mode keep the recorded Windows shape, its hotspot and
        # physical size. The portable role is still understood by RecorderCore.
        # Read the resource only after all bounds and owner checks have passed.
        glyph = self.images.get(point.cursor, point.pos)
        if glyph is not None:
            _, _, _, fitted_height = fit_rect(rect[2:], canvas)
            self.sprite = glyph, round(rect[3] * canvas[1] / fitted_height, 5)
        return location, asset, left, right


class PointerLog:
    """Emit sparse changes and exactly one hidden event on leaving the capture."""
    def __init__(self, file):
        self.file = file
        self.previous = None
        self.last = None
        self.count = 0
        self.last_sprite = None
        self.emitted = set()

    def push(self, seconds: float, sample, sprite=None, *, resumed=False):
        if (not resumed or sample is None) and self.previous == sample and self.last_sprite == sprite:
            return
        # A held button did not start a click at the resume boundary. Keep the
        # old position, though, so leaving the capture while paused still hides it.
        previous = None if resumed else self.previous
        self.previous = sample
        self.last_sprite = sprite
        event = {"time": round(max(0., seconds), 7), "kind": "move", "modifiers": []}
        if sample is None:
            if self.last is None:
                return
            event.update(location=self.last, cursorAssetID="system.hidden")
        else:
            (x, y), asset, left, right = sample
            self.last = {"x": round(x, 8), "y": round(y, 8)}
            event.update(location=self.last, cursorAssetID=asset)
            if sprite:
                glyph, height = sprite
                event.update(windowsCursor=glyph.index, windowsHeight=height)
                if glyph.index not in self.emitted:
                    event["windowsImage"] = glyph.image
                    self.emitted.add(glyph.index)
            if left and previous and not previous[2]:
                event["kind"] = "leftClick"
            elif right and previous and not previous[3]:
                event["kind"] = "rightClick"
            elif left or right:
                event["isDragging"] = True
        self.file.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.count += 1

    def typing(self, seconds: float):
        # Swift's event schema requires a normalized point. A constant sentinel
        # prevents disclosing the edit-field location or moving the cursor.
        event = {"time": round(max(0.,seconds),7), "kind":"move", "modifiers":[],
                 "location":{"x":0.,"y":0.}, "keyboardActivity":"typing"}
        self.file.write(json.dumps(event,separators=(",",":"))+"\n")
        self.count+=1


def record(path: Path, config: CaptureConfig, device: Device, clock: Timeline, cancelled: Event,
           dimensions, ready, on_typing=None):
    bounds = config.region if config.mode == "region" else device.rect
    hwnd = int(device.id) if config.mode == "window" else None
    with (devices.physical_pixels(), path.open("x", encoding="utf-8", newline="\n") as file,
          activity(config.keyboard,hwnd,bounds,clock) as hints):
        mouse = _Mouse(hwnd) if config.cursor else None
        log = PointerLog(file)
        if not ready():
            return
        canvas = dimensions()
        flush = monotonic()
        previous_span = None
        while not cancelled.is_set():
            logical, span = clock.snapshot()
            if span is not None:
                sample = mouse.read(bounds, canvas) if mouse else None
                if clock.snapshot()[1] == span:
                    log.push(logical / TICKS if previous_span is not None else 0., sample,
                             getattr(mouse, "sprite", None), resumed=previous_span != span)
                    if hints and hints.take(span):
                        log.typing(logical/TICKS)
                        if on_typing is not None:
                            on_typing()
                previous_span = span
            if monotonic() - flush > .5:
                file.flush()
                flush = monotonic()
            cancelled.wait(.008 if span is not None else .03)
