"""RecorderCore frame snapshots shared by the renderer and the editor hit tests.

The immutable Swift graph receives the same v28 JSON projection as Save As.
File handles and decoded media stay with the Windows session.
"""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
import json
import math
from pathlib import Path
from threading import RLock
import weakref

from PySide6.QtCore import QRectF, QPointF
from PySide6.QtGui import QPolygonF, QTransform

from .errors import EngineError
from .native_core import library

_DOUBLE=c.c_double
_ROW=_DOUBLE*8
_PACKET=116
_TEXTURE=("none","crt","vhs","fisheye","film","macro","prism")


@lru_cache(maxsize=1)
def _binding():
    n=c.c_ssize_t
    pointer=c.c_void_p
    doubles=c.POINTER(_DOUBLE)
    mod=library()
    make=mod.dogsc_scene_create
    make.argtypes=(c.c_char_p,n,c.POINTER(pointer),n,pointer,c.c_char_p,n)
    make.restype=pointer
    tick=mod.dogsc_scene_evaluate
    tick.argtypes=(pointer,doubles,doubles,n)
    tick.restype=c.c_int32
    close=mod.dogsc_scene_release
    close.argtypes=(pointer,)
    close.restype=None
    return make,tick,close


class Snapshot:
    def __init__(self,document,tracks=(),layers=None):
        make,self.evaluate,close=_binding()
        raw=json.dumps(document,allow_nan=False,separators=(",",":"),ensure_ascii=False).encode("utf8")
        refs=(c.c_void_p*len(tracks))(*(p.ptr if p is not None else None for p in tracks))
        error=c.create_string_buffer(2048)
        self.handle=make(raw,len(raw),refs,len(tracks),layers.ptr if layers else None,error,len(error))
        if not self.handle:raise EngineError("RecorderCore " + error.value.decode("utf-8","replace"))
        weakref.finalize(self,close,self.handle)
        self.output=_DOUBLE*(_PACKET+(layers.output._length_ if layers else 0))

    def frame(self,time,w,h,aspect,camera=(0,0),geometry_aspect=0.,layout_aspect=0.):
        buf=self.output()
        args=_ROW(time,w,h,aspect,*camera,geometry_aspect,layout_aspect)
        if not self.evaluate(self.handle,args,buf,len(buf)):raise EngineError("RecorderCore 无法计算画面。")
        return tuple(buf)


def _valid_style(style):
    if style.get("image"):return style|{"image":"assets/project-background"}
    return style


def _source_aspect(clip,fallback):
    w=clip.get("source_width") or clip.get("width")
    h=clip.get("source_height") or clip.get("height")
    if w and h:return w/h
    path=clip.get("path")
    if path:
        from .inspection import _dimensions
        try:
            w,h=_dimensions(path)
            return w/h
        except (OSError,ValueError,RuntimeError):pass
    return fallback


def _scene_effects(project):
    """Only identity and layout enter the native camera/overlay evaluator."""
    from formats.common import uuid_for
    out=[]
    for effect in project.get("effects",()):
        if effect.get("type") in ("zoom","tilt"):
            out.append(effect)
        elif effect.get("type")=="video" and effect.get("path") and not effect.get("hidden") and effect.get("enabled",True):
            shot={k:effect[k] for k in ("type","start","duration","in","speed","x","y","w","h","opacity",
                "layer","shape","media_rotation","video_aspect","mask_radius","radius","focus_x","focus_y","content_scale",
                "camera_mode","legacy_minimum_aspect") if k in effect}
            ident=uuid_for(effect.get("id") or f"effect-{len(out)}")
            shot.update(id=ident,path=f"assets/video-{ident}.mp4")
            out.append(shot)
    return out


@lru_cache(maxsize=2)
def _motion_base(project_id, raw):
    """Keep immutable v28 bytes only. Each new scene owns its decoded graph."""
    from formats.project import build_mac
    graph=build_mac(json.loads(raw))
    graph.pop("createdAt",None)
    return json.dumps(graph,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf8")


def _motion_graph(projected, project_id):
    """Only the two movement tracks vary during a normal screen pose drag."""
    from formats.effects import write_effects
    from formats.project import build_mac
    from formats.resources import Resources
    effects=projected["effects"]
    clips=projected["clips"]
    if (not isinstance(project_id,str) or not 0<len(project_id)<=128
            or not any(e["type"]=="tilt" for e in effects)
            or any(e["type"] not in ("tilt","zoom") for e in effects)
            or not 0<len(clips)<=128
            or any(not c["path"] or c.get("inserted_id")
                   or type(c.get("speed",1)) not in (int,float)
                   or c.get("speed",1)<=0 for c in clips)):
        return build_mac(projected)
    # The projected sources use logical names. File handles, aspect, pointer
    # timestamps and camera metadata are resolved independently for every miss.
    static=projected|{"effects":[]}
    raw=json.dumps(static,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf8")
    if len(raw)>256*1024:
        return build_mac(projected)
    graph=json.loads(_motion_base(project_id,raw))
    tracks=write_effects(projected,Resources(projected))
    for name in ("zoomClips","screenMotionClips"):
        graph["timeline"][name]=tracks[name]
    return graph


def _payload(project, *, reuse=False):
    # No I/O in build_mac's in-memory mode. Logical source paths retain identity
    # across repeated cuts while staying independent of user file and folder names.
    from formats.project import build_mac
    from formats.common import PRIMARY
    width,height=int(project.get("width") or 1920),int(project.get("height") or 1080)
    fps=round(project.get("fps") or 30)
    effects=[e if not e.get("follow") else e|{"automatic":True} for e in _scene_effects(project)]
    projected={key:project[key] for key in ("ratio","custom_ratio","camera_motion","screen_effects","camera_only","capture_fps") if key in project}
    projected.update(width=width,height=height,fps=fps,style=_valid_style(project.get("style") or {}),
                     effects=effects,clips=[])
    files={}
    sources=[]
    end=0.
    for i,original in enumerate(project["clips"]):
        token=(str(original.get("source_id") or ""),str(original.get("path") or ""),
               str(original.get("pointer") or ""),str(original.get("camera") or ""))
        key=files.setdefault(token,len(files))
        start=original.get("start",end)
        duration=float(original.get("duration",0.))
        if duration<=0:continue
        gap=start-end
        if gap>1.e-6:
            projected["clips"].append(dict(id=f"gap-{i}",path="",duration=gap,start=end,speed=1.,style={}))
            sources.append(None)
        end=start+duration
        clip={name:original[name] for name in ("speed","in","sync","offsets","crop","media_rotation","source_id","camera_only","capture_fps") if name in original}
        clip.update(id=original.get("id") or f"segment-{i}",style=_valid_style(original.get("style") or {}),
                    duration=duration,start=start,path=f"media/screen-{key}.mp4" if original.get("path") else "")
        if original.get("camera"):clip["camera"]=f"media/camera-{key}.mp4"
        if original.get("pointer"):clip["pointer"]=f"events/pointer-{key}.jsonl"
        if original.get("inserted_id") and (original.get("path") or original.get("overlay_tail")):
            clip.update(inserted_id=original["inserted_id"],uses_frame_style=original.get("uses_frame_style",False),
                        source_duration=max(float(original.get("source_duration") or 0.),clip.get("in",0.)+clip.get("speed",1.)*duration),
                        source_width=original.get("source_width") or width,source_height=original.get("source_height") or height)
            for field in ("inserted_image","freeze_baked","native_in","native_rate"):
                if field in original:clip[field]=original[field]
        projected["clips"].append(clip)
        sources.append(original)
    graph=_motion_graph(projected,project.get("id")) if reuse else build_mac(projected)
    graph.pop("createdAt",None)
    seq=graph["timeline"]["sourceSequence"]["segments"]
    descriptors={}
    paths={}
    for segment,clip in zip(seq,sources,strict=True):
        if clip is None or segment.get("media"):continue
        sid=segment.get("sourceID") or PRIMARY
        span=max(.001,segment["sourceStart"]+segment["sourceDuration"],float(clip.get("source_duration") or 0.))
        if sid not in descriptors:
            descriptors[sid]=dict(id=sid,aspect=_source_aspect(clip,width/height),duration=span)
            paths[sid]=clip.get("pointer")
        entry=descriptors[sid]
        entry["duration"]=max(span,entry["duration"])
        if clip.get("camera"):
            entry["cameraDuration"]=float(clip.get("camera_duration") or
                                          max(entry["duration"]+abs((clip.get("offsets") or {}).get("camera",0)),.001))
    payload=dict(project=graph,sources=list(descriptors.values()),framesPerSecond=max(1,fps),
                 duration=max(end,float(project.get("duration") or 0.),.001))
    return payload,tuple(paths.values())


def _track(path):
    if not path:return None
    from .inspection import _pointer
    stats=Path(path).stat()
    return _pointer(str(path),stats.st_size,stats.st_mtime_ns).model


def snapshot(project,layers=None, *, reuse=False):
    packet,paths=_payload(project,reuse=reuse)
    return Snapshot(packet,tuple(map(_track,paths)),layers)


def _key(project):
    # Extract render decisions only. The cache is independent of paths for unrelated
    # media, thumbnails, subtitle strings, editor selections and undo history.
    items=[{k:e[k] for k in ("id","source_id","style","start","duration","in","speed","crop","media_rotation","sync","offsets",
            "source_width","source_height","width","height","source_duration","camera_duration","inserted_id",
            "uses_frame_style","path","camera","pointer","camera_only","inserted_image","freeze_baked",
            "native_in","native_rate","overlay_tail","capture_fps") if k in e} for e in project.get("clips",())]
    motions=_scene_effects(project)
    view={k:project[k] for k in ("id","style","width","height","duration","fps","ratio","custom_ratio",
                                "camera_motion","screen_effects","camera_only","capture_fps") if k in project}
    view.update(clips=items,effects=motions)
    files=[]
    for path in dict.fromkeys(str(e["pointer"]) for e in items if e.get("pointer")):
        st=Path(path).stat()
        files.append((path,st.st_size,st.st_mtime_ns))
    return json.dumps(view,separators=(",",":"),ensure_ascii=False,default=str,allow_nan=False),tuple(files)


@lru_cache(maxsize=10)
def _compiled(key,layers):
    return snapshot(json.loads(key[0]),layers,reuse=True)


# functools.lru_cache can run its factory twice on a concurrent miss. The
# editor and preview request the same revision simultaneously during a drag.
# Stripe locks avoid retaining a per-revision lock or serializing all exports.
_build_locks=tuple(RLock() for _ in range(32))


def _cached(key,layers):
    with _build_locks[hash(key)%len(_build_locks)]:
        return _compiled(key,layers)


def _clear_scenes():
    _compiled.cache_clear()
    _motion_base.cache_clear()


_cached.cache_clear=_clear_scenes
_cached.cache_info=_compiled.cache_info


def resolve(project,clip,effects,time,width,height,style):
    from . import native_layers,stickers
    from .inspection import _dimensions,camera_crop
    images,masks,legacy=stickers.descriptors(effects)
    deck=native_layers._track(images,masks,False) if (images or masks) and not legacy else None
    scene=_cached(_key(project),deck)
    video_aspect=_source_aspect(clip,width/height)
    camera=(0.,0.)
    if clip.get("camera") and style["camera_visible"]:
        try:
            rect=camera_crop(*_dimensions(clip["camera"]),style)
            camera=rect.width(),rect.height()
        except (OSError,RuntimeError,ValueError):
            pass
    frame=scene.frame(time,width,height,video_aspect,camera)
    style["_scene"]=frame
    style["opening_x"],style["opening_y"]=frame[30:32]
    style["border_opacity"]=frame[18]
    style["shadow"]=frame[24]
    if deck:
        return native_layers.read_frame(effects,images,masks,time,frame[_PACKET:])
    return stickers.sample(effects,time,suppress_initial=bool(style.get("opening_stickers")))


def projection(frame):
    outer=QRectF(*(frame[47:51] if frame[46] else frame[4:8]))
    before=QPolygonF([outer.topLeft(),outer.topRight(),outer.bottomRight(),outer.bottomLeft()])
    after=QPolygonF([QPointF(*frame[i:i+2]) for i in range(8,16,2)])
    # SharedFrameRenderer.isIdentityProjection uses 0.35 canvas points.
    if all(abs(a.x()-b.x())<=.35 and abs(a.y()-b.y())<=.35 for a,b in zip(before,after)):
        return QTransform()
    transform=QTransform()
    if not QTransform.quadToQuad(before,after,transform):
        raise EngineError("无法投影屏幕画面。")
    return transform


def screen_pose(layout,style):
    from .geometry import Pose
    f=style["_scene"]
    rect=QRectF(*f[4:8])
    zoom=rect.width()/max(1.e-8,f[2])
    units=f[25]/22 if f[25]>0 else min(layout.width,layout.height)/1080.*style["scale"]*zoom
    return Pose(rect,projection(f),units,f[16],zoom,f[19],f[32])


def chrome(frame):
    outer=QRectF(*frame[47:51])
    toolbar=frame[54]
    bezel=max(0.,frame[55]-frame[47]) if not toolbar else 0.
    return outer,frame[59],frame[60],toolbar,bezel


def optical(style,width,height):
    f=style["_scene"]
    strength=15*min(width,height)/1080
    style.update(vignette=f[36],focus=f[37]/max(1.e-8,strength),focus_angle=math.degrees(f[38]),
                 texture_strength=f[39],scanline=f[40],texture=_TEXTURE[int(f[41])])
    return bool(f[36] or f[37] or f[39] or f[32] or f[33] or f[34] or f[35] or f[76])
