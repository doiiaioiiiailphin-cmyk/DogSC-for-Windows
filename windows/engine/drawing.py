"""Raster helpers, authored background palettes and card decorations."""
from __future__ import annotations

import math
from contextlib import contextmanager
from functools import lru_cache

import cv2
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QLinearGradient,
                           QPainter, QPainterPath, QTransform)

from .errors import EngineError
from .native_background import ANIMATED,paint as _pattern
from .geometry import clamp, fit_box
from .media import as_qimage, image_as_array


@contextmanager
def painting(image):
    painter = QPainter(image)
    if not painter.isActive():
        raise EngineError("无法分配画布，请降低画布分辨率。")
    try:
        painter.setRenderHints(QPainter.RenderHint.Antialiasing |
                               QPainter.RenderHint.SmoothPixmapTransform |
                               QPainter.RenderHint.TextAntialiasing)
        yield painter
    finally:
        painter.end()


def color(value, opacity=1.0):
    c = QColor(str(value))
    if not c.isValid():
        c = QColor("black")
    c.setAlphaF(clamp(c.alphaF() * opacity))
    return c


def surface(width, height, opaque=True):
    image = QImage(width, height, QImage.Format.Format_RGB32 if opaque
                   else QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise EngineError("没有足够的空间创建画布。")
    image.fill(Qt.GlobalColor.black if opaque else Qt.GlobalColor.transparent)
    return image


def shaped(rect, radius=0, ellipse=False):
    path = QPainterPath()
    if ellipse:
        path.addEllipse(rect)
    elif radius > 0:
        r = min(radius, rect.width() / 2, rect.height() / 2)
        path.addRoundedRect(rect, r, r)
    else:
        path.addRect(rect)
    return path


def blurred(image, radius):
    """Bound Gaussian cost independent of a large blur radius or 4K source."""
    if radius < .25:
        return image
    h, w = image.height(), image.width()
    pixels = image_as_array(image)
    step = max(1, round(radius / 3))
    if step > 1:
        pixels = cv2.resize(pixels, (max(1, w // step), max(1, h // step)),
                            interpolation=cv2.INTER_AREA)
    pixels = cv2.GaussianBlur(pixels, (0, 0), max(.1, radius / step),
                              borderType=cv2.BORDER_REPLICATE)
    if step > 1:
        pixels = cv2.resize(pixels, (w, h), interpolation=cv2.INTER_LINEAR)
    result = as_qimage(pixels, opaque=not image.hasAlphaChannel())
    if image.hasAlphaChannel():
        result.reinterpretAsFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return result


class Backdrop:
    """One static plate per renderer, not one plate for every slider value."""
    def __init__(self):
        self.key = self.image = None
        self._work = None

    def _copy(self):
        if self._work is None or self._work.size() != self.image.size():
            self._work = self.image.copy()
        else:
            # The returned BGR render owns its pixels. The private 32-bit
            # scratch surface is reused to avoid allocating 33 MB per 4K frame.
            np.copyto(image_as_array(self._work), image_as_array(self.image))
        return self._work

    def draw(self, style, media, t, w, h, screen=None, *, underlay=None, shadow=None):
        kind = style["background"]
        preset = style["pattern"]
        animated = kind in ("video", "blur") or (kind == "pattern" and
                    preset in ANIMATED)
        key = (w, h, kind, style["color"], style["color2"], style["angle"],
               preset, style["pattern_scale"], style["pattern_opacity"],
               style["image"], style["background_blur"], underlay)
        if not animated and self.key == key:
            return self._copy()
        image = surface(w, h)
        radius = max(0, style["background_blur"]) * min(w, h) / 1080
        if kind == "solid":
            image.fill(color(style["color"]))
        elif kind == "gradient":
            angle = math.radians(style["angle"])
            dx, dy = math.cos(angle), math.sin(angle)
            size = (abs(dx * w) + abs(dy * h)) / 2
            grad = QLinearGradient(w / 2 - size * dx, h / 2 - size * dy,
                                   w / 2 + size * dx, h / 2 + size * dy)
            grad.setColorAt(0, color(style["color"]))
            grad.setColorAt(1, color(style["color2"]))
            with painting(image) as painter:
                painter.fillRect(image.rect(), grad)
        elif kind == "pattern":
            _pattern(image, preset, clamp(style["pattern_scale"], .1, 6),
                     clamp(style["pattern_opacity"]), t)
        elif kind in ("image", "video", "blur"):
            if kind == "blur":
                frame = screen
                radius = radius or 28 * min(w, h) / 1080
            else:
                if not style["image"]:
                    raise EngineError("请先选择背景素材。")
                frame = media.frame(style["image"], t, slot="wallpaper", loop=True)
            if frame is not None:
                source, target = fit_box(frame.width(), frame.height(), w, h, mode="cover")
                with painting(image) as painter:
                    painter.drawImage(target, frame, source)
        if radius > 0:
            image = blurred(image, radius)
        if underlay is not None:
            with painting(image) as painter:
                shadow.draw(painter, *underlay)
        if not animated:
            self.key, self.image = key, image
            return self._copy()
        return image


class Shadow:
    """One cached low-resolution silhouette per moving card."""
    def __init__(self):
        self.key = self.mask = None

    def coverage(self,w,h,rect,radius,blur,offset,circular=False):
        """Use the original planar outline on the Swift-selected blur grid."""
        from .native_chrome import coverage,_compositor
        key=("mask",w,h,rect,radius,blur,offset,circular)
        if self.key==key:return self.mask
        x,y,rw,rh=rect
        scale=_compositor()[2](blur,min(rw,rh))
        sigma=blur*scale
        # Preserve support outside the canvas when an edge is zoomed or panned.
        pad=min(1024,math.ceil(3*sigma)+1,max(0,(16384-math.ceil(max(w,h)*scale))//2))
        sw,sh=math.ceil(w*scale)+2*pad,math.ceil(h*scale)+2*pad
        box=(x*scale+pad,(y+offset-h)*scale+sh-pad,rw*scale,rh*scale)
        if circular:
            low=surface(sw,sh,False)
            with painting(low) as p:p.fillPath(shaped(QRectF(*box),radius*scale),Qt.GlobalColor.white)
            pixels=image_as_array(low)[:,:,3].copy()
        else:pixels=coverage(sw,sh,box,radius*scale)
        if sigma>.01:
            pixels=cv2.GaussianBlur(pixels,(0,0),sigma,borderType=cv2.BORDER_CONSTANT)
        if scale==1:
            self.mask=np.ascontiguousarray(pixels[pad:pad+h,pad:pad+w])
        else:
            matrix=np.array([[scale,0,pad+.5*(scale-1)],
                             [0,scale,sh-pad-h*scale+.5*(scale-1)]],np.float64)
            self.mask=cv2.warpAffine(pixels,matrix,(w,h),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP)
        self.key=key
        return self.mask

    def draw(self, painter, rect, radius, strength, units, projection=QTransform(), ellipse=False):
        if strength <= 0:
            return
        w, h = painter.device().width(), painter.device().height()
        key = (rect.getRect(), radius, strength, units, w, h, projection, ellipse)
        if key != self.key:
            # Only rasterize within the output bounds. 6× zoom must not allocate
            # a shadow image six times larger than the full-resolution monitor.
            step = max(1, round(5 * units))
            sw, sh = max(1, math.ceil(w / step)), max(1, math.ceil(h / step))
            low = surface(sw, sh, False)
            outline = projection.map(shaped(rect, radius, ellipse))
            with painting(low) as mask:
                mask.scale(sw / w, sh / h)
                mask.translate(0., 12 * units)
                mask.fillPath(outline, color("#000000", strength))
            self.key = key
            self.mask = blurred(low, 22 * units / step)
        painter.drawImage(QRectF(0, 0, w, h), self.mask)


def decoration(pose, style):
    """Return the card, outside radius, content radius, toolbar and bezel."""
    name = style["frame"]
    rect, units = pose.rect, pose.units
    native=style.get("_scene")
    if native and native[46] and style["fit"]=="contain":
        from .native_scene import chrome
        return chrome(native)
    if name == "none":
        return rect, pose.radius, pose.radius, 0.0, 0.0
    scale = clamp(style["frame_scale"], .6, 1.6)
    short = min(rect.width(), rect.height())
    if name in ("phone", "tablet") or name.startswith("device"):
        phone = "phone" in name.lower()
        bezel = clamp(short * (.036 if phone else .046) * scale, 2 * units,
                      short * (.08 if phone else .09))
        inner = min(short/2,style.get("frame_inner",40 if phone else 24)*units)
        outside = min(short/2+bezel,style.get("frame_outer",64 if phone else 48)*units)
        return rect.adjusted(-bezel, -bezel, bezel, bezel), outside, inner, 0., bezel
    toolbar = clamp(46 * units * scale * clamp(style["toolbar_scale"], .65, 1.6),
                    4 * units, max(4 * units, rect.height() / 4))
    outer = rect.adjusted(0, -toolbar, 0, 0)
    return outer, min(style.get("frame_outer",22)*units*scale,short/2), min(style.get("frame_inner",0)*units,short/2), toolbar, 0.
