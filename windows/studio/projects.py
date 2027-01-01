"""Local project collections and the 0.4.4 first-import transaction."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from . import storage, media
from .document import new_clip, new_project, uid

RATIOS = ("适应", "16:9", "9:16", "1:1", "4:3")
SUFFIXES = (".dogscproject", ".silkyproject")
KEY = "DogSC.projectLibrary.v1"


def empty_document(title, ratio="适应", fps=60):
    from formats.styles import RATIOS as values
    if ratio not in RATIOS or fps not in (30, 60):
        raise ValueError("工程规格无效。")
    size = storage.dimensions(1920, 1080, values.get(ratio))
    return new_project(title, [], *size, fps, ratio=ratio, awaiting_first_import=True,
                       created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       export_settings=dict(fps=fps, side=0, quality="high", codec="h264"),
                       style=dict(padding=0., radius=0., shadow=0., border=0., inset_opacity=0.))


def first_batch(doc, paths, cancel=lambda: False):
    """Validate every source before publication. The first video is primary even after stills."""
    from formats.styles import RATIOS as values
    from .document import layout
    if not doc.get("awaiting_first_import") or doc["clips"] or not paths:
        raise ValueError("无法导入素材。")
    next_doc = deepcopy(doc)
    primary = None
    for path in paths:
        if cancel():
            raise InterruptedError()
        path = Path(path)
        if not path.is_file() or media.kind(path) not in ("video", "image"):
            raise ValueError(f"无法导入素材。{path.name}")
        info = media.probe(path)
        image = info["kind"] == "image"
        if (info["kind"] not in ("video", "image") or not info["width"] or not info["height"]
                or not image and (not math.isfinite(info["duration"]) or info["duration"] <= 0)):
            raise ValueError(f"无法导入素材。{path.name}")
        clip = new_clip(info["path"], 3. if image else info["duration"],
                        source_width=info["width"], source_height=info["height"], has_audio=info["has_audio"])
        if not image and primary is None:
            primary = clip
            clip["capture_fps"] = info["fps"]
        else:
            clip.update(inserted_id=uid(), inserted_name=path.name, uses_frame_style=False)
            if image:
                clip.update(speed=0., muted=True, inserted_image=True, native_in=0.,
                            native_rate=1., source_duration=60.)
            if info["path"] not in next_doc["assets"]:
                next_doc["assets"].append(info["path"])
        next_doc["clips"].append(clip)
    visual = primary or next_doc["clips"][0]
    w, h = visual["source_width"], visual["source_height"]
    if primary is None:
        next_doc["export_settings"]["side"] = 1920
        if next_doc["ratio"] == "适应":
            next_doc["ratio"] = "1:1" if w == h else "9:16" if w < h else "16:9"
    width, height = storage.dimensions(w, h, values.get(next_doc["ratio"]), 1920 if primary is None else None)
    next_doc.update(width=width, height=height)
    next_doc.pop("awaiting_first_import")
    layout(next_doc)
    return next_doc


def create(parent, title, ratio="适应", fps=60, paths=(), *, cancel=lambda: False, progress=lambda p: None):
    if not isinstance(title, str) or "\0" in title:
        raise ValueError("项目名称无效。")
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title.strip()).rstrip(" .")
    if not stem or stem.startswith(".") or PureWindowsPath(stem).is_reserved():
        raise ValueError("项目名称无效。")
    parent = Path(parent).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    doc = empty_document(stem, ratio, fps)
    if paths:
        doc = first_batch(doc, paths, cancel)
    index = 1
    while not cancel():
        doc["title"] = stem if index == 1 else f"{stem}-{index}"
        dest = parent / (doc["title"] + ".dogscproject")
        try:
            storage.save(doc, dest, create=True, cancel=cancel, progress=progress)
            return dest / "project.json"
        except FileExistsError:
            if not dest.exists():
                raise
            index += 1
    raise InterruptedError()


def import_batch(doc, source, expected, paths, progress, cancel):
    prepared = first_batch(doc, paths, cancel)
    return storage.save(prepared, Path(source).parent, expected=expected, progress=progress, cancel=cancel)


def manifest(path):
    path = Path(path).absolute()
    return path if path.name.lower() == "project.json" else path / "project.json"


def key(path):
    return str(manifest(path)).casefold()


def folder(name=""):
    return dict(id=str(uuid4()), name=name, tint=1, sticker="camera", badge="film",
                whiteEdge=True, photograph=None, fillsCover=False)


@dataclass(frozen=True)
class Record:
    source: Path
    title: str
    modified: float
    identity: str
    empty: bool

    @property
    def id(self):
        return key(self.source)


def identity(data):
    return str(data.get("edit", {}).get("id") or data.get("createdAt", ""))


def scan(parent, known, cancel=lambda: False):
    """Run on a worker. Keep disconnected drives in the index for reconnection."""
    try:
        found = [p for p in Path(parent).iterdir() if p.suffix.lower() in SUFFIXES and not p.name.startswith(".")]
    except OSError:
        found = []
    records = {}
    for p in [*known, *found]:
        if cancel():
            return []
        source = manifest(p)
        if key(source) in records:
            continue
        try:
            stamp = source.stat().st_mtime
        except OSError:
            continue
        try:
            data = storage._read(source)
            if not ("dogscWindows" in data or "timeline" in data):
                raise ValueError("Invalid project header")
            title = str(data.get("title") or source.parent.stem)
            records[key(source)] = Record(source, title, stamp, identity(data), bool(data.get("awaitingFirstImport")))
        except (OSError, ValueError, TypeError, AttributeError):
            # Like ProjectStore.projectSummary, leave a damaged package visible.
            # Trace.read supplies the actual failure for the row's help tag.
            if source.parent.suffix.lower() in SUFFIXES and source.is_file():
                records[key(source)] = Record(source, source.parent.stem, stamp, "", False)
    return list(records.values())


class Index:
    def __init__(self, host):
        self.host = host
        data = host._get_json(KEY, {})
        if not isinstance(data, dict):
            data = {}
        self.folders = [folder() | f for f in data.get("folders") or [] if isinstance(f,dict)
                        and isinstance(f.get("id"),str) and isinstance(f.get("name"),str)
                        and f.get("tint") in range(8)]
        links = data.get("links")
        self.links = {k:v for k,v in links.items() if isinstance(v,dict)
                      and isinstance(v.get("source"),str)} if isinstance(links,dict) else {}
        self.revision = 0
        self.listing_revision = 0

    def commit(self):
        self.host.settings.setValue(KEY, json.dumps(dict(folders=self.folders, links=self.links), ensure_ascii=False))
        self.host.settings.sync()
        self.revision += 1

    def entry(self, source):
        return self.links.setdefault(key(source), {"source": str(manifest(source))})

    def details(self, source):
        return self.links.get(key(source), {})

    def remember(self, source):
        import time
        if Path(source).name.lower() == "project.json":
            self.entry(source)["opened"] = time.time()
            self.listing_revision += 1
            self.commit()

    def forget(self, source):
        if self.links.pop(key(source), None) is not None:
            self.listing_revision += 1
            self.commit()

    def position(self, source, data, position=None):
        ident = identity(data)
        if position is not None and math.isfinite(position) and position>=0:
            self.entry(source).update(identity=ident, time=position)
            self.commit()
        entry = self.details(source)
        return entry.get("time", 0.) if entry.get("identity") == ident else 0.

    def known(self):
        recent = [p for p in self.host.recent() if p.name.lower() == "project.json" or p.suffix.lower() in SUFFIXES]
        return recent + [v["source"] for v in self.links.values()]

    def order(self, items):
        return sorted(items, key=lambda i: self.details(i.source).get("opened", i.modified), reverse=True)

    def favorite(self, source):
        entry = self.entry(source)
        entry["favorite"] = not entry.get("favorite")
        self.commit()

    def assign(self, sources, target):
        if target and not any(f["id"] == target for f in self.folders):
            return False
        for source in sources:
            self.entry(source)["folder"] = target
        self.commit()
        return True

    def save_folder(self, item):
        before = next((f for f in self.folders if f["id"] == item["id"]), None)
        if before:
            self.folders[self.folders.index(before)] = item
        else:
            self.folders.append(item)
        self.commit()
        self._prune(before)

    def remove(self, item):
        self.folders.remove(item)
        for entry in self.links.values():
            if entry.get("folder") == item["id"]:
                entry.pop("folder")
        self.commit()
        self._prune(item)

    def photo_path(self, id):
        if not isinstance(id, str) or not re.fullmatch("[0-9a-f]{32}", id):
            raise ValueError("无法读取图片")
        return self.host.data / "FolderArt" / (id + ".png")

    def _prune(self, old):
        name = (old or {}).get("photograph")
        if name and all(f.get("photograph") != name for f in self.folders):
            try:
                self.photo_path(name).unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
