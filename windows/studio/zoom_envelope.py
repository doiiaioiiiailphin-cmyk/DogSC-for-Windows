"""Replay DogSC's EditorZoomEnvelope Canvas commands and forward its gestures."""
from __future__ import annotations
from PySide6.QtCore import Qt,QRectF,QPointF,QTimer
from PySide6.QtGui import QPainter,QPainterPath,QPen,QColor,QFont
from PySide6.QtWidgets import QWidget,QSizePolicy
from engine.native_motion import envelope
from .movement_edits import update
from .theme import tr,ink,font
from .measurements import data as metrics


def replay(p,commands):
    colors=(ink.focus,ink.title,"#FFFFFF",ink.sheet)
    for row in commands:
        role,alpha,stroke,rounded,nd=row[:5]
        ink_color=QColor(colors[int(role)])
        ink_color.setAlphaF(alpha)
        i=5+int(nd)
        path=QPainterPath()
        while i<len(row):
            op=row[i]
            if op==0:path.moveTo(row[i+1],row[i+2]);i+=3
            elif op==1:path.lineTo(row[i+1],row[i+2]);i+=3
            elif op==2:path.addEllipse(QRectF(*row[i+1:i+5]));i+=5
            elif op==3:path.closeSubpath();i+=1
            else:raise ValueError("Unexpected canvas path command")
        if stroke:
            pen=QPen(ink_color,stroke)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap if rounded else Qt.PenCapStyle.FlatCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin if rounded else Qt.PenJoinStyle.MiterJoin)
            if nd:pen.setDashPattern([length/stroke for length in row[5:5+int(nd)]])
            p.strokePath(path,pen)
        else:p.fillPath(path,ink_color)


class ZoomEnvelope(QWidget):
    def __init__(self,owner):
        super().__init__()
        self.ui=owner
        self.item=owner.item
        self.doc=owner.doc
        self.node=-1
        self.pointer=QPointF(-100,-100)
        self.frozen=0.
        self.setAccessibleName(tr("缩放曲线"))
        self.setFixedHeight(metrics()["motion"]["envelope"])
        monitor=getattr(owner.window(),"monitor",None)
        if monitor:monitor.position.connect(self.playhead)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def playhead(self,t):
        self.update()

    def sample(self,drag=False):
        return envelope(self.doc.data,self.item,self.doc.position,self.width(),
                        self.pointer.x(),self.pointer.y(),self.node,drag,self.frozen)

    def paintEvent(self,_event):
        data=self.sample(self.node>=0)
        if not data:return
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        try:
            replay(p,data["paths"])
            right=data["plot"][0]+data["plot"][2]
            f=font(10)
            f.setWeight(QFont.Weight.Medium)
            p.setFont(f)
            p.setPen(QColor(ink.mark))
            for y,level in zip(data["levels"],(1,2,3,4,6)):
                p.drawText(QRectF(right-40,y-14,40,14),Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter,str(level)+"×")
            for (x1,x2,y),title in zip(data["labels"],data["titles"]):
                p.drawText(QRectF((x1+x2)/2-75,y-8,150,16),Qt.AlignmentFlag.AlignCenter,tr(title))
        finally:p.end()

    def mousePressEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton or self.doc.locked(self.item):return
        self.pointer=e.position()
        hit=self.sample(True)
        if not hit or hit["node"]<0:return
        self.node=hit["node"]
        self.frozen=hit["duration"]
        self.doc.begin("调整缩放曲线")
        self.apply(hit)
        e.accept()

    def mouseMoveEvent(self,e):
        self.pointer=e.position()
        if self.node>=0:self.apply(self.sample(True))
        else:self.update()
        e.accept()

    def apply(self,hit):
        if not hit:return
        scale,entry,exit_time=hit["values"]
        with self.doc.edit("调整缩放曲线"):
            if self.node==2:
                update(self.doc,self.item,"exit_transition",exit_time)
            else:
                if self.node==0 and self.item.get("pace")!="pull":
                    update(self.doc,self.item,"transition",entry)
                update(self.doc,self.item,"scale",scale)
        self.update()

    def finish(self,refresh=True):
        if self.node<0:return
        self.node=-1
        self.frozen=0.
        self.doc.commit()
        if refresh:
            ui=self.ui
            QTimer.singleShot(0,ui,lambda:ui.refresh(True) if ui.inputs.get("envelope") is self else None)

    def mouseReleaseEvent(self,e):
        if self.node>=0 and e.button()==Qt.MouseButton.LeftButton:
            if e.position()!=self.pointer:
                self.pointer=e.position()
                self.apply(self.sample(True))
            self.finish()
            e.accept()

    def leaveEvent(self,e):
        if self.node<0:
            self.pointer=QPointF(-100,-100)
            self.update()
        super().leaveEvent(e)

    def hideEvent(self,e):
        self.finish(False)
        super().hideEvent(e)
