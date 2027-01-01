"""Property rows shared by the native title, image and mask inspectors."""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QBoxLayout, QFrame, QLineEdit, QSizePolicy, QWidget

from .color_palette import color_popover, parse_hex
from .document import clamp
from .editor_tools import chrome
from .measured_text import LineLabel, draw_line
from .mixed_readout import parse_number
from .overlays import Anchor, ControlWell, prop, segments
from .theme import button, col, ink, row, tr
from ui_motion import continuous


def setup(ui, title, spacing=0):
    ui.title.setText(tr(title))
    ui.page_form.setContentsMargins(16, 4, 16, 24)
    ui.page_form.setSpacing(spacing)


def section(ui, title, symbol):
    ui.section(title, symbol)
    ui.form.setContentsMargins(0, 0, 0, 1)


def remove(ui, title):
    ui.end_section()
    if not ui.page_form.spacing():
        ui.page_form.addSpacing(14)
    ui.remove_button(title)


class _SegmentFit(QObject):
    """Keep the localized label complete when the property column is narrow."""
    def __init__(self, button, size, paired=False):
        super().__init__(button)
        self.text, self.size = button.text(), size
        self.paired = paired
        self.last_width = -1
        button.installEventFilter(self)
        self.adjust(button, 500)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.adjust(obj, event.size().width())
        return False

    def adjust(self, button, width):
        if self.last_width == width or width < 1:
            return
        self.last_width = width
        font = QFont(button.font())
        font.setWeight(QFont.Weight.Medium)
        segments = [self.text]
        if self.text.count(" ") == 1:
            segments.append(self.text.replace(" ", "\n"))
            if self.paired and width < 70:
                segments = segments[-1:]
        for px in range(self.size, 7, -1):
            font.setPixelSize(px)
            metrics = QFontMetrics(font)
            fitted = next((phrase for phrase in segments if all(
                metrics.horizontalAdvance(line) <= width - 2 for line in phrase.splitlines())), None)
            if fitted:
                break
        button.setText(fitted or segments[-1])
        button.setStyleSheet(f"QPushButton#segment{{padding:0;font-weight:500;font-size:{px}px;}}")


class _Coordinates(QWidget):
    def __init__(self, ui):
        super().__init__()
        self.ui = ui
        self.pair = row(self, gap=6)
        self.compact = False
        self.setFixedHeight(30)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < 101
        if self.compact != compact:
            self.compact = compact
            direction = QBoxLayout.Direction
            self.pair.setDirection(direction.TopToBottom if compact else direction.LeftToRight)
            self.pair.setSpacing(4 if compact else 6)
            self.setFixedHeight(64 if compact else 30)
            QTimer.singleShot(0, self, self.ui.adjust_form)


def choose(ui, options, current, fn, *, title=None, access=None):
    box = (segments(ui, title, options, current, fn) if title
           else ui._segments(options, current, fn))
    box.layout().setSpacing(2)
    box.setFixedHeight(30)
    for b in ui.group_buttons[-1].buttons():
        b.setFixedHeight(26)
        if access:
            b.setAccessibleName(tr(access))
            b.setAccessibleDescription(b.text())
        adjust = ink.language == "en" and (title or len(options) > 3)
        b.label_fit = _SegmentFit(b, 11 if adjust else 12, paired=title == "方向")
    if title and ink.language == "en":
        title_field = box.parentWidget().layout().itemAt(0).widget()
        title_field.setFixedWidth(max(56, min(88, title_field.fontMetrics().horizontalAdvance(title_field.text()) + 3)))
    return box


def optional_row(ui, build, visible):
    """Hide dependent controls without replacing the slider during its drag."""
    slot = QWidget()
    original = ui.form
    try:
        ui.form = col(slot)
        build()
    finally:
        ui.form = original
    original.addWidget(slot)
    slot.setVisible(visible)

    def reveal(show):
        if slot.isHidden() == show:
            slot.setVisible(show)
            QTimer.singleShot(0, slot, ui.adjust_form)

    return reveal


class _Readout(LineLabel):
    def __init__(self, title="", *, trailing=False):
        align = Qt.AlignmentFlag.AlignRight if trailing else Qt.AlignmentFlag.AlignLeft
        super().__init__(title, 12, color=ink.secondary if trailing else ink.mark, align=align)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedHeight(15)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(QColor(self.tone))
            if not self.isEnabled():
                painter.setOpacity(.45)
            draw_line(painter, QRectF(self.rect()), self.text(), 12, 400, self.alignment(),
                      mono=True, minimum_scale=.8)


class Scrub(QFrame):
    """One drag or text preview is one document edit. Shift gives fine control."""
    def __init__(self, ui, key, title, access, change, *, seconds=False):
        super().__init__()
        self.ui, self.change, self.key = ui, change, key
        self.seconds = seconds
        self.maximum = 2. if seconds else 100.
        self.scale = 1. if seconds else 100.
        self.unit = "s" if seconds else "%"
        self.origin = None
        self.typing = self.dragging = self.owns = False
        self.valid = True
        self.setObjectName("numberScrub")
        self.setAccessibleName(tr(access))
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        layout = row(self, (9, 0, 9, 0), 7)
        self.caption = _Readout(title)
        layout.addWidget(self.caption)
        self.number = _Readout(trailing=True)
        self.number.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.number, 1)
        self.field = QLineEdit()
        self.field.setFixedHeight(24)
        self.field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.field.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.field.setAccessibleName(tr("输入%@").replace("%@", tr(access)))
        self.field.setMaxLength(16)
        self.field.installEventFilter(self)
        self.field.textEdited.connect(self.preview)
        self.field.editingFinished.connect(self.finish)
        self.field.hide()
        layout.addWidget(self.field, 1)
        ui.inputs[key] = self

    def paintEvent(self, event):
        opacity = .10 if self.typing or self.dragging else .08 if self.underMouse() else .045
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                painter.setOpacity(.45)
            painter.fillPath(continuous(QRectF(self.rect()), 8), chrome(opacity))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < (84 if self.seconds else 64)
        margin = 4 if compact else 9
        self.layout().setContentsMargins(margin, 0, margin, 0)
        self.layout().setSpacing(3 if compact else 7)

    def value(self):
        return self.current

    def setValue(self, value):
        if self.isEnabled() and math.isfinite(value):
            self.change(self.key, clamp(value, 0., self.maximum) / self.scale)

    def show_value(self, value):
        self.current = clamp(value * self.scale, 0., self.maximum)
        shown = f"{self.current:.2f}".rstrip("0").rstrip(".") if self.seconds else str(math.floor(self.current + .5))
        self.number.setText(shown + self.unit)
        self.setAccessibleDescription(self.number.text())

    def begin(self):
        self.owns = self.ui.doc._gesture is None
        self.update()
        if self.owns:
            self.ui.doc.begin("调整贴图时长" if self.seconds else "调整位置")

    def finish(self, cancel=False):
        if not (self.typing or self.dragging):
            return
        self.typing = self.dragging = False
        self.origin = None
        self.update()
        self.field.hide()
        self.number.show()
        if self.owns:
            cancel = cancel or not self.valid
            self.owns = False
            self.ui.doc.commit(cancel=cancel)
            if cancel:
                QTimer.singleShot(0, self.ui, lambda ui=self.ui: ui.refresh(True))

    def preview(self, text):
        number = parse_number(text)
        self.valid = number is not None
        self.field.setStyleSheet("QLineEdit,QLineEdit:focus{font-size:12px;padding:0;"
                                 f"border:none;background:transparent;color:{ink.title if self.valid else ink.signal}}}")
        if self.valid:
            self.setValue(number)

    def type_value(self):
        if self.typing:
            return
        self.begin()
        self.origin = None
        self.typing = self.valid = True
        self.update()
        self.number.hide()
        self.field.setStyleSheet("QLineEdit,QLineEdit:focus{font-size:12px;padding:0;"
                                 f"border:none;background:transparent;color:{ink.title}}}")
        self.field.setText(self.number.text().removesuffix(self.unit))
        self.field.show()
        self.field.setFocus()
        self.field.selectAll()

    def eventFilter(self, obj, event):
        if (obj is self.field and self.typing and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self.finish(cancel=True)
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.dragging:
            self.finish(cancel=True)
        elif event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.type_value()
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.type_value()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.typing:
            self.origin = (event.globalPosition().x(), self.current)

    def mouseMoveEvent(self, event):
        if self.origin is None:
            return
        delta = event.globalPosition().x() - self.origin[0]
        if not self.dragging:
            if abs(delta) < 2:
                return
            self.dragging = self.valid = True
            self.begin()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            delta *= .1
        self.setValue(self.origin[1] + delta * self.maximum / 300)

    def mouseReleaseEvent(self, event):
        self.origin = None
        if self.dragging:
            self.finish()

    def hideEvent(self, event):
        self.finish()
        super().hideEvent(event)


def position(ui, title="位置", *, mask=False, on_change=None, edges=False,
             point=None, keys=("x","y"), initial=(.5,.5)):
    item = ui.item if point is None else point
    layout = prop(title, two_lines=True)
    pad = ControlWell(8)
    pad.setFixedSize(56, 56)
    grid = col(pad, 4, 3)
    anchors = []
    steps = (0., .5, 1.) if mask or edges else (.15, .5, .85)

    def sync():
        x, y = item.get("x", initial[0]), item.get("y", initial[1])
        for i, marker in enumerate(anchors):
            marker.setAutoExclusive(False)
            marker.setChecked(abs(x - steps[i % 3]) < .04 and abs(y - steps[i // 3]) < .04)
            marker.setAutoExclusive(True)
        x_value.show_value(x)
        y_value.show_value(y)

    def move(x, y):
        if mask:
            half_w, half_h = item.get("w", .30) / 2, item.get("h", .22) / 2
            x, y = clamp(x, half_w, 1 - half_w), clamp(y, half_h, 1 - half_h)
        if on_change is not None:
            on_change(x, y)
        else:
            with ui.doc.edit("移动效果区域" if mask else "调整位置" if edges else "移动贴图"):
                item.update(x=x, y=y)
        sync()

    def change(key, value):
        move(value if key == keys[0] else item.get("x", initial[0]),
             value if key == keys[1] else item.get("y", initial[1]))

    for j, y in enumerate(steps):
        line = row(gap=3)
        for i, x in enumerate(steps):
            marker = Anchor(3 * j + i)
            marker.clicked.connect(lambda checked=False, a=x, b=y: move(a, b))
            anchors.append(marker)
            line.addWidget(marker)
        grid.addLayout(line)
    layout.addWidget(pad)
    numbers = _Coordinates(ui)
    pair = numbers.pair
    x_value = Scrub(ui, keys[0], "X", tr("%@ X 坐标").replace("%@", tr(title)), change)
    y_value = Scrub(ui, keys[1], "Y", tr("%@ Y 坐标").replace("%@", tr(title)), change)
    pair.addWidget(x_value, 1)
    pair.addWidget(y_value, 1)
    layout.addWidget(numbers, 1)
    ui.form.addLayout(layout)
    sync()
    return sync


def durations(ui):
    item = ui.item
    line = prop("时长")
    surface = QWidget()
    pair = row(surface, gap=6)
    values = {"enter_duration": item.get("enter_duration", .45), "exit_duration": item.get("exit_duration", .3)}
    controls = {}

    def change(key, raw):
        values[key] = raw
        with ui.doc.edit("调整贴图时长"):
            for k, value in values.items():
                item[k] = math.floor(value * 20 + .5) / 20
                controls[k].show_value(item[k])

    for key, short, full in (("enter_duration", "入", "入场时长"), ("exit_duration", "出", "出场时长")):
        control = Scrub(ui, key, short, full, change, seconds=True)
        controls[key] = control
        control.show_value(values[key])
        pair.addWidget(control, 1)
    line.addWidget(surface, 1)
    ui.form.addLayout(line)


class ColorInput(QFrame):
    """Hex input, palette and continuous border edit or pending title proposal."""
    def __init__(self, ui, title, key, sample=None):
        super().__init__()
        self.ui, self.item, self.key = ui, ui.item, key
        self.title, self.sample = title, sample
        self.pending = None
        self.owns = False
        self.popup = None
        self.setObjectName("overlayHex")
        self.setFixedHeight(30)
        color = "#1F1F1F" if ink.dark else "#F2F2F2"
        self.setStyleSheet(f"QFrame#overlayHex{{background:{color};border-radius:7px;}}")
        layout = row(self, (5, 0, 9, 0), 7)
        self.swatch = button("", self.open_palette)
        self.swatch.setObjectName("layerSwatch")
        self.swatch.setAccessibleName(tr("选择%@").replace("%@", tr(title)))
        self.swatch.setToolTip(tr("打开%@取色器").replace("%@", tr(title)))
        self.swatch.setFixedSize(22, 28)
        layout.addWidget(self.swatch)
        self.hex = QLineEdit()
        self.hex.setFixedHeight(16)
        self.hex.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.hex.setStyleSheet("QLineEdit,QLineEdit:focus{background:transparent;border:none;"
                               "min-height:0;padding:0;font-size:13px;}")
        self.hex.setAccessibleName(tr("%@十六进制值").replace("%@", tr(title)))
        self.hex.setMaxLength(32)
        self.hex.installEventFilter(self)
        self.hex.textEdited.connect(self.preview)
        self.hex.editingFinished.connect(self.finish)
        layout.addWidget(self.hex, 1)
        ui.inputs[key] = self.swatch
        line = prop(title)
        line.addWidget(self, 1)
        ui.form.addLayout(line)
        self.show_color()

    def value(self):
        return self.pending or parse_hex(self.item.get(self.key)) or "#FFFFFF"

    def show_color(self):
        value = self.value()
        self.swatch.setStyleSheet(f"QPushButton#layerSwatch{{margin:6px 3px;padding:0;background:{value};"
                                  f"border:1px solid {ink.divider};border-radius:5px}}")
        if not self.hex.hasFocus():
            self.hex.setText(value)
            self.hex.setCursorPosition(0)

    def preview(self, text):
        if not (value := parse_hex(text)):
            return
        if self.ui.doc.lookup(self.item["id"]) is not self.item:
            return
        self.pending = value
        self.show_color()
        if self.sample is not None:
            self.sample(value)
            return
        if not self.owns and self.ui.doc._gesture is None:
            self.owns = True
            self.ui.doc.begin("调整贴图描边颜色")
        with self.ui.doc.edit("调整贴图描边颜色"):
            self.item[self.key] = value

    def finish(self, cancel=False):
        if self.sample is not None and self.pending:
            self.sample(None)
            if not cancel and self.ui.doc.lookup(self.item["id"]) is self.item:
                with self.ui.doc.edit("修改标题"):
                    self.item[self.key] = self.pending
        if self.owns:
            self.owns = False
            self.ui.doc.commit(cancel=cancel)
            if cancel:
                QTimer.singleShot(0, self.ui, lambda ui=self.ui: ui.refresh(True))
        self.pending = self.popup = None
        self.hex.setText(self.value())
        self.hex.setCursorPosition(0)
        self.show_color()

    def open_palette(self):
        if self.popup is not None:
            self.popup.close()
            return
        self.popup = color_popover(self.swatch, self.title, self.value(), self.preview)
        self.popup.dismissed.connect(self.finish)

    def eventFilter(self, obj, event):
        if obj is self.hex and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.finish(cancel=True)
                obj.clearFocus()
                return True
        return super().eventFilter(obj, event)
