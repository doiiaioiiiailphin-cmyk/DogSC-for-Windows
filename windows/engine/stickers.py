"""Sticker cross-cut timing, matching RecorderCore.StickerTransitionTrack."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .geometry import OPPOSITE, active, clamp, effect_alpha, mix
from . import native_layers

_EPSILON = 1e-7
_CLEAR = (0., 0., 0., 0.)


def is_sticker(item):
    return item.get("type") == "image" or (item.get("type") == "text" and bool(item.get("face")))


def element_progress(value, curve):
    t = clamp(value)
    if curve in ("smooth", "quintic"):
        return t*t*t*(t*(6*t-15)+10)
    if curve == "linear":
        return t
    return 1-(1-t)**(3 if curve == "gentle" else 4)


@dataclass(frozen=True, slots=True)
class Entry:
    index: int
    start: float
    end: float
    incoming: str
    outgoing: str
    enter: float
    leave: float
    curve: str
    treatment: tuple
    layer: int

    @classmethod
    def read(cls, index, item):
        start, span = item["start"], item["duration"]
        incoming = item.get("animation", "none")
        outgoing = item.get("exit_animation") or OPPOSITE.get(incoming, incoming)
        enter = max(0., item.get("enter_duration", min(.35, span * .4) if incoming != "none" else 0.))
        leave = max(0., item.get("exit_duration", 0.))
        if enter + leave > span:
            factor = span / (enter + leave)
            enter, leave = factor * enter, factor * leave
        blur = clamp(item.get("backdrop_blur", 0.), 0., 96.)
        screen = float(bool(item.get("hide_screen")))
        camera = float(bool(item.get("hide_camera")))
        treatment = (screen, camera, 0. if screen else blur, blur if item.get("blur_camera") else 0.)
        return cls(index, start, start + span, incoming, outgoing, enter if incoming != "none" else 0.,
                   leave if outgoing != "none" else 0., item.get("animation_curve", "swift"),
                   treatment, item.get("layer", index))


@dataclass(frozen=True, slots=True)
class Bridge:
    start: float
    end: float
    indices: tuple
    before: tuple
    after: tuple
    curve: str = "swift"

    def progress(self, t):
        return clamp((t-self.start)/(self.end-self.start)) if self.end > self.start else float(t >= self.end)


def _merge(a, b):
    return tuple(map(max, a, b))


def _backdrop(group):
    result = _CLEAR
    for entry in group:
        result = _merge(result, entry.treatment)
    return result


@lru_cache(maxsize=8)
def _prepare(entries):
    # Endpoint equality means numerical clock noise only. A one-frame gap
    # remains a deliberate cut with independent entry and exit.
    edges = sorted((time, index, opening) for index, item in enumerate(entries)
                   for time, opening in ((item.start, True), (item.end, False)))
    joins, incoming, outgoing = [], {}, {}
    cursor = 0
    while cursor < len(edges):
        boundary = edges[cursor][0]
        left, right = [], []
        while cursor < len(edges) and edges[cursor][0] <= boundary + _EPSILON:
            _, index, opening = edges[cursor]
            (right if opening else left).append(entries[index])
            cursor += 1
        if not (left and right):
            continue
        common = set(left).intersection(right)
        left = [item for item in left if item not in common]
        right = [item for item in right if item not in common]
        if not (left and right):
            continue
        start = min(e.end for e in left) - min(e.leave for e in left)
        end = max(e.start for e in right) + min(e.enter for e in right)
        join = Bridge(start, end, tuple(e.index for e in left + right), _backdrop(left), _backdrop(right),
                      max(right, key=lambda e: (e.layer, e.index)).curve)
        for item in left:
            outgoing[item.index] = join
        for item in right:
            incoming[item.index] = join
        joins.append(join)
    # An overlap never shifts either image. Only shared treatment persists
    # while both would be partly faded, preventing a single frame of exposure.
    ordered = sorted(entries, key=lambda e: (e.start, e.end))
    for i, left in enumerate(ordered):
        if left.treatment == _CLEAR:
            continue
        for j in range(i+1, len(ordered)):
            right = ordered[j]
            if right.start >= left.end - _EPSILON:
                break
            if right.end <= left.end:
                continue
            start, end = left.end-left.leave, right.start+right.enter
            if end <= start:
                continue
            shared = tuple(map(min, left.treatment, right.treatment))
            if shared != _CLEAR:
                joins.append(Bridge(start, end, (left.index, right.index), shared, shared))
    return joins, incoming, outgoing


def _entries(effects):
    return tuple(Entry.read(i, item) for i, item in enumerate(effects)
                 if is_sticker(item) and not item.get("hidden") and item.get("enabled", True)
                 and item["duration"] > 0)


def joined_indices(effects, start, end):
    """Cache keys include participants visible on the far side of a cut."""
    joins, _, _ = _prepare(_entries(effects))
    return {i for join in joins if join.start < end and join.end > start for i in join.indices}


def _legacy_sample(effects, t, *, suppress_initial=False):
    entries = _entries(effects)
    if not entries:
        return {}, _CLEAR
    joins, incoming, outgoing = _prepare(entries)
    backdrop = _CLEAR
    for join in joins:
        if join.start <= t < join.end:
            p = element_progress(join.progress(t), join.curve)
            backdrop = _merge(backdrop, tuple(mix(a, b, p) for a, b in zip(join.before, join.after)))
    result = {}
    for entry in entries:
        index = entry.index
        item = effects[index]
        left, right = incoming.get(index), outgoing.get(index)
        joined = ((left and left.start <= t < left.end) or (right and right.start <= t < right.end))
        if not joined and not active(item, t):
            continue
        enter = exit_ = 1.
        if left:
            enter = left.progress(t)
        elif entry.enter and not (suppress_initial and entry.start <= .0001):
            enter = (t - entry.start) / entry.enter
        if right:
            exit_ = 1. - right.progress(t)
        elif entry.leave:
            exit_ = (entry.end - t) / entry.leave
        enter = element_progress(enter, entry.curve)
        exit_ = element_progress(exit_, entry.curve)
        visibility = min(1. if entry.incoming == "none" else enter, 1. if entry.outgoing == "none" else exit_)
        if not joined:
            backdrop = _merge(backdrop, tuple(v * visibility for v in entry.treatment))
        leaving = t >= right.start if right else t > entry.end - entry.leave
        preset, progress = (entry.outgoing, exit_) if leaving else (entry.incoming, enter)
        alpha = effect_alpha(item, t) * visibility
        result[index] = item | {"_transition": (preset, progress, alpha)}
    return result, backdrop


def descriptors(effects):
    images, masks = [], []
    legacy = False
    for i, item in enumerate(effects):
        if item.get("hidden") or not item.get("enabled", True) or item["duration"] <= 0:
            continue
        if is_sticker(item):
            images.append(native_layers.image_key(i, item))
            # Older Windows-only custom curves and rises are not part of
            # RecorderCore's StickerAnimationPreset and ElementMotionCurve.
            if (item.get("animation", "none") not in _PRESETS or
                    item.get("exit_animation") not in _PRESETS or
                    item.get("animation_curve", "swift") not in _CURVES):
                legacy = True
        elif (item.get("type") in ("blur", "spotlight")
              and item.get("transition_style") in ("none", "linear", "smooth")):
            masks.append(native_layers.mask_key(i, item))
    return tuple(images),tuple(masks),legacy


def sample(effects, t, *, suppress_initial=False):
    """Use a single native scene for all authored stickers and mask transitions."""
    images,masks,legacy=descriptors(effects)
    if not images and not masks:
        return {}, _CLEAR
    if legacy:
        result, backdrop = _legacy_sample(effects, t, suppress_initial=suppress_initial)
        if masks:
            result.update(native_layers.sample(effects, (), tuple(masks), t, False)[0])
        return result, backdrop
    return native_layers.sample(effects, tuple(images), tuple(masks), t, suppress_initial)


def authoring_effects(project, t):
    """Show authored positions on first-frame pauses, as EditorCanvasPreviewLayout does.

    This is called on both picking and raster paths. A playing/export snapshot
    never contains _paused_selection. Only overridden clips are copied.
    """
    effects = project.get("effects", ())
    if "_paused_selection" not in project:
        return effects
    selected = project["_paused_selection"]
    fps = (project.get("export_settings") or {}).get("fps") or project.get("fps", 30)
    limit = 1. / max(1., float(fps))
    copies = {}
    first_sticker = False
    for i, item in enumerate(effects):
        if not (item["start"] <= t <= item["start"] + limit + .0001 and active(item, t)):
            continue
        if is_sticker(item):
            first_sticker = True
        elif item.get("type") in ("blur", "spotlight") and item.get("id") == selected:
            copies[i] = item | {"fade_in": 0.}
    if first_sticker:
        rows = []
        for i, e in enumerate(effects):
            if not is_sticker(e) or e.get("hidden") or not e.get("enabled", True) or e["duration"] <= 0:
                continue
            if (e.get("animation", "none") not in _PRESETS or e.get("exit_animation") not in _PRESETS
                    or e.get("animation_curve", "swift") not in _CURVES):
                # The lookup depends on membership and handoffs. Legacy custom
                # movements use their standard equivalent for this lookup only.
                e = e | {"animation": "fade", "exit_animation": "fade", "animation_curve": "swift"}
            rows.append(native_layers.image_key(i, e))
        for i in native_layers.initial_indices(tuple(rows), t, limit):
            copies[i] = effects[i] | {"enter_duration": 0.}
    if not copies:
        return effects
    result = list(effects)
    for i, item in copies.items():
        result[i] = item
    return result


_PRESETS = frozenset(("none", "fade", "pop", None, *OPPOSITE))
_CURVES = frozenset(("swift", "smooth", "gentle", "quintic"))

