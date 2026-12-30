"""Resize unlabelled, transparent SwiftUI control artwork from ButtonViews.

Only the flat part between the source caps is repeated. Labels, icons,
hit testing, exact editing and slider position stay live Qt controls.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import json
from zipfile import ZipFile

import numpy as np
from PySide6.QtCore import QEvent, QObject, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter
from PySide6.QtWidgets import QGraphicsEffect, QWidget
from ui_motion import Motion, continuous

from .measurements import data
from .measured_text import draw_line, _run
from .theme import ink

ARCHIVE = Path(__file__).with_name("button_surfaces.zip")
DIMENSIONS = {
    "quiet": (96, 28),
    "quietTile": (96, 28),
    "primary": (96, 28),
    "primaryLarge": (96, 36),
    "ghost": (96, 28),
    "toolbar": (28, 28),
    "toolbarWide": (152, 26),
    "dismiss": (30, 30),
    "destructive": (96, 30),
    "destructiveIcon": (28, 28),
    "readout": (44, 26),
    "activeReadout": (44, 26),
    "small": (68, 24),  # 64×18 target plus native shadow on all sides
}

# EditorDesignTokens.EditorStateWash and EditorControls' per-style washes.
# Test hosts can report a successful click without ever calling onHover.
# In this case idle and press are measurements of the same layer with
# known opacity. Reuse its real pixels (including the antialiased contour).
HOVER_WASH = {
    "quiet": (0.06, 0.07, 0.12),
    "quietTile": (0.0, 0.07, 0.12),
    "primary": (0.0, 0.12, 0.18),
    "primaryLarge": (0.0, 0.12, 0.18),
    "ghost": (0.0, 0.055, 0.10),
    "toolbar": (0.0, 0.07, 0.12),
    "toolbarWide": (0.0, 0.07, 0.12),
    "dismiss": (0.05, 0.10, 0.14),
    "destructive": (0.0, 0.10, 0.16),
    "destructiveIcon": (0.0, 0.10, 0.16),
}


@lru_cache(maxsize=1)
def index():
    with ZipFile(ARCHIVE) as z:
        return json.loads(z.read("index.json"))["files"]


def available(style, theme, state, r):
    return f"{style}-{theme}-{state}-{r}x" in index()


@lru_cache(maxsize=112)
def source(style, theme, state, r):
    name = f"{style}-{theme}-{state}-{r}x"
    digest = index()[name]
    with ZipFile(ARCHIVE) as z:
        data = z.read(digest)
    image = QImage.fromData(data, "PNG")
    if image.isNull() or image.width() != 200 * r or image.height() != 48 * r:
        raise ValueError(name)
    return image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _empty(w, h, reference):
    image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    image.setColorSpace(reference.colorSpace())
    image.fill(0)
    return image


def _segments(length, target, cap):
    if target == length:
        return [(0, target, 0, length)]
    cap = min(target // 2, length // 2 - 1, cap)
    return [(0, cap, 0, cap), (cap, target - 2 * cap, length // 2, 1), (target - cap, cap, length - cap, cap)]


@lru_cache(maxsize=196)
def plate(style, theme, state, r, width, height):
    image = source(style, theme, state, r)
    w, h = DIMENSIONS[style]
    x, y = (200 - w) * r // 2, (48 - h) * r // 2
    w, h = w * r, h * r
    if style == "dismiss":
        return image.copy(x, y, w, h)
    width, height = width * r, height * r
    if (width, height) == (w, h) and style != "destructive":
        return image.copy(x, y, w, h)
    # The destructive style includes an upstream trash glyph. Keep its
    # original empty right/left caps; the actual button owns the live icon.
    xs = _segments(w, width, 10 * r)
    if style == "destructive" and width == w:
        xs = [(0, 10 * r, 0, 10 * r), (10 * r, w - 20 * r, w // 2, 1), (w - 10 * r, 10 * r, w - 10 * r, 10 * r)]
    ys = _segments(h, height, 10 * r)
    result = _empty(width, height, image)
    with QPainter(result) as p:
        for dx, dw, sx, sw in xs:
            for dy, dh, sy, sh in ys:
                if dw > 0 and dh > 0:
                    p.drawImage(QRect(dx, dy, dw, dh), image, QRect(x + sx, y + sy, sw, sh))
    return result


@lru_cache(maxsize=224)
def rail(theme, state, r, width, center):
    """Translate the sampled thumb, preserving both rail endpoint samples."""
    raw = source("slider", theme, state, r)
    w, h = width * r, 28 * r
    mid = max(7 * r, min(w - 7 * r, center))
    result = _empty(w, h, raw)
    with QPainter(result) as p:

        def copy(image, dx, sx, span, stretch=None):
            if span > 0:
                p.drawImage(QRect(dx, 0, span, h), image, QRect(sx, 10 * r, stretch or span, h))

        # The shadow extends up to 12 pt either side of the center and
        # the native thumb stops 7 pt inside either end. The two endpoint
        # specimens contain the exact shadow over the rounded rail ends.
        if mid == 7 * r and w >= 22 * r:
            copy(source("sliderStart", theme, state, r), 0, 10 * r, 20 * r)
            copy(raw, 20 * r, 155 * r, w - 22 * r, 1)
            copy(raw, w - 2 * r, 188 * r, 2 * r)
            return result
        if w - mid == 7 * r and w >= 22 * r:
            copy(raw, 0, 10 * r, 2 * r)
            copy(raw, 2 * r, 30 * r, w - 22 * r, 1)
            copy(source("sliderEnd", theme, state, r), w - 20 * r, 170 * r, 20 * r)
            return result
        if mid >= 14 * r:
            copy(raw, 0, 10 * r, 2 * r)
            copy(raw, 2 * r, 30 * r, mid - 14 * r, 1)
            copy(raw, mid - 12 * r, 88 * r, 12 * r)
        elif mid == 7 * r:
            copy(source("sliderStart", theme, state, r), 0, 10 * r, 7 * r)
        else:
            stop = mid - 7 * r
            copy(raw, 0, 10 * r, stop)
            copy(source("sliderStart", theme, state, r), stop - 5 * r, 5 * r, 5 * r)
            copy(raw, stop, 93 * r, 7 * r)
        if w - mid >= 14 * r:
            copy(raw, mid, 100 * r, 12 * r)
            copy(raw, mid + 12 * r, 155 * r, w - mid - 14 * r, 1)
            copy(raw, w - 2 * r, 188 * r, 2 * r)
        elif w - mid == 7 * r:
            copy(source("sliderEnd", theme, state, r), mid, 183 * r, 7 * r)
        else:
            stop = mid + 7 * r
            copy(raw, mid, 100 * r, 7 * r)
            copy(raw, stop, 190 * r - (w - stop), w - stop)
            copy(source("sliderEnd", theme, state, r), stop, 190 * r, 5 * r)
    return result


def _blend(first, second, progress):
    if progress <= 0 or first is second:
        return first
    if progress >= 1:
        return second
    # An opacity applied to QPainter's Plus operator can also change the
    # destination alpha. Interpolate the two premultiplied planes directly.
    out = _empty(first.width(), first.height(), first)
    a = np.frombuffer(first.constBits(), np.uint8).astype(np.uint16)
    b = np.frombuffer(second.constBits(), np.uint8).astype(np.uint16)
    portion = round(progress * 256)
    np.frombuffer(out.bits(), np.uint8)[:] = (a * (256 - portion) + b * portion + 128) >> 8
    return out


def _target(painter):
    return ("dark" if ink.dark else "light", 2 if painter.device().devicePixelRatioF() > 1 else 1)


def _chrome(theme, alpha):
    rgb = data()["colors"][theme]["title"][:3]
    return QColor.fromRgbF(*rgb, max(0.0, min(alpha, 1.0)))


@lru_cache(maxsize=4)
def _thumb_border(theme, r):
    """EditorSlider adds a 0.5 pt inset chrome stroke without moving the thumb.

    Take the two concentric masks from ButtonViews' unlabelled Circle.
    Its 0.16 wash provides the measured edge, even at fractional coverage.
    """
    diameter = 14 * r
    circle = plate("destructiveIcon", theme, "press", 2, 28, 28)
    mask = _empty(diameter, diameter, circle)

    def alpha(size):
        raw = circle.scaled(
            size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        return np.frombuffer(raw.constBits(), np.uint8).reshape(size, size, 4)[:, :, 3].astype(float)

    # Remain on the 2x grid until after subtraction so the 0.5 pt inset
    # lands on an exact pixel at both edges, including on 1x displays.
    coverage = np.maximum(0, alpha(28) - np.pad(alpha(26), 1)) / circle.pixelColor(28, 28).alpha()
    if r == 1:
        coverage = coverage.reshape(14, 2, 14, 2).mean(axis=(1, 3))
    # The idle artwork already contains the first 12% of the stroke.
    weight = coverage * (0.28 - 0.12) / (1 - 0.12 * coverage)
    values = np.frombuffer(mask.bits(), dtype=np.uint8).reshape(diameter, diameter, 4)
    color = data()["colors"][theme]["title"]
    values[:] = np.rint(weight[:, :, None] * 255 * np.array([color[2], color[1], color[0], 1])).clip(0, 255)
    return mask


@lru_cache(maxsize=128)
def _hover_plate(style, theme, r, w, h):
    if available(style, theme, "hover", r):
        return plate(style, theme, "hover", r, w, h)
    if style == "readout":
        return plate("activeReadout", theme, "idle", r, w, h)
    first = plate(style, theme, "idle", r, w, h)
    if style not in HOVER_WASH:
        return first
    idle, hover, press = HOVER_WASH[style]
    return _blend(first, plate(style, theme, "press", r, w, h), (hover - idle) / (press - idle))


def draw_slider(painter, widget, center, engaged, dragging):
    theme, r = _target(painter)
    if widget.property("screening"):
        theme = "dark"
    width = max(14, widget.width())
    pos = round(center * r)

    def frame(state):
        return rail(theme, state, r, width, pos)

    if not widget.isEnabled():
        image = frame("disabled")
    elif dragging >= 1:
        image = frame("press")
    else:
        image = frame("idle")
        if engaged > 0:
            if available("slider", theme, "hover", r):
                image = _blend(image, frame("hover"), engaged)
            else:
                image = image.copy()
                with QPainter(image) as layer:
                    layer.setOpacity(min(1.0, engaged))
                    layer.drawImage(pos - 7 * r, 7 * r, _thumb_border(theme, r))
        if dragging > 0:
            image = _blend(image, frame("press"), dragging)
    rect = QRectF(0, (widget.height() - 28) / 2, widget.width(), 28)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(rect, image)


def draw_plate(painter, widget, style, hover=0.0, pressed=False, editing=0.0, *, radius=6, trailing=None):
    theme, r = _target(painter)
    w, h = max(1, widget.width()), max(1, widget.height())
    offset = 0
    if trailing is not None:
        # EditorDestructiveButtonStyle frames the button to the trailing
        # edge *after* applying the title's horizontal padding and wash.
        width = min(w, max(1, round(trailing)))
        offset, w = w - width, width

    def frame(state, kind=style):
        return plate(kind, theme, state, r, w, h)

    rect = QRectF(offset, 0, w, h)
    if radius != 6 and style in ("toolbar", "toolbarWide"):
        if widget.isEnabled() and (pressed or hover > 0):
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(rect, radius), _chrome(theme, 0.12 if pressed else 0.07 * hover))
        return
    if not widget.isEnabled():
        image = frame("disabled")
    elif pressed:
        image = frame("press")
    else:
        image = frame("idle")
        if hover > 0:
            image = _blend(image, _hover_plate(style, theme, r, w, h), hover)
        if editing > 0 and available(style, theme, "editing", r):
            image = _blend(image, frame("editing"), editing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(rect, image)
    if (
        style in ("quiet", "quietTile")
        and widget.isEnabled()
        and hover > 0
        and (pressed or not available(style, theme, "hover", r))
    ):
        outline = continuous(rect, 6)
        outline.addPath(continuous(rect, 6, 1))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(outline, _chrome(theme, (0.09 - 0.05) / (1 - 0.05) * hover))


class _SmallPlate(QGraphicsEffect):
    """SmallButtonViews' calibrated button. Keep shadow out of the hit rect."""

    def __init__(self, control):
        super().__init__(control)
        self.control = control
        control.pressed.connect(self.update)
        control.released.connect(self.update)

    def boundingRectFor(self, rect):
        return rect.adjusted(-2, -3, 2, 3)

    def draw(self, painter):
        control = self.control
        theme, scale = _target(painter)
        state = "disabled" if not control.isEnabled() else "press" if control.isDown() else "idle"
        rect = self.sourceBoundingRect()
        full = self.boundingRectFor(rect)
        image = plate("small", theme, state, scale, round(full.width()), round(full.height()))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(full, image)
        # NSButton's disabled text is neutral at 25% opacity in both
        # appearances. Only the colour plate is captured; the title is live.
        color = QColor("white" if ink.dark else "black")
        if not control.isEnabled():
            color.setAlphaF(.25)
        painter.setPen(color)
        draw_line(painter, rect, control.text(), 12, 400, Qt.AlignmentFlag.AlignHCenter)
        painter.restore()


class _ToolbarOverlay(QWidget):
    """EditorToolbarPressButtonStyle overlays the label and receives no input."""

    def __init__(self, control, owner):
        super().__init__(control)
        self.owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(control.rect())
        self.show()
        self.raise_()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            self.owner.paint_surface(painter)


class _ButtonSurface(QObject):
    def __init__(self, control, style, radius):
        super().__init__(control)
        self.control = control
        self.style = style
        self.radius = radius
        self.down = False
        toolbar = style in ("toolbar", "toolbarWide")
        self.overlay = None
        self.hot = Motion(self, "micro" if toolbar else "hover", self.repaint)
        if toolbar:
            self.overlay = _ToolbarOverlay(control, self)
        if hasattr(control, "pressed") and hasattr(control, "released"):
            control.pressed.connect(self.repaint)
            control.released.connect(self.repaint)
        control.installEventFilter(self)

    def repaint(self, *_):
        target = self.overlay if self.overlay is not None else self.control
        target.update()

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.Paint:
            if self.overlay is None:
                with QPainter(obj) as painter:
                    self.paint_surface(painter)
                    self.paint_label(painter)
                return True
        elif kind == QEvent.Type.Enter:
            self.hot.play(float(obj.isEnabled()))
        elif kind == QEvent.Type.Leave:
            self.hot.play(0.0)
        elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if event.button() == Qt.MouseButton.LeftButton:
                self.down = True
                self.repaint()
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse, QEvent.Type.Hide):
            self.down = False
            if kind == QEvent.Type.Hide:
                self.hot.play(0.0, start=0.0)
            self.repaint()
        elif kind == QEvent.Type.EnabledChange:
            self.down = False
            self.hot.play(float(obj.isEnabled() and obj.underMouse()))
            self.repaint()
        elif kind in (QEvent.Type.Resize, QEvent.Type.Show) and self.overlay is not None:
            self.overlay.setGeometry(obj.rect())
            self.overlay.raise_()
        return False

    def paint_surface(self, painter):
        pressed = self.control.isDown() if hasattr(self.control, "isDown") else self.down
        trailing = None
        if self.style == "destructive":
            trailing = _run(self.control.text(), 13, 500)[-1] + 22
            if not self.control.icon().isNull():
                trailing += self.control.iconSize().width() + 6
        draw_plate(painter, self.control, self.style, self.hot.current, pressed, radius=self.radius,
                   trailing=trailing)

    def paint_label(self, painter):
        control = self.control
        style = self.style
        text = control.text()
        primary = style in ("primary", "primaryLarge")
        destructive = style in ("destructive", "destructiveIcon")
        size = 13 if style == "destructive" else 11 if style == "destructiveIcon" else 12
        weight = 600 if primary or style == "destructiveIcon" else 500
        if style in ("quiet", "quietTile"):
            # Explicit label fonts in SwiftUI override the enclosing ButtonStyle.
            size = control.property("sourceSize") or size
            weight = control.property("sourceWeight") or weight
        glyph = control.icon()
        icon = control.iconSize()
        gap = (6 if destructive else 5) if text and not glyph.isNull() else 0
        advance = 0 if glyph.isNull() else icon.width() + gap
        label = max(0, min(control.width() - advance, _run(text, size, weight)[-1])) if text else 0
        free = control.width() - advance - label
        x = max(0, free - 11) if style == "destructive" else free * .5
        color = ink.inverse if primary else ink.signal if destructive else ink.title
        if not control.isEnabled():
            if style in ("quiet", "quietTile", "ghost", "dismiss"):
                color = ink.secondary
            painter.setOpacity(
                {"quiet": 0.46, "quietTile": 0.46, "ghost": 0.44, "dismiss": 0.38, "destructiveIcon": 0.32}.get(
                    style, 0.4
                )
            )
        elif style == "ghost":
            painter.setOpacity(0.82 + 0.18 * self.hot.current)
        elif style == "dismiss":
            painter.setOpacity(0.68 + 0.28 * self.hot.current)
        elif style == "destructiveIcon":
            painter.setOpacity(0.76 + 0.22 * self.hot.current)
        if not glyph.isNull():
            box = QRect(round(x), (control.height() - icon.height()) // 2, icon.width(), icon.height())
            glyph.paint(painter, box, Qt.AlignmentFlag.AlignCenter, QIcon.Mode.Normal)
        if text:
            painter.setPen(QColor(color))
            draw_line(painter, QRectF(x + advance, 0, label, control.height()), text, size, weight)


def install(widget, style, *, radius=6):
    """Attach an original control style, retaining widget identity and signals.

    Toolbar styles only supply the hover/press overlay. Apply them after
    creating the normal label or other child controls. The remaining styles
    paint a button's live title and icon over their own SwiftUI background.
    """
    if style not in DIMENSIONS or style in ("readout", "activeReadout"):
        raise ValueError(style)
    if style == "small":
        if not isinstance(widget.graphicsEffect(), _SmallPlate):
            widget.setGraphicsEffect(_SmallPlate(widget))
        return widget
    current = getattr(widget, "_button_surface", None)
    if current is not None:
        if current.style != style or current.radius != radius:
            raise ValueError(current.style)
        return widget
    widget._button_surface = _ButtonSurface(widget, style, radius)
    widget.update()
    return widget
