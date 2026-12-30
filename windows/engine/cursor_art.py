"""Display the DogSC app's cursor rasters using the linked RecorderCore measurements."""
from __future__ import annotations
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile
import json
import math

import cv2
import numpy as np
from PySide6.QtCore import Qt,QRectF,QPointF
from PySide6.QtGui import QImage,QPainter,QPen,QRadialGradient

from .drawing import color, painting, surface
from .native_core import click_geometry, pointer_layout
from .errors import EngineError

ARCHIVE=Path(__file__).with_name("cursor_assets.zip")
ALIASES={"system":"system.automatic","automatic":"system.automatic","arrow":"system.arrow",
         "dot":"system.touch-dot","cross":"system.crosshair","none":"system.hidden"}
ROLES=("system.pointing-hand","system.ibeam","system.open-hand","system.closed-hand",
       "system.crosshair","system.not-allowed")


@lru_cache(maxsize=1)
def catalog():
    z=ZipFile(ARCHIVE)
    return z,json.loads(z.read("index.json"))["shapes"]


def resolve(name,recorded=None):
    name=ALIASES.get(name,name)
    _,shapes=catalog()
    if name=="system.automatic":
        name=recorded or "system.arrow"
    if name=="system.hidden":
        return None
    if name.startswith(("dogsc.ink.","dogsc.rounded-arrow")) and recorded in ROLES:
        alternate="dogsc.role."+name+"."+recorded
        if alternate in shapes:name=alternate
    return shapes.get(name) or shapes["system.arrow"]


@lru_cache(maxsize=96)
def _image(key):
    img=QImage.fromData(catalog()[0].read(key),"PNG")
    if img.isNull():raise EngineError("无法读取光标。")
    return img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def artwork(shape,height):
    if "image" in shape:
        return shape["image"]
    choices=shape["art"]
    key=next((k for h,k in choices if h>=height),choices[-1][1])
    return _image(key)


def tint(shape,style):
    return style.get("click_color") or ("#%06X" % shape["rgb"])


def feedback(p,center,mode,phase,height,tint_value,opacity,scale=1.,*,preview=False):
    """SharedFrameCursorRenderer and CursorClickEffectPreviewGlyph use different fills."""
    g=click_geometry(mode,phase,height,opacity,scale)
    if g is None:return
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    if mode=='glow' and not preview:
        if g[0]>0:
            r=g[0]/2
            gradient=QRadialGradient(center,r)
            gradient.setColorAt(0,color(tint_value,g[2]))
            gradient.setColorAt(1,color(tint_value,0))
            p.setBrush(gradient)
            p.drawEllipse(center,r,r)
        p.restore()
        return
    def part(b):
        size,border,alpha,fill,glow=g[b:b+5]
        if size<=0 or alpha<=.001:return
        if preview and glow>0:
            # A transparent Qt layer supplies SwiftUI's shape shadow.
            extent=math.ceil(size+border+glow*6+4)
            sprite=surface(extent,extent,False)
            with painting(sprite) as q:
                q.setBrush(color(tint_value) if fill else Qt.BrushStyle.NoBrush)
                q.setPen(QPen(color(tint_value),border) if border>0 else Qt.PenStyle.NoPen)
                q.drawEllipse(QPointF(extent/2,extent/2),size/2,size/2)
            pixels=np.frombuffer(sprite.bits(),np.uint8).reshape(extent,extent,4)
            pixels[:]=cv2.GaussianBlur(pixels,(0,0),max(.05,glow*.5),borderType=cv2.BORDER_CONSTANT)
            p.save()
            p.setOpacity(p.opacity()*.6*alpha)
            p.drawImage(center-QPointF(extent/2,extent/2),sprite)
            p.restore()
        if fill or border>=size/2:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color(tint_value,alpha))
            p.drawEllipse(center,size/2,size/2)
        elif border>0:
            radius=(size if preview else size-border)/2
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color(tint_value,alpha),border))
            p.drawEllipse(center,radius,radius)
    if g[11]>0 and g[12]>.001:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color(tint_value,g[12]))
        for x,y in ((0,-1),(0,1),(-1,0),(1,0)):
            p.drawEllipse(center+QPointF(x*g[10],y*g[10]),g[11]/2,g[11]/2)
    for i in ((0,5) if preview else (5,0)):part(i)
    p.restore()


def draw_sprite(p,center,sprite,bounds,rotation,press):
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,True)
    p.translate(center)
    if abs(rotation)>.0001:p.rotate(-math.degrees(rotation))
    p.scale(press,press)
    p.drawImage(bounds,sprite)
    p.restore()


@lru_cache(maxsize=64)
def _exposure_kernel(dx,dy):
    w,h=abs(dx)+1,abs(dy)+1
    k=np.zeros((h*2+1,w*2+1),np.uint8)
    cv2.line(k,(w-dx,h-dy),(w+dx,h+dy),255,1,cv2.LINE_AA)
    return k.astype(np.float32)/float(k.sum())


def render(p,point,shape,style,sample,edge,velocity,fps):
    metrics=(*shape["hotspot"],*shape["size"],shape["reference"])
    x,y,w,h,reference=pointer_layout(edge,style["cursor_size"],metrics)
    img=artwork(shape,h)
    target=QRectF(x,y,w,h)
    press,rotation,phase=sample[2:5]
    if phase>=0:
        feedback(p,point,style["click"],phase,reference,tint(shape,style),
                 style["click_opacity"],style["click_scale"])
    if shape.get("invert") is not None:
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
        draw_sprite(p,point,shape["invert"],target,rotation,press)
        p.restore()
    # Exposure is local to the sprite. The canvas and click ring stay sharp.
    vx,vy=velocity
    distance=math.hypot(vx,vy)/max(24,fps)
    radius=min(h*.2,max(0.,distance*.22-.45))
    if radius<=.35 or max(w,h)>768:
        draw_sprite(p,point,img,target,rotation,press)
        return
    angle=math.atan2(vy,vx)
    dx,dy=round(math.cos(angle)*radius),round(math.sin(angle)*radius)
    if not dx and not dy:
        draw_sprite(p,point,img,target,rotation,press)
        return
    half=math.ceil(math.hypot(w,h)*press+radius+3)
    image=surface(2*half,2*half,False)
    with painting(image) as q:
        draw_sprite(q,QPointF(half,half),img,target,rotation,press)
    rgba=np.frombuffer(image.bits(),np.uint8).reshape(2*half,2*half,4)
    rgba[:]=cv2.filter2D(rgba,-1,_exposure_kernel(dx,dy),borderType=cv2.BORDER_CONSTANT)
    with painting(image) as q:
        q.setOpacity(.34)
        draw_sprite(q,QPointF(half,half),img,target,rotation,press)
    p.drawImage(point-QPointF(half,half),image)
