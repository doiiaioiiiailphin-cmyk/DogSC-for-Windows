"""Review a freshly finished take, including its independent audio tracks."""
from __future__ import annotations

from math import ceil
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import QAbstractButton, QLineEdit, QPlainTextEdit, QSlider

import ui_motion
from .paint import dog_mark, font, glyph, ink, rounded_path
from .state import review_title
from .studio import VideoCanvas, display_image, draw_activity, draw_media
from .widgets import (
    Action, AppearanceToggle, CENTER, LEFT, Surface, formatted_time, key_press, label, measured_face, screen_for, set_name, within,
)


def first_frame(source):
    import av
    with av.open(str(source)) as media:
        for frame in media.decode(video=0):
            scale = min(1., 960/frame.width, 540/frame.height)
            return frame.reformat(width=max(2, round(frame.width*scale)), height=max(2, round(frame.height*scale)),
                                  format="rgb24").to_ndarray()
    return None


def review_camera_frame(image, take, size):
    """Apply the same style as export to either kind of raw camera track."""
    if getattr(take, "camera_crop", None):
        x,y,w,h = take.camera_crop
        rectangle = QRectF(image.width()*x, image.height()*y, image.width()*w, image.height()*h)
        content = rectangle.toAlignedRect().intersected(image.rect())
        if not content.isEmpty():
            image = image.copy(content)
    smooth = getattr(take, "camera_beauty", 0.)
    white = getattr(take, "camera_whitening", 0.)
    if smooth or white:
        from engine.overlays import _beauty
        image = _beauty(image.convertToFormat(QImage.Format.Format_RGB32), size * 1.4, smooth, white)
    if getattr(take, "camera_mirror", True):
        image = image.flipped(Qt.Orientation.Horizontal)
    return image


def _review_poster(take, primary_camera, size):
    image = display_image(first_frame(take.screen))
    if primary_camera and image is not None:
        return review_camera_frame(image, take, size)
    return image


def _clock(value):
    seconds = max(0, int(value))
    return f"{seconds//60:02d}:{seconds%60:02d}"


def _strip_face(size, weight, spacing):
    face = font(size,weight)
    face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,spacing)
    return face


class _ReviewPlay(Action):
    waiting = False
    _arc_timer = None

    def set_waiting(self, waiting):
        if self.waiting == waiting:
            return
        self.waiting = waiting
        if waiting:
            if self._arc_timer is None:
                self._arc_timer = QTimer(self,interval=32)
                self._arc_timer.timeout.connect(self.update)
            self._arc_started = monotonic()
            if not self.c.reduced:
                self._arc_timer.start()
        elif self._arc_timer:
            self._arc_timer.stop()
        self.update()

    def draw(self,p):
        if self.waiting:
            p.setBrush(ink(self.c.title,.058))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(self.rect()))
            draw_activity(p,self,15,15,self.c.focus,16)
        else:
            super().draw(p)

    def draw_background(self, p):
        p.fillPath(rounded_path(QRectF(self.rect()), self.height()/2), QColor(self.c.title))


class _CompletionButton(Action):
    """CompletionButtonStyle and CompletionIconButtonStyle."""
    track_only = True
    disabled_opacity = .5

    def draw_background(self, p):
        if self.kind in ("primary","soft"):
            if self.isDown():
                p.setOpacity(p.opacity()*.82)
            fill = QColor(self.c.accent) if self.kind == "primary" else ink(self.c.title,.058)
            p.fillPath(rounded_path(QRectF(self.rect()),8),fill)
        elif self.isDown() or self._hover:
            p.fillPath(rounded_path(QRectF(self.rect()),7),ink(self.c.title,.058))


def _escape(ev):
    return (key_press(ev,Qt.Key.Key_Escape) or
            (key_press(ev,Qt.Key.Key_W) and ev.modifiers()==Qt.KeyboardModifier.ControlModifier))


class _CompletionSurface(Surface):
    """RecordingCompletionWindowController's panel and its bottom-right anchor."""
    _travel = None
    _target = None
    _closing = False

    def eventFilter(self, obj, ev):
        # RecordingCompletionPanel.performKeyEquivalent handles Return before
        # a focused button. A tab stop on Trash must never turn Return into a
        # discard. The saved/undo strip has no editable take.
        if (ev.type()==QEvent.Type.KeyPress and ev.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter)
                and ev.modifiers() in (Qt.KeyboardModifier.NoModifier,Qt.KeyboardModifier.KeypadModifier)):
            if not ev.isAutoRepeat():
                self.keyPressEvent(ev)
            ev.accept()
            return True
        return super().eventFilter(obj,ev)

    def settled_frame(self):
        return self._target if self._target is not None else self.card()

    def _frame_at(self, start, target, value):
        # NSHostingView keeps the card intrinsic while the panel resizes.
        a, b = start.getRect(), target.getRect()
        x, y, w, h = (round(left+(right-left)*value) for left,right in zip(a,b))
        if (w+2*self.pad,h+2*self.pad) != self.size().toTuple():
            self.setFixedSize(w+2*self.pad,h+2*self.pad)
            self.body.move((self.width()-self.body.width())//2,(self.height()-self.body.height())//2)
            self._shadow = None
        self.place(QPoint(x,y))

    def present_completion(self, activate, previous=None):
        reduced = self.c.reduced or ui_motion.reduced()
        name = "reviewInReduced" if reduced else "reviewIn"
        if reduced and previous is not None:
            self.present(activate)
            return
        target = self._target = self.card()
        start = previous if previous is not None else target.translated(0 if reduced else 12,0)
        def changed(value):
            self._frame_at(start,target,value)
            if previous is None:
                self.setWindowOpacity(value)
        def settled():
            self._target = None
        changed(0.)
        self.present(activate)
        self._travel = ui_motion.Motion(self,name,changed)
        self._travel.finished.connect(settled)
        # The original keeps a brief opacity-only fade in Reduce Motion.
        self._travel.end = 1.
        self._travel.start()

    def dismiss_completion(self, *, opening_editor=False):
        if self._closing:
            return
        self._closing = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.clearFocus()
        if self._travel:
            self._travel.stop()
        reduced = self.c.reduced or ui_motion.reduced()
        name = "reviewOutReduced" if reduced else "reviewOut"
        if not self.isVisible():
            self.hide()
            self.deleteLater()
            return
        alpha, origin = self.windowOpacity(), self.pos()
        def changed(value):
            if not reduced and not opening_editor:
                self.move(origin+QPoint(round(10*value),0))
            self.setWindowOpacity(alpha*(1.-value))
        self._travel = ui_motion.Motion(self,name,changed)
        self._travel.end = 1.
        self.shell.retire_window(self,self._travel)

    def drag_start(self, event):
        if self._closing:
            return
        if self._travel and self._target is not None:
            self._travel.stop()
            if self.body.pos() != QPoint(self.pad,self.pad):
                self._frame_at(self._target,self._target,1.)
            self.setWindowOpacity(1.)
            self._target = None
        super().drag_start(event)

    def hideEvent(self, event):
        if self._travel:
            self._travel.stop()
        super().hideEvent(event)


class _ReviewPicture(VideoCanvas):
    """Still first, then RecordingSourcePicture inside the fitted screen."""
    def __init__(self,shell,parent,take):
        super().__init__(shell,parent)
        self.overlay = None
        self.composed = False
        self._screen = max(take.width,1), max(take.height,1)
        self._mirror = getattr(take,"camera_mirror",True)
        self._style = None
        self._aspect = 4/3
        if take.camera:
            from formats.styles import camera_style, native_camera
            from studio.scene_store import DEFAULT, by_id
            defaults = camera_style({},*self._screen)
            self._style = native_camera(defaults,*self._screen)
            scene = by_id(shell.settings,shell.settings.value(DEFAULT,""))
            if scene:
                # Only the camera fields of the selected scene apply here.
                # Do not load the background or touch an existing document.
                try:
                    overrides = {key:value for key,value in scene["style"].items()
                                 if key in defaults and (key!="camera_visible" or scene.get("version",1)>=2)}
                    self._style = native_camera(defaults | overrides,*self._screen)
                except (TypeError,ValueError,OverflowError):
                    # A damaged preset cannot make a newly recorded take inaccessible.
                    pass

    def placement(self):
        # CompositionSceneEvaluator.evaluateCamera with the original still
        # sample, screen zoom 1, and styleScale in source pixels, not 1080p.
        style = self._style
        if not style or style["isHidden"]:
            return None
        w,h = self._screen
        scale = min(self.width()/w,self.height()/h)
        w,h = w*scale,h*scale
        screen = QRectF((self.width()-w)/2,(self.height()-h)/2,w,h)
        if style["isFullscreen"]:
            return screen,screen,0.,0.
        base = min(w,h)
        aspect = {"横向":1.5,"纵向":.72,"原始比例":self._aspect}.get(style["shape"],1.)
        height = min(max(base*style["size"],72*max(.0001,scale)),base*1.2)
        width = height*max(.01,aspect)
        fit = min(1.,w*1.2/max(.0001,width),h*1.2/max(.0001,height))
        width,height = width*fit,height*fit
        border = style["borderWidth"]*max(.0001,scale)

        def dock(edge,extent,axis):
            margin = min(base*.035+border,max((edge-extent)/2,0))
            return margin+style["position"][axis]*(edge-extent-2*margin)

        frame = QRectF(screen.x()+dock(w,width,"x"),screen.y()+dock(h,height,"y"),width,height)
        radius = min(width,height)*(.5 if style["shape"]=="圆形" else style["roundness"]*.5)
        return screen,frame,radius,border

    def _draw_video(self,p,rect):
        super()._draw_video(p,rect)
        if not self.composed or self.overlay is None or self.overlay.isNull():
            return
        placement = self.placement()
        if placement is None:
            return
        screen,frame,radius,border = placement
        # CameraContentFill.layout includes one percent overscan. The worker
        # already cropped and mirrored the pixels, so reflect the focus too.
        w,h = self.overlay.width(),self.overlay.height()
        scale = max(frame.width()/w,frame.height()/h)*1.01*self._style["contentScale"]
        focus = self._style["contentPosition"]
        sw,sh = frame.width()/scale,frame.height()/scale
        src = QRectF((w-sw)*(1-focus["x"] if self._mirror else focus["x"]),(h-sh)*focus["y"],sw,sh)
        path = rounded_path(frame,radius)
        p.save()
        p.setClipRect(screen,Qt.ClipOperation.IntersectClip)
        p.setClipPath(path,Qt.ClipOperation.IntersectClip)
        p.drawImage(frame,self.overlay,src)
        if border>0:
            p.strokePath(path,QPen(QColor("#FFFFFF"),2*border))
        p.restore()


class _ReviewTitle(QAbstractButton):
    """RecordingCompletionCard.projectTitle, with middle truncation."""

    def paintEvent(self, event):
        color = self.window().c.secondary
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(color))
            fm = self.fontMetrics()
            visible = fm.elidedText(self.text(), Qt.TextElideMode.ElideMiddle, self.width()-17)
            p.drawText(self.rect(), LEFT, visible)
            glyph(p, "pencil", fm.horizontalAdvance(visible)+11, self.height()/2, 12, color)


class Review(_CompletionSurface):
    """The video player is the clock. Separate tracks resync after seeks and stalls."""
    def __init__(self, shell, result, position=0.):
        t, c = shell.t, shell.theme
        warnings = list(result.warnings or [])
        self.notice = "  ·  ".join(warnings)
        self.bottom = 277 + (64 if self.notice else 0)
        super().__init__(shell, 358, self.bottom+51, radius=18, title=t("录制完成", "Recording complete"))
        self.stroke_card = False
        self.setObjectName("recorder.review")
        self.setAccessibleIdentifier("dogsc.recording-completion")
        self.body.setAccessibleIdentifier("recording.completion.card")
        self.take = result
        self._primary_camera = not result.camera and getattr(result, "source_kind", "") == "camera"
        self.duration_ms = max(1, round(result.duration*1000))
        self._released = False
        self._want_play = False
        self._needs_reload = False
        self._drag_play = False
        self._last_position = min(self.duration_ms, max(0, round(position*1000)))
        self._pending_seek = {}
        self._applying_seek = False
        self._ended = False
        self._stepped_frame = None
        if 0 < position < result.duration:
            fps = max(1, result.fps)
            index = round(position * fps)
            if abs(position*fps-index) < .0001:
                # Frame 13 at 30 fps begins at 433.333 ms. Rounding down
                # would reopen the preceding frame when undoing a discard.
                self._stepped_frame = index
                self._last_position = min(self.duration_ms, ceil(index*1000/fps))
        self._seeking = self._transport = False
        self._volume = .8
        self.poster = None
        self.original_name = Path(result.screen).parent.parent.stem
        name = review_title(getattr(shell, "_review_title", None), self.original_name)
        self.close_button = _CompletionButton(c, icon="close", fn=lambda: self._finish("save"), parent=self.body,
                                   width=27, height=27, isize=13, name="review.close",
                                   tip=t("保存并关闭", "Save and close"))
        self.close_button.move(321, 12)
        self.close_button.icon_color = c.title
        self.appearance = AppearanceToggle(shell, "review.appearance", self.body)
        self.appearance.move(285, 10)
        self.name = _ReviewTitle(self.body)
        self.name.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name.setAccessibleIdentifier("recording.completion.name")
        self.name.clicked.connect(self._begin_name)
        self.name_field = QLineEdit(self.body)
        self.name_field.setAccessibleIdentifier("recording.completion.name.field")
        self.name_field.hide()
        self.name_field.installEventFilter(self)
        self.name_field.textEdited.connect(self._draft_name)
        self.name_field.editingFinished.connect(self.finish_name)
        self._header(name)
        shell.appearance_changed.connect(self._reink)
        self.canvas = _ReviewPicture(shell, self.body, result)
        self.canvas.setGeometry(10, 46, 338, 191)
        self.canvas.on_click = self.toggle_play
        self.canvas.setCursor(Qt.CursorShape.PointingHandCursor)
        self.canvas.setAccessibleName(t("录制画面预览", "Recording preview"))
        self.canvas.placeholder = "film"
        self.canvas.set_loading(True)
        self.play = _ReviewPlay(c, icon="play", fn=self.toggle_play, parent=self.body, width=30, height=30,
                                radius=15, isize=15, name="review.play", tip=t("播放", "Play"))
        self.play.icon_color = c.raised
        self.play.recorder_feedback()
        self.play.move(12, 242)
        self.metadata = label(f"{_clock(result.duration)} · {result.width} × {result.height}", c.secondary, 12,500)
        # The clock and size share the same monospaced digits in RecordedTakeReview.
        face = font(12,500,digits=True)
        self.metadata.setFont(face)
        advance = self.metadata.fontMetrics().horizontalAdvance(_clock(0))
        face.setStretch(round(100*35/max(1,advance)))
        # The 5-character clock occupies 35 pt. The original metadata line
        # with three-digit dimensions has an advance of 106 pt.
        self.metadata.setFont(measured_face(QFont(face),"00:00 · 000 × 000",106))
        measured_face(face,"00:00",35)
        self.metadata.setParent(self.body)
        self.metadata.setGeometry(52, 246, 294, 20)
        self.position_label = label("", c.secondary, 12,500)
        self.duration_label = label(_clock(self.take.duration), c.secondary, 12,500)
        self.position_label.setFont(face)
        self.duration_label.setFont(face)
        width = max(35,self.duration_label.fontMetrics().horizontalAdvance(self.duration_label.text()))
        for clock,x in ((self.position_label,52), (self.duration_label,346-width)):
            clock.setParent(self.body)
            clock.setGeometry(x,246,width,20)
            clock.setAlignment(CENTER)
        self.seek = QSlider(Qt.Orientation.Horizontal, self.body)
        set_name(self.seek, "review.position", t("播放位置", "Playback position"))
        self.seek.setToolTip(t("拖动定位", "Drag to seek"))
        self.seek.setGeometry(57+width, 249, 284-2*width, 14)
        self.seek.setRange(0, self.duration_ms)
        self._style_progress()
        self._show_transport(bool(self._last_position))
        self.seek.sliderPressed.connect(self._drag_start)
        self.seek.sliderMoved.connect(self._drag_seek)
        self.seek.sliderReleased.connect(self._drag_end)
        self.seek.actionTriggered.connect(self._action)
        self.seek.installEventFilter(self)
        self._update_time(self._last_position)
        self.warning = None
        if self.notice:
            self.warning = QPlainTextEdit(self.body)
            self.warning.setReadOnly(True)
            self.warning.setObjectName("review.notice")
            self.warning.setFont(font(12,400))
            self.warning.document().setDocumentMargin(0)
            self.warning.setPlainText(self.notice)
            self.warning.setGeometry(16,284,326,56)
            self._style_warning()
        self.trash = _CompletionButton(c, icon="trash", fn=lambda: self._finish("discard"), parent=self.body,
                            width=32, height=32, tip=t("移到废纸篓", "Move to Trash"),
                            name="review.trash", kind="quiet", isize=15, radius=7)
        self.trash.setEnabled(shell.owns_current_take())
        self.trash.move(10, self.bottom+9)
        self.again = _CompletionButton(c, fn=lambda: self._finish("again"), parent=self.body,
                            height=32, isize=14, size=12, padding=4, gap=6, radius=7,
                            name="review.again", tip=t("保留本次录制，再确认下一段的录制范围", "Save and record another take"))
        self.save = _CompletionButton(c, fn=lambda: self._finish("save"), parent=self.body,
                           height=32, isize=15, size=13, weight=600, radius=8,
                           name="review.save", kind="soft", tip=t("保存并关闭", "Save and close"))
        self.edit = _CompletionButton(c, fn=lambda: self._finish("edit"), parent=self.body,
                           height=32, size=13, weight=600, gap=6, radius=8,
                           trailing_size=12, leading=True, name="review.edit", kind="primary")
        self._footer()
        self.player = QMediaPlayer(self)
        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self._frame)
        self.player.setVideoSink(self.video_sink)
        self.player.positionChanged.connect(self._position)
        self.player.errorOccurred.connect(self._failed)
        self.players = [self.player]
        self.outputs = []
        self.camera_player = None
        self.camera_sink = None
        self._camera_busy = False
        self._camera_pending = None
        self._camera_epoch = 0
        tracks = [result.screen]
        for audio in (result.system_audio, result.microphone):
            if audio:
                node = QMediaPlayer(self)
                output = QAudioOutput(node)
                output.setVolume(self._volume)
                node.setAudioOutput(output)
                self.outputs.append(output)
                self.players.append(node)
                tracks.append(audio)
        if result.camera:
            self.camera_player = QMediaPlayer(self)
            self.camera_sink = QVideoSink(self)
            self.camera_sink.videoFrameChanged.connect(self._camera_frame)
            self.camera_player.setVideoSink(self.camera_sink)
            self.players.append(self.camera_player)
            tracks.append(result.camera)
            shell.jobs.run(lambda: first_frame(result.camera), self._camera_poster, catalogue=True)
        if self._last_position:
            self._pending_seek.update((node,self._last_position) for node in self.players)
        self._sources = [QUrl.fromLocalFile(str(path)) for path in tracks]
        self.player.durationChanged.connect(self._loaded)
        for node,url in zip(self.players,self._sources):
            node.mediaStatusChanged.connect(self._status)
            node.seekableChanged.connect(self._ready)
            node.setSource(url)
        primary_camera, size = self._primary_camera, self._camera_size()
        shell.jobs.run(lambda: _review_poster(result, primary_camera, size), self._poster, catalogue=True)
        self.sync = QTimer(self, interval=360)
        self.sync.timeout.connect(self._synchronize)
        self.sync.start()
        for control in self.body.findChildren(QAbstractButton):
            control.installEventFilter(self)
        if self.warning:
            self.warning.installEventFilter(self)

    def _style_progress(self):
        rail = "#383B40" if self.c.dark else "#DDDEDF"
        self.seek.setStyleSheet(
            f"QSlider::groove:horizontal {{height:3px;border-radius:1px;background:{rail};}}"
            f"QSlider::sub-page:horizontal {{background:{self.c.accent};border-radius:1px;}}"
            "QSlider::handle:horizontal {width:8px;height:8px;margin:-4px 0 -3px 0;"
            "background:white;border-radius:5px;border:1px solid rgba(24,28,36,40);}"
            "QSlider::handle:horizontal:focus {border-color:rgba(24,28,36,96);}")

    def _style_warning(self):
        if self.warning:
            self.warning.setStyleSheet(f"QPlainTextEdit{{background:transparent;padding:0;border:0;color:{self.c.secondary};}}")

    def _show_transport(self, enabled):
        # RecordedTakeReview opens on the poster and metadata. Playback or a
        # seek exposes the original progress row without changing card height.
        self._transport = enabled
        self.canvas.composed = enabled
        self.canvas.update()
        self.metadata.setVisible(not enabled)
        for item in (self.position_label,self.duration_label,self.seek):
            item.setVisible(enabled)

    def _header(self, name):
        self.title_x = 10 + 17 + 6
        heading = self.t("回看", "Review")
        self.heading = label(heading, self.c.title, 14, 600) if not hasattr(self, "heading") else self.heading
        self.heading.setParent(self.body)
        self.heading.setText(heading)
        self.heading.setFont(measured_face(font(14,600),heading,48 if heading=="Review" else None))
        self.heading.setFixedWidth({"Review":48,"回看":28}.get(
            heading,self.heading.fontMetrics().horizontalAdvance(heading)))
        self.heading.adjustSize()
        self.heading.move(self.title_x, 25-self.heading.height()//2)
        self.rule_x = self.title_x+self.heading.width()+6
        start = self.rule_x+7
        name_width = self.appearance.x() - 6 - start
        self.name.setGeometry(start, 12, name_width, 27)
        self.name.setFont(font(12,500))
        self.name.setText(name)
        self.name.setAccessibleName(self.t("重命名项目", "Rename Project"))
        self.name.setAccessibleDescription(name)
        self.name.setToolTip(self.t("点击重命名项目", "Click to Rename Project")+"\n"+name)
        self.name_field.setAccessibleName(self.t("项目名称", "Project Name"))
        self.name_field.setGeometry(start, 13, name_width, 24)
        self.name_field.setFont(font(12,500))
        self.name_field.setStyleSheet(
            f"QLineEdit,QLineEdit:focus {{background:{self.c.raised};color:{self.c.title};"
            f"padding:0 5px;border-radius:5px;border:1.5px solid {self.c.accent};}}")

    def _begin_name(self):
        if self._released or self.shell._handing_off:
            return
        self.name.hide()
        self.name_field.setText(self.name.text())
        self.name_field.show()
        self.name_field.setFocus()
        self.name_field.selectAll()

    def _draft_name(self, value):
        if not self._released and self.shell.review is self:
            self.shell._review_title = value

    def finish_name(self, cancel=False):
        if self.name_field.isHidden() or self._released:
            return
        title = self.name.text() if cancel else review_title(self.name_field.text(), self.original_name)
        self._draft_name(title)
        self.name_field.hide()
        self._header(title)
        self.name.show()

    def _reink(self):
        if self._released:
            return
        self.reink()
        self._header(self.name.text())
        for control, color in ((self.name, self.c.secondary), (self.heading, self.c.title),
                               (self.metadata, self.c.secondary), (self.position_label, self.c.secondary),
                               (self.duration_label, self.c.secondary)):
            control.setStyleSheet("color:"+color+";background:transparent")
        self.play.icon_color = self.c.raised
        self.close_button.icon_color = self.c.title
        self._style_progress()
        self._style_warning()
        self._footer()
        self.update()

    def _footer(self):
        # Swift's ViewThatFits sequence keeps the localized labels intact.
        again, save, edit = self.again, self.save, self.edit
        labels = self.t("再录一段", "Record Again"), self.t("保存项目", "Save Project"), self.t("进入剪辑台", "Open Editor")
        # RecordingCompletionWindow.actions(.labels) uses the original
        # English advances rather than dropping the two labels on reflow.
        advances={"Record Again":76,"Save Project":79,"Open Editor":75}
        for button, title in zip((again, save, edit), labels):
            button.setAccessibleName(title)
            size,weight=(12,500) if button is again else (13,600)
            button.setFont(measured_face(font(size,weight),title,advances.get(title)))
        for mode in ("full", "labels", "compact", "icons"):
            again.setText(labels[0] if mode in ("full", "labels") else "")
            again.icon_name = "" if mode == "labels" else "again"
            again.padding = 4 if again.text() else 9
            save.setText(labels[1] if mode != "icons" else "")
            save.icon_name = "check" if mode == "icons" else ""
            edit.setText(labels[2])
            edit.trailing = "right" if mode == "full" else ""
            save.padding = edit.padding = 9 if mode == "full" else 7
            a, b, d = (button.sizeHint().width() for button in (again, save, edit))
            if mode == "icons":
                b = 36
            if 32+a+b+d+20 <= 338:
                break
        for button, x, w in ((again, 46, a), (save, 344-b-d, b), (edit, 348-d, d)):
            button.setFixedWidth(w)
            button.move(x, self.bottom+9)

    @property
    def position(self):
        if self._stepped_frame is not None:
            return min(self.take.duration,self._stepped_frame/max(1,self.take.fps))
        return min(self.take.duration, max(0., self._last_position/1000))

    def _poster(self, frame, error):
        if self._released: return
        self.poster = frame
        if self.canvas.image is None and not self.canvas.message and not self._last_position:
            self.canvas.update_video(self.poster)

    def _frame(self, frame):
        if not self._released and not self._needs_reload and frame.isValid():
            if self._primary_camera:
                self._enqueue_camera(frame.toImage())
            else:
                self.canvas.update_video(frame.toImage())

    def _camera_frame(self, frame):
        if not self._released and not self._needs_reload and frame.isValid():
            self._enqueue_camera(frame.toImage())

    def _camera_poster(self, frame, error):
        if (not self._released and not self._camera_busy and self.canvas.overlay is None
                and not self._last_position and frame is not None):
            self._enqueue_camera(display_image(frame))

    def _camera_size(self):
        w, h = self.canvas.width(), self.canvas.height()
        placement = self.canvas.placement()
        if placement:
            w,h = placement[1].width(),placement[1].height()
        return max(w, h) * self.canvas.devicePixelRatioF()

    def _enqueue_camera(self, image):
        # A single recent frame may wait while the prior one is processed.
        # Never queue up a full-resolution frame for every playback tick.
        if image.isNull():
            return
        if not self._primary_camera:
            crop = getattr(self.take,"camera_crop",None) or (0,0,1,1)
            self.canvas._aspect = image.width()*crop[2]/max(1,image.height()*crop[3])
        if self._camera_busy:
            self._camera_pending = image
            return
        self._camera_busy = True
        epoch = self._camera_epoch
        size = self._camera_size()
        take = self.take

        def ready(result, error):
            if self._released:
                return
            self._camera_busy = False
            if epoch == self._camera_epoch and result is not None:
                if self._primary_camera:
                    self.canvas.update_video(result)
                else:
                    self.canvas.overlay = result
                    self.canvas.update()
            pending, self._camera_pending = self._camera_pending, None
            if pending is not None:
                self._enqueue_camera(pending)

        self.shell.jobs.run(lambda: review_camera_frame(image, take, size), ready, catalogue=True)

    def _ready(self,seekable):
        if seekable and not self._released:
            self._apply_seek(self.sender())

    def _apply_seek(self,node):
        # setPosition during LoadingMedia is discarded by Qt. Each track
        # becomes seekable independently, sometimes well after the main one.
        if node not in self._pending_seek or not node.isSeekable():
            return
        if node.mediaStatus() in (QMediaPlayer.MediaStatus.NoMedia,QMediaPlayer.MediaStatus.LoadingMedia):
            return
        position = self._pending_seek.pop(node)
        self._applying_seek = True
        try:
            if node is not self.player and self._want_play:
                position=max(position,self.player.position())
            # A stopped video player accepts the clock position but doesn't
            # decode a preview frame. Pausing requests one without playback.
            video = node in (self.player,self.camera_player)
            if video and node.playbackState()==QMediaPlayer.PlaybackState.StoppedState:
                node.pause()
            # Qt FFmpeg accepts a frame with endTime == requested position
            # when paused. Choose the inside of the new video frame at an
            # exact boundary, keeping both audio and the handoff time exact.
            index = position*self.take.fps/1000
            boundary = video and position>0 and abs(index-round(index))<1e-7
            decode = position+int(boundary)
            node.setPosition(min(decode,node.duration()-1) if node.duration()>0 else decode)
            if self._want_play and (node.duration()<=0 or position<node.duration()):
                node.play()
        finally:
            self._applying_seek = False

    def _status(self, status):
        if self._released: return
        node = self.sender()
        if status==QMediaPlayer.MediaStatus.InvalidMedia:
            self._pending_seek.pop(node,None)
            if node is self.player and not self._needs_reload:
                self._failed(node.error(),node.errorString())
            return
        if node in self._pending_seek:
            self._apply_seek(node)
        elif node is self.player and status == QMediaPlayer.MediaStatus.EndOfMedia and not self._applying_seek:
            self._ended = True
            self.set_playing(False)
            self._update_time(self.duration_ms)
        if node is self.player and status != QMediaPlayer.MediaStatus.EndOfMedia:
            self._loaded()

    def _failed(self, code, text):
        if not self._released:
            self._needs_reload = True
            self._camera_epoch += 1
            self._camera_pending = None
            self._pending_seek.clear()
            self.set_playing(False)
            self.canvas.set_loading(False)
            self.canvas.message = str(text)
            self.canvas.update()

    def _can_play(self):
        return (not self._needs_reload and self.player.duration()>0 and
                self.player.mediaStatus() not in (QMediaPlayer.MediaStatus.NoMedia,
                    QMediaPlayer.MediaStatus.LoadingMedia,QMediaPlayer.MediaStatus.InvalidMedia))

    def _loaded(self, *_):
        if not self._released and self.play.waiting and self._can_play():
            self.set_playing(True)

    def _restore_sources(self):
        if not self._needs_reload:
            return
        self._needs_reload = False
        self.canvas.message = ""
        self.canvas.update()
        if self._last_position:
            self._pending_seek.update((node,self._last_position) for node in self.players)
        for node,url in zip(self.players,self._sources):
            node.setSource(QUrl())
            node.setSource(url)

    def _position(self, value):
        if (self._want_play and not self._released and not self._seeking and not self._applying_seek
                and self.player not in self._pending_seek and not self._ended):
            self._stepped_frame = None
            self._update_time(value)

    def _update_time(self, value):
        self._last_position = value
        self.position_label.setText(_clock(value/1000))
        if not self.seek.isSliderDown():
            self.seek.setValue(value)

    def _synchronize(self):
        if not self._want_play or self._seeking or self._released: return
        if self.player in self._pending_seek:
            return
        current = self.player.position()
        stalled = self.player.mediaStatus()==QMediaPlayer.MediaStatus.StalledMedia
        for player in self.players[1:]:
            if player in self._pending_seek or player.duration() <= 0:
                continue
            if current >= player.duration():
                if player.isPlaying():
                    player.pause()
                    player.setPosition(player.duration()-1)
                continue
            if stalled and player.isPlaying():
                player.pause()
            if abs(player.position()-current)>max(55,round(1000/max(1,self.take.fps))):
                player.setPosition(current)
            if not stalled and self.player.isPlaying() and not player.isPlaying():
                player.play()

    def _change_volume(self, value):
        self._volume = max(0.,min(1.,value/100))
        for output in self.outputs:
            output.setVolume(self._volume)

    def toggle_mute(self):
        if self._volume > 0:
            self._last_volume = self._volume
            self._change_volume(0)
        else:
            self._change_volume(100*getattr(self, "_last_volume", .8))

    def _freeze_frame(self):
        # The sink may have presented another frame since positionChanged.
        # Preserve that frame on pause, track alignment and editor handoff.
        if self._ended or self._seeking or self._applying_seek or self.player in self._pending_seek:
            return
        frame = self.video_sink.videoFrame()
        if not frame.isValid() or frame.startTime() < 0:
            return
        fps = max(1,self.take.fps)
        pts = frame.startTime()/1e6
        if abs(pts*1000-self._last_position) > max(100,2000/fps):
            return  # A seek is waiting for a new image.
        index = round(pts*fps)
        if abs(pts*fps-index) > .0001:
            return
        self._stepped_frame = index
        self._update_time(min(self.duration_ms,ceil(index*1000/fps)))
        for node in self.players[1:]:
            if node is self.camera_player:
                image = self.camera_sink.videoFrame()
                if image.isValid() and image.startTime()==frame.startTime():
                    continue
            elif abs(node.position()-self._last_position)<2:
                continue
            self._pending_seek[node] = self._last_position
            self._apply_seek(node)

    def set_playing(self, play):
        if self._released: return
        if play and not self._can_play():
            self.play.set_waiting(True)
            self.play.setAccessibleName(self.t("取消","Cancel"))
            self.play.setToolTip(self.play.accessibleName())
            self._restore_sources()
            return
        self.play.set_waiting(False)
        pausing = self._want_play and not play
        self._want_play = play
        if play:
            self._stepped_frame = None
        if play and not self._transport:
            self._show_transport(True)
        if play and self._last_position >= self.duration_ms - 15:
            self.seek_to(0)
        for player in self.players:
            if play:
                if player in self._pending_seek:
                    self._apply_seek(player)
                elif player is self.player or not player.duration() or self._last_position<player.duration():
                    player.play()
            elif player.isPlaying() and player.mediaStatus()!=QMediaPlayer.MediaStatus.EndOfMedia:
                player.pause()
        if pausing:
            self._freeze_frame()
        self.play.icon_name = "pause" if play else "play"
        desc = self.t("暂停", "Pause") if play else self.t("播放", "Play")
        self.play.setToolTip(desc)
        self.play.setAccessibleName(desc)
        self.play.update()

    def toggle_play(self):
        if self.play.waiting:
            self.set_playing(False)
            self._needs_reload = True
            self._camera_epoch += 1
            self._camera_pending = None
            self._pending_seek.clear()
            for node in self.players:
                node.setSource(QUrl())
            return
        self.set_playing(not self._want_play)

    def _drag_start(self):
        self._drag_play = self._want_play
        self.set_playing(False)
        self._seeking = True

    def _drag_seek(self, value):
        self.seek_to(value)

    def _drag_end(self):
        self.seek_to(self.seek.sliderPosition())
        self._seeking = False
        if self._drag_play:
            self.set_playing(True)

    def _action(self, action):
        if not self.seek.isSliderDown():
            self.seek_to(self.seek.sliderPosition())

    def eventFilter(self, obj, ev):
        if obj is self.name_field:
            if ev.type() == QEvent.Type.KeyPress and ev.key() in (
                    Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.finish_name(cancel=ev.key() == Qt.Key.Key_Escape)
                self.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
            if ev.type() == QEvent.Type.FocusOut:
                self.finish_name()
            return False
        if ev.type() == QEvent.Type.MouseButtonPress:
            self.finish_name()
        if obj is self.seek:
            if ev.type()==QEvent.Type.MouseButtonPress and ev.button()==Qt.MouseButton.LeftButton:
                self.seek.setSliderDown(True)
            if ev.type() in (QEvent.Type.MouseButtonPress,QEvent.Type.MouseMove) and self.seek.isSliderDown():
                f = max(0.,min(1.,(ev.position().x()-5)/max(1,self.seek.width()-10)))
                self.seek.setSliderPosition(round(self.duration_ms*f))
                return True
            if ev.type()==QEvent.Type.MouseButtonRelease and self.seek.isSliderDown():
                self.seek.setSliderDown(False)
                return True
        return super().eventFilter(obj, ev)

    def seek_to(self, value, *,frame=None):
        if self._released: return
        if not self._transport: self._show_transport(True)
        self._ended = False
        self._stepped_frame = frame
        self._camera_epoch += 1
        self._camera_pending = None
        value = max(0, min(int(value), self.duration_ms))
        self._restore_sources()
        for node in self.players:
            self._pending_seek[node]=value
            self._apply_seek(node)
        self._update_time(value)

    def release(self):
        if self._released: return
        self._released = True
        self.play.set_waiting(False)
        self._pending_seek.clear()
        self._camera_pending = None
        self.sync.stop()
        for node in self.players:
            node.stop()
            node.setSource(QUrl())
        self.players.clear()
        self.outputs.clear()

    def _finish(self, action):
        # Deferred Qt input can outlive a review, even after an immediate Undo.
        if self._released or self.shell.review is not self:
            return
        self.finish_name()
        if action == "discard":
            self.shell.request_discard()
        else:
            self.shell.complete(action)

    def closeEvent(self, ev):
        ev.ignore()
        self._finish("save")

    def keyPressEvent(self, ev):
        if self._released:
            return
        if _escape(ev): self._finish("save")
        elif ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier |
                               Qt.KeyboardModifier.MetaModifier | Qt.KeyboardModifier.ShiftModifier):
            super().keyPressEvent(ev)
        elif key_press(ev, Qt.Key.Key_Space): self.toggle_play()
        elif key_press(ev, Qt.Key.Key_Return, Qt.Key.Key_Enter): self._finish("edit")
        elif self.outputs and key_press(ev,Qt.Key.Key_M,Qt.Key.Key_VolumeMute): self.toggle_mute()
        elif self.outputs and ev.key() in (Qt.Key.Key_Up,Qt.Key.Key_Down):
            self._change_volume(self._volume*100 + (5 if ev.key()==Qt.Key.Key_Up else -5))
        elif ev.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            direction = 1 if ev.key() == Qt.Key.Key_Right else -1
            fps=max(1,self.take.fps)
            frame=int(self._last_position*fps/1000) if self._stepped_frame is None else self._stepped_frame
            frame=min(ceil(self.take.duration*fps),max(0,frame+direction))
            self.seek_to(ceil(frame*1000/fps),frame=frame)
        else: super().keyPressEvent(ev)

    def mousePressEvent(self, ev):
        self.finish_name()
        self.drag_start(ev)
    def mouseMoveEvent(self, ev): self.drag_move(ev)
    def mouseReleaseEvent(self, ev): self.drag_end(ev)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        p.translate(self.body.pos())
        dog_mark(p, 10, 16.5, 17, self.c)
        p.fillRect(self.rule_x, 18, 1, 13, QColor(self.c.divider))
        p.fillRect(10, self.bottom, 338, 1, QColor(self.c.divider))
        p.end()


class Notice(_CompletionSurface):
    """CompletionCountdown drains continuously. Other notices pause on hover."""
    def __init__(self, shell, title, detail, *, action_text="", action=None, seconds=3,
                 timeout=None, width=288, completion=False, poster=None, dimmed=False):
        super().__init__(shell, width, 48 if completion else 58, radius=18 if completion else 14)
        self.completion, self.poster, self.dimmed = completion, poster, dimmed
        self.stroke_card = not completion
        self.setObjectName("recorder.notice")
        self.action, self.expired = action, timeout
        self.seconds = seconds
        self.remaining = seconds
        self.started = monotonic()
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._step)
        if completion:
            self.button = _CompletionButton(self.c, action_text, fn=self._trigger, parent=self.body,
                                 height=30,kind="soft",size=13,weight=600,radius=8,padding=12,
                                 name="recorder.notice.action")
            self.button.installEventFilter(self)
            minimum = 58 if self.c.language=="en" else 50
            self.button.setFixedWidth(max(minimum,self.button.sizeHint().width()))
            self.button.move(width-6-self.button.width(),9)
            length = self.button.x()-86
            self.status = label(title,self.c.title,14,600)
            self.status.setFont(_strip_face(14,600,.10 if self.c.language=="en" else .15))
            self.status.setParent(self.body)
            self.status.setGeometry(72,8,length,17)
            note = label("",self.c.mark,12,400)
            note.setFont(_strip_face(12,400,.20))
            note.setParent(self.body)
            note.setGeometry(72,25,length,15)
        else:
            self.status = label(title, self.c.title, 13, 600)
            self.status.setParent(self.body)
            length = width-(96 if action else 30)
            self.status.setGeometry(15, 8, length, 19)
            note = label("", self.c.secondary, 11, 400)
            note.setParent(self.body)
            note.setGeometry(15, 28, length, 18)
            if action:
                self.button = Action(self.c, action_text, fn=self._trigger, parent=self.body,
                                     width=66, height=30, kind="soft", size=12, name="recorder.notice.action")
                self.button.move(width-77, 13)
        note.setText(note.fontMetrics().elidedText(detail,Qt.TextElideMode.ElideMiddle,length))
        note.setToolTip(detail)
        self.timer.start()

    def _step(self):
        if self._closing or self.shell.notice is not self:
            return
        now = monotonic()
        if self.completion or not self.underMouse():
            self.remaining -= now-self.started
        self.started = now
        if self.remaining <= 0.:
            self.timer.stop()
            callback = self.expired
            self.shell.clear_notice(animated=self.completion)
            if callback:
                callback()
        else:
            self.update()

    def _trigger(self):
        if self._closing or self.shell.notice is not self:
            return
        self.timer.stop()
        action = self.action
        if not (self.completion and self.dimmed and action):
            self.shell.clear_notice(animated=self.completion)
        if action:
            action()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        p.translate(self.body.pos())
        fraction = max(0,self.remaining/self.seconds)
        if self.completion:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setClipPath(rounded_path(QRectF(self.body.rect()),18))
            p.fillRect(QRectF(0,self.body.height()-2,self.body.width()*fraction,2),ink(self.c.mark,.5))
            p.setOpacity(.5 if self.dimmed else 1.)
            r = QRectF(10,10,52,29)
            path = rounded_path(r,4)
            p.setClipPath(path)
            p.fillPath(path,ink(self.c.title,.058))
            draw_media(p,self.poster,r,fill=True)
            # SwiftUI's strokeBorder sits inside the thumbnail and uses the
            # translucent hairline, including over opaque video pixels.
            p.strokePath(rounded_path(r.adjusted(.5,.5,-.5,-.5),3.5),QPen(ink(self.c.title,.10),1))
        else:
            p.fillRect(QRectF(15,55,(self.body.width()-30)*fraction,2),ink(self.c.accent,.55))
        p.end()

    def keyPressEvent(self,ev):
        if self._closing or self.shell.notice is not self:
            return
        if self.completion and self.dimmed and (
                _escape(ev) or
                (key_press(ev,Qt.Key.Key_Z) and ev.modifiers()==Qt.KeyboardModifier.ControlModifier)):
            self._trigger()
        elif self.completion and _escape(ev):
            self.shell.clear_notice(animated=True)
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        ev.ignore()
        if self.completion and self.dimmed:
            self._trigger()
            return
        self.remaining = 0.
        self._step()
