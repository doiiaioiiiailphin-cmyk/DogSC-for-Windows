"""The pixel grid shared by the monitor, the export sheet and idle preparation.

Mirror VideoExporter.requestedDimensions and EditorRecordingCanvasGeometry.
The project keeps the editor's canvas, choosing a codec never mutates it.
"""
from __future__ import annotations

import math
from typing import NamedTuple


class _Recording(NamedTuple):
    index: int             # first occurrence, -1 for an unused primary
    width: int
    height: int
    crop_w: float
    crop_h: float
    device: bool
    used: bool


class RenderProject(dict):
    """Snapshot-only metadata, excluded from serialized projects and cache keys."""

    __slots__ = ("canvas_sources",)


def _pixels(item):
    w, h = item.get("source_width"), item.get("source_height")
    if not (w and h):
        w, h = item.get("width"), item.get("height")
    if all(type(x) in (float, int) and 1 <= x <= 131072 for x in (w, h)):
        return int(w), int(h)
    return None


def recording_geometry(project):
    """Take only inert, numeric sizing metadata before dropping the library.

    A segment crop reframes one clip. Only a recording crop changes the
    primary canvas. Inserts, overlays and unused imports do not enlarge it.
    """
    from formats.common import PRIMARY, crop
    from studio.media import known_dimensions

    records = project.get("recordings") or ()
    by_id = {s["id"]: s for s in records if s.get("id")}
    primary = by_id.get(PRIMARY)
    by_path = {}
    for s in records:
        if s.get("path"):
            by_path.setdefault(s["path"], s)
    if primary and primary.get("path"):
        by_path[primary["path"]] = primary
    rows = {}
    for i, clip in enumerate(project.get("clips") or ()):
        if clip.get("inserted_id") or not clip.get("path"):
            continue
        uid = clip.get("source_id") or clip.get("recording_id")
        record = by_id.get(uid) if uid else by_path.get(clip["path"])
        key = uid or (record or {}).get("id") or clip["path"]
        if key not in rows:
            rows[key] = (i, clip, record)
    if primary and PRIMARY not in rows:
        rows[PRIMARY] = (-1, {}, primary)
    if not rows:
        return ()
    first = PRIMARY if PRIMARY in rows else next(iter(rows))

    def read(item):
        index, clip, record = item
        source = record or clip
        region = (record.get("crop") if record else
                  clip.get("source_crop") or (None if clip.get("crop_override") else clip.get("crop")))
        _, _, cw, ch = crop(region)
        path = source.get("path") or clip.get("path")
        size = _pixels(source) or _pixels(clip) or known_dimensions(path) or (0, 0)
        return _Recording(index, *size, cw, ch, source.get("source_kind", clip.get("source_kind")) == "device",
                          index >= 0)
    return (read(rows.pop(first)), *(read(item) for item in rows.values()))


def _sources(project, probe):
    from studio.media import known_dimensions
    rows = getattr(project, "canvas_sources", None)
    if rows is None:
        rows = recording_geometry(project)
    for row in rows:
        if not row.width and row.index >= 0:
            path = project["clips"][row.index]["path"]
            size = known_dimensions(path)
            if not size and probe:
                from studio.media import probe as metadata
                try:
                    size = _pixels(metadata(path))
                except (OSError, ValueError, RuntimeError):
                    pass
            if size:
                row = row._replace(width=size[0], height=size[1])
        yield row


def _requested(project, side, rows):
    from formats.project import SIDES
    from formats.styles import RATIOS, dimensions

    w, h = project["width"], project["height"]
    ratio = project.get("ratio", "适应")
    if ratio not in RATIOS and ratio != "自定义":
        ratio = "适应"
    canvas = dict(aspectRatio=ratio, customAspectRatio=project.get("custom_ratio") or (w, h))
    resolution = "720p" if side == 1280 else SIDES.get(side)
    if rows and rows[0].width:
        main = rows[0]
        w, h = main.width, main.height
        canvas["crop"] = (0, 0, main.crop_w, main.crop_h)
        if not side:
            # The largest referenced recording supplies pixel density. The
            # primary recording still supplies the aspect ratio and origin.
            edge = max(w * main.crop_w, h * main.crop_h, 1.)
            used = [s for s in rows if s.used and s.width]
            largest = max((max(s.width*s.crop_w, s.height*s.crop_h) for s in used), default=edge)
            scale = max(1., largest / edge)
            devices = [s for s in used if s.device]
            if devices:
                cw, ch = dimensions(canvas, {}, int(w*scale), int(h*scale), uncapped=True)
                density = max(max(s.width*s.crop_w/cw, s.height*s.crop_h/ch) for s in devices)
                scale *= max(1., density)
            w, h = max(2, math.floor(w*scale+.5)), max(2, math.floor(h*scale+.5))
    return dimensions(canvas, dict(resolution=resolution), w, h, uncapped=True)


def output_size(project, side, codec=None, *, probe=True):
    """Resolve the full grid when no delivery codec has been chosen yet."""
    rows = tuple(_sources(project, probe))
    w, h = _requested(project, side, rows)
    return _bounded(w, h, 4096 if codec == "h264" else 8192)


def _bounded(w, h, limit):
    if max(w, h) <= limit:
        return w, h
    factor = limit / max(w, h)
    return tuple(max(2, math.floor(edge*factor/2+.5)*2) for edge in (w, h))


def preview_size(project):
    """TimelinePreviewCache.snapshot: source or 1080p, independent of delivery."""
    rows = tuple(_sources(project, False))
    source = _requested(project, 0, rows)
    hd = _requested(project, 1920, rows)
    return _bounded(*source, 8192) if source[0] <= hd[0] or source[1] <= hd[1] else hd

