"""Matching DogSC's SubtitleRasterizer and EditorTitleArtwork canvas geometry."""
from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, QTextBoundaryFinder
from PySide6.QtGui import (QFont, QFontDatabase, QFontMetricsF, QGuiApplication,
                           QPainterPath, QPen)

from .drawing import color, painting, surface
from .geometry import clamp

_FAMILIES = {
    "system": ("Segoe UI", "Microsoft YaHei UI"),
    "rounded": ("Arial Rounded MT Bold", "Microsoft YaHei UI"),
    "serif": ("Georgia", "SimSun"),
    "mono": ("Consolas", "Courier New", "Microsoft YaHei UI"),
}
_TRACKING = {"bold": -.025, "spaced": .24, "chapter": .02, "serif": .08}


def fonts_available():
    return isinstance(QGuiApplication.instance(), QGuiApplication) and (
        QGuiApplication.platformName() != "offscreen" or bool(QFontDatabase.families()))


def _font(design, family, weight, pixels):
    font = QFont()
    families = list(_FAMILIES.get(design, _FAMILIES["system"]))
    if family:
        families.insert(0, family)
    font.setFamilies(families + ["Noto Sans SC", "Segoe UI Emoji"])
    font.setPixelSize(pixels)
    font.setWeight(weight)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return font


@lru_cache(maxsize=64)
def _boundaries(text):
    """Qt offsets are UTF-16 indices. Return Python indices at grapheme boundaries."""
    iterator = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    ends = [0]
    cursor = 0
    for i, char in enumerate(text):
        cursor += 2 if ord(char) > 0xffff else 1
        iterator.setPosition(cursor)
        if iterator.isAtBoundary():
            ends.append(i+1)
    return tuple(ends)


def cue_phase(text, elapsed, remaining, animation):
    """A typed caption reserves all its space and never hides the translation."""
    exit_progress = clamp(remaining / .28)
    if animation == "typewriter":
        bounds = _boundaries(text)
        count = len(bounds)-1
        amount = clamp(elapsed / clamp(count * .045, .01, 1.2))
        return bounds[int(count * amount)], exit_progress, 1., 0.
    if animation not in ("fade", "rise", "pop"):
        return None, 1., 1., 0.
    eased = 1 - (1 - min(clamp(elapsed / .28), exit_progress)) ** 3
    return (None, eased, .86 + .14 * eased if animation == "pop" else 1.,
            (1 - eased) * .35 if animation == "rise" else 0.)


def caption(text, second, size, limit, family, bold, fill, edge, outline, box, box_color, align,
            design, visible):
    # Measuring at a common em and applying a fractional scale avoids integer
    # point-size jumps when a line just exceeds the maximum width.
    weight = (QFont.Weight.Bold if family else QFont.Weight.DemiBold) if bold else QFont.Weight.Normal
    em = 128
    font = _font(design, family, weight, em)
    metrics = QFontMetricsF(font)
    primary, translation = (" ".join(line.splitlines()) for line in (text, second))

    def line(phrase, base):
        width = max(0., metrics.horizontalAdvance(phrase))
        ratio = min(base / em, limit / width) if width else base / em
        return em * ratio, width * ratio

    a, wa = line(primary, size)
    b, wb = line(translation, size * .72)
    padding = size * .45
    row = (b * 1.30 + size * .12) if translation else 0.
    w = min(16384, max(1, math.ceil(max(wa, wb) + padding * 2 + outline * 2)))
    h = min(8192, max(1, math.ceil(a * 1.25 + row + padding * 1.1 + outline * 2)))
    image = surface(w, h, False)
    with painting(image) as painter:
        if box > .001:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(box_color, box))
            painter.drawRoundedRect(QRectF(0, 0, w, h), size * .3, size * .3)
        painter.setFont(font)
        painter.setPen(color(fill))

        def paint(phrase, px, width, y):
            if not phrase or not px:
                return
            x = {"left": padding + outline, "right": w - padding - outline - width}.get(align, (w - width)/2)
            painter.save()
            painter.translate(x, y)
            painter.scale(px/em, px/em)
            if outline:
                path = QPainterPath()
                path.addText(0., 0., font, phrase)
                pen = QPen(color(edge), 2 * outline * em / px)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.strokePath(path, pen)
            painter.drawText(QPointF(0., 0.), phrase)
            painter.restore()

        baseline = h - (padding * .55 + b * .32) - outline
        if translation:
            paint(translation, b, wb, baseline)
        y = baseline - row - a * .08 if translation else (h + a * .72)/2
        paint(primary[:visible], a, wa, y)
    return image


def card_fields(fx):
    text = " ".join(str(fx.get("text") or "").splitlines()).strip()
    face = fx.get("face") if fx.get("face") in _TRACKING else "bold"
    return text, face, str(fx.get("color") or "#FFFFFF").upper()


def original_card(fx):
    return bool(fx.get("path") and list(card_fields(fx)) == fx.get("card_original"))


def card_font(face, em):
    """Share the same tracking and face with the live title-color sample."""
    design = {"chapter": "mono", "serif": "serif"}.get(face, "system")
    weight = {"bold": QFont.Weight.Black, "spaced": QFont.Weight.DemiBold}.get(face, QFont.Weight.Bold)
    font = _font(design, "", weight, em)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, em * _TRACKING.get(face, -.025))
    return font


def artwork(text, face, ink):
    """Transparent, tightly measured single-line title, shared with package save."""
    if not fonts_available():
        from .titles import _headless_title
        return _headless_title(text, "", 240, 2880, "", True, ink, "", 0, 0., "", "center")
    em = 240
    font = card_font(face, em)
    shape = QFontMetricsF(font).tightBoundingRect(text)
    width = max(shape.width() + em * .32, em * 3.2)
    height = max(shape.height() + em * .32, em * 1.18)
    scale = min(1., 2880/width, 1024/height)
    w, h = math.ceil(width * scale), math.ceil(height * scale)
    image = surface(w, h, False)
    with painting(image) as painter:
        painter.translate(w/2, h/2)
        painter.scale(scale, scale)
        painter.setFont(font)
        painter.setPen(color(ink))
        painter.drawText(-shape.center(), text)
    return image


def cached(cache, key, generate):
    if key not in cache:
        image = generate()
        while cache and (len(cache) >= 96 or
                         sum(v.sizeInBytes() for v in cache.values()) + image.sizeInBytes() > 24 << 20):
            cache.popitem(last=False)
        cache[key] = image
    cache.move_to_end(key)
    return cache[key]

