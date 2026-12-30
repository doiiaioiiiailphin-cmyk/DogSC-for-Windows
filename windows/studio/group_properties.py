"""EditorBatchProperties: resolve one field per selected ID, preserving other fields."""

from __future__ import annotations

from dataclasses import dataclass

from engine.style import DEFAULT_STYLE
from engine.video_layout import corner, geometry
from formats.optics import enabled, level, strength

from .lens_edits import Target, component
from .segment_inspector import inserted
from .inspector_cards import frame_defaults

KINDS = {
    "primary": ("screen",),
    "recording": ("screen",),
    "visual": ("image", "text", "motion", "video"),
    "video": ("video",),
    "sticker": ("image", "text"),
    "mask": ("blur", "spotlight"),
    "zoom": ("zoom",),
    "tilt": ("tilt",),
    "camera": ("camera_motion",),
    "lens": ("screen_effects",),
    "sound": ("audio",),
    "subtitle": ("subtitle",),
}
FRAMED = {"padding", "radius", "border", "shadow", "background", "background_blur"}
HIDDEN = {"hidden", "system.hidden", "none"}


class Batch:
    """Read each document revision once even when dozens of fields are shown."""

    def __init__(self, doc, ids):
        self.doc, self.ids = doc, ids
        self.version = None

    @property
    def current(self):
        revision = (self.doc.revision, id(self.doc.data))
        if self.version != revision:
            self.rows = {item["id"]: item for item in self.doc.items(auxiliary=True) if item["id"] in self.ids}
            self.version = revision
        return self.rows

    def editable(self):
        rows = self.current
        return len(rows) == len(self.ids) and not any(self.doc.locked(c) for c in rows.values())

    def selected(self, scope):
        rows = [item for item in self.current.values() if item.get("type", "screen") in KINDS[scope]]
        if scope == "recording":
            return [item for item in rows if not inserted(item)]
        if scope == "visual":
            # The first visual readout uses stickers, then animations, then videos.
            rows.sort(key=lambda item: {"motion": 1, "video": 2}.get(item["type"], 0))
        return rows


def scene(doc, item):
    return DEFAULT_STYLE | doc.data.get("style", {}) | item.get("style", {})


def _style_value(values, key):
    if key == "radius" and values["frame"] != "none":
        radius = values.get("frame_inner")
        return radius if radius is not None else frame_defaults(values["frame"])["frame_inner"]
    if key == "cursor_visible":
        return values["cursor"] not in HIDDEN
    if key == "cursor_hide_idle":
        return values["cursor_idle"] > 0
    if key == "background":
        kind = values["background"]
        return (kind, values["pattern"] if kind == "pattern" else values.get("image", ""))
    return values[key]


def _set_style(item, values, key, value):
    patch = item.setdefault("style", {})
    if key in FRAMED and inserted(item):
        item["uses_frame_style"] = True
    if key == "radius" and values["frame"] != "none":
        patch["frame_inner"] = value
    elif key == "cursor_visible":
        current = values["cursor"]
        if value and current in HIDDEN:
            saved = values["cursor_hidden_style"]
            patch.update(cursor="system" if saved in HIDDEN else saved, cursor_hidden_style="system")
        elif not value and current not in HIDDEN:
            patch.update(cursor="none", cursor_hidden_style=current)
    elif key == "cursor":
        patch.update(cursor=value, cursor_hidden_style="system")
    elif key == "cursor_hide_idle":
        delay = values["cursor_idle"] or values["cursor_delay"]
        patch.update(cursor_delay=delay, cursor_idle=delay if value else 0.0)
    elif key == "background":
        kind, source = value
        patch["background"] = kind
        patch["pattern" if kind == "pattern" else "image"] = source
    else:
        patch[key] = value


def _lens_value(values, key):
    group = key.split("_", 1)[0]
    if group == "texture":
        return values[key]
    if key.endswith("_active"):
        return enabled(values, group)
    return strength(values, group)


def _set_lens(item, values, key, value):
    group = key.split("_", 1)[0]
    changes = component(values, group)
    if group == "texture":
        changes[key] = value
    elif key.endswith("_active"):
        changes.update(level(group, value, strength(values, group)))
    else:
        # The batch sliders are available even when the corresponding switch
        # is off. A strength change must not implicitly toggle that switch.
        changes.update(level(group, enabled(values, group), value))
    item.update(changes)


@dataclass(frozen=True)
class Field:
    ui: object
    batch: Batch
    scope: str
    ids: tuple
    key: str
    fallback: object = None

    @property
    def ratio(self):
        project = self.ui.doc.data
        return project["width"] / project["height"]

    def get(self, item):
        key, scope = self.key, self.scope
        if scope in ("primary", "recording"):
            return _style_value(scene(self.ui.doc, item), key)
        if scope == "lens":
            return _lens_value(Target(self.ui, "range", item).values, key)
        if scope == "video" and key == "mask_radius":
            return corner(item, self.ratio)
        if scope == "mask":
            if key == "intensity":
                return item.get("radius", 22.0) / 40.0
            if key == "roundness":
                return {"rectangle": 0.0, "circle": 0.5}.get(item.get("shape"), item.get(key, 0.08))
            if key == "transition_style" and key not in item:
                return "smooth" if item.get("fade_in") or item.get("fade_out") else "none"
        if scope == "visual" and key == "w":
            return item.get(key, 1.0 if item["type"] == "motion" else 0.28)
        return item.get(key, self.fallback)

    def put(self, item, value):
        key, scope = self.key, self.scope
        if scope in ("primary", "recording"):
            _set_style(item, scene(self.ui.doc, item), key, value)
        elif scope == "lens":
            _set_lens(item, Target(self.ui, "range", item).values, key, value)
        elif scope == "video" and key == "mask_radius":
            item.update(geometry(item, self.ratio, radius=value))
        elif scope == "visual" and key == "w":
            if item["type"] == "video":
                item.update(geometry(item, self.ratio, width=value))
            elif item["type"] == "motion":
                old = max(0.001, item.get("w", 1.0))
                item.update(w=value, h=item.get("h", 1.0) * value / old)
            else:
                item.update(w=value, preserve_aspect=True)
        elif scope == "sound" and key in ("fade_in", "fade_out"):
            item[key] = min(item["duration"], max(0.0, value))
        elif scope == "zoom" and key in ("x", "y"):
            item.update(automatic=False)
            item[key] = value
        elif scope == "mask" and key == "intensity":
            item["radius"] = 40 * value
        elif scope == "mask" and key == "roundness":
            item.update(roundness=value, shape="rounded")
        else:
            item[key] = value

    def targets(self):
        by_id = self.batch.current
        return [by_id[i] for i in self.ids if i in by_id]

    def values(self):
        return [self.get(item) for item in self.targets()]

    @property
    def name(self):
        return "group_" + self.scope + "_" + self.key

    def read(self):
        first, *rest = self.values()
        mixed = (
            any(abs(x - first) > 0.00001 for x in rest)
            if type(first) in (float, int)
            else any(x != first for x in rest)
        )
        return first, mixed
