"""EditorStore placement and the inheritable subset of StickerClip preferences."""
from __future__ import annotations

import json
from math import hypot, isfinite

from engine.native_layers import visual_layer
from engine.stickers import is_sticker

PREFERENCE = "editor/stickerCreationDefaults"
_BASE = dict(animation="pop", animation_curve="swift", enter_duration=.45, exit_duration=.3,
             backdrop_blur=20., blur_camera=False, hide_screen=False, hide_camera=False)
_ANIMATIONS = {"none", "fade", "pop", "slideLeft", "slideUp", "slideRight", "slideDown",
               "slideTopLeft", "slideTopRight", "slideBottomLeft", "slideBottomRight"}
_LOCATIONS = ((.50, .50), (.20, .22), (.80, .22), (.20, .78), (.80, .78),
              (.50, .20), (.50, .80), (.18, .50), (.82, .50))


def _options(data):
    result = _BASE.copy()
    if data.get("animation") in _ANIMATIONS:
        result["animation"] = data["animation"]
    if data.get("exit_animation") in _ANIMATIONS:
        result["exit_animation"] = data["exit_animation"]
    if data.get("animation_curve") in ("swift", "gentle", "smooth"):
        result["animation_curve"] = data["animation_curve"]
    for key, limit in (("enter_duration", 2.), ("exit_duration", 2.), ("backdrop_blur", 60.)):
        v = data.get(key)
        if isinstance(v, (int, float)) and isfinite(v):
            result[key] = min(max(v, 0.), limit)
    for key in ("blur_camera", "hide_screen", "hide_camera"):
        if isinstance(data.get(key), bool):
            result[key] = data[key]
    return result


def remembered(settings):
    try:
        data = json.loads(settings.value(PREFERENCE, "{}"))
        if isinstance(data, dict) and data.get("version") == 1:
            return _options(data)
    except (TypeError, ValueError, OverflowError):
        pass
    return _BASE.copy()


def remember_image(doc, settings, reason):
    """A move, selection, title edit or cancelled drag never replaces these defaults."""
    if (len(doc.selection) != 1 or not doc.undo_stack or
            reason in ("撤销", "重做", "删除", "取消", "添加", "粘贴", "导入素材")):
        return
    item = doc.lookup(doc.selection[0])
    if not item or item.get("type") != "image" or item.get("design"):
        return
    _, (before, _, _) = doc.undo_stack[-1]
    old = next((e for e in before["effects"] if e["id"] == item["id"] and e["type"] == "image"), None)
    if not old:
        return
    updated = _options(item)
    if updated != _options(old):
        settings.setValue(PREFERENCE, json.dumps({"version": 1, **updated}, separators=(",", ":")))


def layer_for(document, start, duration, preferred=None):
    spans = [(e["start"], e["duration"], e.get("layer", 0)) for e in document.data["effects"]
             if is_sticker(e) or e.get("type") in ("motion", "video")]
    if preferred is not None and not any(k == preferred and a < start+duration-1e-6 and a+b > start+1e-6
                                         for a,b,k in spans):
        return preferred
    return visual_layer(spans, start, duration)


def image_placement(doc, settings, t, preferred=None):
    minimum = min(.25, max(doc.duration, 0.))
    start = min(max(t, 0.), doc.duration - minimum)
    duration = max(min(3. if preferred is None else preferred, doc.duration - start), minimum)
    visible = [(e.get("x", .5), e.get("y", .5)) for e in doc.data["effects"]
               if is_sticker(e) and e["start"] <= start < e["start"] + e["duration"]]

    def clearance(point):
        x, y = point
        return min(hypot(x - px, y - py) for px, py in visible)

    x, y = max(_LOCATIONS, key=clearance) if visible else _LOCATIONS[0]
    appearance = dict(x=x, y=y, w=.28 if visible else .38, layer=layer_for(doc, start, duration),
                      radius=18., preserve_aspect=True, opacity=1., border=0., border_color="#FFFFFF",
                      shadow=.24, shadow_radius=30., shadow_x=0., shadow_y=12.)
    return start, duration, appearance | remembered(settings)
