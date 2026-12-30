"""Unicode titles, keyboard hints and bilingual captions for preview/export."""
from __future__ import annotations

import os
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath, QPen, QTransform

from .drawing import color, painting, surface
from .geometry import clamp, effect_alpha, smooth
from .media import as_qimage
from .typography import cached, caption, cue_phase, fonts_available

_FAMILIES = ["Microsoft YaHei UI", "Noto Sans SC", "Segoe UI", "Segoe UI Emoji"]


def _lines(text, measure, limit):
    """Keep explicit line breaks. Wrap CJK by glyph and Latin at spaces."""
    lines = []
    for raw in str(text).replace("\r", "").split("\n"):
        line = raw.strip()
        while len(line) > 1 and measure(line) > limit and len(lines) < 48:
            low, high = 1, len(line)
            while high - low > 1:
                mid = (high + low) // 2
                if measure(line[:mid]) <= limit:
                    low = mid
                else:
                    high = mid
            space = line.rfind(" ", low // 2, low + 1)
            cut = space if space > 0 else low
            lines.append(line[:cut])
            line = line[cut:].lstrip()
        if line:
            lines.append(line)
        if len(lines) >= 48:
            break
    return lines


def _qt_title(text, second, size, limit, family, bold, fill, edge, outline, box, box_color, align):
    lines = []
    extent = 0.
    for phrase, factor in ((text, 1.), (second, .80)):
        if not phrase:
            continue
        font = QFont()
        font.setFamilies(([family] if family else []) + _FAMILIES)
        font.setPixelSize(max(1, round(size * factor)))
        font.setBold(bool(bold))
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        metrics = QFontMetricsF(font)
        for line in _lines(phrase, metrics.horizontalAdvance, limit):
            width = metrics.horizontalAdvance(line)
            lines.append((font, line, width, metrics.ascent(), metrics.height()))
            extent = max(extent, width)
    if not lines:
        return surface(1, 1, False)
    pad_x, pad_y = round(.38 * size + outline + 2), round(.18 * size + outline + 2)
    w = min(16_384, max(1, round(extent + 2 * pad_x)))
    h = min(8192, max(1, round(sum(line[-1] for line in lines) + 2 * pad_y)))
    image = surface(w, h, False)
    with painting(image) as painter:
        pen = QPen(color(edge), max(0., 2 * outline))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if box > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(box_color, box))
            painter.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), size * .24, size * .24)
        y = pad_y
        for font, line, width, ascent, height in lines:
            x = {"left": pad_x, "right": w - pad_x - width}.get(align, (w - width) / 2)
            if outline > 0:
                shape = QPainterPath()
                shape.addText(x, y + ascent, font, line)
                painter.strokePath(shape, pen)
            painter.setFont(font)
            painter.setPen(color(fill))
            painter.drawText(QPointF(x, y + ascent), line)
            y += height
    return image


def _headless_title(text, second, size, limit, family, bold, fill, edge, outline, box, box_color, align):
    # CLI workers may have no QApplication. Never initialize the GUI from a
    # render thread. Pillow/Freetype is a deterministic fallback in that case.
    from PIL import Image, ImageDraw, ImageFont

    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    font_path = next((p for p in (fonts / ("msyhbd.ttc" if bold else "msyh.ttc"),
                                  fonts / "msyh.ttc", fonts / "segoeui.ttf",
                                  Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
                      if p.is_file()), None)
    lines, extent = [], 0.
    for phrase, factor in ((text, 1.), (second, .8)):
        if not phrase:
            continue
        px = max(1, round(size * factor))
        font = ImageFont.truetype(str(font_path), px) if font_path else ImageFont.load_default(size=px)
        for line in _lines(phrase, font.getlength, limit):
            width = font.getlength(line)
            lines.append((line, font, width, round(px * 1.33)))
            extent = max(extent, width)
    pad_x, pad_y = round(.38 * size + outline + 2), round(.18 * size + outline + 2)
    w = min(16_384, max(1, round(extent + 2 * pad_x)))
    h = min(8192, max(1, round(sum(line[-1] for line in lines) + 2 * pad_y)))
    image = Image.new("RGBA", (w, h))
    painter = ImageDraw.Draw(image)
    if box:
        painter.rounded_rectangle((1, 1, w - 2, h - 2), radius=size * .24,
                                  fill=color(box_color, box).getRgb())
    y = pad_y
    for line, font, width, height in lines:
        x = {"left": pad_x, "right": w - pad_x - width}.get(align, (w - width) / 2)
        painter.text((x, y + height / 2), line, fill=color(fill).getRgb(), font=font, anchor="lm",
                     stroke_width=round(outline), stroke_fill=color(edge).getRgb())
        y += height
    return as_qimage(cv2.cvtColor(np.array(image), cv2.COLOR_RGBA2BGRA))


def draw_title(painter, fx, t, cache, *, canvas=None):
    """Return the exact transformed label bounds. A null painter only measures."""
    if canvas is None:
        canvas = painter.device()
    width, height = canvas.width(), canvas.height()
    elapsed = max(0., t - fx["start"])
    kind = fx.get("type", "text")
    subtitle, key = kind == "subtitle", kind == "key"
    unit = (height if subtitle else min(width, height)) / 1080
    text = str(fx.get("text") or "")
    second = str(fx.get("second") or fx.get("secondary") or "") if fx.get("second_visible", True) else ""
    if not text and not second:
        return
    animation = fx.get("animation", fx.get("entrance", "none"))
    intro = smooth(elapsed / max(.001, min(.30, fx["duration"] * .45)))
    scale = 1.
    offset = 0.
    opacity = effect_alpha(fx, t)
    visible = None
    if subtitle:
        visible, alpha, scale, offset = cue_phase(text, elapsed, fx["duration"] - elapsed, animation)
        opacity *= alpha
    elif animation == "typewriter":
        count = max(1, round(len(text) * min(1., elapsed / max(.001, fx["duration"] * .55))))
        text = text[:count]
        second = second[:max(1, round(len(second) * count / max(1, len(fx.get("text", "")))))]
    elif animation in ("fade", "rise", "pop"):
        opacity *= intro
        if animation == "rise":
            offset = (1 - intro) * .036 * height
        elif animation == "pop":
            scale = .74 + .26 * intro + .10 * (4 * intro * (1 - intro))
    if opacity <= 0:
        return
    size = clamp(float(fx.get("size", 32.4 if subtitle else 52)) * unit, 1, min(height, 1024))
    limit = max(1, round(width * clamp(fx.get("w", .94) or .94, .01, 2)))
    if subtitle:
        size = max(8., size)
        limit = min(limit, .9 * width)
    spec = (text, second, size, limit, fx.get("font") or "", fx.get("bold", True),
            fx.get("color") or "#FFFFFF", fx.get("outline_color") or "#000000",
            clamp(float(fx.get("outline", 0)) * unit, 0, size),
            clamp(float(fx.get("box", 1 if subtitle else (.8 if key else 0)))),
            fx.get("box_color") or "#000000", fx.get("align", "center"))
    if subtitle and fonts_available():
        spec += (fx.get("font_design", "system"), visible)
        image = cached(cache, spec, lambda: caption(*spec))
    else:
        if subtitle and visible is not None:
            spec = (text[:visible],) + spec[1:]
        image = cached(cache, spec, lambda: (_qt_title if fonts_available() else _headless_title)(*spec))
    x = width * fx.get("x", .5)
    y = height * fx.get("y", (.95 if subtitle else .81 if key else .5))
    if subtitle:
        if fx.get("anchor", "bottom") == "bottom":
            y -= image.height() / 2
        else:
            y = clamp(y, image.height() / 2, max(image.height() / 2, height - image.height() / 2))
        offset *= image.height()
    y += offset
    transform = QTransform.fromTranslate(x, y)
    transform.rotate(float(fx.get("rotation", 0)))
    transform.scale(scale, scale)
    rect = QRectF(-image.width()/2, -image.height()/2, image.width(), image.height())
    if painter is not None:
        painter.save()
        try:
            painter.setOpacity(opacity * painter.opacity())
            painter.setWorldTransform(transform, True)
            painter.drawImage(rect.topLeft(), image)
        finally:
            painter.restore()
    return transform.mapRect(rect)

