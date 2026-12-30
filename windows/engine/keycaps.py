"""DogSC keyboard plate rasterization, caption avoidance and hit bounds."""
from __future__ import annotations

import math

import cv2
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication, QPen

from .drawing import blurred, color, painting, shaped, surface
from .geometry import clamp, effect_alpha
from .keyboard import activity_label
from .media import image_as_array
from .movement import eased
from .titles import _headless_title, _qt_title

_EASE = {"x1": .48, "y1": 0., "x2": .21, "y2": 1.}


def _symbol(p, x, height, phase):
    p.save()
    p.translate(x + .33*height, height/2)
    p.scale(height/24., height/24.)
    stroke = QPen(color("#FFFFFF"), 1.6)
    stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(stroke)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(-8., -5.5, 16., 11.), 2.3, 2.3)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(4):
        press = max(0., math.cos(math.tau*(phase-i/5)))**2
        radius = .92 + .24*press
        p.setBrush(color("#FFFFFF", .59+.41*press))
        p.drawEllipse(QPointF(-5.1+i*3.4, -2.18+1.45*press), radius, radius)
    space = max(0., math.cos(math.tau*(phase-.8)))**2
    p.setPen(stroke)
    p.drawLine(QPointF(-4, 1.9+.76*space), QPointF(4, 1.9+.76*space))
    p.restore()


def _ink(text, size):
    usable = isinstance(QGuiApplication.instance(), QGuiApplication) and (
        QGuiApplication.platformName() != "offscreen" or bool(QFontDatabase.families()))
    build = _qt_title if usable else _headless_title
    label = build(text, "", size, max(60., size*18), "Segoe UI Symbol", True, "#FFFFFF",
                  "#000000", 0., 0., "#000000", "center")
    x, y, w, h = cv2.boundingRect(image_as_array(label)[:, :, 3])
    return label.copy(x, y, max(1, w), max(1, h))


def _plate(typing, title, height, fill):
    parts = [title] if typing else title.rsplit(" ", maxsplit=1)
    labels = [_ink(text, height*(.39 if typing else .51)) for text in parts]
    icon_width = .84*height if typing else 0.
    gap = height*.38
    content = icon_width + sum(x.width() for x in labels) + gap*(len(labels)-1)
    width = math.ceil(max(1.52*height, content + .88*height))
    image = surface(width, height, False)
    stroke = max(.8, height/38.)
    rect = QRectF(stroke/2, stroke/2, width-stroke, height-stroke)
    with painting(image) as p:
        p.setBrush(color("#141922", fill))
        p.setPen(QPen(color("#FFFFFF", .48*min(1., fill/.81)), stroke))
        p.drawRoundedRect(rect, height/2, height/2)
        x = (width-content)/2 + icon_width
        for i, label in enumerate(labels):
            if i:
                p.fillRect(QRectF(x+gap/2-stroke/2, height*.225, stroke, height*.55), color("#FFFFFF", .33))
                x += gap
            p.drawImage(QPointF(x, (height-label.height())/2), label)
            x += label.width()
    return image


def _window(project, item):
    start, end = item["start"], item["start"]+item["duration"]
    if not item.get("group_id"):
        return start, end
    segments = sorted((e for e in project.get("effects", ()) if e.get("type") == "key" and
                       e.get("group_id") == item["group_id"] and e.get("activity") == item["activity"]
                       and e.get("enabled", True) and not e.get("hidden")), key=lambda e:e["start"])
    for part in reversed(segments):
        if abs(part["start"]+part["duration"]-start) < 1e-7:
            start = part["start"]
    for part in segments:
        if abs(part["start"]-end) < 1e-7:
            end += part["duration"]
    return start, end


def key_layout(project, item, style, t, width, height, cache=None, caption=None):
    if not style.get("key_visible", True) or not item or not item.get("activity"):
        return None
    start, end = _window(project, item)
    duration = end-start
    if duration <= 0:
        return None
    enter = (t-start)/min(.39, duration*.62)
    leave = (end-t)/min(.205, duration*.32)
    visibility = min(eased(enter, "custom", _EASE), 1.-eased(1.-leave, "custom", _EASE))
    alpha = visibility*effect_alpha(item, t)*clamp(style["key_opacity"])
    if alpha <= .001:
        return None
    h = round(clamp(min(.074*height, .094*width)*clamp(style["key_scale"], .5, 1.6), 10., 480.))
    typing = item["activity"] == "typing"
    title = str(item.get("text") or activity_label(item["activity"])).strip()[:28]
    fill = clamp(style["key_background_opacity"])
    key = ("keyplate", typing, title, h, round(fill*255))
    if cache is not None and key in cache:
        image = cache[key]
        cache.move_to_end(key)
    else:
        image = _plate(typing, title, h, fill)
        if cache is not None:
            while cache and (len(cache) >= 96 or sum(v.sizeInBytes() for v in cache.values()) +
                             image.sizeInBytes() > 24 << 20):
                cache.popitem(last=False)
            cache[key] = image
    w = image.width()
    x, top = width*.96-w, height*.05
    if caption and caption.adjusted(-h*.22, -h*.3, h*.22, h*.3).intersects(QRectF(x, top, w, h)):
        top = min(height - h*1.1, caption.bottom()+.3*h)
    offset = 1.-visibility
    scale = 1.-.06*offset
    rect = QRectF(round(x)+offset*(.44*h+.03*w), round(top)+.03*h*offset, w*scale, h*scale)
    phase = int(((t-start) % 1.)*30)/30 if typing else None
    return rect, image, alpha, phase, scale, fill


def draw_key(canvas, renderer, item, style, t, caption):
    entry = key_layout(renderer.project, item, style, t, canvas.width(), canvas.height(), renderer._text, caption)
    if not entry:
        return
    rect, image, alpha, phase, scale, fill = entry
    renderer.geometry["key"] = list(rect.getRect())
    if item.get("id") is not None:
        renderer.geometry["overlays"][item["id"]] = list(rect.getRect())
    radius = rect.height()/2
    outline = shaped(rect, radius)
    pad = max(2, math.ceil(radius*.48))
    region = rect.toAlignedRect().adjusted(-pad, -pad, pad, pad).intersected(canvas.rect())
    if region.isEmpty():
        return
    blur = blurred(canvas.copy(region), .18*rect.height()) if fill > .01 else None
    with painting(canvas) as painter:
        if blur:
            from .overlays import _shadow
            painter.setOpacity(alpha*min(1., fill/.81))
            _shadow(painter, outline, {"shadow": .38, "shadow_radius": .13, "shadow_y": .08}, rect.height())
            painter.setClipPath(outline)
            painter.drawImage(region.topLeft(), blur)
            painter.setClipping(False)
        painter.setOpacity(alpha)
        painter.drawImage(rect, image)
        if phase is not None:
            painter.translate(rect.topLeft())
            painter.scale(scale, scale)
            _symbol(painter, .44*image.height(), image.height(), phase)
