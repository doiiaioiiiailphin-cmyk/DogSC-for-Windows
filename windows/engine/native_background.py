"""Static tiles and animated layers evaluated by the original Swift renderer."""
from __future__ import annotations
import ctypes as c
from functools import lru_cache
import numpy as np
from PySide6.QtCore import Qt,QPointF,QRectF
from PySide6.QtGui import QColor,QPainter,QPen
from .native_chrome import _alpha,_D,_P,_I,_N,_WIDTH,_api,_Texture
from .native_core import library
from .errors import EngineError

NAMES=("obsidianGrid","engineeringWhiteGrid","midnightDots","architecturalDots",
       "isometricMesh","cyberDriftGrid","starfieldDots","auroraFluid")
ANIMATED=frozenset(NAMES[5:])


@lru_cache(maxsize=1)
def _binding():
    fn=library().dogsc_background
    fn.argtypes=(_I,_D,_D,_D,_D,_D,_P,_N)
    fn.restype=_N
    return fn


def graph(preset,w,h,scale,opacity,time):
    slot=NAMES.index(preset) if preset in NAMES else 0
    packet=(_D*(_WIDTH*12))()
    n=_binding()(slot,w,h,scale,opacity,time,packet,len(packet))
    if not 0<n<=12:raise EngineError("无法生成画布背景。")
    return np.ctypeslib.as_array(packet)[:n*_WIDTH].reshape(n,_WIDTH)


@lru_cache(maxsize=24)
def _tile(step,zoom,mode,weight,x,y,w,h):
    side=round(step*zoom)
    image=_alpha(side,side)
    r=QRectF(x,y,w,h)
    with QPainter(image) as paint:
        paint.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint.translate(0,side)
        paint.scale(zoom,-zoom)
        if mode==2:
            paint.setBrush(Qt.GlobalColor.white)
            paint.setPen(Qt.PenStyle.NoPen)
            paint.drawEllipse(r)
        else:
            pen=QPen(QColor("white"))
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setWidthF(weight)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            paint.setPen(pen)
            if mode==1:
                paint.drawRect(r)
            elif mode==3:
                paint.drawLine(r.topLeft(),r.bottomRight())
                paint.drawLine(r.bottomLeft(),r.topRight())
            else:raise EngineError("画布背景样式无效。")
    return image


def paint(image,preset,scale,opacity,t):
    w,h=image.width(),image.height()
    rows=graph(preset,w,h,scale,opacity,t)
    textures=(_Texture*len(rows))()
    held=[]
    for i,row in enumerate(rows):
        if row[0]==14:
            a=row[8:]
            plane=_tile(a[0],a[1],a[4],a[5],*a[10:14])
            held.append(plane)
            ptr=c.addressof(c.c_ubyte.from_buffer(plane.bits()))
            textures[i]=_Texture(ptr,plane.width(),plane.height(),plane.bytesPerLine())
    ptr=c.addressof(c.c_ubyte.from_buffer(image.bits()))
    status=_api()[2](ptr,w,h,image.bytesPerLine(),0,h,1,rows.ctypes.data_as(_P),len(rows),textures)
    if status!=1:raise EngineError("无法合成画布背景。")
