"""Parameter controls for EditorOverlayInspector and EditorPositionPad."""
from __future__ import annotations
from PySide6.QtCore import QSignalBlocker,Qt,QPointF,QRectF
from PySide6.QtWidgets import QAbstractSpinBox,QAbstractButton,QSizePolicy,QWidget
from PySide6.QtGui import QPainter,QColor
from ui_motion import Motion, continuous
from .measurements import data
from .measured_text import LineLabel, TextBlock
from .theme import ink,tr,row,label,panel


def prop(title, *, two_lines=False):
    h=row(gap=10)
    name=LineLabel(title,13,400,ink.secondary)
    width=88 if ink.language=="en" else 64
    if two_lines and name.sizeHint().width()>width:
        # EditorPositionPad allows two lines. Balance Han labels so the
        # last character does not wrap onto a line of its own.
        text=tr(title)
        name=TextBlock(title,13,2)
        name.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)
        if all("\u3400"<=c<="\u9fff" for c in text):
            name.setContentsMargins(0,0,max(0,width-13*((len(text)+1)//2)),0)
    name.setFixedWidth(width)
    h.addWidget(name)
    return h


def segments(ui,title,options,value,fn):
    # Reuse the inspector's selection appearance inside one property row.
    shell=QWidget()
    h=prop(title)
    shell.setLayout(h)
    original=ui.form
    ui.form=h
    try:
        g=ui._segments(options,value,fn)
        g.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        h.setStretch(1,1)
    finally:
        ui.form=original
    original.addWidget(shell)
    return g


class ScrubValue:
    """Drag horizontally to scrub, or commit a number directly on Enter."""
    def __init__(self,ui,spec,fn=None):
        from .inspector import ValueBox
        key,title,access,initial,lo,hi,mult,suffix,precision=spec
        class Value(ValueBox):
            point=None
            dragging=False
            def mousePressEvent(self,ev):
                if ev.button()==Qt.MouseButton.LeftButton:
                    self.point=ev.globalPosition().x()
                    self.start_value=self.value()
                super().mousePressEvent(ev)
            def mouseMoveEvent(self,ev):
                if self.point is not None:
                    delta=ev.globalPosition().x()-self.point
                    if abs(delta)>3 and not self.dragging:
                        self.dragging=True
                        ui.doc.begin("调节"+access)
                    if self.dragging:
                        self.setValue(self.start_value+delta*max(10**-precision,(hi-lo)/140.))
                        ev.accept()
                        return
                super().mouseMoveEvent(ev)
            def mouseReleaseEvent(self,ev):
                self.point=None
                if self.dragging:
                    self.dragging=False
                    ui.doc.commit()
                super().mouseReleaseEvent(ev)
            def keyPressEvent(self,ev):
                if ev.key()==Qt.Key.Key_Escape and self.dragging:
                    self.dragging=False
                    self.point=None
                    with QSignalBlocker(self):self.setValue(self.start_value)
                    ui.doc.commit(cancel=True)
                    return
                super().keyPressEvent(ev)
        self.box=panel("group")
        self.box.setFixedHeight(26)
        h=row(self.box,(6,0,3,0),1)
        h.addWidget(label(title,"small"))
        b=self.editor=Value()
        b.setMinimumWidth(18)
        b.setFixedHeight(24)
        b.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        b.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        b.setRange(lo,hi)
        b.setDecimals(precision)
        b.setSuffix(suffix)
        b.setValue(initial*mult)
        b.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        b.setStyleSheet("QDoubleSpinBox,QDoubleSpinBox:focus{background:transparent;border:none;padding:0;font-size:12px;}")
        b.setKeyboardTracking(False)
        b.setAccessibleName(tr(access))
        h.addWidget(b,1)
        ui.inputs[key]=b
        b.valueChanged.connect(lambda x: fn(x/mult) if fn else ui._write(key,x/mult))


class ControlWell(QWidget):
    """EditorTheme.controlWell and the measured SwiftUI corner profile."""
    def __init__(self,radius):
        super().__init__()
        self.radius=radius

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            well=data()["colors"]["dark" if ink.dark else "light"]["controlWell"]
            p.fillPath(continuous(QRectF(self.rect()),self.radius),QColor.fromRgbF(*well))


class Anchor(QAbstractButton):
    def __init__(self,n):
        super().__init__()
        self.setFixedSize(14,14)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(tr(("左上","上","右上","左","居中","右","左下","下","右下")[n]))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.transition=Motion(self,"standard",lambda _:self.update())
        self.toggled.connect(self._transition)

    def _transition(self,on):
        if self.isVisible():
            self.transition.play(float(on))
        else:
            self.transition.stop()
            self.transition.current=float(on)

    def paintEvent(self,event):
        # EditorPositionPad.anchorGrid uses plain buttons, with the selected
        # circle changing from 4pt to 6pt in a fixed 14pt slot.
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            t=max(0.,min(1.,self.transition.current))
            if t:
                bg=QColor(ink.raised)
                bg.setAlphaF(t)
                p.fillPath(continuous(QRectF(self.rect()),4),bg)
            start,end=QColor(ink.mark).getRgbF(),QColor(ink.title).getRgbF()
            p.setBrush(QColor.fromRgbF(*(a+(b-a)*t for a,b in zip(start,end))))
            p.setPen(Qt.PenStyle.NoPen)
            radius=2+self.transition.current
            p.drawEllipse(QPointF(7,7),radius,radius)
