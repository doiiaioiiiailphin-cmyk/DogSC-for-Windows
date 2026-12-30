"""RecorderCore.VisualTrackTransfer ABI. The caller supplies project-local logical names."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
import json

from .native_core import library


@lru_cache(maxsize=2)
def _api(entry):
    fn=getattr(library(),entry)
    fn.argtypes=(c.c_char_p,c.c_ssize_t,c.POINTER(c.c_ssize_t))
    fn.restype=c.c_void_p
    return fn


def _request(entry,arguments):
    raw=json.dumps(arguments,
                   separators=(",",":"),allow_nan=False,ensure_ascii=False).encode("utf8")
    length=c.c_ssize_t()
    ptr=_api(entry)(raw,len(raw),c.byref(length))
    if not ptr:
        raise ValueError("此片段不支持在主轨道与画面叠加之间移动。")
    try:
        reply=json.loads(c.string_at(ptr,length.value))
    finally:
        library().dogsc_free_bytes(ptr)
    if reply.get("error"):
        raise ValueError(reply["error"])
    return reply


def edit(timeline,sources,operation,**options):
    return _request("dogsc_transfer",dict(timeline=timeline,sources=sources,
                                           operation=operation,**options))["timeline"]


def place(timeline,sources,*,selection=None,copied=None,proposedTime=0.,outputDuration=0.,
          transition=.5,frameDuration=1/60,tolerance=0.,duplicate=False,hasCamera=False,
          project=None,groups=None):
    """Run EditorEffectTransfer with project-local media aliases and no OS clipboard access."""
    return _request("dogsc_place",dict(timeline=timeline,sources=sources,selection=selection,
                    copied=copied,proposedTime=proposedTime,outputDuration=outputDuration,
                    transition=transition,frameDuration=frameDuration,tolerance=tolerance,
                    duplicate=duplicate,hasCamera=hasCamera,project=project,groups=groups))

