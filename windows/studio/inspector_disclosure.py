"""InspectorRowLabel and EditorDisclosure. Playback uses macOS MotionViews samples."""
from __future__ import annotations

from PySide6.QtCore import QEvent,QRectF,Qt,QObject
from PySide6.QtGui import QColor,QPainter
from PySide6.QtWidgets import QLabel,QGraphicsOpacityEffect,QSizePolicy

from ui_motion import Motion,reduced,continuous
from .theme import ink,glyph,tr,button,row
from .measured_text import LineLabel
from .measurements import data


def describe(button,detail):
    button.setAccessibleDescription(tr(detail))
    if button.isCheckable():
        button.setToolTip(" · ".join([tr("收起" if button.isChecked() else "展开"),
                                    button.accessibleName(),tr(detail)]))


class _DisclosureSurface(QObject):
    def __init__(self,control):
        super().__init__(control)
        self.hover=Motion(self,"micro",lambda _:control.update())
        control.installEventFilter(self)

    def eventFilter(self,widget,event):
        kind=event.type()
        if kind==QEvent.Type.Enter:self.hover.play()
        elif kind==QEvent.Type.Leave:self.hover.play(0)
        elif kind==QEvent.Type.Paint and self.hover.current>0 and widget.isEnabled():
            color=QColor(ink.title)
            color.setAlphaF(.05*self.hover.current)
            with QPainter(widget) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.fillPath(continuous(QRectF(widget.rect()),10),color)
        return False


def disclosure_button(title,detail,expanded,callback,*,triggered=False):
    pad=data()["gaps"]["expandedButton"]
    b=button("",callback)
    b.setAccessibleName(tr(title))
    b.setFixedHeight(44)
    b.setStyleSheet("QPushButton,QPushButton:hover,QPushButton:pressed{background:transparent;border:none;padding:0;}")
    b.surface=_DisclosureSurface(b)
    layout=row(b,margin=(pad,0,pad,0),gap=8)
    lab=LineLabel(title,14,500,ink.title)
    layout.addWidget(lab)
    layout.addSpacing(8)
    if detail:
        text=LineLabel(detail,13,400,ink.secondary,Qt.AlignmentFlag.AlignRight)
        text.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        text.setObjectName("editor.disclosure.detail")
        text.setToolTip(detail)
        layout.addWidget(text,1)
    else:layout.addStretch()
    b.disclosure_expanded=expanded
    update_detail(b,detail)
    layout.addWidget(Chevron(b,expanded,overview=False,triggered=triggered))
    for child in b.findChildren(QLabel):child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return b


def update_detail(control,detail):
    text=control.findChild(QLabel,"editor.disclosure.detail")
    if text is not None and text.text()!=tr(detail):
        text.setText(tr(detail))
        text.setToolTip(tr(detail))
    control.setAccessibleDescription(tr("，").join(filter(None,(tr(detail) if detail else "",
        tr("已展开" if control.disclosure_expanded else "已折叠")))))


class Chevron(QLabel):
    """AppLineIcon.chevron in the parent button's unchanged hit rectangle."""
    def __init__(self,button,expanded,*,overview,triggered=False):
        super().__init__(button)
        self.expanded=expanded
        self.overview=overview
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(14 if overview else 20,20)
        self.hover=Motion(self,"snappy",self.redraw)
        duration="snappy" if overview else "standard"
        self.rotate=Motion(self,duration,self.redraw,float(expanded))
        if triggered and (expanded or not overview) and not reduced():
            self.rotate.play(float(expanded),start=float(not expanded))
        if overview:
            button.installEventFilter(self)

    def eventFilter(self,watched,event):
        if event.type()==QEvent.Type.Enter:self.hover.play()
        elif event.type()==QEvent.Type.Leave:self.hover.play(0.)
        return False

    def redraw(self,value):
        self.update()

    def paintEvent(self,event):
        tint=QColor(ink.mark)
        offset=0.
        if self.overview:
            t=max(0.,min(1.,max(self.rotate.current,self.hover.current)))
            if not self.expanded and not reduced():offset=2*self.hover.current
            final=QColor(ink.focus)
            tint=QColor.fromRgbF(*(a+(b-a)*t for a,b in zip(tint.getRgbF(),final.getRgbF())))
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.translate((6 if self.overview else 10)+offset,10)
            p.rotate(90*self.rotate.current)
            glyph(p,"chevron",QRectF(-6,-6,12,12),tint)


def reveal_overview(slot):
    """Match the stock asymmetric opacity insertion. Removal has no transition."""
    if reduced():return
    surface=QGraphicsOpacityEffect(slot)
    slot.setGraphicsEffect(surface)
    surface.setOpacity(0)
    transition=slot.overview_transition=Motion(slot,"snappy",surface.setOpacity)
    transition.finished.connect(lambda:slot.setGraphicsEffect(None))
    transition.play()
