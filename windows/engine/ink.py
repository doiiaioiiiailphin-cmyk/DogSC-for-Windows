"""Raster backend for the original DogSC InkRenderer / InkCanvasGeometry.

The Swift drawings, including pressure, nonlinear timing, gradients, widths,
click positions and curve sampling, are linked into the recorder core.
"""
from __future__ import annotations
import ctypes as c
import json
import math
from collections import OrderedDict
from copy import deepcopy
from functools import lru_cache
from threading import Lock

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QTransform

from .drawing import blurred, painting, surface
from .errors import EngineError
from .geometry import source_time, visual_transition
from .native_core import library


@lru_cache(maxsize=1)
def _bindings():
    dll = library()
    try:
        read, paint, edit = dll.dogsc_ink_catalog, dll.dogsc_ink_draw, dll.dogsc_ink_edit
    except AttributeError as exc:
        raise EngineError("DogSC 贴图组件版本不匹配。") from exc
    read.argtypes = [c.c_void_p, c.c_ssize_t]
    paint.argtypes = [c.c_char_p, c.c_ssize_t, c.c_double, c.c_double, c.c_int32, c.c_double,
                      c.POINTER(c.c_double), c.c_ssize_t]
    edit.argtypes = [c.c_char_p, c.c_ssize_t, c.c_void_p, c.c_ssize_t]
    read.restype = paint.restype = edit.restype = c.c_ssize_t
    return read, paint, edit


@lru_cache(maxsize=1)
def _catalog():
    data = c.create_string_buffer(65536)
    n = _bindings()[0](data, len(data))
    items = json.loads(data[:n])
    for item in items:
        item["title"] = item["name"] + " · " + item["styleName"]
    return {item["id"]: item for item in items}


def catalog():
    return deepcopy(_catalog())


def design_for(key):
    if key not in _catalog():
        raise ValueError("贴图不存在")
    return deepcopy(_catalog()[key]["design"])


def is_ink(fx):
    design = fx.get("design")
    return (isinstance(design, dict) and isinstance(design.get("motion"), dict)
            and str(design.get("symbol")).startswith("ink."))


def annotation_title(design, localize):
    key = design["symbol"] + "." + design["motion"]["style"]
    record = _catalog().get(key)
    if record is None:
        return localize("贴图")
    title = design.get("text") if design["symbol"] == "ink.bubble" else None
    return (title or localize(record["name"])) + " · " + localize(record["styleName"])


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def edit_handles(item, canvas, center, scale, handle=-1, dx=0., dy=0.):
    request = _json(dict(design=item["design"], width=item["w"], x=item["x"], y=item["y"],
                         angle=math.radians(item.get("rotation", 0)), scale=scale, canvasW=canvas[0],
                         canvasH=canvas[1], centerX=center.x(), centerY=center.y(), handle=handle, dx=dx, dy=dy))
    buf = c.create_string_buffer(8192)
    count = _bindings()[2](request, len(request), buf, len(buf))
    if not count:
        raise ValueError("无效的贴图")
    return json.loads(buf[:count])


def _sample(src, width, sample, use_time, angle):
    fn = _bindings()[1]
    buffer = (c.c_double * 8192)()
    n = fn(src, len(src), width, sample, int(use_time), angle, buffer, len(buffer))
    if -1_000_000 < n < 0:
        buffer = (c.c_double * -n)()
        n = fn(src, len(src), width, sample, int(use_time), angle, buffer, len(buffer))
    if n < 7:
        raise ValueError("无效的贴图")
    return buffer[:n]


class _Context:
    """Decode one Swift path stream. Painter state never crosses threads."""
    def __init__(self, painter, data):
        self.p, self.v, self.pos = painter, data, 7

    def one(self):
        self.pos += 1
        return self.v[self.pos-1]

    def take(self, n):
        self.pos += n
        return self.v[self.pos-n:self.pos]

    def color(self):
        r, g, b, a = self.take(4)
        return QColor.fromRgbF(r, g, b, a) if a >= 0 else None

    def path(self):
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        n = int(self.one())
        end = self.pos + n
        while self.pos < end:
            op = self.one()
            if op == 0:
                path.moveTo(*self.take(2))
            elif op == 1:
                path.lineTo(*self.take(2))
            elif op == 2:
                path.quadTo(*self.take(4))
            elif op == 3:
                path.cubicTo(*self.take(6))
            elif op == 4:
                path.closeSubpath()
            elif op == 5:
                path.addEllipse(QRectF(*self.take(4)))
            elif op == 6:
                path.addRoundedRect(QRectF(*self.take(4)), *self.take(2))
            elif op == 7:
                count = int(self.one())
                points = self.take(2*count)
                path.addPolygon(QPolygonF([QPointF(x, y) for x, y in zip(points[::2], points[1::2])]))
            else:
                raise ValueError("InkPath opcode")
        return path

    @staticmethod
    def pen(tone, width):
        return QPen(tone, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

    def shadow(self, shadow, path, width):
        depth, blur, shade = shadow
        matrix = self.p.worldTransform()
        ratio = math.sqrt(abs(matrix.determinant()))
        sigma = max(.1, blur * ratio / 2)
        pad = math.ceil(sigma * 3 + width * ratio / 2 + 2)
        rect = matrix.mapRect(path.boundingRect()).adjusted(-pad, -pad, pad, pad).toAlignedRect()
        if rect.isEmpty() or rect.width()*rect.height() > 12_000_000:
            return
        image = surface(rect.width(), rect.height(), False)
        with painting(image) as p:
            p.translate(-rect.x(), -rect.y())
            p.setWorldTransform(matrix, True)
            p.setPen(self.pen(shade, width) if width else Qt.PenStyle.NoPen)
            p.setBrush(shade)
            p.drawPath(path)
        self.p.save()
        self.p.resetTransform()
        self.p.drawImage(QPointF(rect.x(), rect.y()+depth*ratio), blurred(image, sigma))
        self.p.restore()

    def gradient(self):
        colors = [self.color() for _ in range(int(self.one()))]
        path = self.path()
        r = path.boundingRect()
        mid = r.center().x()
        gradient = QLinearGradient(mid - r.height()*.14, r.top(), mid + r.height()*.08, r.bottom())
        for i, color in enumerate(colors):
            gradient.setColorAt(i / (len(colors)-1), color)
        self.p.fillPath(path, gradient)

    def text(self):
        x, y, size, limit = self.take(4)
        tone = self.color()
        text = bytes(map(int, self.take(int(self.one())))).decode('utf8')
        font = QFont("Noto Sans SC")
        font.setPixelSize(128)
        font.setWeight(QFont.Weight.Bold)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        glyphs = QPainterPath()
        glyphs.addText(0., 0., font, text)
        box = glyphs.boundingRect()
        scale = min(size/128, limit/max(1., box.width()))
        transform = QTransform().translate(x, y).scale(scale, scale).translate(-box.center().x(), -box.center().y())
        self.p.fillPath(transform.map(glyphs), tone)

    def render(self):
        p = self.p
        shadows = [None]
        while self.pos < len(self.v):
            op = self.one()
            if op == 0:
                p.save()
                shadows.append(shadows[-1])
            elif op == 1:
                p.restore()
                shadows.pop()
            elif op == 2:
                p.translate(*self.take(2))
            elif op == 3:
                p.scale(*self.take(2))
            elif op == 4:
                p.rotate(math.degrees(self.one()))
            elif op == 5:
                p.setOpacity(self.one())
            elif op == 6:
                p.setWorldTransform(QTransform(*self.take(6)), True)
            elif op == 7:
                p.setClipPath(self.path(), Qt.ClipOperation.IntersectClip)
            elif op == 8:
                p.setClipRect(QRectF(*self.take(4)), Qt.ClipOperation.IntersectClip)
            elif op == 9:
                shadows[-1] = (*self.take(2), self.color())
            elif op == 10:
                self.gradient()
            elif op == 11:
                width, fill, line, path = self.one(), self.color(), self.color(), self.path()
                if shadows[-1]:
                    self.shadow(shadows[-1], path, width)
                p.setPen(self.pen(line, width) if line else Qt.PenStyle.NoPen)
                p.setBrush(fill if fill else Qt.BrushStyle.NoBrush)
                p.drawPath(path)
            elif op == 12:
                self.text()
            else:
                raise ValueError("InkContext opcode")


# Match the original's cost- and count-bounded cache. Never keep the
# in-between frames of the animated brush or a moving cursor.
_posters = OrderedDict()
_lock = Lock()


def _raster(values, factor, mirror, key):
    w, h = values[2:4]
    density = min(factor, 8192/max(w, h), math.sqrt(12_000_000/(w*h)))
    iw, ih = max(2, math.ceil(w*density)), max(2, math.ceil(h*density))
    ratio = min(iw/w, ih/h)
    ident = (key, iw, ih)
    if values[6] == 1:
        with _lock:
            if ident in _posters:
                _posters.move_to_end(ident)
                return QImage(_posters[ident]), ratio
    image = surface(iw, ih, False)
    if values[6] > 0:
        with painting(image) as p:
            p.translate(iw/2, ih/2)
            p.scale(-ratio if mirror else ratio, ratio)
            _Context(p, values).render()
    if values[6] == 1:
        with _lock:
            _posters[ident] = QImage(image)
            while len(_posters) > 96 or sum(v.sizeInBytes() for v in _posters.values()) > 48*1024**2:
                _posters.popitem(last=False)
    return image, ratio


@lru_cache(maxsize=64)
def _poster(src, width):
    return _sample(src, width, 1, False, 0)


def thumbnail(design, width, pixels, progress=1.):
    src = _json(design)
    data = _poster(src, width) if progress >= 1 else _sample(src, width, progress, False, 0)
    return _raster(data, pixels/max(data[2:4]), design.get("mirrored"), (src, width))[0]


def _paint_raster(painter, rect, image):
    # QPainter samples only four neighbours when scaling. For an odd-sized
    # source an entire thin underline can land between the destination rows.
    # Use Qt's area filter for minification, keeping the floating-point extent.
    dpr = painter.device().devicePixelRatioF()
    w, h = max(1, math.ceil(rect.width()*dpr)), max(1, math.ceil(rect.height()*dpr))
    if w < image.width()*.8 and h < image.height()*.8:
        image = image.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(rect, image)


def guide(painter, item, time, center, scale):
    """Draw the final pose in the selection chrome only (InkCanvasHandles)."""
    design, width = item["design"], item["w"]
    pen = design["motion"]
    elapsed = source_time(item, time)-pen["delay"]
    if elapsed >= pen["duration"]:
        return
    progress = 0. if elapsed <= 0 else elapsed/pen["duration"]
    src = _json(design)
    image, ratio = _raster(_poster(src, width), max(1., scale*2), design.get("mirrored"), (src, width))
    w, h = image.width()*scale/ratio, image.height()*scale/ratio
    painter.save()
    painter.translate(center)
    painter.rotate(item.get("rotation", 0.))
    painter.setOpacity(.64 if not progress else .26*(1-progress))
    _paint_raster(painter, QRectF(-w/2, -h/2, w, h), image)
    painter.restore()


def draw(canvas, renderer, fx, t, *, measure=False):
    from .inspection import overlay_bounds
    from .overlays import _shadow
    anim, fraction, alpha = visual_transition(fx, t)
    if alpha <= .001:
        return
    design, width = fx["design"], fx["w"]
    deg = float(fx.get("rotation", 0))
    angle = math.radians(deg)
    cw, ch = canvas.width(), canvas.height()
    cx, cy = fx.get("x", .5)*cw, fx.get("y", .5)*ch
    scale = 1.
    if anim == "native":
        dx, dy, scale = fx["_layer_transform"]
        cx += dx*cw
        cy += dy*ch
    elif anim == "pop":
        scale = .72 + .28*fraction
    unit = cw*scale/1920
    if design["symbol"] == "ink.pointer":
        cx += (.40*math.cos(angle)-.46*math.sin(angle))*width*cw*scale
        cy += (.40*math.sin(angle)+.46*math.cos(angle))*width*cw*scale
    src = _json(design)
    pen = design["motion"]
    local = source_time(fx, t)
    if measure or local >= pen["duration"] + pen["delay"]:
        values = _poster(src, width)
    else:
        values = _sample(src, width, local, True, angle)
    sw, sh = values[0]*unit, values[1]*unit
    transform = QTransform().translate(cx, cy).rotate(deg)
    overlay_bounds(renderer.geometry, fx, transform.mapRect(QRectF(-sw/2, -sh/2, sw, sh)))
    if renderer.geometry is not None and fx.get("id"):
        renderer.geometry.setdefault("sticker_boxes", {})[fx["id"]] = (cx, cy, sw, sh, deg)
    if measure or values[6] <= 0:
        return
    frame, ratio = _raster(values, max(1., unit), design.get("mirrored"), (src, width))
    w, h = frame.width()*unit/ratio, frame.height()*unit/ratio
    target = QRectF(-w/2, -h/2, w, h)
    with painting(canvas) as p:
        p.setOpacity(alpha)
        p.translate(cx + values[4]*unit, cy + values[5]*unit)
        p.rotate(deg)
        if fx.get('shadow', 0):
            path = QPainterPath()
            path.addRect(target)
            _shadow(p, path, fx, cw/1920, frame)
        _paint_raster(p, target, frame)



def paint_preview(painter, rect, design, width, progress=1., rotation=None):
    """InkArtworkPreview fits every frame against the same reference bounds."""
    kind = design["symbol"][4:]
    src = _json(design)
    reference = (_sample(src, width, 0, False, 0) if kind in ("focus", "marker", "encircle")
                 else _poster(src, width))
    rotation = (-18. if kind == "arrow" else 0.) if rotation is None else rotation
    angle = math.radians(rotation)
    co, si = abs(math.cos(angle)), abs(math.sin(angle))
    fw, fh = reference[2:4]
    scale = min(rect.width()/(co*fw+si*fh), rect.height()/(si*fw+co*fh))
    if scale <= 0 or progress <= 0:
        return
    data = _poster(src, width) if progress >= 1 else _sample(src, width, progress, False, angle)
    image, density = _raster(data, max(.1, scale*2), design.get("mirrored"), (src, width))
    w, h = image.width()*scale/density, image.height()*scale/density
    painter.save()
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    painter.translate(rect.center() + QPointF(data[4]*scale, data[5]*scale))
    painter.rotate(rotation)
    _paint_raster(painter, QRectF(-w/2, -h/2, w, h), image)
    painter.restore()
