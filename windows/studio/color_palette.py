"""Shared EditorColorPalette.swift controls and EditorColorHistory.

Colours are 24-bit sRGB throughout. The parent owns its document binding,
the popover groups its continuous previews into a single undo command.
"""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QLineEdit, QWidget
)

from .popover import EditorPopover
from .theme import button, col, ink, label, row, tool, tr

COMMON = ("#000000", "#FFFFFF", "#E5484D", "#F5A524", "#30A46C", "#0091FF", "#8E4EC6", "#6B6962")
HISTORY = "editor.recentColors"


def parse_hex(text):
    """HexColor.init? accepts only six digits, an optional #, and whitespace."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"#?([a-fA-F0-9]{6})", text.strip())
    return "#" + match[1].upper() if match else None


def _recent(settings):
    raw = settings.value(HISTORY, []) if settings is not None else []
    if isinstance(raw, str):
        raw = [raw]
    return [value for item in raw or [] if (value := parse_hex(item))]


def _unit(value):
    return min(max(value, 0.), 1.)


def _sample_at_pointer():
    """Read the single physical pixel picked by a click, only in sampler mode."""
    import sys
    if sys.platform != "win32":
        return None
    import ctypes as c
    from ctypes import wintypes as w

    point = w.POINT()
    user = c.WinDLL("user32")
    gdi = c.WinDLL("gdi32")
    user.GetCursorPos.argtypes = [c.POINTER(w.POINT)]
    user.GetDC.argtypes = [w.HWND]
    user.GetDC.restype = w.HDC
    user.ReleaseDC.argtypes = [w.HWND, w.HDC]
    gdi.GetPixel.argtypes = [w.HDC, c.c_int, c.c_int]
    gdi.GetPixel.restype = w.DWORD
    if not user.GetCursorPos(c.byref(point)):
        return None
    dc = user.GetDC(None)
    if not dc:
        return None
    try:
        rgb = gdi.GetPixel(dc, point.x, point.y)
        if rgb != 0xFFFFFFFF:
            return QColor(rgb & 255, (rgb >> 8) & 255, (rgb >> 16) & 255)
    finally:
        user.ReleaseDC(None, dc)


class _Gradient(QWidget):
    """The original saturation/brightness layers and seven-stop hue strip."""

    def __init__(self, owner, hue=False):
        super().__init__(owner)
        self.owner = owner
        self.is_hue = hue
        self.setAccessibleName(tr("色相" if hue else "饱和度与亮度"))
        self.setFixedSize(240, 20 if hue else 150)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if hue else Qt.CursorShape.CrossCursor)
        self.fill = QFrame(self)
        if hue:
            self.fill.setGeometry(8, 4, 224, 12)
            stops = ",".join(
                f"stop:{i / 6:.6f} {QColor.fromHsvF(i / 6, 1, 1).name()}" for i in range(7)
            )
            self.fill.setStyleSheet(
                f"border:0;border-radius:6px;background:qlineargradient(x1:0,y1:0,x2:1,y2:0,{stops})"
            )
        else:
            self.fill.setGeometry(self.rect())
            white = QFrame(self)
            white.setGeometry(self.rect())
            white.setStyleSheet("border:none;border-radius:8px;background:qlineargradient("
                                "x1:0,y1:0,x2:1,y2:0,stop:0 #FFFFFF,stop:1 rgba(255,255,255,0))")
            black = QFrame(self)
            black.setGeometry(self.rect())
            black.setStyleSheet("border:none;border-radius:8px;background:qlineargradient("
                                "x1:0,y1:0,x2:0,y2:1,stop:0 rgba(0,0,0,0),stop:1 #000000)")
        self.thumb = QFrame(self)
        self.thumb.setFixedSize(16, 16)
        shadow = QGraphicsDropShadowEffect(self.thumb)
        shadow.setOffset(0., 1.)
        shadow.setBlurRadius(4)
        shadow.setColor(QColor(0, 0, 0, 51 if hue else 89))
        self.thumb.setGraphicsEffect(shadow)
        for child in self.findChildren(QFrame):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.timer = QTimer(self, singleShot=True, interval=16)
        self.timer.timeout.connect(self.owner.publish)

    def sync(self):
        picker = self.owner
        hue = QColor.fromHsvF(picker.hue, 1, 1).name()
        if self.is_hue:
            self.thumb.move(round(224 * picker.hue), 2)
            value = hue
            self.setAccessibleDescription(tr("%d 度").replace("%d", str(int(picker.hue * 360))))
        else:
            self.fill.setStyleSheet(f"border:none;border-radius:8px;background:{hue}")
            self.thumb.move(round(max(0, min(224, 240 * picker.sat - 8))),
                            round(max(0, min(134, 150 * (1 - picker.bri) - 8))))
            value = picker.value
            description = tr("饱和度 %d%%，亮度 %d%%").replace("%d", str(int(picker.sat * 100)), 1)
            self.setAccessibleDescription(description.replace("%d", str(int(picker.bri * 100))).replace("%%", "%"))
        self.thumb.setStyleSheet(f"border:2px solid #FFFFFF;border-radius:8px;background:{value}")

    def adjust(self, pos, flush=False):
        if self.is_hue:
            self.owner.hue = _unit((pos.x() - 8) / 224)
        else:
            self.owner.sat = _unit(pos.x() / 240)
            self.owner.bri = _unit(1 - pos.y() / 150)
        if flush:
            self.timer.stop()
            self.owner.publish()
        elif not self.timer.isActive():
            self.timer.start()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.adjust(event.position(), True)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.adjust(event.position())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.adjust(event.position(), True)

    def keyPressEvent(self, event):
        key = event.key()
        if key not in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            return super().keyPressEvent(event)
        step = 1 if key in (Qt.Key.Key_Up, Qt.Key.Key_Right) else -1
        if self.is_hue:
            self.owner.hue = _unit(self.owner.hue + step * .025)
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.owner.sat = _unit(self.owner.sat + step * .05)
        else:
            self.owner.bri = _unit(self.owner.bri + step * .05)
        self.owner.publish()


class ColorPalette(QWidget):
    def __init__(self, title, value, preview, settings):
        super().__init__()
        self.setAccessibleName(tr(title))
        self.setFixedWidth(264)
        self.preview = preview
        self.settings = settings
        self.value = value.name().upper()
        self.hue = self.sat = self.bri = 0.
        self.sampling = False
        self.chips = []
        self.body = col(self, 12, 10)
        self.plane = _Gradient(self)
        self.strip = _Gradient(self, True)
        self.body.addWidget(self.plane)
        self.body.addWidget(self.strip)
        controls = row(gap=6)
        well = QFrame()
        well.setFixedHeight(30)
        well.setStyleSheet(f"QFrame{{border:none;border-radius:7px;background:{'#2E2E2E' if ink.dark else '#F1F2F2'}}}")
        field = row(well, (8, 1, 8, 0), 6)
        self.swatch = QFrame()
        self.swatch.setFixedSize(14, 14)
        field.addWidget(self.swatch)
        self.edit = QLineEdit()
        self.edit.setFixedHeight(15)
        self.edit.setAccessibleName(tr("%@十六进制值").replace("%@", tr(title)))
        self.edit.setPlaceholderText("#RRGGBB")
        self.edit.setStyleSheet("QLineEdit,QLineEdit:focus{border:none;background:transparent;padding:0;"
                                "min-height:15px;max-height:15px;font-size:12.5px;font-weight:500;}")
        self.edit.textEdited.connect(self.type_hex)
        self.edit.returnPressed.connect(lambda: self.window().close())
        field.addWidget(self.edit, 1)
        controls.addWidget(well, 1)
        self.sampler = tool("eyedropper", "从画面取色", self.begin_sampling, 30, 16)
        self.sampler.setStyleSheet(f"QToolButton{{border-radius:8px;background:{'#2E2E2E' if ink.dark else '#F1F2F2'}}}"
                                   f"QToolButton:hover{{background:{ink.hover}}}")
        controls.addWidget(self.sampler)
        self.body.addLayout(controls)
        self.error = label("请输入六位色值，例如 #EDA647", "small")
        self.error.hide()
        self.body.addWidget(self.error)
        recent = [item for item in _recent(settings) if item != self.value][:8]
        if recent:
            self.add_chips("最近用过", recent)
        self.add_chips("常用", COMMON)
        self.rebase(value)

    def add_chips(self, title, values):
        box = col(gap=6)
        heading = label(title, "muted")
        heading.setFixedHeight(14)
        heading.setStyleSheet("background:transparent;font-size:11.5px;font-weight:500;")
        box.addWidget(heading)
        items = row(gap=6)
        # SwiftUI resolves the eight equal columns in points and then
        # rounds their edges. Empty recent slots retain the same grid.
        pitch = (self.width() - 2 * 12 + items.spacing()) / 8
        for i, color in enumerate(values[:8]):
            chip = button("", lambda color=color: self.rebase(QColor(color)))
            chip.setAccessibleName(color)
            chip.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            width = int((i+1)*pitch+.5)-int(i*pitch+.5)-items.spacing()
            chip.setFixedWidth(width)
            chip.setFixedHeight(25)
            chip.setStyleSheet("QPushButton{margin:0;padding:0;border:1px solid rgba(0,0,0,20);"
                               f"background:{color};border-radius:6px;}}"
                               f"QPushButton:hover,QPushButton:focus{{border-color:{ink.secondary};}}")
            self.chips.append(chip)
            items.addWidget(chip)
        if len(values) < 8:
            items.addStretch()
        box.addLayout(items)
        self.body.addLayout(box)

    def type_hex(self, text):
        if value := parse_hex(text):
            self.rebase(QColor(value))
        else:
            self.error.show()

    def rebase(self, color):
        hue, self.sat, self.bri, _ = color.getHsvF()
        if self.sat > .0001:
            self.hue = hue
        self.publish(color)

    def publish(self, value=None):
        old = self.value
        color = value if value is not None else QColor.fromHsvF(self.hue, self.sat, self.bri)
        self.value = color.name().upper()
        self.error.hide()
        self.edit.setText(self.value)
        self.swatch.setStyleSheet(f"QFrame{{border:1px solid {ink.divider};background:{self.value};border-radius:4px}}")
        self.plane.sync()
        self.strip.sync()
        if old != self.value:
            self.preview(self.value)

    def begin_sampling(self):
        if not self.sampling:
            self.sampling = True
            self.grabMouse(QCursor(Qt.CursorShape.CrossCursor))
            self.grabKeyboard()
            QApplication.instance().installEventFilter(self)

    def end_sampling(self):
        if self.sampling:
            self.sampling = False
            QApplication.instance().removeEventFilter(self)
            self.releaseMouse()
            self.releaseKeyboard()

    def eventFilter(self, watched, event):
        if self.sampling:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.end_sampling()
                return True
            if event.type() == QEvent.Type.MouseButtonPress:
                picked = _sample_at_pointer() if event.button() == Qt.MouseButton.LeftButton else None
                self.end_sampling()
                if picked is not None:
                    self.rebase(picked)
                return True
        return super().eventFilter(watched, event)

    def finish(self):
        self.end_sampling()
        if self.settings is not None:
            previous = _recent(self.settings)
            if not previous or previous[0] != self.value:
                self.settings.setValue(HISTORY, [self.value] + [v for v in previous if v != self.value][:15])


def color_popover(anchor, text, current, preview, *, settings=None, doc=None, action="更改颜色", edge="trailing"):
    """Open the native-sized palette, calling preview('#RRGGBB') on valid changes."""
    if settings is None:
        settings = getattr(anchor.window(), "settings", None)
    value = QColor(current) if isinstance(current, QColor) else QColor(parse_hex(current) or "#FFFFFF")
    content = ColorPalette(text, value, preview, settings)
    popup = EditorPopover(anchor, content, edge=edge, pinned=True)
    owns_edit = doc is not None and doc._gesture is None
    if owns_edit:
        doc.begin(action)
    def done():
        content.finish()
        if owns_edit:
            doc.commit()
    popup.dismissed.connect(done)
    return popup.popup()
