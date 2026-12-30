"""Shared RecorderCore timing, motion curves and screen poses.

All movements are sampled from authored time. Seeking or dropping frames never
advances an integrator, and touching clips inherit the previous rendered pose.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace


def _clamp(x, low=0., high=1.):
    return max(low, min(high, x))


def _mix(a, b, p):
    return a + (b-a)*p


_CURVES = {
    "quadratic": (.45, 0., .55, 1.),
    "smooth": (.65, 0., .35, 1.),
    "quintic": (.82, 0., .18, 1.),
    "slowPush": (.28, .08, .72, .92),
}
_CURVES["easeInOut"] = _CURVES["slowPush"]


def _bezier(t, x1, y1, x2, y2):
    """Solve X(u) = time before evaluating Y(u), including vertical tangents."""
    def point(u, a, b):
        return 3*(1.-u)*u*((1.-u)*a+u*b)+u**3

    u = t
    for _ in range(7):
        diff = point(u, x1, x2) - t
        if abs(diff) < .00001:
            return point(u, y1, y2)
        velocity = 3*(1.-u)**2*x1 + 6*(1.-u)*u*(x2-x1) + 3*u*u*(1.-x2)
        if abs(velocity) < .00001 or not 0 <= u - diff/velocity <= 1:
            break
        u -= diff / velocity
    lo, hi, u = 0., 1., t
    for _ in range(18):
        diff = point(u, x1, x2) - t
        if abs(diff) < .00001:
            break
        if diff < 0:
            lo = u
        else:
            hi = u
        u = (lo + hi) / 2
    return point(u, y1, y2)


def _spring(t, style):
    mass = _clamp(style.get("screen_spring_mass", 2.4), .01, 20.)
    stiffness = _clamp(style.get("screen_spring_stiffness", 210.), 1., 5000.)
    damping = _clamp(style.get("screen_spring_damping", 42.), .1, 1000.)
    omega = math.sqrt(stiffness / mass)
    ratio = min(damping / (2 * math.sqrt(stiffness * mass)), .9999)
    damped = omega * math.sqrt(1 - ratio*ratio)

    def response(x):
        seconds = .72*x
        phase = damped*seconds
        return 1 - math.exp(-ratio*omega*seconds) * (
            math.cos(phase) + ratio*omega/damped*math.sin(phase))

    return _clamp(response(t) / max(1e-12, response(1.)))


def eased(t, curve, custom=None, style=None):
    t = _clamp(t)
    if curve == "linear" or t == 0 or t == 1:
        return t
    if curve == "spring":
        return _spring(t, style or {})
    control = _CURVES.get(curve, _CURVES["smooth"])
    if curve == "custom" and isinstance(custom, dict):
        control = tuple(_clamp(custom.get(key, value))
                        for key, value in zip(("x1", "y1", "x2", "y2"), control))
    return _bezier(t, *control)


def progress(item, phase, style=None, *, returning=False, push=False):
    offset = _clamp(item.get("exit_progress" if returning else "enter_progress", 0.))
    curve = "slowPush" if push else item.get("easing", "smooth")
    return eased(_mix(offset, 1., _clamp(phase)), curve, item.get("custom_curve"), style)


def windows(item, default=.5):
    """Return entry, body and return spans. Body includes the entry."""
    span = max(0., item["duration"])
    enter = max(0., item.get("transition", item.get("fade_in", default)))
    leave = max(0., item.get("exit_transition", item.get("fade_out", enter)))
    if item.get("pace") in ("push", "slowPush"):
        leave = min(span / 2, leave)
        enter = span - leave
    elif enter + leave > span:
        ratio = span / (enter + leave)
        enter, leave = enter * ratio, leave * ratio
    return enter, span-leave, leave


@dataclass(frozen=True)
class SpatialPose:
    x: float = 0.
    y: float = 0.
    scale: float = 1.
    pitch: float = 0.
    yaw: float = 0.
    roll: float = 0.
    perspective: float = .65
    u: float = .5
    v: float = .5


def _target(layout, style, item, pointer):
    u, v = item.get("x", .5), item.get("y", .5)
    if item.get("follow") and pointer is not None:
        u, v = layout.source.map(*pointer)
    u, v = _clamp(u), _clamp(v)
    scale = _clamp(item.get("scale", 1.), .05, 8.)
    absolute = scale * _clamp(style.get("scale", 1.), .05, 8.)
    inset = min(layout.width, layout.height)/1080 * _clamp(style.get("border", 0.), 0., 60.) * absolute
    recenter = _clamp((absolute - 1.) / 2) * .62

    def offset(fraction, edge, extent, center):
        safe = inset + fraction * max(0., edge - 2*inset)
        target = _mix(safe, edge/2, recenter)
        return target + (.5 - fraction)*extent*scale - center

    base = layout.base
    return SpatialPose(offset(u, layout.width, base.width(), base.center().x()),
                       offset(v, layout.height, base.height(), base.center().y()),
                       scale, _clamp(item.get("pitch", 0.), -75., 75.),
                       _clamp(item.get("yaw", -18.), -75., 75.),
                       _clamp(item.get("roll", 0.), -180., 180.),
                       _clamp(item.get("perspective", .65), 0., 2.), u, v)


def _blend(a, b, phase):
    def angle(x, y):
        delta = y - x
        if abs(delta) > 180:
            delta -= math.copysign(360, delta)
        return x + delta*phase

    return SpatialPose(_mix(a.x, b.x, phase), _mix(a.y, b.y, phase),
                       _mix(a.scale, b.scale, phase), angle(a.pitch, b.pitch),
                       angle(a.yaw, b.yaw), angle(a.roll, b.roll),
                       _mix(a.perspective, b.perspective, phase),
                       _mix(a.u, b.u, phase), _mix(a.v, b.v, phase))


def sample_tilt(layout, effects, style, t, pointer=None):
    """Entry over a held pose, return to base, or retain a zero-return shot."""
    shots = [e for e in effects if e.get("type") == "tilt" and e["start"] <= t + 1e-12
             and e["duration"] > 0 and e.get("enabled", True) and not e.get("hidden")]
    if not shots:
        return None
    shots.sort(key=lambda e: e["start"])
    item = shots[-1]
    entry, body, leave = windows(item)
    elapsed = max(0., t-item["start"])
    if elapsed >= item["duration"] and leave > .0001:
        return None
    pose = _target(layout, style, item, pointer)
    base = SpatialPose(u=pose.u, v=pose.v)
    if elapsed < entry:
        previous = base
        if len(shots) > 1:
            prior = shots[-2]
            _, prior_body, prior_leave = windows(prior)
            if prior_leave <= .0001 or abs(prior["start"] + prior_body - item["start"]) <= 1/120:
                previous = _target(layout, style, prior, pointer)
        amount = progress(item, elapsed / entry, style, push=item.get("pace") in ("push", "slowPush"))
        pose = _blend(previous, pose, amount)
    elif elapsed >= body and leave > .0001:
        pose = _blend(pose, base, progress(item, (elapsed - body)/leave, style, returning=True))
    opacity = _clamp(item.get("opacity", 1.))
    return pose if opacity == 1 else _blend(base, pose, opacity)
