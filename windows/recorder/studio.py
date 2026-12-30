"""Camera framing, opt-in input preview and the excluded live teleprompter."""
from __future__ import annotations

from functools import lru_cache
from math import ceil
from threading import Event
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTextCursor, QTextLayout, QTextOption
from PySide6.QtWidgets import QWidget

from .geometry import clamp
from .paint import font, glyph, ink, rounded_path, take_indicator
from .selection import Target
from .state import camera_size
from .widgets import (
    Action, AppearanceToggle, CENTER, LEFT, Level, NO_PEN, ScriptEditor, Segments, Surface, WA, WINDOW, formatted_time,
    device_inventory_changed, editor_slider, key_press, label, layout, screen_for, set_name, within,
    WindowButton,
)

K = Qt.Key


class InputPreview:
    """Serialize device release with the capture worker without blocking the UI."""
    def __init__(self, shell, *, video=False):
        self.shell, self.video = shell, video
        self.source = None
        self.error = ""
        self.signature = None
        self._release = None

    def configure(self, active):
        prefs = self.shell.prefs
        if not active:
            self.close()
            return
        if self.video:
            signature = (prefs.get("camera_id"), camera_size(prefs.get("camera_resolution")),
                         prefs.get("mirror"), prefs.get("beauty")/100, prefs.get("whitening")/100)
        else:
            signature = (prefs.get("microphone_id"),)
        if signature == self.signature:
            return
        if self.video and self.shell.phase=="studio" and self.shell.studio:
            self.shell.studio.wait_for_preview()
        self.close()
        self.signature = signature
        source = (self.shell.backend.CameraPreview(*signature) if self.video
                  else self.shell.backend.MicMeter(*signature))
        self.source = source
        # A previous stop may hold the worker. If the user closes this
        # preview while it is still queued, do not open the device later.
        cancelled, begun = Event(), Event()
        def start():
            if not cancelled.is_set():
                begun.set()
                source.start()
        def release():
            cancelled.set()
            def stop():
                if begun.is_set():
                    source.stop()
            self.shell.jobs.run(stop)
        self._release = release
        def ready(_, error):
            if self.source is source:
                self.error = str(error) if error else ""
        self.shell.jobs.run(start, ready)

    def close(self):
        self.source = None
        self.error = ""
        self.signature = None
        release, self._release = self._release, None
        if release:
            release()

    def problem(self):
        return self.error or (getattr(self.source, "error", "") if self.source else "") or ""

    def frame(self):
        return self.source.frame() if self.source else None

    def mic_level(self):
        return getattr(self.source, "mic_level", 0.)


def display_image(rgb):
    if rgb is None:
        return None
    h, w = rgb.shape[:2]
    if not rgb.flags["C_CONTIGUOUS"]:
        rgb = rgb.copy()
    return QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888).copy()


def draw_media(p, image, bounds, *, fill=False):
    if not image or image.isNull(): return
    factor = (max if fill else min)(bounds.width()/image.width(), bounds.height()/image.height())
    w, h = image.width()*factor, image.height()*factor
    target = QRectF(bounds.center().x() - w/2, bounds.center().y() - h/2, w, h)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(target, image)


@lru_cache(maxsize=12)
def _activity_arc(color, scale):
    from studio.theme import original_image
    image = original_image("arc.light",20,scale).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    with QPainter(image) as p:
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillRect(image.rect(), QColor(color))
    return image


def draw_activity(p, widget, x, y, color, side=18):
    arc = _activity_arc(color,2 if widget.devicePixelRatioF()>1 else 1)
    p.save()
    p.translate(x,y)
    if not widget.c.reduced:
        p.rotate(((monotonic()-widget._arc_started) % .85)*360/.85)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(QRectF(-side/2,-side/2,side,side),arc)
    p.restore()


class VideoCanvas(QWidget):
    def __init__(self, shell, parent=None):
        super().__init__(parent)
        self.c = shell.theme
        self.image = None
        self.message = ""
        self.shape = "source"
        self.on_click = None
        self.radius = 10
        self.placeholder = ""
        self.camera_well = False
        self.status = ""
        self.device = ""
        self.aperture = False
        self.loading = False
        self._arc_timer = QTimer(self,interval=32)
        self._arc_timer.timeout.connect(self.update)

    def set_loading(self, active):
        if self.loading != active:
            self.loading = active
            self._arc_started = monotonic()
            if active and not self.c.reduced:
                self._arc_timer.start()
            else:
                self._arc_timer.stop()
            self.update()

    def _ring(self,p,x,y,color):
        draw_activity(p,self,x,y,color,16 if self.placeholder=="film" else 18)

    def _review_error(self,p,rect):
        # RecordedTakeReview limits the error overlay to three 12pt lines.
        p.setFont(font(12,500))
        fm = p.fontMetrics()
        available = max(1,int(rect.width()-52))
        text = " ".join(self.message.splitlines())
        utf16 = text.encode("utf-16-le")
        layout = QTextLayout(text,p.font(),self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        lines = []
        for index in range(3):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(available)
            first = 2*line.textStart()
            end = first + 2*line.textLength() if index < 2 else len(utf16)
            value = utf16[first:end].decode("utf-16-le",errors="replace").strip()
            lines.append(fm.elidedText(value,Qt.TextElideMode.ElideRight,available))
        layout.endLayout()
        height = fm.lineSpacing()
        width = max((fm.horizontalAdvance(line) for line in lines),default=0)
        box = QRectF(0.,0.,width+20,height*len(lines)+20)
        box.moveCenter(rect.center())
        p.fillPath(rounded_path(box,8),ink("#000000",.72))
        p.setPen(QColor("#FFFFFF"))
        for i,line in enumerate(lines):
            p.drawText(QRectF(box.left()+10,box.top()+10+i*height,width,height),LEFT,line)

    def _camera_error(self,p,rect):
        # CameraStudio.swift uses a centred, padded error chip over the
        # unaltered camera well, including the last frame on disconnect.
        p.setFont(font(13))
        flags = CENTER | Qt.TextFlag.TextWordWrap
        available = rect.adjusted(32,32,-32,-32)
        text = p.boundingRect(available,flags,self.message)
        if text.width()>available.width():
            flags = CENTER | Qt.TextFlag.TextWrapAnywhere
            text = p.boundingRect(available,flags,self.message)
        text = text.intersected(available)
        p.fillPath(rounded_path(text.adjusted(-16,-16,16,16),10),ink("#000000",.65))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(available,flags,self.message)

    def _draw_video(self,p,rect):
        draw_media(p, self.image, rect, fill=self.shape != "source" or self.aperture)

    def update_video(self, frame, text=""):
        self.set_loading(False)
        self.status = ""
        self.image = frame if isinstance(frame, QImage) else display_image(frame)
        self.message = text
        self.update()

    def mouseReleaseEvent(self, ev):
        if self.on_click and ev.button() == Qt.MouseButton.LeftButton:
            self.on_click()
        else:
            super().mouseReleaseEvent(ev)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        path = rounded_path(r, r.height()/2 if self.shape == "circle" else self.radius)
        p.setClipPath(path)
        center = r.center()
        background = self.c.inset if self.placeholder=="film" else "#000000"
        # The native camera well has a separate idle surface. Keep real media
        # and its letterboxing untouched, including a genuinely black frame.
        if self.camera_well and self.image is None:
            background = "#0F0F0F" if self.c.dark else "#010202"
        p.fillPath(path, QColor(background))
        if self.status:
            p.fillPath(path,ink(self.c.raised,.94))
            if self.loading:
                self._ring(p,center.x(),center.y()-33,self.c.focus)
            p.setPen(QColor(self.c.title))
            p.setFont(font(15,700))
            p.drawText(QRectF(22,center.y()-(16 if self.loading else 20),r.width()-44,22),CENTER,self.status)
            p.setPen(QColor(self.c.body))
            p.setFont(font(11,600))
            name=p.fontMetrics().elidedText(self.device,Qt.TextElideMode.ElideMiddle,max(0,self.width()-60))
            p.drawText(QRectF(30,center.y()+10,r.width()-60,18),CENTER,name)
        elif self.image is not None and not self.image.isNull():
            self._draw_video(p,r)
        elif self.loading:
            self._ring(p,center.x(),center.y(),self.c.focus if self.placeholder=="film" else "#FFFFFF")
        elif self.placeholder=="film":
            glyph(p,"film",center.x(),center.y(),20,self.c.mark)
        elif self.placeholder=="camera" and not self.message:
            glyph(p,"camera",center.x(),center.y()-13,24,ink("#FFFFFF",.8),True)
            p.setPen(ink("#FFFFFF",.8))
            p.setFont(font(13,500))
            p.drawText(QRectF(0,center.y()+9,r.width(),16),CENTER,self.c.t("未发现设备","No Devices Found"))
        if self.aperture:
            p.strokePath(path,QPen(ink("#FFFFFF",.22),1))
        if self.message and self.placeholder == "film":
            self._review_error(p,r)
        elif self.message and self.camera_well:
            self._camera_error(p,r)
        elif self.message:
            if self.image is not None:
                p.fillPath(path, ink("#000000", .55))
            p.setPen(QColor("#F4F6FA"))
            p.setFont(font(13))
            p.drawText(r.adjusted(18, 8, -18, -8), CENTER | Qt.TextFlag.TextWordWrap, self.message)
        p.end()


class SetupCamera:
    """One camera session can feed the input popover and the floating window."""
    def __init__(self, shell):
        self.shell = shell
        self.explicit = False
        self.device_id = self.name = ""
        self.bubble = self.bound = None
        self.deadline = 0.
        self.center = None

    def restore_position(self, bubble):
        # CameraPreviewWindowController keeps hasPositionedPanel until the
        # capture surface is released, including changes of preview format.
        if self.center is not None:
            work = screen_for(self.center).availableGeometry()
            if work.contains(self.center):
                pos = self.center-bubble.body.rect().center()
                bubble.place(within(pos.x(),pos.y(),bubble.body.width(),bubble.body.height(),work,0))

    def selected(self, device=None):
        # This is a session choice, never restored by device discovery or INI.
        self.device_id = device.id if device else ""
        self.name = device.name if device else ""

    def _allowed(self):
        sh = self.shell
        return (self.explicit and self.device_id and self.device_id == sh.prefs.get("camera_id")
                and sh.prefs.get("camera") and sh.prefs.get("camera_overlay")
                and sh.phase=="setup" and sh.mode!="camera" and sh.bar and sh.bar.isVisible()
                and not sh._closed and not sh._quitting)

    def keeping(self):
        preview = self.shell.video_preview
        return bool(self._allowed() and self.bubble and self.bubble.isVisible()
                    and self.bubble.excluded and self.bound is not None
                    and self.bound is preview.source and self.device_id==preview.signature[0])

    def _hide(self):
        old, self.bubble = self.bubble, None
        self.bound = None
        if old:
            self.center = old.card().center()
            old.hide()
            old.deleteLater()
            self.shell._set_tick()

    def leave(self):
        self.selected()
        self._hide()
        self.shell.video_preview.close()

    def _hidden(self, bubble):
        if self.bubble is bubble:
            self.center = bubble.card().center()
            self.bubble = None
            bubble.deleteLater()
            if not self.shell.camera_menu_ready():
                self.bound = None
                self.shell.video_preview.close()
            self.shell._set_tick()

    def _present(self, name):
        sh = self.shell
        bubble = FloatingCamera(sh)
        self.restore_position(bubble)
        if not sh.exclude(bubble):
            bubble.deleteLater()
            return False
        bubble.set_status("connecting",name)
        bubble.present(False)
        if not bubble.excluded or not bubble.isVisible():
            bubble.hide()
            bubble.deleteLater()
            return False
        self.bubble = bubble
        bubble.dismissed.connect(lambda: self._hidden(bubble))
        self.deadline = monotonic()+12
        sh._set_tick()
        return True

    def sync(self, menu):
        sh = self.shell
        source = sh.video_preview.source
        if source is None or not sh.prefs.get("camera_overlay"):
            self._hide()
        elif self.bound is source:
            if self.bubble:
                self.bubble.refresh_shape()
        elif menu:
            self._hide()
            # A failed exclusion check remains final for this preview.
            self.bound = source
            name = next((d.name for d in menu.devices if d.id==sh.prefs.get("camera_id")),
                        menu.devices[0].name)
            if self._present(name) and menu.isVisible():
                menu.raise_()

    def visibility(self, visible):
        """Only the floating-window switch can explicitly resume outside the menu."""
        self.explicit = bool(visible)
        sh = self.shell
        if sh.phase!="setup":
            return
        if sh.camera_menu_ready():
            self.sync(sh.popup)
        elif not visible:
            self._hide()
            sh.video_preview.close()
        elif self._allowed() and not self.keeping():
            self._hide()
            if not self._present(self.name) or not self._allowed():
                self._hide()
                sh.video_preview.close()
                return
            sh.video_preview.configure(True)
            self.bound = sh.video_preview.source

    def tick(self):
        bubble = self.bubble
        if not bubble or bubble._dismiss.isActive():
            return
        if not self.keeping():
            self.leave()
            return
        preview = self.shell.video_preview
        error = preview.problem()
        image = None if error else preview.frame()
        if error or (image is None and bubble.canvas.image is None and monotonic()>=self.deadline):
            self.selected()
            self.bound = None
            preview.close()
            if bubble.canvas.image is not None:
                bubble.set_status("disconnected",bubble.canvas.device)
            else:
                self._hide()
        elif image is not None:
            bubble.frame(image)


class FloatingCamera(Surface):
    def __init__(self, shell):
        super().__init__(shell, 264, 264, radius=0, pad=0)
        self.setObjectName("recorder.camera.overlay")
        self.canvas = VideoCanvas(shell, self.body)
        self.canvas.aperture = True
        self._ratio = 16/9
        self._dismiss = QTimer(self,interval=1200,singleShot=True)
        self._dismiss.timeout.connect(self.hide)
        self.canvas.setAttribute(WA.WA_TransparentForMouseEvents)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.shape = ""
        self.refresh_shape()
        # CameraPreviewWindow.position uses the recorder's monitor even if
        # the pointer moved while the camera was connecting.
        bar = getattr(shell,"bar",None)
        work = screen_for(bar.card().center() if bar else None).availableGeometry()
        self.place(QPoint(work.x()+work.width()-self.body.width()-24,
                          work.y()+(work.height()-self.body.height())//2))

    def paintEvent(self, ev):
        # The original panel is clear, including the 12 pt aperture margin.
        pass

    def set_status(self, condition, device):
        self._dismiss.stop()
        self.canvas.device = str(device or "")
        connecting = condition=="connecting"
        self.canvas.status = (self.t("正在连接","Connecting") if connecting
                              else self.t("设备已断开","Device Disconnected"))
        self.canvas.set_loading(connecting)
        self.canvas.update()
        if not connecting: self._dismiss.start()

    def frame(self,image):
        self._dismiss.stop()
        if isinstance(image,QImage):
            w,h = image.width(),image.height()
        else:
            h,w = image.shape[:2]
        if h and w and abs(w/h-self._ratio)>.002:
            self._ratio = w/h
            if self.shape=="source": self.refresh_shape(resize=True)
        self.canvas.update_video(image)

    def refresh_shape(self, resize=False):
        shape = self.shell.prefs.get("camera_shape")
        if self.shape == shape and not resize: return
        old = self.card()
        self.shape = self.canvas.shape = shape
        if shape=="source":
            ratio = max(self._ratio,.01)
            w,h = ((288,max(1,round(288/ratio))) if ratio>=1 else (max(1,round(288*ratio)),288))
            self.canvas.radius = min(28,min(w,h)*.16)
        else:
            w=h=240
            self.canvas.radius = 120 if shape=="circle" else 42
        self.card_size(w+24,h+24)
        self.canvas.setGeometry(12,12,w,h)
        if self.isVisible():
            self.place(within(old.x()+(old.width()-w-24)/2,old.y()+(old.height()-h-24)/2,
                              w+24,h+24,screen_for(old.center()).availableGeometry(),0))

    # CameraPreviewSurface is moved by dragging. Its aperture and visibility
    # are controlled by the recording preferences.
    def mousePressEvent(self, ev): self.drag_start(ev)
    def mouseMoveEvent(self, ev): self.drag_move(ev)
    def mouseReleaseEvent(self, ev): self.drag_end(ev)


class Studio(Surface):
    """The single-camera window owns its countdown and live controls."""

    def __init__(self, shell):
        from .bar import CountValue, TakeKey

        active = screen_for()
        work = active.availableGeometry()
        prefs = shell.prefs
        self._manual_size = bool(prefs.get("studio_width") and prefs.get("studio_height"))
        self._ratio = 16/9
        w, h = self._fit(work)
        if self._manual_size:
            w = int(clamp(prefs.get("studio_width"), 340, work.width()-20))
            h = int(clamp(prefs.get("studio_height"), 300, work.height()-20))
        super().__init__(shell, w, h, flags=WINDOW, title=shell.t("摄像头录制", "Camera recording"))
        self.setObjectName("recorder.studio")
        self.setAccessibleIdentifier("recorder.cameraStudio")
        self.devices = []
        self.microphones = []
        self.device = None
        self.ready = self.live = self._pending = self._counting = False
        self._loading = False
        self._rescan_id = None
        self._generation = 0
        self._rescan_timer = QTimer(self, singleShot=True, interval=300)
        self._rescan_timer.timeout.connect(self._hardware_changed)
        self._restore = self._resize_start = None
        self._last_pause = None
        self._stage_started = monotonic()
        self._indicator = QTimer(self,interval=30)
        self._indicator.timeout.connect(self._pulse)
        self._finalizing = False
        self._device_retry = None
        c, t = self.c, self.t
        self.window_buttons = [WindowButton(self, "minimize", self.showMinimized, toolbar=True),
                               WindowButton(self, "maximize", self.zoom, toolbar=True),
                               WindowButton(self, "close", self.close, toolbar=True)]
        self.choose = Action(c, t("选择摄像头", "Choose camera"), "camera", self.device_menu,
                             parent=self.body, name="studio.camera", trailing="down", leading=True,
                             isize=16, gap=7, padding=6, height=30, weight=600, trailing_size=12)
        self.choose.setEnabled(False)
        self.prompt = Action(c, icon="note", fn=shell.toggle_memo, parent=self.body, height=32,
                             width=32, tip=t("提词器", "Teleprompter"), name="studio.memo")
        self.appearance = AppearanceToggle(shell, "studio.appearance", self.body)
        self.options = Action(c, icon="sliders", fn=lambda: shell.open_menu("studio", self.options),
                              parent=self.body, width=32, height=32, isize=17,
                              tip=t("摄像头设置", "Camera settings"), name="studio.options")
        self.canvas = VideoCanvas(shell, self.body)
        self.canvas.radius = 0
        self.canvas.camera_well = True
        self.canvas.placeholder = "camera"
        self.canvas.set_loading(True)
        self.mic = Action(c, icon="mic", fn=lambda: shell.open_menu("studio-microphone", self.mic),
                          parent=self.body, isize=17, width=28, height=32, tip=t("麦克风", "Microphone"), name="studio.mic")
        self.level = Level(c, self.body, 4)
        self.level.studio = True
        self.level._describe()
        self.mirror = Action(c, icon="mirror", fn=lambda: shell.set_pref("mirror", not shell.prefs.get("mirror")),
                             parent=self.body, width=32, height=32, isize=17,
                             tip=t("镜像画面", "Mirror image"), name="studio.mirror")
        self.restart = Action(c, icon="again", fn=shell.request_restart, parent=self.body, width=32, height=32,
                              name="studio.restart", tip=t("重新录制…", "Restart recording…"))
        self.discard = Action(c, icon="trash", fn=shell.request_discard, parent=self.body, width=32, height=32,
                              name="studio.discard", tip=t("丢弃这次录制…", "Discard recording…"))
        self.record = TakeKey(self, callback=self.start_stop)
        # The exported disabled RecorderTakeKey already includes its opacity.
        self.record.disabled_opacity = 1.
        self.record.setObjectName("studio.record")
        self.record.setEnabled(False)
        self.pause = Action(c, icon="pause", fn=shell.toggle_pause, parent=self.body, width=32, height=32,
                            tip=t("暂停录制", "Pause recording"), name="studio.pause")
        self.time = label("", c.title, 15, 600)
        self.time.setFont(font(15, 600))
        self.time.setParent(self.body)
        self.time.setAlignment(CENTER)
        self.countdown = CountValue(self)
        self.cancel = Action(c, icon="close", fn=shell.cancel_countdown, parent=self.body,
                             width=30, height=30, isize=14, kind="soft", radius=15,
                             name="studio.countdown.cancel", tip=t("取消倒计时", "Cancel countdown"))
        self.soon = label(t("即将开始", "Starting soon"), c.title, 13, 600)
        self.skip = label(t("按 Enter 跳过倒计时", "Enter to skip countdown"), c.secondary, 11, 400)
        self.progress = label("", c.title, 13, 500)
        for line in (self.soon,self.skip,self.progress):
            line.setParent(self.body)
        self.progress.setAlignment(CENTER)
        self.corner = QWidget(self.body)
        self.corner.setObjectName("studio.resize")
        self.corner.setFixedSize(16,16)
        self.corner.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.corner.installEventFilter(self)
        shell.appearance_changed.connect(self._reink)
        self.recording(False)
        pos = prefs.get("studio_position")
        if pos is None:
            self.center(active)
        else:
            self.place(within(pos.x(),pos.y(),w,h,work,10))
        self.reload()

    def _fit(self, work):
        w = min(720, work.width()-20, (work.height()-138)*self._ratio)
        return round(max(340,w)), round(max(300,w/self._ratio+110))

    def _pulse(self):
        if self.c.reduced or self._counting or not self.isVisible():
            self._indicator.stop()
            return
        if self.live and (self._last_pause or monotonic()-self._stage_started > .45):
            self._indicator.stop()
        if self.live or self._pending: self.update()
        else: self._indicator.stop()

    def _new_phase(self):
        self._stage_started = monotonic()
        if not self.c.reduced: self._indicator.start()
        self.update()

    def _reink(self):
        self.reink()
        for label_, color in ((self.time,self.c.title), (self.soon,self.c.title), (self.skip,self.c.secondary),
                              (self.progress,self.c.title)):
            label_.setStyleSheet("color:"+color+";background:transparent")
        self.refresh()

    def _arrange(self):
        w,h = self.body.width(),self.body.height()
        margin = 12 if w<450 else 18
        footer = h-31
        right = w
        for button in reversed(self.window_buttons):
            right -= button.width()
            button.move(right, 0)
        width = min(self.choose.sizeHint().width(), 2*(right-6)-w)
        self.choose.setGeometry((w-width)//2,9,width,30)
        self.time.setGeometry(w//2-10,7,46,34)
        self.prompt.move(12,8)
        self.appearance.move(48,9)
        self.canvas.setGeometry(0,48,w,h-110)
        self.corner.move(w-16,h-16)
        self.mic.move(margin,footer-16)
        self.level.setGeometry(margin+31,footer-16,25,32)
        for control in (self.mirror,self.restart):
            control.move(w-margin-70,footer-16)
        for control in (self.options,self.discard):
            control.move(w-margin-32,footer-16)
        cx = w//2+21 if self.live else w//2
        self.record.move(cx-22,footer-22)
        self.pause.move(cx-60,footer-16)
        span = max(122,self.skip.sizeHint().width()+22)
        base = (w-span-56)//2
        self.cancel.move(base,footer-15)
        self.soon.setGeometry(base+42,footer-18,span-12,18)
        self.skip.setGeometry(base+42,footer,span-12,18)
        self.countdown.move(base+30+span,footer-18)
        width = min(self.progress.sizeHint().width(),w-80)
        self.progress.setGeometry((w-width)//2+14,footer-17,width,34)
        self.choose.setVisible(not self.live)
        self.choose.setEnabled(bool(self.devices) and not self._pending and not self._loading)
        self.time.setVisible(self.live)
        for control in (self.mic,self.record):
            control.setVisible(not self._pending)
        for control in (self.mirror,self.options):
            control.setVisible(not self._pending and not self.live)
        for control in (self.pause,self.restart,self.discard):
            control.setVisible(self.live and not self._pending)
        for control in (self.cancel,self.soon,self.skip,self.countdown):
            control.setVisible(self._counting)
        self.progress.setVisible(self._pending and not self._counting)
        self.level.setVisible(not self._pending)
        self.update()

    def _resize(self, w, h):
        self.card_size(round(w), round(h))
        self._arrange()
        memo = self.shell.memo
        if memo and memo.parentWidget() is self.canvas:
            memo.resize_for_canvas()

    def _save(self):
        if self._restore is not None:
            return
        prefs = self.shell.prefs
        prefs.set("studio_position", self.card().topLeft())
        if self._manual_size:
            prefs.set("studio_width", self.body.width())
            prefs.set("studio_height", self.body.height())

    def zoom(self):
        if self._restore is not None:
            saved,self._restore = self._restore,None
            self._resize(saved.width(),saved.height())
            self.place(saved.topLeft())
        else:
            self._restore = self.card()
            bounds = screen_for(self.card().center()).availableGeometry()
            self._resize(bounds.width(),bounds.height())
            self.place(bounds.topLeft())
        self.window_buttons[1].set_maximized(self._restore is not None)

    def eventFilter(self,obj,ev):
        if obj is getattr(self,"corner",None) and self._restore is None:
            if ev.type() == QEvent.Type.MouseButtonPress and ev.button() == Qt.MouseButton.LeftButton:
                self._resize_start = ev.globalPosition().toPoint(),self.body.size()
                return True
            if ev.type() == QEvent.Type.MouseMove and self._resize_start:
                point,size = self._resize_start
                self._manual_size = True
                delta = ev.globalPosition().toPoint()-point
                work = screen_for(self.card().center()).availableGeometry()
                self._resize(max(340,min(size.width()+delta.x(),work.right()-self.card().x()+1)),
                             max(300,min(size.height()+delta.y(),work.bottom()-self.card().y()+1)))
                return True
            if ev.type() == QEvent.Type.MouseButtonRelease:
                self._resize_start = None
                self._save()
                return True
        return super().eventFilter(obj,ev)

    def mouseDoubleClickEvent(self,ev):
        if ev.position().y()-self.pad < 48:
            self.zoom()
        else:
            super().mouseDoubleClickEvent(ev)

    def paintEvent(self,ev):
        super().paintEvent(ev)
        if not self.live and (not self._pending or self._counting):
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.live:
                cx,cy = self.time.x()-16,24
                phase = "paused" if self.shell.phase=="paused" else "live"
            else:
                cx,cy = self.progress.x()-19,self.body.height()-31
                phase = "finishing" if self._finalizing else "preparing"
            take_indicator(p,self.pad+cx,self.pad+cy,phase,self.c.dark,self.c.reduced,
                           monotonic()-self._stage_started)

    def wait_for_preview(self):
        self.ready = False
        self.record.setEnabled(False)
        self.canvas.update_video(None)
        self.canvas.set_loading(True)

    def nativeEvent(self, event_type, message):
        if hasattr(self, "_rescan_timer") and device_inventory_changed(event_type,message):
            self._rescan_timer.start()
        return super().nativeEvent(event_type,message)

    def _hardware_changed(self):
        if self.shell.studio is not self or self.shell.phase!="studio":
            return
        if self._loading:
            self._rescan_timer.start()
            return
        if getattr(self.shell.popup,"topic","") in ("studio-camera","studio-microphone"):
            self.shell.close_menu()
        self.reload(inventory=True)

    def reload(self, *, inventory=False):
        if self._loading or self.live or self._pending:
            return
        if self.device:
            self._rescan_id = self.device.id
        if not inventory:
            self._device_retry = None
            self.device = None
            self.wait_for_preview()
            self.shell.refresh_devices()
        # Ignore unrelated inventory changes without restarting a good preview.
        self.record.setEnabled(False)
        self.choose.setEnabled(False)
        self.ready = False
        self._loading = True
        self._generation += 1
        generation = self._generation
        self.shell.jobs.run(self.shell.backend.list_cameras, self._discovered, catalogue=True)
        def microphones(devices,error):
            if self.shell.studio is self and generation==self._generation:
                self.microphones = list(devices or ())
                self.refresh()
        self.shell.jobs.run(self.shell.backend.list_microphones,microphones,catalogue=True)

    def _discovered(self, devices, error):
        if self.shell.studio is not self: return
        self._loading = False
        self.devices = list(devices or [])
        current = self.shell.prefs.get("camera_id")
        preferred = next((d for d in self.devices if d.id==current),None)
        if self._device_retry and self._device_retry.target_id!=current:
            self._device_retry = None
        if not self.devices or ((self._device_retry or self._rescan_id) and preferred is None):
            # A rescan or restart must not resume on another camera if the
            # selected one disappeared. Leave the existing chooser available.
            self._device_retry = None
            self.device = None
            self.ready = False
            self.record.setEnabled(False)
            self.choose.setText(self.t("选择摄像头", "Choose camera"))
            self.choose.setToolTip("")
            self._arrange()
            self.canvas.update_video(None, str(error) if error else "")
            self.shell.refresh_devices()
            return
        if preferred and preferred==self.device and not self.shell.video_preview.problem():
            self._arrange()
            self.tick()
            return
        if self.shell.video_preview.problem():
            self.shell.video_preview.close()
        self.use_device(preferred or self.devices[0],automatic=True)

    def device_menu(self):
        if self.live or self._pending or self._loading: return
        if self.devices:
            self.shell.open_menu("studio-camera",self.choose)

    def selected_microphone(self):
        prefs = self.shell.prefs
        if not prefs.get("microphone"):
            return None
        current = prefs.get("microphone_id")
        if not current and self.microphones:
            # The backend enumerates the default endpoint first.
            return self.microphones[0]
        return next((d for d in self.microphones if d.id==current),None)

    def use_microphone(self, device):
        if self.shell.studio is not self or self.shell.phase!="studio":
            return
        if device is not None:
            if device not in self.microphones or self.selected_microphone()==device:
                return
            self.shell.prefs.choose_microphone(device.id,device.name)
        self.shell.set_pref("microphone",device is not None)

    def use_device(self, device, *, automatic=False):
        if (self.live or self._pending or self._loading or self.shell.studio is not self
                or self.shell.phase!="studio" or device not in self.devices):
            return
        if not automatic:
            self._device_retry = None
        self._rescan_id = device.id
        self.shell.camera_name = device.name
        self.choose.setText(device.name)
        self.choose.setToolTip(device.name)
        self._arrange()
        self.device = device
        self.wait_for_preview()
        self.shell.set_pref("camera_id", device.id)
        self.refresh()

    def refresh(self):
        prefs = self.shell.prefs
        self.mic.muted = not prefs.get("microphone")
        mic = self.selected_microphone()
        self.mic.setAccessibleDescription(mic.name if mic else self.t("关闭","Off"))
        self.choose.setAccessibleDescription(self.device.name if self.device else "")
        self.mirror.active = prefs.get("mirror")
        self.mirror.color = self.c.focus if self.mirror.active else None
        self.level.setVisible(not self._pending)
        for btn in (self.mic, self.mirror, self.options): btn.update()

    def tick(self):
        shell = self.shell
        if self.live and shell.recorder is not None:
            image = shell.recorder.camera_frame()
            if image is not None:
                self.canvas.update_video(image)
            seconds = max(0,int(shell.recorder.elapsed))
            self.time.setText(f"{seconds//60:02d}:{seconds%60:02d}")
            paused = shell.phase == "paused"
            if paused != self._last_pause:
                self._last_pause = paused
                self._new_phase()
                self.pause.icon_name = "play" if paused else "pause"
                tip = self.t("继续录制","Resume recording") if paused else self.t("暂停录制","Pause recording")
                self.pause.setAccessibleName(tip)
                self.pause.setToolTip(tip)
                self.pause.update()
                self.update()
            self.level.value(0. if paused else shell.recorder.mic_level, shell.live_microphone())
            warning = next((w for w in getattr(shell.recorder,"warnings",()) if w.startswith("麦克风录制异常。")), "")
            self.level.set_warning(warning)
            if shell.memo is not None:
                shell.memo.follow(shell.recorder)
        elif not self._loading and self.device and shell.phase in ("studio","countdown"):
            image = shell.video_preview.frame()
            problem = shell.video_preview.problem()
            if image is not None or problem:
                self.canvas.update_video(image, problem)
            self.ready = image is not None and not problem
            if self.ready and self.canvas.image is not None and not self._manual_size and self._restore is None:
                aspect = self.canvas.image.width()/max(1,self.canvas.image.height())
                if aspect>0 and abs(aspect-self._ratio)>.002:
                    self._ratio = aspect
                    bounds = screen_for(self.card().center()).availableGeometry()
                    center = self.card().center()
                    w,h = self._fit(bounds)
                    self._resize(w,h)
                    self.place(within(center.x()-w//2,center.y()-h//2,w,h,bounds,10))
            self.record.setEnabled(self.ready)
            self.level.value(shell.audio_preview.mic_level(), shell.prefs.get("microphone"))
            if self._device_retry and self.ready and shell.phase=="studio":
                target,self._device_retry = self._device_retry,None
                if self.device.id == target.target_id:
                    shell.capture_chosen(target)

    def count(self, remain):
        if not self._counting:
            self._pending = self._counting = True
            if not self.devices:
                self.canvas.placeholder = ""
                self.canvas.update_video(None)
            self.countdown.initial = max(1,ceil(remain))
            self._arrange()
        self.countdown.set_remaining(remain)

    def pending(self, text):
        self._counting = self.live = False
        self._pending = True
        self._finalizing = self.shell.phase=="stopping"
        self._new_phase()
        if not self.devices:
            self.canvas.placeholder = ""
            self.canvas.update_video(None)
        self.progress.setText(text)
        self._arrange()

    def recording(self, live):
        self.live = live
        self.level.set_warning("")
        self.canvas.placeholder = "camera"
        self.canvas.update()
        self._last_pause = None
        if live: self._new_phase()
        self._counting = self._pending = False
        self.record.stop = live
        self.record.side = 36 if live else 38
        info = self.t("结束录制", "Stop recording") if live else self.t("开始录制", "Record")
        self.record.setToolTip(info)
        self.record.setAccessibleName(info)
        self.record.setEnabled(live or self.ready)
        self.record.update()
        self.mic.setEnabled(not live)
        self._arrange()
        self.refresh()

    def start_stop(self):
        if self.live:
            self.shell.stop()
        elif self.ready and self.device and self.shell.phase == "studio":
            self.shell.capture_chosen(Target("camera", self.device.id, self.device.name))

    def mousePressEvent(self, ev):
        if self._restore is None:
            self.drag_start(ev)
    def mouseMoveEvent(self, ev): self.drag_move(ev)
    def mouseReleaseEvent(self, ev):
        self.drag_end(ev)
        self._save()

    def keyPressEvent(self, ev):
        memo = self.shell.memo
        mods = ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if (memo and getattr(memo, "editing", False) and mods == Qt.KeyboardModifier.ControlModifier
                and key_press(ev, K.Key_Return, K.Key_Enter)):
            memo.finish_editing()
            ev.accept()
        elif self.live and mods == Qt.KeyboardModifier.ControlModifier and key_press(ev,K.Key_Comma):
            self.shell.show_settings()
            ev.accept()
        elif mods != Qt.KeyboardModifier.NoModifier:
            super().keyPressEvent(ev)
        elif memo and not getattr(memo, "editing", True) and ev.key() in (K.Key_Up, K.Key_Down):
            memo.step(-1 if ev.key() == K.Key_Up else 1)
            ev.accept()
        elif key_press(ev, K.Key_Escape):
            if self.shell.phase == "countdown": self.shell.cancel_countdown()
            elif not self.live: self.close()
        elif self.shell.phase == "countdown" and key_press(ev, K.Key_Return, K.Key_Enter):
            self.shell.skip_countdown()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        ev.ignore()
        if self.live or self.shell.phase == "starting":
            self.shell.stop()
        elif self.shell.phase == "countdown":
            self.shell.cancel_countdown()
        elif self.shell.phase == "studio":
            self.shell.leave_studio()


class Teleprompter(Surface):
    """Plain local text only. The script is never part of the recording."""
    SPEEDS = (30, 50, 75, 100, 125, 150, 200, 250)

    def __init__(self, shell):
        p, c, t = shell.prefs, shell.theme, shell.t
        owner = shell.bar.card() if getattr(shell,"bar",None) else None
        position = p.get("memo_position")
        work = screen_for(position or (owner.center() if owner else None)).availableGeometry()
        width = min(work.width()-24,clamp(p.get("memo_width"),300,760))
        height = min(work.height()-24,clamp(p.get("memo_height"),280,1000))
        super().__init__(shell, width, height, title=t("提词器", "Teleprompter"))
        self.setObjectName("recorder.teleprompter")
        self.setAccessibleIdentifier("recorder.memo.window")
        self.body.setAccessibleIdentifier("recorder.memo.content")
        self.prefs = p
        self.size_px = clamp(p.get("memo_size"), 16, 40)
        self.opacity = clamp(p.get("memo_opacity"), 55, 100)
        self.speed = p.get("memo_speed") if p.get("memo_speed") in self.SPEEDS else 100
        self.running = False
        self.tick_timer = QTimer(self, interval=16)
        self.tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.tick_timer.timeout.connect(self._step)
        self._scroll = 0.
        self._last = 0.
        self._internal = False
        self._follower = None
        self._follow_disabled = False
        self._follow_position = 0
        row = self.toolbar = QWidget(self.body)
        tools = layout(row, horizontal=True)
        def control(tooltip, name, icon, fn, w=30, text=""):
            play = name=="play"
            b = Action(c, text, icon, fn, height=26 if play else 30, width=w, padding=3,
                       name="memo."+name, tip=tooltip, isize=14, size=12, weight=600,
                       kind="primary" if play else "plain" if text else "quiet", radius=13 if play else 8)
            if name != "speed":
                b.recorder_feedback()
            tools.addWidget(b)
            return b
        tools.addSpacing(5)
        self.play = control(t("开始滚动", "Start scrolling"), "play", "play", self.toggle,26)
        tools.addSpacing(5)
        self.speed_button = control(t("滚动速度", "Speed"), "speed", "", self._speeds,
                                    46, f"{self.speed/100:g}×")
        self._speed_menu = None
        tools.addStretch()
        self.smaller = control(t("缩小提词器字号", "Smaller type"), "smaller", "textformat.size.smaller", lambda: self.resize_type(-2))
        self.larger = control(t("放大提词器字号", "Larger type"), "larger", "textformat.size.larger", lambda: self.resize_type(2))
        self.smaller.isize = self.larger.isize = 18
        tools.addSpacing(8)
        self.alpha = editor_slider(c,55,100,self.opacity,92)
        self.alpha.setFixedWidth(58)
        self.alpha.valueChanged.connect(self.set_opacity)
        set_name(self.alpha, "memo.opacity", t("提词器背景不透明度", "Background opacity"))
        tools.addWidget(self.alpha)
        tools.addSpacing(8)
        control(t("收起提词器", "Hide prompter"), "close", "xmark", self.close)
        self.editor = ScriptEditor(self.body,c,self.size_px)
        # RecorderMemo places a wrapping, non-interactive SwiftUI Text 16 pt
        # inside the editor. QTextEdit's single-line placeholder loses words.
        self.placeholder = label(t("写下或粘贴要讲的内容…", "Write or paste your talking points…"),
                                 c.mark, self.size_px, 400, wrap=True)
        self.placeholder.setParent(self.editor)
        self.placeholder.setAttribute(WA.WA_TransparentForMouseEvents)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._preedit = False
        set_name(self.editor, "memo.text", t("提词器文稿", "Script"))
        self.editor.setToolTip("")
        self.editor.setPlainText(p.get("memo"))
        self._empty_state()
        self.play.setEnabled(not self.editor.document().isEmpty())
        self.editor.textChanged.connect(self._typing)
        self.editor.installEventFilter(self)
        self.editor.viewport().installEventFilter(self)
        self.alpha.installEventFilter(self)
        self._save_timer = QTimer(self, interval=300, singleShot=True)
        self._save_timer.timeout.connect(self.save)
        self.editor.verticalScrollBar().valueChanged.connect(self._manual)
        self.editor.verticalScrollBar().sliderPressed.connect(self._pause_scroll)
        self._resize_start = None
        self.corner = QWidget(self.body)
        self.corner.setObjectName("memo.resize")
        self.corner.setFixedSize(18,18)
        self.corner.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.corner.installEventFilter(self)
        self._resize(width,height,work)
        self.resize_type(0)
        if position is None and owner:
            y = owner.top()-height-14
            if y < work.top()+12:
                y = owner.bottom()+15
            position = QPoint(owner.right()+1-width,y)
        desired = position or QPoint(work.center().x()-width//2, work.top()+20)
        self.place(within(desired.x(), desired.y(), width, height, work,12))

    def _resize(self, width, height, work):
        width = min(work.width()-24,clamp(width,300,760))
        height = min(work.height()-24,clamp(height,280,1000))
        self.card_size(width,height)
        self.toolbar.setGeometry(6,0,width-12,44)
        self.editor.setGeometry(6,45,width-12,height-55)
        self.placeholder.setGeometry(16,14,self.editor.width()-32,self.editor.height()-28)
        self.corner.move(width-18,height-18)

    def _constrain(self):
        card = self.card()
        work = screen_for(card.center()).availableGeometry()
        self._resize(card.width(),card.height(),work)
        self.place(within(card.x(),card.y(),self.body.width(),self.body.height(),work,12))
        self.save()

    def _speeds(self):
        from studio.editor_tools import EditorActionMenu
        from studio.popover import EditorPopover
        if self._speed_menu is not None:
            self._speed_menu.close()
            return
        items = [(f"{v/100:g}×", lambda speed=v: self._set_speed(speed), "", v == self.speed)
                 for v in self.SPEEDS]
        content = EditorActionMenu(self.speed_button.accessibleName(), items)
        menu = EditorPopover(self.speed_button, content, edge="bottom")
        if (not self.shell.exclude(menu) and self.shell.phase in ("recording","paused")
                and getattr(self.shell.target,"mode",None) in ("display","region")):
            menu.deleteLater()
            return
        self._speed_menu = menu
        menu.dismissed.connect(lambda: setattr(self, "_speed_menu", None))
        menu.popup()
        content.setFocus(Qt.FocusReason.PopupFocusReason)

    def _set_speed(self, speed):
        self.speed = speed
        self.prefs.set("memo_speed", speed)
        self.speed_button.setText(f"{speed/100:g}×")

    def set_opacity(self, opacity):
        self.opacity = opacity
        self.prefs.set("memo_opacity", opacity)
        self.update()

    def resize_type(self, delta):
        self.size_px = clamp(self.size_px + delta, 16, 40)
        self.smaller.setEnabled(self.size_px > 16)
        self.larger.setEnabled(self.size_px < 40)
        self.editor.set_script_size(self.size_px)
        hint = font(self.size_px,400)
        if self.c.language == "en":
            # Keep the placeholder on the original line at the default width.
            hint.setStretch(95)
        self.placeholder.setFont(hint)
        self.prefs.set("memo_size", self.size_px)

    def _empty_state(self):
        self.placeholder.setVisible(not self._preedit and self.editor.document().isEmpty())

    def _typing(self):
        self._empty_state()
        self._end_follow()
        self._save_timer.start()
        self.play.setEnabled(not self.editor.document().isEmpty())
        if self.running: self.toggle()

    def save(self):
        self._save_timer.stop()
        self.prefs.set("memo", self.editor.toPlainText())
        self.prefs.set("memo_position", self.card().topLeft())
        self.prefs.set("memo_width",self.body.width())
        self.prefs.set("memo_height",self.body.height())

    def _pause_scroll(self):
        if self.running:
            self.toggle()

    def toggle(self):
        if not self.running and self.editor.document().isEmpty():
            return
        self._end_follow()
        self._follow_disabled = True
        self.running = not self.running
        self.play.icon_name = "pause" if self.running else "play"
        tip = self.t("暂停滚动", "Pause scrolling") if self.running else self.t("开始滚动", "Start scrolling")
        self.play.setAccessibleName(tip)
        self.play.setToolTip(tip)
        self.play.update()
        if self.running:
            sb = self.editor.verticalScrollBar()
            if sb.value() == sb.maximum():
                sb.setValue(0)
            self._scroll = float(sb.value())
            self._last = monotonic()
            self.tick_timer.start()
        else:
            self.tick_timer.stop()

    def _manual(self, value):
        if not self._internal:
            self._scroll = float(value)
            if self._follower is not None:
                self._follow_position = self._at_reading_line()
                self._follower.seek(self._follow_position)

    def _at_reading_line(self):
        bar = self.editor.verticalScrollBar()
        if bar.value() <= bar.minimum():
            return 0
        return self.editor.cursorForPosition(QPoint(5, self.editor.viewport().height()//4)).position()

    def follow(self, recorder):
        """Camera studio can follow the opted-in microphone without another endpoint."""
        if (self._follow_disabled or self.running or self.shell.phase != "recording"
                or not self.isVisible() or self._save_timer.isActive()):
            return
        if self._follower is None:
            if not getattr(recorder, "microphone_window", None):
                return
            text = self.editor.toPlainText().strip("\x00")
            if not text.strip():
                return
            feed = recorder.microphone_window()
            if feed is None:
                self._follow_disabled = True
                return
            try:
                from speech.prompter import Follower
                self._follow_position = self._at_reading_line()
                settings = self.prefs.settings
                self._follower = Follower(feed, text, self._follow_position,
                    model=settings.value("speech/model",""),
                    program=settings.value("speech/python","")).start()
            except Exception:
                feed.close()
                self._follow_disabled = True
            return
        if self._follower.done.is_set():
            self._end_follow()
            self._follow_disabled = True
            return
        offset = self._follower.position
        if self._follow_position == offset:
            return
        self._follow_position = offset
        cursor = QTextCursor(self.editor.document())
        cursor.setPosition(min(offset, self.editor.document().characterCount()-1))
        bar = self.editor.verticalScrollBar()
        top = self.editor.cursorRect(cursor).top() + bar.value()
        self._internal = True
        try:
            bar.setValue(max(0, top - self.editor.viewport().height()//4))
            self._scroll = float(bar.value())
        finally:
            self._internal = False

    def _end_follow(self):
        if self._follower is not None:
            self._follower.stop()
            self._follower = None

    def hideEvent(self, ev):
        if self._speed_menu is not None:
            self._speed_menu.close()
        self._pause_scroll()
        self._end_follow()
        super().hideEvent(ev)

    def _step(self):
        now = monotonic()
        self._scroll += min(.08, max(0.,now-self._last))*self.speed/100*self.size_px*.85
        self._last = now
        sb = self.editor.verticalScrollBar()
        self._internal = True
        sb.setValue(round(self._scroll))
        self._internal = False
        if self._scroll >= sb.maximum() and self.running:
            self.toggle()

    def eventFilter(self, obj, ev):
        if obj is getattr(self,"corner",None):
            if ev.type() == QEvent.Type.MouseButtonPress and ev.button() == Qt.MouseButton.LeftButton:
                self._resize_start = ev.globalPosition().toPoint(), self.body.size()
                return True
            if ev.type() == QEvent.Type.MouseMove and self._resize_start:
                point,size = self._resize_start
                delta = ev.globalPosition().toPoint()-point
                work = screen_for(self.card().center()).availableGeometry()
                self._resize(min(size.width()+delta.x(),work.right()-self.card().x()-11),
                             min(size.height()+delta.y(),work.bottom()-self.card().y()-11),work)
                return True
            if ev.type() == QEvent.Type.MouseButtonRelease:
                self._resize_start = None
                self._constrain()
                return True
        if obj is self.alpha and ev.type() == QEvent.Type.MouseButtonDblClick:
            self.alpha.setValue(92)
            return True
        if ev.type() == QEvent.Type.Wheel and obj is self.editor.viewport():
            self._pause_scroll()
        if obj is self.editor and ev.type() in (QEvent.Type.InputMethod, QEvent.Type.FocusOut):
            self._preedit = ev.type() == QEvent.Type.InputMethod and bool(ev.preeditString())
            self._empty_state()
        if obj == self.editor and ev.type() == QEvent.Type.KeyPress:
            if ev.key() == K.Key_Escape:
                self.close()
                return True
            if ((ev.key() == K.Key_Y and ev.modifiers() == Qt.KeyboardModifier.ControlModifier) or
                (ev.key() == K.Key_Z and ev.modifiers() == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))):
                self.editor.redo()
                return True
            if ev.key() in (K.Key_Return, K.Key_Enter) and ev.modifiers() == Qt.KeyboardModifier.ControlModifier:
                self.toggle()
                return True
        return super().eventFilter(obj, ev)

    def paintEvent(self, ev):
        if not hasattr(self, "opacity"):
            return super().paintEvent(ev)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.body.geometry())
        path = rounded_path(r, 16)
        p.fillPath(path, ink(self.c.tools, self.opacity/100))
        p.fillRect(QRectF(self.pad+14, self.pad+44, self.body.width()-28,1),QColor(self.c.divider))
        p.end()

    def mousePressEvent(self, ev): self.drag_start(ev)
    def mouseMoveEvent(self, ev): self.drag_move(ev)
    def mouseReleaseEvent(self, ev):
        self.drag_end(ev)
        self._constrain()

    def closeEvent(self, ev):
        ev.ignore()
        self.prefs.set("memo_open",False)
        self.shell.close_memo()
