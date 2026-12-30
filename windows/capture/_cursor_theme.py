"""Read the user's local Windows cursor resources, without changing the scheme."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import os
import struct
import time
import winreg

# Shared IDC_* handles and their names in Control Panel / Cursors.
ROLES = {32512:"Arrow", 32513:"IBeam", 32514:"Wait", 32515:"Crosshair", 32516:"UpArrow",
         32642:"SizeNWSE", 32643:"SizeNESW", 32644:"SizeWE", 32645:"SizeNS",
         32646:"SizeAll", 32648:"No", 32649:"Hand", 32650:"AppStarting", 32651:"Help",
         32671:"Pin", 32672:"Person"}


class SystemCursors:
    def __init__(self):
        self.user = c.WinDLL("user32")
        self.user.LoadCursorW.argtypes = (w.HINSTANCE, c.c_void_p)
        self.user.LoadCursorW.restype = w.HANDLE
        self.user.MonitorFromPoint.argtypes = (w.POINT, w.DWORD)
        self.user.MonitorFromPoint.restype = w.HANDLE
        self.dpi = c.WinDLL("shcore").GetDpiForMonitor
        self.dpi.argtypes = (w.HANDLE, c.c_int, c.POINTER(w.UINT), c.POINTER(w.UINT))
        self.drive = c.WinDLL("kernel32").GetDriveTypeW
        self.drive.argtypes = (w.LPCWSTR,)
        self._refresh()

    def _refresh(self):
        self.next_check = time.monotonic() + 1.
        self.monitors = {}
        self.paths = {}
        self.base = 0
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Cursors") as key:
                try:
                    base = winreg.QueryValueEx(key, "CursorBaseSize")[0]
                    if type(base) is int and 16 <= base <= 512:
                        self.base = base
                except OSError:
                    pass
                for resource, role in ROLES.items():
                    handle = self.user.LoadCursorW(None, resource)
                    if not handle:
                        continue
                    self.paths[handle] = None
                    try:
                        value = winreg.QueryValueEx(key, role)[0]
                        if not isinstance(value, str) or not value:
                            continue
                        path = Path(os.path.expandvars(value.strip('"')))
                        if (path.is_absolute() and len(path.drive) == 2 and
                                path.suffix.lower() in (".cur", ".ani") and
                                self.drive(path.anchor) in (2, 3, 6)):
                            self.paths[handle] = path
                    except (OSError, ValueError):
                        pass
        except OSError:
            pass

    def lookup(self, handle, point):
        if time.monotonic() >= self.next_check:
            self._refresh()
        if handle not in self.paths:
            return None, 0  # An application-supplied cursor has its own dimensions.
        dpi = 96
        if point is not None and self.base:
            monitor = self.user.MonitorFromPoint(point, 2)
            if monitor not in self.monitors:
                x, y = w.UINT(), w.UINT()
                self.monitors[monitor] = x.value if self.dpi(monitor, 0, c.byref(x), c.byref(y)) == 0 else 96
            dpi = self.monitors[monitor]
        return self.paths[handle], min(512, round(self.base * dpi / 96))


def _chunks(data):
    offset = 0
    while offset + 8 <= len(data):
        kind, length = struct.unpack_from("<4sI", data, offset)
        offset += 8
        if offset + length > len(data):
            return
        yield kind, data[offset:offset+length]
        offset += length + (length & 1)


def _frames(data):
    if data[:4] != b"RIFF":
        return [data], []
    if data[8:12] != b"ACON":
        return [], []
    images, order, rates, default = [], [], [], 0
    for kind, block in _chunks(data[12:]):
        if kind == b"anih" and len(block) >= 36:
            default = struct.unpack_from("<I", block, 28)[0]
        elif kind == b"LIST" and block[:4] == b"fram":
            for tag, frame in _chunks(block[4:]):
                if tag == b"icon":
                    if len(images) >= 128:
                        return [], []
                    images.append(frame)
        elif kind in (b"seq ", b"rate") and len(block) <= 4096 and len(block) % 4 == 0:
            values = [v for v, in struct.iter_unpack("<I", block)]
            if kind == b"seq ":
                order = values
            else:
                rates = values
    # ANI times are in 1/60 second jiffies. Keep the sequence separate so
    # repeated steps can reference the same embedded frame.
    steps = [(index, rates[i] if i < len(rates) else default)
             for i, index in enumerate(order or range(len(images)))]
    if not all(index < len(images) and 0 < ticks <= 65535 for index, ticks in steps):
        return [], []
    return images, steps


def resources(path, read):
    """Decode exact CUR entries via Windows instead of stretching a small HCURSOR."""
    if not path:
        return [], []
    try:
        with path.open("rb") as stream:
            data = stream.read(8 * 1024 * 1024 + 1)
    except (ValueError, OSError):
        return [], []
    if len(data) > 8 * 1024 * 1024:
        return [], []
    images, steps = _frames(data)
    frames = []
    remaining = 4 * 1024 * 1024
    for frame in images:
        if len(frame) < 6 or frame[:4] != b"\0\0\x02\0":
            return [], []
        count = struct.unpack_from("<H", frame, 4)[0]
        if not 1 <= count <= 32 or len(frame) < 6 + 16 * count:
            return [], []
        variants = []
        for ix in range(count):
            width, height, x, y, size, pos = struct.unpack_from("<BBxxHHII", frame, 6+16*ix)
            width, height = width or 256, height or 256
            amount = width * height * 4
            if (not size or pos < 6 + 16*count or pos + size > len(frame)
                    or x >= width or y >= height or amount > remaining):
                continue
            blob = struct.pack("<HH", x, y) + frame[pos:pos+size]
            variant = read(blob, width, height)
            if variant is not None:
                remaining -= amount
                variants.append(variant)
        if not variants:
            return [], []
        frames.append(sorted(variants, key=lambda v: v[1]))
    return frames, steps
