"""Live TitleDesignSurface. The editor never evaluates a title page in-process."""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
import math
from copy import deepcopy

from PySide6.QtCore import Qt, QPointF, QRectF, QByteArray, QTimer
from PySide6.QtGui import QImage, QPainter, QColor, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from . import title_design as art, title_templates as tmpl
from .theme import ink, tr
from .jobs import Job


def rect_for(part,area):
    c=part["clip"]
    if part["primary"]:
        f=part.get("framing",{})
        k=min(4.,max(.25,f.get("scale",1.)))
        x,y=((1-k)*f.get(axis,.5)+k/2 for axis in ("x","y"))
    else:
        k=c["width"]
        x,y=c["position"]["x"],c["position"]["y"]
    return QRectF(area.x()+(x-k/2)*area.width(),area.y()+(y-k/2)*area.height(),
                  area.width()*k,area.height()*k)


def backdrop(p,r):
    step=max(6.,min(16.,r.width()/28))
    p.fillRect(r,QColor("#2d2d2d"))
    color=QColor(255,255,255,11)
    for j in range(math.ceil(r.height()/step)):
        for i in range(j%2,math.ceil(r.width()/step),2):
            p.fillRect(QRectF(r.x()+step*i,r.y()+step*j,step,step),color)


def _frames(t,part,times,resources,cache,w,h,cancel,pages):
    from .title_scenes import _source
    from motion.render import preview_motion
    c=part["clip"]
    times=[(x-c["timing"]["startTime"])*c["playbackRate"]+c["timeOffset"] for x in times]
    canvas=bool(part.get("design"))
    def page():
        from motion import MotionDocument
        html,values,seconds=_source(resources,t,part)
        doc=MotionDocument.parse(html)
        span=max(doc.duration,seconds,float(values.get("dogscTitleSpan",0)) if canvas else 0.)
        edits=deepcopy(c["elementEdits"])
        for e in edits.values():
            if e.get("image"):
                e["image"]="data:image/png;base64,"+base64.b64encode(t["files"][e["image"]]).decode()
        return doc,values,edits,span
    if pages is not None:
        def source():
            doc,values,edits,span=page()
            return doc.standalone(resources,values=values,duration=span,edits=edits),canvas,span
        return [pages.frame(c["id"],w,h,source,x,cancel) for x in times]
    doc,values,edits,span=page()
    return preview_motion(dict(width=w,height=h,fps=30),resources,cache,doc,times,values=values,
                          edits=edits,duration=span,cancel=cancel,title_canvas=canvas)


class _StickerPreview:
    """Feed the programme's sticker compositor the template's embedded PNGs."""
    geometry=None

    def __init__(self,files):
        self.files=files
        self._text=OrderedDict()

    @property
    def media(self):
        return self

    def asset(self,path):
        return path if path in self.files else ""

    def frame(self,path,*args,**kwargs):
        from engine.typography import cached
        return cached(self._text,("png",path),lambda:QImage.fromData(self.files[path]))

    def info(self,path):
        image=self.frame(path)
        return dict(width=image.width(),height=image.height())


def preview(t,resources,cache,times,w,h,cancel,pages=None):
    """Silent layer stack used by group previews, posters and hover loops."""
    area=QRectF(0,0,w,h)
    frames=[QImage(w,h,QImage.Format.Format_ARGB32_Premultiplied) for _ in times]
    for frame in frames:
        frame.fill(Qt.GlobalColor.black if tmpl.primary(t) else Qt.GlobalColor.transparent)
    parts=[(m["clip"]["layerIndex"] if not m["primary"] else -10001,1,m["clip"]["id"],m)
           for m in t["motions"]]
    if t["stickers"]:
        from engine.overlays import _visual
        from engine.stickers import sample
        from formats.effects import read_effects
        renderer=_StickerPreview(t["files"])
        effects=read_effects(dict(stickerClips=t["stickers"]),renderer,w,h)
        states=[sample(effects,x)[0] for x in times]
        parts.extend((fx["layer"],0,fx["id"],i) for i,fx in enumerate(effects))
    for _,motion,_,part in sorted(parts):
        if cancel():
            raise InterruptedError()
        if not motion:
            for i,state in enumerate(states):
                if cancel():
                    raise InterruptedError()
                if fx:=state.get(part):
                    _visual(frames[i],renderer,fx,times[i])
            continue
        c=part["clip"]
        start,span=c["timing"]["startTime"],c["timing"]["duration"]
        indices=[i for i,x in enumerate(times) if start<=x<start+span]
        if not indices:
            continue
        poses=_frames(t,part,[times[i] for i in indices],resources,cache,w,h,cancel,pages)
        target=rect_for(part,area)
        for j,i in enumerate(indices):
            if cancel():
                raise InterruptedError()
            image=QImage.fromData(poses[j])
            with QPainter(frames[i]) as p:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.setOpacity(1. if part.get("primary") else c.get("opacity",1.))
                p.drawImage(target,image)
    return frames


def dragged(layer,delta,size,corner=None):
    """Resize around the opposite corner in rotated layer coordinates."""
    w,h=size.width(),size.height()
    dx,dy=delta.x(),delta.y()
    result=layer.copy()
    if w<=0 or h<=0:
        return result
    if corner:
        ux,uy=corner
        a=math.radians(layer["angle"])
        c,s=math.cos(a),math.sin(a)
        result["width"]=min(1.,max(.008,layer["width"]+ux*(c*dx+s*dy)/w))
        result["height"]=min(1.,max(.004,layer["height"]+uy*(c*dy-s*dx)/h))
        dw=(result["width"]-layer["width"])*w*ux/2
        dh=(result["height"]-layer["height"])*h*uy/2
        dx,dy=dw*c-dh*s,dw*s+dh*c
    result["x"]=min(1.,max(0.,layer["x"]+dx/w))
    result["y"]=min(1.,max(0.,layer["y"]+dy/h))
    return result


class Stage(QWidget):
    def __init__(self,workshop):
        super().__init__()
        self.model=workshop
        self.setMouseTracking(True)
        self.proc=None
        self.busy=False
        self.last=None
        self.frame=QImage()
        self.hover=None
        self.grip=None
        self.closed=False
        self.job=None
        self.group_thread=None
        self.wake=QTimer(self)
        self.wake.setSingleShot(True)
        self.wake.timeout.connect(self.draw)

    def refresh(self):
        if not self.closed and not self.wake.isActive():
            self.wake.start(0)

    def load(self,source):
        from motion.render import motion_process
        self.stop_worker()
        self.proc=p=motion_process(self)
        p.readyReadStandardOutput.connect(lambda:self.read_result(p))
        p.finished.connect(lambda *_:self.failed(p))
        p.errorOccurred.connect(lambda *_:self.failed(p))
        self.busy=True
        self.write(dict(output="",width=640,height=360,fps=30,duration=1.,sample_times=[0.],
                        html=source,title_canvas=True,designer=True))

    def write(self,obj):
        data=json.dumps(obj,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()+b"\n"
        self.proc.write(data)

    def read_result(self,p):
        while p is self.proc and p.canReadLine():
            msg=json.loads(bytes(p.readLine()))
            if "error" in msg:
                self.model.problem(msg["error"])
                self.stop_worker()
                return
            if msg.get("png"):
                self.frame=QImage.fromData(QByteArray.fromBase64(msg["png"].encode("ascii")),"PNG")
                self.update()
            self.busy=False
            if self.last:
                self.send()

    def failed(self,p):
        if p is self.proc:
            self.stop_worker()
            self.model.problem(tr("标题预览已中断，调整参数后重试。"))

    def stop_worker(self):
        p,self.proc=self.proc,None
        if p:
            # Reloading a picture can retire a renderer while its last frame
            # is still drawing. Do not wait for Chromium on the editor thread.
            from PySide6.QtCore import QCoreApplication, QProcess
            if p.state()==QProcess.ProcessState.NotRunning:
                p.deleteLater()
                return
            p.setParent(QCoreApplication.instance())
            p.finished.connect(p.deleteLater)
            p.closeWriteChannel()
            QTimer.singleShot(120,p,p.kill)

    def shutdown(self):
        self.closed=True
        self.wake.stop()
        self.stop_worker()
        if self.job:
            self.job.cancel()
        if self.group_thread:
            self.group_thread.submit(self.pages.close)
            self.group_thread.shutdown(wait=False)
            self.group_thread=None

    def send(self):
        self.write(self.last)
        self.last=None
        self.busy=True

    def draw(self):
        model=self.model
        if not model.single:
            self.request_group()
            return
        design,c=model.design,model.clip
        key=(model.part["primary"],art.image_keys(design),design["style"].get("picture"))
        length=c["timeOffset"]+c["playbackRate"]*c["timing"]["duration"]
        if not self.proc or key!=self.source_key:
            try:
                self.load(art.page(model.editor.resources,design,length,not model.part["primary"],
                                   model.draft["files"],model.photo))
                self.source_key=key
            except Exception as e:
                model.problem(str(e))
                return
        ratio=model.ratio
        width=min(1920.,1080*ratio)
        # Render at the screen's physical resolution; original page units
        # and object handles continue to use the same normalized frame.
        w=max(2,round(min(width,self.canvas().width()*self.devicePixelRatioF()*1.5)))
        self.last=dict(design=design,seconds=length,selected=model.selected if model.show_pose else "",
                       size=dict(width=w,height=max(2,round(w/ratio))),
                       params=art.unpack(c["properties"]),
                       time=c["timeOffset"]+c["playbackRate"]*model.time)
        if not self.busy:
            self.send()
        self.update()

    def request_group(self):
        if self.closed:
            return
        if self.group_thread is None:
            from motion.render import PreviewPages
            self.group_thread=ThreadPoolExecutor(1,thread_name_prefix="DogSC-TitlePreview")
            self.pages=PreviewPages()
        model=self.model
        self.last=min(model.time,math.nextafter(tmpl.duration(model.draft),0.))
        if self.job:
            return
        draft,resources,cache=model.draft,model.editor.resources,model.editor.cache_dir
        current,self.last=self.last,None
        width=round(min(1080,720*model.ratio))
        height=round(width/model.ratio)
        def show(frames):
            if self.closed or not isValid(self):
                return
            self.job=None
            self.frame=frames[0]
            self.update()
            if self.last is not None:
                self.request_group()
        def error(exc):
            self.job=None
            if not self.closed and isValid(self):
                model.problem(str(exc))
        self.job=Job(lambda _,stop:preview(draft,resources,cache,[current],width,height,stop,self.pages),
                     show,error,executor=self.group_thread)

    def canvas(self):
        ratio=self.model.ratio
        w=max(2.,min(self.width()-36,self.height()*ratio))
        return QRectF((self.width()-w)/2,(self.height()-w/ratio)/2,w,w/ratio)

    def layers(self):
        area=rect_for(self.model.part,self.canvas())
        style=self.model.design["style"]
        if ratio:=style.get("layerAspect"):
            w=min(area.width(),ratio*area.height())
            h=w/ratio
            area=QRectF(area.x()+(area.width()-w)*style.get("layerX",.5),
                        area.y()+(area.height()-h)*style.get("layerY",.5),w,h)
        return area

    def handles(self):
        if not self.model.single or self.model.playing:
            return
        box=self.layers()
        for a in reversed(self.model.design["layers"]):
            transform=QTransform()
            transform.translate(box.x()+box.width()*a["x"],box.y()+box.height()*a["y"])
            transform.rotate(a["angle"])
            w,h=max(1.,box.width()*a["width"]),max(1.,box.height()*a["height"])
            selected=self.model.show_pose and a["id"]==self.model.selected
            corners=[(x,y,QPointF(w*x/2,h*y/2)) for x in (-1,1) for y in (-1,1)] if selected else []
            yield a,transform,QRectF(-w/2,-h/2,w,h),selected,corners

    def paintEvent(self,event):
        model=self.model
        r=self.canvas()
        path=QPainterPath()
        path.addRoundedRect(r,7,7)
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            p.setClipPath(path)
            part=model.part if model.single else None
            if part and part["primary"]:
                p.fillRect(r,Qt.GlobalColor.black)
            else:
                backdrop(p,r)
            if not self.frame.isNull():
                p.setOpacity(part["clip"]["opacity"] if part and not part["primary"] else 1.)
                p.drawImage(rect_for(part,r) if part else r,self.frame)
                p.setOpacity(1.)
            for a,transform,box,selected,corners in self.handles():
                if selected or a["id"]==self.hover:
                    p.save()
                    p.setTransform(transform)
                    p.setPen(QPen(QColor(ink.focus) if selected else QColor(255,255,255,204),1))
                    p.drawRect(box)
                    p.setPen(QPen(QColor(ink.focus),1.5))
                    p.setBrush(Qt.GlobalColor.white)
                    for x,y,point in corners:
                        p.drawEllipse(point,4.5,4.5)
                    p.restore()
            p.setPen(QPen(QColor(ink.divider),.75))
            p.drawPath(path)

    def hit(self,pos):
        if self.canvas().contains(pos):
            for a,t,r,selected,corners in self.handles():
                point=t.inverted()[0].map(pos)
                for x,y,corner in corners:
                    if max(abs(point.x()-corner.x()),abs(point.y()-corner.y()))<=8:
                        return a,(x,y)
                if abs(point.x())<=max(8.,r.width()/2) and abs(point.y())<=max(7.,r.height()/2):
                    return a,None
        return None,None

    def mousePressEvent(self,e):
        if e.button()==Qt.MouseButton.LeftButton and self.model.single:
            a,corner=self.hit(e.position())
            self.model.choose(a and a["id"])
            if a:
                self.grip=(e.position(),a.copy(),corner)

    def mouseDoubleClickEvent(self,e):
        a,_=self.hit(e.position())
        if a and a["kind"]=="text":
            self.model.choose(a["id"],focus=True)

    def mouseMoveEvent(self,e):
        if self.grip:
            pos,a,corner=self.grip
            self.model.set_frame(dragged(a,e.position()-pos,self.layers().size(),corner))
            return
        a,corner=self.hit(e.position())
        self.hover=a and a["id"]
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if corner else
                       Qt.CursorShape.SizeAllCursor if a else Qt.CursorShape.ArrowCursor)
        self.update()

    def mouseReleaseEvent(self,e):
        if self.grip:
            self.grip=None
            self.model.end_frame()

    def leaveEvent(self,e):
        self.hover=None
        self.update()
