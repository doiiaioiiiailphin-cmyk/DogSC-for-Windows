"""Canvas-clock optical effects on an isolated premultiplied screen plane."""
from __future__ import annotations

import math

import cv2
import numpy as np

from .drawing import blurred
from .geometry import active, clamp, mix, smooth
from .media import image_as_array

TEXTURES = ("none", "crt", "vhs", "fisheye", "film", "macro", "prism")


def _weight(item, t, duration):
    if not active(item, t):
        return 0.
    span = item["duration"]
    fade = min(.18, .3 * span)
    if fade <= 0:
        return 0.
    left = t - item["start"]
    right = span - left
    if left >= fade and right >= fade:
        return 1.
    if left < right:
        return 1. if item["start"] <= 0 else smooth(left / fade)
    return 1. if item["start"] + span >= duration else smooth(right / fade)


def _merge(style, local, strength):
    if not local or strength <= 0:
        return
    for k in ("focus", "vignette", "motion_blur"):
        if k in local:
            style[k] = mix(style.get(k, 0.), clamp(local[k]), strength)
    if "focus" in local:
        style["focus_angle"] = local.get("focus_angle")
    if "texture" in local:
        old, new = style["texture"], local["texture"]
        current = style["texture_strength"] if old != "none" else 0.
        requested = clamp(local.get("texture_strength", .55)) if new != "none" else 0.
        if new == old or old == "none" or new == "none":
            style["texture"] = old if new == "none" and strength < 1 else new
            style["texture_strength"] = mix(current, requested, strength)
        elif strength < .5:
            style["texture_strength"] = current * (1 - strength * 2)
        else:
            style["texture"] = new
            style["texture_strength"] = requested * (strength * 2 - 1)
        style["scanline"] = mix(style["scanline"], clamp(local.get("scanline", .5)), strength)


def resolve(style, regions, layers, t, duration):
    """Resolve global style, then shot-local changes, then explicit time ranges."""
    shots = [e for e in layers if e.get("type") in ("zoom", "tilt") and e.get("target") != "video"]
    if style.get("lens_scope") == "shotsOnly" and not shots:
        style.update(focus=0., vignette=0., texture="none")
    for shot in shots:
        _merge(style, shot.get("lens"), 1.)
    for item in regions:
        _merge(style, item, _weight(item, t, duration))
    return (style["focus"] > .001 or style["vignette"] > .001 or style["motion_blur"] > .001
            or (style["texture"] != "none" and style["texture_strength"] > .001))


def _smooth(v, start, end):
    t = np.clip((v - start) / (end - start), 0., 1.)
    return t*t*(3. - 2.*t)


def _fields(w, h):
    """Build smooth, resolution-independent maps at a bounded working size."""
    x = np.linspace(-1., 1., min(w, 257), dtype=np.float32)[None]
    y = np.linspace(-1., 1., min(h, 257), dtype=np.float32)[:, None]
    return x, y


def _remap(pixels, dx, dy, *, silhouette=False):
    h, w = pixels.shape[:2]
    x = cv2.resize(dx, (w, h), interpolation=cv2.INTER_LINEAR)
    y = cv2.resize(dy, (w, h), interpolation=cv2.INTER_LINEAR)
    x += np.arange(w, dtype=np.float32)
    y += np.arange(h, dtype=np.float32)[:, None]
    result = cv2.remap(pixels, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    if not silhouette:
        # Where the displaced sample leaves the card, the source pixel wins.
        missing = cv2.compare(result[:, :, 3], pixels[:, :, 3], cv2.CMP_LT)
        cv2.copyTo(pixels, missing, result)
        result[:, :, 3] = pixels[:, :, 3]
    return result


def _shade(pixels, gain, opacity=1.):
    h, w = pixels.shape[:2]
    if gain.shape != (h, w):
        gain = cv2.resize(gain, (w, h))
    weight = np.clip((1. - opacity + opacity * gain) * 128., 0., 255.).astype(np.uint8)
    mask = cv2.cvtColor(weight, cv2.COLOR_GRAY2BGRA)
    mask[:, :, 3] = 128
    cv2.multiply(pixels, mask, dst=pixels, scale=1/128.)


def _grain(h, w, tick, unit):
    rng = np.random.default_rng(int(tick))
    noise = rng.random((max(1, round(h/unit)), max(1, round(w/unit))), np.float32) - .5
    return cv2.resize(noise, (w, h), interpolation=cv2.INTER_NEAREST)


def _tape(pixels, power, t):
    h, w = pixels.shape[:2]
    unit = min(h, w)
    y = (h - np.arange(h, dtype=np.float32)[:, None]) / unit
    phase = np.mod(y * .46 + t * .19 + .5, 1.) - .5
    tracking = np.exp(-phase*phase*1600.)
    drift = np.sin(t*2.7 + y*5.) + .35*np.sin(t*4.4 - y*13.)
    dx = power * unit * (.00065*drift + .0032*tracking)
    sample = _remap(pixels, dx, np.zeros((1, 1), np.float32))
    yuv = cv2.cvtColor(sample, cv2.COLOR_BGRA2YCrCb) if hasattr(cv2, "COLOR_BGRA2YCrCb") else cv2.cvtColor(
        sample, cv2.COLOR_BGR2YCrCb)
    tick = math.floor(t * 18.)
    noise = _grain(h, w, tick % 79, max(unit / 420, 1.))
    bias = .022 + .012*tracking + noise * (.015 + .035*tracking)
    yuv[:, :, 0] = np.clip(yuv[:, :, 0]*(1-.17*power) + 255*power*bias, 0, 255)
    sigma = max(.05, unit * .0018 * power)
    chroma = cv2.GaussianBlur(yuv[:, :, 1:], (0, 1), sigma)
    yuv[:, :, 1:] = (chroma.astype(np.float32)-128.)*(1-.24*power) + 128.
    bgr = cv2.cvtColor(yuv, cv2.COLOR_YCrCb2BGR)
    pixels[:, :, :3] = cv2.multiply(bgr, (1+.028*power, 1., 1-.035*power, 1.))


def _film(pixels, power, t):
    h, w = pixels.shape[:2]
    luma = np.array([.0722, .7152, .2126], np.float32)
    tint = np.array([.84, .96, 1.02], np.float32)
    black = np.array([.029, .022, .018], np.float32)
    m = np.eye(4, dtype=np.float32)
    stock = .84*np.diag(tint) + np.outer(.16*tint - black, luma)
    m[:3, :3] = (1-power)*m[:3, :3] + power*stock
    m[:3, 3] = black * power
    cv2.transform(pixels, m, dst=pixels)
    tick = math.floor(t * 24) % 97
    noise = _grain(h, w, tick, max(1., min(h, w)/810.))
    _shade(pixels, 1 + .18*noise, power)


def _macro(pixels, power, zoom, center):
    h, w = pixels.shape[:2]
    unit = min(h, w)
    pitch = max(6., unit/155.) * zoom
    x = ((np.arange(w, dtype=np.float32) + .5) / pitch + .5) % 1
    y = np.abs(((np.arange(h, dtype=np.float32) + .5) / pitch + .5) % 1 - .5) * 2
    small = cv2.resize(pixels, (max(1, round(w/pitch)), max(1, round(h/pitch))), interpolation=cv2.INTER_NEAREST)
    cells = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
    cv2.addWeighted(cells, .44, pixels, .56, 0, dst=cells)
    gx, gy = _fields(w, h)
    distance = np.hypot((gx+1)*.5*w-center[0], (gy+1)*.5*h-center[1]) / unit
    strength = cv2.resize(_smooth(distance, .13, .53) * power, (w, h))
    emitters = np.empty((h, w, 4), np.uint8)
    dark = (1 - .36 * _smooth(y, .75, 1))[:, None]
    for i, shift in enumerate((.83333, .5, .16667)):
        edge = np.hypot(np.abs(x-shift)*6, math.sqrt(.8)*y[:, None]**3)
        level = (.5 + 1.12*(1-_smooth(edge, .57, 1.13))) * dark
        emitters[:, :, i] = np.rint(128 * level).astype(np.uint8)
    emitters[:, :, 3] = 128
    cv2.multiply(cells, emitters, dst=cells, scale=1/128.)
    cells[:, :, 3] = pixels[:, :, 3]
    cv2.blendLinear(pixels, cells, 1-strength, strength, dst=pixels)


def _texture(pixels, style, pose, t, center):
    kind, power = style["texture"], clamp(style["texture_strength"])
    if kind == "none" or power <= .001:
        return
    h, w = pixels.shape[:2]
    unit = min(w, h)
    x, y = _fields(w, h)
    if kind == "crt":
        r2 = x*x + y*y
        distance = .0575 * power * (r2 - 1.)
        warped = _remap(pixels, .5*w*x*distance, .5*h*y*distance, silhouette=True)
        lines = (np.arange(h, dtype=np.float32)[:, None] + .5) / (max(3.2, unit/284) * pose.zoom)
        scan = np.exp(-90 * (np.mod(1 - np.arange(h, dtype=np.float32)[:, None]/h - t*.18, 1) - .5)**2)
        gain = .24 * clamp(style["scanline"]) * (1 + np.cos(lines * 2*math.pi)) - .055 * scan
        _shade(warped, 1 - gain - .23*cv2.resize(r2, (w, h)), power)
        cv2.multiply(warped, (1-.04*power, 1., 1-.07*power, 1.), dst=pixels)
    elif kind == "vhs":
        _tape(pixels, power, t)
    elif kind == "film":
        _film(pixels, power, t)
    elif kind == "fisheye":
        factor = -.58 * power * np.maximum(0., 1. - ((x*w)**2 + (y*h)**2)/(1.44*unit)**2)**2
        pixels[:] = _remap(pixels, .5*w*x*factor, .5*h*y*factor)
    elif kind == "prism":
        radius = np.hypot(x, y)
        strength = power * _smooth(radius, .55, 1.32) * _smooth(np.hypot(x*w, y*h)/unit, .34, .88)
        side = .894427*x + .447214*y
        distance = -unit * strength / np.maximum(radius, .01)
        dx, dy = (x + .31305*side)*distance, (y + .15652*side)*distance
        base = _remap(pixels, dx*.012, dy*.012)
        for c, offset in ((0, .0152), (2, .0088)):
            base[:, :, c] = _remap(pixels, dx*offset, dy*offset)[:, :, c]
        bevel = .5 + .5*np.cos(7*side + 1.6)
        weight = cv2.resize(strength*(.10+.22*bevel), (w, h))
        paint = np.empty_like(pixels)
        for i, phase in enumerate((4.189, 2.094, 0.)):
            tint = (.06+.85*(.5+.5*np.cos(5*side + phase))) * 255
            paint[:, :, i] = cv2.resize(tint, (w, h))
        paint[:, :, 3] = pixels[:, :, 3]
        cv2.blendLinear(base, paint, 1-weight, weight, dst=pixels)
    elif kind == "macro":
        _macro(pixels, power, pose.zoom, center)


def _focus(image, strength, center, angle):
    pixels = image_as_array(image)
    h, w = pixels.shape[:2]
    unit = min(w, h)
    radius = 15 * unit / 1080 * strength
    if radius < .25:
        return
    x, y = _fields(w, h)
    angle = math.radians(angle)
    d = np.abs(((x+1)*.5*w-center[0])*math.sin(angle) - ((y+1)*.5*h-center[1])*math.cos(angle)) / unit
    original = image.copy()
    alpha = pixels[:, :, 3].copy()
    for lo, hi, factor in ((.11, .30, .36), (.21, .52, 1.)):
        soft = blurred(original, radius * factor)
        mask = cv2.resize(_smooth(d, lo, hi), (w, h))
        cv2.blendLinear(pixels, image_as_array(soft), 1-mask, mask, dst=pixels)
    pixels[:, :, 3] = alpha


def apply(image, style, layout, pose, layers, t, pointer):
    """The wallpaper, overlays, camera and subtitles are outside this plane."""
    pixels = image_as_array(image)
    h, w = pixels.shape[:2]
    center = (w*.5, h*.5)
    zoom = next((e for e in reversed(layers) if e["type"] == "zoom" and e.get("target") != "video"), None)
    if zoom:
        key = pointer if zoom.get("follow") and pointer else (zoom.get("x", .5), zoom.get("y", .5))
        p = pose.project(*layout.source.map(*key))
        center = (p.x(), p.y())
    if "_scene" in style:center=style["_scene"][42:44]
    _texture(pixels, style, pose, t, center)
    if style["focus"] > .001:
        angle = style.get("focus_angle")
        if angle is None:
            tilt = next((e for e in reversed(layers) if e["type"] == "tilt"), {})
            yaw, pitch = abs(tilt.get("yaw", 0)), abs(tilt.get("pitch", 0))
            angle = -(18*18 + 72*yaw) / (18 + yaw + pitch)
        if "_scene" in style:center=style["_scene"][44:46]
        _focus(image, clamp(style["focus"]), center, angle)
    if style["vignette"] > .001:
        x, y = _fields(w, h)
        _shade(pixels, 1 - .82 * _smooth(np.hypot(x, y) * .5, .14, .74), clamp(style["vignette"]))
    # Premultiplied RGBA requires RGB <= alpha, especially around displaced edges.
    for channel in range(3):
        np.minimum(pixels[:, :, channel], pixels[:, :, 3], out=pixels[:, :, channel])
