"""Read-only inspection of the current edit, independent of the live playhead."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import tempfile

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QImage, QPainter, QColor

from ui_fonts import ui_font

from engine import Renderer, export_video
from engine.audio import AudioMix
from engine.media import MediaPool
from engine.output import destination
from .document import clip_at, finish, uid
from .zoom import read_events
from .jobs import fingerprint
from .storage import signature, dimensions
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


@dataclass(frozen=True)
class ProgramAudio:
    """The last delivered mix, scoped to one conversation. No duplicate cache file."""
    thread: str | None
    key: str
    path: Path
    version: tuple
    files: tuple
    revision: str

    def valid(self):
        from .agent_export import _version
        return (self.version is not None and self.version == _version(self.path)
                and all(signature(path) == version for path, version in self.files))


def _mix_key(project, cancel):
    # Compare actual sample placement including sync, ducking and interaction sounds.
    # Visual-only edits should never force another audio encode.
    mix = AudioMix(project, 0., project["duration"], cancel)
    samples, cues = {}, []
    for cue in mix.cues:
        key = id(cue.samples)
        if key not in samples:
            samples[key] = hashlib.sha256(cue.samples.tobytes()).hexdigest()
        cues.append((cue.start, cue.level, samples[key]))
    sources = {span.path for span in mix.spans}
    sources.update(c["pointer"] for c in project["clips"] if c.get("pointer") and cues)
    files = tuple((path, signature(path)) for path in sorted(sources))
    key = fingerprint([project["id"], project["duration"], mix.count, mix.match,
                       [vars(span) for span in mix.spans], cues, files])
    return key, files


def _audio_path(editor, params, thread):
    temporary = Path(tempfile.gettempdir()).resolve()
    if "path" not in params:
        return temporary / ("dogsc-audio-" + uid() + ".m4a")
    path = Path(params["path"])
    if (not path.is_absolute() or path.suffix.lower() != ".m4a" or path.drive.startswith("\\")
            or ":" in str(path)[len(path.drive):] or path.is_symlink()):
        raise ValueError("无效的 M4A 文件路径。")
    path = path.resolve()
    if not path.is_relative_to(temporary):
        chat = getattr(editor.library, "chat", None)
        if not thread or not chat or not path.is_relative_to(chat.files.workspace(thread).resolve()):
            raise ValueError("audio_export path must stay inside the conversation workspace or temporary directory.")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def export_audio(editor, project, params, thread, revision, run):
    from .agent_export import _version
    path = _audio_path(editor, params, thread)
    last = getattr(editor, "_agent_audio", None)
    key, files = run(lambda _, cancel: _mix_key(project, cancel))
    cached = last if last and last.thread == thread and key == last.key and last.valid() else None
    if cached and ("path" not in params or cached.path == path):
        path, reused = cached.path, True
    else:
        # Keep publication on the UI side of run(), after the revision and active
        # conversation have been rechecked. Never hard-link two writable results.
        with destination(path, None) as stage:
            def prepare(progress, cancel):
                if cached:
                    try:
                        with cached.path.open("rb") as source, stage.open("wb") as target:
                            while block := source.read(1024 * 1024):
                                if cancel():
                                    raise InterruptedError()
                                target.write(block)
                        if cached.valid() and stage.stat().st_size == cached.version[2]:
                            return True
                    except OSError:
                        if cancel():
                            raise InterruptedError()
                with tempfile.TemporaryDirectory(dir=stage.parent) as folder:
                    output = Path(folder) / "program.m4a"
                    export_video(project, output, width=320, height=180, fps=30, codec="aac",
                                 quality="high", progress=progress, cancel=cancel)
                    output.replace(stage)
                return False
            reused = run(prepare)
            if any(signature(source) != version for source, version in files):
                raise ValueError("The program audio changed during export. Retry on the current mix.")
    version = _version(path)
    if not version:
        raise ValueError("The exported file was removed or changed after delivery.")
    editor._agent_audio = ProgramAudio(thread, key, path, version, files, revision)
    return dict(path=str(path), duration=project["duration"], reused=reused)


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
