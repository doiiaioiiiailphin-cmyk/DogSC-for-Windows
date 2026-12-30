"""The shared FirstUseTourCard. Its owner handles placement and spotlighting."""
from functools import lru_cache
import json
from math import ceil
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen,
                           QTextCharFormat, QTextLayout, QTextOption)
from PySide6.QtWidgets import QLabel, QWidget

import ui_motion
from ui_fonts import ui_width
from .label_metrics import TOUR_COPY
from .paint import font, ink, rounded_path
from .widgets import Action, LEFT


@lru_cache(maxsize=1)
def _recorder_outlines():
    """CGPath elements exported from the original FirstUseTourShadeView."""
    source = Path(__file__).with_name("viewfinder")/"tour-rings.json"
    result = {}
    for key, data in json.loads(source.read_bytes()).items():
        shape = QPainterPath()
        commands = (shape.moveTo, shape.lineTo, shape.quadTo, shape.cubicTo, shape.closeSubpath)
        for kind, *points in data["path"]:
            commands[int(kind)](*points)
        result[key] = shape, data["width"], data["opacity"]
    return result


def recorder_outline(wheel_width, page, frame):
    width = min((90,115), key=lambda w: abs(w-wheel_width))
    source, stroke, opacity = _recorder_outlines()[f"{width}-{page}"]
    shape = QPainterPath(source)
    box = source.boundingRect()
    # The endpoints come from the Swift layout on this device. Only the
    # straight runs may grow when different font metrics widen the wheel.
    if box != frame:
        for i in range(shape.elementCount()):
            p = source.elementAt(i)
            dx = frame.left()-box.left() if p.x < box.center().x() else frame.right()-box.right()
            dy = frame.top()-box.top() if p.y < box.center().y() else frame.bottom()-box.bottom()
            shape.setElementPositionAt(i,p.x+dx,p.y+dy)
    return shape, stroke, opacity


def glide_path(start, end, fraction):
    """CASpringAnimation(keyPath: 'path') between corresponding native control points."""
    current = QPainterPath(end)
    for i in range(current.elementCount()):
        a, b = start.elementAt(i), end.elementAt(i)
        current.setElementPositionAt(i,a.x+(b.x-a.x)*fraction,a.y+(b.y-a.y)*fraction)
    return current


def _measured_copy(label, text, geometry):
    """Lay out the unchanged text using FirstUseTourCard's native advances."""
    face = label.font()
    metrics = QFontMetricsF(face, label)
    layout = QTextLayout(text, face, label)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAnywhere)
    layout.setTextOption(option)
    ranges = []
    positions = []
    pos = 0
    for count, baseline, segments in geometry:
        end = pos + count
        # A negative left bearing must stay inside the label. Recover that
        # space at the first word boundary so all later x positions agree.
        inset = max(0., -metrics.leftBearing(text[pos]))
        positions.append((count, inset, baseline))
        remaining = inset
        for size, advance in segments:
            token = text[pos:pos+size]
            if remaining and token == " ":
                advance -= remaining
                remaining = 0.
            tracking = face.letterSpacing() + (advance - metrics.horizontalAdvance(token)) / size
            span = QTextLayout.FormatRange()
            span.start, span.length = pos, size
            style = QTextCharFormat()
            style.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
            style.setFontLetterSpacing(round(tracking*64)/64)  # Qt's 26.6 text units
            span.format = style
            ranges.append(span)
            pos += size
        pos = end  # include the original trailing inter-word space
    layout.setFormats(ranges)
    layout.beginLayout()
    try:
        for count, x, base in positions:
            line = layout.createLine()
            if not line.isValid():
                return None
            line.setNumColumns(count)
            if line.textLength() != count or x + line.naturalTextWidth() > label.width():
                return None
            line.setPosition(QPointF(x, base-line.ascent()))
    finally:
        layout.endLayout()
    return layout


class _TourLabel(QLabel):
    def __init__(self, parent, color):
        super().__init__(parent)
        self.color = QColor(color)
        self.recorder = parent.recorder
        self.lines = None

    def measure(self, width):
        geometry = TOUR_COPY.get(self.text()) if self.recorder and self.width() == width else None
        self.lines = _measured_copy(self, self.text(), geometry) if geometry else None
        self.update()

    def paintEvent(self, event):
        if self.lines is None:
            super().paintEvent(event)
            return
        with QPainter(self) as p:
            p.setPen(self.color)
            self.lines.draw(p,QPointF())


class _Copy(_TourLabel):
    """SwiftUI .lineSpacing(3) with a natural number of untruncated lines."""
    def __init__(self, parent, color, width):
        super().__init__(parent, color)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setFixedWidth(width)
        english = parent.c.language == "en"
        # Match the 12.5 pt em at the 270 pt measure of the stock recorder cards.
        if parent.recorder:
            face = font(12.5,600 if english else 500)
            face.setStretch(100 if english else 102)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.25 if english else .38)
        else:
            face = font(12.5,550 if english else 500)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.5)
        self.setFont(face)

    def set_copy(self, text, minimum):
        self.setText(text)
        self.measure(270)
        if self.lines is not None:
            self.setFixedHeight(max(minimum,self.lines.lineCount()*18-3))
            return
        lines = QTextLayout(text,self.font(),self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        lines.setTextOption(option)
        lines.beginLayout()
        while True:
            line = lines.createLine()
            if not line.isValid():
                break
            line.setLineWidth(self.width())
        lines.endLayout()
        for i in range(lines.lineCount()):
            line = lines.lineAt(i)
            x = 0
            if self.recorder and line.textLength() and line.textStart() < len(text):
                # The shipped face has a negative left bearing for A and t.
                bearing = self.fontMetrics().leftBearing(text[line.textStart()])
                x = max(0,min(-bearing,self.width()-line.naturalTextWidth()))
            line.setPosition(QPointF(x,i*18+(15-line.height())//2))
        self.lines = lines
        self.setFixedHeight(max(minimum,lines.lineCount()*18-3))
        self.update()


class _TourAction(Action):
    """FirstUseTourButtonStyle for the recorder callout."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.contact = ui_motion.Motion(self,"contact",lambda _:self.update())

    def enterEvent(self, event):
        super().enterEvent(event)
        self.contact.play(1.,start=1. if self.c.reduced else None)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.contact.play(0.,start=0. if self.c.reduced else None)

    def draw_background(self, p):
        shape = rounded_path(QRectF(self.rect()),8)
        hover = max(0.,min(1.,self.contact.current))
        if self.kind == "primary":
            p.fillPath(shape,QColor(self.c.accent))
            p.fillPath(shape,ink("#000000",.14 if self.isDown() else .07*hover))
        else:
            p.fillPath(shape,ink(self.c.title,.10 if self.isDown() else .06*hover))

    def draw_focus(self, p):
        p.strokePath(rounded_path(QRectF(self.rect()).adjusted(1,1,-1,-1),7),
                     QPen(QColor(self.c.accent),2))


class TourCard(QWidget):
    """Portable content view for an original recorder or editor first-use card."""
    def __init__(self,c,t,previous,next_,skip,parent=None,lesson=None,width=302,recorder=False):
        super().__init__(parent)
        self.c, self.t = c, t
        self.recorder = recorder
        self.setFixedWidth(width)
        self.setAccessibleName(t("首次使用引导","Getting Started"))
        self.title = _TourLabel(self, c.title)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setAlignment(LEFT)
        title_face = font(15,600)
        if recorder and c.language == "en":
            # The native 15 pt heading starts at y=18 on the 302 pt cards.
            title_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.2)
        self.title.setFont(title_face)
        self.title.setStyleSheet(f"background:transparent;color:{c.title};")
        self.title.setWordWrap(True)
        button = _TourAction if recorder else Action
        self.skip = button(c,"","line:close",skip,parent=self,kind="quiet",radius=8,
                           width=23,height=23,isize=12,tip=t("跳过引导","Skip Tour"),name="tour.skip")
        self.skip.move(width-39,13)
        self.main = _Copy(self,c.body,width-32)
        self.counter = QLabel(self)
        self.counter.setAlignment(LEFT)
        counter_face = font(11.5,500)
        if recorder:
            # FirstUseTourCard uses .monospacedDigit() within the same UI face.
            counter_face.setFeature(QFont.Tag("tnum"), 1)
            counter_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.2)
            self.counter.setContentsMargins(0,0,0,2)
        self.counter.setFont(counter_face)
        self.counter.setStyleSheet(f"background:transparent;color:{c.secondary};")
        self.previous = button(c,"","line:chevronLeft",previous,parent=self,kind="quiet",radius=8,
                               width=30,height=28,isize=12,tip=t("上一步","Previous"),name="tour.previous")
        self.next = button(c,fn=next_,parent=self,kind="primary",radius=8,size=12.5,weight=600,
                           height=28,padding=12,name="tour.next")
        for btn in (self.skip,self.previous,self.next):
            btn.track_only = True
        self.lesson = lesson
        if lesson is not None:
            lesson.setParent(self)
            lesson.setFixedSize(width-32,68)
            lesson.show()

    def set_step(self,index,count,title,detail,*,shows_previous=True,primary_title=None):
        t = self.t
        self.title.setText(title)
        tw = self.width()-32-29
        th = max(23,self.title.heightForWidth(tw))
        self.title.setGeometry(16,13,tw,th)
        self.title.measure(241)
        y = 13+th+10
        if self.lesson is not None:
            self.lesson.move(16,y)
            y += 78
        self.main.set_copy(detail,51 if self.recorder else 0)
        self.main.move(16,y)
        y += self.main.height()+13
        self.counter.setText(f"{index+1} / {count}")
        self.counter.setAccessibleName(t("第 %d 步，共 %d 步","Step %d of %d") % (index+1,count))
        self.counter.setGeometry(16,y,82,28)
        value = primary_title or (t("完成","Done") if index == count-1 else t("下一步","Next"))
        self.next.setText(value)
        self.next.setAccessibleName(value)
        width = ui_width(self.next.font(),value)
        width = width*12.5/self.next.font().pixelSize()
        if self.recorder and self.c.language=="en":
            # Keep the original footprint with both semibold and bold text.
            width = max(ceil(width), {"Next":29, "Done":32}.get(value,0))
        else:
            width = round(width)
        self.next.setFixedWidth(width+24)
        self.next.move(self.width()-16-self.next.width(),y)
        self.previous.move(self.next.x()-36,y)
        self.previous.setVisible(shows_previous and index>0)
        self.setFixedHeight(y+28+13)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(rounded_path(QRectF(self.rect()),16),QColor(self.c.raised))
