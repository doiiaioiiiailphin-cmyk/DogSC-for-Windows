"""RecorderCore sticker and mask sampling through its public FrameScene API.

The DLL owns an immutable track. A per-call output buffer lets seeking,
export and preview query the same snapshot concurrently without locks.
"""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
import json
from uuid import UUID
import weakref

from .errors import EngineError
from .geometry import effect_alpha
from .native_core import library


@lru_cache(maxsize=1)
def _bindings():
    try:
        dll = library()
        create = dll.dogsc_layers_create
        create.argtypes, create.restype = [c.c_char_p, c.c_ssize_t], c.c_void_p
        sample = dll.dogsc_layers_evaluate
        sample.argtypes = [c.c_void_p, c.c_double, c.POINTER(c.c_double), c.c_ssize_t]
        sample.restype = c.c_int32
        release = dll.dogsc_layers_free
        release.argtypes, release.restype = [c.c_void_p], None
        return create, sample, release
    except AttributeError as exc:
        raise EngineError("DogSC 图层组件版本不匹配。") from exc


@lru_cache(maxsize=1)
def _initial_binding():
    try:
        first = library().dogsc_layers_initial
    except AttributeError as exc:
        raise EngineError("DogSC 图层组件版本不匹配。") from exc
    first.argtypes = [c.c_void_p, c.c_double, c.c_double, c.POINTER(c.c_ssize_t), c.c_ssize_t]
    first.restype = c.c_ssize_t
    return first


def _uid(item, index):
    try:
        return str(UUID(str(item)))
    except ValueError:
        return str(UUID(int=index + 1))


def _image(row):
    (i, uid, start, duration, x, y, width, incoming, outgoing, enter, leave, curve,
     blur, blur_camera, screen, camera, layer) = row
    return dict(id=_uid(uid, i), timing=dict(startTime=start, duration=duration),
                position=dict(x=x, y=y), width=width, animation=incoming, exit=outgoing,
                enterDuration=enter, exitDuration=leave, curve=curve, blur=blur,
                blurCamera=blur_camera, hideScreen=screen, hideCamera=camera, layer=int(layer))


def _mask(row):
    (i, uid, start, duration, x, y, w, h, corner, mode, radius, dim, style, enter, leave) = row
    return dict(id=_uid(uid, i), timing=dict(startTime=start, duration=duration),
                sourceRect=dict(x=x - w / 2, y=y - h / 2, width=w, height=h),
                cornerRadius=corner, style=mode, intensity=radius / 40., spotlightDimming=dim,
                transitionStyle=style, transitionInDuration=enter, transitionOutDuration=leave)


class _Track:
    def __init__(self, images, masks, suppress):
        specification = dict(images=list(map(_image, images)), masks=list(map(_mask, masks)),
                             suppressInitial=suppress)
        data = json.dumps(specification, separators=(",", ":"), allow_nan=False).encode("ascii")
        create, self.evaluate, release = _bindings()
        self.ptr = create(data, len(data))
        if not self.ptr:
            raise EngineError("DogSC 图层参数无效。")
        self._release = weakref.finalize(self, release, self.ptr)
        self.output = c.c_double * (4 + len(images) * 5 + len(masks) * 8)

    def __call__(self, time):
        out = self.output()
        if not self.evaluate(self.ptr, time, out, len(out)):
            raise EngineError("DogSC 图层求值失败。")
        return out


_track = lru_cache(maxsize=8)(_Track)


def initial_indices(images, t, frame_duration):
    """Return document indices, not sorted lookups into the Swift draw list."""
    track = _track(images, (), False)
    indices = (c.c_ssize_t * len(images))()
    count = _initial_binding()(track.ptr, t, frame_duration, indices, len(images))
    if count < 0:
        raise EngineError("DogSC 无法读取贴图的起始帧。")
    return [images[n][0] for n in indices[:count]]


@lru_cache(maxsize=1)
def _layer_binding():
    try:
        rank = library().dogsc_visual_layer
    except AttributeError as exc:
        raise EngineError("DogSC 图层组件版本不匹配。") from exc
    rank.argtypes = [c.POINTER(c.c_double), c.c_ssize_t, c.c_double, c.c_double]
    rank.restype = c.c_ssize_t
    return rank


def visual_layer(spans, start, duration):
    if not spans:
        return 0
    rows = (c.c_double * (len(spans) * 3))(*(v for span in spans for v in span))
    return _layer_binding()(rows, len(spans), start, duration)


def image_key(index, e):
    incoming = e.get("animation", "none")
    default = min(.35, e["duration"] * .4) if incoming != "none" else 0.
    curve = e.get("animation_curve", "swift")
    return (index, e.get("id"), e["start"], e["duration"], e.get("x", .5), e.get("y", .5),
            e.get("w", .38), incoming, e.get("exit_animation") or None,
            e.get("enter_duration", default), e.get("exit_duration", 0.),
            "smooth" if curve == "quintic" else curve, e.get("backdrop_blur", 0.),
            bool(e.get("blur_camera")), bool(e.get("hide_screen")), bool(e.get("hide_camera")),
            e.get("layer", index))


def mask_key(index, e):
    return (index, e.get("id"), e["start"], e["duration"], e.get("x", .5), e.get("y", .5),
            e.get("w", .30), e.get("h", .22), e.get("roundness", .08), e["type"],
            e.get("radius", 22.), e.get("opacity" if e["type"] == "spotlight" else "dim", .22),
            e["transition_style"], e.get("fade_in", .3), e.get("fade_out", .3))


def sample(effects, images, masks, time, suppress):
    frame = _track(images, masks, suppress)(time)
    return read_frame(effects,images,masks,time,frame)


def read_frame(effects,images,masks,time,frame):
    result = {}
    cursor = 4
    for i, *_ in images:
        active, visibility, dx, dy, scale = frame[cursor:cursor + 5]
        cursor += 5
        if active:
            effect = effects[i]
            alpha = effect_alpha(effect, time) * visibility
            result[i] = effect | {"_transition": ("native", visibility, alpha),
                                  "_layer_transform": (dx, dy, scale)}
    for i, *_ in masks:
        progress, x, y, w, h, rounding, intensity, dim = frame[cursor:cursor + 8]
        cursor += 8
        if progress < 0:
            continue
        effect = effects[i]
        fields = dict(roundness=rounding, radius=intensity * 40, _mask_progress=progress)
        if effect.get("space") == "source":
            fields.update(x=x, y=y, w=w, h=h)
        if effect["type"] == "spotlight":
            fields.update(opacity=dim)
        result[i] = effect | fields
    return result, tuple(frame[:4])
