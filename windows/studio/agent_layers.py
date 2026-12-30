"""Translate the sampled layer tree from AgentTimelineInk into Qt primitives.

All paths, alpha values, positions, colours, visibility, label bounds and
animation decisions are read from the Swift host. This view owns no clock.
"""
from __future__ import annotations

from functools import lru_cache
import math

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QTransform)


def _color(rgba):
    return QColor.fromRgbF(*(v/255 for v in rgba[:3]), rgba[3])


def _shape(commands):
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    for op, *args in commands:
        if op == 0:
            path.moveTo(*args)
        elif op == 1:
            path.lineTo(*args)
        elif op == 2:
            path.quadTo(*args)
        elif op == 3:
            path.addRoundedRect(QRectF(*args[:4]), *args[4:])
        elif op == 4:
            path.closeSubpath()
    return path


def _box(w, h, radius):
    result = QPainterPath()
    if radius:
        result.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    else:
        result.addRect(QRectF(0, 0, w, h))
    return result


def _clip(mask):
    # A reveal layer can have a sublayer entirely outside its bounds.
    # CALayer.masksToBounds is false for these containers.
    path = (_shape(mask["path"]) if "path" in mask else
            _box(*mask["size"], mask.get("cornerRadius", 0)))
    path.setFillRule(Qt.FillRule.WindingFill)
    for child in mask.get("children", ()):
        path.addPath(_clip(child))
    path.translate(*mask["origin"])
    return path


def _transparent(w, h, scale):
    image = QImage(max(1, math.ceil(w * scale)), max(1, math.ceil(h * scale)),
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(0)
    return image


@lru_cache(maxsize=128)
def _shadow(commands, width, height, radius, blur, scale):
    path = _shape(commands) if commands else _box(width, height, radius)
    rect = path.boundingRect().adjusted(-4*blur, -4*blur, 4*blur, 4*blur).toAlignedRect()
    img = _transparent(rect.width(), rect.height(), scale)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(-rect.x(), -rect.y())
        p.fillPath(path, Qt.GlobalColor.black)
    finally:
        p.end()
    rgba = np.frombuffer(img.bits(), np.uint8).reshape(img.height(), img.width(), 4)
    if blur:
        rgba[:, :, 3] = cv2.GaussianBlur(rgba[:, :, 3], (0, 0), blur*scale,
                                           borderType=cv2.BORDER_CONSTANT)
    return img, rect.x(), rect.y()


def _label(p, layer, bounds):
    from .theme import font
    text = layer["text"]
    # A CATextLayer is rasterized in its measured backing rectangle.
    p.save()
    try:
        p.setClipRect(bounds, Qt.ClipOperation.IntersectClip)
        p.setPen(_color(layer["color"]))
        f = font(21, bold=True, mono=True)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        fm = QFontMetricsF(f)
        w = max(1., fm.horizontalAdvance(text))
        extent = layer.get("textSize", [w/2, bounds.height()-1])[0]
        xscale = max(1., extent)/w
        if extent > bounds.width():
            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, bounds.width()/xscale)
            w = fm.horizontalAdvance(text)
        p.translate((bounds.width()-xscale*w)*.5, (bounds.height()-fm.height()*.5)*.5)
        p.scale(xscale, .5)
        p.setFont(f)
        p.drawText(QPointF(0, fm.ascent()), text)
    finally:
        p.restore()


def _draw(p, layer, scale, as_group=True):
    w, h = layer["size"]
    bounds = QRectF(0, 0, w, h)
    alpha = layer["opacity"]
    if alpha <= 0:
        return
    p.save()
    try:
        p.translate(*layer["origin"])
        if m := layer.get("transform"):
            p.translate(w/2, h/2)
            p.setTransform(QTransform(*m, 0., 0.), True)
            p.translate(-w/2, -h/2)
        opacity = p.opacity()*alpha
        p.setOpacity(opacity)
        if mask := layer.get("mask"):
            p.setClipPath(_clip(mask[0]), Qt.ClipOperation.IntersectClip)
        # Fade composite groups together so the fill and its children do
        # not blend independently while the root or the selection fades.
        if alpha < 1 and w > 0 and h > 0 and layer.get("children") and as_group:
            pad = 2.
            image = _transparent(w+2*pad, h+2*pad, scale)
            dst = QPainter(image)
            try:
                dst.setRenderHints(p.renderHints())
                dst.translate(pad, pad)
                for child in layer["children"]:
                    _draw(dst, child, scale)
            finally:
                dst.end()
            p.drawImage(QPointF(-pad, -pad), image)
            return
        radius = layer.get("cornerRadius", 0.)
        if shadow := layer.get("shadow"):
            strength, blur, dx, dy = shadow
            image, x, y = _shadow(tuple(map(tuple, layer.get("path", ()))), w, h, radius, blur, scale)
            p.setOpacity(opacity*strength)
            p.drawImage(QPointF(x+dx, y+dy), image)
            p.setOpacity(opacity)
        if bg := layer.get("background"):
            p.fillPath(_box(w, h, radius), _color(bg))
        if colors := layer.get("colors"):
            gradient = QLinearGradient(0., 0., w, 0.)
            for position, color in zip(layer["locations"], colors):
                gradient.setColorAt(position, _color(color))
            p.fillRect(bounds, gradient)
        if commands := layer.get("path"):
            path = _shape(commands)
            if fill := layer.get("fill"):
                p.fillPath(path, _color(fill))
            if stroke := layer.get("stroke"):
                width = layer["lineWidth"]
                pen = QPen(_color(stroke), width)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                if dash := layer.get("dash"):
                    pen.setDashPattern([length/width for length in dash])
                p.strokePath(path, pen)
        if layer.get("text"):
            _label(p, layer, bounds)
        for child in layer.get("children", ()):
            _draw(p, child, scale)
        if border := layer.get("border"):
            b = layer["borderWidth"]
            inner = _box(w-b, h-b, max(0., radius-b/2))
            inner.translate(b/2, b/2)
            p.strokePath(inner, QPen(_color(border), b))
    finally:
        p.restore()


def render(painter, layers, viewport, scale):
    if not layers:
        return
    painter.save()
    try:
        painter.setRenderHints(QPainter.RenderHint.Antialiasing |
                               QPainter.RenderHint.SmoothPixmapTransform |
                               QPainter.RenderHint.TextAntialiasing)
        painter.setClipRect(viewport, Qt.ClipOperation.IntersectClip)
        painter.translate(viewport.topLeft())
        for root in layers:
            _draw(painter, root, scale)
    finally:
        painter.restore()
