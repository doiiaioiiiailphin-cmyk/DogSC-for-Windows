"""MotionCameraSlot layout and interaction with the live camera and main track."""
from __future__ import annotations

import math

import cv2
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter, QPen

from .drawing import painting, shaped, surface
from .geometry import active, clamp, effect_alpha, fit_box, mix, smooth
from .media import image_as_array
from .video_layout import mode as camera_mode

TRANSITION = .36


def slot_for(item):
    if not item or item.get("type") != "motion" or not item.get("path"):
        return None
    slot = item.get("cameraSlot")
    if not isinstance(slot, dict) or slot.get("source", "camera") not in ("camera", "mainTrack"):
        return None
    try:
        x, y, w, h, a, r = (float(slot[k]) for k in ("x", "y", "width", "height", "aspect", "radius"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not (0 <= x < x+w <= 1.000001 and 0 <= y < y+h <= 1.000001 and
            0 < a < math.inf and 0 <= r <= .5):
        return None
    return slot


def layout(item, width, height):
    slot = slot_for(item)
    if not slot:
        return None
    size = clamp(item.get("w", 1.), .001, 8.)
    aw = min(width, height * slot["aspect"]) * size
    ah = aw / slot["aspect"]
    rect = QRectF(width*item.get("x", .5) + (slot["x"]-.5)*aw,
                  height*item.get("y", .5) + (slot["y"]-.5)*ah,
                  aw*slot["width"], ah*slot["height"])
    return rect, min(rect.width(), rect.height()) * slot["radius"]


def camera_host(layers, t, *, camera_only_full=False, canvas_ratio=16/9):
    """FrameScene:1312–1333. A front video does not override an active inset."""
    video=motion=cover=None
    def above(item,current):
        return current is None or (item.get("layer",0),item.get("id",""))>=(
            current.get("layer",0),current.get("id",""))
    for item in layers:
        if (item.get("type") not in ("video", "motion") or not active(item,t)
                or effect_alpha(item, t) <= 0):
            continue
        slot = slot_for(item)
        if slot and slot.get("source")!="mainTrack":
            if above(item,motion):
                motion=item
            continue
        mode=camera_mode(item,camera_only_full,canvas_ratio)
        if mode=="behind":
            cover=item
        elif mode in ("inset","hidden") and above(item,video):
            video=item if mode==item.get("camera_mode") else item|{"camera_mode":mode}
    if video and video.get("camera_mode")=="hidden":
        return video
    if motion and (not video or motion.get("layer",0)>=video.get("layer",0)):
        return motion
    return video or (None if camera_only_full else cover)


def _slot_pose(host, width, height, native):
    slot = slot_for(host)
    if not slot or slot.get("source") == "mainTrack":
        return native
    rect, radius = layout(host, width, height)
    position = slot.get("contentPosition") or {}
    return (*rect.getRect(), radius, clamp(position.get("x", native[5])),
            clamp(position.get("y", native[6])), clamp(slot.get("contentScale", native[7]), 1., 4.))


def camera_pose(canvas, project, host, t, native):
    """Sample the entering or departing aperture on the project frame grid."""
    width, height = canvas.width(), canvas.height()
    settled = _slot_pose(host, width, height, native)
    if settled == native:
        return native, None
    start = host["start"]
    end = start + host["duration"]
    if t - start >= TRANSITION and end - t >= TRANSITION:
        return settled, None
    rate = max(1., project.get("fps", 30))
    before = (math.ceil(start*rate - 1e-8)-1)/rate
    after = math.ceil(end*rate - 1e-8)/rate

    def neighbor(instant):
        candidates = [e for e in project.get("effects", ()) if e.get("type") in ("video", "motion")
                      and active(e, instant)]
        candidates.sort(key=lambda e: e.get("layer", 0))
        return camera_host(candidates, instant)

    enters = before >= 0 and neighbor(before) is None
    next_host = neighbor(after)
    leaves = after < project.get("duration", end) and (next_host or {}).get("camera_mode") != "hidden"
    span = min(TRANSITION, host["duration"] / (2 if enters and leaves else 1))
    if leaves and end - t <= span:
        target = _slot_pose(next_host, width, height, native)
        p = smooth((t - end + span)/span)
    elif enters and t - start < span:
        target = native
        p = 1 - smooth((t - start)/span)
    else:
        return settled, None
    result = tuple(mix(a, b, p) for a, b in zip(settled, target))
    matte = None
    if p > .0001 and not host["cameraSlot"].get("aboveGraphics", True):
        matte = QRectF(*settled[:4]), QRectF(*result[:4]), result[4], p
    return result, matte


def _inset(canvas, frame, item):
    """The primary footage is sampled before overlays, without recursive capture."""
    slot = slot_for(item)
    if not slot or frame is None:
        return
    rect, radius = layout(item, canvas.width(), canvas.height())
    focus = slot.get("contentPosition") or {}
    x, y = clamp(focus.get("x", .5)), clamp(focus.get("y", .5))
    scale = clamp(slot.get("contentScale", 1.), 1., 4.)
    src, _ = fit_box(frame.width(), frame.height(), rect.width(), rect.height(), mode="cover")
    sw, sh = src.width()/scale, src.height()/scale
    src = QRectF((frame.width() - sw)*x, (frame.height() - sh)*y, sw, sh)
    path = shaped(rect, radius)
    with painting(canvas) as painter:
        painter.setClipPath(path)
        painter.drawImage(rect, frame, src)
        if slot["aboveGraphics"]:
            painter.setClipping(False)
            painter.strokePath(path, QPen(QColor("#FFFFFF"), 2*min(canvas.width(), canvas.height())/1080))


def _matte(canvas, motion):
    source, target, radius, reveal = motion
    sx, sy = target.width()/source.width(), target.height()/source.height()
    affine = np.array(((sx, 0., target.x() - source.x()*sx),
                       (0., sy, target.y() - source.y()*sy)), dtype=np.float64)
    pixels = image_as_array(canvas)
    pixels[:] = cv2.warpAffine(pixels, affine, (canvas.width(), canvas.height()), borderMode=cv2.BORDER_REPLICATE)
    with painting(canvas) as painter:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        painter.setOpacity(clamp(reveal))
        painter.fillPath(shaped(target, radius), QColor("#FFFFFF"))


def composite_slot(canvas, renderer, item, t, main, matte, draw):
    """Blend the inserted view and graphic as one layer at authored opacity."""
    slot = slot_for(item)
    inset = slot and slot.get("source") == "mainTrack" and main is not None
    if not inset and matte is None:
        return draw(canvas, renderer, item, t)
    graphic = surface(canvas.width(), canvas.height(), False)
    if inset and not slot["aboveGraphics"]:
        _inset(graphic, main, item)
    draw(graphic, renderer, item | {"opacity": 1.}, t)
    if inset and slot["aboveGraphics"]:
        _inset(graphic, main, item)
    if matte is not None:
        _matte(graphic, matte)
    with painting(canvas) as painter:
        painter.setOpacity(clamp(item.get("opacity", 1.)))
        painter.drawImage(0, 0, graphic)
