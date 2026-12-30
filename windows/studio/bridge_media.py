"""Place local, explicitly approved media and isolated transparent HTML renders."""

from __future__ import annotations
from copy import deepcopy
from pathlib import Path

from engine.output import destination
from .document import uid, new_clip
from .bridge_edit import value, fields, words, lookup
from .jobs import fingerprint
from .media import probe, VIDEO, IMAGE, AUDIO
from .media_catalog import add_asset, asset_ids, reconcile_agent, register_animation
from .storage import files_in, safe_child, signature

WEB = {".html", ".htm", ".dmhtml"}


def _path(p, allowed):
    path = Path(p)
    if (
        not path.is_absolute()
        or path.drive.startswith("\\")
        or path.is_reserved()
        or ":" in str(path)[len(path.drive) :]
        or path.suffix.casefold() not in allowed
    ):
        raise ValueError("仅支持本地媒体文件。")
    path = path.resolve(strict=True)
    if path.drive.startswith("\\") or not path.is_file() or path.suffix.casefold() not in allowed:
        raise ValueError("无效的素材文件。")
    return path


def _asset(doc, path):
    asset = str(path)
    add_asset(doc.data, asset)
    return dict(assetId=fingerprint(asset.casefold())[:24], path=asset, name=path.name)


def _group(cache, project):
    # Match _path()'s canonical spelling, including Windows 8.3 aliases,
    # when a tool later places a path it received from media_import.
    return cache.resolve() / "imports" / fingerprint(project["id"])[:24]


def _copy(doc, path, folder, cancel):
    if str(path) in files_in(doc.data):
        return path
    before = signature(path)
    folder = folder / fingerprint([str(path), before])[:24]
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / path.name
    if out.is_file() and out.stat().st_size == path.stat().st_size:
        return out
    with destination(out, cancel) as tmp:
        with path.open("rb") as src, tmp.open("wb") as dest:
            while chunk := src.read(2**20):
                if cancel():
                    raise InterruptedError()
                dest.write(chunk)
        if signature(path) != before or tmp.stat().st_size != path.stat().st_size:
            raise OSError("素材复制不完整。")
    return out


def _place(doc, name, p, path):
    role = {"timeline_add_audio": "audio", "timeline_add_video": "video", "timeline_add_sticker": "image"}[
        name
    ]
    info = probe(path)
    if info["kind"] != role and not (role == "audio" and info["has_audio"]):
        raise ValueError("素材类型不匹配。")
    start = value(p["start"], 0.0, doc.duration - 0.001)
    left = doc.duration - start
    length = info["duration"]
    duration = min(length, left) if role != "image" else value(p["end"], start + 0.001, doc.duration) - start
    options = {"speed": 1.0, "in": 0.0, "source_duration": length, "path": str(path)}
    if role in ("video", "audio"):
        options["volume"] = value(p.get("volume", 1.0), 0.0, 3.0)
        options["muted"] = False
    if role == "audio":
        kind = p.get("kind", "music")
        if kind not in ("music", "voiceover", "effect"):
            raise ValueError("无效的声音类型。")
        options["audio_kind"] = kind
        for item in doc.data["effects"]:
            if (
                item["type"] == "audio"
                and item.get("path") == str(path)
                and abs(start - item["start"]) < 1e-5
                and item.get("audio_kind", "music") == kind
            ):
                return dict(id=item["id"], path=str(path), reused=True)
    else:
        ratio = doc.data["width"] / doc.data["height"]
        scale = ratio * info["height"] / max(info["width"], 1)
        width = value(p.get("width", min(0.4, 0.8 / max(scale, 0.001))), 0.001, 3)
        options.update(
            x=value(p.get("x", 0.5), 0.0, 1.0),
            y=value(p.get("y", 0.5), 0.0, 1.0),
            w=width,
            h=width * scale,
            opacity=value(p.get("opacity", 1), 0.0, 1.0),
        )
    attrs = {k: p[k] for k in ("maskShape", "maskCornerRadius", "cameraMode", "fadeIn", "fadeOut") if k in p}
    options.update(fields(attrs))
    effect = doc.add_effect(role, start, duration, **options)
    return _asset(doc, path) | dict(id=effect["id"], start=start, end=start + duration, reused=False)


def _pages(doc, cache):
    return {str(Path(item["html_path"])) for item in doc.items() if item.get("html_path")} | {
        str(p)
        for p in (cache.parent / "templates").rglob("*")
        if p.suffix.lower() in WEB
        and p.is_file()
        and p.resolve().is_relative_to((cache.parent / "templates").resolve())
    }


def _template(doc, cache, p):
    from motion.document import read_local, MotionDocument

    paths = _pages(doc, cache)
    name = p.get("path", "")
    if not name:
        return dict(templates=sorted(paths))
    if not Path(name).is_absolute():
        name = safe_child(cache.parent / "templates", name)
    if str(Path(name)) not in paths:
        raise ValueError("模板不在项目或本机模板目录内。")
    source = read_local(_path(name, WEB))
    item = MotionDocument.parse(source)
    result = dict(path=name, duration=item.duration, properties=item.fields, elementEdits=item.edits)
    if p.get("includeSource"):
        result["html"] = source
    return result


def _sound(cache, events, cancel, length=None):
    from motion.foley import synthesize

    path = cache / (fingerprint([events, length]) + ".wav")
    if not path.exists():
        synthesize(events, path, cancel=cancel, length=length)
    return path


def _motion(doc, name, p, resources, cache, folder, progress, cancel):
    from motion import preview_motion, render_motion

    if name == "template_read":
        return _template(doc, cache, p)
    if name == "html_preview":
        path = _template(doc, cache, p)["path"]
        times = p.get("times", [0.0])
        if not isinstance(times, list) or not 1 <= len(times) <= 24:
            raise ValueError("无效的取样时间。")
        images = preview_motion(
            doc.data, resources, cache, Path(path), times, progress=progress, cancel=cancel
        )
        output = []
        for t, data in zip(times, images):
            png = folder / (uid() + ".png")
            with destination(png, cancel) as temporary:
                temporary.write_bytes(data)
            output.append(dict(time=t, path=str(png)))
        return dict(frames=output)
    old = None
    if name == "html_update":
        key = p.get("id")
        if key is None:
            key = next(
                (
                    e["id"]
                    for e in doc.items()
                    if e.get("html_path") and p.get("path") in (e["html_path"], e.get("path"))
                ),
                None,
            )
        old = lookup(doc, key)
        if not old.get("html_path"):
            raise ValueError("请选择 HTML 动效。")
        if "html" not in p:
            raise ValueError("缺少 HTML 源码。")
    source = p.get("html")
    if not source:
        source = Path(_template(doc, cache, dict(path=p["templatePath"]))["path"])
    placement = p.get("placement", "overlay")
    if placement not in ("overlay", "main"):
        raise ValueError("无效的动效位置。")
    if old:
        start = old["start"]
    else:
        start = value(p.get("start", doc.position), 0.0, doc.duration)
        if placement == "overlay" and start >= doc.duration:
            raise ValueError("播放头后没有空余时间。")
        if ("motion" if placement == "overlay" else "screen") in doc.data["locks"]:
            raise ValueError("目标轨道已锁定。")
    token = fingerprint(p | {"start": start})
    if name == "html_create" and not p.get("copy"):
        for e in doc.items():
            if e.get("motionRequest") == token and e["start"] == start:
                return dict(id=e["id"], path=e["html_path"], reused=True)
    duration = value(p["duration"], 0.02, 3600.0) if "duration" in p else None
    result = render_motion(
        doc.data,
        resources,
        cache,
        source,
        item=deepcopy(old),
        duration=duration,
        progress=progress,
        cancel=cancel,
    )
    previous = old.get("html_path") if old else None
    if old:
        result.pop("type", None)
        old.update(result)
        old.pop("motionRequest", None)
        item = old
    else:
        duration = result.pop("duration")
        result.pop("type", None)
        result.update(name=words(p["name"]), motionRequest=token)
        if placement == "main":
            item = new_clip(
                result["path"], duration, has_audio=False, **{k: v for k, v in result.items() if k != "path"}
            )
            if not p.get("framed", False):
                item["style"].update(padding=0.0, frame="none", shadow=0.0, border=0.0, radius=0.0)
            doc.insert([item], start)
            item = doc.selected()[0]
        else:
            width = value(p.get("width", 1.0), 0.001, 3.0)
            result.update(
                x=value(p.get("x", 0.5), 0.0, 1.0), y=value(p.get("y", 0.5), 0.0, 1.0), w=width, h=width
            )
            item = doc.add_effect("motion", start, min(duration, doc.duration - start), **result)
        if p.get("soundPath") or p.get("sound"):
            path = (
                _path(p["soundPath"], AUDIO)
                if p.get("soundPath")
                else _sound(folder, p["sound"], cancel, min(60.0, duration))
            )
            audio = _place(doc, "timeline_add_audio", dict(start=start, kind="effect"), path)
            track = doc.lookup(audio["id"])
            track["duration"] = min(track["duration"], duration)
            track["motionID"] = item["id"]
            doc.choose(item)
    label = item.get("html_name") or str(item.get("name") or Path(item["html_path"]).stem) + ".html"
    item["html_name"] = label
    register_animation(doc.data, item["html_path"], label, previous)
    return dict(id=item["id"], path=item["html_path"], renderedPath=item["path"], reused=False)


def media_action(doc, name, params, resources, cache, progress, cancel):
    previous = asset_ids(doc.data)
    result = _media_action(doc, name, params, resources, cache, progress, cancel)
    reconcile_agent(doc.data, previous)
    return result


def _media_action(doc, name, params, resources, cache, progress, cancel):
    folder = _group(Path(cache), doc.data)
    folder.mkdir(parents=True, exist_ok=True)
    if name == "media_import":
        sources = params["paths"]
        if not isinstance(sources, list) or not 1 <= len(sources) <= 100:
            raise ValueError("请检查素材列表。")
        rows = []
        for i, p in enumerate(sources):
            path = _path(p, AUDIO | IMAGE | VIDEO)
            info = probe(path)
            path = _copy(doc, path, folder, cancel)
            rows.append(_asset(doc, path) | {"kind": info["kind"]})
            progress((i + 1) / len(sources))
        return dict(assets=rows)
    if name in ("image_download", "sound_download"):
        from .bridge_download import import_public_asset

        path, provenance = import_public_asset(name, params, folder, cancel)
        doc.data.setdefault("credits", {})[path.name] = provenance
        return _asset(doc, path) | dict(projectPath=str(path), duration=probe(path)["duration"])
    if name in ("timeline_add_audio", "timeline_add_video", "timeline_add_sticker"):
        path = _path(params["path"], AUDIO | VIDEO | IMAGE)
        path = _copy(doc, path, folder, cancel)
        return _place(doc, name, params, path)
    if name == "sound_create":
        path = _sound(folder, params["events"], cancel)
        if "start" in params:
            return _place(doc, "timeline_add_audio", params | dict(kind="effect"), path)
        return _asset(doc, path) | dict(duration=probe(path)["duration"])
    if name in ("template_read", "html_create", "html_update", "html_preview"):
        return _motion(doc, name, params, resources, cache, folder, progress, cancel)
    raise ValueError(name)
