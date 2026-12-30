"""FirstUseTour.swift: controller, layout, navigation and export reminder."""

from __future__ import annotations

from math import floor
from types import SimpleNamespace

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QEvent, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import (QAbstractButton, QApplication, QLineEdit, QPlainTextEdit, QTextEdit,
                               QAbstractSpinBox, QComboBox, QGraphicsEffect, QWidget)

from recorder.paint import Palette
from recorder.tour import TourCard
from recorder.widgets import Surface
from ui_motion import Motion, reduced
from .editor_lesson import Highlight, Lesson, Track, frame
from .theme import tr, ink, font, tool

DONE="onboarding.tour.editor.completed"
SEEN="onboarding.editor.exportPreferences.v1.seen"
# FirstUseTourKind.editor and FirstUseTourCard.lesson. Last two steps share
# one demonstration in the upstream application.
STEPS=(
    ("library","right","library","把素材放进时间线","从左侧导入素材，双击插入或拖到目标位置。点按当前栏目可以收起面板。"),
    ("canvasbar","below","monitor","在监视器里调整构图","拖动画面里的镜头或图层调整位置。在进度条下方更改全片比例，点裁剪后拖动边角，按 Enter 完成。"),
    ("inspector","left","inspector","看清正在调整的范围","选中画面段，切到「画布」调整这一段的背景和边距。画布比例会应用到全片。"),
    ("timeline","above","timeline","安排片段的顺序","拖动片段重新排序，拖两端修剪。点时间尺定位播放头，按 {play} 播放或暂停。"),
    ("cuts","above","trim","留下需要的部分","{split} 在播放头切开，{delete} 删除选中内容。{trim_left} 向前修剪，{trim_right} 向后修剪。按 {undo} 撤销。"),
    ("settings","below","deliver","提前准备导出","在这里设置画质和编码，查看预渲染进度。可存为新项目的默认值，也可直接导出。"),
    ("export","below","deliver","保存成片","选择文件名和保存位置。剪辑会保存在项目里，导出的视频可以单独分享。"),
)


def card_frame(target, size, visible, side):
    """FirstUseTourController.cardFrame in top-left oriented coordinates."""
    target=QRectF(target)
    visible=QRectF(visible)
    w,h=size.width(),size.height()
    x=target.center().x()-w/2
    y=target.center().y()-h/2
    choices=dict(above=(x,target.top()-13-h),below=(x,target.bottom()+13),
                 left=(target.left()-13-w,y),right=(target.right()+13,y))
    order=dict(above=("above","below","left","right"),below=("below","above","left","right"),
               left=("left","right","above","below"),right=("right","left","above","below"))
    fallback=None
    clearance=target.adjusted(-12,-12,12,12)
    for name in order[side]:
        a,b=choices[name]
        a=min(max(floor(a+.5),visible.left()),visible.right()-w)
        b=min(max(floor(b+.5),visible.top()),visible.bottom()-h)
        rect=QRectF(a,b,w,h)
        if not rect.intersects(clearance):
            return rect.toRect()
        if fallback is None and not rect.intersects(target):
            fallback=rect.toRect()
    return fallback or QRect(floor(visible.center().x()-w/2+.5),round(visible.bottom()-h),w,h)


def local(editor, widget):
    return QRect(widget.mapTo(editor.root,QPoint()),widget.size())


def anchor(editor, name):
    if name=="inspector" and not editor.inspector.isVisible():
        name="toggle"
    target=dict(library=editor.left, canvasbar=editor.monitor, inspector=editor.inspector,
                timeline=editor.bottom, cuts=editor.bar, settings=editor.header.options,
                export=editor.header.export, toggle=editor.show_inspector)[name]
    if not target.isVisible():
        return None
    r=local(editor,target)
    if name=="canvasbar":
        r.setTop(local(editor,editor.monitor.slider).bottom()+4)
        r.setBottom(r.bottom()-10)
    elif name=="cuts":
        left=editor.buttons["undo"]
        right=editor.buttons["delete"]
        if not left.isVisible() or not right.isVisible():
            return None
        r=local(editor,left).united(local(editor,right))
        r.adjust(0,-2,0,2)
    return name,r


class TourPanel(Surface):
    def __init__(self,owner):
        e=owner.editor
        c=Palette(e.settings,e.resources)
        # Keep the editor appearance independent of an open recorder surface.
        shell=SimpleNamespace(theme=c,t=c.t,exclude=lambda _:False)
        flags=Qt.WindowType.Tool|Qt.WindowType.FramelessWindowHint
        super().__init__(shell,316,211,radius=16,flags=flags,parent=e,title=tr("首次使用引导"))
        self.owner=owner
        self.stroke_card=False
        self.bg=c.raised
        self.lesson=Lesson(self.body)
        self.content=TourCard(c,c.t,lambda:owner.move(-1),lambda:owner.move(1),owner.finish,
                              self.body,self.lesson,316)
        # Keep the native card metrics when the editor's global QWidget
        # style would override the recorder's per-label font sizes.
        self.content.title.setStyleSheet(f"font-size:15px;font-weight:600;background:transparent;color:{c.title};")
        self.content.main.setStyleSheet("font-size:12px;font-weight:500;")
        self.content.counter.setStyleSheet(f"font-size:12px;font-weight:500;background:transparent;color:{c.secondary};")
        self.content.next.setStyleSheet("font-size:12px;font-weight:600;")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.fade=Track(self,"tourStep",self.setWindowOpacity)
        self.entrance=Track(self,"tourEntrance",self._entrance)
        self.index=-1

    def _entrance(self,alpha):
        self.setWindowOpacity(alpha)
        self.owner.shade.opacity(alpha)

    def set_step(self,index):
        from .keymap import labels
        _,_,example,title,detail=STEPS[index]
        self.content.set_step(index,len(STEPS),tr(title),tr(detail).format_map(labels(self.owner.editor._shortcuts)))
        self.card_size(self.content.width(),max(138,self.content.height()))
        self.lesson.select(example,tr(title))
        self.index=index

    def keyPressEvent(self,event):
        if self.owner.navigate(event):
            event.accept()
        else:
            super().keyPressEvent(event)

    def closeEvent(self,event):
        if self.owner.panel is self:
            self.owner.finish()
        super().closeEvent(event)


class _TipContent(QAbstractButton):
    def __init__(self,tip):
        super().__init__(tip)
        self.title=tr("提前准备导出")
        self.detail=tr("点这里管理后台预渲染，也能记住常用的画质和编码。")
        self.setAccessibleName(self.title+" "+self.detail)
        self.setProperty("accessibilityIdentifier","editor.export.preferences.tip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(tip.open)
        self.lines=QTextLayout(self.detail,font(12),self)
        option=QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.lines.setTextOption(option)
        self.lines.beginLayout()
        while (line:=self.lines.createLine()).isValid():
            line.setLineWidth(211)
            line.setPosition(QPointF(0,20+17*line.lineNumber()+floor((15-line.height())/2)))
        self.lines.endLayout()
        self.setFixedSize(211,18+17*self.lines.lineCount())

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setPen(QColor(ink.title))
            p.setFont(font(13,True))
            p.drawText(QRect(0,0,211,16),Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter,self.title)
            p.setPen(QColor(ink.secondary))
            self.lines.draw(p,QPointF())


class _TipPlate(QGraphicsEffect):
    """Keep the rendered 38-point shadow outside of the interactive hit area."""
    def __init__(self,tip):
        super().__init__(tip)
        self.tip=tip

    def boundingRectFor(self,rect):
        return rect.adjusted(-38,-38,38,38)

    def draw(self,painter):
        offset=QPoint()
        layer=self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates,offset,
                                QGraphicsEffect.PixmapPadMode.NoPad)
        rect=self.sourceBoundingRect()
        scale=2 if self.tip.devicePixelRatioF()>1 else 1
        plate=frame("tour",f"tip.{'dark' if ink.dark else 'light'}.{self.tip.height()}.{scale}x.png")
        t=self.tip.motion.current
        painter.save()
        painter.setOpacity(max(0.,min(1.,t)))
        if t!=1. and not reduced():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(rect.topRight())
            painter.scale(.975+.025*t,.975+.025*t)
            painter.translate(-rect.topRight())
        painter.drawImage(self.boundingRectFor(rect),plate)
        painter.drawPixmap(offset,layer)
        painter.restore()


class ExportTip(QWidget):
    """One reminder after upgrading a user who already completed the tour."""
    def __init__(self,editor):
        super().__init__(editor.root)
        self.editor=editor
        self.content=_TipContent(self)
        self.setFixedSize(263,self.content.height()+24)
        self.content.move(14,12)
        self.close_button=tool("close","关闭提示",self.dismiss,20,12,ink.secondary)
        self.close_button.setParent(self)
        self.close_button.move(234,12)
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)
        self.plate=_TipPlate(self)
        self.motion=Motion(self,"panel",lambda _:self.plate.update())
        self.motion.finished.connect(self._settled)
        self.setGraphicsEffect(self.plate)
        self.hide()

    def place(self):
        ref=local(self.editor,self.editor.header.options)
        # EditorExportPreferencesButton.swift:42,252–255 anchors on topTrailing.
        self.move(ref.right()+1+12-self.width(),ref.top()+42)

    def present(self):
        self.place()
        self.show()
        self.raise_()
        self.motion.play(1.,0.)
        self.timer.start(10_000)

    def dismiss(self):
        self.timer.stop()
        self.motion.play(0.)

    def _settled(self):
        if self.motion.end==0.:
            self.hide()

    def open(self):
        self.dismiss()
        self.editor.invoke("preferences")

class EditorTour(QObject):
    """Only editor-local keys are reserved while a live guide is visible."""
    def __init__(self,editor):
        super().__init__(editor)
        self.editor=editor
        self.index=0
        self.panel=None
        self.shade=None
        self.tip=None
        self.closed=False
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._arrive)
        self.queue=QTimer(self)
        self.queue.setSingleShot(True)
        self.queue.timeout.connect(self._update)
        for item in (editor,editor.root,editor.left,editor.inspector,editor.monitor,editor.timeline,
                     editor.monitor.canvas,editor.monitor.slider,
                     editor.bottom,editor.bar,editor.header.options,editor.header.export):
            item.installEventFilter(self)
        editor.monitor.playState.connect(self.request)
        editor.monitor.cropActive.connect(self.request)
        editor.monitor.slider.sliderPressed.connect(self.request)
        editor.monitor.slider.sliderReleased.connect(self.request)
        editor.header.options.clicked.connect(self.seen)
        self.request()

    def done(self):
        return self.editor.settings.value(DONE,False,type=bool)

    def seen(self):
        self.editor.settings.setValue(SEEN,True)
        if self.tip and self.tip.isVisible():
            self.tip.dismiss()

    def restart(self):
        self._hide()
        self.index=0
        self.editor.settings.setValue(DONE,False)
        self.request()

    def request(self):
        if not self.closed and not self.queue.isActive():
            self.queue.start(0)

    def eventFilter(self,obj,event):
        kind=event.type()
        if kind==QEvent.Type.KeyPress and self.panel and obj is not self.editor and self.navigate(event):
            event.accept()
            return True
        if kind in (QEvent.Type.Move,QEvent.Type.Resize,QEvent.Type.Show,QEvent.Type.Hide,
                    QEvent.Type.MouseButtonPress,QEvent.Type.MouseButtonRelease,
                    QEvent.Type.WindowActivate,QEvent.Type.WindowDeactivate,QEvent.Type.WindowBlocked,
                    QEvent.Type.WindowUnblocked,QEvent.Type.WindowStateChange):
            self.request()
        return False

    def eligible(self):
        e=self.editor
        return (not self.closed and not e.is_closed and e.isVisible() and not e.isMinimized()
                and e._wide_view is None and e._focus_view is None and not e._full
                and e.monitor.canvas.crop is None and QApplication.activeModalWidget() is None
                and QApplication.activeWindow() in (e,self.panel,None)
                and e.header.isVisible())

    def _hint_allowed(self):
        # ExportPreferencesHint.eligible: wait for a *continuous* idle interval.
        e=self.editor
        m=e.monitor
        export=getattr(e,"_export_dialog",None)
        return (not m.playing and not m.slider.isSliderDown() and not m.canvas.skimming
                and m.snapshot is not None and m.canvas.drag is None and e.timeline.drag is None
                and getattr(e.doc,"_gesture",None) is None and not getattr(e,"_export_preferences",None)
                and not (export and export.task is not None)
                and QApplication.activePopupWidget() is None)

    def _update(self):
        if not self.eligible():
            self._hide()
            return
        if self.done():
            if not self._hint_allowed():
                self.timer.stop()
                if self.tip and self.tip.isVisible():
                    self.tip.dismiss()
                return
            if self.tip and self.tip.isVisible():
                self.tip.place()
            elif not self.editor.settings.value(SEEN,False,type=bool) and not self.timer.isActive():
                self.timer.start(950)
            return
        if self.panel:
            self._place()
        elif not self.timer.isActive() and anchor(self.editor,STEPS[self.index][0]):
            self.timer.start(350)

    def _arrive(self):
        if not self.eligible():
            return
        if self.done():
            if self._hint_allowed() and not self.editor.settings.value(SEEN,False,type=bool):
                self.seen()
                self.tip=ExportTip(self.editor)
                self.tip.present()
            return
        self.shade=Highlight(self.editor)
        self.panel=TourPanel(self)
        self._place()

    def _place(self):
        e=self.editor
        panel=self.panel
        name,side,*_=STEPS[self.index]
        spot=anchor(e,name)
        if not spot:
            self._hide()
            return
        name,target=spot
        visible=e.screen().availableGeometry()
        owner=e.frameGeometry().intersected(visible)
        if owner.width()>386 and owner.height()>370:
            visible=owner
        visible=visible.adjusted(12,12,-12,-12)
        changed=panel.index!=self.index
        initial=panel.index<0
        if changed:
            panel.set_step(self.index)
        self.shade.move_to(name,target,changed and not initial)
        self.shade.show()
        self.shade.raise_()
        screen=target.translated(e.root.mapToGlobal(QPoint()))
        frame=card_frame(screen,panel.body.size(),visible,side)
        if panel.card().topLeft()!=frame.topLeft():
            panel.place(frame.topLeft())
        if initial:
            panel.entrance.replay()
            panel.present(False)
        elif changed:
            panel.entrance.stop()
            self.shade.opacity(1.)
            panel.fade.replay()
            panel.raise_()

    def move(self,delta):
        if not self.panel:
            return
        self.index=max(0,self.index+delta)
        if self.index>=len(STEPS):
            self.finish()
        else:
            self._place()

    def navigate(self,event):
        if not self.panel or not self.panel.isVisible():
            return False
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.AltModifier|
                                Qt.KeyboardModifier.ShiftModifier|Qt.KeyboardModifier.MetaModifier):
            return False
        if QApplication.activePopupWidget() or QApplication.activeModalWidget():
            return False
        if isinstance(QApplication.focusWidget(),(QLineEdit,QTextEdit,QPlainTextEdit,QAbstractSpinBox,QComboBox)):
            return False
        key=event.key()
        if key not in (Qt.Key.Key_Return,Qt.Key.Key_Enter,Qt.Key.Key_Left,Qt.Key.Key_Right,Qt.Key.Key_Escape):
            return False
        if not event.isAutoRepeat():
            if key==Qt.Key.Key_Escape:
                self.finish()
            else:
                self.move(-1 if key==Qt.Key.Key_Left else 1)
        return True

    def finish(self):
        self.editor.settings.setValue(DONE,True)
        self.seen()
        self._hide()

    def _hide(self):
        self.timer.stop()
        if self.tip:
            self.tip.hide()
            self.tip.deleteLater()
            self.tip=None
        if self.panel:
            self.panel.fade.stop()
            self.panel.entrance.stop()
            self.panel.lesson.clock.stop()
            self.panel.hide()
            self.panel.deleteLater()
            self.panel=None
        if self.shade:
            self.shade.hide()
            self.shade.deleteLater()
            self.shade=None

    def close(self):
        self.closed=True
        self.queue.stop()
        self._hide()

