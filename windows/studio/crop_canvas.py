"""EditorCanvasPreview+Crop, raw viewport, pointer strokes and CropHandleGlyph."""
from __future__ import annotations

from functools import lru_cache
from math import hypot

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

from ui_motion import Motion

from . import crop_geometry as geo
from ._crop_handles import PATHS


def _point(rect, key):
    return QPointF(rect.left() if "l" in key else rect.right() if "r" in key else rect.center().x(),
                   rect.top() if "t" in key else rect.bottom() if "b" in key else rect.center().y())


def _hit(rect, key):
    p = _point(rect, key)
    hit = max(4., min(30., min(rect.width(), rect.height()) * .64))
    w = max(1., rect.width() - hit) if key in ("t", "b") else hit
    h = max(1., rect.height() - hit) if key in ("l", "r") else hit
    return QRectF(p.x() - w / 2, p.y() - h / 2, w, h)


@lru_cache(maxsize=192)
def _handle(key, arm, bar, dpr):
    path = QPainterPath()
    lengths = {0: 0., "+arm": arm, "-arm": -arm, "+bar": bar, "-bar": -bar}
    for op, x, y in PATHS[key]:
        (path.moveTo if op == "move" else path.lineTo)(lengths[x], lengths[y])
    pen = QPen(Qt.GlobalColor.white, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap, Qt.PenJoinStyle.MiterJoin)
    # Only the small translucent shadow needs a bitmap. Keep the stroke vector.
    side = round(38 * dpr)
    shadow = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    shadow.setDevicePixelRatio(dpr)
    shadow.fill(Qt.GlobalColor.transparent)
    with QPainter(shadow) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(19., 19.5)
        black = QPen(pen)
        black.setColor(QColor.fromRgbF(0., 0., 0., .35))
        p.strokePath(path, black)
    alpha = np.frombuffer(shadow.bits(), np.uint8).reshape(side, side, 4)[:, :, 3]
    alpha[:] = cv2.GaussianBlur(alpha, (0, 0), 1.5 * dpr)
    return path, pen, shadow


class CropCanvas:
    def __init__(self, session):
        self.session = session
        self.canvas = session.monitor.canvas
        self.draft = session.draft
        self.pressed = None
        self.dragging = self.cancelled = False
        self.hovered = None
        self.shown = list(self.canvas.crop)
        self.previous = self.shown
        parent = session
        update = lambda _: self.canvas.update()
        self.frame = Motion(parent, "standard", self._frame)
        self.fade = Motion(parent, "fade", update)
        self.grid = Motion(parent, "hover", update)
        self.grid_fade = Motion(parent, "fade", update, start=1.)
        self.handles = {key: Motion(parent, "micro", update) for key in PATHS}

    def _frame(self, t):
        self.shown = [a + (b - a) * t for a, b in zip(self.previous, self.canvas.crop)]
        self.canvas.update()

    def set_box(self, value, animated=False):
        self.frame.stop()
        self.previous = self.shown
        self.canvas.crop = list(value)
        if animated:
            self.frame.play(start=0.)
        else:
            self._frame(1.)
        self.session.refresh()

    def paint(self, painter, source):
        image = self.canvas.crop_source
        if not image or image.isNull():
            return
        mix = geo.constrain(self.fade.current, 1.)
        x, y, w, h = geo.crop(self.shown)
        if mix > 0:
            s = 1. / max(w, h)
            preview = QRectF(0, 0, w * source.width() * s, h * source.height() * s)
            preview.moveCenter(source.center())
            if mix >= 1:
                painter.drawImage(preview, image, QRectF(x * image.width(), y * image.height(),
                                                         w * image.width(), h * image.height()))
                return
            painter.save()
            mask = QRectF(0., 0., source.width() + mix * (preview.width() - source.width()),
                          source.height() + mix * (preview.height() - source.height()))
            mask.moveCenter(source.center())
            painter.setClipRect(mask)
            scaled = QRectF(0., 0., source.width() * (1 + (s - 1) * mix), source.height() * (1 + (s - 1) * mix))
            scaled.moveCenter(source.center() + QPointF((.5 - x - w / 2) * source.width() * s * mix,
                                                        (.5 - y - h / 2) * source.height() * s * mix))
            painter.drawImage(scaled, image)
            painter.restore()
        else:
            painter.drawImage(source, image)
        rect = QRectF(source.x() + x * source.width(), source.y() + y * source.height(),
                      w * source.width(), h * source.height())
        painter.setOpacity(1. - mix)
        shade = QPainterPath()
        shade.addRect(source)
        shade.addRect(rect)
        painter.fillPath(shade, QColor.fromRgbF(0., 0., 0., .52))
        small = min(rect.width(), rect.height())
        if self.grid_fade.current > 0 and small > 36:
            alpha = (.42 + .2 * self.grid.current) * self.grid_fade.current
            painter.setPen(QPen(QColor.fromRgbF(1., 1., 1., alpha), .65))
            for part in (1 / 3, 2 / 3):
                x, y = rect.left() + part * rect.width(), rect.top() + part * rect.height()
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.setPen(QPen(QColor.fromRgbF(1., 1., 1., .92), 1.))
        painter.drawRect(rect.adjusted(.5, .5, -.5, -.5))
        for key, motion in self.handles.items():
            arm = min(10. + motion.current * 2, small * .27)
            edge = rect.width() if key in ("t", "b") else rect.height()
            bar = min(7. + motion.current * 2, (edge - 2 * arm) * .24)
            if len(key) == 1 and bar < 4:
                continue
            path, pen, shadow = _handle(key, arm, bar, painter.device().devicePixelRatioF())
            painter.save()
            painter.translate(_point(rect, key))
            painter.drawImage(QPointF(-19., -19.), shadow)
            painter.strokePath(path, pen)
            painter.restore()

    def hit(self, point):
        if self.draft.previewing:
            return None
        box = self.canvas.bounds(None)
        for key in PATHS:
            if _hit(box, key).contains(point):
                return key
        if box.contains(point):
            return "move"
        return "draw" if self.canvas.rect_for_frame().contains(point) else None

    def hover(self, key):
        if key == self.hovered:
            return
        if self.hovered in self.handles:
            self.handles[self.hovered].play(0.)
        self.hovered = key
        if key in self.handles:
            self.handles[key].play()
        if not key:
            self.canvas.unsetCursor()
        else:
            cur = Qt.CursorShape
            self.canvas.setCursor(cur.OpenHandCursor if key == "move" else
                                  cur.SizeVerCursor if key in ("t", "b") else
                                  cur.SizeHorCursor if key in ("l", "r") else cur.CrossCursor)

    def press(self, point):
        self.pressed = self.hit(point)
        self.hover(self.pressed)
        self.anchor = point
        self.origin = list(self.canvas.crop)
        self.dragging = self.cancelled = False

    def move(self, point, shift):
        if not self.pressed:
            self.hover(self.hit(point))
            return
        if self.cancelled:
            return
        delta = point - self.anchor
        if not self.dragging:
            if hypot(delta.x(), delta.y()) < (3 if self.pressed == "draw" else 1):
                return
            self.dragging = True
            self.grid.play()
        r = self.canvas.rect_for_frame()
        dx, dy = delta.x() / max(1., r.width()), delta.y() / max(1., r.height())
        size = self.draft.size
        ratio = geo.ratio_of(self.draft.aspect, size)
        if self.pressed == "move":
            value = geo.moved(self.origin, size, dx, dy)
        elif self.pressed == "draw":
            value = geo.drawn(self.canvas.norm(self.anchor), self.canvas.norm(point), ratio, size)
        else:
            if shift and not ratio:
                ratio = self.origin[2] / max(.0001, self.origin[3])
            value = geo.resized(self.origin, self.pressed, dx, dy, ratio, size)
        self.set_box(value)

    def release(self, point, shift):
        if self.pressed:
            self.move(point, shift)
            self.pressed = None
            if self.dragging:
                self.grid.play(0.)
            self.dragging = False
            self.hover(self.hit(point))

    def cancel_stroke(self):
        if self.dragging:
            self.cancelled = True
            self.set_box(self.origin)
            return True
        return False

    def nudge(self, key, large):
        keys = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if key in keys:
            dx, dy = keys[key]
            w, h = self.draft.size
            amount = 10 if large else 1
            self.set_box(geo.moved(self.canvas.crop, (w, h), dx * amount / w, dy * amount / h))

