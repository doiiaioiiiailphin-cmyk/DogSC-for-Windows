"""Camera interaction layers from EditorCanvasPreview+Manipulation.swift.

The frame scene supplies the actual aperture and zIndex. Gestures use the
same Swift camera movement, scaling and mask drag math as the inspector.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import exp, hypot, isfinite

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget

from engine.drawing import shaped
from engine.native_canvas import chrome, geometry
from engine.native_chrome import camera_drag
from engine.style import resolved_style
from formats.styles import camera_style, native_camera
from ui_motion import continuous, reduced

from .camera_layout import GEOMETRY
from .canvas_ink import CanvasInk, WHITE, guide, readout, shadow, snap_guides, tint
from .document import clamp, clip_at
from .theme import font, ink, tr


def _medium(size):
    face = font(size)
    face.setWeight(QFont.Weight.Medium)
    return face


def _width(text, face):
    return QFontMetricsF(face).horizontalAdvance(text)


def _pill(p, rect, color):
    p.fillPath(shaped(rect,rect.height()/2),color)


class _BadgeButton(QAbstractButton):
    def __init__(self, parent, name, primary, fn):
        super().__init__(parent)
        self.setText(tr(name))
        self.setAccessibleName(self.text())
        self.setFont(font(11,True) if primary else _medium(11))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary = primary
        self.setFixedSize(round(_width(self.text(), self.font()))+(14 if primary else 12),18)
        self.clicked.connect(fn)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = QRectF(self.rect())
            _pill(p,r,QColor(ink.action) if self.primary else tint(WHITE,.16))
            p.setPen(WHITE if self.primary else tint(WHITE,.85))
            p.drawText(r,Qt.AlignmentFlag.AlignCenter,self.text())


class FramingBadge(QWidget):
    """The two original buttons live outside the camera's drag surface."""
    def __init__(self, tools):
        super().__init__(tools.canvas)
        self.setFont(_medium(11))
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.title = tr("蒙版取景 · 拖动平移 / 双指缩放")
        self.setAccessibleName(self.title)
        self.reset = _BadgeButton(self,"重置",False,tools.reset)
        self.done = _BadgeButton(self,"完成",True,tools.finish)
        self.reset.move(9+round(_width(self.title,self.font()))+6,5)
        self.done.move(self.reset.x()+self.reset.width()+6,5)
        self.setFixedSize(self.done.x()+self.done.width()+9,28)

    def place(self, target, frame):
        # SwiftUI aligns a fixed-size overlay at the top or bottom, then
        # offsets it 34pt. Keep the controls usable at the canvas edge.
        outer = target.outer
        center = outer.center().x()
        y = (outer.top()-34 if target.rect.top()-frame.top()>44
             else outer.bottom()+34-self.height())
        x = clamp(center-self.width()/2,0,max(0,self.parentWidget().width()-self.width()))
        y = clamp(y,0,max(0,self.parentWidget().height()-self.height()))
        self.move(round(x),round(y))
        if not self.isVisible():
            self.show()
            self.raise_()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _pill(p,QRectF(self.rect()),tint("black",.76))
            p.setPen(tint(WHITE,.92))
            p.drawText(QRectF(9,0,self.reset.x()-15,self.height()),
                       Qt.AlignmentFlag.AlignCenter,self.title)


@dataclass
class Target:
    clip: dict
    motion: dict | None
    data: dict
    rect: QRectF
    outer: QRectF
    path: QPainterPath
    selected: bool
    framing: bool

    @property
    def selection(self):
        return (self.motion or self.clip)["id"]

    @property
    def handle(self):
        # A 26x26 EditorCanvasHandle, bottomTrailing + offset(15,15).
        return self.outer.bottomRight()+QPointF(2,2)

    def hit(self, point):
        if self.selected:
            d = point-self.handle
            if max(abs(d.x()),abs(d.y()))<=13:
                return "resize"
        if self.path.contains(point):
            return "focus" if self.framing else "move"
        return ""


@dataclass
class Drag:
    target: Target
    action: str
    start: QPointF
    area: QRectF
    camera: dict
    editing: bool = False
    guides: tuple = (-1.,-1.)


def _pen(color, width, pattern):
    # Qt expresses dash lengths in pen widths. SwiftUI uses points.
    p = QPen(color,width)
    p.setCapStyle(Qt.PenCapStyle.FlatCap)
    p.setDashPattern([value/width for value in pattern])
    return p


def _readout(p, frame, pos, scale, resize):
    def percent(number):
        return f"{int(number*100+.5)}%"

    caption = "摄像头大小" if resize else "摄像头位置"
    value = percent(scale) if resize else f"X {percent(pos['x'])} · Y {percent(pos['y'])}"
    readout(p,frame,caption,value,pos["y"])


def _layout(doc, target):
    style = resolved_style(doc.data,target.clip)
    camera = native_camera(style,doc.data["width"],doc.data["height"])
    if target.motion:
        camera["position"] = {"x":target.motion.get("x",.86),"y":target.motion.get("y",.82)}
        camera["size"] = target.motion.get("size",.35)
    return camera


def _covering(canvas, target, point):
    """FrameScene.cameraHitLayer plus SwiftUI's separate outer zIndex groups."""
    data = target.data
    depth = data["camera_hit_layer"]
    selected = canvas.doc.selection
    visible = [e for e in canvas.visible_items() if e.get("opacity",1)>0 and e.get("enabled",True)]
    videos = any(e.get("type")=="video" for e in visible)
    for item in reversed(visible):
        kind = item.get("type")
        active = item["id"] in selected
        if kind in ("blur","spotlight","zoom") and not active:
            continue
        layer = item.get("layer",0)*4
        # A selected animation's handles (240), focal marker (250) and
        # keyboard hint (200) sit above the entire front surface. Captions
        # are always the front-most layer inside that surface.
        if kind in ("key","subtitle"):
            if canvas.hit_overlay(item,point):
                return True
            continue
        if active:
            shape = canvas.controls.shape(item)
            action = shape.hit(point) if shape else ""
            if kind in ("blur","spotlight","zoom") and action:
                return True
            if kind=="motion" and action.startswith("corner"):
                return True
            if shape and shape.kind=="sticker" and action:
                if not videos:
                    layer = 10000
                if action!="body":
                    layer += 2 if action=="rotate" else 1
            if shape and shape.kind=="video" and action.startswith("corner"):
                layer += .1
            if action and action!="body" and layer>depth:
                return True
        if kind in ("blur","spotlight","zoom"):
            continue
        if kind=="motion":
            layer = (20000 if active and not videos and item["id"]!=data.get("camera_host")
                     else layer+2)
        elif kind!="video":
            layer += 1
        if layer>depth and canvas.hit_overlay(item,point):
            return True
    return False

class CameraTools(QObject):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.doc = canvas.doc
        self.ink = CanvasInk(canvas)
        self.hovered = ""
        self.badge = None
        self.pinch = None
        canvas.installEventFilter(self)

    @property
    def drag(self):
        d = self.canvas.drag
        return d[1] if d and d[0]=="camera" else None

    def target(self):
        c,doc = self.canvas,self.doc
        if (c.crop is not None or c.crop_view or c.playing or c.skimming or c.property("screening")
                or "camera" in doc.data["locks"]):
            return None
        clip = clip_at(doc.data,doc.position)
        if not clip or not clip.get("camera") or doc.locked(clip):
            return None
        data = c.geometry_for_time()
        if not data.get("camera") or data.get("camera_alpha",0)<=0:
            return None
        rect = QRectF(*data["camera"]).translated(c.rect_for_frame().topLeft())
        if rect.isEmpty():
            return None
        border = data["camera_border"]
        outer = rect.adjusted(-border,-border,border,border)
        path = shaped(outer,data["camera_radius"]+border)
        motion = doc.lookup(doc.selection[0]) if len(doc.selection)==1 else None
        if not motion or motion.get("type")!="camera_motion":
            motion = None
        if motion and (motion.get("hidden") or not motion.get("enabled",True) or doc.locked(motion)):
            return None
        inspector = getattr(c.window(),"inspector",None)
        camera_page = getattr(inspector,"page",None)=="camera"
        selected = bool(motion or (c.camera_selection==clip["id"] and doc.selection==[clip["id"]])
                        or camera_page and (not doc.selection or doc.selection==[clip["id"]]))
        framing = selected and c.framing==clip["id"]
        return Target(clip,motion,data,rect,outer,path,selected,framing)

    def hit(self, point):
        target = self.target()
        if not target or not self.canvas.rect_for_frame().contains(point):
            return None,""
        action = target.hit(point)
        if not action or _covering(self.canvas,target,point):
            return None,""
        return target,action

    def hover(self, point):
        c = self.canvas
        action = self.hit(point)[1] if point is not None else ""
        if action!=self.hovered:
            self.hovered = action
            c.update()
            if not action:
                c.unsetCursor()
        if action:
            if c.controls.hovered[0]:
                c.controls.hover(None)
            c.setCursor({"resize":Qt.CursorShape.CrossCursor, "move":Qt.CursorShape.PointingHandCursor,
                         "focus":Qt.CursorShape.OpenHandCursor}[action])
        return bool(action)

    def _handle(self, p, point, active):
        # EditorCursor.swift EditorCanvasHandle, 10pt inside a 26pt hit box.
        lit = active or self.hovered=="resize"
        target = 1 if reduced() else 1.18 if active else 1.1 if lit else 1
        zoom = self.ink.scale("camera",target,"standard" if active else "snappy")
        p.save()
        p.translate(point)
        p.scale(zoom,zoom)
        shadow(p,QPointF(),5.5,.3,1.5,.5)
        box = QRectF(-5,-5,10,10)
        accent = QColor(ink.action)
        p.fillPath(continuous(box,2),WHITE if lit else accent)
        p.fillPath(continuous(box,2,3),accent if lit else WHITE)
        p.restore()

    def paint(self, p, frame):
        t = self.target()
        if self.badge:
            if t and t.framing:
                self.badge.place(t,frame)
            else:
                self.badge.hide()
        if not t or not (t.selected or self.hovered):
            return False
        drag = self.drag
        live = drag and drag.editing
        phase = 4 if live else (3 if self.hovered else 2) if t.selected else 1
        fill,edge,width,darkness,radius = chrome(phase)
        p.save()
        p.setClipRect(frame)
        p.setOpacity(p.opacity()*t.data["camera_alpha"])
        path = t.path
        for offset in (2,1):
            p.strokePath(path,QPen(tint("black",darkness*.12),width+offset*radius))
        p.fillPath(path,tint(ink.action,fill))
        if t.framing:
            p.strokePath(path,_pen(QColor(ink.action),2,[5,4]))
            if live and drag.action=="focus":
                p.save()
                p.setClipPath(path,Qt.ClipOperation.IntersectClip)
                p.setPen(_pen(tint(WHITE,.45),.75,[3,3]))
                guide(p,t.outer,.5,True)
                guide(p,t.outer,.5,False)
                p.restore()
        else:
            p.strokePath(path,QPen(tint(ink.action,edge),width))
        if t.selected:
            self._handle(p,t.handle,bool(drag and drag.action=="resize"))
        p.restore()
        if (live and drag.action!="focus") or self.pinch:
            p.save()
            p.setClipRect(frame)
            if live:
                snap_guides(p,frame,drag.guides)
            native = _layout(self.doc,t)
            _readout(p,frame,native["position"],native["size"],bool(live and drag.action=="resize"))
            p.restore()
        return t.selected

    def _select(self, target, *, base=False):
        c = self.canvas
        self.doc.choose(target.clip if base else target.selection)
        c.controls.screen = None
        c.camera_selection = target.clip["id"]
        c._sync_tools()

    def _notify(self, target, *, base=False):
        c = self.canvas
        c.panelRequested.emit("effect" if target.motion and not base else "camera")
        c.update()

    def _toggle(self, target):
        self._select(target)
        if target.framing:
            self.finish()
        else:
            self.canvas.framing = target.clip["id"]
            if self.badge is None:
                self.badge = FramingBadge(self)
            self.badge.place(target,self.canvas.rect_for_frame())
        self._notify(target)

    def finish(self):
        if self.badge:
            self.badge.hide()
        self.canvas.framing = None
        self.canvas.unsetCursor()
        self.canvas.update()

    def reset(self):
        target = self.target()
        if not target or not target.framing:
            return
        with self.doc.edit("重置蒙版内取景"):
            target.clip["style"].update(camera_focus_x=.5,camera_focus_y=.5,camera_scale=1.)
        self._notify(target)

    def menu(self, event):
        from .timeline_menu import menu
        target,action = self.hit(QPointF(event.pos()))
        if not target or action=="resize" or self.canvas.drag:
            return False
        def current():
            obj = self.target()
            if obj and obj.selection==target.selection and obj.clip["id"]==target.clip["id"]:
                return obj
            return None

        def frame():
            obj = current()
            if obj:
                self._toggle(obj)

        def mirror():
            obj = current()
            if obj:
                self._select(obj,base=True)
                with self.doc.edit("切换摄像头镜像"):
                    obj.clip["style"]["camera_mirror"] = not obj.data["camera_mirror"]
                self._notify(obj,base=True)

        menu(self.canvas,[
            ("完成蒙版取景" if target.framing else "调整蒙版内取景",frame,
             "checkmark.circle" if target.framing else "crop"),
            ("镜像摄像头",mirror,"checkmark" if target.data["camera_mirror"] else "flip.horizontal")
        ],event.globalPos())
        return True

    def press(self, pos, double=False):
        t,action = self.hit(pos)
        if not t:
            return False
        if double:
            if self.drag:
                self.cancel()
            if action!="resize":
                self._toggle(t)
                self.hover(pos)
            return True
        if self.canvas.drag or self.pinch:
            return True
        self.canvas.drag = ("camera",Drag(t,action,QPointF(pos),self.canvas.rect_for_frame(),_layout(self.doc,t)))
        self.hover(pos)
        self.canvas.update()
        return True

    def move(self, pos):
        d = self.drag
        if not d:
            return
        t = self.target()
        if not t or t.clip["id"]!=d.target.clip["id"] or t.selection!=d.target.selection:
            self.cancel()
            return
        delta = pos-d.start
        dx,dy = delta.x(),delta.y()
        if not d.editing:
            if d.action!="resize" and hypot(dx,dy)<3:
                return
            if d.action=="resize" and not dx and not dy:
                return
            self._select(t)
            name = ("调整摄像运动大小" if t.motion else "调整摄像头大小") if d.action=="resize" else (
                "调整蒙版内取景" if d.action=="focus" else "调整摄像运动位置" if t.motion else "移动摄像头")
            self.doc.begin(name)
            d.editing = True
            if d.action=="focus":
                self.canvas.setCursor(Qt.CursorShape.ClosedHandCursor)
        data,rect = d.target.data,d.target.rect
        w,h = d.area.width(),d.area.height()
        origin = d.camera["position"]
        if d.action=="focus":
            sw,sh = data["camera_source"]
            x,y = camera_drag(rect.width(),rect.height(),sw/max(sh,1),data["camera_mirror"],
                              data["camera_scale"],data["camera_focus"],(dx,dy))
            with self.doc.edit("调整蒙版内取景"):
                t.clip["style"].update(camera_focus_x=x,camera_focus_y=y)
        else:
            value = d.camera.copy()
            if d.action=="resize":
                value["size"] = geometry(13,w,h,dx,dy,d.camera["size"],bool(t.motion))[0]
            else:
                x,y,gx,gy = geometry(12,w,h,dx,dy,origin["x"],origin["y"],rect.width(),rect.height(),
                                      d.camera["borderWidth"],min(w,h)/1080)[:4]
                value["position"] = {"x":x,"y":y}
                d.guides = (gx,gy)
            with self.doc.edit("调整摄像头"):
                if t.motion:
                    if d.action=="resize":
                        t.motion["size"] = value["size"]
                    else:
                        t.motion.update(value["position"])
                else:
                    # Preserve the declared layout (including original aspect
                    # and sub-72pt authored sizes) as well as legacy centres.
                    sw,sh = data["camera_source"]
                    mapped = camera_style(value,self.doc.data["width"],self.doc.data["height"],sw/max(1,sh))
                    t.clip["style"].update({k:mapped[k] for k in GEOMETRY})
        self.canvas.update()

    def release(self, pos):
        d = self.drag
        if not d:
            return
        self.move(pos)
        if not self.drag:
            return
        self.canvas.drag = None
        if d.editing:
            self.doc.commit()
        elif d.action!="resize":
            self._select(d.target)
        self._notify(d.target)
        self.hover(pos)
        self.canvas._sync_tools()

    def cancel(self):
        drag = self.drag
        if drag:
            self.canvas.drag = None
        if (drag and drag.editing) or self.pinch:
            self.doc.commit(cancel=True)
        self.pinch = None
        self.hover(None)
        self.canvas.update()

    def wheel(self, event):
        # Preserve wheel zoom for Windows mice; a precision pinch uses the
        # native accumulated magnification path below.
        t,action = self.hit(event.position())
        if not t or not t.framing or action!="focus" or self.drag or self.pinch:
            return False
        step = event.angleDelta().y()
        if not step:
            return False
        factor = 1.12**clamp(step/120,-20,20)
        with self.doc.edit("调整蒙版内素材缩放",("camera_scale",t.clip["id"])):
            t.clip["style"]["camera_scale"] = clamp(t.data["camera_scale"]*factor,1.,3.)
        self._notify(t)
        return True

    def magnify(self, event):
        kind = event.gestureType()
        gestures = Qt.NativeGestureType
        if kind==gestures.EndNativeGesture:
            if not self.pinch:
                return False
            t = self.target()
            self.pinch = None
            self.doc.commit()
            if t:
                self._notify(t)
            return True
        if kind not in (gestures.BeginNativeGesture,gestures.ZoomNativeGesture):
            return False
        t = self.target()
        if (not t or not t.framing or self.canvas.drag or QApplication.activeModalWidget()
                or not self.pinch and not self.canvas.rect_for_frame().contains(event.position())):
            if self.pinch:
                self.cancel()
            return False
        if not self.pinch:
            self.doc.begin("调整蒙版内素材缩放")
            self.pinch = (t.clip["id"],t.data["camera_scale"],0.)
        ident,origin,total = self.pinch
        if t.clip["id"]!=ident:
            self.cancel()
            return False
        if kind==gestures.ZoomNativeGesture and isfinite(event.value()):
            total += event.value()
            self.pinch = (ident,origin,total)
            scale = clamp(origin*exp(clamp(total,-20,20)),1.,3.)
            with self.doc.edit("调整蒙版内素材缩放"):
                t.clip["style"]["camera_scale"] = scale
            self.canvas.update()
        return True

    def eventFilter(self, obj, event):
        code = QEvent.Type
        kind = event.type()
        if kind in (code.Paint,code.DynamicPropertyChange):
            # Screening and the crop viewport bypass the rest of Canvas.paintEvent.
            # Playback also leaves framing, even if the playhead has not moved.
            if self.canvas.playing and self.canvas.framing:
                self.finish()
            if self.badge and (self.canvas.property("screening") or self.canvas.crop_view
                               or self.canvas.skimming or self.canvas.crop is not None):
                self.badge.hide()
            return False
        if kind==code.ContextMenu:
            return self.menu(event)
        if kind==code.NativeGesture:
            return self.magnify(event)
        if self.drag or self.pinch:
            if kind==code.KeyPress and event.key()==Qt.Key.Key_Escape:
                self.cancel()
                return True
            if kind in (code.Hide,code.WindowDeactivate):
                self.cancel()
        return False
