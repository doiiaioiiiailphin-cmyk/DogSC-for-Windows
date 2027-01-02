"""Use the original macOS view samples and Path records for editor controls."""
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPen
from .theme import color_artwork, glyph, ink


def pen(color, width):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def dog_mark(p, rect, dark=None):
    # DogMark.swift:11–19 has three different optical treatments.
    side = min(rect.width(), rect.height())
    if side <= 0:
        return
    options = (17, 18, 21, 24, 25) if side <= 25 else (26, 38, 40) if side <= 40 else (41, 43, 46, 66, 68, 320)
    original = min(options, key=lambda n: abs(side - n))
    scheme = "dark" if (ink.dark if dark is None else dark) else "light"
    color_artwork(p, f"dogMark.{original}.{scheme}", rect, original)


def window_mark(p, kind, rect):
    name = ("windowMark.close", "windowMark.minimize", "windowMark.zoom")[kind]
    glyph(p, name, rect, ink.inverse)


def phase_index(amount):
    return min(100, max(0, int(float(amount) * 100 + .5)))


def daylight(p, rect, phase, color=None):
    glyph(p, f"daylight.{phase_index(phase)}", rect, color or ink.body)


def shelf_symbol(p, page, rect, amount, color):
    if page == "stickers":
        # EditorShelfSymbol.stickers, in the original 22-point grid.
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPainterPath, QPen, QTransform
        u = min(1., max(0., amount))
        fold = 12.5 - u
        path = QPainterPath()
        path.moveTo(3.5, 8)
        path.quadTo(3.5, 3.5, 8, 3.5)
        path.moveTo(8, 3.5)
        path.lineTo(14, 3.5)
        path.quadTo(18.5, 3.5, 18.5, 8)
        path.lineTo(18.5, fold)
        path.quadTo(16.5, 16.5, fold, 18.5)
        path.lineTo(8, 18.5)
        path.quadTo(3.5, 18.5, 3.5, 14)
        path.lineTo(3.5, 8)
        path.moveTo(fold, 18.5)
        path.quadTo(fold-.5, fold-.5, 18.5, fold)
        transform = QTransform().translate(rect.x(), rect.y()).scale(rect.width()/22, rect.height()/22)
        p.strokePath(transform.map(path), QPen(QColor(color), 1.55+.25*u, Qt.PenStyle.SolidLine,
                                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        return
    phase = phase_index(amount)
    if page == "assistant":
        # EditorLibraryRail.swift:54–57 scales the shared sparkle as a whole.
        scale = .94 + .06 * phase / 100
        p.save()
        try:
            p.translate(rect.center())
            p.scale(scale, scale)
            icon_rect = QRectF(-rect.width()/2, -rect.height()/2, rect.width(), rect.height())
            glyph(p, "sparkle", icon_rect, color)
        finally:
            p.restore()
        return
    key = {"captions": "subtitles", "music": "sound"}.get(page, page)
    glyph(p, f"shelf.{key}.{phase}", rect, color)
