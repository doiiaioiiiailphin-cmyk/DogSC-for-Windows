"""SwiftUI line metrics with application-local Windows font fallback."""
from __future__ import annotations
from functools import lru_cache
import re
from math import ceil
from PySide6.QtCore import Qt,QRectF,QPointF,QSize
from PySide6.QtGui import QColor,QFont,QFontMetricsF,QPainter,QTextLayout,QTextOption
from PySide6.QtWidgets import QLabel,QSizePolicy
from .measurements import data,measured
from .theme import tr,ink,font

LEFT=Qt.AlignmentFlag.AlignLeft
CENTER=Qt.AlignmentFlag.AlignHCenter
RIGHT=Qt.AlignmentFlag.AlignRight


def _page():
    return data()["typography"]["en" if ink.language=="en" else "zh-Hans"]


def measured_line(value,size,mono=False,weight=400):
    source=_page()
    sid=f"{round(size,5):.8g}"
    advance=source["mono"].get(sid) if mono else None
    if advance and all(ord(c)<128 or c in "°×−—" for c in value):
        width=advance*len(value)
    elif size in (11,11.5) and " – " in value:
        width=data()["rangeWidths"].get(re.sub(r"\d","#",value))
    else:
        width=source.get("weights",{}).get(f"{sid}|{int(weight)}|{value}")
        if width is None:width=source["widths"].get(sid+"|"+value)
    return source["box"].get(sid),width


@lru_cache(maxsize=80)
def _face(size,weight,language,families,mono):
    # Qt normally rounds font sizes to integer device pixels. Work in larger
    # font units, then project to the measured logical line rectangle.
    scale=4 if language=="en" or size==12.5 else 2
    pixels=max(1,round(size*scale))
    face=font(pixels,mono=mono)
    face.setWeight(QFont.Weight(weight))
    face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return face,pixels/size


def _run(value,size,weight,mono=False):
    face,scale=_face(size,weight,ink.language,tuple(getattr(ink,"families",())),mono)
    metrics=QFontMetricsF(face)
    advance=metrics.horizontalAdvance(value)/scale
    box,width=measured_line(value,size,mono,weight)
    if not box:box=(metrics.height()/scale,metrics.ascent()/scale)
    return face,scale,metrics,advance,box,width or advance


def draw_line(p,rect,text,size,weight=400,align=LEFT,*,mono=False,minimum_scale=1.):
    """Paint a single line, including dynamic values in their real control."""
    if not text or rect.width()<1:return
    face,scale,metrics,advance,(height,ascent),width=_run(text,size,weight,mono)
    shrink=1.
    if minimum_scale<1 and width>rect.width():
        shrink=max(minimum_scale,rect.width()/width)
        width*=shrink
        height*=shrink
        ascent*=shrink
    if width>rect.width()+.5:
        text=metrics.elidedText(text,Qt.TextElideMode.ElideRight,rect.width()*scale/shrink)
        advance=metrics.horizontalAdvance(text)/scale
        width=advance*shrink
    if advance<.01:return
    x=rect.x()
    if align&RIGHT:x+=rect.width()-width
    elif align&CENTER:x+=(rect.width()-width)/2
    y=rect.y()+(rect.height()-height)/2+ascent
    p.save()
    p.setClipRect(rect,Qt.ClipOperation.IntersectClip)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(face)
    p.translate(x,y)
    p.scale(width/advance/scale,shrink/scale)
    p.drawText(QPointF(0,0),text)
    p.restore()


class TextBlock(QLabel):
    """Multiline SwiftUI Text using the AX frame of the actual localized string."""
    def __init__(self,text,size,lines):
        super().__init__(tr(text))
        self.point_size=size
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        box=measured_line("",size)[0]
        self.line_height=box[0] if box else round(size*1.22)
        self.intrinsic,height=measured(text,h=round(self.line_height*lines),role="AXStaticText")
        self.setFixedHeight(height)

    def paintEvent(self,event):
        text=self.text()
        face,scale,fm,_,_,_=_run(text,self.point_size,400)
        layout=QTextLayout(text,face)
        option=QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        i=0
        while (line:=layout.createLine()).isValid():
            line.setLineWidth(self.contentsRect().width()*scale)
            top=(i+.5)*self.line_height*scale-line.height()/2
            line.setPosition(QPointF(0,top))
            i+=1
        layout.endLayout()
        if i<1:return
        w=max(layout.lineAt(j).naturalTextWidth() for j in range(i))
        width=min(self.width(),self.intrinsic or self.width())
        with QPainter(self) as p:
            p.setPen(QColor(getattr(self,"tone",None) or ink.secondary))
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            p.scale(min(1/scale,width/max(1,w)),min(1/scale,self.height()/(self.line_height*scale*i)))
            layout.draw(p,QPointF())


class LineLabel(QLabel):
    def __init__(self,text,size,weight=400,color=None,align=LEFT):
        super().__init__(tr(text))
        self.point_size=size
        self.weight=weight
        self.tone=color
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(align|Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
        self.setProperty("sourceSize",size)
        self.setProperty("sourceWeight",weight)

    def sizeHint(self):
        if not hasattr(self,"point_size"):return super().sizeHint()
        _,_,_,_,box,w=_run(self.text(),self.point_size,self.weight)
        return QSize(ceil(w),ceil(box[0]))

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self,event):
        with QPainter(self) as p:
            if not self.isEnabled():p.setOpacity(.45)
            p.setPen(QColor(self.tone or ink.title))
            draw_line(p,QRectF(self.rect()),self.text(),self.point_size,self.weight,self.alignment())
