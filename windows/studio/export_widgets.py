"""Shared visual controls for the export sheet. All distances are Qt points."""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPainterPath, QPen, QImage
from PySide6.QtWidgets import (QAbstractButton, QApplication, QDialog, QFrame,
                               QLineEdit, QSizePolicy, QWidget)
from ui_motion import Motion

from .drawing import dog_mark
from .export_choices import clock, text
from .jobs import Preview
from ui_popups import POPOVER_FLAGS
from .theme import font, glyph, ink, row, style_sheet, symbol, tool, tr

CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
NO_PEN = Qt.PenStyle.NoPen


def _tint(value, alpha):
    color = QColor(value)
    color.setAlphaF(alpha)
    return color


def _round(p, rect, r, fill, *, stroke=None, width=1):
    p.setPen(QPen(QColor(stroke), width) if stroke else NO_PEN)
    p.setBrush(QColor(fill))
    p.drawRoundedRect(rect, r, r)


def _clip(p, rect, r):
    mask = QPainterPath()
    mask.addRoundedRect(rect, r, r)
    p.setClipPath(mask)


def _fit(painter, image, rect, *, cover=False):
    if image.isNull():
        return
    scale = (max if cover else min)(rect.width()/image.width(), rect.height()/image.height())
    area = QRectF(0., 0., image.width()*scale, image.height()*scale)
    area.moveCenter(rect.center())
    painter.save()
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    painter.drawImage(area, image)
    painter.restore()


class Sheet(QDialog):
    def __init__(self, parent, name, width, popup=False):
        flags = POPOVER_FLAGS if popup else Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        super().__init__(parent, flags)
        self.setWindowTitle(tr(name))
        self.setAccessibleName(tr(name))
        self.popup = popup
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(style_sheet() + "QDialog{background:transparent}")
        self.setFixedWidth(width)
        self.radius = 12 if popup else 16

    def showEvent(self, event):
        super().showEvent(event)
        self.center_on_owner()

    def center_on_owner(self):
        if not self.popup:
            owner = self.parentWidget()
            area = (owner.screen() if owner else self.screen()).availableGeometry()
            host = owner.frameGeometry() if owner and owner.isVisible() else area
            x=host.left()+(host.width()-self.width())//2
            y=host.top()+(host.height()-self.height())//2
            self.move(max(area.left()+4, min(area.right()+1-self.width()-4, x)),
                      max(area.top()+4, min(area.bottom()+1-self.height()-4, y)))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.popup:
                from .popover import outline
                path = outline(self.width(),self.height(),getattr(self,'edge','top'),
                               getattr(self,'arrow_center',self.width()/2))
                painter.fillPath(path,QColor(ink.raised))
                painter.strokePath(path,QPen(_tint("#ffffff" if ink.dark else "#000000",.18),.5))
                return
            _round(painter, QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), self.radius,
                   ink.sheet, stroke=ink.divider)


class OutputCard(QAbstractButton):
    def __init__(self, audio):
        super().__init__()
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.title = tr("仅声音" if audio else "视频")
        self.detail = tr("剪辑后的混音 · M4A" if audio else "画面和混音 · MP4")
        self.kind = "waveform" if audio else "camera"
        self.setAccessibleName(self.title + ("、" if ink.language=="zh" else ", ") + self.detail)
        self.setAccessibleDescription(self.detail)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            chosen = self.isChecked()
            color = ink.focus if chosen else ink.title
            _round(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), 10,
                   _tint(ink.action, .10) if chosen else ink.hover if self.underMouse() else "transparent",
                   stroke=ink.action if chosen else ink.divider, width=1.5 if chosen else 1.)
            glyph(p, self.kind, QRectF(12, 13, 13, 13), color)
            p.setPen(QColor(color))
            p.setFont(font(13, True))
            p.drawText(QRectF(31, 9, self.width()-37, 20), LEFT, self.title)
            p.setPen(QColor(ink.secondary))
            p.setFont(font(11))
            if p.fontMetrics().horizontalAdvance(self.detail) > self.width()-20:
                p.setFont(font(10))
            p.drawText(QRectF(12, 30, self.width()-18, 18), LEFT, self.detail)


class NameField(QLineEdit):
    editRequested = Signal()
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setAccessibleName(tr("文件名"))
        self.setStyleSheet("QLineEdit,QLineEdit:focus {background:transparent;border:0;padding:0;font-size:14px;"
                           f"selection-background-color:{'#3F638B' if ink.dark else '#B3D7FF'};"
                           f"selection-color:{'#FFFFFF' if ink.dark else '#000000'};}}")

    def mouseDoubleClickEvent(self, event):
        if self.isReadOnly():
            self.editRequested.emit()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if not self.isReadOnly() and event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isReadOnly():
            self.editRequested.emit()
            return
        super().keyPressEvent(event)


class Folder(QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(32)
        self.setAccessibleName(tr("保存位置"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _round(p, QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8,
                   ink.hover if self.underMouse() else "transparent", stroke=ink.fine)
            glyph(p, "folder", QRectF(10, 9, 13, 13), ink.secondary)
            p.setPen(QColor(ink.mark))
            p.setFont(font(12))
            change = tr("更改")
            room = self.width()-p.fontMetrics().horizontalAdvance(change)-46
            p.drawText(QRectF(0, 0, self.width()-9, 32), RIGHT, change)
            p.setPen(QColor(ink.secondary))
            p.setFont(font(13))
            name = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, max(1, room))
            p.drawText(QRectF(31, 0, max(1, room), 32), LEFT, name)


class Coverage(QWidget):
    """Native coverage positions, including holes in the middle of a movie."""
    def __init__(self, duration, strip=False):
        super().__init__()
        self.duration = max(.001, duration)
        self.strip = strip
        self.rendering = None
        self.ranges = []
        self.images = []
        self._frame_reveal = Motion(self,"fade",lambda _:self.update(),start=1.)
        self.setFixedHeight(40 if strip else 6)

    def set_images(self, images):
        self.images = images
        self._frame_reveal.play(start=0.)

    def set_coverage(self, ranges):
        self.ranges = list(ranges)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            bounds = QRectF(self.rect())
            _clip(p, bounds, 6 if self.strip else 3)
            p.fillRect(bounds, QColor(ink.inset))
            if self.strip:
                w = self.width()/6.
                for i in range(6):
                    tile=QRectF(round(w*i), 0, round(w*(i+1))-round(w*i), self.height())
                    p.fillRect(tile,_tint("#FFFFFF" if ink.dark else "#000000",.09 if i%2==0 else .12))
                    if i<len(self.images) and not self.images[i].isNull():
                        p.setOpacity(max(0.,min(1.,self._frame_reveal.current)))
                        _fit(p, self.images[i], tile, cover=True)
                        p.setOpacity(1.)
            shade = QPainterPath()
            shade.addRect(bounds)
            for start, end in self.ranges:
                x = self.width() * start / self.duration
                w = self.width() * (end-start) / self.duration
                rect = QRectF(x, 0, w, self.height())
                shade.addRect(rect)
                p.fillRect(QRectF(x, self.height()-3, w, 3) if self.strip else rect, QColor(ink.action))
            if self.strip:
                if self.rendering:
                    start,end = self.rendering
                    x = self.width()*start/self.duration
                    w = self.width()*(end-start)/self.duration
                    rect = QRectF(x,0,w,self.height())
                    shade.addRect(rect)
                    p.fillRect(rect,_tint(ink.raised,.34))
                    p.fillRect(QRectF(x,self.height()-3,w,3),_tint(ink.action,.55))
                p.fillPath(shade, _tint(ink.raised, .7))
                _round(p,bounds.adjusted(.25,.25,-.25,-.25),6,"transparent",stroke=ink.fine,width=.5)


class ProgressMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(78)
        self.fraction = 0.
        self.complete = False
        self._arc = Motion(self,"progress",lambda _:self.update())

    def set_value(self, value, complete=False):
        self.complete = complete
        self.fraction = max(0., min(1. if complete else .99, value))
        if not complete and self.fraction != self._arc.end:
            self._arc.play(self.fraction,start=0. if not self.fraction else None)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            dog_mark(p, QRectF(6, 6, 66, 66))
            if self.complete:
                _round(p, QRectF(49.5, 47.5, 21, 21), 10.5, ink.action, stroke=ink.sheet, width=2.5)
                glyph(p, "check", QRectF(53, 51, 14, 14), ink.inverse)
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(ink.divider), 2))
                p.drawEllipse(QRectF(1, 1, 76, 76))
                p.setPen(QPen(QColor(ink.action), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawArc(QRectF(1, 1, 76, 76), 90*16, -round(self._arc.current*360*16))
            p.setFont(font(25, True))
            p.setPen(QColor(ink.title))
            p.drawText(QRectF(96, 0, 154, 78), LEFT, f"{int(self.fraction*100+.5)}%")


class DeliveredFile(QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(54)
        self.path = None
        self.start = None
        self.detail = ""

    def set_file(self, path, detail):
        self.path = path
        self.detail = detail
        self.setToolTip(str(path))
        self.setAccessibleName(path.name)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.start = event.position()

    def mouseMoveEvent(self, event):
        if not self.path or self.start is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        if (event.position()-self.start).manhattanLength() < QApplication.startDragDistance():
            return
        self.start = None
        drag = QDrag(self)
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(self.path))])
        drag.setMimeData(data)
        drag.exec(Qt.DropAction.CopyAction)

    def paintEvent(self, event):
        if self.path is None:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _round(p, QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, "transparent", stroke=ink.fine)
            _round(p, QRectF(12, 10, 34, 34), 8, ink.textField)
            icon = "waveform" if self.path.suffix.lower() == ".m4a" else "camera"
            glyph(p, icon, QRectF(21, 19, 16, 16), ink.secondary)
            for title, y, size, tint in ((self.path.name, 10, 13, ink.title), (self.detail, 26, 12, ink.mark)):
                p.setFont(font(size, size==13))
                p.setPen(QColor(tint))
                width = self.width()-68
                value = p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideMiddle, width)
                p.drawText(QRectF(56, y, width, 19), LEFT, value)


class PreviewCanvas(QWidget):
    """Seek on hover. Decoding remains on a private worker, separate from export."""
    clicked = Signal()
    failed = Signal(str)

    def __init__(self, project, region, position, width=394):
        super().__init__()
        self.project = project
        self.start, end = region
        self.duration = max(.00001, end-self.start)
        self.rest = max(0., min(1., (position-self.start)/self.duration))
        self.fraction = self.rest
        self.image = QImage()
        self.worker = None
        self.phase = "options"
        self.audio = False
        self.setMouseTracking(True)
        self.setAccessibleName(tr("成片预览"))
        self.setAccessibleDescription(tr("在预览上左右移动指针可以快速浏览全片"))
        self.setFixedSize(width, round(width*9/16))

    def activate(self):
        if self.worker is None and self.phase != "done":
            self.worker = Preview(self)
            self.worker.frame.connect(self.frame)
            self.worker.failed.connect(self._failed)
            self.seek(self.fraction)

    def deactivate(self):
        if self.worker:
            self.worker.close()
            self.worker.deleteLater()
            self.worker = None

    def _failed(self, message, revision):
        if self.phase == "options":
            self.failed.emit(message)

    def frame(self, image, *_):
        if self.isVisible() and self.phase != "done":
            self.image = image
            self.update()

    def seek(self, fraction):
        self.fraction = max(0., min(1., fraction))
        if self.worker and self.phase == "options":
            instant = self.start + min(self.fraction*self.duration, max(0., self.duration-.00001))
            w, h = self.project["width"], self.project["height"]
            scale = min(960/w, 540/h)
            self.worker.submit(self.project, instant, max(2, round(w*scale)), max(2, round(h*scale)), 1, 0)
        self.update()

    def mouseMoveEvent(self, event):
        if self.phase == "options":
            self.seek(event.position().x()/self.width())

    def leaveEvent(self, event):
        if self.phase == "options":
            self.seek(self.rest)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if self.phase == "done" and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            bounds = QRectF(self.rect())
            _clip(p, bounds, 10)
            p.fillRect(bounds, QColor("#17171a"))
            if not (self.audio and self.phase == "done"):
                _fit(p, self.image, bounds)
            if self.audio:
                p.fillRect(bounds, _tint("black", .30))
                p.save()
                p.translate(bounds.center().x()-197, bounds.center().y()-111)
                _round(p, QRectF(139,95,117,31), 15.5, _tint("black", .62))
                glyph(p, "waveform", QRectF(151,102,17,17), "#FFFFFF")
                p.setFont(font(13,True))
                p.setPen(QColor("white"))
                p.drawText(QRectF(175,95,78,31), LEFT, "AAC · M4A")
                p.restore()
            if self.phase != "done":
                p.setFont(font(12, mono=True))
                value = clock(self.fraction*self.duration)
                box = QRectF(10, 10, p.fontMetrics().horizontalAdvance(value)+12, 19)
                _round(p, box, 5, _tint("black", .35))
                p.setPen(QColor("white"))
                p.drawText(box, CENTER, value)
                _round(p, QRectF(10, self.height()-13, self.width()-20, 3), 1.5, _tint("white", .45))
                _round(p, QRectF(10, self.height()-13, (self.width()-20)*self.fraction, 3), 1.5, "white")
            _round(p, bounds.adjusted(.5, .5, -.5, -.5), 10, "transparent", stroke=_tint(ink.title, .075))


class Transport(QWidget):
    """Playback of the delivered file, independent of the editor playhead."""
    def __init__(self, canvas):
        super().__init__()
        self.canvas = canvas
        self.player = self.output = self.sink = None
        self.setFixedHeight(38)
        layout = row(self, margin=(2,8,2,2), gap=8)
        self.play = tool("play", "播放（Space）", self.toggle, 28, 15, ink.raised)
        self.play.setAccessibleName(tr("播放"))
        self.play.setStyleSheet(f"QToolButton {{background:{ink.title};border-radius:14px}}")
        self.current, self.total = [text("00:00", 12, ink.secondary) for _ in range(2)]
        for label in (self.current, self.total):
            label.setMinimumWidth(47)
            label.setAlignment(LEFT if label == self.current else RIGHT)
        # ExportedFileTransport embeds the same full-width progress control
        # as the source monitor. It seeks the delivered file in seconds.
        from types import SimpleNamespace
        from .source_monitor import SourceProgress
        self.tile = SimpleNamespace(duration=0.)
        self.endpoints = ()
        self.slider = SourceProgress(self)
        layout.addWidget(self.play)
        layout.addWidget(self.current)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.total)
        self.canvas.clicked.connect(self.toggle)

    def open_file(self, path):
        if self.player is None:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
            self.player = QMediaPlayer(self)
            self.output = QAudioOutput(self)
            self.player.setAudioOutput(self.output)
            self.sink = QVideoSink(self)
            self.player.setVideoSink(self.sink)
            self.sink.videoFrameChanged.connect(self._picture)
            self.player.positionChanged.connect(self._time)
            self.player.durationChanged.connect(self._duration)
            self.player.playbackStateChanged.connect(self._state)
            self.player.errorOccurred.connect(self._error)
        self.play.setEnabled(False)
        self.player.setSource(QUrl.fromLocalFile(str(path)))

    def _error(self, error, message):
        self.play.setEnabled(False)
        self.play.setToolTip(message)

    def _duration(self, ms):
        self.tile.duration = max(0.,ms/1000.)
        self.total.setText(clock(ms/1000.))
        self.play.setEnabled(ms > 0)
        self._time(self.player.position() if self.player else 0)

    def _state(self, state):
        active = self.player.isPlaying()
        symbol(self.play, "pause" if active else "play", ink.raised)
        self.play.setToolTip(tr("暂停（Space）" if active else "播放（Space）"))
        self.play.setAccessibleName(tr("暂停" if active else "播放"))

    def _picture(self, frame):
        if frame.isValid() and self.canvas.phase == "done":
            self.canvas.image = frame.toImage()
            self.canvas.update()

    def _time(self, ms):
        self.current.setText(clock(ms/1000.))
        if not self.slider.isSliderDown():
            self.slider.sync(ms/1000.,None)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.slider.sync(self.slider.current,None)

    def seek(self, seconds):
        if self.player and self.tile.duration>0:
            seconds=max(0.,min(seconds,self.tile.duration))
            self.slider.sync(seconds,None)
            self.player.setPosition(round(seconds*1000))

    def _seek(self, value):
        self.seek(self.tile.duration*value/10000)

    def toggle(self):
        if self.player is not None and self.play.isEnabled():
            self.player.pause() if self.player.isPlaying() else self.player.play()

    def stop(self):
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())

