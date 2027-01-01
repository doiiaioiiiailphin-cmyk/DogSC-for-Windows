"""EditorMaskFramingPad.swift, handling positions in pre-mirror source coordinates."""
from __future__ import annotations

from copy import deepcopy
from math import ceil, exp

import shiboken6
from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from engine.clocks import track_range
from engine.drawing import blurred, color, shaped, surface
from engine.geometry import source_time
from engine.inspection import camera_crop
from engine.sync import stamp
from .crop_transport import read_frame
from .document import clamp
from .jobs import Job
from ui_motion import Motion, continuous
from .overlays import ScrubValue
from .theme import font, glyph, ink, row, tool, tr


def mask_layout(size, source_aspect, mask_aspect, position, scale):
    # EditorMaskFramingPad.fittedMaskRect, imageLayout, CameraContentFill.
    aspect=clamp(mask_aspect,.4,2.5)
    height=max(1.,min(size.height()-32,(size.width()-48)/aspect))
    frame=QRectF(0.,0.,height*aspect,height)
    frame.moveCenter(QPointF(size.width()/2,size.height()/2))
    ratio=clamp(source_aspect,.3,3.)
    h=max(frame.width()/ratio,frame.height())*1.01*scale
    w=h*ratio
    image=QRectF(frame.left()-(w-frame.width())*position[0],
                 frame.top()-(h-frame.height())*position[1],w,h)
    return frame,image


def panned(axis,delta,image,mask,mirrored=False):
    distance=max(image-mask,mask*.35)
    raw=clamp(axis+(1 if mirrored else -1)*delta/distance,0.,1.)
    return .5 if abs(raw-.5)<=clamp(6/distance,.015,.05) else raw


class FramingPad(QWidget):
    def __init__(self,ui,values,source_aspect,mask_aspect,radius,mirror,change,keys,scale_range=(1.,3.)):
        super().__init__()
        self.ui=ui
        self.values=values
        self.keys=keys
        self.source_aspect=source_aspect
        self.mask_aspect=mask_aspect
        self.mirror=mirror
        self.radius=radius
        self.scale_range=scale_range
        self.change=change
        self.origin=None
        self.drag=None
        self.image=QImage()
        self._edge_key=None
        self._hover=Motion(self,"hover",lambda _:self.update())
        self._axes=[]
        self.keyframe=None
        self.setFixedHeight(168)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setToolTip(tr("拖动画面调整蒙版内构图，双指捏合缩放，双击重置"))

    def fetch(self,clip,t,style,video=False):
        if not clip:
            return
        item=deepcopy(clip)
        path=item.get("path" if video else "camera")
        if not path:
            return
        source=source_time(item,t)
        key=(item.get("id"),source,path)
        if self.keyframe==key:
            return
        self.keyframe=key

        def read(progress,cancel):
            when=source if video else stamp(item,"camera",source,track_range(item,"camera"))
            if when<0 or cancel():
                return
            image=read_frame(path,when)
            if not video and style.get("camera_crop"):
                image=image.copy(camera_crop(image.width(),image.height(),style))
            return image

        def complete(img):
            if shiboken6.isValid(self) and self.keyframe==key and img is not None:
                self.image=img
                self.update()
        Job(read,complete)

    def frames(self):
        x,y,z=self.keys
        return mask_layout(self.size(),self.source_aspect,self.mask_aspect,
                           (self.values.get(x,.5),self.values.get(y,.5)),self.values.get(z,1.))

    def _outline(self,mask,radius,active):
        # The shadow belongs to the aperture stroke alone. Panning or zooming
        # the preview beneath it does not invalidate this small cached layer.
        dpr=self.devicePixelRatioF()
        key=(self.size(),dpr,mask,radius,active)
        if self._edge_key!=key:
            width=1.5 if active else 1.
            inset=width/2
            path=shaped(mask.adjusted(inset,inset,-inset,-inset),max(0.,radius-inset))
            layer=surface(ceil(self.width()*dpr),ceil(self.height()*dpr),False)
            layer.setDevicePixelRatio(dpr)
            with QPainter(layer) as shadow:
                shadow.setRenderHint(QPainter.RenderHint.Antialiasing)
                shadow.translate(0,.5)
                shadow.setPen(QPen(color("black",.22),width))
                shadow.drawPath(path)
            self._edge_shadow=blurred(layer,2*dpr)
            self._edge_shadow.setDevicePixelRatio(dpr)
            self._edge_path=path
            self._edge_key=key
        return self._edge_shadow,self._edge_path

    def paintEvent(self,event):
        mask,image=self.frames()
        radius=min(mask.width(),mask.height())*self.radius
        boundary=continuous(QRectF(self.rect()),10)
        # The editable radius can be fractional and exceed the fixed UI contour table.
        aperture=shaped(mask,radius)
        active=self.drag is not None or self.origin is not None or any(x.hasFocus() for x in self._axes)
        hover=clamp(self._hover.current,0.,1.)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.setClipPath(boundary)
            p.fillPath(boundary,color(ink.title,.05))
            for full in (False,True):
                p.save()
                if full:
                    p.setClipPath(aperture,Qt.ClipOperation.IntersectClip)
                else:
                    p.setOpacity(.28)
                if self.mirror:
                    p.translate(2*mask.center().x(),0)
                    p.scale(-1.,1.)
                if self.image.isNull():
                    p.fillRect(image,color(ink.title,.08))
                    center=mask.center()
                    glyph(p,"person.crop.rectangle",QRectF(center.x()-14,center.y()-14,28,28),ink.mark)
                else:
                    p.drawImage(image,self.image)
                p.restore()
            if self.drag:
                p.save()
                p.setClipPath(aperture,Qt.ClipOperation.IntersectClip)
                p.setPen(QPen(color("#ffffff",.26),.5))
                for n in (1/3,2/3):
                    x=mask.x()+mask.width()*n
                    y=mask.y()+mask.height()*n
                    p.drawLine(QPointF(x,mask.top()),QPointF(x,mask.bottom()))
                    p.drawLine(QPointF(mask.left(),y),QPointF(mask.right(),y))
                p.restore()
                p.setPen(QPen(color(ink.action,.85),.75))
                if self.values[self.keys[0]]==.5:
                    p.drawLine(QPointF(mask.center().x(),mask.top()),QPointF(mask.center().x(),mask.bottom()))
                if self.values[self.keys[1]]==.5:
                    p.drawLine(QPointF(mask.left(),mask.center().y()),QPointF(mask.right(),mask.center().y()))
            p.setBrush(Qt.BrushStyle.NoBrush)
            shadow,outline=self._outline(mask,radius,active)
            p.drawImage(QPointF(),shadow)
            p.setPen(QPen(color(ink.action) if active else color("#ffffff",.88),1.5 if active else 1.))
            p.drawPath(outline)
            if self.drag is None and self.origin is None and hover>0:
                p.save()
                p.setOpacity(hover)
                face=font(10)
                face.setWeight(face.Weight.Medium)
                p.setFont(face)
                text=tr("拖动平移 · 双指缩放")
                width=p.fontMetrics().horizontalAdvance(text)+14
                rect=QRectF((self.width()-width)/2,self.height()-24,width,18)
                p.fillPath(shaped(rect,9),color("#000000",.42))
                p.setPen(color("#ffffff",.92))
                p.drawText(rect,Qt.AlignmentFlag.AlignCenter,text)
                p.restore()
            p.setPen(QPen(color(ink.focus,.75 if active else .08+.27*hover),.5))
            p.drawPath(shaped(QRectF(self.rect()).adjusted(.25,.25,-.25,-.25),9.75))

    def enterEvent(self,event):
        self._hover.play(1.)
        super().enterEvent(event)

    def leaveEvent(self,event):
        self._hover.play(0.)
        super().leaveEvent(event)

    def eventFilter(self,widget,event):
        if event.type() in (QEvent.Type.FocusIn,QEvent.Type.FocusOut):
            self.update()
        return super().eventFilter(widget,event)

    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton or self.ui.doc._gesture:
            return
        x,y,z=self.keys
        self.drag=(event.position(),self.values.get(x,.5),self.values.get(y,.5))
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.ui.doc.begin("调整蒙版内取景")
        self.update()

    def mouseMoveEvent(self,event):
        if not self.drag:
            return
        mask,image=self.frames()
        start,x,y=self.drag
        delta=event.position()-start
        self.change(panned(x,delta.x(),image.width(),mask.width(),self.mirror),
                    panned(y,delta.y(),image.height(),mask.height()))

    def finish(self,cancel=False):
        if self.drag is None and self.origin is None:
            return
        self.drag=self.origin=None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.ui.doc.commit(cancel=cancel)
        self.update()

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.finish()

    def mouseDoubleClickEvent(self,event):
        self.finish()
        self.change(.5,.5,1.)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape and self.drag:
            self.finish(True)
            return
        super().keyPressEvent(event)

    def hideEvent(self,event):
        self.finish()
        super().hideEvent(event)

    def wheelEvent(self,event):
        self.scale_by(event.angleDelta().y()/120*.12)
        event.accept()

    def scale_by(self,change):
        updated=clamp(self.values.get(self.keys[2],1.)*exp(change),*self.scale_range)
        self.change(None,None,updated)

    def event(self,event):
        if event.type()==QEvent.Type.NativeGesture:
            kind=event.gestureType()
            if kind==Qt.NativeGestureType.ZoomNativeGesture:
                if self.origin is None and not self.ui.doc._gesture:
                    self.origin=self.values.get(self.keys[2],1.)
                    self.ui.doc.begin("调整蒙版内素材缩放")
                if self.origin is not None:
                    self.scale_by(event.value())
                return True
            if kind==Qt.NativeGestureType.EndNativeGesture and self.origin is not None:
                self.finish()
                return True
        return super().event(event)


def framing_controls(ui,pad,axis,change):
    layout=row(gap=8)
    fields=row(gap=6)
    for key,name in zip(pad.keys,("X","Y")):
        spec=(key,name,"蒙版取景 "+name,pad.values.get(key,.5),0.,100.,100.,"%",0)
        control=ScrubValue(ui,spec,lambda value,k=key:axis(k,value))
        control.box.setFixedHeight(30)
        control.box.layout().setContentsMargins(9,0,9,0)
        control.box.setStyleSheet(f"QWidget#group{{background:{ink.control};border-radius:8px;}}")
        control.editor.installEventFilter(pad)
        pad._axes.append(control.editor)
        fields.addWidget(control.box,1)
    layout.addLayout(fields,1)
    reset=tool("scope","重置蒙版内取景",lambda:change(.5,.5,1.),32,18,ink.title)
    reset.setFixedHeight(30)
    disabled="255,255,255" if ink.dark else "0,0,0"
    reset.setStyleSheet(f"QToolButton{{background:{ink.control};border-radius:8px;}}"
                        f"QToolButton:hover{{background:{ink.hover};}}"
                        f"QToolButton:pressed{{background:{ink.down};}}"
                        f"QToolButton:disabled{{background:rgba({disabled},4);}}")
    layout.addWidget(reset)
    ui.form.addLayout(layout)
    return reset


def camera_framing(ui,camera,source_aspect):
    shape=camera["shape"]
    mask_aspect={"横向":1.5,"纵向":.72,"原始比例":source_aspect}.get(shape,1.)
    radius=.5 if shape=="圆形" else .5*camera["roundness"]
    keys=("camera_focus_x","camera_focus_y","camera_scale")

    def change(x=None,y=None,z=None):
        with ui.doc.edit("调整蒙版内取景",("framing",tuple(ui.doc.selection))):
            for key,value in zip(keys,(x,y,z)):
                if value is not None:
                    ui._style_target(key)[key]=ui.values[key]=value
        for key in keys[:2]:
            item=ui.inputs[key]
            with QSignalBlocker(item):
                item.setValue(ui.values[key]*100)
        if z is not None:
            slider=ui.inputs[keys[2]]
            slider.setValue(round(z*100))
        if ui.scope_button:
            ui._update_scope()
        reset.setEnabled(any(abs(ui.values[k]-d)>1e-6 for k,d in zip(keys,(.5,.5,1.))))
        pad.update()

    def axis(key,value):
        change(value if key==keys[0] else None,value if key==keys[1] else None)

    pad=FramingPad(ui,ui.values,source_aspect,mask_aspect,radius,camera["isMirrored"],change,keys)
    ui.inputs["camera_framing_pad"]=pad
    ui.form.addWidget(pad)
    pad.fetch(ui.item,ui.doc.position,ui.values)
    ui.form.addSpacing(9)
    reset=framing_controls(ui,pad,axis,change)
    reset.setEnabled(any(abs(ui.values[k]-d)>1e-6 for k,d in zip(keys,(.5,.5,1.))))
    ui.form.addSpacing(10)

    def scale(value):
        ui._write("camera_scale",value)
        reset.setEnabled(any(abs(ui.values[k]-d)>1e-6 for k,d in zip(keys,(.5,.5,1.))))
        pad.update()
    ui.slider("蒙版内素材缩放","camera_scale",1.,3.,1.,"×",1.,2,fn=scale)

