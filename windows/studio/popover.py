"""DogSC EditorPopover.swift, shared placement and continuous edge outline."""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPoint, QRectF, QRect, QSizeF, Signal, Qt, QTimer
from PySide6.QtGui import QPainter, QPainterPath, QPen, QColor, QTransform
from PySide6.QtWidgets import QWidget, QScrollArea, QFrame, QGraphicsEffect

import ui_motion
from ui_popups import DismissOnTrigger, POPOVER_FLAGS

from .theme import ink

EDGES=("top","bottom","leading","trailing")
ARROW=10
GAP=4


class _Entrance(QGraphicsEffect):
    """EditorPopover.swift:263–278, applied only to the measured surface."""
    def __init__(self, widget, edge):
        super().__init__(widget)
        self.offset = -5 if edge=="top" else 5  # Core Animation uses an upward Y axis.
        self.reveal = ui_motion.Motion(self,"popoverReveal",lambda _:self.update())
        self.reveal.finished.connect(self._settle)

    def _settle(self):
        self.setEnabled(False)

    def draw(self,painter):
        offset=QPoint()
        layer=self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates,offset,
                                QGraphicsEffect.PixmapPadMode.NoPad)
        remainder=1-self.reveal.current
        center=self.sourceBoundingRect().center()
        scale=1-.025*remainder
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(ui_motion.value("popoverFade",self.reveal.currentTime()/1000.))
        painter.translate(center.x(),center.y()+self.offset*remainder)
        painter.scale(scale,scale)
        painter.translate(-center)
        painter.drawPixmap(offset,layer)
        painter.restore()


def reveal_popover(widget,edge):
    if ui_motion.reduced():
        return
    effect=_Entrance(widget,edge)
    widget.setGraphicsEffect(effect)
    effect.reveal.play()


def placement(anchor,visible,content,preferred,*,pinned=False,content_sized=False):
    """EditorFastPopoverAnchor.place and resolveArrowEdge, in Qt screen points."""
    if preferred not in EDGES:
        raise ValueError(preferred)
    anchor=QRectF(anchor)
    visible=QRectF(visible).adjusted(12,12,-12,-12)
    cx,cy=anchor.center().x(),anchor.center().y()
    room={"top":visible.bottom()-anchor.bottom(),"bottom":anchor.top()-visible.top(),
          "leading":visible.right()-anchor.right(),"trailing":anchor.left()-visible.left()}
    other=EDGES[EDGES.index(preferred)^1]
    horizontal=preferred in ("leading","trailing")
    need=(content.width() if horizontal else content.height())+ARROW+GAP
    # In the native editor some hosts resolve the arrow before measured
    # content arrives. Later layout retains that edge and clamps to the screen.
    edge=preferred if pinned or room[preferred]>=min(need,room[other]) else other
    width=min(content.width()+(ARROW if horizontal else 0),max(1.,visible.width()))
    height=min(content.height()+(0 if horizontal else ARROW),max(1.,visible.height()))
    if horizontal:
        left=anchor.left()-GAP-width if edge=="trailing" else anchor.right()+GAP
        top=cy-height/2
    else:
        left=cx-width/2
        top=anchor.top()-GAP-height if edge=="bottom" else anchor.bottom()+GAP
    left=max(visible.left(),min(left,visible.right()-width))
    top=max(visible.top(),min(top,visible.bottom()-height))
    center=cy-top if horizontal else cx-left
    # AppKit rounds the window's lower-left before converting back to Qt.
    # EditorContentSizedPopover places its origin without rounding, so a
    # half-point at the left edge falls in the lower screen pixel.
    frame=QRect(math.floor(left if content_sized else left+.5),math.ceil(top-.5),math.ceil(width),math.ceil(height))
    return frame,edge,center


def outline(width,height,edge,center):
    """EditorUnifiedPopoverShape, including its native four transforms."""
    x=y=.5
    w,h=(height-1.,width-1.) if edge in ("trailing","leading") else (width-1.,height-1.)
    path=QPainterPath()
    if w<=2 or h<=2:
        return path
    body=max(h-ARROW,0.)
    radius=min(10.,w/2,body/2)
    right=x+w
    bottom=y+body
    lo,hi=x+radius+10,right-radius-10
    tip=max(lo,min(center,hi)) if hi>=lo else x+w/2
    path.moveTo(x+radius,y)
    path.lineTo(right-radius,y)
    path.quadTo(right,y,right,y+radius)
    path.lineTo(right,bottom-radius)
    path.quadTo(right,bottom,right-radius,bottom)
    path.lineTo(tip+10,bottom)
    path.quadTo(tip+8,bottom,tip+6,bottom+2)
    path.lineTo(tip+2.5,bottom+7)
    path.quadTo(tip,bottom+11,tip-2.5,bottom+7)
    path.lineTo(tip-6,bottom+2)
    path.quadTo(tip-8,bottom,tip-10,bottom)
    path.lineTo(x+radius,bottom)
    path.quadTo(x,bottom,x,bottom-radius)
    path.lineTo(x,y+radius)
    path.quadTo(x,y,x+radius,y)
    path.closeSubpath()
    if edge=="top":
        return QTransform(1,0,0,-1,0,height).map(path)
    if edge=="trailing":
        return QTransform(0,1,1,0,0,0).map(path)
    if edge=="leading":
        return QTransform(0,1,-1,0,width,0).map(path)
    return path


class EditorPopover(QWidget):
    """An auto-dismissing editor popover anchored in a widget's local space.

    Use a fixed-size or layout-sized content widget. The popover takes ownership
    of content and deletes it on close. Listen to dismissed for state cleanup.
    """
    dismissed=Signal()

    def __init__(self,anchor,content,*,edge="top",anchor_rect=None,fill=None,pinned=False,content_sized=False,
                 animates_entrance=False):
        super().__init__(anchor,POPOVER_FLAGS)
        if edge not in EDGES:
            raise ValueError(edge)
        self.anchor=anchor
        self.anchor_rect=QRectF(anchor_rect) if anchor_rect is not None else None
        self.content=content
        self.edge=edge
        self.pinned=pinned
        self.animates_entrance=animates_entrance
        self.content_sized=content_sized
        self.resolved_edge=None
        self.arrow_center=120.
        self.fill=fill
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        DismissOnTrigger(self,anchor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(content.accessibleName())
        self.setObjectName("editor.content-sized-popover" if content_sized else "editor.unifiedPopover")
        self._pane=QScrollArea(self)
        self._pane.setFrameShape(QFrame.Shape.NoFrame)
        self._pane.setWidgetResizable(False)
        self._pane.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._pane.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._pane.setStyleSheet("QScrollArea{background:transparent;border:0;}")
        self._pane.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pane.setWidget(content)
        for view in (self._pane,self._pane.viewport(),content):
            view.setAutoFillBackground(False)
            # The scroll area's initial background may be restored by
            # QStyle when its host changes. Only the outer path should
            # paint the popover's body, corners and arrow.
            view.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._owner=anchor.window()
        self._moving=False
        self._retired=False
        self._schedule=QTimer(self,singleShot=True,interval=0)
        self._schedule.timeout.connect(self.reposition)
        for widget in {self.anchor,self._owner,self.content}:
            widget.installEventFilter(self)

    def popup(self):
        self.reposition()
        if self.animates_entrance:
            reveal_popover(self,self.resolved_edge)
        self.show()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        return self

    def reposition(self):
        if self._moving or self._retired:
            return
        self._moving=True
        try:
            content=self.content
            content.ensurePolished()
            if layout:=content.layout():
                layout.activate()
            hint=content.sizeHint()
            size=(hint if hint.isValid() else content.size()).expandedTo(content.minimumSize()).boundedTo(content.maximumSize())
            content.resize(size)
            screen=self.anchor.screen().availableGeometry()
            anchor=QRectF(self.anchor_rect if self.anchor_rect is not None else self.anchor.rect())
            anchor.translate(self.anchor.mapToGlobal(QPoint()))
            frame,edge,center=placement(anchor,screen,QSizeF(size),self.resolved_edge or self.edge,
                                        pinned=self.pinned,content_sized=self.content_sized)
            self.resolved_edge=edge
            self.arrow_center=center
            self.setGeometry(frame)
            inset=self.rect().adjusted(ARROW if edge=="leading" else 0,
                                       ARROW if edge=="top" else 0,
                                       -ARROW if edge=="trailing" else 0,
                                       -ARROW if edge=="bottom" else 0)
            self._pane.setGeometry(inset)
            self.update()
        finally:
            self._moving=False

    def eventFilter(self,obj,event):
        if not self._retired and self.isVisible():
            kind=event.type()
            if obj in (self.anchor,self._owner) and kind in (QEvent.Type.Hide,QEvent.Type.Close):
                self.close()
            elif (kind in (QEvent.Type.Resize,QEvent.Type.LayoutRequest,QEvent.Type.ScreenChangeInternal)
                  or kind==QEvent.Type.Move and obj is not self.content) and not self._moving:
                self._schedule.start()
        return super().eventFilter(obj,event)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self,event):
        if not self._retired:
            self._retired=True
            self._schedule.stop()
            if isinstance(effect:=self.graphicsEffect(),_Entrance):
                effect.reveal.stop()
            for widget in {self.anchor,self._owner,self.content}:
                widget.removeEventFilter(self)
            self.dismissed.emit()
            # QWidget already owns this popup through its QObject tree.
            # Avoid destroying the owner recursively while Qt dispatches a
            # pending popup DeferredDelete on the next editor event.
            self.anchor=self._owner=None
            self.deleteLater()
        super().hideEvent(event)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path=outline(self.width(),self.height(),self.resolved_edge or self.edge,self.arrow_center)
            p.fillPath(path,QColor(self.fill or ink.raised))
            border=QColor("#FFFFFF" if ink.dark else "#000000")
            border.setAlphaF(.18)
            p.strokePath(path,QPen(border,.5))

