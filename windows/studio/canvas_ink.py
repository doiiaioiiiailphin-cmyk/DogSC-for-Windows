"""Paint editor-only handles with the sampled macOS chrome and motion curves."""
from __future__ import annotations

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPen, QPainterPath, QRadialGradient
from ui_motion import continuous, Motion, reduced
from engine.native_canvas import chrome
from .theme import ink, glyph, tr, font

WHITE = QColor("white")


def tint(color, alpha):
    c = QColor(color)
    c.setAlphaF(min(1., max(0., alpha)))
    return c


def disc(p, point, radius, color, stroke, thickness):
    p.setPen(QPen(stroke, thickness))
    p.setBrush(color)
    p.drawEllipse(point, radius-thickness*.5, radius-thickness*.5)


def shadow(p, center, size, opacity, radius, dy):
    center = center + QPointF(0, dy)
    outer = size + radius*2
    gradient = QRadialGradient(center, outer)
    for z, alpha in ((-1.,.96),(0.,.5),(1.,.16),(2.,0.)):
        gradient.setColorAt(max(0., (size + z*radius)/outer), tint("black", opacity*alpha))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(gradient)
    p.drawEllipse(center, outer, outer)


def guide(p, r, v, vertical):
    if vertical:
        x = r.left()+v*r.width()
        p.drawLine(QPointF(x,r.top()),QPointF(x,r.bottom()))
    else:
        y = r.top()+v*r.height()
        p.drawLine(QPointF(r.left(),y),QPointF(r.right(),y))


def composition_grid(p, r, opacity):
    """EditorMonitorTools.swift, on top of the preview only."""
    lines = QPainterPath()
    for t in (1 / 3, 2 / 3):
        x,y = r.x()+r.width()*t, r.y()+r.height()*t
        lines.moveTo(r.left(),y)
        lines.lineTo(r.right(),y)
        lines.moveTo(x,r.top())
        lines.lineTo(x,r.bottom())
    p.save()
    p.setClipRect(r)
    p.setOpacity(min(1.,opacity))
    for color,alpha,width in (("black",.22,1.7),(WHITE,.81,.8)):
        pen=QPen(tint(color,alpha),width)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.strokePath(lines,pen)
    p.restore()


def gap_marks(p, r, values):
    if not values:
        return
    path = QPainterPath()
    for vertical, spans in enumerate((values[6:10],values[10:14])):
        if spans[0] < 0:
            continue
        def point(t, d=0):
            if vertical:
                return QPointF(r.left()+values[4]*r.width()+d, r.top()+t*r.height())
            return QPointF(r.left()+t*r.width(),r.top()+values[5]*r.height()+d)
        for a,b in (spans[:2],spans[2:]):
            path.moveTo(point(a))
            path.lineTo(point(b))
            for t in (a,b):
                path.moveTo(point(t,-3))
                path.lineTo(point(t,3))
    if not path.isEmpty():
        p.strokePath(path,QPen(tint("black",.48),3))
        p.strokePath(path,QPen(WHITE,1.5))


def snap_guides(p, frame, guides, projected=()):
    """The same double dashed stroke is used on every canvas target."""
    x,y = guides
    if x<0 and y<0:
        return
    p.save()
    p.setClipRect(frame)
    for color, width in ((tint("black",.46),2.5),(WHITE,1.)):
        pen = QPen(color,width)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        pen.setDashPattern([3/width,3/width])
        p.setPen(pen)
        if x>=0:
            if projected: p.drawLine(*projected[:2])
            else: guide(p,frame,x,True)
        if y>=0:
            if projected: p.drawLine(*projected[2:4])
            else: guide(p,frame,y,False)
    if x>=0 and y>=0:
        p.setPen(QPen(WHITE,1.25))
        p.setBrush(QColor(ink.page))
        p.drawEllipse(projected[4] if projected else frame.topLeft()+QPointF(x*frame.width(),y*frame.height()),3.5,3.5)
    p.restore()


def readout(p, frame, caption, value, object_y):
    """EditorCanvasPill in the preview only, while its source control is active."""
    caption = tr(caption)
    title_face, number_face = font(12),font(12, True)
    title_face.setWeight(QFont.Weight.Medium)
    a = QFontMetricsF(title_face).horizontalAdvance(caption)
    b = QFontMetricsF(number_face).horizontalAdvance(value)
    w = a+b+28
    y = frame.bottom()-26 if object_y<.25 and frame.height()>120 else frame.top()+26
    box = QRectF(frame.center().x()-w/2,y-14,w,28)
    p.save()
    p.setClipRect(frame)
    p.fillPath(continuous(box,9),QColor.fromRgbF(.1,.1,.1,.86))
    p.setPen(tint(WHITE,.7))
    p.setFont(title_face)
    p.drawText(box.adjusted(10,0,-18-b,0),Qt.AlignmentFlag.AlignCenter,caption)
    p.setPen(WHITE)
    p.setFont(number_face)
    p.drawText(box.adjusted(18+a,0,-10,0),Qt.AlignmentFlag.AlignCenter,value)
    p.restore()


class CanvasInk:
    def __init__(self, canvas):
        self.canvas = canvas
        self.motions = {}
        self.phase = None
        self.identity = None
        self.begin = self.value = chrome(0)
        self.fade = Motion(canvas, "standard", self._level)

    def _level(self, pos):
        self.value = tuple(a+(b-a)*pos for a,b in zip(self.begin, chrome(self.phase)))
        self.canvas.update()

    def outline(self,p,shape,phase):
        if self.identity != shape.id:
            self.fade.stop()
            self.identity = shape.id
            self.value = chrome(phase)
            self.phase = phase
        if phase != self.phase:
            self.begin = self.value
            self.phase = phase
            self.fade.name = "fade" if shape.kind=="base" else "standard"
            self.fade.play(1,0)
        self.draw_outline(p,shape,self.value)

    @staticmethod
    def draw_outline(p,shape,values):
        fill, edge, width, darkness, radius = values
        if darkness > 0 and radius > 0 and shape.kind!="mask":
            for offset in (2,1):
                p.strokePath(shape.path, QPen(tint("black",darkness*.12),width+offset*radius))
        p.fillPath(shape.path,tint(ink.action,fill))
        if width>0:
            p.strokePath(shape.path,QPen(tint(ink.action,edge),width))

    def group_outline(self,p,shape,hovered):
        # The focus layer owns the handles and its own transition.
        self.draw_outline(p,shape,chrome(3 if hovered else 2))

    def scale(self, name, target, curve):
        if name not in self.motions:
            self.motions[name] = Motion(self.canvas, curve, lambda _: self.canvas.update(), 1)
        motion = self.motions[name]
        if motion.end != target:
            motion.name = curve
            motion.play(target)
        return motion.current

    @staticmethod
    def key_outline(p,shape,phase):
        rect = shape.path.boundingRect().adjusted(-2,-2,2,2)
        radius = min(rect.width(),rect.height())/2
        path = QPainterPath()
        path.addRoundedRect(rect,radius,radius)
        _,alpha,width,_,_ = chrome(phase)
        pen = QPen(tint(ink.action,alpha),width)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.strokePath(path,pen)

    def rollover(self,p,shape,r,opacity):
        if opacity<=0:
            return
        p.save()
        p.setClipRect(r)
        p.setOpacity(min(1.,opacity))
        if shape.kind=="key":
            self.key_outline(p,shape,1)
        else:
            fill,edge,width,_,_ = chrome(1)
            p.fillPath(shape.path,tint(ink.action,fill))
            if shape.kind!="base":
                p.strokePath(shape.path,QPen(tint(ink.action,edge),width))
        p.restore()

    def paint(self, p, shape, r, hover, action):
        p.save()
        p.setClipRect(r)
        color = QColor(ink.action)
        kind = shape.kind
        if kind=="key":
            self.key_outline(p,shape,3 if hover else 2)
        elif kind != "zoom":
            self.outline(p,shape,4 if action else 3 if hover else 2)
        if shape.ink_pose:
            from engine.ink import guide as ink_guide
            doc = self.canvas.doc
            item = doc.lookup(shape.id)
            ink_guide(p, item, doc.position, *shape.ink_pose)
        active = action.startswith("corner")
        for i, pos in enumerate(shape.grips):
            name = "corner"+str(i)
            lit = hover==name or active
            if kind == "mask":
                p.setPen(QPen(WHITE,2.5 if active else 2))
                p.setBrush(color)
                p.drawEllipse(pos, 8.4 if active else 7, 8.4 if active else 7)
                continue
            zoom = self.scale(name, 1 if reduced() else 1.18 if active else 1.1 if lit else 1,
                              "standard" if active else "snappy")
            side = (9 if kind=="sticker" else 10)*zoom
            p.save()
            p.translate(pos)
            box = QRectF(-side/2,-side/2,side,side)
            shadow(p,QPointF(),side*.55,.3,1.5,.5)
            p.fillPath(continuous(box,2),WHITE if lit else color)
            p.fillPath(continuous(box,2,3),color if lit else WHITE)
            p.restore()
        if shape.ink_handles:
            ink_handles(p, shape.ink_handles, item, action, color)
        if shape.handle is not None:
            point = shape.handle
            live = action=="rotate"
            if kind=="sticker":
                shadow(p,point,5,.3,1.5,.5)
                disc(p,point,5,color if live else WHITE,WHITE if live else color,1.5)
            else:
                shadow(p,point,11.5,.21,3,1)
                border = WHITE if live else color
                disc(p,point,11.5,color if live else WHITE,border,1.3)
                glyph(p,"rotate",QRectF(point.x()-6.5,point.y()-6.5,13,13),border)
        if shape.puck is not None:
            point = shape.puck
            dragging = action=="puck"
            active = dragging or hover=="puck"
            accent = active or shape.automatic
            if dragging:
                if self.canvas.drag[1].handle is not None:
                    point = self.canvas.drag[1].handle
                pen = QPen(tint(ink.action,.45),.75)
                pen.setDashPattern([4.,4.])
                p.setPen(pen)
                guide(p,r,(point.x()-r.left())/r.width(),True)
                guide(p,r,(point.y()-r.top())/r.height(),False)
            k = self.scale("puck",1.12 if dragging else 1.05 if active else 1.,"micro")
            shadow(p,point,12*k,.24,5*k,2)
            shadow(p,point,12*k,.22,k,.5)
            disc(p,point,12*k,WHITE,tint(ink.action,.85) if accent else tint("black",.14),1.5 if active else .75)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color if accent else QColor.fromRgbF(.14,.14,.14))
            p.drawEllipse(point,4*k,4*k)
        p.restore()

def ink_handles(p, handles, item, action, color):
    """InkCanvasHandles: endpoint dots, bend diamond and independent edges."""
    if item["design"]["symbol"] == "ink.pointer":
        pen = QPen(color, 1)
        pen.setDashPattern([4, 4])
        p.setPen(pen)
        p.drawLine(handles[0][0], handles[1][0])
    box = len(handles) == 8
    for i, (point, _) in enumerate(handles):
        active = action == f"ink{i}"
        if box or i == 2:
            w, h = ((9, 9) if i < 4 else (7, 17) if i < 6 else (17, 7)) if box else (10, 10)
            p.save()
            p.translate(point)
            shadow(p, QPointF(), max(w, h)/2, .18, 1.5, .5)
            p.rotate(item.get("rotation", 0.) if box else 45)
            rect = QRectF(-w/2, -h/2, w, h)
            if box and i >= 4:
                p.setPen(QPen(WHITE if active else color, 1.5))
                p.setBrush(color if active else WHITE)
                p.drawRoundedRect(rect.adjusted(.75,.75,-.75,-.75), 2.75, 2.75)
            else:
                p.fillPath(continuous(rect, 2), WHITE if active else color)
                p.fillPath(continuous(rect, 2, 3), color if active else WHITE)
            p.restore()
        else:
            radius = 7.5 if active else 6.5
            shadow(p, point, radius, .22, 1.75, .5)
            disc(p, point, radius, WHITE, color, 1.5)
            if i == 1 or active:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(point, radius-3.5, radius-3.5)
