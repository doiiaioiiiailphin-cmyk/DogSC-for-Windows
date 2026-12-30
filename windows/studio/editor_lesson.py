"""Replay the untouched SwiftUI LessonArt and the three tour CA tracks.

The independent probes in .build/audit/mac/capture/{lessons.sh,tour.py}
record the original source hashes, times, paths, plate and image hashes.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from zipfile import ZipFile

from PySide6.QtCore import QAbstractAnimation, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QColor, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget

from ui_motion import reduced
from .theme import ink, tr


@lru_cache(maxsize=2)
def assets(key):
    path = Path(__file__).resolve().parents[1] / ("ui_" + key + ".zip")
    bundle = ZipFile(path)
    return bundle, json.loads(bundle.read("manifest.json"))


@lru_cache(maxsize=1)
def times():
    bundle, _ = assets("tour")
    return json.loads(bundle.read("tour.json"))


@lru_cache(maxsize=24)
def frame(key, name):
    bundle, _ = assets(key)
    image = QImage.fromData(bundle.read(name), "PNG")
    if image.isNull():
        raise ValueError(name)
    return image


class Track(QAbstractAnimation):
    """Direct samples, with the native step and entrance clocks kept apart."""
    def __init__(self, owner, name, draw):
        super().__init__(owner)
        self.name = name
        self.draw = draw

    def duration(self):
        return round(1000*(len(times()["values"][self.name])-1)/times()["hz"])

    def updateCurrentTime(self, ms):
        values = times()["values"][self.name]
        self.draw(values[min(len(values)-1, round(times()["hz"]*ms/1000))])

    def replay(self):
        self.stop()
        if reduced():
            self.draw(1.)
        else:
            self.start()


class Lesson(QAbstractButton):
    """Only the original silent demonstration changes when a hint is replayed."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(284,68)
        self.setToolTip(tr("重播小演示"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clock = _LessonClock(self)
        self.clicked.connect(self.replay)
        self.step = None
        self.index = 0

    def select(self, step, title):
        self.step = step
        self.setAccessibleName(tr("重播「%@」演示").replace("%@",title))
        self.replay()

    def replay(self):
        self.clock.stop()
        self.index = -1 if reduced() else 0
        self.update()
        if not reduced():
            self.clock.start()

    def paintEvent(self,event):
        if self.step is None:
            return
        _, manifest = assets("lessons")
        scale = 2 if self.devicePixelRatioF()>1. else 1
        stem = f"{self.step}.{'dark' if ink.dark else 'light'}.{scale}x"
        sample = manifest["images"][stem][self.index]
        image = frame("lessons", sample+".png")
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(self.rect(), image)


class _LessonClock(QAbstractAnimation):
    def duration(self):
        _, manifest = assets("lessons")
        return round((manifest["delay"]+manifest["duration"])*1000)

    def updateCurrentTime(self,ms):
        _, manifest = assets("lessons")
        sec = max(0.,ms*.001-manifest["delay"])
        index = min(len(manifest["values"])-1,int(sec*manifest["hz"]+.5))
        owner = self.parent()
        if index != owner.index:
            owner.index=index
            owner.update()


def points(name, rect):
    """Only extend the straight edges of an original continuous highlight."""
    _, manifest = assets("tour")
    original=manifest["paths"][name]
    width,height=original[0][1],original[0][2]*2
    def coordinate(v,old,new):
        if v==old/2:
            return new/2
        return v if v<old/2 else new-(old-v)
    return tuple((op, tuple(
        rect.y()+coordinate(v,height,rect.height()) if i%2 else
        rect.x()+coordinate(v,width,rect.width())
        for i,v in enumerate(values))) for op,*values in original)


class Highlight(QWidget):
    """The editor shade is transparent to input, including the highlighted area."""
    def __init__(self,editor):
        super().__init__(editor.root)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.alpha=1.
        self.shape=()
        self.current=()
        self.start=()
        self.glide=Track(self,"tourGlide",self._tick)
        self.hide()

    def opacity(self,value):
        self.alpha=value
        self.update()

    def move_to(self,name,target,glide):
        self.setGeometry(self.parentWidget().rect())
        rect=QRectF(target).intersected(QRectF(self.rect()).adjusted(5,5,-5,-5))
        if min(rect.width(),rect.height())<=3:
            return
        shape=points(name,rect)
        if self.shape==shape and self.isVisible():
            return
        self.glide.stop()
        self.start=self.current
        self.shape=shape
        if glide and self.start:
            self.glide.replay()
        else:
            self._tick(1.)

    def _tick(self,t):
        if t>=1.:
            self.current=self.shape
        else:
            self.current=tuple((op,tuple(a+(b-a)*t for a,b in zip(before,after)))
                               for (op,before),(_,after) in zip(self.start,self.shape))
        self.update()

    def paintEvent(self,event):
        if not self.current:
            return
        path=QPainterPath()
        commands={"M":path.moveTo, "L":path.lineTo, "C":path.cubicTo,
                  "Q":path.quadTo, "Z":path.closeSubpath}
        for op,values in self.current:
            commands[op](*values)
        cover=QPainterPath()
        cover.addRect(QRectF(self.rect()))
        cover.addPath(path)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setOpacity(self.alpha)
            p.fillPath(cover,QColor.fromRgbF(.025,.025,.025,.19))
            # CAShapeLayer resolves the NSColor stroke in the system light
            # appearance in both native editor-tour reference runs.
            p.strokePath(path,QPen(QColor("#155FC5"),1.35))

