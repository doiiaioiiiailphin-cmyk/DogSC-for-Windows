"""Bridge path-based bins to DogSC's UUID-based MediaFolderIndex."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from studio.media import kind

from .common import PRIMARY, relative, uuid_for

_KINDS = ("image", "video", "audio", "animation")


def _import_date(value, fallback, *, wire=False):
    if isinstance(value, str):
        try:
            stamp=datetime.fromisoformat(value)
            if stamp.tzinfo:
                if wire:
                    # ProjectStore uses Foundation's .iso8601 codec, UTC with
                    # whole seconds. Keep the source string in the edit manifest.
                    return stamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")
                return value
        except (ValueError,OverflowError):
            pass
    return fallback


def read_catalog(pkg, timeline, recordings):
    paths = {item["id"]: item["path"] for item in recordings}
    info = {}
    for item in timeline.get("mediaAssets") or ():
        path = pkg.asset(item.get("path"))
        if not path:
            continue
        ident = uuid_for(item.get("id") or "asset:" + relative(item["path"]))
        paths.setdefault(ident, path)
        record = dict(id=ident, name=str(item.get("name") or Path(path).name))
        if date := _import_date(item.get("importedAt"), None):
            record["importedAt"] = date
        if item.get("kind") in _KINDS:
            record["kind"] = item["kind"]
        info.setdefault(path, record)
    assets = list(dict.fromkeys([*paths.values(), *info]))

    index = timeline.get("mediaFolders") or {}
    groups = {}
    for row in index.get("folders") or ():
        if not row.get("id") or not str(row.get("name") or "").strip():
            continue
        ident = uuid_for(row["id"])
        folder = dict(id=ident, name=str(row["name"]), assets=[])
        if row.get("generatedKind") in _KINDS:
            folder["generatedKind"] = row["generatedKind"]
        groups.setdefault(ident, folder)

    # Foundation encodes a [UUID: UUID] dictionary as alternating keys and
    # values. Dictionary order is unrelated to the ordering of the source bin.
    raw = index.get("membership") or []
    pairs = raw.items() if isinstance(raw, dict) else zip(raw[::2], raw[1::2])
    positions = {}
    for key, location in pairs:
        path = paths.get(uuid_for(key))
        target = uuid_for(location)
        if path and target in groups:
            positions.setdefault(path, target)
    for path in assets:
        if path in positions:
            groups[positions[path]]["assets"].append(path)
    return dict(assets=assets, asset_folders=list(groups.values()), asset_info=info)


def write_catalog(doc, sources, date):
    # Recording IDs are allocated by RecordingPool after all occurrences and
    # unused sources have been registered. One recording occupies one bin tile.
    ids = {}
    if sources.crops:
        ids[sources.graph["media"]["screen"]["relativePath"]] = PRIMARY
    for item in sources.additional:
        ids.setdefault(item["media"]["screen"]["relativePath"], item["id"])
    known = set(sources.crops)
    metadata = doc.get("asset_info") or {}
    assets = []
    for raw in doc.get("assets") or ():
        path = relative(raw)
        if not path or path in ids:
            continue
        item = metadata.get(raw) or {}
        role = item.get("kind")
        if role not in _KINDS:
            role = "animation" if Path(path).suffix.lower() in (".riv", ".dmotion", ".dmhtml", ".htm", ".html") else kind(path)
        if role not in _KINDS:
            continue
        ident = uuid_for(item.get("id") or "asset:" + path)
        if ident in known:
            ident = uuid_for("asset:" + path)
            while ident in known:
                ident = uuid_for("asset:" + ident)
        known.add(ident)
        ids[path] = ident
        assets.append(dict(id=ident, path=path, kind=role, name=str(item.get("name") or Path(path).name),
                           importedAt=_import_date(item.get("importedAt"), date,wire=True)))

    folders = {}
    membership = {}
    for index, row in enumerate(doc.get("asset_folders") or ()):
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        ident = uuid_for(row.get("id") or f"folder:{index}:{name}")
        folder = dict(id=ident, name=name)
        if row.get("generatedKind") in _KINDS:
            folder["generatedKind"] = row["generatedKind"]
        folders.setdefault(ident, folder)
        for raw in row.get("assets") or ():
            key = ids.get(relative(raw))
            if key:
                membership.setdefault(key, ident)
    return dict(mediaAssets=assets, mediaFolders=dict(
        folders=list(folders.values()), membership=[value for pair in membership.items() for value in pair]))

