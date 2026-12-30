"""Snapshot only the cursor resource, with no pixels from the desktop.

A handle returned by GetCursorInfo is borrowed. GetIconInfo, in contrast,
creates two private bitmap copies, both of which we must delete. No DC in
this module is ever attached to a screen or a window.
"""
from __future__ import annotations

import base64
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache
from time import monotonic
import zlib

import numpy as np


class _Icon(c.Structure):
    _fields_ = [("icon", w.BOOL), ("x", w.DWORD), ("y", w.DWORD),
                ("mask", w.HANDLE), ("color", w.HANDLE)]


class _Bitmap(c.Structure):
    _fields_ = [("type", w.LONG), ("width", w.LONG), ("height", w.LONG),
                ("stride", w.LONG), ("planes", w.WORD), ("bpp", w.WORD),
                ("pixels", c.c_void_p)]


class _Dib(c.Structure):
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG),
                ("planes", w.WORD), ("bpp", w.WORD), ("compression", w.DWORD),
                ("length", w.DWORD), ("x", w.LONG), ("y", w.LONG),
                ("colors", w.DWORD), ("important", w.DWORD)]


@lru_cache(maxsize=1)
def _api():
    user = c.WinDLL("user32", use_last_error=True)
    draw = c.WinDLL("gdi32", use_last_error=True)
    user.GetIconInfo.argtypes = (w.HANDLE, c.POINTER(_Icon))
    user.CreateIconFromResourceEx.argtypes = (c.c_void_p, w.DWORD, w.BOOL, w.DWORD,
                                              c.c_int, c.c_int, w.UINT)
    user.CreateIconFromResourceEx.restype = w.HANDLE
    user.DestroyCursor.argtypes = (w.HANDLE,)
    user.DrawIconEx.argtypes = (w.HDC, c.c_int, c.c_int, w.HANDLE, c.c_int,
                               c.c_int, w.UINT, w.HBRUSH, w.UINT)
    draw.GetObjectW.argtypes = (w.HANDLE, c.c_int, c.POINTER(_Bitmap))
    draw.CreateCompatibleDC.argtypes = (w.HDC,)
    draw.CreateCompatibleDC.restype = w.HDC
    draw.CreateDIBSection.argtypes = (w.HDC, c.POINTER(_Dib), w.UINT,
                                      c.POINTER(c.c_void_p), w.HANDLE, w.DWORD)
    draw.CreateDIBSection.restype = w.HANDLE
    draw.SelectObject.argtypes = (w.HDC, w.HANDLE)
    draw.SelectObject.restype = w.HANDLE
    draw.DeleteObject.argtypes = (w.HANDLE,)
    draw.DeleteDC.argtypes = (w.HDC,)
    draw.GdiFlush.argtypes = ()
    return user, draw


def _pixels(handle, width, height):
    user, draw = _api()
    dc = draw.CreateCompatibleDC(None)
    if not dc:
        return None
    bitmap = old = None
    try:
        dib = _Dib(c.sizeof(_Dib), width, -height, 1, 32)
        address = c.c_void_p()
        bitmap = draw.CreateDIBSection(dc, c.byref(dib), 0, c.byref(address), None, 0)
        if not bitmap or not address.value:
            return None
        old = draw.SelectObject(dc, bitmap)
        if not old or old == w.HANDLE(-1).value:
            old = None
            return None
        raw = (c.c_uint8 * (width * height * 4)).from_address(address.value)
        pixels = np.ctypeslib.as_array(raw).reshape(height, width, 4)
        # Handles from Windows and third-party themes can be RGBA or AND/XOR
        # cursors. Drawing over two solid fills also preserves inverted I-beams.
        planes = []
        for value in (0, 255):
            pixels[:, :, :3] = value
            pixels[:, :, 3] = 255
            if not user.DrawIconEx(dc, 0, 0, handle, width, height, 0, None, 3):
                return None
            draw.GdiFlush()
            planes.append(pixels[:, :, :3].astype(np.int16))
        black, white = planes
        difference = np.rint((white - black).mean(axis=2)).astype(np.int16)
        inverted = difference < 0
        alpha = np.clip(255 - difference, 0, 255)
        if not np.any(alpha):
            return None
        bgra = np.empty((height, width, 4), dtype=np.uint8)
        bgra[:, :, :3] = np.minimum(black, alpha[:, :, None])
        bgra[:, :, 3] = alpha
        # Transparent white cannot occur in a premultiplied image. Reserve it
        # for the Windows AND=1, XOR=1 operation; never sample the background.
        bgra[inverted] = (255, 255, 255, 0)
        return bgra.tobytes()
    finally:
        if old:
            draw.SelectObject(dc, old)
        if bitmap:
            draw.DeleteObject(bitmap)
        draw.DeleteDC(dc)


def read_cursor(handle):
    if not handle:
        return None
    user, draw = _api()
    icon = _Icon()
    if not user.GetIconInfo(handle, c.byref(icon)):
        return None
    try:
        info = _Bitmap()
        if not draw.GetObjectW(icon.color or icon.mask, c.sizeof(info), c.byref(info)):
            return None
        width = info.width
        height = info.height if icon.color else info.height // 2
        if not (0 <= icon.x < width <= 512 and 0 <= icon.y < height <= 512):
            return None
        raw = _pixels(handle, width, height)
        if raw:
            return width, height, icon.x, icon.y, raw
    finally:
        if icon.mask:
            draw.DeleteObject(icon.mask)
        if icon.color:
            draw.DeleteObject(icon.color)


def _resource(blob, width, height):
    user, _ = _api()
    handle = user.CreateIconFromResourceEx(blob, len(blob), False, 0x30000, width, height, 0)
    if not handle:
        return None
    try:
        data = read_cursor(handle)
        return data if data and data[:2] == (width, height) else None
    finally:
        user.DestroyCursor(handle)


def _encode(data):
    width, height, x, y, raw = data
    return dict(width=width, height=height, x=x, y=y,
                bgra=base64.b64encode(zlib.compress(raw, 3)).decode("ascii"))


@dataclass(frozen=True)
class RecordedShape:
    index: int
    image: dict


class CursorImages:
    """One bounded catalogue per take. Never persist process-local HCURSORs."""
    def __init__(self):
        from ._cursor_theme import SystemCursors
        self.theme = SystemCursors()
        self.handles = {}
        self.images = {}
        self.remaining = 4 * 1024 * 1024
        self.extra = 12 * 1024 * 1024
        self.last = None

    def get(self, handle, point=None):
        if not handle:
            return None
        path, size = self.theme.lookup(handle, point)
        now = monotonic()
        cached = self.handles.get(handle)
        # Windows may reuse an HCURSOR after a scheme or app cursor change.
        # Recheck on transitions, and periodically even for the same handle.
        if (handle == self.last and cached and cached[0] == (path, size)
                and now < cached[1]):
            return cached[2]
        self.last = handle
        try:
            data = read_cursor(handle)
        except (AttributeError, OSError, ValueError, OverflowError, c.ArgumentError):
            data = None
        if not data:
            self.handles.pop(handle, None)
            return None
        key = data, path, size
        shape = self.images.get(key)
        if shape is None:
            if len(self.images) >= 128 or len(data[4]) > self.remaining:
                return None
            self.remaining -= len(data[4])
            # The old fields remain an exact native fallback. Never store the
            # local theme path or rely on it still being present at playback.
            entry = _encode(data)
            if size:
                entry["displayHeight"] = max(data[1], size)
            if path and self.extra:
                from ._cursor_theme import resources
                frames, steps = resources(path, _resource)
                amount = sum(len(v[4]) for frame in frames for v in frame)
                if frames and amount <= self.extra:
                    self.extra -= amount
                    entry["frames"] = [[_encode(v) for v in frame] for frame in frames]
                    if steps:
                        entry["steps"] = steps
            shape = RecordedShape(len(self.images), entry)
            self.images[key] = shape
        if len(self.handles) >= 512:
            self.handles.clear()
        self.handles[handle] = ((path, size), now + .5, shape)
        return shape
