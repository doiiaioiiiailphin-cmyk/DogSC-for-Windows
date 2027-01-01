"""Movement shelf, focus map and pad for the original DogSC inspector."""
from __future__ import annotations

import math
import time
from PySide6.QtCore import Qt,QRectF,QPointF,QEvent,QTimer,QMimeData
from PySide6.QtGui import QDrag,QPainter,QColor,QPen,QPainterPath,QFont,QTransform,QImage
from PySide6.QtWidgets import QWidget,QAbstractButton,QApplication,QSizePolicy,QLineEdit
from engine.geometry import source_time
from engine.sync import stamp
from engine.drawing import painting,surface,Shadow,shaped
from engine.native_motion import projected,geometry,binding
from engine.native_scene import projection
from ui_motion import reduced,Motion,continuous
from .theme import ink,tr,font,glyph,button,label,row,col,tool
from .document import clip_at,finish,clamp
from .inspector_cards import covered
from .measurements import data,identify
from .measured_text import draw_line,measured_line
from .mixed_readout import parse_number
from .movement_edits import current,edit
from . import movement_edits as ops

CENTER=Qt.AlignmentFlag.AlignCenter
LEFT=Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignLeft
RIGHT=Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignRight
METRIC=data()["motion"]
MODES={"push":"缓推","pull":"拉远","hold":"定格放大"}


def color(key):
    values=data()["colors"]["dark" if ink.dark else "light"][key]
    return QColor.fromRgbF(*values)


def alpha(tint,opacity):
    c=QColor(tint)
    c.setAlphaF(clamp(opacity,0.,1.))
    return c


def face(size,weight=QFont.Weight.Medium):
    f=font(size)
    f.setWeight(weight)
    return f


def reference(ui,t):
    item=ui.item or {}
    if item.get("type")=="zoom" and item.get("target")=="video":
        start=item["start"]
        end=start+ops.body(item)
        videos=[c for c in ui.doc.data["effects"] if c["type"]=="video" and finish(c)>start and c["start"]<end]
        return next((c for c in reversed(videos) if c["start"]<=t<finish(c)),videos[0] if videos else None)
    if item.get("type") in ("zoom","tilt") and not item["start"]<=t<finish(item):t=item["start"]
    return clip_at(ui.doc.data,t)


def pixels(ui,c):
    return (c.get("source_width") or c.get("width") or ui.doc.data["width"],
            c.get("source_height") or c.get("height") or ui.doc.data["height"])


class PreviewSource(QWidget):
    def __init__(self,ui,max_size=(640,480),delay=0):
        super().__init__()
        self.ui=ui
        self.samples=getattr(ui.window(),"samples",None)
        self.max_size=max_size
        self.frame=None
        self.t=ui.doc.position
        self.request=None
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(delay)
        self.timer.timeout.connect(self.prepare)
        if self.samples:self.samples.ready.connect(self.load)
        monitor=getattr(ui.window(),"monitor",None)
        if monitor:monitor.position.connect(self.position)
        self.timer.start()
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)

    def position(self,t):
        if self.t==t:return
        self.t=t
        self.request=None
        if self.timer.interval() or not self.timer.isActive():self.timer.start()
        self.update()

    def prepare(self):
        item=self.ui.item or {}
        t=self.t
        c=reference(self.ui,t)
        if not c or not c.get("path") or not self.samples:
            self.present(None)
            return
        if item.get("type") in ("zoom","tilt"):
            end=finish(item) if item["type"]=="tilt" else item["start"]+ops.body(item)
            if not item["start"]<=t<end:t=item["start"]
        w,h=pixels(self.ui,c)
        size=min(self.max_size[0]/w,self.max_size[1]/h)
        t=clamp(t,c["start"],finish(c))
        sec=max(0.,stamp(c,"path",source_time(c,t)))
        self.request=(c["path"],sec,max(1,round(w*size)),max(1,round(h*size)))
        self.load()

    def load(self):
        if self.request is None:return
        img=self.samples.get(*self.request)
        if img is None:
            key=(self.request[0],round(self.request[1],2),*self.request[2:],None)
            if key not in self.samples.cache:return
        self.request=None
        self.present(img)

    def present(self,frame):
        self.frame=frame
        self.update()


class ShelfChoice(QAbstractButton):
    def __init__(self,shelf,mode,title):
        super().__init__()
        self.shelf=shelf
        self.mode=mode
        self.ui=shelf.ui
        self.start=None
        self.over=False
        self.zoom=Motion(self,"hold" if mode=="hold" else "movement",lambda _:self.update(),float(mode=="pull"))
        self.wash=Motion(self,"micro",lambda _:self.update())
        self.setAccessibleName(tr(title))
        self.setText(tr(title))
        self.setFixedHeight(METRIC["shelf"])
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setCheckable(True)
        self.clicked.connect(lambda:self.ui.place_movement(mode,self.ui.doc.position))

    def enterEvent(self,e):
        self.over=True
        self.wash.play()
        self.zoom.play(float(self.mode!="pull"))
        super().enterEvent(e)

    def leaveEvent(self,e):
        self.over=False
        self.wash.play(0)
        self.zoom.play(float(self.mode=="pull"))
        super().leaveEvent(e)

    def mousePressEvent(self,e):
        if e.button()==Qt.MouseButton.LeftButton:self.start=e.position()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self,e):
        self.start=None
        super().mouseReleaseEvent(e)

    def mouseMoveEvent(self,e):
        if self.start is not None and e.buttons()&Qt.MouseButton.LeftButton and (
                e.position()-self.start).manhattanLength()>=QApplication.startDragDistance():
            self.start=None
            self.setDown(False)
            drag=QDrag(self)
            info=QMimeData()
            info.setData("application/x-dogsc-movement",self.mode.encode("utf8"))
            drag.setMimeData(info)
            drag.setPixmap(self.grab())
            drag.setHotSpot(e.position().toPoint())
            drag.exec(Qt.DropAction.CopyAction)
        else:super().mouseMoveEvent(e)

    def paintEvent(self,e):
        p=QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            selected=self.shelf.active==self.mode
            if not self.isEnabled():
                p.setOpacity(.48)
            path=continuous(QRectF(self.rect()),13)
            p.fillPath(path,color("selection" if selected else "cardFill"))
            r=QRectF(8,8,*METRIC["thumb"])
            p.save()
            p.setClipPath(continuous(r,9))
            p.fillRect(r,color("controlWell"))
            if self.shelf.frame is None:
                glyph(p,"zoom",QRectF(r.center().x()-10,r.center().y()-10,20,20),ink.mark)
            else:
                close=1+(METRIC["close"]-1)*self.zoom.current
                area=QRectF(r.x(),r.y(),r.width()*close,r.height()*close)
                area.moveCenter(r.center())
                covered(p,area,self.shelf.frame)
            p.restore()
            p.setFont(face(12))
            p.setPen(QColor(ink.focus if selected else ink.title))
            p.drawText(QRectF(r.right()+12,0,self.width()-r.right()-42,self.height()),LEFT,self.text())
            if selected or self.shelf.active is None or self.over:
                key="check" if selected else "plus" if self.shelf.active is None else "arrowRight"
                glyph(p,key,QRectF(self.width()-27,(self.height()-14)/2,14,14),ink.focus if selected else ink.body)
            # EditorToolbarPress covers the entire label, including its preview.
            if self.isEnabled():
                wash=.12 if self.isDown() else .07*self.wash.current
                if wash:
                    p.fillPath(continuous(QRectF(self.rect()),9),alpha(ink.title,wash))
        finally:p.end()


class MovementShelf(PreviewSource):
    def __init__(self,ui):
        super().__init__(ui,METRIC["preview"],METRIC["debounce"])
        self.active=None
        layout=col(self)
        bar=row(margin=(5,0,5,0))
        for i,s in enumerate(["运镜方式","在播放头添加"]):
            if i:bar.addStretch()
            tag=label(s,"muted")
            tag.setStyleSheet("font-size:11px;font-weight:500")
            tag.setFixedHeight(14)
            bar.addWidget(tag)
        self.prompt=tag
        layout.addLayout(bar)
        layout.addSpacing(METRIC["shelfGap"]+2)
        self.choices={}
        for i,(key,title) in enumerate(MODES.items()):
            if i:layout.addSpacing(METRIC["shelfGap"])
            b=self.choices[key]=ui.inputs["movement_"+key]=ShelfChoice(self,key,title)
            layout.addWidget(b)
        self.sync()

    def sync(self):
        item=current(self.ui.doc.data,self.t)
        self.active=item.get("pace","hold") if item else None
        self.prompt.setText(tr("在播放头添加" if self.active is None else "切换当前运镜"))
        for k,b in self.choices.items():
            b.setChecked(self.active==k)
            b.update()

    def position(self,t):
        super().position(t)
        self.sync()

    def present(self,frame):
        super().present(frame)
        self.sync()

class Stage(PreviewSource):
    """Render the original 600 x 340 example project using the native scene."""
    def __init__(self,ui):
        super().__init__(ui,(864,544))
        self.setFixedHeight(170)
        self.shadow=Shadow()
        self.started=None
        self.tick=QTimer(self)
        self.tick.setTimerType(Qt.TimerType.PreciseTimer)
        self.tick.setInterval(round(1000/30))
        self.tick.timeout.connect(self.update)

    def enterEvent(self,e):
        if not reduced():
            self.started=time.monotonic()
            self.tick.start()
            self.update()
        super().enterEvent(e)

    def leaveEvent(self,e):
        self.started=None
        self.tick.stop()
        self.update()
        super().leaveEvent(e)

    def paintEvent(self,e):
        r=QRectF(self.rect())
        aspect=self.frame.width()/self.frame.height() if self.frame is not None else 16/9
        t=-1 if self.started is None else time.monotonic()-self.started
        duration,f=projected(self.ui.doc.data,self.ui.doc.position,t,aspect,reduced())
        if t>=duration:
            self.started=None
            self.tick.stop()
        img=surface(600,340,False)
        bounds=QRectF(*f[4:8])
        transform=projection(f)
        with painting(img) as ctx:
            self.shadow.draw(ctx,bounds,f[16],f[18],f[25]/22,transform)
            ctx.setWorldTransform(transform)
            ctx.setClipPath(shaped(bounds,f[16]))
            if self.frame is not None:
                ctx.drawImage(bounds,self.frame)
            else:ctx.fillRect(bounds,QColor(245,245,245))
        p=QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            radius=data()["tokens"]["EditorInterfaceRadius"]["card"]
            p.setClipPath(continuous(r,radius))
            p.fillRect(r,QColor(ink.inset))
            scale=min(self.width()/600,self.height()/340)
            box=QRectF(0,0,600*scale,340*scale)
            box.moveCenter(r.center())
            p.drawImage(box,img)
            p.strokePath(continuous(r,radius,1),QPen(color("hairline"),1))
        finally:p.end()


def compact(x,places=2):
    if abs(x)<.5*10**(-places):x=0
    return (("%.*f"%(places,x)).rstrip("0").removesuffix(".") if places else str(math.floor(x+.5) if x>=0 else math.ceil(x-.5)))


def _finish_edit(control, *, cancel=False):
    ui = control.ui
    doc = ui.doc
    gesture, revision = doc._gesture, doc.revision
    doc.commit(cancel=cancel)
    # Returning to the exact starting point commits no edit. The monitor
    # may still be showing the settled frame from the inspector gesture.
    if gesture is None or doc.revision != revision:
        return
    focus = ui.inputs.get("focus_map")
    if focus is None or (control is not focus and control not in focus.readouts):
        return
    monitor = getattr(ui.window(), "monitor", None)
    if getattr(monitor, "_live_gesture", None) is gesture and not monitor.closed:
        monitor.refresh()


class Scrub(QWidget):
    """EditorScrubField: scrub horizontally or double-click for exact entry."""
    def __init__(self,owner,title,name,lo,hi,get,set_value,unit="",reason="调整缩放焦点",scale=1):
        super().__init__()
        self.ui=owner
        self.get=get
        self.setter=set_value
        self.lo,self.hi=lo,hi
        self.unit=unit
        self.scale=scale
        self.key=title
        self.textStart=9+(measured_line(title,12,mono=True)[1] or 8)+2*7+2
        self.reason=reason
        self.dragStart=None
        self.started=False
        self.textMode=False
        self.valid=True
        self.setFixedHeight(METRIC["centerHeight"])
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr(name))
        self.setAccessibleDescription(compact(self.get()*self.scale,0)+self.unit)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.box=QLineEdit(self)
        self.box.setAlignment(RIGHT)
        self.box.hide()
        self.box.setAccessibleName(tr("输入%@").replace("%@",tr(name)))
        self._typing_color(True)
        self.box.textEdited.connect(self.typed)
        self.box.installEventFilter(self)

    def resizeEvent(self,e):
        left=round(self.textStart)
        self.box.setGeometry(left,0,max(0,self.width()-left-7),self.height())
        super().resizeEvent(e)

    def _typing_color(self,valid):
        tone=ink.title if valid else ink.signal
        self.box.setStyleSheet(f"padding:0;font-size:12px;color:{tone};border:none;background:transparent;")

    def enterEvent(self,event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self,event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self,e):
        p=QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():p.setOpacity(.45)
            p.fillPath(continuous(QRectF(self.rect()),8),alpha(ink.title,.10 if self.started else .08 if self.underMouse() else .045))
            p.setPen(QColor(ink.mark))
            draw_line(p,QRectF(9,0,16,self.height()),self.key,12,mono=True)
            if not self.textMode:
                value=compact(self.get()*self.scale,0)+self.unit
                self.setAccessibleDescription(value)
                p.setPen(QColor(ink.secondary))
                draw_line(p,QRectF(self.textStart,0,max(0,self.width()-self.textStart-9),self.height()),
                          value,12,align=RIGHT,mono=True,minimum_scale=.8)
        finally:p.end()

    def begin(self):
        if not self.started:
            self.ui.doc.begin(self.reason)
            self.started=True
        self.valid=True

    def end(self,ok=True):
        self.dragStart=None
        if not self.started:return
        self.started=False
        self.textMode=False
        self.box.hide()
        _finish_edit(self, cancel=not ok)
        if ok:self.setAccessibleDescription(compact(self.get()*self.scale,0)+self.unit)
        ui=self.ui
        if ok:QTimer.singleShot(0,ui,lambda:ui.refresh(True) if self in ui.inputs.values() else None)

    def mouseDoubleClickEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton:return
        self.dragStart=None
        self.begin()
        self.textMode=True
        self._typing_color(True)
        self.box.setText(compact(self.get()*self.scale,0))
        self.box.show()
        self.box.selectAll()
        self.box.setFocus()
        self.update()
        e.accept()

    def mousePressEvent(self,e):
        if e.button()==Qt.MouseButton.LeftButton and not self.textMode:
            self.dragStart=(e.globalPosition().x(),self.get())
            e.accept()

    def mouseMoveEvent(self,e):
        if self.dragStart is None or self.textMode:return
        x,old=self.dragStart
        dx=e.globalPosition().x()-x
        if not self.started and abs(dx)<2:return
        self.begin()
        step=.1 if e.modifiers()&Qt.KeyboardModifier.ShiftModifier else 1.
        self.setter(clamp(old+dx/300*(self.hi-self.lo)*step,self.lo,self.hi))
        self.update()
        e.accept()

    def mouseReleaseEvent(self,e):
        if not self.textMode and self.dragStart is not None:self.end()

    def typed(self,text):
        valid=self.valid
        v=parse_number(text)
        self.valid=v is not None
        if valid!=self.valid:self._typing_color(self.valid)
        if self.valid:self.setter(clamp(v/self.scale,self.lo,self.hi))
        self.update()

    def eventFilter(self,obj,e):
        if self.textMode and e.type()==QEvent.Type.KeyPress:
            if e.key()==Qt.Key.Key_Escape:
                self.end(False)
                return True
            if e.key() in (Qt.Key.Key_Enter,Qt.Key.Key_Return):
                self.end(self.valid)
                return True
        if self.textMode and e.type()==QEvent.Type.FocusOut:self.end(self.valid)
        return super().eventFilter(obj,e)

    def hideEvent(self,e):
        if self.started:self.end(not self.textMode)
        super().hideEvent(e)

class FocusMap(PreviewSource):
    def __init__(self,ui):
        super().__init__(ui,(720,480),33)
        self.item=ui.item
        self.src=pixels(ui,reference(ui,self.t) or {})
        self.drag=None
        self.wash=Motion(self,"hover",lambda _:self.update())
        self.mark=Motion(self,"snappy",lambda _:self.update())
        self.readouts=[]
        self.reset=None
        self._cached=None
        self.setFixedHeight(math.floor(geometry(*self.src,290,176)[4]+.5))
        self.setMouseTracking(True)

    def coords(self):
        e=self.item
        key=(self.t,e.get("x"),e.get("y"),e.get("automatic"),str(e.get("lens")),str(e.get("follow_reference")))
        if not self._cached or self._cached[0]!=key:
            result=binding(self.ui.doc.data,self.item,self.t) or self.item
            self._cached=(key,(result.get("x",.5),result.get("y",.5)))
        return self._cached[1]

    def setFocusPoint(self,x,y):
        edit(self.ui,"focus",x,y,title="调整缩放焦点",merge=False)
        self._cached=None
        self.sync()

    def sync(self):
        x,y=self.coords()
        if self.reset:self.reset.setEnabled(not geometry(*self.src,self.width(),self.height(),x,y)[8])
        for widget in self.readouts:widget.update()
        self.update()

    def position(self,t):
        if self.drag is not None or any(v.started for v in self.readouts):return
        super().position(t)
        if self.item.get("automatic"):self.sync()

    def present(self,img):
        super().present(img)
        tilt=self.ui.inputs.get("tilt_map")
        if tilt:tilt.update()

    def center(self):
        edit(self.ui,"focus",.5,.5,title="调整缩放焦点",refresh=True,merge=False)

    def drawMarker(self,p,point):
        from engine.drawing import blurred
        global _FOCUS_PUCK
        if _FOCUS_PUCK is None:
            image=surface(48,48,False)
            with painting(image) as pen:
                pen.setPen(Qt.PenStyle.NoPen)
                pen.setBrush(alpha("#000000",.22))
                pen.drawEllipse(QPointF(24,26),11.,11.)
            _FOCUS_PUCK=blurred(image,4)
        p.save()
        p.translate(point)
        z=1+.1*self.mark.current if not reduced() else 1
        p.scale(z,z)
        p.drawImage(QPointF(-24,-24),_FOCUS_PUCK)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(alpha("#000",.18))
        p.drawEllipse(QPointF(0,.5),11.,11.)
        p.setBrush(QColor("white"))
        p.setPen(QPen(alpha("#000",.08),.5))
        p.drawEllipse(QPointF(),10.75,10.75)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(31,31,31))
        p.drawEllipse(QPointF(),4.,4.)
        p.restore()

    def paintEvent(self,e):
        x,y=self.coords()
        info=geometry(*self.src,self.width(),self.height(),x,y)
        rect=QRectF(*info[:4])
        point=QPointF(rect.x()+x*rect.width(),rect.y()+y*rect.height())
        p=QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            plate=continuous(QRectF(self.rect()),10)
            p.setClipPath(plate)
            p.fillPath(plate,alpha(ink.title,.04))
            if self.frame is None:p.fillPath(continuous(rect,6),alpha(ink.title,.035))
            else:p.drawImage(rect,self.frame)
            dx=rect.width()*info[5]
            dy=rect.height()*info[5]
            pen=QPen(alpha("white",.65),.75)
            pen.setDashPattern([4/.75,4/.75])
            p.strokePath(continuous(rect.adjusted(dx,dy,-dx,-dy),6),pen)
            active=self.drag is not None or any(v.started for v in self.readouts)
            if active:
                pen=QPen(alpha(ink.action,.7),.75)
                pen.setDashPattern([2.5/.75,3.5/.75])
                p.setPen(pen)
                p.drawLine(QPointF(point.x(),rect.top()),QPointF(point.x(),rect.bottom()))
                p.drawLine(QPointF(rect.left(),point.y()),QPointF(rect.right(),point.y()))
            self.drawMarker(p,point)
            if self.wash.current>0 or active:
                # The outer half is clipped to the original continuous path.
                pen=QPen(alpha(ink.action,.8 if active else .35*self.wash.current),1)
                p.strokePath(plate,pen)
        finally:p.end()

    def enterEvent(self,e):
        self.wash.play()
        super().enterEvent(e)

    def leaveEvent(self,e):
        self.wash.play(0)
        super().leaveEvent(e)

    def mousePressEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton:return
        self.ui.doc.begin("调整缩放焦点")
        self.drag=(self.mapToGlobal(QPointF()),self.width(),self.height(),*self.coords(),e.position().x(),e.position().y())
        self.mark.play()
        self.change(e)
        e.accept()

    def change(self,e):
        start,*args=self.drag
        point=e.globalPosition()-start
        pos=geometry(*self.src,*args,point.x(),point.y())
        self.setFocusPoint(pos[6],pos[7])

    def mouseMoveEvent(self,e):
        if self.drag:self.change(e)

    def mouseReleaseEvent(self,e):
        if self.drag and e.button()==Qt.MouseButton.LeftButton:
            self.change(e)
            self.drag=None
            self.mark.play(0)
            _finish_edit(self)
            ui=self.ui
            QTimer.singleShot(0,ui,lambda:ui.refresh(True) if ui.inputs.get("focus_map") is self else None)

    def hideEvent(self,e):
        if self.drag:self.drag=None;_finish_edit(self)
        super().hideEvent(e)

_FOCUS_PUCK=None


def focus_map(ui):
    layout=col(gap=9)
    view=ui.inputs["focus_map"]=FocusMap(ui)
    layout.addWidget(view)
    axes=row(gap=6)
    for index,key in enumerate(("X","Y")):
        def change(value,i=index):
            xy=list(view.coords())
            xy[i]=value
            view.setFocusPoint(*xy)
        item=Scrub(ui,key,"缩放焦点 "+key+" 坐标",0.,1.,lambda i=index:view.coords()[i],change,"%",scale=100)
        ui.inputs["focus_"+key]=item
        view.readouts.append(item)
        axes.addWidget(item,1)
    axes.addSpacing(2)
    b=ui.inputs["focus_center"]=view.reset=tool("scope","焦点居中",view.center,METRIC["centerHeight"],18)
    b.setAccessibleName(tr("居中缩放焦点"))
    b.setFixedSize(METRIC["centerWidth"],METRIC["centerHeight"])
    b.setStyleSheet(f"background:{ink.control};border-radius:8px;padding:0;")
    axes.addWidget(b)
    view.sync()
    layout.addLayout(axes)
    ui.form.addLayout(layout)
    return view
