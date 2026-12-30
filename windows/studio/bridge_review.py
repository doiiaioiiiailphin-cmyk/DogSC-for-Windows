"""Read-only inspection of the current edit, independent of the live playhead."""

from __future__ import annotations

from contextlib import closing
import math
from pathlib import Path

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QImage, QPainter, QColor

from ui_fonts import ui_font

from engine import Renderer, export_video
from engine.media import MediaPool
from engine.output import destination
from .document import clip_at, finish, uid
from .zoom import read_events
from .jobs import fingerprint
from .storage import files_in, signature, dimensions
from .bridge_edit import value


def _png(folder, img, cancel):
    path = folder / (uid() + ".png")
    with destination(path, cancel) as tmp:
        if not img.save(str(tmp), "PNG"):
            raise OSError(str(path))
    return str(path)


def _events(project, params, cancel):
    lo = value(params.get("from", 0), 0.0, project["duration"])
    hi = value(params.get("to", project["duration"]), lo, project["duration"])
    kinds = set(params.get("kinds", ["click"]))
    rows = []
    for c in project["clips"]:
        if not c["speed"] or not c.get("pointer") or c["start"] > hi or finish(c) < lo:
            continue
        offset = (c.get("offsets") or {}).get("pointer", 0.0)
        for at, x, y, kind, _ in read_events(c["pointer"]):
            if cancel():
                raise InterruptedError()
            if kind in ("leftClick", "rightClick", "click"):
                key = "click"
            elif kind == "move":
                key = "move"
            else:
                continue
            if key not in kinds:
                continue
            t = c["start"] + (at - c["in"] - offset) / c["speed"]
            if c["start"] <= t < finish(c) and lo <= t <= hi:
                if len(rows) >= 60000:
                    return {"events": rows, "next": t}
                rows.append(dict(time=t, x=x, y=y, kind=key, sourceKind=kind, segmentID=c["id"]))
    return {"events": rows}


def _audio(project, params, folder, progress, cancel):
    if params.get("path"):
        path = Path(params["path"])
        if (
            not path.is_absolute()
            or path.suffix.lower() != ".m4a"
            or path.drive.startswith("\\")
            or ":" in str(path)[len(path.drive) :]
        ):
            raise ValueError("无效的 M4A 文件路径。")
        if path.resolve().drive.startswith("\\"):
            raise ValueError("无效的 M4A 文件路径。")
    else:
        key = fingerprint([project, [(p, signature(p)) for p in files_in(project)]])
        path = folder / (key + ".m4a")
        if path.is_file() and path.stat().st_size:
            return dict(path=str(path), duration=project["duration"], reused=True)
    export_video(
        project,
        path,
        width=320,
        height=180,
        fps=30,
        codec="aac",
        quality="high",
        progress=progress,
        cancel=cancel,
    )
    return dict(path=str(path), duration=project["duration"], reused=False)


def _source(project, pool, stamp, side):
    c = clip_at(project, stamp)
    t = c["in"] + min(max(stamp - c["start"], 0.0), max(0, c["duration"] - 1e-6)) * c["speed"]
    if c.get("path"):
        image = pool.frame(c["path"], t, limit=side)
        image = image.scaled(
            side, side, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
    else:
        w, h = dimensions(project["width"], project["height"], long_side=side)
        image = QImage(w, h, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.black)
    return image, dict(
        clipID=c["id"],
        sourceID=c.get("source_id", c["id"]),
        sourceTime=t,
        requestedTime=stamp,
        renderedTime=stamp,
    )


def review(project, name, params, cache, progress, cancel):
    if name == "pointer_events":
        return _events(project, params, cancel)
    folder = Path(cache) / "reviews" / fingerprint(project["id"])[:20]
    folder.mkdir(exist_ok=True, parents=True)
    if name == "audio_export":
        return _audio(project, params, folder, progress, cancel)
    if name == "canvas_snapshot":
        stamp = value(params.get("time", 0), 0, project["duration"])
        side = int(value(params.get("maxDimension", 1280), 64, 8192))
        view = params.get("view", "canvas")
        if view not in ("canvas", "source"):
            raise ValueError("未知的画面范围。")
        with closing(MediaPool()) as pool:
            image, info = _source(project, pool, stamp, side)
        if view == "canvas":
            w, h = dimensions(project["width"], project["height"], long_side=side)
            with closing(Renderer(project)) as render:
                bgr = render.render(min(stamp, max(0, project["duration"] - 1e-6)), w, h)
                image = QImage(bgr.data, w, h, bgr.strides[0], QImage.Format.Format_BGR888).copy()
        return info | dict(
            view=view, width=image.width(), height=image.height(), path=_png(folder, image, cancel)
        )
    times = params.get("times")
    if not isinstance(times, list) or not 2 <= len(times) <= 9:
        raise ValueError("请提供 2 至 9 个时间点。")
    cols = 2 if len(times) <= 4 else 3
    out = QImage(cols * 480, math.ceil(len(times) / cols) * 300, QImage.Format.Format_RGB32)
    out.fill(QColor("#14161C"))
    records = []
    with closing(MediaPool()) as pool, QPainter(out) as paint:
        paint.setPen(QColor("white"))
        face = ui_font(digits=True)
        face.setPointSize(11)
        paint.setFont(face)
        for i, t in enumerate(times):
            if cancel():
                raise InterruptedError()
            img, info = _source(project, pool, value(t, 0, project["duration"]), 480)
            x, y = i % cols * 480, i // cols * 300
            size = img.size().scaled(476, 266, Qt.AspectRatioMode.KeepAspectRatio)
            paint.drawImage(
                QRect(
                    x + (480 - size.width()) // 2, y + (270 - size.height()) // 2, size.width(), size.height()
                ),
                img,
            )
            paint.drawText(x + 10, y + 291, f"{i + 1}   {t:.3f} s")
            records.append(info)
            progress((i + 1) / len(times))
    return dict(path=_png(folder, out, cancel), frames=records)
