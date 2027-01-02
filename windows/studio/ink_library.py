"""StickerCatalog, StickerPlacement and AgentStickerTools for the Windows editor."""
from __future__ import annotations

from copy import deepcopy
from math import hypot, isfinite
import re

from engine.ink import catalog, design_for, is_ink
from engine.stickers import is_sticker
from .document import uid
from .sticker_creation import _LOCATIONS, layer_for
from .theme import tr


COMMON = ("ink.arrow.minimal", "ink.underline.sketch", "ink.pointer.gloss",
          "ink.focus.minimal", "ink.encircle.sketch", "ink.steps.gloss")
FOLDERS = {"arrow": "指示箭头", "pointer": "鼠标指针", "mark": "重点标记", "line": "划线强调",
           "number": "步骤编号", "chat": "标注气泡", "demo": "演示效果", "mine": "我的贴图"}
STYLES = {"minimal": "极简", "sketch": "手绘", "gloss": "立体"}
BOXES = {"focus", "encircle", "marker"}
ARROWS = {"arrow", "loopArrow"}
ENDPOINTS = ARROWS | {"underline"}
LIMITS = dict(height=(.005, 2), stroke=(1, 64), radius=(0, 300), bend=(-1, 1), head=(4, 180),
              approachX=(-5, 5), approachY=(-5, 5), duration=(0, 5), delay=(0, 5))


def _number(value, lo, hi):
    if type(value) not in (int, float) or not isfinite(value) or not lo <= value <= hi:
        raise ValueError("无效的标注参数")
    return value


def items():
    records = catalog()
    for item in records.values():
        item["title"] = tr(item["name"]) + " · " + tr(item["styleName"])
        if item["design"]["symbol"] == "ink.bubble":
            item["design"]["text"] = tr("点这里")
    return records


def matches(item, query):
    terms = query.casefold().split()
    category = FOLDERS[item["collection"]]
    text = " ".join((item["id"], item["title"], item["name"], category, tr(category), item.get("tags", "")))
    return all(term in text.casefold() for term in terms)


def annotation_title(design):
    from engine.ink import annotation_title as label
    return label(design, tr)


def motion_fields(kind, style):
    keys = ["duration", "delay"]
    if kind in BOXES:
        keys += ["height"]
    if kind in ENDPOINTS | {"focus", "encircle"}:
        keys += ["stroke"]
    if kind in ARROWS:
        keys += ["head", "bend"]
    if kind == "focus" or kind == "marker" and style == "gloss":
        keys += ["radius"]
    if kind == "pointer":
        keys += ["approachX", "approachY"]
    return keys


def sticker_list(query=None):
    if query is not None and not isinstance(query, str):
        raise ValueError("query must be a string.")
    result = []
    for key, item in items().items():
        if not matches(item, query or ""):
            continue
        d = item["design"]
        pen = d["motion"]
        kind = d["symbol"][4:]
        row = dict(stickerID=key, title=item["title"], category=tr(item["category"]),
                   width=item["width"], color=d["ink"], canMirror=kind in ("underline", "marker"),
                   canStretch=False, style=pen["style"], rotationDegrees=item["rotationDegrees"],
                   motion={k: pen[k] for k in motion_fields(kind, pen["style"])})
        if "text" in d:
            row["text"] = d["text"]
        result.append(row)
    return result


def _modify(design, patch):
    if not isinstance(patch, dict) or set(patch)-{"ink", "text", "motion", "mirrored"}:
        raise ValueError("无效的贴图属性")
    kind = design["symbol"][4:]
    if "ink" in patch:
        color = patch["ink"]
        if not isinstance(color, str) or not re.fullmatch(r"#?[A-Fa-f0-9]{6}", color):
            raise ValueError("Use #RRGGBB for drawn sticker color.")
        design["ink"] = "#" + color.lstrip("#").upper()
    if "text" in patch:
        if kind not in ("bubble", "steps") or not isinstance(patch["text"], str):
            raise ValueError("无效的标注文字")
        text = " ".join(patch["text"].splitlines()).strip()
        if not 1 <= len(text) <= 24 or len(text.encode("utf8")) > 256:
            raise ValueError("无效的标注文字")
        if kind == "steps":
            text = " ".join(text.split())
            if not re.fullmatch(r"[0-9]{1,3}( [0-9]{1,3}){0,2}", text):
                raise ValueError(tr("用空格分隔，最多 3 个编号，每个编号最多 3 位。"))
        design["text"] = text
    if "mirrored" in patch:
        if not isinstance(patch["mirrored"], bool) or patch["mirrored"] and kind not in ("marker", "underline"):
            raise ValueError("无效的标注参数")
        design["mirrored"] = patch["mirrored"]
    if "motion" in patch:
        motion = patch["motion"]
        pen = design["motion"]
        if not isinstance(motion, dict) or set(motion)-set(motion_fields(kind, pen["style"])):
            raise ValueError("无效的标注参数")
        for key, value in motion.items():
            pen[key] = _number(value, *LIMITS[key])


def update_sticker(effect, params):
    if not is_ink(effect) or not isinstance(params, dict):
        raise ValueError("无效的标注参数")
    result = deepcopy(effect)
    patch = params.get("design", params)
    _modify(result["design"], patch)
    result["name"] = annotation_title(result["design"])
    return result


def change_style(design, style):
    pen = design["motion"]
    if style == pen["style"]:
        return
    before = design_for(design["symbol"] + "." + pen["style"])
    after = design_for(design["symbol"] + "." + style)
    if design["ink"] == before["ink"]:
        design["ink"] = after["ink"]
    for key in ("stroke", "radius", "head", "bend"):
        if pen[key] == before["motion"][key]:
            pen[key] = after["motion"][key]
    pen["style"] = style


def sticker_spec(doc, key, at, *, x=None, y=None, width=None, opacity=1., layer=None,
                 end=None, color=None, text=None, imported=None):
    if doc.duration <= 0:
        raise ValueError(tr("请先在主轨道添加画面，再添加贴图。"))
    _number(at, 0 if end is not None else -float("inf"), doc.duration if end is not None else float("inf"))
    at = max(0., at)
    start = min(at, max(0., doc.duration-.25)) if end is None else at
    stop = min(start+3., doc.duration) if end is None else _number(end, start, doc.duration)
    if stop <= start:
        raise ValueError("无效的贴图时长")
    duration = stop-start
    if x is None or y is None:
        taken = [(e.get("x", .5), e.get("y", .5)) for e in doc.data["effects"] if is_sticker(e)
                 and e["start"] <= start < e["start"] + e["duration"]]
        x, y = max(_LOCATIONS, key=lambda p: min((hypot(px-p[0], py-p[1]) for px, py in taken), default=0.))
    if imported is None:
        item = items().get(key)
        if not item:
            raise ValueError("贴图不存在")
        d = item["design"]
        pen = d["motion"]
        pen["duration"] = min(pen["duration"], duration*.8)
        _modify(d, {k: v for k, v in (("ink", color), ("text", text)) if v is not None})
        source = dict(design=d, rotation=item["rotationDegrees"], name=annotation_title(d))
        default = item["width"]
    else:
        source = dict(path=imported["path"], name=imported["name"], rotation=0.)
        default = .22
    result = dict(type="image", id=uid(), start=start, duration=duration, speed=1.,
                  w=_number(default if width is None else width, .02, 1.5),
                  x=_number(x, 0, 1), y=_number(y, 0, 1), opacity=_number(opacity, 0, 1),
                  layer=layer_for(doc, start, duration, layer),
                  preserve_aspect=True, radius=0., shadow=0., shadow_y=0., shadow_radius=30.,
                  border=0., border_color="#FFFFFF", animation="none", animation_curve="swift",
                  enter_duration=min(.22, duration/4), exit_duration=min(.16, duration/4), backdrop_blur=0.,
                  **source, **{"in": 0.})
    if doc.locked(result) or (layer is not None and doc.locked(result | {"layer": layer})):
        raise ValueError(tr("此轨道已锁定。"))
    return result


def tool_sticker(doc, params):
    if (params.get("path") is not None or not isinstance(params.get("stickerID"), str)
            or not {"start", "end"} <= set(params) or params.get("end") is None):
        raise ValueError("Use a stickerID currently returned by sticker_list and provide start/end.")
    return sticker_spec(doc, params["stickerID"], params["start"], end=params["end"],
                        width=params.get("width"), x=params.get("x", .5), y=params.get("y", .5),
                        opacity=params.get("opacity", 1.), color=params.get("color"), text=params.get("text"))


def add_sticker(editor, key, at=None, **kwargs):
    from .clip_placement import reveal_tracks, show_tracks
    doc = editor.doc
    try:
        if key.startswith("mine-"):
            from .ink_shelf import PersonalStickers
            library = PersonalStickers(editor.host.data)
            kwargs["imported"] = library.imports()[key]
        obj = sticker_spec(doc, key, doc.position if at is None else at, **kwargs)
        editor.monitor.pause()
        if key.startswith("mine-"):
            obj["path"] = library.publish(key, editor.origin.parent if editor.origin else None)
        with doc.edit("添加贴图"):
            if "path" in obj:
                from .media_catalog import add_asset
                add_asset(doc.data, obj["path"], "image", obj["name"])
            doc.data["effects"].append(obj)
            show_tracks(doc.data, [obj])
            doc.choose(obj)
        reveal_tracks(editor.timeline, [obj])
        editor.monitor.seek(obj["start"])
        editor.timeline.ensure_visible()
        editor.changed_selection()
        return obj
    except (OSError, ValueError, KeyError) as exc:
        editor.notify(str(exc))


def build_stickers(ui):
    from .ink_shelf import InkShelf
    ui.ink_shelf = InkShelf(ui)
    ui.body.addWidget(ui.ink_shelf, 1)
