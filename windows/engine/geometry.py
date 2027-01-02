"""Deterministic, seekable scene transforms. Coordinates start at the top left."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QTransform

from .movement import eased, progress, sample_tilt, windows


def clamp(value, lo=0.0, hi=1.0):
    return max(lo, min(hi, value))


def mix(a, b, t):
    return a + (b - a) * t


def smooth(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def active(item, t):
    # Match the half-open frame grid across 0.1 + 0.2-style edit boundaries.
    end = item["start"] + item["duration"]
    epsilon = max(4 * math.ulp(end), 1e-12)
    return (not item.get("hidden", False) and item.get("enabled", True)
            and item["start"] <= t + epsilon and t + epsilon < end)


def source_time(item, t):
    return max(0.0, float(item.get("in", 0)) + max(0.0, t - item["start"]) * float(item.get("speed", 1)))


def effect_alpha(fx, t, fade=0.0):
    elapsed, duration = t - fx["start"], fx["duration"]
    left = min(duration, max(0, fx.get("fade_in", fade)))
    right = min(duration, max(0, fx.get("fade_out", fade)))
    return clamp(fx.get("opacity", 1.0)) * min(smooth(elapsed / left) if left else 1.0,
                                           smooth((duration - elapsed) / right) if right else 1.0)


OPPOSITE = {"slideLeft": "slideRight", "slideUp": "slideDown", "slideTopRight": "slideBottomLeft",
            "slideTopLeft": "slideBottomRight"}
OPPOSITE.update({value: key for key, value in OPPOSITE.items()})


def visual_transition(item, t):
    """One shared visibility value for the image, its motion and its backdrop."""
    if "_transition" in item:
        return item["_transition"]
    duration = item["duration"]
    elapsed = clamp(t - item["start"], 0, duration)
    incoming = item.get("animation", "none")
    outgoing = item.get("exit_animation", OPPOSITE.get(incoming, incoming))
    left = item.get("enter_duration", min(.35, duration * .4)) if incoming != "none" else 0.
    right = item.get("exit_duration", 0.) if outgoing != "none" else 0.
    left, right = max(0., left), max(0., right)
    if left + right > duration:
        ratio = duration / (left + right)
        left, right = left * ratio, right * ratio
    enter = elapsed / left if left else 1.
    leave = (duration - elapsed) / right if right else 1.
    preset = incoming if enter <= leave else outgoing
    from .stickers import element_progress
    progress = element_progress(min(enter, leave), item.get("animation_curve", "swift"))
    visibility = effect_alpha(item, t)
    if not (preset == "fade" and item.get("fade_in" if enter <= leave else "fade_out", 0)):
        visibility *= clamp(progress)
    return preset, progress, visibility


def fit_box(sw, sh, tw, th, *, mode="contain", focus_x=.5, focus_y=.5):
    """Source crop and destination rect relative to the target bounds."""
    if mode == "stretch":
        return QRectF(0, 0, sw, sh), QRectF(0, 0, tw, th)
    if mode == "cover":
        ratio = max(tw / max(sw, 1), th / max(sh, 1))
        cw, ch = tw / ratio, th / ratio
        return (QRectF((sw - cw) * clamp(focus_x), (sh - ch) * clamp(focus_y), cw, ch),
                QRectF(0, 0, tw, th))
    ratio = min(tw / max(sw, 1), th / max(sh, 1))
    w, h = sw * ratio, sh * ratio
    return QRectF(0, 0, sw, sh), QRectF((tw - w) / 2, (th - h) / 2, w, h)


def screen_projection(rect, pitch, yaw, roll, perspective, anchor=None):
    """RecorderCore.ScreenProjection tilt, roll and homogeneous projection."""
    if not (pitch or yaw or roll):
        return QTransform()
    rx, ry, rz = map(math.radians, (clamp(pitch, -89, 89), clamp(yaw, -89, 89), roll))
    sx, cx, sy, cy = math.sin(rx), math.cos(rx), math.sin(ry), math.cos(ry)
    sz, cz = math.sin(rz), math.cos(rz)
    depth = clamp(perspective, 0, 2) / (2 * max(1.0, rect.width(), rect.height()))
    center = rect.center() if anchor is None else QPointF(
        rect.x() + rect.width()*anchor[0], rect.y() + rect.height()*anchor[1])
    local = QTransform(cy * cz, cy * sz, sy * depth,
                       sx * sy * cz - cx * sz, sx * sy * sz + cx * cz, -sx * cy * depth,
                       0, 0, 1)
    return (QTransform.fromTranslate(-center.x(), -center.y()) * local
            * QTransform.fromTranslate(center.x(), center.y()))


@dataclass(frozen=True)
class Source:
    """Effective crop, orientation and fit. Map media points through these once."""
    x: float
    y: float
    w: float
    h: float
    rotation: int
    mirror: bool
    cover: QRectF
    correction: tuple = ()

    def map(self, x, y):
        x, y = (x - self.x) / self.w, (y - self.y) / self.h
        if self.correction:
            from .media_rotation import project
            x, y = project(self.correction, x, y)
        if self.rotation == 90:
            x, y = 1 - y, x
        elif self.rotation == 180:
            x, y = 1 - x, 1 - y
        elif self.rotation == 270:
            x, y = y, 1 - x
        if self.mirror:
            x = 1 - x
        return ((x - self.cover.x()) / self.cover.width(), (y - self.cover.y()) / self.cover.height())


@dataclass(frozen=True)
class Layout:
    width: int
    height: int
    source: Source
    base: QRectF
    full_bleed: bool

    @classmethod
    def create(cls, sw, sh, clip, style, width, height):
        x, y, w, h = clip.get("crop") or (0., 0., 1., 1.)
        x, y = clamp(x, 0, 1 - 1 / sw), clamp(y, 0, 1 - 1 / sh)
        w, h = clamp(w, 1 / sw, 1 - x), clamp(h, 1 / sh, 1 - y)
        rotation = round(float(style["rotation"]) / 90) * 90 % 360
        media_w, media_h = sw * w, sh * h
        correction = ()
        if clip.get("media_rotation"):
            from formats.rotation import evaluate
            correction = evaluate(clip["media_rotation"], media_w/media_h)[2:]
            if correction[1]:
                media_w, media_h = media_h, media_w
        if rotation % 180:
            media_w, media_h = media_h, media_w
        if style.get("_card_aspect"):
            media_w = media_h * max(.00001, style["_card_aspect"])
        padding = min(width, height) * clamp(style["padding"] / 100, 0, .48)
        tw, th = max(1, width - 2 * padding), max(1, height - 2 * padding)
        mode = style["fit"]
        if padding == 0 and abs(media_w / media_h * th - tw) <= 1.01 and mode == "contain":
            mode = "cover"
        crop, destination = fit_box(media_w, media_h, tw, th, mode=mode)
        cover = QRectF(crop.x() / media_w, crop.y() / media_h,
                       crop.width() / media_w, crop.height() / media_h)
        source = Source(x, y, w, h, rotation, style["mirror"], cover, correction)
        scale = clamp(style["scale"], .05, 8)
        dw, dh = destination.width() * scale, destination.height() * scale
        border = min(width, height) / 1080 * clamp(style["border"], 0, 60) * scale
        left = border + (width - dw - 2 * border) * style["x"]
        top = border + (height - dh - 2 * border) * style["y"]
        base = QRectF(left, top, dw, dh)
        if "_scene" in style and style["fit"]=="contain":
            native=style["_scene"]
            base=QRectF(*native[:4])
            left,top=base.x(),base.y()
            source=Source(*native[20:24],rotation,style["mirror"],cover,correction)
        full = (style["frame"] == "none" and left <= 1e-6 and top <= 1e-6
                and base.right() >= width - 1e-6 and base.bottom() >= height - 1e-6)
        return cls(width, height, source, base, full)

    def source_transform(self, pose):
        """Affine crop/rotation/fit followed by the card's perspective transform."""
        x0, y0 = self.source.map(0., 0.)
        xx, yx = self.source.map(1., 0.)
        xy, yy = self.source.map(0., 1.)
        w, h = pose.rect.width(), pose.rect.height()
        local = QTransform((xx - x0) * w, (yx - y0) * h,
                           (xy - x0) * w, (yy - y0) * h,
                           pose.rect.x() + x0 * w, pose.rect.y() + y0 * h)
        return local * pose.projection

    def _endpoint(self, fx, pointer):
        focus = pointer if fx.get("follow") and pointer else (fx.get("x", .5), fx.get("y", .5))
        x, y = self.source.map(*focus)
        scale = clamp(float(fx.get("scale", 2)), 1, 6)

        def move(value, begin, extent, size):
            value = clamp(value)
            if fx.get("follow"):
                delta = (.5 - clamp(value, .5 / scale, 1 - .5 / scale)) * scale
            else:
                # Frame true edge clicks inside the 30–70% safe area.
                delta = clamp(value, .3, .7) - .5 - scale * (value - .5)
            if self.full_bleed:
                delta = clamp(delta, (size - begin) / extent - .5 - scale / 2,
                              -begin / extent - .5 + scale / 2)
            return delta

        return (scale, move(x, self.base.x(), self.base.width(), self.width),
                move(y, self.base.y(), self.base.height(), self.height))

    def zoom(self, effects, t, pointer=None, *, video=False, style=None):
        identity = (1.0, 0.0, 0.0)
        fx = next((e for e in reversed(effects) if e.get("type") == "zoom" and
                   (e.get("target") == "video") == video and active(e, t)), None)
        if not fx:
            return identity
        from_ = identity
        # Adjacent poses interpolate the already framed endpoints. This keeps
        # a full-bleed edge target legal throughout an edge-to-edge handoff.
        for prev in reversed(effects):
            if (prev.get("type") == "zoom" and prev is not fx and not prev.get("hidden")
                    and prev.get("enabled", True) and (prev.get("target") == "video") == video
                    and prev.get("exit_transition", prev.get("transition", .6)) <= .001
                    and prev.get("pace") not in ("pull", "pullBack")
                    and abs(prev["start"] + prev["duration"] - fx["start"]) < .001):
                from_ = self._endpoint(prev, pointer)
                break
        target = self._endpoint(fx, pointer)
        elapsed, length = t - fx["start"], fx["duration"]
        enter, body, leave = windows(fx, default=.6)
        pace = fx.get("pace", "hold")
        if pace in ("pull", "pullBack"):
            lead = 0 if fx["start"] <= 1e-6 else min(.45, length / 6)
            elapsed = mix(elapsed, length, clamp(fx.get("enter_progress", 0.)))
            if elapsed < lead:
                amount = eased(elapsed / lead, "slowPush")
            else:
                from_ = identity
                amount = 1 - eased((elapsed - lead) / (length - lead), "slowPush")
        elif leave > 0 and elapsed >= body:
            from_ = identity
            amount = 1 - progress(fx, (elapsed - body) / leave, style, returning=True)
        else:
            amount = progress(fx, elapsed / enter, style, push=pace in ("push", "slowPush")) if enter > 0 else 1
        return tuple(mix(a, b, amount) for a, b in zip(from_, target))

    def pose(self, effects, style, t, pointer=None):
        if "_scene" in style and style["fit"]=="contain":
            from .native_scene import screen_pose
            return screen_pose(self,style)
        zoom, dx, dy = self.zoom(effects, t, pointer, style=style)
        cx = self.base.center().x() + dx * self.base.width()
        cy = self.base.center().y() + dy * self.base.height()
        scale, pitch, yaw, roll, perspective, opacity, defocus = zoom, 0., 0., 0., 1., 1., 0.
        anchor = None
        tilt = sample_tilt(self, effects, style, t, pointer)
        if tilt is not None:
            pitch, yaw, roll, perspective = tilt.pitch, tilt.yaw, tilt.roll, tilt.perspective
            scale *= tilt.scale
            cx, cy = cx + tilt.x, cy + tilt.y
            anchor = (tilt.u, tilt.v)

        length = style["opening_duration"]
        preset = style["opening"]
        if preset != "none" and 0 <= t < length:
            linear = t / length
            rem = 1 - smooth(linear)
            if preset == "focusIn":
                scale *= 1 + .14 * rem
                pitch -= 5 * rem
                yaw += 8 * rem
                defocus = 15 * rem * rem
            elif preset in ("rise3D", "orbit3D", "sideSlide", "light3D", "converge"):
                offset_x, offset_y, start_scale, rx, ry = {
                    "rise3D": (0, 1, .74, -34, 0),
                    "orbit3D": (-1.05, 0, .8, 0, 42),
                    "sideSlide": (-1.06, 0, 1, 0, 0),
                    "light3D": (0, .25, .78, 12, -20),
                    "converge": (-1.05, -.62, .72, 0, 0),
                }[preset]
                cx += offset_x * self.width * rem
                cy += offset_y * self.height * rem
                scale *= 1 + (start_scale - 1) * rem
                pitch += rx * (1 - linear) ** 1.5
                yaw += ry * (1 - linear) ** 1.5
                opacity = smooth(linear * 1.65)
        w, h = self.base.width() * scale, self.base.height() * scale
        rect = QRectF(cx - w / 2, cy - h / 2, w, h)
        projection = screen_projection(rect, pitch, yaw, roll, perspective, anchor)
        units = min(self.width, self.height) / 1080 * clamp(style["scale"], .05, 8) * scale
        radius = 0 if self.full_bleed and projection.isIdentity() else style["radius"] * units
        return Pose(rect, projection, units, radius, zoom, opacity, defocus)


@dataclass(frozen=True)
class Pose:
    rect: QRectF
    projection: QTransform
    units: float
    radius: float
    zoom: float
    opacity: float
    defocus: float

    def project(self, x, y):
        return self.projection.map(QPointF(self.rect.x() + x * self.rect.width(),
                                           self.rect.y() + y * self.rect.height()))

