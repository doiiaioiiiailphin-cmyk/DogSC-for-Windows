"""Keep SharedFrameChromeRenderer's card and adapt only its desktop controls."""
from __future__ import annotations

from functools import lru_cache
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen

from .errors import EngineError
from .window_icon import scaled_icon

DESKTOP = frozenset(("windowLight", "windowDark", "browserLight", "browserDark"))
# Core Image graph opcodes from native-optics/Chrome.cpp. The glyph indices
# follow SharedFrameChromeRenderer.Glyph (also used by dogsc_chrome_path).
_TRANSFORM, _BLEND, _SOLID, _OVER, _CORNER = 1, 5, 6, 7, 10
_GLYPH, _CAPTION, _ICON = 12, 13, 19
_BACK, _FORWARD, _SIDEBAR, _LOCK, _PLUS, _TABS = range(6)
_MINIMIZE, _MAXIMIZE, _CLOSE = range(6,9)


def caption_buttons(p, right, y, step, color):
    # The inspector reduces the entire title bar to a few logical pixels.
    for i, action in enumerate(("minimize", "maximize", "close")):
        caption_symbol(p, action, right - (2.5-i)*step, y, step/1.7, color)


def caption_symbol(p, action, x, y, side, color):
    """Share the window mockup's outlines with interactive title bars."""
    pen = QPen(color, max(.65, side*.10))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = side * .32
    if action == "minimize":
        p.drawLine(QPointF(x-r, y), QPointF(x+r, y))
    elif action == "maximize":
        p.drawRoundedRect(QRectF(x-r, y-r, 2*r, 2*r), side*.12, side*.12)
    elif action == "restore":
        p.drawRoundedRect(QRectF(x-r, y-r*.48, 1.48*r, 1.48*r), side*.08, side*.08)
        p.drawPolyline([QPointF(x-r*.48, y-r*.48), QPointF(x-r*.48, y-r),
                        QPointF(x+r, y-r), QPointF(x+r, y+r*.48), QPointF(x+r*.48, y+r*.48)])
    elif action == "close":
        r *= .90
        p.drawLine(QPointF(x-r, y-r), QPointF(x+r, y+r))
        p.drawLine(QPointF(x+r, y-r), QPointF(x-r, y+r))


@lru_cache(maxsize=1)
def _button_paths():
    from .native_chrome import _commands
    # Use the original plus's horizontal stroke and the tab outline's
    # pen and corner radius. All three paths use the browser's glyph rasterizer.
    plus, tabs = _commands(_PLUS), _commands(_TABS)
    def point(op, x, y):
        return (op, x, y, 0., 0., 0., 0., 0.)
    line = (plus[0], *plus[-3:])
    box = (tabs[0], (4, .18, .18, .64, .64, *tabs[1][5:]), tabs[2])
    close = (plus[0], point(2, .21, .21), point(3, .79, .79),
             point(2, .21, .79), point(3, .79, .21), plus[-1])
    return ((_MINIMIZE, line), (_MAXIMIZE, box), (_CLOSE, close))


def _toolbar(rows):
    # Follow the composition edges, not absolute row numbers. The unmodified
    # Swift code draws the lights over a separator over the masked toolbar.
    for i in np.flatnonzero(rows[:, 0] == _OVER):
        lights, base = map(int, rows[i, 1:3])
        if rows[lights, 0] != _OVER or rows[base, 0] != _OVER:
            continue
        line, surface = map(int, rows[base, 1:3])
        if rows[line, 0] != _SOLID or rows[surface, 0] != _OVER:
            continue
        bar = rows[int(rows[surface, 1])]
        if bar[0] != _BLEND:
            continue
        white = rows[int(bar[3])]
        if white[0] == _SOLID and np.all(white[8:12] == 1) and np.allclose(white[4:7], rows[line, 4:7]):
            return lights, white[4:8]
    raise EngineError("无法定位窗口顶栏。")


def _placements(rows):
    # Swift omits the scale operation for a glyph at its exact raster size.
    # Follow either chain to the outer translation/clip.
    glyphs, title = {}, None
    parents = {int(rows[i,1]): i for i in np.flatnonzero(rows[:,0] == _TRANSFORM)}
    for i in np.flatnonzero((rows[:,0] == _GLYPH) | (rows[:,0] == _CAPTION)):
        image = rows[i]
        if i not in parents:
            continue
        while i in parents:
            i = parents[i]
        placement = rows[i]
        if image[0] == _GLYPH:
            glyphs[int(image[8])] = placement
        elif image[0] == _CAPTION:
            title = placement
    return glyphs, title


def _move(glyph, x, y, scale=1.):
    if glyph is None:
        return
    glyph[4:6] = (glyph[4:6] - glyph[12:14]) * scale + (x, y)
    glyph[6:8] *= scale
    glyph[8] = glyph[11] = scale
    glyph[12:14] = x, y


def _browser(rows, bar, margin, unit, buttons_left, glyphs, text):
    x, y, w, h = bar
    mid = x + w/2
    # Keep the five original symbols and their relative spacing. Move the
    # leading group into the former lights' space and the trailing group in.
    g = unit*.34
    left = x + margin
    plus = buttons_left - g*1.7
    tabs = plus - g*1.7
    for kind, start in ((_SIDEBAR, left), (_BACK, left+g*1.7), (_FORWARD, left+g*2.85),
                        (_TABS, tabs), (_PLUS, plus)):
        _move(glyphs.get(kind), start, y+(h-g)/2, unit/h)

    # Preserve the native field, lock and address unless the original layout
    # moved off centre or the text would encroach on the new button cluster.
    for index in np.flatnonzero(rows[:, 0] == _BLEND):
        blend = rows[index]
        mask = rows[int(blend[3])]
        if mask[0] != _CORNER or not math.isclose(mask[11], h*.52):
            continue
        fx, fy, fw, fh, radius = mask[8:13]
        if not math.isclose(fy+fh/2, y+h/2):
            continue
        available = 2 * min(mid-left-g*3.85, tabs-mid) - unit*.9
        width = min(fw, max(1., available))
        start = mid - width/2
        if math.isclose(start, fx) and math.isclose(width, fw):
            break
        mask[8], mask[10], mask[12] = start, width, min(radius, width/2)
        l, r = math.floor(start)-1, math.ceil(start+width)+1
        for layer in (blend, mask, rows[int(blend[1])], rows[int(blend[2])]):
            layer[4], layer[6] = l, r-l
        if text is not None:
            lock = glyphs.get(_LOCK)
            inset = min(fh*.45, width*.12)
            gap = fh*.64 if lock is not None else 0.
            label_width = rows[int(text[1]), 6]
            inner = max(1., width-2*inset-gap)
            scale = min(1., inner / max(1., label_width))
            origin = mid - (gap+label_width*scale)/2
            _move(lock, origin, fy+fh*.30)
            text[4], text[6] = start, width
            text[8] = text[11] = scale
            text[12:14] = origin+gap, fy+(fh-rows[int(text[1]), 7]*scale)/2
        break


def decorate(rows, images, key, icon):
    lights, bar = _toolbar(rows)
    x, y, w, h = bar
    browser = key.startswith("browser")
    glyphs, title = _placements(rows)
    margin = min(.42*h, w*.10)
    unit = max(.01, min(h, (w-2*margin)/(10 if browser else 4.5)))
    g = unit*.34
    step = g*1.7
    buttons_left = x+w-margin-g-2*step
    controls_y = y+(h-g)/2
    if browser:
        _browser(rows, bar, margin, unit, buttons_left, glyphs, title)
    icon_size = max(1, round(unit*.48))
    zoom = max(1., icon_size/256)
    logo = None if browser or not icon else scaled_icon(icon, min(256, icon_size))
    if not browser and title is not None:
        start = x+margin
        if logo is not None:
            start += logo.width()*zoom + .2*unit
        title[12] = start
        title[4], title[6] = start, max(0., buttons_left-.4*unit-start)

    nodes, textures, mapped = [], {}, {}

    def emit(op, box, inputs=(), values=()):
        row = np.zeros(24, dtype=np.float64)
        row[0] = op
        row[1:4] = -1
        row[1:1+len(inputs)] = inputs
        row[4:8] = box
        row[8:8+len(values)] = values
        nodes.append(row)
        return len(nodes)-1

    def replacement():
        from .native_chrome import _raster_glyph
        color = QColor("#A4A4AB" if key.endswith("Dark") else "#6E6E76")
        tint = (*color.getRgbF()[:3], .82)
        for row in rows[rows[:,0]==_GLYPH]:
            if row[8] == _PLUS:
                tint = row[10:14]
                break
        pixels = max(1., min(1024., math.floor(h*.34*2+.5)/2))
        scale = g/pixels
        layer = None
        for i,(kind,path) in enumerate(_button_paths()):
            mask = _raster_glyph(path, pixels)
            side = mask.width()
            glyph = emit(_GLYPH, (-1, -1, side, side), values=(kind, pixels, *tint))
            textures[glyph] = mask
            tx = buttons_left + i*step
            box = (tx-scale, controls_y-scale, side*scale, side*scale)
            placed = emit(_TRANSFORM, box, (glyph,), (scale, 0, 0, scale, tx, controls_y))
            layer = placed if layer is None else emit(_OVER, bar, (placed, layer))
        if logo is not None:
            left, bottom = x+margin, y+(h-logo.height()*zoom)/2
            width, height = logo.width(), logo.height()
            if zoom == 1:
                left, bottom = round(left), round(bottom)
            box = (left,bottom,width*zoom,height*zoom)
            image = emit(_ICON, box if zoom==1 else (0,0,width,height))
            textures[image] = logo
            if zoom != 1:
                image = emit(_TRANSFORM, box, (image,), (zoom,0,0,zoom,left,bottom))
            layer = emit(_OVER, bar, (image, layer))
        return layer

    def copy(index):
        if index < 0:
            return -1
        if index not in mapped:
            if index == lights:
                mapped[index] = replacement()
            else:
                row = rows[index].copy()
                row[1:4] = [copy(int(i)) for i in row[1:4]]
                mapped[index] = len(nodes)
                if index in images:
                    textures[len(nodes)] = images[index]
                nodes.append(row)
        return mapped[index]

    # The traffic lights' gradients, gloss and strokes are the only discarded
    # subtree. Preserve the original outer mask, separators and light effects.
    copy(len(rows)-1)
    return np.asarray(nodes), textures
