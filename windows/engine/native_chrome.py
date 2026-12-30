"""Compose Windows desktop and original device frames with the Swift screen geometry."""
from __future__ import annotations
import ctypes as c
from functools import lru_cache
import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF,QRectF,Qt
from PySide6.QtGui import QImage,QPainter,QPainterPath,QPen,QColor,QFont,QFontMetricsF

from .errors import EngineError
from .native_core import library

_CAPACITY=256
_WIDTH=24
_D=c.c_double
_P=c.POINTER(_D)
_I=c.c_int
_F=c.c_float
_V=c.c_void_p
_N=c.c_ssize_t
_T=c.c_char_p


class _Texture(c.Structure):
    _fields_=[("pointer",_V),("width",_I),("height",_I),("stride",_I)]


@lru_cache(maxsize=1)
def _api():
    graph=library().dogsc_chrome
    graph.argtypes=(_T,_T,_T,_P,_I,_P,_N)
    graph.restype=_N
    path=library().dogsc_chrome_path
    path.argtypes=(_I,_P,_N)
    path.restype=_N
    native=c.CDLL(str(Path(__file__).with_name("DogSCOptics.dll")))
    render=native.dogsc_draw_chrome
    render.argtypes=(_V,_I,_I,_I,_F,_F,_F,_P,_I,c.POINTER(_Texture))
    render.restype=_I
    coverage=native.dogsc_corner_coverage
    coverage.argtypes=(_V,_I,_I,_I,_P)
    coverage.restype=_I
    return graph,path,render,coverage


def coverage(width,height,rect,radius):
    """Sample the original ContinuousCornerMask exactly at pixel centers."""
    mask=np.empty((height,width),np.uint8)
    values=(_D*5)(*rect,radius)
    if not _api()[3](mask.ctypes.data,width,height,mask.strides[0],values):
        raise EngineError("无法生成画面圆角。")
    return mask


@lru_cache(maxsize=6)
def _commands(key):
    items=(_D*(8*32))()
    n=_api()[1](key,items,len(items))
    if not 0<n<=32:raise EngineError("无法载入窗口图标。")
    return tuple(tuple(items[8*i:8*i+8]) for i in range(n))


def _alpha(w,h):
    if w<1 or h<1 or w>32768 or h>8192:raise EngineError("图层尺寸无效。")
    image=QImage(w,h,QImage.Format.Format_Alpha8)
    if image.isNull():raise EngineError("无法分配画面图层。")
    image.fill(0)
    return image


def _glyph(key,pixels):
    return _raster_glyph(_commands(key),pixels)


@lru_cache(maxsize=96)
def _raster_glyph(commands,pixels):
    side=math.ceil(pixels)+2
    plane=_alpha(side,side)
    path=QPainterPath()
    pen=QPen(Qt.GlobalColor.white)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    with QPainter(plane) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(1,side-1)
        p.scale(pixels,-pixels)
        for action,x,y,w,h,u,v,_ in commands:
            if action==1:pen.setWidthF(x)
            elif action==2:path.moveTo(x,y)
            elif action==3:path.lineTo(x,y)
            elif action==4:path.addRoundedRect(QRectF(x,y,w,h),u,v)
            elif action==5:
                # QPainterPath's positive angles point up in widget space.
                delta=(h-u)%(2*math.pi) if v else -((u-h)%(2*math.pi))
                path.arcTo(QRectF(x-w,y-w,2*w,2*w),-math.degrees(h),math.degrees(delta))
            elif action==6:path.quadTo(w,h,x,y)
            elif action==7:
                p.strokePath(path,pen)
                path=QPainterPath()
            elif action==8:
                p.fillPath(path,Qt.GlobalColor.white)
                path=QPainterPath()
    return plane


@lru_cache(maxsize=32)
def _text(value,em,weight):
    from .typography import fonts_available,_font
    if not fonts_available():
        # A console export can run without a QGuiApplication.
        from PIL import Image, ImageDraw, ImageFont
        import os
        path=Path(os.environ["WINDIR"])/"Fonts"/"msyhbd.ttc"
        face=ImageFont.truetype(str(path),max(1,round(em)))
        left,top,right,bottom=face.getbbox(value)
        w,h=max(1,right-left+2),max(1,bottom-top+2)
        dst=_alpha(w,h)
        mask=Image.new("L",(w,h))
        ImageDraw.Draw(mask).text((1-left,1-top),value,fill=230,font=face)
        np.ndarray((h,w),np.uint8,buffer=dst.bits(),strides=(dst.bytesPerLine(),1))[:]=np.asarray(mask)
        return dst
    face=_font("system","",QFont.Weight.DemiBold if weight else QFont.Weight.Medium,max(1,round(em*4)))
    scale=face.pixelSize()/em
    fm=QFontMetricsF(face)
    bounds=QRectF(0,-fm.ascent(),fm.horizontalAdvance(value),fm.ascent()+fm.descent())
    bounds=bounds.united(fm.tightBoundingRect(value))
    l,t,r,b=bounds.getCoords()
    x,y=math.floor(l/scale),math.floor(t/scale)
    plane=_alpha(math.ceil(r/scale)-x+2,math.ceil(b/scale)-y+2)
    with QPainter(plane) as p:
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setPen(QColor.fromRgbF(1,1,1,.9))
        p.setFont(face)
        p.translate(1-x,1-y)
        p.scale(1/scale,1/scale)
        p.drawText(QPointF(),value)
    return plane


def graph(key,rects,width,height,title="",address="",front=False,border=(0.,0.,0),native=(0.,0.),icon=""):
    """Resolve the complete Swift graph, including desktop glyphs and text."""
    from .windows_chrome import DESKTOP, decorate
    fn=_api()[0]
    args=(_D*23)(*rects,width,height,1,1,*border,*native)
    buf=(_D*(_WIDTH*_CAPACITY))()
    for attempt in range(2):
        n=fn(key.encode("ascii"),title.encode("utf8"),address.encode("utf8"),args,int(front),buf,len(buf))
        if n==-1:return None,()
        if not 1<=n<=_CAPACITY:raise EngineError("窗口外观生成失败。")
        rows=np.ctypeslib.as_array(buf)[:n*_WIDTH].reshape(n,_WIDTH)
        captions=rows[rows[:,0]==13]
        if not len(captions) or attempt:break
        criteria=captions[0,8:]
        label=_text((address if key.startswith("browser") else title).strip(),criteria[0],int(criteria[1]))
        args[16],args[17]=label.width(),label.height()
    images={}
    for i in np.flatnonzero(rows[:,0]>=12):
        data=rows[i]
        images[int(i)]=_glyph(int(data[8]),data[9]) if data[0]==12 else label
    if key in DESKTOP and front != 1:
        return decorate(rows,images,key,icon)
    return rows,images


def draw(rows,images,width,height,x,y,pixel=1.,source=None):
    """Render graph into an aligned rectangle, with the top edge at Core Image y."""
    if rows is None:return None
    if width<1 or height<1 or width>16384 or height>16384:raise EngineError("窗口画面尺寸无效。")
    target=QImage(width,height,QImage.Format.Format_ARGB32_Premultiplied)
    if target.isNull():raise EngineError("没有足够的空间创建画面。")
    textures=(_Texture*len(rows))()
    if source is not None:
        src=_Texture(c.addressof(c.c_ubyte.from_buffer(source.bits())),source.width(),source.height(),source.bytesPerLine())
        for i in np.flatnonzero(rows[:,0]==0):textures[int(i)]=src
    for i,plane in images.items():
        p=c.addressof(c.c_ubyte.from_buffer(plane.bits()))
        textures[i]=_Texture(p,plane.width(),plane.height(),plane.bytesPerLine())
    result=_api()[2](c.addressof(c.c_ubyte.from_buffer(target.bits())),width,height,target.bytesPerLine(),
                     x,y,pixel,rows.ctypes.data_as(_P),len(rows),textures)
    if result!=1:raise EngineError("窗口图层渲染失败。")
    return target


@lru_cache(maxsize=16)
def _card(key,geometry,size,title,address,icon,border):
    return graph(key,geometry,*size,title,address,2,border,icon=icon)


@lru_cache(maxsize=8)
def _projected(key,geometry,size,title,address,icon,border,native):
    return graph(key,geometry,*size,title,address,3,border,native,icon=icon)


def camera_drag(width,height,aspect,mirror,scale,focus,delta):
    """EditorCanvasPreview's original drag travel and centre-snapping rules."""
    fn=library().dogsc_camera_drag
    fn.argtypes=(_P,_P)
    fn.restype=_I
    out=(_D*2)()
    args=(_D*9)(width,height,aspect,mirror,scale,*focus,*delta)
    return tuple(out) if fn(args,out) else tuple(focus)


@lru_cache(maxsize=1)
def _compositor():
    module=c.CDLL(str(Path(__file__).with_name("DogSCOptics.dll")))
    paint=module.dogsc_compose_card
    paint.argtypes=(_V,_I,_I,_I,_P,_I,c.POINTER(_Texture),_P,_V)
    paint.restype=_I
    camera=library().dogsc_camera_card
    camera.argtypes=(_P,_P,_P,_N)
    camera.restype=_N
    scale=library().dogsc_shadow_scale
    scale.argtypes=(_D,_D)
    scale.restype=_D
    project=module.dogsc_project_card
    project.argtypes=(_V,_I,_I,_I,_P,_I,c.POINTER(_Texture),_P)
    project.restype=_I
    merge=module.dogsc_merge_card
    merge.argtypes=(_V,_I,_I,_I,c.POINTER(_Texture),_V,_F,_F)
    merge.restype=_I
    return paint,camera,scale,project,merge


@lru_cache(maxsize=24)
def camera_card(rect,source,declared,focus,scale,radius,border,mirror,circular,canvas,ink):
    """Placements are computed by CameraContentFill and the actual renderer."""
    args=(_D*18)(*rect,*source,*declared,*focus,scale,radius,border,mirror,circular,*canvas,ink)
    metadata=(_D*9)()
    buffer=(_D*(_WIDTH*32))()
    n=_compositor()[1](args,metadata,buffer,len(buffer))
    if not 0<n<=32:raise EngineError("无法计算摄像头边界。")
    return np.ctypeslib.as_array(buffer)[:n*_WIDTH].reshape(n,_WIDTH),tuple(metadata)


def _texture(image):
    return _Texture(c.addressof(c.c_ubyte.from_buffer(image.bits())),
                    image.width(),image.height(),image.bytesPerLine())


def _textures(rows,source,images):
    textures=(_Texture*len(rows))()
    tex=_texture(source)
    for i in np.flatnonzero((rows[:,0]==0)|(rows[:,0]==17)):textures[int(i)]=tex
    for i,plane in images.items():textures[i]=_texture(plane)
    return textures


def _premul(source):
    if source.format() not in (QImage.Format.Format_RGB32,QImage.Format.Format_ARGB32_Premultiplied):
        return source.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return source


def composite(canvas,rows,images,source,crop,opacity,shadow=None,strength=0.):
    source=_premul(source)
    textures=_textures(rows,source,images)
    args=(_D*6)(*crop,opacity,strength)
    w,h=canvas.width(),canvas.height()
    if shadow is not None:
        if shadow.shape!=(h,w) or not shadow.flags.c_contiguous or shadow.dtype!=np.uint8:
            raise EngineError("阴影尺寸无效。")
    result=_compositor()[0](c.addressof(c.c_ubyte.from_buffer(canvas.bits())),w,h,canvas.bytesPerLine(),
        rows.ctypes.data_as(_P),len(rows),textures,args,None if shadow is None else shadow.ctypes.data)
    if result!=1:raise EngineError("画面合成失败。")


def _recipe(style,pose,decoration,width,height):
    from formats.styles import FRAMES
    outer,radius,inner,toolbar,bezel=decoration
    frame=style.get("_scene") if style["fit"]=="contain" else None
    key=FRAMES.get(style["frame"],style["frame"])
    title=str(style.get("frame_title") or "")[:120]
    url=str(style.get("frame_address") or "")[:240]
    content=pose.rect
    if frame and frame[46]:
        coords=tuple(frame[47:61])
    else:
        coords=(*outer.getRect(),outer.x(),outer.y(),outer.width(),toolbar,*content.getRect(),radius,inner)
    thickness=frame[17] if frame else max(0.,style["border"]*pose.units)
    border=(thickness,style.get("border_opacity",1.),QColor(style["border_color"]).rgb() & 0xffffff)
    icon=style.get("frame_icon","") if key in ("windowLight","windowDark") else ""
    return key,coords,(width,height),title,url,icon if isinstance(icon,str) else "",border


def compose_screen(canvas,style,pose,decoration,image,crop,shadow=None):
    w,h=canvas.width(),canvas.height()
    rows,images=_card(*_recipe(style,pose,decoration,w,h))
    composite(canvas,rows,images,image,crop.getRect(),pose.opacity,shadow,style["shadow"])


def merge(canvas,layer,opacity=1.,shadow=None,strength=0.):
    w,h=canvas.width(),canvas.height()
    if shadow is not None:
        if shadow.shape!=(h,w) or not shadow.flags.c_contiguous or shadow.dtype!=np.uint8:
            raise EngineError("阴影尺寸无效。")
    plane=_texture(layer)
    result=_compositor()[4](c.addressof(c.c_ubyte.from_buffer(canvas.bits())),w,h,canvas.bytesPerLine(),
        c.byref(plane),None if shadow is None else shadow.ctypes.data,opacity,strength)
    if result!=1:raise EngineError("画面合成失败。")


def project_screen(canvas,style,pose,decoration,image,crop):
    from .drawing import surface
    from .media import image_as_array
    import cv2
    w,h=canvas.width(),canvas.height()
    frame=pose.rect
    inverse,ok=pose.projection.inverted()
    if not ok or frame.isEmpty() or crop.isEmpty():return False
    recipe=_recipe(style,pose,decoration,w,h)
    rows,images=_projected(*recipe,(crop.width(),crop.height()))
    if recipe[0]=="none":
        # directPerspectiveTransform receives transformed.extent from a
        # CIImage crop. Its destination encloses every touched pixel.
        frame=QRectF(frame.toAlignedRect())
    # Output pixel centres -> unprojected card -> native Core Image coordinates.
    mx=np.array([[inverse.m11(),inverse.m21(),inverse.m31()],
                 [inverse.m12(),inverse.m22(),inverse.m32()],
                 [inverse.m13(),inverse.m23(),inverse.m33()]])
    mx[0]=(mx[0]-frame.left()*mx[2])*(crop.width()/frame.width())
    mx[1]=(frame.bottom()*mx[2]-mx[1])*(crop.height()/frame.height())
    if not np.isfinite(mx).all() or np.max(abs(mx))>1.e9:return False
    args=(_D*13)(*crop.getRect(),*mx.ravel())
    layer=surface(w,h,False)
    image=_premul(image)
    textures=_textures(rows,image,images)
    result=_compositor()[3](c.addressof(c.c_ubyte.from_buffer(layer.bits())),w,h,layer.bytesPerLine(),
                             rows.ctypes.data_as(_P),len(rows),textures,args)
    if result!=1:return False
    mask=None
    if style["shadow"]>0:
        alpha=image_as_array(layer)[:,:,3]
        blur,offset=pose.units*22,pose.units*12
        scale=_compositor()[2](blur,min(w,h))
        sw,sh=math.ceil(w*scale),math.ceil(h*scale)
        matrix=np.array([[scale,0,.5*(scale-1)],[0,scale,sh-h*scale+offset*scale+.5*(scale-1)]])
        mask=cv2.warpAffine(alpha,matrix,(sw,sh),flags=cv2.INTER_LINEAR)
        if blur>.01:mask=cv2.GaussianBlur(mask,(0,0),blur*scale,borderType=cv2.BORDER_CONSTANT)
        if scale!=1:
            matrix[1,2]-=offset*scale
            mask=cv2.warpAffine(mask,matrix,(w,h),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP)
    merge(canvas,layer,pose.opacity,mask,style["shadow"])
    return True


def place(painter,style,pose,decoration,image,crop,width,height):
    """Clip and composite in the local plane, then project the completed card.

    Allocate only the visible rows for a large zoom. A projective transform
    may expose pixels outside the 2D frame, so intersect with its inverse.
    """
    from .drawing import surface,painting
    recipe=_recipe(style,pose,decoration,width,height)
    outer=decoration[0]
    content=pose.rect
    thickness=recipe[-1][0]
    footprint=outer.adjusted(-thickness-1,-thickness-1,thickness+1,thickness+1)
    visible=QRectF(0,0,width,height)
    if not pose.projection.isIdentity():
        inv,ok=pose.projection.inverted()
        if not ok:return
        visible=inv.mapRect(visible).adjusted(-2,-2,2,2)
    area=footprint.intersected(visible).toAlignedRect()
    if area.isEmpty():return
    rows,images=_card(*recipe)
    # Keep the source resolution for ordinary cards. A projected plane
    # larger than the output may have an unbounded inverse near its horizon.
    pixel=max(1.,area.width()/max(width*2,4096),area.height()/max(height*2,4096),
              math.sqrt(area.width()*area.height()/16777216))
    left,top=area.x(),area.y()
    w,h=math.ceil(area.width()/pixel),math.ceil(area.height()/pixel)
    layer=surface(w,h,False)
    with painting(layer) as p:
        p.scale(1/pixel,1/pixel)
        p.translate(-left,-top)
        p.drawImage(content,image,crop)
    frame=draw(rows,images,w,h,left,height-top,pixel,source=layer)
    painter.drawImage(QRectF(left,top,w*pixel,h*pixel),frame)
