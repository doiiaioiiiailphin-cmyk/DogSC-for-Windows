"""Import recording sources without splicing another project's timeline.

A referenced recording is a local, user-selected resource. Project JSON only
carries opaque bookmarks, never arbitrary drive paths to open on another PC.
"""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import secrets
import tempfile

from .document import uid, number, new_clip, clamp, finish, MIN_CLIP
from . import media, storage

TRACK_KEYS = ("path", "pointer", "system_audio", "microphone", "camera")
LINK = re.compile(r"linked/([a-f0-9]{32})(\.[a-z0-9]{1,12})$")
bookmarks = None


def configure(root):
    global bookmarks
    bookmarks = Path(root).resolve() / "references"


def referenced_files(project):
    return {Path(item[k]).resolve() for item in project.get("recordings", ()) if item.get("reference")
            for k in TRACK_KEYS if item.get(k)}


def register(src, folder, staged):
    if bookmarks is None:
        raise OSError("未打开素材库。")
    bookmarks.mkdir(parents=True, exist_ok=True)
    if bookmarks.resolve().parent != bookmarks.parent:
        raise ValueError("素材库路径无效。")
    suffix = src.suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
        raise ValueError("不支持的录制文件类型。")
    token = secrets.token_hex(16)
    link = bookmarks / (token + ".json")
    storage.write_json(link, dict(source=str(src), project=str(folder)))
    staged.append(link)
    return "linked/" + token + suffix


def resolve(root, name):
    match = LINK.fullmatch(str(name))
    if not match:
        return storage.safe_child(root, name)
    if bookmarks is not None:
        record = bookmarks / (match[1] + ".json")
        if record.is_file() and record.resolve().parent == bookmarks:
            src = Path(storage._read(record)["source"])
            if src.is_absolute() and src.suffix.lower() == match[2] and src.resolve() == src:
                return str(src)
    raise FileNotFoundError("找不到引用的录制，请重新导入。")


def recording_duration(seconds):
    """RecordingSourcePresentation uses total minutes, even beyond an hour."""
    length = max(0, int(seconds or 0))
    return f"{length//60}:{length%60:02d}"


def raw_sources(doc):
    """Keep crops, synchronization and source markers, discard authored edits."""
    from .timeline_markers import key as marker_id, raw_marker
    result = deepcopy(doc.get("recordings", []))
    entries = {row["path"]: row for row in result}
    originals = set(entries)
    for clip in doc.get("clips", []):
        path = clip.get("path")
        if not path or clip.get("inserted_id") or media.kind(path) != "video":
            continue
        if path not in entries:
            item = {key: deepcopy(clip[key]) for key in (*TRACK_KEYS,"offsets","sync","crop","source_duration","camera_only","capture_fps","source_kind")
                    if clip.get(key)}
            # Older local packages only kept the recording clock on the project.
            if "capture_fps" not in item and (doc.get("capture_fps") or doc.get("fps")):
                item["capture_fps"]=doc.get("capture_fps") or doc["fps"]
            if clip.get("source_crop") is not None or clip.get("crop_override"):
                item["crop"] = list(clip.get("source_crop") or [0., 0., 1., 1.])
            item.update(id=clip.get("source_id") or uid(), name=doc.get("title") if not entries else Path(path).stem, markers=[])
            entries[path] = item
            result.append(item)
        if not clip.get("speed"):
            continue
        row = entries[path]
        markers = row.setdefault("markers", [])
        for mark in doc.get("markers", []):
            if clip["start"] <= mark["start"] < finish(clip):
                local = clip.get("in", 0) + (mark["start"] - clip["start"]) * clip["speed"]
                if not any(abs(m["start"] - local)<1e-6 and m.get("text")==mark.get("text") for m in markers):
                    if path in originals and any(m["id"] == marker_id(mark) for m in markers):
                        continue
                    markers.append(raw_marker(mark, local))
    return result


@dataclass
class Preview:
    file: Path
    name: str
    items: list
    versions: dict


def cancelled(cancel):
    if cancel():
        raise InterruptedError("已取消导入。")


def _check(versions):
    if any(storage.signature(p) != st for p, st in versions.items()):
        raise OSError("项目或素材已发生变化，请重新导入。")


def _validate(item, versions):
    for key in TRACK_KEYS:
        if item.get(key):
            path = Path(item[key])
            if not path.is_file():
                raise FileNotFoundError(f"导入失败，找不到素材：{path.name}")
            versions.setdefault(path, storage.signature(path))
    if not item.get("path"):
        raise ValueError("这个项目没有可导入的录制。")
    info = media.probe(item["path"])
    if info["kind"] != "video":
        raise ValueError("这个项目没有可导入的录制。")
    item.update(source_duration=info["duration"],has_audio=info["has_audio"])


def _file(path):
    path = Path(path).resolve(strict=True)
    return (path / "project.json").resolve(strict=True) if path.is_dir() else path


def preview(paths, current, cancel=lambda:False):
    result = []
    for source in dict.fromkeys(map(_file, paths)):
        cancelled(cancel)
        if current and _file(current).samefile(source):
            raise ValueError("请选择当前项目之外的录屏项目。")
        versions = {source:storage.signature(source)}
        data = storage._read(source)
        if data.get("dogscWindows") == 1:
            # Asset bin entries are not required to be online for source import.
            edit = data["edit"]
            rows = raw_sources(edit)
            for item in rows:
                for key in TRACK_KEYS:
                    if item.get(key):
                        item[key] = resolve(source.parent, item[key])
            name = edit.get("title")
        else:
            from formats import load_mac
            # The source project may have deleted the entire first recording
            # from its timeline. It still exists in the bin. Skip unrelated edits.
            subset = dict(data, timeline={}, audio={})
            if not data.get("media") and not data.get("capture"):
                raise ValueError("这个项目没有可导入的录制。")
            project, _ = load_mac(source,subset)
            rows = raw_sources(project)
            name = project.get("title")
        if not rows:
            raise ValueError("这个项目没有可导入的录制。")
        _validate(rows[0],versions)
        result.append(Preview(source, name or source.parent.stem, rows,versions))
    return result


def _hash(path, cancel):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            cancelled(cancel)
            digest.update(block)
    return digest.digest()


def import_directory(editor):
    """Imported Mac projects keep the original package read-only until Save As."""
    if editor.origin:
        root, name = editor.origin.parent, "media"
    else:
        root, name = editor.host.data, "imports"
    folder = root / name
    if folder.resolve().parent != root.resolve():
        raise ValueError("素材目录重定向到了工程之外。")
    return folder


def prepare(project, previews, parent, copy=True, others=False, progress=lambda _:None, cancel=lambda:False):
    """Stage a complete import. The caller applies the returned data in one edit."""
    parent = Path(parent).resolve()
    versions = {}
    known = raw_sources(project)
    added, paths = [], {}
    @lru_cache(maxsize=256)
    def digest(path):
        return _hash(path, cancel)
    def same(a,b):
        if not a or not b:
            return not a and not b
        pa,pb=Path(a),Path(b)
        if pa==pb:
            return True
        try:
            return pa.stat().st_size==pb.stat().st_size and (pa.samefile(pb) or digest(pa)==digest(pb))
        except FileNotFoundError:
            return False
    def matches(a,b):
        return all(same(a.get(k),b.get(k)) for k in TRACK_KEYS)
    reveal = None
    for source in previews:
        cancelled(cancel)
        versions.update(source.versions)
        _check(versions)
        for raw in source.items if others else source.items[:1]:
            item = deepcopy(raw)
            _validate(item, versions)
            prior = next((entry for entry in known if matches(item,entry)), None)
            if prior is not None:
                reveal = reveal or prior["path"]
                continue
            item.update(id=uid(), reference=not copy, name=item.get("name") or source.name)
            if copy:
                for k in TRACK_KEYS:
                    if item.get(k):
                        paths[Path(item[k])] = None
            added.append(item)
            known.append(item)
    folder = None
    created = []
    try:
        if paths:
            parent.mkdir(parents=True,exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix="import-", dir=parent))
            if folder.resolve().parent != parent:
                raise ValueError("素材目录无效。")
            total = sum(p.stat().st_size for p in paths)
            done = 0
            for i, src in enumerate(paths):
                dest = folder / (str(i+1).zfill(3) + "-" + src.name)
                with src.open("rb") as f, dest.open("xb") as out:
                    created.append(dest)
                    while chunk:=f.read(4*1024*1024):
                        cancelled(cancel)
                        out.write(chunk)
                        done += len(chunk)
                        progress(done/max(1,total))
                    out.flush()
                    os.fsync(out.fileno())
                if dest.stat().st_size != src.stat().st_size:
                    raise OSError("素材复制不完整。")
                paths[src] = str(dest)
            for item in added:
                for k in TRACK_KEYS:
                    if item.get(k):
                        item[k]=paths[Path(item[k])]
        _check(versions)
        cancelled(cancel)
        return added, added[0]["path"] if added else reveal
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        if folder is not None:
            folder.rmdir()
        raise


def apply(doc, result):
    added, reveal = result
    if added or reveal and reveal not in doc.data.get("assets",()):
        with doc.edit("导入录制"):
            doc.data.setdefault("recordings",raw_sources(doc.data)).extend(added)
            doc.data["assets"] = list(dict.fromkeys([*doc.data.get("assets",()), *[x["path"] for x in added],reveal]))
    return reveal


def selected(project,path):
    from formats.common import PRIMARY
    record=next((item for item in project.get("recordings", ()) if item.get("path")==path),None)
    if record:
        return record
    # A newly captured project has no separate recordings catalogue until the
    # first import. Its own bin item still refers to the original synced tracks.
    clip=next((v for v in project["clips"] if v.get("path")==path and not v.get("inserted_id")),None)
    if clip:
        record=next((v for v in raw_sources(project) if v["path"]==path),None)
        if record:
            return record|dict(id=clip.get("source_id") or PRIMARY,has_audio=clip.get("has_audio",True))


def interval(duration, span=None):
    if span is None:
        return 0.,duration
    a=clamp(number(span[0]),0.,duration)
    b=clamp(number(span[1]),0.,duration)
    if b-a<MIN_CLIP:
        raise ValueError("请选择至少一帧长的范围。")
    return a,b


def insert(doc, record, t, span=None):
    from .timeline_drop import insertion_time
    # RecordingSourceEditing.insertingFullRecording extends a short excerpt
    # to 100 ms, moving the in point backwards at the end of a recording.
    # Ordinary imported video and overlay clips do not share this rule.
    full=record["source_duration"]
    a,b=interval(full,span)
    length=max(.1,b-a)
    a=min(a,max(0.,full-.1))
    b=min(full,a+length)
    t=insertion_time(doc,max(0.,doc.position if t is None else t))
    fields = {k:deepcopy(record[k]) for k in (*TRACK_KEYS[1:],"offsets","sync","crop","has_audio","source_duration","camera_only","capture_fps","source_kind") if k in record}
    clip=new_clip(record["path"],b-a,source_id=record["id"],**fields)
    clip["in"]=a
    markers=[]
    for mark in record.get("markers",()):
        start=mark["start"]
        if a<=start<b:
            markers.append(dict(mark,start=start-a,source_marker_id=mark["id"]))
    keys=[]
    if clip.get("pointer"):
        from engine.keyboard import key_effects
        keys=key_effects({"clips":[clip],"duration":b-a})
    doc.insert([clip],t,effects=keys,markers=markers)
