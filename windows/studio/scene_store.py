"""EditorStylePresetStore.swift and EditorScenePresetScope.swift."""

from __future__ import annotations

import json
import shutil
import uuid
from copy import deepcopy
from pathlib import Path

from engine.style import DEFAULT_STYLE, resolved_style
from formats.common import crop
from formats.project import SIDES
from formats.styles import dimensions

from .canvas_ratio import custom, pair
from .document import clip_at
from .theme import tr

PRESETS = "scene/presets"
DEFAULT = "scene/default_id"
WITH_CROP = "scene/default_crop_id"
FULL = [0., 0., 1., 1.]
PROGRAM = {key for key in DEFAULT_STYLE if key.startswith(("key_", "typing_", "motion_sound", "click_sound"))}
PROGRAM.update(("motion_volume", "click_volume"))
MIX = {"volume", "mic_volume", "system_volume", "camera_volume", "mic_muted", "system_muted", "match_loudness"}
BACKGROUND = {"background","image","color","color2","pattern","pattern_scale","pattern_opacity","angle"}


def load(settings):
    try:
        values = json.loads(settings.value(PRESETS, "{}"))
    except (TypeError, ValueError):
        return []
    if not isinstance(values, dict):
        return []
    result = []
    for name, record in values.items():
        if not isinstance(record, dict):
            continue
        if "style" not in record:
            # The previous Windows store keyed a bare appearance by name.
            record = dict(style=record, version=1,
                          id=uuid.uuid5(uuid.NAMESPACE_OID, "dogsc.scene." + name).hex)
        if isinstance(record["style"], dict) and isinstance(record.get("id"), str):
            result.append(record | {"name": name})
    return result


def store(settings, presets):
    settings.setValue(PRESETS, json.dumps({r["name"]: r for r in presets},
                                          allow_nan=False, ensure_ascii=False))
    settings.sync()
    if settings.status() != settings.Status.NoError:
        raise OSError(tr("预设未保存。请确认背景文件可读取后重试。"))


def by_id(settings, ident):
    if ident:
        return next((preset for preset in load(settings) if preset["id"] == ident), None)
    return None


def set_default(settings, ident):
    if settings.value(DEFAULT, "") != ident:
        settings.remove(WITH_CROP)
    if ident:
        settings.setValue(DEFAULT, ident)
    else:
        settings.remove(DEFAULT)


def preset_name(presets):
    index = 1
    used = {r["name"].casefold() for r in presets}
    while f"{tr('场景')} {index}".casefold() in used:
        index += 1
    return f"{tr('场景')} {index}"


def current_clip(doc):
    chosen = [c for c in doc.data["clips"] if c["id"] in doc.selection]
    return chosen[0] if len(chosen) == 1 else clip_at(doc.data, doc.position)


def source_size(data, clip):
    if clip and clip.get("path"):
        from .media import probe
        try:
            metadata = probe(clip["path"])
            return metadata["width"], metadata["height"]
        except (OSError, ValueError, RuntimeError):
            pass
    return data["width"], data["height"]


def snapshot(doc, name, ident=None):
    clip = current_clip(doc)
    style = resolved_style(doc.data, clip)
    if style.get("background") not in ("image", "video"):
        style["image"] = ""
    return dict(id=ident or uuid.uuid4().hex, name=name.strip(), version=3,
                ratio=doc.data.get("ratio", "适应"), custom_ratio=list(custom(doc.data)),
                crop=crop((clip or {}).get("crop")), style=deepcopy(style))


def retain(preset, data_dir):
    """Keep an explicitly saved scene's background independent of its project."""
    source = preset["style"].get("image")
    if not source:
        return preset
    source = Path(source).resolve(strict=True)
    directory = Path(data_dir) / "scene-backgrounds"
    directory.mkdir(parents=True, exist_ok=True)
    if source.parent == directory.resolve():
        return preset
    target = directory / (uuid.uuid4().hex + source.suffix)
    with target.open("xb") as out:
        try:
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, out, 1024 * 1024)
        except BaseException:
            out.close()
            target.unlink(missing_ok=True)
            raise
    return preset | {"style": preset["style"] | {"image": str(target)}}


def active_preset(editor):
    clip = current_clip(editor.doc) or {}
    saved = getattr(editor, "_saved_scene", None)
    if saved and clip.get("id") == saved[0]:
        return by_id(editor.settings, saved[1])
    return by_id(editor.settings, clip.get("scene_id", editor.doc.data.get("scene_id")))


def active_label(editor):
    scene = active_preset(editor)
    if not scene:
        return tr("场景预设"), False
    current = snapshot(editor.doc, scene["name"])
    saved = getattr(editor, "_saved_scene", None)
    if (saved and len(saved)>2 and saved[2] and saved[1] == scene["id"]
            and saved[0] == (current_clip(editor.doc) or {}).get("id")
            and current["style"].get("image") == saved[2]):
        # The retained copy belongs to the preset. The source clip still
        # points to the original file until the user applies that preset.
        current["style"]["image"] = scene["style"].get("image")
    changed = any(current[k] != scene[k] for k in ("crop","ratio","custom_ratio") if k in scene)
    for k, value in scene["style"].items():
        actual = current["style"].get(k)
        if k in MIX or actual == value:
            continue
        # Opening defaults may contain tuples. Compare their stored JSON
        # representation so a newly saved preset is not marked as edited.
        if isinstance(actual, (tuple, list, dict)) and json.loads(json.dumps(actual)) == value:
            continue
        changed = True
        break
    return scene["name"], changed


def effective(preset):
    style = deepcopy(preset["style"])
    if preset.get("version",1) < 2:
        style.pop("camera_visible", None)
    if style.get("background") in ("image","video") and not Path(style.get("image") or "").is_file():
        for key in BACKGROUND:
            style.pop(key, None)
    return style


def update_ratio(data, scene, source):
    if "ratio" not in scene:
        return
    values = scene.get("custom_ratio")
    custom_values = pair(*values) if isinstance(values, (list, tuple)) and len(values) == 2 else None
    a, b = custom_values or (16., 9.)
    side = (data.get("export_settings") or {}).get("side", 0)
    frame = crop(data["clips"][0].get("crop")) if data["clips"] else FULL
    canvas = dict(aspectRatio=scene["ratio"], crop=frame,
                  customAspectRatio=dict(width=a, height=b))
    w, h = dimensions(canvas, {"resolution": SIDES.get(side)}, *source)
    data.update(width=w, height=h, ratio=scene["ratio"], custom_ratio=[a,b])


def apply_default(data, settings):
    """First construction only. Never rewrite a project already opened from disk."""
    preference = settings.value("editor/cursor_theme", "system")
    data["style"]["cursor"] = preference if isinstance(preference,str) and preference else "system"
    scene = by_id(settings, settings.value(DEFAULT, ""))
    if scene:
        data["style"].update(effective(scene))
        data["scene_id"] = scene["id"]
        if settings.value(WITH_CROP, "") == scene["id"] and scene.get("version",1) >= 2:
            for clip in data["clips"]:
                clip["crop"] = crop(scene.get("crop"))
        update_ratio(data, scene, (data["width"], data["height"]))
    return data


def apply_scene(doc, scene, selected):
    """A partial scene owns the selected visuals, never another clip's live mix."""
    clips = doc.data["clips"]
    ids = set(selected)
    if not ids or not ids.issubset(c["id"] for c in clips):
        return False
    if any(doc.locked(c) for c in clips if c["id"] in ids):
        raise ValueError(tr("此轨道已锁定。"))
    all_clips = len(clips) == len(ids)
    shared = {c.get("source_id") for c in clips if c["id"] not in ids}
    style = effective(scene)
    visuals = {k:v for k,v in style.items() if k not in MIX | PROGRAM}
    supports_crop = scene.get("version",1) >= 2
    source = source_size(doc.data, clips[0])
    change = tr("应用场景预设“%@”").replace("%@", scene["name"])
    with doc.edit(change):
        for clip in clips:
            if clip["id"] not in ids:
                continue
            clip.setdefault("style",{}).update(deepcopy(visuals))
            clip["scene_id"] = scene["id"]
            if clip.get("inserted_id"):
                clip["uses_frame_style"] = True
            if supports_crop and not clip.get("motion_path") and not clip.get("image_path"):
                clip["crop"] = crop(scene.get("crop"))
                if clip.get("source_id") not in shared and not clip.get("inserted_id"):
                    for source_record in doc.data.get("recordings", ()):
                        if source_record.get("id") == clip.get("source_id"):
                            source_record["crop"] = list(clip["crop"])
        if all_clips:
            doc.data["scene_id"] = scene["id"]
            if scene.get("version",1) >= 3:
                doc.data["style"].update({k:v for k,v in style.items() if k in PROGRAM})
                for clip in clips:
                    for key in PROGRAM:
                        clip["style"].pop(key, None)
        update_ratio(doc.data, scene, source)
    return True

