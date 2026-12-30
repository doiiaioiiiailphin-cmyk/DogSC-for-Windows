"""State and artwork shared by EditorMediaThumbnail and MediaActionStyle."""

from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from ui_motion import Motion, continuous, reduced
from .button_surfaces import _blend
from .measurements import data
from .theme import ink


def tone(key):
    return QColor.fromRgbF(*data()["colors"]["dark" if ink.dark else "light"][key])


def between(a, b, t):
    c = max(0.0, min(1.0, t))
    return QColor.fromRgbF(*(x + (y - x) * c for x, y in zip(a.getRgbF(), b.getRgbF())))


class States:
    """Only the entering and any still-retiring cells need animation clocks."""

    def __init__(self, view, enter, leave=None):
        self.owner = view
        self.enter = enter
        self.leave = leave or enter
        self.active = None
        self.tracks = {}

    def value(self, key):
        track = self.tracks.get(key)
        return track.current if track is not None else 0.0

    def select(self, key):
        if key == self.active:
            return
        old = self.tracks.get(self.active)
        self.active = key
        if old is not None:
            old.name = self.leave
            old.play(0.0)
        if key is not None:
            track = self.tracks.get(key)
            if track is None:
                track = self.tracks[key] = Motion(
                    self.owner, self.enter, lambda _: self.owner.viewport().update()
                )
                track.finished.connect(lambda: self._settle(key))
            track.name = self.enter
            track.play(1.0)

    def _settle(self, key):
        if self.active != key and (track := self.tracks.pop(key, None)):
            track.deleteLater()

    def clear(self):
        self.active = None
        for track in self.tracks.values():
            track.stop()
            track.deleteLater()
        self.tracks.clear()


class CardStates:
    def __init__(self, view):
        self.hover = States(view, "snappy")
        self.accent = States(view, "fade")
        self.hot = States(view, "fade")
        self.press = States(view, "contact", "snappy")
        self.folder = States(view, "micro")
        self.drop = States(view, "standard")

    def clear(self):
        for state in (self.hover, self.accent, self.hot, self.press, self.folder, self.drop):
            state.clear()

    def lift(self, path):
        return 0.0 if reduced() else self.hover.value(path)

    def badge(self, painter, rect, image, path, action, *, accent=False, unlit=None):
        key = path, action
        pressed = max(0.0, min(1.0, self.press.value(key)))
        hot = max(0.0, min(1.0, self.hot.value(key)))
        if unlit is not None:
            amount = self.accent.value(path)
            if amount <= 0:
                image = unlit
            elif amount < 1:
                fmt = QImage.Format.Format_ARGB32_Premultiplied
                image = _blend(unlit.convertToFormat(fmt), image.convertToFormat(fmt), amount)
        if pressed <= 0 and hot <= 0:
            painter.drawImage(rect, image)
            return
        # The click area remains stationary. Only the plate underneath it
        # contracts. The icons and borders are the original SoundViews layers.
        painter.save()
        if pressed > 0:
            painter.setOpacity(1.0 - 0.09 * pressed)
            if not reduced():
                scale = 1.0 - (0.023 if accent else 0.053) * pressed
                painter.translate(rect.center())
                painter.scale(scale, scale)
                painter.translate(-rect.center())
        painter.drawImage(rect, image)
        light = tone("inverse") if accent else QColor("white")
        light.setAlphaF(0.085 * hot * (1 - pressed) + 0.17 * pressed)
        if unlit is not None:
            painter.fillPath(continuous(rect, 7), light)
        else:
            # The variable-radius 13..21 pt star is inset in a larger
            # transparent hit plate. Use its sampled alpha for the state wash.
            wash = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            wash = wash.copy()
            with QPainter(wash) as layer:
                layer.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                layer.fillRect(wash.rect(), light)
            painter.drawImage(rect, wash)
        painter.restore()


@lru_cache(maxsize=72)
def _shadow(w, h, ratio, blur):
    # Radius, opacity and offset from EditorMediaThumbnail. Qt's overlay
    # shadows do not apply to individual cells of a virtualized view.
    pad = 12
    layer = QImage((w + 2 * pad) * ratio, (h + 2 * pad) * ratio, QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(0)
    with QPainter(layer) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(ratio, ratio)
        painter.fillPath(continuous(QRectF(pad, pad, w, h), 9), QColor.fromRgbF(0.0, 0.0, 0.0, 0.11))
    alpha = np.frombuffer(layer.bits(), np.uint8).reshape(layer.height(), layer.width(), 4)[:, :, 3]
    alpha[:] = cv2.GaussianBlur(alpha, (0, 0), blur * ratio)
    return layer


def card_shadow(painter, rect, amount, ratio):
    if amount <= 0:
        return
    scale = 2 if ratio > 1 else 1
    blur = round(4 * amount * scale) / scale
    if blur <= 0:
        return
    image = _shadow(round(rect.width()), round(rect.height()), scale, blur)
    painter.save()
    painter.setOpacity(min(1.0, amount))
    painter.drawImage(rect.adjusted(-12, -12, 12, 12).translated(0, 3 * amount), image)
    painter.restore()
