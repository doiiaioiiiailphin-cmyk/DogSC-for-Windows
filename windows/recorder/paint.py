"""Qt translation of DogArtwork.swift, RecorderGlyph.swift and EditorDesignTokens.swift.

Artwork geometry and colours © DogSC contributors, MIT. See upstream LICENSE.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import (
    QColor, QColorSpace, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QTransform,
)

from ui_fonts import register_fonts, ui_font
from ui_popups import configure_tooltips, menu_highlight


def ink(hex_code, alpha=1.0) -> QColor:
    c = QColor(hex_code)
    c.setAlphaF(max(0., min(1., alpha)))
    return c


def font(px=13, weight=500, *, digits=False, family=None) -> QFont:
    f = QFont(family) if family else ui_font(digits=digits)
    f.setPixelSize(round(px))
    f.setWeight(QFont.Weight(weight))
    f.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
    return f


@lru_cache(4)
def _translations(path):
    from ui_shortcuts import catalog_text
    result = {}
    if path and path.is_file():
        for a,b in re.findall(r'^("(?:\\.|[^"\\])*")\s*=\s*("(?:\\.|[^"\\])*");',
                              path.read_text("utf8"),re.M):
            try:
                result[catalog_text(json.loads(a))] = catalog_text(json.loads(b))
            except ValueError:
                continue
    return result


class Palette:
    """Adaptive sRGB inks. Values deliberately match the editor."""
    def __init__(self, settings, resources=None):
        register_fonts(resources)
        self.settings = settings
        self.translation_path = Path(resources)/"en.lproj"/"Localizable.strings" if resources else None
        self.refresh()

    def refresh(self):
        settings = self.settings
        self.language = settings.value("ui/language", "zh")
        self.strings = _translations(self.translation_path) if self.language == "en" else {}
        self.reduced = settings.value("ui/reduced_motion", False, type=bool)
        mode = settings.value("ui/theme", "system")
        self.dark = mode == "dark" or (mode == "system" and
                                       QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        configure_tooltips(self.dark,self.language)
        def pair(day, night):
            return "#" + (night if self.dark else day)
        self.page = pair("F2F2F2", "0A0A0A")
        self.sheet = pair("FCFCFC", "141414")
        self.tools = pair("FFFFFF", "141414")
        self.raised = pair("FFFFFF", "222222")
        self.inset = pair("EBEBEB", "090909")
        self.title = pair("181C24", "F4F6F9")
        self.body = pair("3C424B", "CFD4DB")
        self.secondary = pair("5B626D", "AAB2BD")
        self.mark = pair("68717D", "939DAA")
        self.accent = pair("155FC5", "88C3FF")
        self.inverse = pair("FFFFFF", "09182F")
        self.signal = pair("B6352C", "FF9388")
        self.focus = pair("0953AD", "86C4FF")
        self.divider = pair("E5E7E9", "303235")
        self.well = pair("F1F2F3", "292A2B")
        self.wash = pair("E8EFFA", "202D37")

    def t(self, zh, en):
        if self.language != "en":
            return zh.removeprefix("开关状态 · ")
        return self.strings.get(zh, en)

    def style(self):
        return f"""
        QLabel {{ color:{self.title}; background:transparent; border:0; }}
        QLineEdit, QPlainTextEdit, QKeySequenceEdit, QSpinBox, QComboBox {{
            color:{self.title}; background:{self.well}; padding:5px 8px;
            border:1px solid transparent; border-radius:7px;
            selection-background-color:{self.accent}; selection-color:{self.inverse};
        }}
        QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {{
            border:1px solid {self.accent};
        }}
        QMenu, QComboBox QAbstractItemView {{
            color:{self.title}; background:{self.raised}; border:1px solid {self.divider};
            padding:5px; selection-color:white; selection-background-color:{menu_highlight(self.dark)};
        }}
        QMenu::item {{padding:7px 19px; border-radius:5px;}}
        QMenu::item:selected {{color:white; background:{menu_highlight(self.dark)};}}
        QSlider::groove:horizontal {{ height:4px; background:{self.divider}; border-radius:2px;}}
        QSlider::sub-page:horizontal {{background:{self.accent}; border-radius:2px;}}
        QSlider::handle:horizontal {{background:{self.raised}; width:12px; height:12px;
                                     margin:-5px 0; border:1px solid {self.accent}; border-radius:7px;}}
        QScrollBar:vertical {{border:none; background:transparent; width:8px; margin:0;}}
        QScrollBar::handle:vertical {{background:{self.divider}; min-height:18px; border-radius:4px;}}
        QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0;}}
        QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {{background:none;}}
        """


def rounded_path(r, radius, other=None):
    """Use RecorderStyle.shell and the upstream take outline for unequal corners."""
    if other is not None:
        from studio.theme import native_paths, VECTORS
        name = "take.ready" if other > radius else "take.stop"
        width = VECTORS[name]["width"]
        transform = QTransform.fromTranslate(r.x(), r.y()).scale(r.width()/width, r.height()/width)
        return transform.map(native_paths(name)[0])
    from ui_motion import continuous
    length = min(r.width(),r.height())
    path = QPainterPath()
    if length <= 0:
        return path
    if radius <= 0:
        path.addRect(r)
    elif 2*radius >= length:
        # A circular button or the capsule-shaped grip.
        if r.width() == r.height():
            path.addEllipse(r)
        else:
            path.addRoundedRect(r,length/2,length/2)
    elif 2 <= radius <= 24 and int(radius)==radius:
        return continuous(r,int(radius))
    elif 2 <= radius < 24 and radius % 1 == .5:
        return continuous(r.adjusted(-.5,-.5,.5,.5),int(radius+.5),1)
    else:
        # Small-screen layout scales the same native corner along both axes.
        original = min(24,max(2,round(radius)))
        factor = radius/original
        local = QRectF(0.,0.,r.width()/factor,r.height()/factor)
        return QTransform.fromTranslate(r.x(),r.y()).scale(factor,factor).map(continuous(local,original))
    return path


_RECORDER_MARKS = {"display", "window", "region", "phone", "camera", "mic", "speaker",
                   "dots", "arrows", "note", "pause", "play"}
# Local control identifiers resolve to the app's own marks, never a system fallback.
_RECORDER_IDS = {"device": "phone", "memo": "note"}
_APP_MARKS = {"again": "refresh", "left": "arrowLeft", "right": "arrowRight", "edit": "editorLayout",
              "alert": "warning", "next": "chevron", "up": "chevronUp", "down": "chevronDown",
              "beauty": "sparkle", "marker": "bookmark", "home": "chevronLeft", "theme": "appearance"}


def daylight(p, cx, cy, size, phase, color):
    from studio.drawing import daylight as paint_daylight
    paint_daylight(p, QRectF(cx-size/2, cy-size/2, size, size), phase, color)


@lru_cache(8)
def quit_label(language, dark, scale):
    """Original localized HStack with its system power symbol, at native DPR."""
    scheme = "dark" if dark else "light"
    locale = "en" if language == "en" else "zh"
    asset = Path(__file__).with_name("viewfinder") / f"quit-{locale}-{scheme}-{scale}.png"
    image = QImage(str(asset))
    image.setDevicePixelRatio(scale)
    return image


def glyph(p: QPainter, name, x, y, size=16, color="#181C24", muted=False):
    if not name or size <= 0:
        return
    from studio.theme import glyph as app_glyph, color_artwork
    rect = QRectF(x-size/2, y-size/2, size, size)
    if name in ("radio", "radio-on"):
        scheme = "dark" if QColor(color).lightnessF() > .5 else "light"
        selected = "true" if name == "radio-on" else "false"
        color_artwork(p, f"radio.{selected}.{scheme}", rect, 15)
        return
    if name in ("sun", "moon"):
        daylight(p, x, y, size, name == "moon", color)
        return
    name = _RECORDER_IDS.get(name, name)
    if name in _RECORDER_MARKS:
        if name == "arrows":
            rect = QRectF(x-size/2, y-size, size, 2*size)
        symbol = "recorder." + name + (".muted" if muted else "")
    else:
        symbol = _APP_MARKS.get(name, name.removeprefix("line:"))
    app_glyph(p, symbol, rect, color)


@lru_cache(1)
def portrait_paths():
    from studio.theme import native_paths, VECTORS
    paths = dict(zip((x["role"] for x in VECTORS["dogArtwork"]["layers"]), native_paths("dogArtwork")))
    return tuple(paths[k] for k in ("outer", "profile", "ear", "nose", "farEar", "collar"))


def dog_mark(p, x, y, size, palette):
    from studio.drawing import dog_mark as draw
    draw(p, QRectF(x, y, size, size), palette.dark)


@lru_cache(maxsize=16)
def _take_image(key, side):
    from studio.theme import original_image
    image = original_image(key, side, 2)
    srgb = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    if image.colorSpace().isValid() and image.colorSpace() != srgb:
        return image.convertedToColorSpace(srgb)
    return image


@lru_cache(maxsize=12)
def _take_layers(key, side):
    # RecorderTakeKey draws the foreground over the plate. SwiftUI applies
    # RecorderPressFeedback to both individually. Recover the antialiased
    # foreground coverage from the two colours in the original 2x artwork.
    image = _take_image(key, side)
    surface = image.copy()
    mark = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
    mark.fill(Qt.GlobalColor.transparent)
    cx, cy = image.width()//2, image.height()//2
    base = image.pixelColor(10, cy)
    symbol = image.pixelColor(cx, cy)
    # The glyphs use white on blue or navy on light blue. Red gives the
    # full contrast in light mode and blue gives it in dark mode.
    channel = QColor.red if symbol.red() > base.red() else QColor.blue
    start = channel(base)
    span = channel(symbol) - start
    if not span:
        return image, mark
    for y in range(cy-21, cy+21):
        for x in range(cx-21, cx+21):
            amount = (channel(image.pixelColor(x, y)) - start) / span
            if amount <= 0:
                continue
            surface.setPixelColor(x, y, base)
            symbol.setAlphaF(min(1., amount))
            mark.setPixelColor(x, y, symbol)
    return surface, mark


def take_key(p, cx, cy, stopping=False, preview=False, hovered=False, dark=False, disabled=False):
    from studio.theme import original_image
    state = "stop" if stopping else "preview" if preview else "ready"
    side = 36 if stopping else 38
    scheme = "dark" if dark else "light"
    key = f"take.{state}.{str(bool(hovered)).lower()}.{scheme}"
    if disabled and state == "ready":
        key = f"take.disabled.{scheme}"
    rect = QRectF(cx-side/2, cy-side/2, side, side)
    # RecorderViews.swift:501–502 centres 19 pt and 10 pt circles together.
    # The 1x SwiftUI capture rounds their origins in opposite directions.
    # Use the same native view at 2x where both diameters are even.
    p.save()
    try:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if disabled:
            p.drawImage(rect, original_image(key, side, 2))
        elif p.opacity() < 1.:
            for layer in _take_layers(key, side):
                p.drawImage(rect, layer)
        else:
            p.drawImage(rect, _take_image(key, side))
    finally:
        p.restore()


def _recorded_frame(name, elapsed):
    from bisect import bisect_right
    from studio.theme import _BUNDLE
    times = _BUNDLE["source"]["indicators"]["frames"].get(name)
    if times:
        return f"{name}.{max(0,bisect_right(times,max(0.,elapsed))-1)}"
    return None


def take_indicator(p, cx, cy, state, dark=False, reduced=False, elapsed=0., size=18):
    """RecorderTakeIndicator. Elapsed seconds restart with each state change."""
    from studio.theme import color_artwork
    if state not in ("preparing","live","paused","finishing"):
        raise ValueError(state)
    scheme = "dark" if dark else "light"
    pulse = (_recorded_frame(f"pulse.{scheme}",elapsed)
             if state=="live" and not reduced and 0<=elapsed<=.42 else None)
    side = 26 if pulse else 24
    scaled = side*size/18
    rect = QRectF(cx-scaled/2,cy-scaled/2,scaled,scaled)
    color_artwork(p,pulse or f"indicator.{state}.{scheme}",rect,side)
    if state in ("preparing","finishing"):
        # ActivityRing.Ring rotates the original 20 pt arc by -2pi per
        # 0.85 s in AppKit's up-positive coordinate system.
        p.save()
        p.translate(cx,cy)
        if not reduced:
            p.rotate((elapsed % .85)*360/.85)
        half = size*10/18
        color_artwork(p,f"arc.{scheme}",QRectF(-half,-half,2*half,2*half),20)
        p.restore()


def countdown_dial(p, cx, cy, seconds, dark=False, reduced=False, elapsed=0., initial=3):
    """Complete RecorderLeadInBar button including original dial and plate."""
    from studio.theme import color_artwork
    seconds = max(1,min(int(seconds),5))
    initial = 5 if initial==5 or seconds>3 else 3
    scheme = "dark" if dark else "light"
    frame = None if reduced else _recorded_frame(f"count.{initial}.{scheme}",elapsed)
    key = frame or f"dial.{initial}.{seconds}.{scheme}"
    color_artwork(p,key,QRectF(cx-18,cy-18,36,36),36)


def welcome_portrait(p, x, y, size, dark=False):
    """Complete original DogPortrait including its idle glow and shadow."""
    from studio.theme import color_artwork
    scheme = "dark" if dark else "light"
    color_artwork(p, f"dogPortrait.{scheme}", QRectF(x, y, size, size), 416)


def portrait(p, cx, cy, size, eye=1., shadow=.13, shine=None):
    from studio.drawing import dog_mark as draw
    from studio.theme import color_artwork
    if size <= 0:
        return
    rect = QRectF(cx-size/2, cy-size/2, size, size)
    if eye == 0:
        # FirstLaunchIntroduction.makePortrait uses the artwork without the
        # iris, which the calling transition supplies on a separate layer.
        color_artwork(p, "dogIntro", rect, 320)
    elif shadow <= 0:
        draw(p, rect)
    else:
        # Shadowed states are 320 pt artwork in a 416 pt transparent canvas.
        scheme = "dark" if shadow > .2 else "light"
        state = "true" if shine and shine[2] >= .5 else "false"
        extent = size * 416 / 320
        box = QRectF(cx-extent/2, cy-extent/2, extent, extent)
        color_artwork(p, f"dogShadow.{state}.{scheme}", box, 416)


def signature_image(size, color, scale=1):
    """The complete original DogSignature view, rendered at its two design sizes."""
    from PySide6.QtGui import QImage
    from studio.theme import original_image
    factor = 1 if scale <= 1 else 2
    source = original_image("dogSignature", size, factor)
    image = QImage(source.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(color))
    image.setAlphaChannel(source.convertToFormat(QImage.Format.Format_Alpha8))
    image.setDevicePixelRatio(factor)
    return image

