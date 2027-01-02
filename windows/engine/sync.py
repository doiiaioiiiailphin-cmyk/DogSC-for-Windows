"""Piecewise-affine source clocks shared by auxiliary video, audio and events."""
from __future__ import annotations

from bisect import bisect_left

from .clocks import TrackRange
from .geometry import clamp


def _correction(anchors, t):
    if not anchors:
        return 0.
    i = bisect_left(anchors, t, key=lambda point: point["sourceTime"])
    if i == len(anchors):
        return anchors[-1]["offset"]
    right = anchors[i]
    if not i:
        if right["sourceTime"] <= 1e-6:
            return right["offset"]
        return right["offset"] * clamp(t / right["sourceTime"])
    left = anchors[i-1]
    span = right["sourceTime"] - left["sourceTime"]
    if span <= 1e-6:
        return right["offset"]
    return left["offset"] + (right["offset"] - left["offset"]) * clamp((t - left["sourceTime"]) / span)


def placement(clip, role):
    """Get authored startOffset and sourceStartTime after an inspector slip."""
    ref = (clip.get("sync") or {}).get(role) or {}
    lead = max(0., float(ref.get("startOffset", 0)))
    source = max(0., float(ref.get("sourceStartTime", 0)))
    offsets = clip.get("offsets") or {}
    if role in offsets:
        source = lead + float(offsets[role])
        if source < 0:
            speed = float(ref.get("sourceTimeScale") or 1)
            lead -= source / (speed if speed > 0 else 1)
            source = 0.
    return lead, source


def pointer_trim(clip):
    lead, source = placement(clip, "pointer")
    return max(0., source - lead)


def _reference(clip, role, window):
    ref = (clip.get("sync") or {}).get(role) or {}
    lead, source = placement(clip, role)
    if role == "pointer":
        # PointerTimelineAlignment shifts the entire event list by one delta.
        return max(lead - source, 0.), max(source - lead, 0.), 1., float("inf"), ()
    speed = float(ref.get("sourceTimeScale") or 1)
    if speed <= 0:
        speed = 1.
    stop = ref.get("sourceEndTime")
    stop = float(stop) if stop is not None else window.end
    end = window.end
    anchors = ref.get("syncAnchors") or ()
    relative = ref.get("syncAnchorsRelativeToClock") is True
    if relative and not any(a["offset"] for a in anchors):
        anchors = ()
    change = window.transition
    if (change is not None and not ref.get("sourceTimeScale") and (relative or not anchors)
            and max(source, window.start) < change < end and 0 < stop - end <= 10):
        clock = ({"sourceTime": change + lead - source, "offset": 0.},
                 {"sourceTime": stop + lead - source, "offset": end - stop})
        # TimelineMediaPlan adds the independent clock and manual curves
        # at every change of slope, on the primary source clock before edits.
        times = sorted({a["sourceTime"] for a in (*anchors, *clock)})
        anchors = tuple({"sourceTime": t, "offset": _correction(clock, t) + _correction(anchors, t)}
                        for t in times)
        end = stop
    # MediaTimelinePlacement accounts for missing lead before applying the
    # time scale. The nominal eligibility window is independent of anchors.
    lead += max(0., window.start - source)
    base = max(source, window.start)
    return lead, base, speed, lead + (min(end, stop) - base) / speed, anchors


def _pieces(clip, lead, base, speed, stop, anchors, window):
    source = float(clip.get("in", 0))
    end = source + float(clip.get("speed", 1)) * float(clip["duration"])
    first, last = max(lead, source), min(stop, end)
    if last <= first:
        return
    edges = [first] + [v["sourceTime"] for v in anchors
                       if first + 1e-6 < v["sourceTime"] < last - 1e-6] + [last]
    for a, b in zip(edges, edges[1:]):
        if b <= a:
            continue
        x = base + (a - lead) * speed + _correction(anchors, a)
        y = base + (b - lead) * speed + _correction(anchors, b)
        # Only the file boundaries constrain corrected PTS. An authored end
        # selects a time on the nominal clock; trimming PTS again shifts cuts.
        x, y = clamp(x, window.start, window.end), clamp(y, window.start, window.end)
        if y > x:
            yield a, b, x - window.origin, (y - x) / (b - a)


def stamp(clip, role, source, window=TrackRange()):
    if not clip:
        return -1.
    lead, base, speed, stop, anchors = _reference(clip, role, window)
    if source < lead - 1e-10 or source >= stop - 1e-10:
        return -1.
    if anchors and clip.get("speed", 1) > 0 and "duration" in clip:
        for a, b, x, rate in _pieces(clip, lead, base, speed, stop, anchors, window):
            if a - 1e-10 <= source < b:
                return max(0., x + (source - a) * rate)
        return -1.
    value = base + (source - lead) * speed + _correction(anchors, source)
    return max(0., value - window.origin) if window.start - 1e-10 <= value < window.end else -1.


def intervals(clip, role, window=TrackRange()):
    """Yield output start/end, first auxiliary timestamp and playback multiplier."""
    velocity = float(clip.get("speed", 1))
    if velocity <= 0.:
        return
    source = float(clip.get("in", 0))
    for a, b, first, scale in _pieces(clip, *_reference(clip, role, window), window):
        yield (clip["start"] + (a - source) / velocity, clip["start"] + (b - source) / velocity,
               first, scale * velocity)
