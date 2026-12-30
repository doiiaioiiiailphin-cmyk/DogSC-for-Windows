"""Direct3D host for the Core Image effects extracted by tools/native_optics.py."""
from __future__ import annotations
from functools import lru_cache
from pathlib import Path
import ctypes as c
import math
import atexit

from .errors import EngineError
from .media import image_as_array

_UNIFORMS=c.c_float*36


@lru_cache(maxsize=1)
def binding():
    dll=c.CDLL(str(Path(__file__).with_name("DogSCOptics.dll")))
    fn=dll.dogsc_optics
    fn.argtypes=[c.c_void_p,c.c_uint,c.c_uint,c.c_uint,c.c_uint,c.POINTER(c.c_float),c.c_uint]
    fn.restype=c.c_int32
    dll.dogsc_release_optics.argtypes=[]
    dll.dogsc_release_optics.restype=None
    atexit.register(dll.dogsc_release_optics)
    return fn


def run(image,scene,t,depth=False,software=False):
    """Apply a single camera-plane or composed-canvas pass, returning its backend."""
    f=scene
    w,h=image.width(),image.height()
    kind=int(f[41])
    if not 0<=kind<=6:raise ValueError("Unknown recording lens")
    if depth and f[37]<=.15:return
    if not depth and not (kind or f[76] or f[36] or f[32]>.15 or f[33]>.15
                          or math.hypot(f[34],f[35])>.35):return
    args=_UNIFORMS(w,h,*(f[110:112] if kind==5 else f[104:106]),
        f[39],t,f[108],f[40],*f[100:104],*f[77:89],
        max(2.,min(14.,h/160)),f[36],f[76],f[109],
        f[34],f[35],f[32],f[33],*f[106:108],f[38],f[37])
    pixels=image_as_array(image)
    flags=kind|(256 if depth else 0)|(512 if software else 0)
    result=binding()(pixels.ctypes.data,w,h,image.bytesPerLine(),flags,args,len(args))
    if result<0:raise EngineError(f"Direct3D 11 画面效果处理失败 (0x{result&0xffffffff:08X})")
    return "WARP" if result else "D3D11"
