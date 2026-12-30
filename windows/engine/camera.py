"""CameraMotionTrack evaluation on the output clock, independent of source time."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .geometry import clamp, eased, mix


@dataclass(frozen=True)
class State:
    x: float
    y: float
    size: float
    aspect: float
    radius: float
    fullscreen: float
    opacity: float


def _target(item, source_aspect, canvas_aspect):
    shape = item.get("shape", "square")
    aspect = {"horizontal": 1.5, "vertical": .72, "original": source_aspect,
              "fullscreen": canvas_aspect}.get(shape, 1.)
    radius = .5 if shape == "circle" else clamp(item.get("roundness", .5)) * .5
    return State(clamp(item.get("x", .86)), clamp(item.get("y", .82)),
                 clamp(item.get("size", .35), .01, 1.), aspect,
                 0. if shape == "fullscreen" else radius, float(shape == "fullscreen"),
                 clamp(item.get("opacity", 1.)))


def _transition(a, b, progress):
    t = clamp(progress)
    alpha = mix(a.opacity, b.opacity, t)
    if b.opacity < .01:
        return replace(a, opacity=a.opacity * (1-t))
    if a.opacity < .01:
        return replace(b, opacity=b.opacity * t)
    return State(mix(a.x, b.x, t), mix(a.y, b.y, t), mix(a.size, b.size, t),
                 mix(a.aspect, b.aspect, t), mix(a.radius, b.radius, t),
                 mix(a.fullscreen, b.fullscreen, t), alpha)


def _windows(item):
    duration = max(0., item["duration"])
    leave = clamp(item.get("exit_transition", 0.), 0., duration)
    body = duration - leave
    enter = clamp(item.get("transition", .55), 0., body)
    return enter, body, leave


def relevant(track, begin, end):
    """A zero return latches the previous target, including across cache blocks."""
    items = sorted((e for e in track if not e.get("hidden") and e.get("enabled", True)
                    and e["start"] < end), key=lambda e: e["start"])
    if not items:
        return []
    first = next((i for i, e in enumerate(items) if e["start"] + e["duration"] > begin), len(items))
    if first and not items[first-1].get("exit_transition", 0):
        first -= 1
    return items[first:]


def sample(track, t, base, source_aspect, canvas_aspect, style=None):
    started = [item for item in track if item["start"] <= t + 1e-10 and
               not item.get("hidden") and item.get("enabled", True)]
    if not started:
        return base
    started.sort(key=lambda e: e["start"])
    current = started[-1]
    target = _target(current, source_aspect, canvas_aspect)
    enter, body, leave = _windows(current)
    elapsed = max(0., t - current["start"])
    curve = current.get("easing", "smooth")
    if elapsed < enter:
        source = base
        if len(started) > 1:
            prev = started[-2]
            _, prev_body, prev_leave = _windows(prev)
            gap = current["start"] - (prev["start"] + prev_body)
            if prev_leave <= .0001 or abs(gap) <= 1/120:
                source = _target(prev, source_aspect, canvas_aspect)
        progress = mix(clamp(current.get("enter_progress", 0.)), 1., elapsed / enter)
        return _transition(source, target, eased(progress, curve, current.get("custom_curve"), style))
    if elapsed < body or leave <= .0001:
        return target
    if any(item["start"] > t and item["start"]-(current["start"]+body) <= 1/120
           and item.get("enabled", True) and not item.get("hidden") for item in track):
        # A sub-frame gap inherits the outgoing target even if it has a
        # configured return. Falling back to base here flashes on hard cuts.
        return target
    if elapsed >= current["duration"]:
        return base
    progress = mix(clamp(current.get("exit_progress", 0.)), 1., (elapsed-body) / leave)
    return _transition(target, base, eased(progress, curve, current.get("custom_curve"), style))


def camera_box(style, track, t, zoom, w, h, source_aspect):
    """Return x, y, width, height, corner radius, fullscreen weight and opacity."""
    short = min(w, h)
    fw, fh = max(1., w * clamp(style["camera_w"])), max(1., h * clamp(style["camera_h"]))
    if style["camera_shape"] == "circle":
        fw = fh = min(fw, fh)
        radius = .5
    elif style["camera_shape"] == "rounded":
        radius = clamp(style["camera_radius"], 0, .5)
    else:
        radius = 0.
    inset = short * (.035 + clamp(style["camera_border"], 0., 18.) / 1080)
    scale = mix(1., clamp(style["camera_zoom"], .1, 2), clamp((zoom-1) / .565))

    def position(edge, frame, center):
        return clamp(edge*center - frame/2, 0., max(0., edge-frame))

    def normalized(edge, frame, center):
        free = edge - frame - 2 * inset
        if free <= 1e-6:
            return .5
        # Preserve the original edge dock when a Windows-authored shot starts.
        return (position(edge, frame, center)-inset) / free

    def dock(edge, frame, fraction):
        margin = min(inset, max(0., (edge-frame)/2))
        return margin + fraction * (edge - frame - 2*margin)

    full = float(style.get("camera_fullscreen", False))
    base = State(normalized(w, fw, style["camera_x"]), normalized(h, fh, style["camera_y"]),
                 fh/short, w/h if full else fw/fh, 0. if full else radius, full, 1.)
    state = sample(track, t, base, source_aspect, w/h, style) if track else base
    if state is base and style.get("_camera_transition"):
        old, p = style["_camera_transition"]
        source = camera_box(old, (), t, zoom, w, h, source_aspect)
        end = camera_box(style | {"_camera_transition": None}, (), t, zoom, w, h, source_aspect)
        return tuple(mix(a, b, p) for a, b in zip(source, end))
    if state is base:
        fw, fh = fw * scale, fh * scale
        x = dock(w, fw, base.x) if 0. <= base.x <= 1. else position(w, fw, style["camera_x"])
        y = dock(h, fh, base.y) if 0. <= base.y <= 1. else position(h, fh, style["camera_y"])
    else:
        fh = clamp(state.size * scale, 72/1080, 1.2) * short
        fw = fh * state.aspect
        fit = min(1., 1.2*w / max(fw, .01), 1.2*h / max(fh, .01))
        fw, fh = fw * fit, fh * fit
        x, y = dock(w, fw, state.x), dock(h, fh, state.y)
    k = state.fullscreen
    fw, fh = mix(fw, w, k), mix(fh, h, k)
    return (mix(x, 0., k), mix(y, 0., k), fw, fh, state.radius * min(fw, fh), k, state.opacity)
