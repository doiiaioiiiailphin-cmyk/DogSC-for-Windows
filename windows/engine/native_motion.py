"""Bridge to the stock inspector geometry, clip insertion and texture preview."""
from __future__ import annotations
import ctypes as c
from functools import lru_cache
import json

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage

from .drawing import painting, surface
from .native_core import library
from .native_scene import _cached,_key
from .errors import EngineError


@lru_cache(maxsize=1)
def _api():
    dll=library()
    change=dll.dogsc_scene_motion
    change.argtypes=[c.c_void_p,c.c_int32,c.c_double,c.c_double,c.c_double,c.POINTER(c.c_ssize_t)]
    change.restype=c.c_void_p
    demo=dll.dogsc_scene_screen_demo
    demo.argtypes=[c.c_void_p,c.c_double,c.c_double,c.c_double,c.c_int32,c.POINTER(c.c_double),c.c_ssize_t]
    demo.restype=c.c_double
    preview=dll.dogsc_texture_preview
    preview.argtypes=[c.c_double,c.c_double,c.c_double,c.POINTER(c.c_double)]
    preview.restype=c.c_int32
    return change,demo,preview


def shot(data,mode,playhead,default_scale=1.6,end=None):
    from formats.effects import _read_motion
    snapshot=_cached(_key(data),None)
    size=c.c_ssize_t()
    code=("push","pull","hold","tilt").index(mode)
    ptr=_api()[0](snapshot.handle,code,playhead,default_scale,playhead if end is None else end,c.byref(size))
    if not ptr:return None
    try:raw=json.loads(c.string_at(ptr,size.value))
    finally:library().dogsc_free_bytes(ptr)
    return next(_read_motion([raw],"tilt" if mode=="tilt" else "zoom"),None)


_BINDINGS=("display","focus","automatic","transition","exit_transition","start","duration","scale",
           "pace","screen_entrance","dynamic_tilt","limits","tilt_angles","roll","perspective")


def binding(data,item,playhead,field="display",value=0.,y=0.):
    """Return the result of one stock inspector binding, without changing the document."""
    from formats.common import uuid_for
    from formats.effects import _read_motion
    snapshot=_cached(_key(data),None)
    fn=library().dogsc_shot_binding
    fn.argtypes=[c.c_void_p,c.c_char_p,c.c_double,c.c_int32,c.c_double,c.c_double,c.POINTER(c.c_ssize_t)]
    fn.restype=c.c_void_p
    if field=="pace":value=("push","pull","hold").index(value)
    if field=="screen_entrance":value=(None,"下方","左侧","右侧","上方").index(value or None)
    size=c.c_ssize_t()
    ptr=fn(snapshot.handle,uuid_for(item["id"]).encode("ascii"),playhead,_BINDINGS.index(field),
           float(value),float(y),c.byref(size))
    if not ptr:return None
    try:raw=json.loads(c.string_at(ptr,size.value))
    finally:library().dogsc_free_bytes(ptr)
    if field in ("display","limits"):return raw
    edited=next(_read_motion([raw],item["type"]),None)
    if edited is not None:edited["id"]=item["id"]
    return edited


def geometry(*values,tilt=False):
    fn=library().dogsc_motion_geometry
    fn.argtypes=[c.c_int32,c.POINTER(c.c_double),c.c_ssize_t,c.POINTER(c.c_double),c.c_ssize_t]
    fn.restype=c.c_int32
    args=(c.c_double*10)(*values)
    out=(c.c_double*14)()
    if not fn(int(tilt),args,len(args),out,len(out)):
        raise ValueError("Invalid movement geometry")
    return tuple(out)


def envelope(data,item,playhead,width,x=-100.,y=-100.,node=-1,drag=False,frozen=0.):
    from formats.common import uuid_for
    snapshot=_cached(_key(data),None)
    render=library().dogsc_zoom_envelope
    render.argtypes=[c.c_void_p,c.c_char_p,c.POINTER(c.c_double),c.c_ssize_t,c.POINTER(c.c_ssize_t)]
    render.restype=c.c_void_p
    args=(c.c_double*7)(playhead,width,x,y,node,drag,frozen)
    size=c.c_ssize_t()
    ptr=render(snapshot.handle,uuid_for(item["id"]).encode("ascii"),args,len(args),c.byref(size))
    if not ptr:return None
    try:return json.loads(c.string_at(ptr,size.value))
    finally:library().dogsc_free_bytes(ptr)


def projected(data,playhead,elapsed,aspect,reduced=False):
    snapshot=_cached(_key(data),None)
    out=(c.c_double*116)()
    end=_api()[1](snapshot.handle,playhead,elapsed,aspect,reduced,out,len(out))
    if end<=0:raise EngineError("屏幕 3D 预览生成失败。")
    return end,tuple(out)


def texture(image,name,t):
    from .native_optics import run
    from .native_scene import _TEXTURE
    out=(c.c_double*4)()
    if not _api()[2](image.width(),image.height(),t,out):return None
    w,h,zoom,scale=out
    result=surface(int(w),int(h))
    sw,sh=image.width()*scale,image.height()*scale
    with painting(result) as p:
        p.drawImage(QRectF((w-sw)/2,(h-sh)/2,sw,sh),image)
    f=[0.]*116
    f[39:42]=.8,.5,_TEXTURE.index(name)
    f[100:106]=w/2,h/2,1.,0.,w/2,h/2
    f[108]=zoom
    f[110:112]=w/2,h/2
    run(result,f,t)
    return result
