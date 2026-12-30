"""Raster adapter for SharedFrameRenderer.renderOpening in the Windows Swift module."""
from __future__ import annotations
from functools import lru_cache
import math

import cv2
import numpy as np
from PySide6.QtCore import Qt, QTextBoundaryFinder
from PySide6.QtGui import QColor, QFont, QPainterPath, QFontDatabase, QGuiApplication

from .drawing import painting, surface
from .media import image_as_array
from .native_opening import PRESETS,graph


def _lookup():
    x=np.arange(256,dtype=np.float32)/255.
    linear=np.where(x<=.04045,x/12.92,((x+.055)/1.055)**2.4)
    x=np.arange(32769,dtype=np.float32)/32768
    display=np.where(x<=.0031308,x*12.92,1.055*x**(1/2.4)-.055)
    return linear,np.rint(display*255).astype(np.uint8)


LINEAR,DISPLAY=_lookup()


def short_title(text):
    """Mirror Swift's prefix(32) on extended grapheme clusters."""
    if len(text)<=32:return text
    boundary=QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme,text)
    for _ in range(32):
        end=boundary.toNextBoundary()
        if end<0:return text
    return text.encode("utf-16-le")[:end*2].decode("utf-16-le")


def opening_focus(project,layout=None):
    """First retained click in the programme's first recording, mapped once."""
    from .inspection import _pointer
    from .sync import intervals
    from pathlib import Path
    default=(.5,.5)
    clip=next(iter(project.get("clips") or ()),None)
    if not clip or not clip.get("pointer") or clip.get("start",0)>.0001:return default
    interval=next(intervals(clip,"pointer"),None)
    if not interval:return default
    start,stop,first,speed=interval
    if speed<=0:return default
    path=Path(clip["pointer"])
    try:
        stats=path.stat()
    except OSError:
        return default
    track=_pointer(str(path),stats.st_size,stats.st_mtime_ns)
    i=int(track.click_times.searchsorted(first))
    if i>=len(track.click_times):return default
    output=start+(track.click_times[i]-first)/speed
    if output>5 or output>=stop:return default
    point=track.clicks[i]
    x,y=float(track.x[point]),float(track.y[point])
    if layout is None:return x,y
    source=layout.source
    x=(x-source.x)/source.w
    y=(y-source.y)/source.h
    if not (0.<=x<=1. and 0.<=y<=1.):return default
    return ((layout.base.x()+layout.base.width()*x)/layout.width,
            (layout.base.y()+layout.base.height()*y)/layout.height)


def _display(rgb):
    return DISPLAY[np.clip(np.rint(rgb*32768),0,32768).astype(np.int32)]


def _text_path(text):
    if not text or not QGuiApplication.instance():return QPainterPath()
    families=QFontDatabase.families()
    face=next((f for f in ("PingFang SC","Alibaba PuHuiTi 3.0","Microsoft YaHei UI") if f in families),"Segoe UI")
    f=QFont(face)
    f.setWeight(QFont.Weight.DemiBold)
    f.setPixelSize(128)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    path=QPainterPath()
    path.addText(0.,0.,f,text)
    return path


@lru_cache(maxsize=12)
def _type_mask(text,width,height,scale,margin):
    path=_text_path(text)
    image=surface(width,height,False)
    bounds=path.boundingRect()
    with painting(image) as p:
        p.translate(margin,height-margin)
        p.scale(scale,scale)
        p.translate(-bounds.left(),-bounds.bottom())
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(path,QColor("white"))
    return image_as_array(image)[:,:,3].copy()


def _transform(pixels,w,h,args,mask):
    a,b,c,d,tx,ty=args[:6]
    # Core Image is y-up at pixel boundaries. OpenCV is y-down at pixel centres.
    affine=np.array(((a,-c,tx+c*pixels.shape[0]+(a-c-1)*.5),
                     (-b,d,h-ty-d*pixels.shape[0]+(d-b-1)*.5)),np.float64)
    return cv2.warpAffine(pixels,affine,(w,h),flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT if mask else cv2.BORDER_REPLICATE)


def _blur(pixels,radius):
    if radius<.05:return pixels
    h,w=pixels.shape[:2]
    scale=max(.25,min(.5,8./radius)) if radius>8 and min(w,h)>=64 else 1.
    reduced=cv2.resize(pixels,(round(w*scale),round(h*scale))) if scale<1 else pixels
    blur=cv2.GaussianBlur(reduced,(0,0),radius*scale,borderType=cv2.BORDER_REPLICATE)
    return cv2.resize(blur,(w,h)) if scale<1 else blur


def _gradient(w,h,args):
    cx,cy,near,far=args[:4]
    x=np.arange(w,dtype=np.float32)+.5-cx
    y=h-np.arange(h,dtype=np.float32)-.5-cy
    distance=np.sqrt(x*x+(y*y)[:,None])
    return np.clip((far-distance)/max(.00001,far-near),0.,1.)


def _adjust(img,brightness,saturation):
    transform=np.eye(3,4,dtype=np.float32)*saturation
    transform[:,:3]+=(1.-saturation)*np.array([.0722,.7152,.2126],np.float32)
    transform[:,3]=brightness
    return cv2.transform(img,transform)


def _region(shape,bounds):
    h,w=shape[:2]
    x,y,width,height=bounds
    left=max(0,round(x)); right=min(w,round(x+width))
    top=max(0,h-round(y+height)); bottom=min(h,h-round(y))
    return slice(top,max(top,bottom)),slice(left,max(left,right))


def _compose(base,layer,operation,bounds):
    region=_region(base.shape,bounds)
    dest=base[region]
    if not dest.size:return base
    if operation==6:
        red,green,blue,alpha=layer[:4]
        tone=np.array((blue,green,red),np.float32)
        color=np.where(tone<=.04045,tone/12.92,((tone+.055)/1.055)**2.4)
        if alpha>=1:dest[:]=color
        else:
            dest*=1.-alpha
            dest+=color*alpha
    elif layer.ndim==2:
        alpha=layer[region].astype(np.float32)[:,:,None]/255.
        dest*=1.-alpha
        dest+=alpha
    else:
        dest[:]=layer[region]
    return base


def opening(canvas,style,t,cache):
    """Execute the graph for one picture, before compositing readable subtitles."""
    preset=style["opening"]
    if preset not in PRESETS:return
    w,h=canvas.width(),canvas.height()
    phrase=short_title(str(style.get("opening_headline") or "")).strip()
    bounds=_text_path(phrase).boundingRect().getRect() if phrase and preset=="headline" else (0.,)*4
    focus=style.get("opening_x",.5),style.get("opening_y",.5)
    nodes=graph(preset,w,h,t,style["opening_duration"],focus,phrase,bounds)
    if not nodes:return
    target=image_as_array(canvas)
    source=cv2.LUT(cv2.cvtColor(target,cv2.COLOR_BGRA2BGR),LINEAR)
    result=[]
    last={child:index for index,node in enumerate(nodes) for child in node[1] if child>=0}
    for index,(operation,links,rect,params) in enumerate(nodes):
        a,b,c=links
        if operation==0:image=source
        elif operation==1:image=_transform(result[a],w,h,params,nodes[a][0]==8)
        elif operation==2:image=_gradient(w,h,params)
        elif operation==3:image=_blur(result[a],params[0])
        elif operation==4:image=_adjust(result[a],params[0],params[1])
        elif operation==5:
            image=cv2.blendLinear(result[a],result[b],result[c],1-result[c])
        elif operation==6:image=params
        elif operation==7:image=_compose(result[b],result[a],nodes[a][0],nodes[a][2])
        elif operation==8:image=_type_mask(phrase,int(rect[2]),int(rect[3]),params[0],params[1])
        else:raise ValueError("Unknown Core Image operation")
        result.append(image)
        for dependency in links:
            if dependency!=-1 and last[dependency]==index:result[dependency]=None
    target[:,:,:3]=_display(result[-1])
