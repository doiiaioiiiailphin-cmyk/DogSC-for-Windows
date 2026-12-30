"""Read the stock editor's canvas gesture geometry from the Swift bridge."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
from .native_core import library
from .native_scene import _cached, _key


@lru_cache(maxsize=1)
def _api():
    module = library()
    draw = module.dogsc_canvas_geometry
    draw.argtypes = [c.c_int32,c.POINTER(c.c_double),c.c_ssize_t,c.POINTER(c.c_double),c.c_ssize_t]
    draw.restype = c.c_int32
    preview = module.dogsc_canvas_preview_time
    preview.argtypes = [c.c_void_p, c.c_char_p, c.c_double]
    preview.restype = c.c_double
    return draw, preview


def interaction_time(data, item, playhead):
    from formats.common import uuid_for
    snapshot = _cached(_key(data), None)
    return _api()[1](snapshot.handle, uuid_for(item["id"]).encode("ascii"), playhead)


def geometry(mode, width, height, dx=0., dy=0., *args):
    raw = (c.c_double * max(33, 4+len(args)))(width, height, dx, dy, *args)
    out = (c.c_double * 24)()
    if not _api()[0](mode, raw, len(raw), out, len(out)):
        if mode == 9:
            return None
        raise ValueError("Invalid canvas geometry")
    return tuple(out)


def screen(width, height, frame, focus, inset):
    # The decorated screen has a different projection rect than its content.
    projection = frame[47:51] if frame[46] else frame[4:8]
    return geometry(0, width, height, 0, 0, *frame[:16], *projection, *frame[20:24],
                    *frame[26:28], *focus, inset)


@lru_cache(maxsize=5)
def chrome(phase):
    return geometry(7, 1, 1, 0, 0, phase)[:5]
