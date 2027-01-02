"""Apply EditorEffectTransfer's selected groups without replacing host media."""
from __future__ import annotations

from copy import deepcopy

from engine.native_transfer import place, edit as native_edit
from formats.common import uuid_for
from formats.effects import read_effects
from formats.optics import read_tracks
from formats.styles import AUDIO, read_style
from .clip_placement import _roles, _TRACKS, _STALE
from .document import track
from .theme import tr
from .timeline_transfer import Projection, _check_locks


def _role(item):
    if track(item) == "screen":
        return "primarySegment"
    kind = item.get("type")
    if kind == "motion":
        if item.get("html_path") or item.get("source_html"):
            return "animation"
        return "videoClip" if item.get("path") else "sticker"
    return {"camera_motion":"cameraMotion", "screen_effects":"screenEffect", "tilt":"screenMotion",
            "zoom":"zoom", "blur":"mosaic", "spotlight":"mosaic", "image":"sticker", "text":"sticker",
            "video":"videoClip", "audio":"audioClip", "subtitle":"subtitle"}.get(kind)


def eligible(doc, payload, targets=None):
    if not payload or not payload.get("groups") or not payload.get("role"):
        return []
    items = doc.selected() if targets is None else targets
    return [item for item in items if not doc.locked(item) and _role(item) == payload["role"]]


def _source(payload, packet, groups):
    """Rebind the copied canvas asset if another import changed logical names."""
    copied = payload["copied"]
    if payload["role"] != "primarySegment" or "背景、布局与样机" not in groups:
        return copied
    copied = deepcopy(copied)
    scene = copied.get("primaryAppearance") or {}
    background = (scene.get("canvas") or {}).get("backgroundSource") or {}
    if background.get("kind") in ("projectImage", "projectVideo"):
        if packet.data.get("id") != payload.get("project"):
            raise ValueError(tr("请在原项目内粘贴主轨道片段；跨项目请使用“导入录屏项目”。"))
        path = payload.get("assets", {}).get(background.get("relativePath"))
        if path:
            background["relativePath"] = packet.logical(path)
    return copied


def _apply_delta(target, old, new, *, protected=()):
    """Retain omitted host defaults and untouched, higher-precision values."""
    for key in (old.keys() | new.keys()) - set(protected):
        if old.get(key) == new.get(key):
            continue
        if key not in new:
            target.pop(key, None)
        else:
            target[key] = deepcopy(new[key])


def _primary(packet, payload, before, result, targets, groups):
    source, = payload["clips"]
    old = {s["id"]: s for s in before["sourceSequence"]["segments"]}
    for segment in result["sourceSequence"]["segments"]:
        key = segment["id"]
        if key not in targets:
            continue
        target = packet.by_id[key]
        style = target.setdefault("style", {})
        if segment.get("mediaRotation") != old[key].get("mediaRotation"):
            if segment.get("mediaRotation"):
                from formats.rotation import normalized
                target["media_rotation"] = normalized(segment["mediaRotation"])
            else:
                target.pop("media_rotation", None)
        if segment.get("sceneStyle") != old[key].get("sceneStyle"):
            def decode(value):
                return read_style(value.get("sceneStyle") or packet.project, packet, packet.width,
                                  packet.height, scene=True)
            _apply_delta(style, decode(old[key]), decode(segment))
        if segment.get("media") and "背景、布局与样机" in groups:
            target["uses_frame_style"] = bool(segment["media"].get("usesFrameStyle"))
        if "音量与静音" in groups:
            # A Windows capture can store the system WAV separately. Retain
            # the gain factorization and its microphone mute independently.
            target.update(volume=source.get("volume", 1.), muted=bool(source.get("muted")))
            for name in (*AUDIO.values(), "volume", "camera_volume"):
                if name in source.get("style", {}):
                    style[name] = source["style"][name]
                else:
                    style.pop(name, None)


def _timed(packet, before, result, targets, role, groups):
    """Decode only the affected lane. Motion neighbours determine return timing."""
    field = next(key for key, value in _TRACKS.items() if value == role)
    def rows(timeline):
        selected = timeline.get(field, [])
        if role not in ("zoom", "screenMotion", "cameraMotion"):
            selected = [item for item in selected if item["id"] in targets]
        subset = {field: selected, "subtitleStyle": timeline.get("subtitleStyle")}
        if role in ("screenEffect", "cameraMotion"):
            entries = read_tracks(subset)["screen_effects" if role == "screenEffect" else "camera_motion"]
        else:
            entries = read_effects(subset, packet, packet.width, packet.height)
        return {item["id"]: item for item in entries if item["id"] in targets}
    old, new = rows(before), rows(result)
    if set(new) != targets or set(old) != targets:
        raise ValueError(tr(_STALE))
    for key, value in new.items():
        target = packet.by_id[key]
        # A motion's effective return may change its preview span, never its
        # authored position. Other roles keep both endpoints exactly.
        protected = {"id", "start", "in", "speed", "path", "source_duration", "html_path", "source_html",
                     "text", "second", "layer", "lane", "audio_parts", "audio_group", "video_origin"}
        if role not in ("zoom", "screenMotion", "cameraMotion"):
            protected.add("duration")
        _apply_delta(target, old[key], value, protected=protected)
        if role == "mosaic" and "位置与大小" in groups and target.get("space") != "source":
            # Legacy canvas-space masks were mapped into a source rect on
            # projection. Do not apply that transform again on the next save.
            target.update({key:value[key] for key in ("space","x","y","w","h")})
        if role == "videoClip" and "音量" in groups:
            # Original VideoClip has one volume, no independent mute switch.
            # A stale Windows mute must not suppress a pasted nonzero volume.
            if value.get("volume",0.) > 0 and target.get("muted"):
                target["muted"] = False


def paste_attributes(doc, payload, groups, targets=None):
    """Validate the complete request before writing any member of a selection."""
    if not groups:
        return 0
    if not payload.get("groups"):
        raise ValueError(tr("请只复制一个源片段"))
    doc.commit()
    selected = eligible(doc, payload, targets)
    if not selected:
        raise ValueError(tr("请选择同类片段"))
    packet = Projection(doc.data)
    roles = _roles(packet)
    ids = {uuid_for(e["id"]) for e in selected}
    if any(roles.get(key) != payload["role"] for key in ids):
        raise ValueError(tr(_STALE))
    selection = [{roles[key]: {"_0": key}} for key in ids]
    sources = list(packet.sources.values())
    try:
        reply = place(packet.timeline, sources, selection=selection, project=packet.project,
                      copied=_source(payload, packet, groups), groups=list(dict.fromkeys(groups)))
        before = native_edit(packet.timeline, sources, "baseline")
    except ValueError as error:
        raise ValueError(tr(str(error))) from error
    result = reply["timeline"]
    if set(reply["ids"]) != ids:
        raise ValueError(tr(_STALE))
    _check_locks(doc.data["locks"], before, result)
    with doc.edit(tr("粘贴属性")):
        if payload["role"] == "primarySegment":
            _primary(packet, payload, before, result, ids, groups)
        else:
            _timed(packet, before, result, ids, payload["role"], groups)
    return len(ids)

