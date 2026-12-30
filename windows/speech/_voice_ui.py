"""EditorVoiceoverControls and the native editor's popover outline."""
from __future__ import annotations

from math import isfinite
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic

from PySide6.QtCore import QPoint, QRectF, QSize, QSizeF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QDialog, QLabel, QMenu, QSizePolicy, QWidget

from capture import list_microphones
from studio.theme import col, font, icon, ink, row, tr
from ui_popups import POPOVER_FLAGS, prepare_menu

from .voice import UNAVAILABLE


def timecode(seconds):
    value = max(0., seconds) if isfinite(seconds) else 0.
    return f"{int(value)//60:02}:{value%60:05.2f}"


def _alpha(color, opacity):
    color = QColor(color)
    color.setAlphaF(opacity)
    return color


def _identify(widget, name):
    label = "editor.timeline.voiceover." + name
    widget.setObjectName(label)
    if hasattr(widget, "setAccessibleIdentifier"):
        widget.setAccessibleIdentifier(label)


def _label(text, size, weight=400, color="", mono=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setFont(font(size, mono=mono))
    widget.setStyleSheet(
        f'font-size:{size}px; font-weight:{weight}; '
        f'color:{color or ink.title}; background:transparent; border:none;')
    return widget


def _focus(painter, widget):
    if widget.hasFocus() and widget.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(_alpha(ink.focus, .65), 1.5))
        painter.drawRoundedRect(QRectF(widget.rect()).adjusted(1, 1, -1, -1), 8, 8)


class _Action(QAbstractButton):
    """The common ghost and primary buttons, including the start/stop marks."""
    def __init__(self, text, callback, mark=None):
        super().__init__()
        self.mark = mark
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setText(text)
        self.clicked.connect(callback)
        if mark:
            _identify(self, mark)

    def _font(self):
        family = font(12, bool(self.mark))
        if not self.mark:
            family.setWeight(QFont.Weight.Medium)
        return family

    def sizeHint(self):
        width = QFontMetricsF(self._font()).horizontalAdvance(self.text())
        return QSize(round(width + (40 if self.mark == "start" else 41 if self.mark else 20)),
                     30 if self.mark == "start" else 28)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self._font())
        if not self.isEnabled():
            p.setOpacity(.4 if self.mark else .44)
        hovered = self.underMouse() and self.isEnabled()
        rect = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        if self.mark:
            p.setBrush(QColor(ink.action))
            p.drawRoundedRect(rect, 9, 9)
            dim = .18 if self.isDown() else .12 if hovered else 0
            pen = QColor(ink.inverse)
            side = 8 if self.mark == "start" else 9
            mark = QRectF(13., (rect.height()-side)/2, side, side)
            p.setBrush(pen)
            if self.mark == "start":
                p.drawEllipse(mark)
            else:
                p.drawRoundedRect(mark, 2, 2)
            text_rect = rect.adjusted(13+side+6, 0, -12, 0)
        else:
            p.setBrush(_alpha(ink.title, .10 if self.isDown() else .055 if hovered else 0.))
            p.drawRoundedRect(rect, 9, 9)
            text_rect = rect
            pen = _alpha(ink.title, 1. if hovered else .82)
            dim = 0
        p.setPen(pen)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, self.text())
        if dim:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha("#000000", dim))
            p.drawRoundedRect(rect, 9, 9)
        _focus(p, self)
        p.end()


class _Microphone(QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(30)
        self.setAccessibleName(tr("麦克风"))
        _identify(self, "input")

    def sizeHint(self):
        return QSize(50, 30)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(ink.title, .09 if self.underMouse() else .05))
        p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        p.setPen(QColor(ink.title))
        p.setFont(font(13))
        area = self.rect().adjusted(10, 0, -27, 0)
        title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, area.width())
        p.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title)
        icon("chevronDown", 11, ink.secondary).paint(p, self.width()-21, 10, 11, 11)
        _focus(p, self)
        p.end()


def _catalogue(results):
    # No capture stream is opened by device enumeration.
    try:
        result = list_microphones()
    except Exception:
        result = []
    results.put(result)


class VoiceoverSetup(QDialog):
    """300-point popover. A per-editor override never changes the recording bar."""
    def __init__(self, editor, position, duration, settings):
        super().__init__(editor, POPOVER_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("QDialog {background: transparent; border:none;}")
        self.setWindowTitle(tr("录制旁白"))
        self.setFixedWidth(300)
        self.editor, self.settings = editor, settings
        self.anchor = getattr(editor, "buttons", {}).get("voice")
        self.arrow_top, self.arrow_x = True, 150.
        self.has_room = duration - position >= .25
        self.choice = getattr(editor, "_voice_input", None)  # None follows the bar, "" follows Windows.
        self.inputs = None
        self._results = SimpleQueue()
        self._loading = False
        self._next = 0.
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._refresh)

        body = col(self, (16, 26, 16, 16), 12)
        title = row(gap=8)
        mic = QLabel()
        mic.setFixedSize(16, 16)
        mic.setPixmap(icon("microphone", 16, ink.focus).pixmap(QSize(16,16), self.devicePixelRatioF()))
        title.addWidget(mic)
        heading = _label(tr("录制旁白"), 14, 600)
        heading.setFixedHeight(17)
        title.addWidget(heading)
        title.addStretch()
        stamp = _label(timecode(position), 12, color=ink.secondary, mono=True)
        stamp.setFixedHeight(15)
        stamp.setStyleSheet(stamp.styleSheet() + "letter-spacing:0.9px;")
        title.addWidget(stamp)
        body.addLayout(title)
        devices = row(gap=14)
        devices.addWidget(_label(tr("麦克风"), 13))
        self.input = _Microphone()
        self.input.clicked.connect(self.show_menu)
        devices.addWidget(self.input, 1)
        body.addLayout(devices)
        message = _label(tr("画面静音播放，旁白录至独立音轨。" if self.has_room else UNAVAILABLE),
                         11, color=ink.secondary)
        message.setWordWrap(True)
        message.setFixedWidth(268)
        message.ensurePolished()
        if message.fontMetrics().horizontalAdvance(message.text()) <= 268:
            message.setFixedHeight(14)
        body.addWidget(message)
        actions = row(gap=8)
        actions.addStretch()
        self.cancel = _Action(tr("取消"), self.reject)
        self.start = _Action(tr("开始录音"), self.accept, "start")
        actions.addWidget(self.cancel)
        actions.addWidget(self.start)
        body.addLayout(actions)
        self._update_device()
        self.adjustSize()

    @property
    def _bar_id(self):
        return self.settings.value("recorder/microphone_id", "") or ""

    def _resolve(self, choice):
        key = self._bar_id if choice is None else choice
        return next((d for d in self.inputs or [] if d.id == key), None)

    @property
    def device_id(self):
        selected = self._resolve(self.choice)
        return selected.id if selected else ""

    def _update_device(self):
        selected = self._resolve(self.choice)
        if self.inputs is None:
            title = tr("正在准备麦克风…")
        elif not self.inputs:
            title = tr("没有可用的麦克风")
        else:
            title = selected.name if selected else tr("系统默认")
        help_text = (tr("跟随录制条") + " · " if self.choice is None else "") + title
        self.input.setText(title)
        self.input.setToolTip(help_text)
        self.input.setAccessibleDescription(help_text)
        self.input.setEnabled(bool(self.inputs))
        self.start.setEnabled(bool(self.inputs) and self.has_room)

    def select(self, choice):
        if choice and not self._resolve(choice):
            choice = None
        self.choice = choice
        if self.editor is not None:
            self.editor._voice_input = choice
        self._update_device()

    def _refresh(self):
        if self._loading:
            try:
                inputs = self._results.get_nowait()
            except Empty:
                return
            self._loading = False
            self._next = monotonic() + 1.
            self.inputs = inputs
            self.select(self.choice)
        if monotonic() >= self._next:
            self._loading = True
            Thread(target=_catalogue, args=(self._results,), name="DogSC-VoiceInputs", daemon=True).start()

    def menu(self):
        menu = prepare_menu(QMenu(self.input))
        bar = self._resolve(None)
        names = [(None, tr("跟随录制条") + " · " + (bar.name if bar else tr("系统默认"))),
                 ("", tr("系统默认"))] + [(item.id, item.name) for item in self.inputs or []]
        for key, name in names:
            if key == "":
                menu.addSeparator()
            action = menu.addAction(name.replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(self.choice == key)
            action.triggered.connect(lambda _=False, k=key: self.select(k))
        return menu

    def show_menu(self):
        menu = self.menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.input.mapToGlobal(QPoint(0, self.input.height()+4)))

    def accept(self):
        if self.start.isEnabled():
            super().accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.input.hasFocus() and self.input.isEnabled():
                self.show_menu()
            elif self.cancel.hasFocus():
                self.reject()
            else:
                self.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if not self.rect().contains(event.position().toPoint()):
            self.reject()
        else:
            super().mousePressEvent(event)

    def _place(self):
        self.adjustSize()
        if self.anchor is None:
            return
        from studio.popover import placement
        anchor = self.anchor
        rect = QRectF(anchor.rect())
        rect.translate(anchor.mapToGlobal(QPoint()))
        frame, edge, self.arrow_x = placement(rect, anchor.screen().availableGeometry(),
                                              QSizeF(self.width(), self.height()-10), "top")
        self.arrow_top = edge == "top"
        self.layout().setContentsMargins(16, 26 if self.arrow_top else 16, 16, 16 if self.arrow_top else 26)
        self.move(frame.topLeft())

    def showEvent(self, event):
        super().showEvent(event)
        self._place()
        self._refresh()
        self._timer.start()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _):
        from studio.popover import outline
        path = outline(self.width(), self.height(), "top" if self.arrow_top else "bottom", self.arrow_x)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(path, QColor(ink.raised))
            p.strokePath(path, QPen(_alpha("white" if ink.dark else "black", .18), .5))


class _Ring(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(16, 16)
        self.setAccessibleName(tr("处理中"))
        self.timer = QTimer(self)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.update)

    def showEvent(self, event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(ink.focus), 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(1, 1, 14, 14), round(-monotonic()/.85 % 1 * 5760), round(.68 * 5760))
        p.end()


class VoiceoverStatus(QWidget):
    """Replaces the timeline toolbar only while a take is active."""
    def __init__(self, bar, session):
        super().__init__(bar)
        self.session = session
        self._state = None
        line = row(self, (14, 0, 14, 0), 12)
        line.addStretch()
        self.dot = QWidget()
        self.dot.setFixedSize(9, 9)
        self.dot.setStyleSheet(f"background:{ink.signal};border-radius:4px;")
        self.dot.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        line.addWidget(self.dot)
        self.ring = _Ring()
        line.addWidget(self.ring)
        self.message = _label("", 13)
        line.addWidget(self.message)
        self.elapsed = _label("", 12, mono=True)
        line.addWidget(self.elapsed)
        self.divider = QWidget()
        self.divider.setFixedSize(1, 16)
        self.divider.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.divider.setStyleSheet("background:" + _alpha(ink.title, .10).name(QColor.NameFormat.HexArgb))
        line.addWidget(self.divider)
        self.cancel = _Action(tr("取消"), lambda: session.finish(False))
        line.addWidget(self.cancel)
        self.stop = _Action(tr("停止并添加"), lambda: session.finish(True), "stop")
        self.stop.setToolTip(tr("停止并添加") + "  Space")
        line.addWidget(self.stop)
        line.addStretch()
        self.refresh()

    def refresh(self):
        session = self.session
        state = (session.phase, session.missing_signal, session.saving)
        if session.phase == "recording":
            self.elapsed.setText(timecode(session.elapsed))
        if state == self._state:
            return
        self._state = state
        recording = session.phase == "recording"
        for item in (self.dot, self.elapsed, self.divider, self.stop):
            item.setVisible(recording)
        self.ring.setVisible(not recording)
        self.cancel.setVisible(session.phase != "finishing")
        self.cancel.setText(tr("放弃录音" if recording else "取消"))
        if recording:
            status = "未检测到声音" if session.missing_signal else "正在录制旁白"
        else:
            status = ("正在准备麦克风…" if session.phase == "preparing" else
                      "正在保存旁白…" if session.saving else "正在停止录音…")
        self.message.setText(tr(status))
        color = ink.signal if recording and session.missing_signal else ink.title
        self.message.setStyleSheet(f"color:{color};font-size:13px;font-weight:{600 if recording else 400};")
        self.layout().activate()

