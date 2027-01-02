"""Occurrence-local orientation. Project data keeps the upstream Codable shape."""
from functools import lru_cache
import ctypes as c
import math


@lru_cache(maxsize=1)
def _rotation():
    from engine.native_core import library
    api = library().dogsc_media_rotation
    api.argtypes = (c.c_int32, c.c_double, c.c_double, c.POINTER(c.c_double))
    api.restype = None
    return api


@lru_cache(maxsize=512)
def _evaluate(turns, adjustment, aspect):
    values = (c.c_double * 6)()
    _rotation()(turns, adjustment, aspect, values)
    return tuple(values)


@lru_cache(maxsize=1)
def slider_scale():
    from engine.native_core import library
    api = library().dogsc_straighten_scale
    api.argtypes = (c.c_double, c.c_int32)
    api.restype = c.c_double
    return api


def evaluate(value, aspect=1.):
    value = value if isinstance(value, dict) else {}
    turns = value.get("quarterTurns", 0)
    adjustment = value.get("adjustment", 0)
    if not isinstance(turns, int) or not isinstance(adjustment, (float, int)):
        raise ValueError("Invalid mediaRotation")
    return _evaluate(turns % 4, adjustment if math.isfinite(adjustment) else 0., aspect)


def normalized(value):
    turns, degrees, *_ = evaluate(value)
    return dict(quarterTurns=int(turns), adjustment=degrees)


def apply(item, value, canvas_aspect):
    """Match EditorMediaRotationTarget.set for one primary or overlay clip."""
    from engine.video_layout import aspect, geometry, original_aspect
    video = item.get("type") == "video"
    if video:
        before = aspect(item, canvas_aspect)
        item["video_aspect"] = original_aspect(item, canvas_aspect)
    rotation = normalized(value)
    if any(rotation.values()):
        item["media_rotation"] = rotation
    else:
        item.pop("media_rotation", None)
    if video and item.get("shape") != "circle":
        after = aspect(item, canvas_aspect)
        if before != after and canvas_aspect > 0:
            width = item.get("w", 1) * max(1, before * canvas_aspect) / max(1, after * canvas_aspect)
            item.update(geometry(item, canvas_aspect, width=width))
