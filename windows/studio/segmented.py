"""EditorSegmentedControl using measured SwiftUI surfaces and matched geometry."""
from __future__ import annotations

from weakref import ref
from PySide6.QtCore import Qt, QRectF, QAbstractAnimation, QEvent
from PySide6.QtGui import QColor, QPainter, QFont, QFontMetrics
from PySide6.QtWidgets import QWidget, QPushButton, QButtonGroup, QSizePolicy
from shiboken6 import isValid

from ui_motion import Motion, plate, reduced
from ui_segment import thumb, track
from engine.drawing import shaped
from .theme import ink, row, tr, glyph
from .measured_text import draw_line,measured_line


class SelectionThumb(QWidget):
    """A single SwiftUI thumb behind existing icon buttons, keyed to the selection."""
    def __init__(self, parent, buttons=()):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.target = None
        self.origin = QRectF()
        self.slide = Motion(self, "snappy", lambda _: self.update(), start=1.)
        self.setGeometry(parent.rect())
        self.lower()
        parent.installEventFilter(self)
        for button in buttons:
            if button.objectName()=="segment":
                button.setStyleSheet(button.styleSheet()+
                    "QAbstractButton#segment:checked {background:transparent;border:none;}")
            button.toggled.connect(lambda checked, b=button: self.choose(b) if checked else None)
            if button.isChecked():
                self.choose(button)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize,QEvent.Type.Show):
            self.setGeometry(obj.rect())
        return False

    def presented(self):
        if self.target is None:
            return QRectF()
        end = QRectF(self.target.geometry())
        if self.origin.isEmpty() or self.slide.current==1.:
            return end
        return QRectF(*(a+(b-a)*self.slide.current for a,b in zip(self.origin.getRect(),end.getRect())))

    def choose(self, button):
        if button is self.target:
            return
        self.origin = self.presented()
        self.target = button
        self.slide.play(1., start=0. if self.isVisible() and not self.origin.isEmpty() else 1.)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            thumb(painter,self.presented(),ink.dark)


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
            if mark in ("cardGrid","editTrace"):
                glyph(painter,mark,QRectF((self.width()-16)/2,(self.height()-16)/2,16,16),color)
                return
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

    def _control_key(self):
        # Several rows can offer the same options. Match their binding (or
        # stable group index), inspector page and current document selection.
        doc=getattr(self.owner,"doc",None)
        binding=next((key for key,control in getattr(self.owner,"inputs",{}).items()
                      if control is self),None)
        groups=getattr(self.owner,"group_buttons",())
        if binding is None and self.group in groups:
            binding=groups.index(self.group)
        return (id(doc),getattr(self.owner,"page",None),tuple(getattr(doc,"selection",())),
                binding,self.identity)

    def _toggled(self,item,selected):
        if not selected:return
        # QPushButton can synchronously repaint between toggled and clicked.
        # Capture the currently displayed position before exposing the new key.
        key=next(k for k,b in self.buttons.items() if b is item)
        before=self.selected
        if key!=before and before in self.buttons and self.isVisible():
            self.origin=self.presented(before)
            self.slide.play(1.,start=0.)
            if self.owner is not None:
                self.owner._last_segment=(self._control_key(),ref(self))
        self.selected=key
        self.update()

    def showEvent(self,event):
        super().showEvent(event)
        if not self.first_show:return
        self.first_show=False
        candidate=getattr(self.owner,"_last_segment",None)
        if not candidate or reduced() or candidate[0]!=self._control_key():return
        prior=candidate[1]()
        if (prior is None or not isValid(prior) or prior is self or prior.isVisible()
                or prior.selected!=self.selected or prior.slide.state()==QAbstractAnimation.State.Stopped):
            return
        # The GUI thread cannot paint while the form is being rebuilt. Carry
        # over the actual clock and the fractional origin of a reversed slide.
        self.origin=QRectF(prior.origin)
        self.slide.play(1.,start=0.)
        self.slide.setCurrentTime(prior.slide.currentTime())
        self.owner._last_segment=(candidate[0],ref(self))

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
