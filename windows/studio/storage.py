"""Portable projects. Only our own project documents can be updated in place.
Upstream projects are imported read-only, then saved as a separate package.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path, PureWindowsPath

from .document import new_clip, new_project, uid, layout, number
from .media import probe, from_video
from .zoom import automatic_zoom

PRIMARY = "00000000-0000-0000-0000-000000000001"
FILE_KEYS = ("path", "pointer", "system_audio", "microphone", "camera", "html_path", "source_html")


def safe_child(folder, value):
    if not value:
        return ""
    path = PureWindowsPath(value)
    if path.anchor or ".." in path.parts or ":" in str(value) or "/" == value[0]:
        raise ValueError(f"工程素材路径需要位于项目内：{value}")
    child = (folder / value).resolve()
    if not child.is_relative_to(folder.resolve()):
        raise ValueError("素材路径超出项目文件夹。")
    return str(child)


def map_files(project, func):
    """Replace all managed resource slots in a clone, leaving live state alone."""
    d = deepcopy(project)
    owners = d["clips"] + d["effects"] + d.get("recordings", [])
    # VisualTrackTransfer stores the original appearance and source metadata
    # while a clip is on the opposite track. These are ordinary local assets.
    origins = [owner[key] for owner in owners for key in ("main_origin","overlay_origin")
               if isinstance(owner.get(key),dict)]
    for item in owners + origins:
        for k in FILE_KEYS:
            if item.get(k):
                item[k] = func(item[k])
        for part in [*(item.get("audio_parts") or ()),item.get("soundtrack")]:
            if isinstance(part,dict) and part.get("path"):
                part["path"]=func(part["path"])
    for style in [d["style"]] + [c["style"] for c in d["clips"] + origins if c.get("style")]:
        if style.get("image"):
            style["image"] = func(style["image"])
    mapped = {p: func(p) for p in dict.fromkeys(d.get("assets", ())) if p}
    d["assets"] = list(dict.fromkeys(mapped.values()))
    if "asset_info" in d:
        info = d["asset_info"]
        d["asset_info"] = {}
        for old, new in mapped.items():
            if old in info:
                d["asset_info"].setdefault(new, info[old])
    for row in d.get("asset_folders",()):
        row["assets"] = list(dict.fromkeys(
            mapped[p] if p in mapped else func(p) for p in row.get("assets", ()) if p))
    return d


def files_in(project):
    files = []

    def remember(path):
        files.append(path)
        return path

    map_files(project, remember)
    return files


def signature(file):
    try:
        stat = Path(file).stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def check_version(file, expected):
    if signature(file) != expected:
        raise OSError("工程已在其他位置修改，请使用“另存为”。")


def write_json(path, obj, *, before_replace=None):
    path = Path(path)
    data = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".writing-", delete=False, mode="w", encoding="utf-8"
        ) as f:
            name = f.name
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(name, path)
    finally:
        if name and Path(name).is_file():
            Path(name).unlink()


def _read(file):
    if file.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("工程描述文件过大。")
    obj = json.loads(file.read_text("utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError("不是有效的 DogSC 工程。")
    return obj


def import_mac(data, folder):
    """Read an upstream manifest using the same graph adapter as an opened package."""
    from formats import load_mac

    return load_mac(Path(folder) / "project.json", data)


def dimensions(w, h, ratio=None, long_side=None):
    r = ratio or w / h
    length = long_side or max(w, h)
    size = (length, length / r) if r >= 1 else (length * r, length)
    return tuple(max(2, round(x / 2) * 2) for x in size)


def load(path):
    path = Path(path).resolve()
    if path.is_dir():
        path = path / "project.json"
    if path.suffix.lower() != ".json":
        return from_video(path), None, []
    data = _read(path)
    root = path.parent
    if "dogscWindows" not in data:
        from formats import load_mac

        doc, notice = load_mac(path, data)
        return doc, None, notice
    if data["dogscWindows"] != 1:
        raise ValueError("请使用新版 DogSC Windows 打开此工程。")
    from .recordings import resolve
    doc = map_files(data["edit"], lambda v: resolve(root, v))
    # Old Windows builds persisted the editor's lane switches. Both belong
    # to the open editing session (EditorTimelineInteractionState / EditorView).
    doc.update(locks=[],hidden=[])
    if not doc["clips"] and not (
        data.get("awaitingFirstImport") is True and doc.get("awaiting_first_import") is True
        and data.get("media") is None and not doc["effects"] and not doc.get("assets")
    ):
        raise ValueError("工程缺少主画面。")
    if doc["clips"]:
        doc.pop("awaiting_first_import", None)
    if not (
        1 <= number(doc["fps"]) <= 480
        and 0 < number(doc["width"]) <= 32768
        and 0 < number(doc["height"]) <= 32768
    ):
        raise ValueError("工程规格无效。")
    layout(doc)
    notice = []
    for c in doc["clips"]:
        if c["path"] and not Path(c["path"]).is_file():
            raise FileNotFoundError("找不到源视频 " + c["path"])
    for e in doc["effects"]:
        if e.get("path") and not Path(e["path"]).is_file():
            notice.append("素材缺失 " + e["path"])
    return doc, path, notice


def _package(doc, *, folder, staged, cancel, linked):
    # The Windows edit graph is authoritative, expressed in project-local paths.
    from formats import build_mac

    return build_mac(doc, folder=folder, staged=staged, cancel=cancel, **({"linked":linked} if linked else {})) | dict(
        dogscWindows=1, upstream="0.4.5", title=doc["title"], edit=doc | dict(locks=[],hidden=[])
    )


def save(doc, folder, *, create=False, cancel=lambda: False, progress=lambda x: None, expected=...,
         conversations=None):
    """Stage new packages next to their destination. Never overwrite an
    unrelated package or a user asset, including case-only name collisions."""
    from .recordings import LINK, referenced_files, register, resolve
    folder = Path(folder).resolve()
    old = {}
    if create and folder.exists():
        raise FileExistsError(f"已存在同名文件或文件夹，请更换名称。{folder}")
    if not create:
        file = folder / "project.json"
        if expected is ...:
            expected = signature(file)
        check_version(file, expected)
        if file.exists():
            old = _read(file)
            if old.get("dogscWindows") != 1 or old["edit"].get("id") != doc.get("id"):
                raise ValueError("为保留原始工程，请使用“另存为”。")
    mapping = {}

    def collect(v):
        src = Path(v).resolve(strict=True)
        if not src.is_file():
            raise ValueError("素材不是文件。")
        mapping[src] = None
        return v

    map_files(doc, collect)
    links = referenced_files(doc)
    previous = {}
    if old:
        for name in files_in(old["edit"]):
            if LINK.fullmatch(name):
                try:
                    previous[Path(resolve(folder,name))]=name
                except (OSError, ValueError):
                    continue
    external = [src for src in mapping if not src.is_relative_to(folder) and src not in links]
    total = sum(src.stat().st_size for src in external)
    done = 0
    target = Path(tempfile.mkdtemp(prefix=".dogsc-", dir=folder.parent)) if create else folder
    staged = []
    pending_links = []
    linked = {}
    try:
        if create:
            for name in ("media", "events", "recovery"):
                (target / name).mkdir(exist_ok=True)
        for src in mapping:
            if cancel():
                raise InterruptedError("已取消保存。")
            if src.is_relative_to(folder):
                mapping[src] = src.relative_to(folder).as_posix()
                continue
            if src in links:
                mapping[src] = previous.get(src) or register(src, folder, pending_links)
                linked[mapping[src]] = src
                continue
            sub = "events" if src.suffix.lower() == ".jsonl" else "media"
            dest = target / sub / src.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.parent.resolve().is_relative_to(target):
                raise ValueError("素材目录重定向到了工程之外。")
            if dest.exists():
                dest = dest.with_name(f"{src.stem}-{uid()[:10]}{src.suffix}")
            with src.open("rb") as source, dest.open("xb") as output:
                staged.append(dest)
                while True:
                    chunk = source.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    if cancel():
                        raise InterruptedError("已取消保存。")
                    output.write(chunk)
                    done += len(chunk)
                    progress(done / max(1, total))
                output.flush()
                os.fsync(output.fileno())
            if dest.stat().st_size != src.stat().st_size:
                raise IOError("素材复制不完整。")
            mapping[src] = dest.relative_to(target).as_posix()
        portable = map_files(doc, lambda v: mapping[Path(v).resolve()])
        if cancel():
            raise InterruptedError("已取消保存。")

        def verify():
            if cancel():
                raise InterruptedError("已取消保存。")
            if not create:
                check_version(file, expected)

        package = _package(portable, folder=target, staged=staged, cancel=cancel, linked=linked)
        if create and conversations:
            conversations(target,folder,cancel)
        write_json(target / "project.json", package, before_replace=verify)
        if create:
            if folder.exists():
                raise FileExistsError(str(folder))
            target.rename(folder)
    except BaseException:
        for link in pending_links:
            link.unlink(missing_ok=True)
        if create:
            shutil.rmtree(target, ignore_errors=True)
        else:
            for p in staged:
                p.unlink(missing_ok=True)
        raise
    progress(1.0)
    return map_files(portable, lambda p: resolve(folder,p))


def capture_project(result, markers, auto=True, *, loudness=True, settings=None):
    screen = Path(result.screen).resolve()
    root = screen.parent.parent if screen.parent.name == "media" else screen.parent
    info = probe(screen)
    extras = {
        key: str(getattr(result, key))
        for key in ("camera", "microphone", "system_audio", "pointer")
        if getattr(result, key, None)
    }
    from formats.sources import CAPTURE_SOURCES
    kind=getattr(result,"source_kind","")
    if kind in CAPTURE_SOURCES:
        extras["source_kind"]=kind
    camera_only=kind=="camera"
    if camera_only:
        # RecordingRun uses this one source for both the timeline clock and
        # the editable camera layer. The screen plane is not composited.
        extras.update(camera=str(screen),camera_only=True)
    clip = new_clip(screen, info["duration"], has_audio=info["has_audio"], capture_fps=result.fps, **extras)
    doc = new_project(
        root.stem,
        [clip],
        info["width"],
        info["height"],
        result.fps,
        capture_fps=result.fps,
        assets=[str(screen)],
        markers=[
            dict(id=uid(), type="marker", start=t, duration=0.0,
                 number=i+1, implicit_name=True, text=f"标记 {i + 1}")
            for i, t in enumerate(markers)
        ],
    )
    from .timeline_markers import bind_recordings
    bind_recordings(doc)
    doc["style"]["match_loudness"]=bool(loudness)
    if result.camera or camera_only:
        from formats.styles import camera_style
        doc["style"].update(camera_style({},doc["width"],doc["height"]))
    if settings is not None:
        from .scene_store import apply_default
        apply_default(doc, settings)
    if kind in ("display", "window", "region") and clip.get("pointer"):
        # RecorderProject.prepareRecordingCursor is applied after the chosen
        # scene. Preserve the remembered theme when a hidden cursor is restored.
        style = doc["style"]
        hidden = ("none", "hidden", "system.hidden")
        visible = getattr(result, "cursor_visible", None)
        if visible is None:
            visible = style.get("cursor") not in hidden
        theme = settings.value("editor/cursor_theme", "") if settings is not None else ""
        if not isinstance(theme, str) or not theme or theme in hidden:
            theme = style.get("cursor", "system")
            if theme in hidden:
                theme = style.get("cursor_hidden_style", "system")
        if theme in hidden or not isinstance(theme, str) or not theme:
            theme = "system"
        style.update(cursor=theme if visible else "none", cursor_size=1.3,
                     cursor_hidden_style="system" if visible else theme)
    if camera_only:
        # AppModel.swift:597–603 resets the canvas and centres the only
        # source, even when a default scene includes an explicit crop.
        doc.update(width=info["width"],height=info["height"],ratio="适应")
        clip["crop"]=[0.,0.,1.,1.]
        doc["style"].update(camera_fullscreen=True,camera_visible=True,camera_scale=1.,
                            camera_focus_x=.5,camera_focus_y=.5)
    if result.camera or camera_only:
        # The current take wins over camera settings saved with a scene.
        # Its aperture belongs to the input, never to an earlier recording.
        if getattr(result,"camera_crop",None):
            doc["style"]["camera_crop"]=list(result.camera_crop)
        else:
            doc["style"].pop("camera_crop",None)
        doc["style"].update(
            camera_mirror=getattr(result, "camera_mirror", True),
            camera_beauty=getattr(result, "camera_beauty", 0.0),
            camera_whitening=getattr(result, "camera_whitening", 0.0),
        )
    if auto:
        # The Windows sampler drops events over the recording bar, including
        # the stop control. Keep the final in-content click.
        doc["effects"] = automatic_zoom(doc,capture=True,stop_filtered=True)
    if clip.get("pointer"):
        from engine.keyboard import key_effects
        doc["effects"].extend(key_effects(doc))
        doc["keys_managed"]=True
        layout(doc)
    save(doc, root)
    return root / "project.json"
