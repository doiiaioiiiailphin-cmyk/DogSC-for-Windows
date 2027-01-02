"""Native DogSC timeline glyph geometry and single-selection movement transactions."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
import json
import weakref

from PySide6.QtGui import QPainterPath
from .native_core import library
from .native_scene import _cached, _key


@lru_cache(maxsize=1)
def _api():
    dll=library()
    mark=dll.dogsc_timeline_mark
    mark.argtypes=[c.POINTER(c.c_double),c.c_ssize_t,c.POINTER(c.c_double),c.c_ssize_t]
    mark.restype=c.c_ssize_t
    drag=dll.dogsc_timeline_drag
    drag.argtypes=[c.c_void_p,c.c_char_p,c.c_int32,c.c_double,c.POINTER(c.c_ssize_t)]
    drag.restype=c.c_void_p
    cut=dll.dogsc_timeline_cut
    cut.argtypes=[c.c_void_p,c.c_char_p,c.c_int32,c.c_double,c.c_double,c.c_double,c.POINTER(c.c_ssize_t)]
    cut.restype=c.c_void_p
    return mark,drag,cut


@lru_cache(maxsize=1)
def _overlay_api():
    lib=library()
    samples=c.POINTER(c.c_double)
    begin=lib.dogsc_overlay_begin
    begin.argtypes=[samples,c.c_ssize_t,c.c_ssize_t,c.c_int32,c.c_double]
    begin.restype=c.c_void_p
    sample=lib.dogsc_overlay_sample
    sample.argtypes=[c.c_void_p,c.c_double,samples,c.c_ssize_t]
    sample.restype=c.c_int32
    finish=lib.dogsc_overlay_finish
    finish.argtypes=[c.c_void_p]
    finish.restype=None
    reveal=lib.dogsc_timeline_reveal
    reveal.argtypes=[c.c_void_p,c.c_char_p,c.c_int32,c.c_double,c.c_double,c.c_double]
    reveal.restype=c.c_double
    return begin,sample,finish,reveal


OVERLAY_KINDS={"screen_effects":0,"blur":1,"spotlight":1,"image":2,"text":2,
               "motion":3,"audio":4,"subtitle":5,"video":6}


class OverlayDrag:
    """One set of Swift gesture constraints, owned until mouse-up or cancellation."""
    def __init__(self,doc,item,edge):
        begin,sample,release,_=_overlay_api()
        moving=[item]
        if not edge:
            moving.extend(e for e in doc.selected(True) if e["id"]!=item["id"] and
                          e.get("type") in OVERLAY_KINDS)
        self.ids=tuple(e["id"] for e in moving)
        records=list(moving)
        if item["type"]=="subtitle":
            selected=set(self.ids)
            records.extend(e for e in doc.data["effects"]
                           if e["type"]=="subtitle" and e["id"] not in selected)
        values=[v for e in records for v in (e["start"],e["duration"],OVERLAY_KINDS[e["type"]])]
        loop = None
        if edge == "left" and item["type"]=="image" and str(item.get("path")).lower().endswith(".gif"):
            from .gif_frames import gif_period
            loop = gif_period(item["path"])
        values.extend((item.get("in") or 0.,item.get("speed") or 1.,item.get("source_duration") or 0.,
                       bool(item.get("is_freeze")),bool(item.get("title_scene_id")),
                       loop or 0.))
        raw=(c.c_double*len(values))(*values)
        self._out=(c.c_double*(2*len(moving)+1))()
        self._sample=sample
        self._handle=begin(raw,len(values),len(moving),{"left":1,"right":2}.get(edge,0),doc.duration)
        if not self._handle:
            raise ValueError("Invalid timeline overlay gesture")
        self.close=weakref.finalize(self,release,self._handle)

    def values(self,delta):
        if not self.close.alive or not self._sample(self._handle,delta,self._out,len(self._out)):
            raise ValueError("Invalid timeline overlay sample")
        self.source_start = self._out[-1]
        return {key:(self._out[i*2],self._out[i*2+1]) for i,key in enumerate(self.ids)}


def reveal(data,item,time):
    """EditorTimelineSelectionReveal.time, sharing the renderer's authored snapshot."""
    from formats.common import uuid_for
    kind={"zoom":0,"tilt":1,"camera_motion":2,"screen_effects":3,"blur":4,
          "spotlight":4,"image":5,"text":5}.get(item.get("type"))
    if kind is None:
        return None
    scene=_cached(_key(data),None)
    value=_overlay_api()[3](scene.handle,uuid_for(item["id"]).encode("ascii"),kind,float(time),
                            item["start"],item["duration"])
    return value if value>=0 else None


@lru_cache(maxsize=256)
def zoom_mark(width,height,duration,enter,leave,pace,extended,active):
    """Return a read-only representation of TimelineZoomDiagram.path(in:profile:)."""
    args=(c.c_double*8)(width,height,duration,enter,leave,{"push":1,"pull":2}.get(pace,0),extended,active)
    out=(c.c_double*40)()
    n=_api()[0](args,len(args),out,len(out))
    if n<4 or n>len(out):
        raise ValueError("Invalid movement geometry")
    path=QPainterPath()
    i=4
    while i<n:
        opcode=int(out[i])
        i+=1
        if opcode==0:
            path.moveTo(out[i],out[i+1])
        elif opcode==1:
            path.lineTo(out[i],out[i+1])
        elif opcode==3:
            path.cubicTo(*out[i:i+6])
        else:
            raise ValueError("Invalid movement path")
        i+=6 if opcode==3 else 2
    return bool(out[0]),bool(out[1]),out[2],out[3],path


def moved(data, item, edge, delta):
    """A projection of the drag baseline. All linked edits are returned together."""
    from formats.common import uuid_for
    snapshot=_cached(_key(data),None)
    size=c.c_ssize_t()
    mode={"left":1,"right":2}.get(edge,0)
    ptr=_api()[1](snapshot.handle,uuid_for(item["id"]).encode("ascii"),mode,float(delta),c.byref(size))
    return _changes(ptr,size,{"zoom"} if item["type"]=="zoom" else {"tilt","camera_motion"})


def cut(data,items,*,at=None):
    """Split a single authored shot, or remove shots and resolve the adjacent transitions."""
    from formats.common import uuid_for
    from .native_scene import _source_aspect
    if not items:return {}
    kinds={item["type"] for item in items}
    camera=0.
    source=(data.get("width") or 16)/(data.get("height") or 9)
    if at is not None and "camera_motion" in kinds:
        # EditorTimelineMotionEditing uses the source display size, before applying the camera style.
        from .inspection import _dimensions
        clips=data.get("clips") or []
        if clips:source=_source_aspect(clips[0],source)
        active=next((clip for clip in clips if clip["start"]<=at<clip["start"]+clip["duration"]),{})
        if active.get("camera"):
            try:
                width,height=_dimensions(active["camera"])
                if height:camera=width/height
            except (OSError,RuntimeError,ValueError):
                pass
    snapshot=_cached(_key(data),None)
    size=c.c_ssize_t()
    ids=",".join(uuid_for(item["id"]) for item in items).encode("ascii")
    ptr=_api()[2](snapshot.handle,ids,int(at is None),float(at or 0.),source,camera,c.byref(size))
    return _changes(ptr,size,kinds)


def _changes(ptr,size,kinds):
    from formats.effects import _read_motion
    from formats.optics import read_tracks
    if not ptr:
        return {}
    try:
        raw=json.loads(c.string_at(ptr,size.value))
    finally:
        library().dogsc_free_bytes(ptr)
    changes=[]
    if "zoom" in kinds:
        changes.extend(_read_motion(raw["zoomClips"],"zoom"))
    if "tilt" in kinds:
        changes.extend(_read_motion(raw["screenMotionClips"],"tilt"))
    if "camera_motion" in kinds:
        changes.extend(read_tracks(raw)["camera_motion"])
    return {e["id"]:e for e in changes}

