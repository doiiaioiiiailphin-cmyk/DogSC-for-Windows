"""EditorSegmentedControl using measured SwiftUI surfaces and matched geometry."""
from __future__ import annotations

from time import monotonic
from PySide6.QtCore import Qt, QRectF, QAbstractAnimation
from PySide6.QtGui import QColor, QPainter, QFont, QFontMetrics
from PySide6.QtWidgets import QWidget, QPushButton, QButtonGroup, QSizePolicy

from ui_motion import Motion, duration, plate
from ui_segment import thumb, track
from engine.drawing import shaped
from .theme import ink, row, tr, glyph
from .measured_text import draw_line,measured_line


class _Choice(QPushButton):
    def __init__(self,title,mark):
        super().__init__(tr(title))
        self.setProperty("string",title)
        self.setProperty("glyph",mark)
        self.setAccessibleName(self.text())
        self.setToolTip(self.text())
        self.setFixedHeight(26)
        self.setObjectName("segment")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setStyleSheet("font-size:12px;padding:0;")
        self.hover=Motion(self,"micro",lambda value:self.update())
        self.press=Motion(self,"micro",lambda value:self.update())
        self.pressed.connect(lambda:self.press.play(1))
        self.released.connect(lambda:self.press.play(0))

    def enterEvent(self,event):
        super().enterEvent(event)
        self.hover.play(1)

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self.hover.play(0)

    def paintEvent(self,event):
        bounds=QRectF(self.rect())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():painter.setOpacity(.45)
            if self.hover.current>0 and not self.isChecked():
                wash=QColor(ink.title)
                wash.setAlphaF(.07*self.hover.current)
                painter.fillPath(shaped(bounds,7),wash)
            mark=self.property("glyph")
            if mark and mark.startswith("openingTiming."):
                key=mark.split(".",1)[1]
                state="selected" if self.isChecked() else "hover" if self.underMouse() else "idle"
                width=min((78,85,89,94,112),key=lambda w:abs(w-self.width()))
                artwork=plate(f"timing-{ink.language}-{key}-{state}-{width}",ink.dark,self.devicePixelRatioF())
                painter.setOpacity(painter.opacity()*(1-.3*self.press.current))
                painter.drawImage(QRectF((self.width()-width)*.5,0,width,26),artwork)
                return
            color=ink.title if self.isChecked() or self.underMouse() else ink.secondary
            label=self.text()
            f=self.font()
            f.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Medium)
            space=self.width()-(19 if mark else 0)
            def width():
                return max((QFontMetrics(f).horizontalAdvance(t) for t in label.splitlines()),default=0)
            while width()>space and f.pixelSize()>9:f.setPixelSize(f.pixelSize()-1)
            size=width()
            box,advance=measured_line(label,12.5)
            layout=box and "\n" not in label and (advance or size)<=space
            if layout and advance:size=advance
            if mark and size>space:
                mark=None
            if self.isChecked():painter.setOpacity(painter.opacity()*(1-.3*self.press.current))
            if mark:
                x=(self.width()-size-19)/2
                painter.save()
                if not self.isChecked():painter.setOpacity(painter.opacity()*(1-.4*self.press.current))
                glyph(painter,mark,QRectF(x,(self.height()-13)/2,13,13),color)
                painter.restore()
                bounds.adjust(19,0,0,0)
            elif not self.isChecked():
                painter.setOpacity(painter.opacity()*(1-.4*self.press.current))
            painter.setFont(f)
            painter.setPen(QColor(color))
            if layout:
                draw_line(painter,bounds,label,12.5,600 if self.isChecked() else 500,Qt.AlignmentFlag.AlignHCenter)
            else:
                painter.drawText(bounds,Qt.AlignmentFlag.AlignCenter,label)


class Segments(QWidget):
    def __init__(self,options,selected,changed,owner=None):
        super().__init__()
        self.setFixedHeight(30)
        self.group=QButtonGroup(self)
        self.buttons={}
        self.owner=owner
        self.changed=changed
        self.selected=selected
        self.slide=Motion(self,"snappy",lambda v:self.update(),start=1.)
        self.origin=None
        self.first_show=True
        layout=row(self,2,2)
        for key,title,mark in options:
            item=_Choice(title,mark)
            item.setChecked(key==selected)
            item.clicked.connect(lambda checked=False,k=key:self.changed(k))
            self.buttons[key]=item
            self.group.addButton(item)
            layout.addWidget(item,1)
        self.identity=tuple((key,b.toolTip()) for key,b in self.buttons.items())
        self.group.buttonToggled.connect(self._toggled)

    def _toggled(self,item,selected):
        if not selected:return
        # QPushButton can synchronously repaint between toggled and clicked.
        # Capture the currently displayed position before exposing the new key.
        key=next(k for k,b in self.buttons.items() if b is item)
        before=self.selected
        if key!=before and before in self.buttons and self.isVisible():
            if self.owner is not None:
                self.owner._last_segment=(self.identity,before,key,monotonic())
            self.origin=self.presented(before)
            self.slide.play(1.,start=0.)
        self.selected=key
        self.update()

    def showEvent(self,event):
        super().showEvent(event)
        if not self.first_show:return
        self.first_show=False
        candidate=getattr(self.owner,"_last_segment",None)
        if candidate:
            identity,before,after,t0=candidate
            elapsed=monotonic()-t0
            if (self.identity==identity and after==self.selected and before in self.buttons
                    and elapsed<duration("snappy")):
                self.origin=QRectF(self.buttons[before].geometry())
                self.slide.play(1.,start=0.)
                self.slide.setCurrentTime(round(elapsed*1000))

    def presented(self,key):
        b=self.buttons.get(key)
        if not b:return QRectF()
        result=QRectF(b.geometry())
        if self.origin is not None and self.slide.state()!=QAbstractAnimation.State.Stopped:
            v=self.slide.current
            result=QRectF(*(a+(b-a)*v for a,b in zip(self.origin.getRect(),result.getRect())))
        return result

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            track(p,self.rect(),ink.dark)
            if self.selected in self.buttons and self.buttons[self.selected].isChecked():
                thumb(p,self.presented(self.selected),ink.dark)
