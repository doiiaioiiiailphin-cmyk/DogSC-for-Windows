"""RecorderCore.AutoZoomPlanner bridge. Samples never contain paths or key text."""
from __future__ import annotations

from array import array
import ctypes as c
from functools import lru_cache
import json

from .native_core import library


@lru_cache(maxsize=1)
def _api():
    fn=library().dogsc_auto_zoom
    fn.argtypes=[c.c_char_p,c.c_ssize_t,c.POINTER(c.c_double),c.c_ssize_t,c.POINTER(c.c_ssize_t)]
    fn.restype=c.c_void_p
    return fn


def resolve(samples:array, sources:list, spans:list, *, mode, end, scale, transition,
            anticipation=.18, discard_stop=False, easing="spring"):
    from formats.effects import _read_motion
    from formats.optics import CURVE
    if not samples or end<=0:
        return []
    params=dict(mode=mode,sources=sources,spans=spans,end=end,scale=scale,anticipation=anticipation,
                transition=min(max(float(transition),0.),5.),discardStop=bool(discard_stop),
                easing=CURVE.get(easing,CURVE["spring"]))
    raw=json.dumps(params,separators=(",",":"),allow_nan=False,ensure_ascii=False).encode("utf8")
    buffer=(c.c_double*len(samples)).from_buffer(samples)
    length=c.c_ssize_t()
    ptr=_api()(raw,len(raw),buffer,len(samples)//4,c.byref(length))
    if not ptr:
        raise ValueError("无法解析自动运镜时间范围。")
    try:
        shots=json.loads(c.string_at(ptr,length.value))
    finally:
        library().dogsc_free_bytes(ptr)
    return list(_read_motion(shots,"zoom"))
