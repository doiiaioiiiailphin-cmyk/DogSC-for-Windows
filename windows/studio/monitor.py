"""Interactive preview, crop controls and audio-following playback clock."""

from __future__ import annotations

from pathlib import Path
import time
from copy import deepcopy
from PySide6.QtCore import QEvent, Qt, QPointF, QRectF, QTimer, QSignalBlocker, QUrl, Signal
from PySide6.QtGui import QPainter, QPainterPath, QColor, QPen, QImage, QFontMetrics
from PySide6.QtWidgets import QAbstractButton, QLabel, QWidget, QSizePolicy
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
from ui_motion import Motion
from .theme import panel, col, row, label, tool, button, SeekSlider, menu, ink, symbol, tr, font
from .document import clamp, finish, clip_at, track, project_for_render, frame_rate, frame_time
from .crop_transport import CropTransport, scrub_time, timestamp
from .jobs import Job, Preview, fingerprint
from . import media
from .storage import dimensions, signature as file_signature
from .timeline import pill
from .timeline_markers import progress_ticks
from .picking import Picking
from .canvas_controls import CanvasControls
from .canvas_quick import CanvasQuick
from .canvas_feedback import Feedback

CENTER = Qt.AlignmentFlag.AlignCenter
CORNERS = ("tl", "tr", "br", "bl")


class ProgrammeProgress(SeekSlider):
    """NativeMonitorProgressView's track spans the full width, including its end points."""
    def __init__(self):
        super().__init__(0,100000,0)
        self._inside=False
        self._markers=()
        self._length=0.
        self._ticks=None

    def marks(self, markers, duration):
        self._markers=markers
        self._length=duration
        self._ticks=None
        self.update()

    def resizeEvent(self,event):
        self._ticks=None
        super().resizeEvent(event)

    def enterEvent(self,event):
        self._inside=True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self,event):
        self._inside=False
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self,event):
        if self.isSliderDown():
            self.setValue(round(self.maximum()*clamp(event.position().x()/max(self.width(),1),0.,1.)))
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.isSliderDown():
            self.mouseMoveEvent(event)
        super().mouseReleaseEvent(event)

    def event(self,event):
        # Mouse capture survives a normal move outside the rail. Only a lost
        # grab, a deactivated window or a hidden rail ends a drag early.
        if event.type() in (QEvent.Type.UngrabMouse,QEvent.Type.WindowDeactivate,QEvent.Type.Hide):
            if self.isSliderDown():
                self.setSliderDown(False)
        return super().event(event)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            track=QRectF(0,(self.height()-3)//2,self.width(),3)
            screening=bool(self.property("screening"))
            base=QColor("white" if ink.dark or screening else "black")
            base.setAlphaF(.12 if self._inside or self.isSliderDown() else .08)
            p.setBrush(base)
            p.drawRoundedRect(track,1.5,1.5)
            if self.value():
                track.setWidth(track.width()*self.value()/self.maximum())
                p.setBrush(QColor("#86C4FF" if screening else ink.focus))
                p.drawRoundedRect(track,1.5,1.5)
            if self._markers:
                # EditorMonitorViewMode.swift:182–198. Rebuild only for a new
                # mapping or width, not for every frame of normal playback.
                if self._ticks is None:
                    self._ticks=QPainterPath()
                    for x in progress_ticks(self._markers,self._length,self.width()):
                        self._ticks.addRoundedRect(QRectF(x,self.height()//2-3,2,6),1,1)
                p.fillPath(self._ticks,QColor("#CFD4DB" if screening else ink.body))


class Canvas(Picking,QWidget):
    keyHintPicked = Signal()
    panelRequested = Signal(str)
    changed = Signal()
    activated = Signal(object)
    resized = Signal()
    fullscreen = Signal()

    def __init__(self, doc):
        super().__init__()
        self.doc = doc
        self.frame = QImage()
        self.message = ""
        self.guides = False
        self.grid_opacity = Motion(self,"fade",lambda _: self.update())
        self.mask = None
        self.drag = None
        self.crop = None
        self.crop_source = None
        self.crop_view = None
        self.skimming = False
        self.playing = False
        self.snap = []
        self.camera_selection = None
        self.framing = None
        self.setMinimumSize(140, 90)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMouseTracking(True)
        self.setAccessibleName(tr("画布"))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.controls = CanvasControls(self)
        self.feedback = Feedback(self)
        self.quick = CanvasQuick(self)
        self._quick_sync = QTimer(self)
        self._quick_sync.setSingleShot(True)
        self._quick_sync.timeout.connect(self._sync_tools)

    def _sync_tools(self):
        if self.isVisible():
            self.quick.sync(self.rect_for_frame())

    def sticker_handle(self,item):
        shape = self.controls.shape(item)
        return shape.handle if shape else None

    def event(self,ev):
        if hasattr(self,"controls"):
            if ev.type()==QEvent.Type.NativeGesture and self.controls.magnify(ev):
                ev.accept()
                return True
            if ev.type() in (QEvent.Type.Hide,QEvent.Type.WindowDeactivate) and self.controls.gesture():
                self.controls.cancel()
        return super().event(ev)

    def select_screen(self):
        clip = clip_at(self.doc.data,self.doc.position)
        self.framing = self.camera_selection = None
        is_insert = clip and (clip.get("inserted_image") or clip.get("html_path"))
        self.doc.choose(clip if is_insert else None)
        self.changed.emit()
        if clip and not is_insert:
            self.controls.screen = clip["id"]
            self.panelRequested.emit("home")
        self.update()

    def rect_for_frame(self):
        w, h = self.width(), self.height()
        d = self.doc.data
        ratio = d["width"] / d["height"]
        if self.crop is not None and self.crop_source is not None:
            ratio = self.crop_source.width() / max(1, self.crop_source.height())
            w, h = max(w - 22, 2), max(h - 22, 2)
        width = min(w, h * ratio)
        height = width / ratio
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)

    def norm(self, pos):
        r = self.rect_for_frame()
        return ((pos.x() - r.x()) / r.width(), (pos.y() - r.y()) / r.height())

    def bounds(self, item):
        r = self.rect_for_frame()
        if self.crop is not None:
            x, y, w, h = self.crop
            return QRectF(r.x() + x * r.width(), r.y() + y * r.height(), w * r.width(), h * r.height())
        typ = item.get("type")
        overlay=self.geometry_for_time().get("overlays",{}).get(item.get("id"))
        if overlay:
            return QRectF(*overlay).translated(r.topLeft())
        if typ == "key" and item.get("activity"):
            return self.area("key")
        x = item.get("x", 0.5)
        y = item.get("y", 0.92 if typ == "subtitle" else 0.5)
        w = item.get("w", 0.32) * r.width()
        h = item.get("h", 0.22) * r.height()
        if typ in ("text", "key", "subtitle") and not item.get("face"):
            size = max(
                3,
                round(item.get("size", 43 if typ == "subtitle" else 52) * min(r.width(), r.height()) / 1080),
            )
            fm = QFontMetrics(font(size, item.get("bold", True)))
            lines = item.get("text", "").splitlines()
            if item.get("second") and item.get("second_visible", True):
                lines.append(item["second"])
            w = min(
                item.get("w", 0.94) * r.width(), max([20] + [fm.horizontalAdvance(s) for s in lines]) + 15
            )
            h = fm.height() * max(1, len(lines)) + 9
            if typ=="subtitle" and item.get("anchor","bottom")=="bottom":
                y-=h/(2*r.height())
        if typ == "zoom":
            w = h = 30
        return QRectF(r.x() + x * r.width() - w / 2, r.y() + y * r.height() - h / 2, w, h)

    def visible_items(self):
        t = self.doc.position
        return [
            e
            for e in self.doc.data["effects"]
            if e["start"] <= t < finish(e)
            and e["type"] not in ("audio","tilt")
            and not e.get("hidden")
        ]

    def active(self):
        if self.playing or self.skimming:
            return None
        for item in self.visible_items()[::-1]:
            if item["id"] in self.doc.selection:
                if item["type"]=="key" and item.get("activity") and not self.controls.shape(item):
                    continue
                return item
        return None

    def paintEvent(self, ev):
        r = self.rect_for_frame()
        # Creating a widget with a graphics effect during its parent's paint
        # re-enters the Qt backing store. Apply visibility changes on the next tick.
        if not self._quick_sync.isActive() and (self.quick.bar or self.doc.selection):
            self._quick_sync.start(0)
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if self.crop_view:
                self.crop_view.paint(p, r)
                return
            path = QPainterPath()
            path.addRoundedRect(r, 8, 8)
            p.fillPath(path, QColor("#111419"))
            p.setClipPath(path)
            image = self.frame
            if image is not None and not image.isNull():
                p.drawImage(r, image)
            if self.property("screening"):
                if self.message:
                    self._notice(p,self.message,r)
                return
            obj = self.active()
            p.setClipping(False)
            if not self.camera_paint(p,r) and not self.controls.paint(p,r) and obj and obj["type"]!="zoom":
                rect = self.bounds(obj)
                self._handles(p, rect, bool(obj.get("face")) or obj["type"] not in ("text", "subtitle", "key"))
            self.controls.paint_rollover(p,r)
            self.feedback.paint(p,r)
            if self.grid_opacity.current>0:
                from .canvas_ink import composition_grid
                composition_grid(p,r,self.grid_opacity.current)
            if self.message:
                self._notice(p, self.message, r)
        finally:
            p.end()

    def _notice(self, p, message, r):
        p.setFont(font(12))
        width = min(r.width() - 8, p.fontMetrics().horizontalAdvance(message) + 28)
        rect = QRectF(r.center().x() - width / 2, r.bottom() - 38, width, 28)
        pill(p, rect, QColor(10, 14, 20, 210), 8)
        p.setPen(QColor("white"))
        p.drawText(
            rect, CENTER, p.fontMetrics().elidedText(message, Qt.TextElideMode.ElideRight, int(width - 10))
        )

    def _handles(self, p, r, resizable):
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(ink.action), 1.4))
        p.drawRoundedRect(r, 5, 5)
        if resizable:
            p.setBrush(QColor(ink.raised))
            for corner in (r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()):
                p.drawEllipse(corner, 4, 4)

    def _corner(self, r, point):
        for name, corner in zip(CORNERS, (r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft())):
            if (point - corner).manhattanLength() < 13:
                return name
        return ""

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        pos = ev.position()
        if not self.skimming and not self.property("screening") and self.crop is None:
            hint = self.controls.keyboard_hint(pos)
            if hint:
                self.setFocus()
                self.keyHintPicked.emit()
                self.framing = self.camera_selection = self.controls.screen = None
                self.doc.choose(hint)
                self.changed.emit()
                self.update()
                return
        if self.playing:
            return
        self.setFocus()
        if self.crop_view:
            self.crop_view.press(pos)
            return
        if self.skimming or self.property("screening") or self.camera_press(pos) or self.controls.press(pos):
            return
        e = self.controls.top_item(pos)
        self.framing=self.camera_selection=None
        self.controls.screen = None
        if e and not self.doc.locked(e):
            self.doc.choose(e)
            if self.controls.press(pos,new_selection=True):
                self.changed.emit()
                return
            if e["type"]=="key" and e.get("activity"):
                self.changed.emit()
                self.update()
                return
            handle = (
                self._corner(self.bounds(e), pos)
                if e.get("face") or e["type"] not in ("text", "subtitle", "key", "zoom")
                else ""
            )
            initial=deepcopy(e)
            if e.get("face") or e.get("preserve_aspect"):
                initial["h"]=self.bounds(e).height()/self.rect_for_frame().height()
            self.drag = (e["id"], self.norm(pos), initial, handle)
            self.doc.begin("画布调整")
        elif not e:
            if self.within_screen(pos):
                self.select_screen()
                return
            self.doc.choose()
            if self.rect_for_frame().contains(pos):
                self.panelRequested.emit("canvas")
                self.update()
                return
        self.changed.emit()
        self.update()

    def mouseMoveEvent(self, ev):
        if self.crop_view:
            self.crop_view.move(ev.position(), bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            return
        if self.controls.move(ev.position(),bool(ev.modifiers() & Qt.KeyboardModifier.AltModifier)):
            return
        if self.drag and self.drag[0]=="camera":
            self.camera_drag(ev.position())
            return
        if not self.drag:
            if self.camera_hover(ev.position()) or self.controls.hover(ev.position()):
                return
            e = self.active()
            if e:
                r = self.bounds(e)
                corner = self._corner(r, ev.position())
                self.setCursor(
                    Qt.CursorShape.SizeFDiagCursor
                    if corner in ("tl", "br")
                    else Qt.CursorShape.SizeBDiagCursor
                    if corner
                    else Qt.CursorShape.SizeAllCursor
                    if r.contains(ev.position())
                    else Qt.CursorShape.ArrowCursor
                )
            else:
                self.unsetCursor()
            return
        ident, (px, py), initial, handle = self.drag
        x, y = self.norm(ev.position())
        dx, dy = x - px, y - py
        e = self.doc.lookup(ident)
        if not e:
            return
        self.snap.clear()
        a = initial.get("x", 0.5)
        b = initial.get("y", 0.92 if e["type"] == "subtitle" else 0.5)
        if initial.get("space")=="source" and e["type"] in ("spotlight","blur"):
            from PySide6.QtGui import QTransform
            transform=self.geometry_for_time().get("source_transform")
            if not transform:return
            inverse,ok=QTransform(*transform).inverted()
            if not ok:return
            rect=self.rect_for_frame()
            def unproject(s,t):
                return inverse.map(QPointF(rect.width()*s,rect.height()*t))
            delta=unproject(x,y)-unproject(px,py)
            dx,dy=delta.x(),delta.y()
            w,h=initial["w"],initial["h"]
            if handle:
                right=clamp(a+w/2+dx,a-w/2+.01,1.) if "r" in handle else a+w/2
                left=clamp(a-w/2+dx,0.,a+w/2-.01) if "l" in handle else a-w/2
                top=clamp(b-h/2+dy,0.,b+h/2-.01) if "t" in handle else b-h/2
                bottom=clamp(b+h/2+dy,b-h/2+.01,1.) if "b" in handle else b+h/2
                a,b,w,h=(left+right)/2,(top+bottom)/2,right-left,bottom-top
            else:
                a,b=clamp(a+dx,w/2,1-w/2),clamp(b+dy,h/2,1-h/2)
            with self.doc.edit("画布调整"):
                e.update(x=a,y=b,w=w,h=h)
            self.update()
            return
        with self.doc.edit("画布调整"):
            if handle:
                w = initial.get("w", 0.32)
                h = initial.get("h", 0.22)
                new_w = clamp(w + (dx if "r" in handle else -dx), 0.03, 2.0)
                new_h = clamp(h + (dy if "b" in handle else -dy), 0.03, 2.0)
                if initial.get("face") or initial.get("preserve_aspect") or ev.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    new_h = new_w * h / w
                e.update(
                    w=new_w,
                    h=new_h,
                    x=a + (new_w - w) * (0.5 if "r" in handle else -0.5),
                    y=b + (new_h - h) * (0.5 if "b" in handle else -0.5),
                )
            else:
                x, y = clamp(a + dx, 0.0, 1.0), clamp(b + dy, 0.0, 1.0)
                if not ev.modifiers() & Qt.KeyboardModifier.AltModifier:
                    size = self.bounds(e)
                    r = self.rect_for_frame()
                    for axis, v, extent, length in [
                        ("x", x, size.width() / r.width(), r.width()),
                        ("y", y, size.height() / r.height(), r.height()),
                    ]:
                        bottom=axis=="y" and e["type"]=="subtitle" and e.get("anchor","bottom")=="bottom"
                        offset=extent/2 if bottom else 0
                        for center, line in ((0.5+offset, 0.5), (extent / 2+offset, 0.0), (1 - extent / 2+offset, 1.0)):
                            if abs(v - center) * length < 5:
                                self.snap.append((axis, line))
                                if axis == "x":
                                    x = center
                                else:
                                    y = center
                                break
                e.update(x=x, y=y)
        self.update()

    def mouseReleaseEvent(self, ev):
        if self.crop_view:
            self.crop_view.release(ev.position(), bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            return
        if self.controls.release(ev.position(),bool(ev.modifiers() & Qt.KeyboardModifier.AltModifier)):
            return
        if self.drag and self.drag[0]=="camera":
            self.camera_release(ev.position())
            return
        elif self.drag:
            self.doc.commit()
            self.changed.emit()
        self.drag = None
        self.snap.clear()
        self.update()

    def mouseDoubleClickEvent(self, ev):
        if self.crop_view:
            self.crop_view.press(ev.position())
        elif self.camera_press(ev.position(),True):
            return
        elif self.controls.double(ev.position()):
            return
        elif self.active():
            self.activated.emit(self.active())
        else:
            self.fullscreen.emit()

    def resizeEvent(self, ev):
        self.resized.emit()

    def leaveEvent(self,ev):
        if not self.drag:
            self.camera_hover(None)
            self.controls.hover(None)
        super().leaveEvent(ev)


class _PlaybackTime(QLabel):
    def paintEvent(self,event):
        from .measured_text import draw_line
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            draw_line(painter,QRectF(self.rect()),self.text(),14,500,
                      mono=True,minimum_scale=.66)


class _CompactQuality(QAbstractButton):
    """EditorPreviewQualityToggle's constrained-width action menu."""
    def __init__(self,monitor):
        from .button_surfaces import install
        super().__init__(monitor)
        self.monitor=monitor
        self.setToolTip(tr("预览质量"))
        self.setAccessibleName(self.toolTip())
        self.setProperty("glyphName","chevronDown")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self.open_menu)
        self.sync()
        install(self,"toolbarWide",radius=9)

    def sync(self):
        self.setText(tr("原画" if self.monitor.high else "流畅"))
        self.setAccessibleDescription(self.text())
        width=22 if ink.language=="zh" else QFontMetrics(font(11,True)).horizontalAdvance(self.text())
        self.setFixedSize(width+27,27)

    def open_menu(self):
        from .editor_tools import action_menu
        m=self.monitor
        return action_menu(self,"预览质量",[
            (b.text(),b.click,"",b.isChecked(),b.toolTip()) for b in (m.smooth_btn,m.orig_btn)
        ])

    def paintEvent(self,event):
        from .measured_text import draw_line
        from .measurements import data
        from .theme import glyph
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor.fromRgbF(*data()["colors"]["dark" if ink.dark else "light"]["controlWell"]))
            p.drawRoundedRect(QRectF(self.rect()),8,8)
            p.setPen(QColor(ink.body))
            draw_line(p,QRectF(7,0,self.width()-27,27),self.text(),11,600,
                      Qt.AlignmentFlag.AlignHCenter,minimum_scale=.90)
            glyph(p,"chevronDown",QRectF(self.width()-17,8.5,10,10),ink.body)


class Monitor(QWidget):
    qualityChanged = Signal(bool)
    selected = Signal()
    position = Signal(float)
    error = Signal(str)
    add = Signal()
    playState = Signal(bool)
    cropActive = Signal(bool)
    toggleFull = Signal()
    toggleWide = Signal()
    toggleFocused = Signal()
    canvasOptions = Signal()
    doubleClicked = Signal(object)

    def __init__(self, doc, cache_dir, *, defer_preview=False):
        super().__init__()
        self.defer_preview = defer_preview
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.doc = doc
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True, parents=True)
        self.preview = Preview(self)
        self.preview.frame.connect(self._show_frame)
        self.preview.failed.connect(self._render_error)
        self.epoch = 0
        self.render_rev = -1
        self._live_gesture = None
        self._live_epoch = self._live_first = self._painted_revision = -1
        self.snapshot = None
        self.cache = {}
        self.audio_job = None
        self.audio_key = None
        self.mix_generation = 0
        self.starting_epoch = None
        self.audio_stream = None
        self.use_stream = False
        self.stream_failed = False
        self.closed = False
        self.playing = False
        self.scrubbing = False
        self.loop = False
        self.rate = 1.0
        self.high = True
        self.skimming = False
        self.last_sent = None
        self.cropping = None
        self.crop_session = None
        self.crop_transport = CropTransport(self)
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.player.setAudioOutput(self.output)
        self.output.setVolume(1.0)
        self.player.mediaStatusChanged.connect(self._status)
        self.clock = QTimer(self)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._tick)
        self.resize_delay = QTimer(self)
        self.resize_delay.setSingleShot(True)
        self.resize_delay.timeout.connect(self.request)
        self.mix_delay = QTimer(self)
        self.mix_delay.setSingleShot(True)
        self.mix_delay.timeout.connect(self._mix_audio)
        self._build()
        self.refresh()

    def _build(self):
        self.canvas = Canvas(self.doc)
        self.canvas.setParent(self)
        self.canvas.keyHintPicked.connect(self.pause)
        self.canvas.resized.connect(lambda: self.resize_delay.start(110))
        self.canvas.changed.connect(self.selected)
        self.canvas.activated.connect(self.doubleClicked)
        self.canvas.fullscreen.connect(self.toggleFull)
        self.slider = ProgrammeProgress()
        self.slider.setParent(self)
        self.slider.setObjectName("scrubber")
        self.slider.setFixedHeight(14)
        self.slider.setAccessibleName(tr("播放进度"))
        self.slider.sliderPressed.connect(self.begin_scrubbing)
        self.slider.sliderReleased.connect(self.end_scrubbing)
        self.slider.valueChanged.connect(self.scrub)
        self.slider.setToolTip(tr("拖动定位"))
        self.time_label = _PlaybackTime()
        self.duration_label = _PlaybackTime()
        self.time_label.setStyleSheet(f"font-size:14px;color:{ink.title}")
        self.duration_label.setStyleSheet(f"font-size:14px;color:{ink.secondary}")
        self.prev_button = tool("previousFrame", "上一帧", lambda: self.step(-1), 30, 15)
        self.play_button = tool("play", "播放", self.toggle, 36, 18, ink.sheet)
        self.play_button.setObjectName("playButton")
        self.play_button.setStyleSheet(f"background:{ink.title};border-radius:18px;")
        self.next_button = tool("nextFrame", "下一帧", lambda: self.step(1), 30, 15)
        self.playState.connect(self.refresh_transport_help)
        self.refresh_transport_help()
        self.mute = tool("speaker", "预览静音", self.toggle_mute, 26, 16)
        from .parameters import ParameterSlider
        self._last_audible = 100.0
        self.volume = ParameterSlider(0, 100, 100, 100, None)
        self.volume.continuous = True
        self.volume.setAccessibleName(tr("预览音量"))
        self.volume.setToolTip(tr("预览音量，不影响导出"))
        self.volume.parameterChanged.connect(self._listening_level)
        from .canvas_ratio import caption
        self.aspect = button(caption(self.doc.data), self.canvasOptions.emit, "aspect", size=16)
        self.aspect.setAccessibleName(tr("画布比例"))
        self.aspect.setProperty("accessibilityIdentifier", "editor.canvas.aspect-ratio")
        self.aspect.setStyleSheet(f"color:{ink.action};padding:0;font-size:13px;font-weight:600;")
        self.crop_btn = tool("crop", "裁切", self.start_crop, 30, 17)
        self.crop_btn.setProperty("accessibilityIdentifier", "editor.crop.begin")
        self.crop_btn.setToolTip(tr("拖动边角裁剪录制画面，按 Esc 取消"))
        self.plus = tool("plus", "添加到画面", self.add.emit, 30, 16)
        self.grid_btn = tool("grid", "构图参考线", self.guide, 29, 16, check=True)
        self.grid_btn.setToolTip(tr("构图参考线，仅预览"))
        self.grid_btn.setProperty("accessibilityIdentifier","editor.monitor.grid")
        self.rate_btn = button("1×", self.select_rate)
        self.rate_btn.setAccessibleName(tr("预览倍速，不影响成片"))
        self.rate_btn.setToolTip(tr("预览倍速，不影响成片"))
        self.rate_btn.setAccessibleIdentifier("editor.monitor.speed")
        self.rate_btn.setStyleSheet("padding:0;font-size:13px;font-weight:600;")
        self.loop_btn = tool("repeatPlayback", "循环播放", self.toggle_loop, 29, 16, check=True)
        self.quality = panel("group")
        pair = row(self.quality, 2, 0)
        self.smooth_btn = button("流畅", lambda: self.set_quality(False), role="segment")
        self.orig_btn = button("原画", lambda: self.set_quality(True), role="segment")
        self.smooth_btn.setToolTip(tr("降低预览分辨率，播放更流畅"))
        self.orig_btn.setToolTip(tr("按素材原分辨率预览"))
        for b in (self.smooth_btn, self.orig_btn):
            b.setCheckable(True)
            b.setFixedSize(40,24)
            pair.addWidget(b)
        self.orig_btn.setChecked(True)
        from .segmented import SelectionThumb
        self.quality_thumb = SelectionThumb(self.quality,(self.smooth_btn,self.orig_btn))
        self.quality.setAccessibleName(tr("预览质量"))
        self.compact_quality = _CompactQuality(self)
        self.wide_btn = tool("wideMonitor", "收起两侧面板", self.toggleWide.emit, 28, 16)
        self.focus_btn = tool("expand", "专注预览", self.toggleFocused.emit, 28, 16)
        self.restore_btn = tool("contract", "返回剪辑（Esc）", self.toggleFocused.emit, 28, 16)
        self.rules = [QWidget(self) for _ in range(4)]
        for r in self.rules:
            r.setStyleSheet(f"background:{ink.divider};")
        # DogSC App, EditorProgrammeBarLayout.Slot. Each native button stays
        # mounted when the monitor crosses the 940 pt stacking breakpoint.
        self.slots = {
            "clock": [(self.time_label,0,70,20),(self.duration_label,74,87,17)],
            "playback": [(self.prev_button,0,30,30),(self.play_button,36,36,36),
                         (self.next_button,78,30,30)],
            "level": [(self.mute,0,26,28),(self.volume,28,72,28)],
            "framing": [(self.aspect,0,66,30),(self.crop_btn,70,30,30),
                        (self.plus,102,30,30),(self.grid_btn,135,29,29)],
            "review": [(self.rate_btn,0,39,29),(self.loop_btn,40,29,29),
                       (self.quality,86,84,28),(self.wide_btn,189,28,28),
                       (self.focus_btn,219,28,28)],
            "restore": [(self.restore_btn,0,28,28)]}
        for group in self.slots.values():
            for child,_,width,height in group:
                child.setParent(self)
                child.setFixedSize(width,height)
        self._compression = 0.
        self._expanded = False
        self._focused = False
        self._layout_stage()

    def set_compression(self, value):
        self._compression = value
        self._layout_stage()

    def set_expanded(self, value):
        self._expanded = value
        symbol(self.wide_btn, "narrowMonitor" if value else "wideMonitor",ink.focus if value else "")
        self.wide_btn.setStyleSheet(f"background:{ink.accent};border-radius:8px;" if value else "")
        text = tr("恢复两侧面板" if value else "收起两侧面板")
        self.wide_btn.setAccessibleName(text)
        self.wide_btn.setToolTip(text)

    def set_focused(self, value):
        from .editor_focus import colors
        self._focused = value
        colors(self,value)
        self._layout_stage()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_compression"):
            self._layout_stage()

    def _layout_stage(self):
        # EditorProgrammeBarLayout and the constrained footer use the
        # available monitor width, independent of the overall window size.
        focused = self._focused
        inset = 12 if focused else round(22 - 10*self._compression)
        width = max(1,self.width()-2*inset)
        pad = 4 if focused else 10
        stacked = not focused and width < 940
        controls = 42 + (43 if stacked else 0)
        canvas_height = max(40,self.height()-pad*2-20-controls)
        self.canvas.setGeometry(inset,pad,width,canvas_height)
        y = pad + canvas_height + 3
        self.slider.setGeometry(inset+2,y,max(1,width-4),14)
        row_y = y+17+21
        tools_y = row_y+44 if stacked else row_y
        # EditorProgrammeBarLayout.Widths.centres, measured intrinsic widths.
        compact_quality = width < 480
        divider = width >= 452
        clock_limit = (510 if self.crop_session.draft.choice else 455) if self.crop_session else 438
        clock_width = 70 if width < clock_limit else 161
        level = (26 if width < 390 else 100) + (34 if focused else 0)
        quality_width = self.compact_quality.width() if compact_quality else 84
        review = 86 + quality_width + (77 if divider else 61)
        x1 = 0 if stacked else 161+25
        x2 = width if stacked else width-level-25
        left = clock_width if stacked or focused else x1+164
        right = width-level if stacked or focused else x2-review
        middle = min(max(left+12+54,width/2),right-12-54)
        places = {"clock":(0,row_y),"playback":(middle-54,row_y),"level":(width-level,row_y),
                  "framing":(x1,tools_y),"review":(max(x1+168,x2-review),tools_y),"restore":(width-28,row_y)}
        review_x=places["review"][0]
        self.compact_quality.setVisible(compact_quality and not focused and not self.crop_session)
        self.compact_quality.move(inset+review_x+86,tools_y-13)
        for key,group in self.slots.items():
            x,cy = places[key]
            show = focused if key=="restore" else not (focused and key in ("framing","review"))
            if self.crop_session:
                show = key == "clock"
            for child,offset,dx,dy in group:
                visible=show
                if child is self.duration_label:visible=show and width>=clock_limit
                if child is self.volume:visible=show and width>=390
                if child is self.quality:visible=show and not compact_quality
                if child in (self.wide_btn,self.focus_btn):offset+=review-247
                child.setVisible(visible)
                child.move(inset+int(x+offset+.5),cy-dy//2)
        for index,(line,x) in enumerate(zip(self.rules,(x1-13,x2+12,review_x+77,review_x+review-67))):
            visible=index == 0 and not stacked if self.crop_session else not focused and (index>=2 or not stacked)
            line.setVisible(visible and (index!=3 or divider))
            line.setGeometry(inset+x,tools_y-7,1,15)
        if self.crop_session:
            self.crop_session.bar.layout(inset, width, row_y, tools_y, stacked)

    def guide(self):
        self.canvas.guides = not self.canvas.guides
        self.grid_btn.setChecked(self.canvas.guides)
        symbol(self.grid_btn, "grid", ink.focus if self.canvas.guides else "")
        self.canvas.grid_opacity.play(float(self.canvas.guides))

    def toggle_mute(self):
        self.volume.setValue(0.0 if self.output.volume() > 0 else self._last_audible)

    def _listening_level(self, level):
        if level > 0:
            self._last_audible = level
        self.output.setVolume(level / 100.0)
        glyph = "speaker" if level > 0 else "speakerOff"
        if self.mute.property("glyph") != glyph:
            symbol(self.mute, glyph, self.mute.property("tint"))
            tip = "预览静音" if level > 0 else "恢复预览声音"
            self.mute.setProperty("tip", tip)
            self.mute.setToolTip(tr(tip))
            self.mute.setAccessibleName(tr(tip))

    def refresh_transport_help(self,*_):
        from .keymap import labels, ACTIONS
        keys=labels(getattr(self.window(),"_shortcuts",{}))
        def help_text(widget,template,*actions):
            value=tr(template)
            for action in actions:
                key=keys.get(action,ACTIONS[action][1])
                if key=="Space" and ink.language=="zh":
                    key="空格"
                value=value.replace("%@",key,1)
            widget.setToolTip(value)
        help_text(self.prev_button,"上一帧（%@） · 后退 5 帧（%@）","prev","prev_five")
        help_text(self.next_button,"下一帧（%@） · 前进 5 帧（%@）","next","next_five")
        help_text(self.play_button,"暂停（%@）" if self.playing else "播放（%@）","play")
        self.play_button.setAccessibleName(tr("暂停" if self.playing else "播放"))

    def toggle_loop(self):
        self.loop = self.loop_btn.isChecked()

    def set_quality(self, high):
        self.high = high
        self.smooth_btn.setChecked(not high)
        self.orig_btn.setChecked(high)
        self.compact_quality.sync()
        if not self.compact_quality.isHidden():
            self._layout_stage()
        self.qualityChanged.emit(high)
        self.request()

    def select_rate(self):
        from .editor_tools import review_speed
        return review_speed(self)

    def set_rate(self, rate):
        self.rate = rate
        self.rate_btn.setText(f"{rate:g}×")
        self.player.setPlaybackRate(rate)
        self.origin = time.monotonic()
        self.base = self.doc.position
        if self.playing and self.starting_epoch is None and self.use_stream:
            self._start_stream()

    def _stop_stream(self):
        if self.audio_stream is not None:
            self.audio_stream.close()
            self.audio_stream = None

    def _start_stream(self):
        self._stop_stream()
        if self.doc.position >= self.doc.duration - 0.0001:
            return
        from .listen import Stream

        try:
            self.audio_stream = Stream(self, self.snapshot, self.doc.position, self.rate, self.output)
        except Exception:
            self._fallback_audio()

    def _fallback_audio(self):
        self._stop_stream()
        self.stream_failed = True
        self.audio_key = None
        self._mix_audio()

    def _mix_audio(self):
        if self.closed:
            return
        d = self.snapshot

        def sound_style(style):
            return {
                k: v
                for k, v in style.items()
                if k.endswith(("_volume", "_muted", "_sound", "_sounds")) or k in ("volume", "match_loudness")
            }

        audio = sound_style(d["style"])
        tracks = [
            {
                k: c.get(k)
                for k in (
                    "path",
                    "in",
                    "speed",
                    "duration",
                    "start",
                    "volume",
                    "muted",
                    "inserted_id",
                    "hidden",
                    "enabled",
                    "fade_in_audio",
                    "fade_out_audio",
                    "camera",
                    "pointer",
                    "system_audio",
                    "microphone",
                    "offsets",
                    "sync",
                    "audio_parts",
                    "soundtrack",
                )
            }
            | {"style": sound_style(c["style"])}
            for c in d["clips"]
        ]
        interactions = any(
            v
            for style in [audio] + [c["style"] for c in tracks]
            for k, v in style.items()
            if k.endswith("_sounds")
        )
        extra = [e for e in d["effects"] if (e["type"] in ("video", "audio", "motion") and e.get("path"))
                 or e.get("soundtrack") or e.get("audio_parts")]
        if interactions:
            extra.extend(e for e in d["effects"] if e["type"] in ("zoom", "tilt", "key"))
        if any(e.get("duck") for e in extra):
            extra.extend(
                dict(start=e["start"], duration=e["duration"], enabled=e.get("enabled", True), hidden=e.get("hidden"))
                for e in d["effects"]
                if e["type"] == "subtitle"
            )
        stats = {}
        nested=[p for item in tracks+extra for p in [*(item.get("audio_parts") or ()),item.get("soundtrack")] if p]
        for item in tracks + extra + nested:
            if not isinstance(item,dict):
                continue
            for key in ("path", "system_audio", "microphone", "camera", "pointer"):
                # In overlay video, camera is a layout flag. Only the
                # recording source's camera field can identify a media file.
                path=item.get(key)
                if isinstance(path,(str,Path)) and path and path not in stats:
                    try:
                        stats[str(path)] = file_signature(path)
                    except OSError:
                        pass
        # A pre-0.4.5 WAV lacks per-source loudness calibration even for an identical project.
        signature = fingerprint([audio, tracks, extra, stats, d.get("keys_managed"), "mix-0.4.5"])
        if signature == self.audio_key:
            return
        self.mix_generation += 1
        generation = self.mix_generation
        self.audio_key = signature
        self._stop_stream()
        self.use_stream = False
        if self.audio_job:
            self.audio_job.cancel()
            self.audio_job = None
        self.player.stop()
        self.player.setSource(QUrl())
        if (
            not interactions
            and not extra and not nested
            and not any(
                c.get("has_audio", True) or c.get("microphone") or c.get("system_audio") or c.get("camera")
                for c in d["clips"]
            )
        ):
            return
        from .listen import STREAM_AFTER

        # Loudness matching needs an analysis pass over the entire programme.
        if not self.stream_failed and d["duration"] > STREAM_AFTER and not audio.get("match_loudness"):
            self.use_stream = True
            if self.playing and self.starting_epoch is None:
                self._start_stream()
            return
        path = self.cache_dir / f"{signature}.wav"

        def ready(file):
            if not self.closed and generation == self.mix_generation and signature == self.audio_key:
                self.audio_job = None
                self.player.setSource(QUrl.fromLocalFile(str(file)))

        if path.is_file() and path.stat().st_size > 44:
            ready(path)
            return

        def mix(progress, cancel):
            from engine import build_audio

            build_audio(d, path, cancel=cancel)
            return path

        def failed(exc):
            if self.closed or generation != self.mix_generation or signature != self.audio_key:
                return
            if path.exists():
                ready(path)
                return
            self.audio_key = None
            self.audio_job = None
            self.error.emit("试听混音失败 " + str(exc))

        self.audio_job = Job(mix, ready, failed)

    def _status(self, status):
        if (status == QMediaPlayer.MediaStatus.LoadedMedia and self.playing and not self.closed
                and not self.scrubbing and self.starting_epoch is None and not self.audio_job
                and not self.player.source().isEmpty() and self.player.mediaStatus()==status):
            self.origin = time.monotonic()
            self.base = self.doc.position
            self.player.setPosition(round(self.doc.position * 1000))
            self.player.play()

    def refresh(self):
        if self.closed:
            return
        self.snapshot = project_for_render(self.doc.data)
        if self.cache:
            self.snapshot["_cache"] = dict(self.cache)
        self.render_rev = self.doc.revision
        self.slider.marks(self.doc.data.get("markers",()) if self.canvas.crop is None else (),self.doc.duration)
        from .canvas_ratio import caption
        self.aspect.setText(caption(self.doc.data))
        self.aspect.setAccessibleDescription(self.aspect.text())
        # One render stream per live drag. A heavy frame can finish after
        # several moves. Rejecting every such frame freezes the underlying
        # image until release. A seek, selection change or commit still
        # invalidates the whole stream, including any pending intermediate.
        gesture = self.doc._gesture if not (self.playing or self.canvas.skimming or self.canvas.crop is not None) else None
        if gesture is None or gesture is not self._live_gesture or self._live_epoch != self.epoch:
            self.epoch += 1
            self._live_gesture = gesture
            self._live_epoch = self.epoch
            self._live_first = self.render_rev
        if self.starting_epoch is not None:
            self.starting_epoch = self.epoch
        self.request()
        self.update_time()
        self.mix_delay.start(225)

    def _paused_selection(self):
        if len(self.doc.selection) == 1:
            item = self.doc.lookup(next(iter(self.doc.selection)))
            if item and item.get("type") in ("blur", "spotlight"):
                return item["id"]
        return ""

    def selection_changed(self):
        # A newly selected transitioning mask can be on its first frame
        # without any change in document revision or playhead time.
        if (self.closed or self.playing or self.canvas.skimming or self.snapshot is None or
                self._paused_selection() == getattr(self, "_last_pause", "")):
            return
        self.epoch += 1
        self.request()

    def request(self, t=None):
        if self.closed or getattr(self, "defer_preview", False) or self.canvas.crop is not None:
            return
        t = self.canvas.controls.interaction_time() if t is None else t
        rect = self.canvas.rect_for_frame()
        dpr = self.devicePixelRatioF()
        side = min(1920, max(280, round(max(rect.width(), rect.height()) * dpr * 1.15))) if self.high else 960
        w, h = dimensions(self.snapshot["width"], self.snapshot["height"], long_side=side)
        t = min(t, max(0, self.doc.duration - 0.5 / frame_rate(self.doc.data, t)))
        snapshot = self.snapshot
        comparing=getattr(self,"compare_effects",False)
        if comparing:
            from .lens_edits import without_appearance
            snapshot=without_appearance(snapshot)
        if not self.playing:
            self._last_pause = self._paused_selection()
            snapshot = snapshot | {"_paused_selection": self._last_pause, "_scrubbing": self.scrubbing}
        self.preview.submit(
            snapshot,
            t,
            w,
            h,
            self.render_rev,
            self.epoch,
            self.cache if self.playing and not comparing else None,
        )

    def _show_frame(self, image, t, seq, epoch):
        if self.closed or epoch != self.epoch:
            return
        if seq != self.render_rev:
            if (self._live_gesture is None or self._live_gesture is not self.doc._gesture
                    or epoch != self._live_epoch or not self._live_first <= seq < self.render_rev
                    or seq <= self._painted_revision):
                return
        self._painted_revision = seq
        self.canvas.message = ""
        self.canvas.frame = image
        self.canvas.update()
        if self.playing and self.starting_epoch == epoch:
            self._start_clock()

    def _render_error(self, message, seq, epoch):
        if self.closed or seq != self.render_rev or epoch != self.epoch:
            return
        if self.starting_epoch == epoch:
            self.starting_epoch = None
            self.playing = self.canvas.playing = False
            self.playState.emit(False)
            symbol(self.play_button, "play", self.play_button.property("tint"))
        self.canvas.message = message
        self.canvas.update()

    def update_time(self):
        t = self.doc.position
        clip = self.doc.lookup(self.cropping) if self.cropping else None
        total = clip["duration"] if clip else self.doc.duration
        local = t - clip["start"] if clip else t
        self.time_label.setText(timestamp(local))
        self.duration_label.setText("/ " + timestamp(total))
        with QSignalBlocker(self.slider):
            self.slider.setValue(round(100000 * local / max(total, 0.00001)))
        self.position.emit(t)

    def begin_scrubbing(self):
        # EditorPlaybackScrubbing.swift. Preview serializes the current decode
        # and the latest target. A new epoch on each move starves the viewer.
        if self.closed or self.scrubbing:
            return
        self.scrubbing = True
        self.canvas.skimming = False
        self.pause()
        self.epoch += 1

    def end_scrubbing(self):
        if not self.scrubbing:
            return
        self.scrubbing = False
        timeline = getattr(self.window(), "timeline", None)
        if timeline is not None:
            timeline.update()
        if self.closed:
            return
        self.canvas.skimming = False
        # Release supersedes every intermediate decode, including late errors.
        # Only the final exact seek may update the paused viewer from now on.
        self.epoch += 1
        if self.canvas.crop is None:
            self.request(self.doc.position)
        elif clip := self.doc.lookup(self.cropping):
            self.crop_transport.decode(clip)

    def scrub(self, value):
        if self.closed:
            return
        if self.canvas.crop is None:
            self.seek(value*self.doc.duration/100000)
            return
        clip = self.doc.lookup(self.cropping)
        if not clip:
            self.end_crop(False)
            return
        self.doc.position = scrub_time(value*clip["duration"]/100000,clip["start"],clip["duration"])
        self.update_time()
        self.crop_transport.decode(clip)

    def seek(self, t):
        if self.closed or self.canvas.crop is not None:
            return
        if self.playing and (self.starting_epoch is not None or self.audio_job is not None
                             or self.player.mediaStatus()==QMediaPlayer.MediaStatus.LoadingMedia):
            self.pause()
        if self.canvas.framing:
            self.canvas.framing=self.canvas.camera_selection=None
        self.doc.position = clamp(t, 0.0, self.doc.duration)
        self.canvas.skimming = False
        if not self.scrubbing:
            self.epoch += 1
        self.origin = time.monotonic()
        self.base = self.doc.position
        self.last_sent = None
        if self.playing:
            if self.use_stream:
                self._start_stream()
            else:
                self.player.setPosition(round(self.base * 1000))
        self.update_time()
        self.request()

    def skim(self, t):
        if self.closed or self.playing or self.canvas.crop is not None:
            return
        if t < 0 and not self.canvas.skimming:
            return
        if self.canvas.skimming != (t >= 0):
            self.epoch += 1
        self.canvas.skimming = t >= 0
        self.request(None if t < 0 else t)

    def toggle(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def play(self):
        if self.closed or self.scrubbing or self.canvas.crop is not None or self.playing:
            return
        if self.doc.position >= self.doc.duration - 0.001:
            self.seek(0.0)
        if self.mix_delay.isActive():
            self.mix_delay.stop()
            self._mix_audio()
        self.playing = self.canvas.playing = True
        self.canvas.skimming = False
        self.epoch += 1
        self.starting_epoch = self.epoch
        symbol(self.play_button, "pause", self.play_button.property("tint"))
        self.playState.emit(True)
        # The display may still hold the last frame of the previous loop.
        # Start both clocks only after the matching composite arrives.
        self.request(self.doc.position)

    def _start_clock(self):
        self.starting_epoch = None
        self.origin = time.monotonic()
        self.base = self.doc.position
        self.last_sent = None
        self.clock.start(8)
        if self.use_stream:
            self._start_stream()
        elif not self.player.source().isEmpty() and self.player.mediaStatus()!=QMediaPlayer.MediaStatus.LoadingMedia:
            self.player.setPosition(round(self.base * 1000))
            self.player.play()
        self._tick()

    def _tick(self):
        if self.closed or not self.playing or self.scrubbing or self.starting_epoch is not None:
            return
        if self.audio_stream is not None:
            try:
                t = self.audio_stream.advance()
            except Exception:
                self._fallback_audio()
                return
        elif not self.output.isMuted() and self.output.volume() > 0 and (
            self.audio_job is not None or self.player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia
        ):
            self.base = self.doc.position
            self.origin = time.monotonic()
            return
        else:
            t = self.base + (time.monotonic() - self.origin) * self.rate
        if t >= self.doc.duration:
            if self.loop:
                self.clock.stop()
                self._stop_stream()
                self.player.pause()
                self.epoch += 1
                self.starting_epoch = self.epoch
                self.doc.position = 0.
                self.update_time()
                self.request(0.)
            else:
                self.pause()
                self.seek(self.doc.duration)
            return
        frame = int(t * min(self.doc.data["fps"], 60))
        if frame == self.last_sent:
            return
        self.last_sent = frame
        self.doc.position = t
        self.update_time()
        self.request(t)
        if (
            self.player.isPlaying()
            and abs(self.player.position() / 1000 - t) > 0.18
            and time.monotonic() - self.origin > 0.5
        ):
            self.player.setPosition(round(t * 1000))

    def pause(self):
        if not self.playing:
            return
        self.starting_epoch = None
        self.clock.stop()
        self._stop_stream()
        self.player.pause()
        self.playing = self.canvas.playing = False
        self.playState.emit(False)
        self.epoch += 1
        symbol(self.play_button, "play", self.play_button.property("tint"))
        if not self.scrubbing:
            self.request()

    def step(self, direction):
        self.pause()
        doc, t = self.doc.data, self.doc.position
        self.seek(frame_time(doc, t + direction / frame_rate(doc, t), t))

    def start_crop(self, source_id=None):
        if self.canvas.crop is not None:
            return
        self.pause()
        from .crop_scope import target_for_source
        current = clip_at(self.doc.data, self.doc.position)
        c = target_for_source(self.doc.data, current, source_id, self.doc.position)
        if not c or not c["path"] or self.doc.locked(c):
            return
        if media.kind(c["path"])!="video" or c.get("motion") or c.get("motion_path"):
            self.error.emit(tr("请将播放头移到录屏或视频片段上再裁切。"))
            return
        self.skim(-1)
        if c is not current:
            self.seek(c["start"] + min(.05, c["duration"] / 2))
        self.crop_transport.decode(c,entering=True)

    def enter_crop(self,clip,image):
        from .crop_controls import CropSession
        self.cropping=clip["id"]
        self.canvas.crop_source=image
        self.canvas.crop=clip["crop"][:]
        self.crop_session = CropSession(self, clip)
        self.canvas.crop_view = self.crop_session.view
        self.crop_session.refresh()
        self.canvas.setFocus()
        self.canvas.update()
        self.slider.marks((),clip["duration"])
        self.slider.setToolTip(tr("在当前片段内定位"))
        self.update_time()
        self.cropActive.emit(True)

    def end_crop(self, apply):
        self.crop_transport.cancel()
        if self.canvas.crop is None:
            return
        crop = self.canvas.crop
        session = self.crop_session
        session.close()
        self.canvas.crop_view = self.crop_session = None
        self.canvas.crop = None
        self.canvas.crop_source = None
        self.cropping=None
        self._layout_stage()
        self.slider.setToolTip(tr("拖动定位"))
        self.slider.marks(self.doc.data.get("markers",()),self.doc.duration)
        if apply:
            session.draft.apply(self.doc, crop)
        if session.panel and not self.closed:
            self.doc.choose()
            self.canvas.camera_selection = self.canvas.framing = None
            # EditorViewCropAndPreset selects the screen on both exit paths,
            # independently of the inspector staying open on Layout.
            current = clip_at(self.doc.data, self.doc.position)
            self.canvas.controls.screen = current["id"] if current else None
            session.editor.inspector.show_page("layout")
            session.editor.sync()
        self.update_time()
        self.request()
        self.canvas.update()
        self.cropActive.emit(False)

    def shutdown(self):
        self.closed = True
        self.starting_epoch = None
        self.playing = False
        self.mix_generation += 1
        self.scrubbing = False
        if self.crop_session:
            self.end_crop(False)
        self.crop_transport.cancel()
        self._stop_stream()
        self.clock.stop()
        self.mix_delay.stop()
        self.resize_delay.stop()
        if self.audio_job:
            self.audio_job.cancel()
        self.player.stop()
        self.player.setSource(QUrl())
        self.preview.close()
