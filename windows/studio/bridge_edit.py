"""Native timeline patch and cue operations for the v0.4.3 AgentToolCatalog."""

from __future__ import annotations

from copy import deepcopy
import math
import re

from engine.style import DEFAULT_STYLE
from .document import finish, uid, layout, track, new_clip, MIN_CLIP, AUXILIARY


def value(x, lo, hi):
    if isinstance(x, bool) or not isinstance(x, (float, int)) or not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f"参数应在 {lo:g} 和 {hi:g} 之间")
    return float(x)


def words(text):
    if not isinstance(text, str) or len(text) > 16000:
        raise ValueError("文字长度无效。")
    return text


def lookup(doc, key, kind=None):
    obj = doc.lookup(key)
    if not obj or doc.locked(obj) or kind and obj.get("type", "screen") != kind:
        raise ValueError("目标片段不存在或已锁定。")
    return obj


def describe(obj):
    from .assistant import filtered

    item = filtered(obj)
    kind = obj.get("type", "screen")
    item["end"] = finish(obj)
    if kind == "screen":
        item.update(
            source=dict(start=obj["in"], end=obj["in"] + obj["duration"] * obj["speed"], speed=obj["speed"]),
            availableSource=dict(start=0.0, end=obj.get("source_duration", obj["duration"])),
            sceneStyle=filtered(obj["style"]),
            audio=dict(volume=obj["volume"], muted=obj["muted"]),
        )
    else:
        item["timing"] = dict(startTime=obj["start"], duration=obj["duration"], endTime=finish(obj))
        if kind == "subtitle":
            item["secondary"] = obj.get("second", "")
    return dict(id=obj["id"], kind=kind, value=item)


def group(key):
    if key.startswith("camera_"):
        return "camera"
    if key.startswith(("cursor", "click")) and not key.endswith(("sound", "volume", "sounds")):
        return "cursor"
    if key.endswith(("volume", "muted", "loudness", "sound", "sounds")):
        return "audio"
    if key.startswith("opening"):
        return "opening"
    return "canvas"


def settings(doc):
    result = {}
    for key, v in (DEFAULT_STYLE | doc.data["style"]).items():
        if key == "image" or isinstance(v, (dict, list)):
            continue
        result.setdefault(group(key), {})[key] = v
    return result


RANGES = {
    "x": (0, 1),
    "y": (0, 1),
    "w": (0.001, 3),
    "h": (0.001, 3),
    "opacity": (0, 1),
    "radius": (0, 540),
    "padding": (0, 49),
    "shadow": (0, 1),
    "border": (0, 100),
    "rotation": (-360, 360),
    "scale": (0.05, 8),
    "content_scale": (0.05, 8),
    "angle": (-360, 360),
    "background_blur": (0, 150),
    "transition": (0, 12),
    "exit_transition": (0, 12),
    "pitch": (-85, 85),
    "yaw": (-85, 85),
    "roll": (-180, 180),
    "fade_in": (0, 86400),
    "fade_out": (0, 86400),
    "size": (1, 600),
    "box": (0, 1),
    "outline": (0, 60),
    "camera_border": (0, 50),
    "camera_zoom": (0.1, 3),
    "camera_scale": (0.1, 6),
    "frame_scale": (0.05, 6),
    "toolbar_scale": (0.05, 6),
    "pattern_scale": (0.05, 20),
    "opening_duration": (0.01, 15),
    "cursor_size": (0.05, 8),
    "cursor_idle": (0, 60),
    "cursor_tilt": (0, 60),
    "click_scale": (0.01, 8),
    "speed": (0.01, 100),
    "layer_index": (0, 10000),
}
ENUMS = {
    "shape": {"rectangle", "rounded", "circle"},
    "camera_shape": {"rectangle", "rounded", "circle"},
    "camera_mode": {"hidden", "behind", "inset", "original"},
    "fit": {"contain", "stretch", "cover"},
    "align": {"center", "left", "right"},
    "easing": {"spring", "linear", "smooth"},
    "pace": {"push", "hold", "pull"},
    "target": {"recording", "overlayVideo"},
    "background": {"pattern", "gradient", "solid", "none", "blur"},
    "cursor": {"arrow", "system", "none", "dot", "cross"},
    "click": {"ring", "none", "pulse", "burst", "glow"},
    "frame": {"none", "mac", "macDark", "browser", "browserDark", "tablet", "phone"},
    "animation": {"none", "fade", "rise", "pop", "typewriter"},
    "opening": {
        "none",
        "headline",
        "sideSlide",
        "spotlight",
        "triptych",
        "converge",
        "light3D",
        "orbit3D",
        "rise3D",
        "focusIn",
    },
    "typing_sound": {"felt", "laptop", "walnut", "typewriter"},
    "click_sound": {"quiet", "crisp", "trackpad"},
    "motion_sound": {"bass", "original"},
}
ALIASES = {
    "foregroundColor": "color",
    "screenFrame": "frame",
    "rotationDegrees": "rotation",
    "rotationX": "pitch",
    "rotationY": "yaw",
    "rotationZ": "roll",
    "width": "w",
    "height": "h",
    "secondary": "second",
    "showsSecondary": "second_visible",
    "fadeIn": "fade_in",
    "fadeOut": "fade_out",
    "isMuted": "muted",
    "cornerRadius": "radius",
    "shadowStrength": "shadow",
    "borderWidth": "border",
    "systemVolume": "system_volume",
    "microphoneVolume": "mic_volume",
    "backgroundOpacity": "box",
    "layerIndex": "layer_index",
    "leadIn": "transition",
    "enterDuration": "transition",
    "exitDuration": "exit_transition",
    "playbackRate": "speed",
}
BOOL = {
    "bold",
    "muted",
    "loop",
    "second_visible",
    "click_sounds",
    "motion_sounds",
    "typing_sounds",
    "hide_camera",
    "hide_screen",
    "linked",
    "italic",
    "underline",
    "mirror",
    "hidden",
    "automatic",
}
for k, default in DEFAULT_STYLE.items():
    if type(default) is bool:
        BOOL.add(k)
    elif isinstance(default, (int, float)):
        RANGES.setdefault(k, (0.0, 3.0) if k.endswith("volume") else (0.0, 1.0))
for k in (
    "click_volume",
    "motion_volume",
    "typing_volume",
    "focus",
    "texture_strength",
    "scanline",
    "roundness",
):
    RANGES[k] = (0, 1)
RANGES["focus_angle"] = (-90, 90)
RANGES["layer"] = RANGES.pop("layer_index")
ALIASES["layerIndex"] = "layer"
BOOL.update({"enabled", "duck"})
ENUMS["texture"] = {"none", "crt", "vhs", "fisheye", "film", "macro", "prism"}


def fields(patch):
    if not isinstance(patch, dict):
        raise ValueError("无效的属性。")
    out = {}
    for src, v in patch.items():
        key = ALIASES.get(src, src)
        if key in RANGES:
            out[key] = value(v, *RANGES[key])
        elif key in BOOL and type(v) is bool:
            out[key] = v
        elif key in ENUMS and v in ENUMS[key]:
            out[key] = v
        elif key in ("text", "second", "font", "frame_title", "frame_address", "opening_headline", "pattern"):
            out[key] = words(v)
        elif key in (
            "color",
            "color2",
            "border_color",
            "box_color",
            "outline_color",
            "click_color",
        ) and re.fullmatch(r"#[\da-fA-F]{6}", str(v)):
            out[key] = v
        elif key == "fontScale":
            out["size"] = 1080 * value(v, 0.001, 0.45)
        elif key == "bottomMargin":
            out["y"] = 1 - value(v, 0, 1)
        elif key == "maskShape":
            out["shape"] = {"矩形": "rectangle", "圆角矩形": "rounded", "圆形": "circle"}[v]
        elif key == "maskCornerRadius":
            out["radius"] = 1080 * value(v, 0, 0.5)
        elif key == "cameraMode":
            out["camera_mode"] = {"pictureInPicture": "inset", "videoInFront": "behind"}[v]
        else:
            raise ValueError("不支持该属性 " + str(src))
    return out


def style_patch(patch):
    out = {}
    for key, item in patch.items():
        change = {key: item}
        if key in ("canvas", "audio", "camera", "cursor", "opening") and isinstance(item, dict):
            change = {}
            for k, v in item.items():
                k = ALIASES.get(k, k)
                if (
                    key in ("camera", "cursor", "opening")
                    and k not in DEFAULT_STYLE
                    and f"{key}_{k}" in DEFAULT_STYLE
                ):
                    k = f"{key}_{k}"
                change[k] = v
        options = fields(change)
        for k in options:
            if k not in DEFAULT_STYLE and not k.endswith(("_sound", "_sounds", "_volume")):
                raise ValueError("无效的全片属性 " + str(k))
        out.update(options)
    return out


def _range(doc, params, marker=False):
    start = value(params["start"], 0.0, doc.duration)
    end = params.get("end", start + params.get("duration", 0 if marker else 2.5))
    end = value(end, start + (0 if marker else 0.001), doc.duration + 0.00001)
    return start, min(end, doc.duration)


def _update(doc, key, patch):
    obj = lookup(doc, key)
    patch = deepcopy(patch)
    if not isinstance(patch, dict):
        raise ValueError("无效的属性。")
    if track(obj) == "screen":
        source = patch.pop("source", {})
        if set(source) - {"start", "end", "speed"}:
            raise ValueError("无效的源片段属性。")
        style = style_patch(patch.pop("sceneStyle", {}))
        attrs = fields(patch.pop("audio", {}) | patch)
        if "speed" in attrs:
            source["speed"] = attrs.pop("speed")
        if set(attrs) - {"muted", "volume"}:
            raise ValueError("无效的片段属性。")
        if source:
            if not obj["speed"]:
                raise ValueError("无法对定格片段应用该操作。")
            a = value(source.get("start", obj["in"]), 0.0, obj["source_duration"])
            b = value(
                source.get("end", obj["in"] + obj["duration"] * obj["speed"]),
                a + 1e-6,
                obj["source_duration"] + 0.00001,
            )
            speed = value(source.get("speed", obj["speed"]), 0.05, 100.0)
            if b - a < MIN_CLIP * max(speed, obj["speed"]):
                raise ValueError("片段太短。")
            # Expand first so a complete change of source range never produces
            # an empty intermediate segment.
            old_a = obj["in"]
            old_b = old_a + obj["duration"] * obj["speed"]
            for lo, hi in ((min(old_a, a), max(old_b, b)), (a, b)):
                if abs(lo - obj["in"]) > 1e-6:
                    doc.trim(obj, obj["start"] + (lo - obj["in"]) / obj["speed"], True)
                if abs(hi - obj["in"] - obj["duration"] * obj["speed"]) > 1e-6:
                    doc.trim(obj, obj["start"] + (hi - obj["in"]) / obj["speed"], False)
            if speed != obj["speed"]:
                doc.set_speed(obj, speed)
        obj["style"].update(style)
        obj.update(attrs)
    else:
        if obj.get("type") == "image" and "design" in patch:
            from .ink_library import update_sticker
            obj.update(update_sticker(obj,patch.pop("design")))
        for section in ("timing", "position", "focus", "target"):
            if isinstance(patch.get(section), dict):
                patch.update(patch.pop(section))
        start = value(patch.pop("start", patch.pop("startTime", obj["start"])), 0.0, doc.duration)
        end = patch.pop("end", patch.pop("endTime", start + patch.pop("duration", obj["duration"])))
        end = value(end, start + (0.0 if obj["type"] == "marker" else 0.001), doc.duration + 0.00001)
        extra = {}
        if obj["type"] == "camera_motion":
            if "size" in patch:
                extra["size"] = value(patch.pop("size"), 0.01, 1.0)
            if "shape" in patch:
                shape = patch.pop("shape")
                if shape not in ("circle", "square", "horizontal", "vertical", "original", "fullscreen"):
                    raise ValueError("无效的相机形状。")
                extra["shape"] = shape
        obj.update(start=start, duration=end - start, **fields(patch), **extra)
    layout(doc.data)
    return describe(obj)


def _subtitles(doc, params):
    cues = params["cues"]
    if "subtitle" in doc.data["locks"] or not isinstance(cues, list) or not cues or len(cues) > 25000:
        raise ValueError("请检查字幕内容与轨道锁定状态。")
    existing = {e["id"]: e for e in doc.data["effects"] if e["type"] == "subtitle"}
    result = []
    ids = set()
    for entry in cues:
        start, end = _range(doc, entry)
        key = words(entry.get("id") or uid())
        if key in ids or (doc.lookup(key) and key not in existing):
            raise ValueError("字幕编号无效。")
        ids.add(key)
        e = deepcopy(existing.get(key, doc.data.get("caption_style", {})))
        e.update(
            id=key,
            type="subtitle",
            start=start,
            duration=end - start,
            text=words(entry["text"]),
            second=words(entry.get("secondary", entry.get("second", ""))),
        )
        result.append(e)
    doc.data["effects"] = [e for e in doc.data["effects"] if e["type"] != "subtitle"] + result
    return dict(
        cues=[
            dict(id=e["id"], text=e["text"], secondary=e["second"], start=e["start"], end=finish(e))
            for e in result
        ]
    )


def edit(doc, name, params):
    if name == "settings_set":
        options = style_patch(params.get("patch", params))
        doc.data["style"].update(options)
        return dict(settings=settings(doc))
    if name == "subtitles_set":
        return _subtitles(doc, params)
    if name == "subtitles_update_text":
        result = []
        for changes in params.get("cues", [params]):
            e = lookup(doc, changes["id"], "subtitle")
            for k, dst in [("text", "text"), ("secondary", "second"), ("second", "second")]:
                if k in changes:
                    e[dst] = words(changes[k])
            result.append(describe(e))
        return dict(cues=result)
    if name == "subtitles_style":
        if "subtitle" in doc.data["locks"]:
            raise ValueError("字幕轨已锁定。")
        updated = fields({k: v for k, v in params.items() if k != "revision"})
        doc.data.setdefault("caption_style", {}).update(updated)
        for e in doc.data["effects"]:
            if e["type"] == "subtitle":
                e.update(updated)
        return dict(style=updated)
    if name == "timeline_update":
        changes = params.get("changes")
        if changes is None:
            changes = [
                dict(id=params["id"], patch={k: v for k, v in params.items() if k not in ("revision", "id")})
            ]
        if not isinstance(changes, list) or not 1 <= len(changes) <= 2000:
            raise ValueError("无效的修改范围。")
        return dict(objects=[_update(doc, row["id"], row["patch"]) for row in changes])
    if name == "timeline_remove":
        ids = params.get("ids") or [params.get("id")]
        items = [lookup(doc, k) for k in ids]
        for key in AUXILIARY:
            if key in doc.data:
                doc.data[key] = [e for e in doc.data[key] if e["id"] not in ids]
        doc.choose(*items)
        doc.delete()
        return dict(removed=ids)
    if name in ("timeline_cut", "timeline_insert_black") and "screen" in doc.data["locks"]:
        raise ValueError("画面轨已锁定。")
    if name == "timeline_cut":
        ranges = params.get("ranges") or [params]
        if not isinstance(ranges, list) or len(ranges) > 5000:
            raise ValueError("无效的剪辑范围。")
        cuts = []
        for a, b in sorted(_range(doc, entry) for entry in ranges):
            if b - a < MIN_CLIP:
                raise ValueError("片段太短。")
            if cuts and a <= cuts[-1][1]:
                cuts[-1] = (cuts[-1][0], max(cuts[-1][1], b))
            else:
                cuts.append((a, b))
        removed = doc.cut_ranges(cuts)
        return dict(appliedRanges=[dict(start=a, end=b) for a, b in removed])
    if name == "timeline_insert_black":
        seg = new_clip("", value(params.get("duration", 2.0), MIN_CLIP, 86400.0), muted=True, speed=0.0)
        doc.insert([seg], value(params["start"], 0.0, doc.duration))
        return dict(id=doc.selection[0])
    start, end = _range(doc, params, name == "marker_add")
    if name == "marker_add":
        text = words(params.get("name", params.get("text", "")))
        obj = doc.add_effect("marker", start, end - start, text=text)
        return dict(added=True, marker=obj, occurrences=[obj])
    if name == "highlight_add":
        kind = params.get("style", "spotlight")
        if kind not in ("blur", "spotlight"):
            raise ValueError("未知的高亮效果。")
        x, y = value(params["x"], 0, 1), value(params["y"], 0, 1)
        w, h = value(params["width"], 0.001, 1 - x + 1e-6), value(params["height"], 0.001, 1 - y + 1e-6)
        options = dict(
            x=x + w / 2,
            y=y + h / 2,
            w=w,
            h=h,
            opacity=value(params.get("dim", 0.68), 0.0, 1.0),
            radius=28.0,
            space="source",
        )
    elif name in ("zoom_add", "motion3d_add"):
        kind = "zoom" if name == "zoom_add" else "tilt"
        options = fields(
            {k: v for k, v in params.items() if k not in ("start", "end", "revision", "duration")}
        )
        options.setdefault("x", 0.5)
        options.setdefault("y", 0.5)
        options.setdefault("transition", 0.7)
        options.setdefault("scale", 1.6 if kind == "zoom" else 1.0)
        if kind == "zoom":
            value(options["scale"], 1.05, 4.0)
            options["exit_transition"] = min(options["transition"], doc.duration - end)
            end += options["exit_transition"]
    else:
        raise ValueError("未知的剪辑操作。")
    obj = doc.add_effect(kind, start, end - start, **options)
    return dict(id=obj["id"], object=describe(obj))
