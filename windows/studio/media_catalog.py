"""Project media identities and folder membership. No UI or file access."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import unicodedata
import uuid

from . import media


def display_name(data, path):
    """MediaAsset.displayName, indexed by the logical asset's saved path."""
    entry = data.get("asset_info", {}).get(path, {})
    name = entry.get("name") or ""
    return Path(name).stem or name


def _uuid_name(value):
    if len(value) != 36:
        return False
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def clip_name(data, item):
    """EditorClipNames and HTMLMotionEditing.DisplayNames for shelf rows."""
    from .theme import tr

    kind = item["type"]
    if kind == "text":
        return item.get("text", "")
    if kind == "image" and item.get("design"):
        design = item["design"]
        if design.get("motion") and design.get("symbol","").startswith("ink."):
            from engine.ink import annotation_title
            return annotation_title(design, tr)
    if kind in ("blur", "spotlight"):
        return tr("柔化" if kind == "blur" else "突出")
    path = item.get("path") or ""
    if kind == "motion":
        if item.get("title_scene_id"):
            from .title_design import label_for
            return label_for(item)
        source = item.get("html_path") or path
        label = data.get("asset_info", {}).get(source, {}).get("name")
        for name in (label, item.get("html_name"), item.get("name"), Path(source).name):
            if not name:
                continue
            name = name.strip()
            if Path(name).suffix.lower() in (".html", ".htm", ".dmhtml", ".riv"):
                name = Path(name).stem
            if name and not (name.startswith(".motion-") and _uuid_name(name[8:])):
                return name
        return tr("动效")
    if kind == "video":
        if item.get("is_freeze"):
            return tr("定格")
        if source := item.get("recording_id"):
            from .storage import PRIMARY

            if source == PRIMARY:
                return tr("本项目录制")
            return next((r["name"] for r in data.get("recordings", ())
                         if r.get("id") == source and r.get("name")), "—")
    if kind == "audio" and (origin := item.get("video_origin")):
        return tr("麦克风" if origin.get("microphone") else "视频原声")
    if label := display_name(data, path):
        return label
    name = item.get("name") or Path(path).stem
    if kind == "audio" and (not name or _uuid_name(name)):
        audio = item.get("audio_kind") or item.get("kind")
        return tr({"effect": "音效", "voiceover": "旁白"}.get(audio, "音乐"))
    return name


def add_asset(data, path, role=None, name=None):
    """Keep the original import label and identity when a package renames files."""
    if path in data["assets"]:
        return
    data["assets"].append(path)
    data.setdefault("asset_info", {})[path] = dict(
        id=str(uuid.uuid4()).upper(), name=name or Path(path).name, kind=role or media.kind(path),
        importedAt=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


def folder_title(data, name, except_id=None):
    """Match MediaFolderIndex.uniqueName, including renamed generation folders."""
    def folded(value):
        return unicodedata.normalize("NFC", value).casefold()
    taken = {folded(f["name"]) for f in data.get("asset_folders", ()) if f["id"] != except_id}
    base = title = name.strip()
    suffix = 2
    while folded(title) in taken:
        title = f"{base} {suffix}"
        suffix += 1
    return title


def move_assets(data,paths,folder=None):
    # Preserve the canonical spelling from the asset list. Paths passed in
    # from file dialogs can use another case or the opposite slash direction.
    selected={Path(x) for x in paths}
    if folder is not None and not any(item["id"] == folder for item in data.get("asset_folders", ())):
        return
    for item in data.get("asset_folders",()):
        item["assets"]=[x for x in item["assets"] if Path(x) not in selected]
        if item["id"]==folder:
            item["assets"].extend(x for x in data["assets"] if Path(x) in selected)


def register_animation(data, path, name, previous=None):
    """Move one logical HTML asset to a new revision, keeping its stable ID."""
    if not previous or previous not in data["assets"] or path == previous:
        add_asset(data, path, "animation", name)
        return
    metadata = data.setdefault("asset_info", {})
    prior = metadata.pop(previous, None)
    if prior:
        metadata[path] = prior
    else:
        metadata[path] = dict(id=str(uuid.uuid4()).upper(), kind="animation",
                              name=name or Path(previous).name,
                              importedAt=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for owner in (data, *data.get("asset_folders", ())):
        owner["assets"] = list(dict.fromkeys(path if p == previous else p for p in owner["assets"]))


def asset_ids(data):
    info = data.get("asset_info", {})
    return {info.get(path, {}).get("id") or Path(path) for path in data.get("assets", ())}


def reconcile_agent(data, previous):
    """EditorMediaFolders.swift groups new, unfiled items by original kind."""
    from .theme import tr

    folders = data.get("asset_folders", [])
    filed = {Path(path) for folder in folders for path in folder["assets"]}
    additions = {}
    for path in data["assets"]:
        item = data.get("asset_info", {}).get(path, {})
        if (item.get("id") or Path(path)) not in previous and Path(path) not in filed:
            role = item.get("kind") or media.kind(path)
            additions.setdefault(role, []).append(path)
    for role, title in (("video", "AI 视频"), ("image", "AI 图片"), ("audio", "AI 音频"), ("animation", "AI 动效")):
        if role not in additions:
            continue
        folder = next((f for f in folders if f.get("generatedKind") == role), None)
        if folder is None:
            folder = dict(id=str(uuid.uuid4()).upper(), name=folder_title(data, tr(title)),
                          generatedKind=role, assets=[])
            data.setdefault("asset_folders", folders).append(folder)
        move_assets(data, additions[role], folder["id"])

