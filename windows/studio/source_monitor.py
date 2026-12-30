"""Source transport over the programme monitor, as in EditorMediaCard.

The programme's canvas, decoder, playhead, output and cache are never rebound.
The caller supplies a tile sharing its excerpt with the source bin.
"""
from __future__ import annotations

from math import ceil, floor

from PySide6.QtCore import QEvent, QObject, QRectF, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QKeySequence, QPainter
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QComboBox, QGraphicsDropShadowEffect,
                               QLabel, QLineEdit, QPlainTextEdit, QTextEdit, QWidget)

from ui_motion import Motion
from .button_surfaces import draw_plate, install
from .document import clamp
from .measured_text import LineLabel, _run, draw_line, measured_line
from .monitor import ProgrammeProgress
from .sound_library import Waveform, excerpt
from .theme import button, glyph, icon, ink, line, symbol, tool, tr
from .title_library import transport_time


class _Clock(LineLabel):
    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setPen(QColor(self.tone))
            draw_line(p, QRectF(self.rect()), self.text(), self.point_size, self.weight, mono=True)


class _TransportSurface(QObject):
    """EditorMonitorBarButtonSurface and EditorMonitorPlayButtonStyle."""

    def __init__(self, widget, *, disc=False):
        super().__init__(widget)
        self.disc = disc
        self.motion = Motion(widget, "micro", lambda _: widget.update())
        if disc:
            widget.pressed.connect(lambda: self.motion.play(1.))
            widget.released.connect(lambda: self.motion.play(0.))
        widget.installEventFilter(self)

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind == QEvent.Type.Paint:
            with QPainter(widget) as p:
                if self.disc:
                    self.paint_disc(p, widget)
                else:
                    self.paint_button(p, widget)
            return True
        if kind in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self.motion.play(0., start=0.)
        elif not self.disc and kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.motion.play(float(widget.isEnabled() and kind == QEvent.Type.Enter))
        return False

    def paint_disc(self, p, widget):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not widget.isEnabled():
            p.setOpacity(.48)
        size = 1. - .06 * self.motion.current
        p.translate(18, 18)
        p.scale(size, size)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ink.title))
        p.drawEllipse(QRectF(-18, -18, 36, 36))
        glyph(p, widget.property("glyph"), QRectF(-9, -9, 18, 18), ink.sheet)

    def paint_button(self, p, widget):
        lit = 1. if widget.isChecked() else clamp(self.motion.current, 0., 1.)
        draw_plate(p, widget, "toolbarWide", lit * .045 / .07, widget.isDown(), radius=8)
        if widget.property("glyph"):
            glyph(p, widget.property("glyph"), QRectF(7, 7, 16, 16), ink.focus if widget.isChecked() else ink.body)
        else:
            a, b = QColor(ink.secondary).getRgb(), QColor(ink.title).getRgb()
            p.setPen(QColor(*(round(x + (y - x) * lit) for x, y in zip(a, b))))
            draw_line(p, QRectF(widget.rect()), widget.text(), 13, 500, Qt.AlignmentFlag.AlignCenter)


class _Thumb(QWidget):
    """A sibling of the hit area so the ends of the rail don't clip the disc."""

    def __init__(self, owner):
        super().__init__(owner)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(11, 11)
        self.shadow = QGraphicsDropShadowEffect(self)
        self.shadow.setColor(QColor(0, 0, 0, 77))
        self.setGraphicsEffect(self.shadow)
        self.dot = QRectF(1, 1, 9, 9)

    def place(self, x, y):
        ratio = self.devicePixelRatioF()
        self.shadow.setBlurRadius(2 * ratio)
        self.shadow.setOffset(0, .5 * ratio)
        left, top = floor(x) - 5, floor(y) - 5
        self.dot.moveTo(x - left - 4.5, y - top - 4.5)
        self.move(left, top)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(Qt.GlobalColor.white)
            p.drawEllipse(self.dot)


class SourceProgress(ProgrammeProgress):
    """EditorAssetPreviewProgress shares seeking, not the programme's rail."""

    def __init__(self, owner):
        super().__init__()
        self.setParent(owner)
        self.setFixedHeight(14)
        self.owner = owner
        self.setAccessibleName(tr("播放位置"))
        self.setToolTip(tr("拖动定位"))
        self.thumb = _Thumb(owner)
        self.current = 0.
        self.span = None
        self.valueChanged.connect(lambda v: owner.seek(v * owner.tile.duration / self.maximum()))

    def _x(self, point):
        return self.width() * clamp(point / max(.001, self.owner.tile.duration), 0., 1.)

    def _top(self, height):
        ratio = self.devicePixelRatioF()
        return floor((self.height() - height) * ratio / 2 + .5) / ratio

    def sync(self, t, marks):
        self.current, self.span = t, marks
        duration = max(.001, self.owner.tile.duration)
        with QSignalBlocker(self):
            self.setSingleStep(max(1, round(self.maximum() / duration)))
            self.setValue(round(self.maximum() * t / duration))
        self.thumb.place(self.x() + self._x(t), self.y() + self._top(9) + 4.5)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)

            def capsule(x, width, height, color, opacity=1.):
                if width <= 0:
                    return
                radius = min(width, height) / 2
                shade = QColor(color)
                shade.setAlphaF(opacity)
                p.setBrush(shade)
                p.drawRoundedRect(QRectF(x, self._top(height), width, height), radius, radius)

            capsule(0., self.width(), 3, ink.title, .14)
            if self.span:
                start, end = map(self._x, self.span)
                capsule(start, max(end - start, 2.), 9, ink.action, .3)
            capsule(0., self._x(self.current), 3, ink.action)
            for mark in self.owner.endpoints:
                if mark is not None:
                    capsule(self._x(mark) - 1, 2, 11, "white", .9)


class SourceMonitor(QWidget):
    """Shared EditorAssetPreviewControls. All clocks are seconds."""

    def __init__(self, monitor, tile):
        super().__init__(monitor)
        self.monitor = monitor
        self.tile = tile
        self.shelf = tile.shelf
        self.bin_view = getattr(tile, "view", None)
        self._stored = tile.span(tile.path)
        self.endpoints = self._stored or (None, None)
        self.closed = False
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tile.title)
        self.black = QWidget(self)
        self.black.setStyleSheet("background:black;")
        self.black.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.wave = self._surface(tile)
        self.hint = QLabel(self.black)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setStyleSheet("background:transparent;color:white;font-size:11px;")
        self.progress = SourceProgress(self)
        self.clock = _Clock(transport_time(tile.position), 14, 500, ink.title)
        self.length = _Clock("/ " + transport_time(tile.display_duration), 14, 500, ink.secondary)
        self.divider = line(True)
        self.clear_divider = line(True)
        self.eye = QLabel()
        self.eye.setPixmap(icon("eye", 14, ink.secondary).pixmap(14, 14))
        self.name = LineLabel("", 13, 500, ink.secondary)
        self.name.setToolTip(tile.title)
        self.mark_in = button("入点", lambda: self.mark(True))
        self.mark_out = button("出点", lambda: self.mark(False))
        self.mark_in.setToolTip(tr("设为入点（I）"))
        self.mark_out.setToolTip(tr("设为出点（O）"))
        self.play = tool("play", "播放", self.toggle, 36, 18, ink.sheet)
        self.play.setObjectName("playButton")
        self.play.setEnabled(tile.duration > 0)
        self.loop = tool("repeatPlayback", "循环播放", None, 30, 16, check=True)
        self.duration = _Clock("", 12, 500, ink.focus)
        self.clear = tool("close", "清除入出点", lambda: self.mark(None), 26, 13)
        self.clear.setFixedSize(26, 28)
        self.clear.setStyleSheet("background:transparent;border:none;padding:0;")
        install(self.clear, "toolbar")
        self.return_button = button("返回成片", self.dismiss)
        self.return_button.setToolTip(tr("返回成片（Esc，或点击画布外的空白处、时间线）"))
        for w in (self.mark_in, self.mark_out, self.return_button, self.loop, self.play):
            w._transport = _TransportSurface(w, disc=w is self.play)
        self.bar = [self.clock, self.length, self.divider, self.eye, self.name, self.mark_in, self.play,
                    self.mark_out, self.loop, self.duration, self.clear, self.clear_divider, self.return_button]
        for widget in self.bar:
            widget.setParent(self)
        self._marked = None
        self._playing = None
        self._hint_time = None
        self.transport = getattr(tile, "kind", "") != "image"
        self.setGeometry(monitor.rect())
        self.show()
        self.raise_()
        # Enter, I/O and selection commands continue to belong to the bin.
        (self.bin_view if self.bin_view is not None else self).setFocus()
        self.arrange()
        self.sync()
        monitor.playState.connect(self._programme)
        QApplication.instance().installEventFilter(self)

    def _surface(self, tile):
        wave = Waveform(tile, monitored=True, parent=self.black)
        wave.samples = tile.wave.samples
        return wave

    def _programme(self, playing):
        if playing:
            self.dismiss()

    def dismiss(self):
        if self.closed:
            return
        self.closed = True
        QApplication.instance().removeEventFilter(self)
        self.monitor.playState.disconnect(self._programme)
        self.shelf.preview_view = None
        self.shelf.stop()
        self.hide()
        self.deleteLater()

    def eventFilter(self, obj, event):
        if self.closed:
            return False
        kind = event.type()
        if obj is self.monitor and kind == QEvent.Type.Resize:
            self.setGeometry(self.monitor.rect())
            QTimer.singleShot(0, self, self.arrange)
        if obj is self.play and kind == QEvent.Type.ToolTip:
            self._play_tip()
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if not isinstance(obj, QWidget) or obj.window() != self.window():
            return False
        if kind == QEvent.Type.MouseButtonPress:
            timeline = getattr(self.window(), "timeline", None)
            if obj is self or (timeline is not None and (obj is timeline or timeline.isAncestorOf(obj))):
                self.dismiss()
            return False
        if isinstance(obj, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QComboBox)):
            return False
        key = event.key()
        keys = getattr(self.window(), "_shortcuts", {"Space": "play"})
        play = keys.get(QKeySequence(event.keyCombination()).toString()) == "play"
        if not play:
            if event.modifiers() != Qt.KeyboardModifier.NoModifier:
                return False
            owner = self.bin_view if self.bin_view is not None else self
            if key != Qt.Key.Key_Escape and not (key in (Qt.Key.Key_I, Qt.Key.Key_O) and
                    (obj is self or obj is owner or owner.isAncestorOf(obj))):
                return False
        event.accept()
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            if key == Qt.Key.Key_Escape:
                self.dismiss()
            elif not self.transport:
                return True
            elif play:
                self.setFocus()
                self.toggle()
            else:
                self.mark(key == Qt.Key.Key_I)
        return True

    def toggle(self):
        self.shelf.audition(self.tile)

    def _play_tip(self):
        from .shortcut_sheet import _pretty
        keys = getattr(self.window(), "_shortcuts", {"Space": "play"})
        key = next((seq for seq, action in keys.items() if action == "play"), "")
        self.play.setToolTip(tr("暂停（%@）" if self.tile.playing else "播放（%@）").replace("%@", _pretty(key)))

    def seek(self, point):
        tile = self.tile
        point = clamp(point, 0., tile.duration)
        tile.position = point
        if tile is self.shelf.current:
            target = round(point * 1000)
            if self.shelf._seeking is not None:
                self.shelf._seeking = target
            else:
                self.shelf.player.setPosition(target)
        tile.sync_time()
        tile.wave.update()

    def _range(self):
        """A tick can be present even when its span isn't insertable yet."""
        a, b = self.endpoints
        if a is None and b is None:
            return None
        start, end = a or 0., self.tile.duration if b is None else b
        return (start, end) if end - start >= .05 - 1.e-8 else None

    def mark(self, leading):
        time = self.tile.position
        a, b = self.endpoints
        if leading is None:
            self.endpoints = (None, None)
        elif leading:
            self.endpoints = (time, b if b is not None and b > time else None)
        else:
            self.endpoints = (a if a is not None and a < time else None, time)
        self._stored = excerpt(self._range(), self.tile.duration)
        self.tile.select(self._stored, monitor=True)

    def _fit_surface(self, area):
        w, h = area.width(), area.height()
        gutter = min(40, w // 6)
        self.wave.setGeometry(gutter, (h - 131) // 2, max(1, w - gutter * 2), 132)
        self.hint.setGeometry(gutter, h // 2 + 70, max(1, w - 2 * gutter), 18)

    def arrange(self):
        if self.closed:
            return
        canvas = self.monitor.canvas
        area = canvas.geometry()
        # The asset overlay occupies the programme frame. The source is
        # aspect-fitted *inside* it, including in portrait and square projects.
        self.black.setGeometry(canvas.rect_for_frame().toRect().translated(area.topLeft()))
        self._fit_surface(self.black.rect())
        self.progress.setGeometry(area.x(), self.monitor.slider.y(), area.width(), 14)
        sy = self.progress.y() + 38
        left, width = area.x(), area.width()
        right = left + width
        stacked = width < 940 and not getattr(self.monitor, "_focused", False)
        by = sy + 44 if stacked and self.transport else sy
        marks = self._range()
        self._marked = marked = marks is not None
        self.progress.sync(self.tile.position, marks)
        self._show_duration(marks)
        self._digits = len(self.clock.text())
        advance = measured_line("0", 14, True, 500)[1]
        cw = ceil(self._digits * advance)
        length = ceil(len(self.length.text()) * advance)
        self.clock.setGeometry(left, sy - 8, cw, 17)
        self.length.setVisible(width >= 500)
        self.length.setGeometry(left + cw + 4, sy - 8, length, 17)
        clock_end = left + cw + (4 + length if width >= 500 else 0)
        self.divider.setGeometry(clock_end + 12, sy - 8, 1, 16)
        self.divider.setVisible(not stacked)

        # EditorAssetPreviewControls.actions and its 13-pt divider (incl. padding).
        def text_width(widget):
            return 18 + ceil(_run(widget.text(), 13, 500)[-1])

        rw = min(width, text_width(self.return_button))
        self.return_button.setGeometry(right - rw, by - 15, rw, 30)
        x = right - rw
        if marked:
            self.clear_divider.setGeometry(x - 11, by - 8, 1, 16)
            self.clear.move(x - 47, by - 14)
            x -= 51
            mw = ceil(_run(self.duration.text(), 12, 500, True)[-1])
            self.duration.setGeometry(x - mw, by - 7, mw, 15)
            x -= mw
        self.clear.setVisible(marked)
        self.clear_divider.setVisible(marked)
        self.duration.setVisible(marked and x >= left)
        repeat_x = right - 30 if stacked else x - 36
        self.loop.move(repeat_x, sy - 15)
        self.loop.setVisible(True)

        # EditorMonitorBarLayout keeps playback physically centred until one
        # of the adjacent groups needs its 12-pt clearance.
        wi, wo = text_width(self.mark_in), text_width(self.mark_out)
        total = wi + wo + 48
        name_start = left + 7 if stacked else clock_end + 32
        name_end = x - 6 if stacked else clock_end + 25 + min(254, max(100, width / 2 - 270))
        leading = clock_end if stacked else name_end
        tx = floor(min(max(left + (width - total) / 2, leading + 12), repeat_x - 12 - total) + .5)
        self.mark_in.setGeometry(tx, sy - 15, wi, 30)
        self.play.move(tx + wi + 6, sy - 18)
        self.mark_out.setGeometry(tx + wi + 48, sy - 15, wo, 30)
        if not self.transport:
            for widget in (self.progress, self.progress.thumb, *self.bar):
                widget.setVisible(widget is self.eye or widget is self.name or widget is self.return_button)
            name_start, name_end = left + 7, x - 6
        name_width = min(220, max(0, int(name_end) - name_start - 27))
        self.eye.setVisible(name_width > 0)
        self.name.setVisible(name_width > 0)
        self.eye.setGeometry(name_start, by - 7, 14, 14)
        self.name.setGeometry(name_start + 20, by - 8, name_width, 16)
        text = tr("正在预览：%@").replace("%@", self.tile.title)
        _, scale, metrics, _, _, _ = _run(text, 13, 500)
        self.name.setText(metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, name_width * scale))

    def _show_duration(self, marks):
        if marks:
            length = transport_time(marks[1] - marks[0])
            title = tr("选区 %@").replace("%@", length)
            self.duration.setAccessibleName(title)
            self.duration.setText(title if self.progress.width() >= 500 else length)

    def sync(self):
        if self.closed:
            return
        tile = self.tile
        stored = tile.span(tile.path)
        if stored != self._stored:
            self.endpoints = stored or (None, None)
            self._stored = stored
        marks = self._range()
        self.clock.setText(transport_time(min(tile.position, tile.display_duration)))
        total = "/ " + transport_time(tile.display_duration)
        if (marks is not None) != self._marked or self._digits != len(self.clock.text()) or self.length.text() != total:
            self.length.setText(total)
            self.arrange()
        else:
            self._show_duration(marks)
            self.progress.sync(tile.position, marks)
        if tile.playing != self._playing:
            self._playing = tile.playing
            symbol(self.play, "pause" if tile.playing else "play", ink.sheet)
            self.play.setAccessibleName(tr("暂停" if tile.playing else "播放"))
            self._play_tip()
        self.wave.update()

    def hint_time(self, point):
        self.hint.setVisible(point is not None and not self.tile.playing)
        if point is not None:
            self.hint.setText(self.tile.display_time(point))

