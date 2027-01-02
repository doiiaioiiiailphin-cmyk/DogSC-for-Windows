"""EditorSlider, EditorSliderScale and the one-row parameter readout."""

from __future__ import annotations

from math import expm1, hypot, log1p
import time
from PySide6.QtCore import Qt, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QSizePolicy
from shiboken6 import isValid

from ui_motion import Motion
from . import measurements
from .button_surfaces import draw_plate, draw_slider
from .document import clamp
from .measured_text import LineLabel, draw_line, measured_line
from .theme import ink, tr, SeekSlider


def parameter_label(title):
    """EditorSliderRowLayout: a single 13 pt line with a 75% minimum scale."""
    text = tr(title)
    language = "en" if ink.language == "en" else "zh-Hans"
    width = 88 if language == "en" else 64
    size = 13.0
    if text and all("\u3400" <= letter <= "\u9fff" for letter in text):
        # The original UI's Han glyphs use a full em. Local fallback faces
        # can have a narrower advance. Six glyphs need 64 / 6, not 11 pt.
        size = max(13 * 0.75, min(13.0, width / len(text)))
    elif text:
        # Prefer an observed fractional layout for this label. Unmeasured
        # strings still obey minimumScaleFactor before single-line elision.
        widths = measurements.data()["typography"][language]["widths"]
        candidates = [
            float(k.split("|", 1)[0])
            for k, v in widths.items()
            if k.endswith("|" + text)
            and 9.75 <= float(k.split("|", 1)[0]) < 13
            and width - 0.5 <= v <= width + 0.5
        ]
        if candidates:
            size = max(candidates)
        else:
            from .measured_text import _run

            full = _run(text, 13.0, 400)[-1]
            if full > width:
                size = max(13 * 0.75, 13 * width / full)
    label = LineLabel(text, size, 400, ink.secondary)
    label.setProperty("role", "muted")
    if label.sizeHint().width() > width:
        label.setToolTip(text)
        label.setAccessibleName(text)
    label.setFixedSize(width, 30)
    return label


class ParameterSlider(SeekSlider):
    """Keep QSlider's integer API and publish the continuous source value separately."""

    parameterChanged = Signal(float)
    resetRequested = Signal()

    def __init__(self, lo, hi, value, default, knee):
        self.continuous = False
        self._input = False
        self._precise = float(value)
        super().__init__(lo, hi, value, default)
        self.knee = knee
        self.centered_scale = None
        self.valueChanged.connect(self._publish)
        self.engaged = Motion(self, "micro", lambda _: self.update())
        self.dragging = Motion(self, "micro", lambda _: self.update())
        self.down = self.previous = None
        self.second = self.moved = self.resetting = False
        self._last_command = None
        self._document = self.panel = None
        self.setToolTip(tr("双击恢复默认值"))

    def bind(self, doc, title, owner=None):
        self.continuous = True
        self._document, self.action, self.panel = doc, tr(title), owner
        self.sliderPressed.connect(self._begin)
        self.sliderReleased.connect(self._commit)

    def _begin(self):
        if self.panel is not None:
            reserve(self.panel, self)
        doc = self._document
        self._undo_count = len(doc.undo_stack)
        self._replacement = None
        if self.second and doc.undo_stack and self._last_command == (doc.revision, id(doc.undo_stack[-1])):
            self._replacement = doc.undo_stack[-1]
        doc.begin(self.action)

    def _commit(self):
        doc = self._document
        doc.commit(replacing=self._replacement if self.resetting else None)
        self._replacement = None
        self._last_command = (
            (doc.revision, id(doc.undo_stack[-1]))
            if self.previous is not None and len(doc.undo_stack) > self._undo_count
            else None
        )
        if self.panel is not None:
            release(self.panel, self, False)

    def _publish(self, value):
        if not self._input:
            self._precise = float(value)
        self.parameterChanged.emit(self._precise)

    def setValue(self, value):
        next_value = clamp(float(value), self.minimum(), self.maximum())
        if not self.continuous:
            next_value = round(next_value)
        before = self._precise
        self._precise = next_value
        changed = self.value() != round(next_value)
        self._input = True
        try:
            super().setValue(round(next_value))
        finally:
            self._input = False
        if not changed and next_value != before:
            self.parameterChanged.emit(next_value)
        self.update()

    def fraction(self, v):
        span = self.maximum() - self.minimum()
        if span <= 0:
            return 0.0
        if self.centered_scale:
            return self.centered_scale(v / 10, 0)
        delta = clamp(v - self.minimum(), 0, span)
        return log1p(delta / self.knee) / log1p(span / self.knee) if self.knee else delta / span

    def from_position(self, t):
        span = self.maximum() - self.minimum()
        t = clamp(t, 0.0, 1.0)
        if self.centered_scale:
            return round(self.centered_scale(t, 1)*10)
        delta = self.knee * expm1(t * log1p(span / self.knee)) if self.knee else t * span
        return self.minimum() + (delta if self.continuous else round(delta))

    def _engage(self, hovered):
        lit = self.down is not None or hovered and self.isEnabled()
        self.engaged.play(float(lit))

    def enterEvent(self, event):
        super().enterEvent(event)
        self._engage(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._engage(False)

    def _near_previous(self, point):
        if not self.previous:
            return False
        old, when = self.previous
        d = point - old
        elapsed = time.monotonic() - when
        return 0 <= elapsed <= QApplication.doubleClickInterval() / 1000 and hypot(d.x(), d.y()) <= 4

    def _press(self, event, second):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.down = event.position()
        self.second = second
        self.moved = False
        travel = max(1, self.width() - 14)
        fraction = self.fraction(self._precise)
        self.anchor = fraction if abs(self.down.x() - (7 + travel * fraction)) <= 12 else None
        self.setSliderDown(True)
        self._engage(True)
        self.dragging.play(1.0)
        if self.anchor is None and not second:
            self._submit(self.down)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press(event, self._near_previous(event.position()))
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mouseDoubleClickEvent(event)
        prior = self._near_previous(event.position())
        self._press(event, True)
        # QTest.mouseDClick and accessibility activations may supply a single
        # semantic double-click without the first down/up event pair.
        if not prior:
            self._release(event)

    def _submit(self, point):
        travel = max(1, self.width() - 14)
        delta = point - self.down
        proposed = (point.x() - 7) / travel if self.anchor is None else self.anchor + delta.x() / travel
        value = self.from_position(proposed)
        if abs(value - self._precise) > max(1e-6, self.maximum() - self.minimum()) * 1e-5:
            self.setValue(value)

    def mouseMoveEvent(self, event):
        if self.down is None:
            return super().mouseMoveEvent(event)
        d = event.position() - self.down
        self.moved |= hypot(d.x(), d.y()) > 3
        if self.moved or not self.second and (self.anchor is None or d.x() != 0):
            self._submit(event.position())
        event.accept()

    def _release(self, event):
        point = event.position()
        delta = point - self.down
        click = not self.moved and hypot(delta.x(), delta.y()) <= 3
        self.resetting = click and self.second
        self.previous = (point, time.monotonic()) if click and not self.resetting else None
        if self.isEnabled():
            if self.resetting:
                if self._precise == self.default and self.property("mixed"):
                    self.resetRequested.emit()
                else:
                    self.setValue(self.default)
            else:
                self._submit(point)
        self.down = None
        self.dragging.play(0.0)
        self._engage(self.underMouse())
        self.setSliderDown(False)
        self.resetting = False
        event.accept()

    def mouseReleaseEvent(self, event):
        if self.down is not None and event.button() == Qt.MouseButton.LeftButton:
            return self._release(event)
        super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self.previous = self.down = None
        self._last_command = None
        if self.isSliderDown():
            self.setSliderDown(False)
        for motion in (self.engaged, self.dragging):
            motion.stop()
            motion.current = 0.0
        super().hideEvent(event)

    def keyPressEvent(self, event):
        keys = Qt.Key
        mods = Qt.KeyboardModifier
        key = event.key()
        if key in (keys.Key_Left, keys.Key_Right, keys.Key_Up, keys.Key_Down):
            if event.modifiers() & (mods.ControlModifier | mods.AltModifier | mods.MetaModifier):
                event.ignore()
                return
            direction = 1 if key in (keys.Key_Right, keys.Key_Up) else -1
            step = 0.1 if event.modifiers() & mods.ShiftModifier else 0.01
            self.previous = None
            self.setSliderDown(True)
            self.setValue(self.from_position(self.fraction(self._precise) + direction * step))
            self.setSliderDown(False)
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            center = 7 + self.fraction(self._precise) * max(1, self.width() - 14)
            engaged = 1.0 if self.hasFocus() else self.engaged.current
            draw_slider(p, self, center, engaged, self.dragging.current)


class ValueBox(QDoubleSpinBox):
    def setValue(self, value):
        super().setValue(value)
        # QDoubleSpinBox formats its editor with signals blocked while a
        # slider is moving. The number still needs its new intrinsic width.
        self.fit_number(self.text())

    def textFromValue(self, value):
        text = super().textFromValue(value)
        if self.decimals():
            if self.suffix().strip() in ("s", "×") and self.decimals() > 2 and hasattr(self, "bar"):
                text = f"{value:.2f}"
                sep = "."
            else:
                sep = self.locale().decimalPoint()
            if sep in text:
                text = text.rstrip("0").removesuffix(sep)
        return text

    def valueFromText(self, text):
        # A source readout paints a rounded label. Qt interprets the hidden
        # editor again when a page loses focus or closes. Keep that display
        # from writing back its rounded value. MixedReadout owns real edits
        # in a separate QLineEdit and sends their precise numeric values.
        if self.property("sourceReadout") and text==self.text():
            return self.value()
        return super().valueFromText(text)

    def wheelEvent(self, ev):
        if self.hasFocus():
            super().wheelEvent(ev)
        else:
            ev.ignore()

    def bind_surface(self, bar, title, layout, *, exact=True):
        """Keep the original 52 pt frame while the visible number changes width."""
        self.bar, self.title, self.row = bar, title, layout
        self.setProperty("sourceReadout", exact)
        if exact:
            if not bar.property("mixed") and self.suffix() in ("s", "×") and self.decimals() > 2:
                self.lineEdit().setText(self.textFromValue(self.value()) + self.suffix())
            self.lineEdit().hide()
        self.hot = Motion(self, "hover", lambda _: self.update())
        self.active = Motion(self, "snappy", lambda _: self.update())
        self.editing = Motion(self, "snappy", lambda _: self.update())
        self.setStyleSheet("padding:0 5px;border:0;background:transparent;font-size:13px;")
        self.lineEdit().textChanged.connect(self.fit_number)
        bar.sliderPressed.connect(lambda: self.active.play(1.0))
        bar.sliderReleased.connect(lambda: self.active.play(0.0))
        self.fit_number(self.text())

    def fit_number(self, text):
        # Qt owns the spacer. A rebuild can remove it before the spin box
        # receives its deferred focus/visibility updates. Resolve the current
        # gap from the live layout instead of retaining a borrowed layout item.
        row = getattr(self, "row", None)
        if row is None or not isValid(row):
            return
        index = row.indexOf(self)
        if index < 1:
            return
        gap = row.itemAt(index - 1)
        if gap is None or not isValid(gap):
            return
        spacer = gap.spacerItem()
        if spacer is None or not isValid(spacer):
            return
        # The native monospaced advance in GroupViews, 12.5pt. Use the
        # observed AX size for known patterns and its intrinsic width otherwise.
        advance = measured_line(text, 12.5, mono=True)[1] or 7.72705 * len(text)
        width = round(max(44, min(52, 14 + advance)))
        width, height = measurements.field(self.title, text, width)
        width = max(44, min(52, width))
        if self.width() == width and self.height() == height and spacer.sizeHint().width() == 52 - width:
            self.update()
            return
        spacer.changeSize(52 - width, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        row.invalidate()
        self.setFixedSize(width, height)
        if getattr(self, "readout", None) and self.readout.active:
            self.readout.layout_draft()
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        if hasattr(self, "hot"):
            self.hot.play(float(self.isEnabled()))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if hasattr(self, "hot"):
            self.hot.play(0.0)

    def paintEvent(self, event):
        if not hasattr(self, "hot"):
            return super().paintEvent(event)
        with QPainter(self) as painter:
            draw_plate(
                painter,
                self,
                "readout",
                max(self.hot.current, self.active.current, self.editing.current),
                editing=self.editing.current,
            )
            if not self.property("sourceReadout") or getattr(getattr(self, "readout", None), "active", False):
                return
            text = self.text()
            advance = measured_line(text, 12.5, mono=True)[1] or 7.72705 * len(text)
            scale = clamp((self.width() - 14) / max(1, advance), 0.8, 1.0)
            painter.translate(self.width() - 7, self.height() * 0.5)
            painter.scale(scale, scale)
            if not self.isEnabled():
                painter.setOpacity(0.2)
            painter.setPen(QColor(ink.title))
            draw_line(painter, QRectF(-advance, -13, advance, 26), text, 12.5, 400, mono=True)

    def exact_entry(self, bar, doc, title, preview, owner=None):
        from .mixed_readout import MixedReadout

        def refresh():
            self.fit_number(self.text())

        self.readout = MixedReadout(
            bar, self, refresh, lambda: None, doc=doc, title=title, preview=preview, owner=owner
        )


def _identity(owner):
    return id(owner.doc), owner.page, tuple(owner.doc.selection)


def reserve(owner, control):
    owner._parameter = (control, _identity(owner), False)


def defer_refresh(owner):
    """Do not tear down a focused field, e.g. when stroke options appear."""
    active = getattr(owner, "_parameter", None)
    if not active or active[1] != _identity(owner):
        return False
    owner._parameter = (active[0], active[1], True)
    return True


def release(owner, control, rebuild):
    active = getattr(owner, "_parameter", None)
    if not active or active[0] is not control:
        return
    owner._parameter = None
    if active[2] or rebuild:
        captured = owner.inputs

        def refresh():
            if owner.inputs is captured and _identity(owner) == active[1]:
                owner.refresh(True)

        QTimer.singleShot(0, owner, refresh)
