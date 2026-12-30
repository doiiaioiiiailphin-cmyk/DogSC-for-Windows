"""Empty-lane gestures from EditorTimelineOverlayTracks, ZoomTransport and MotionEditing."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor

from .document import collection, finish, uid
from .theme import glyph, ink, tr
from .timeline_metrics import CORNER
from .timeline_movement import end as authored_end

CREATABLE = ("screen_effects", "blur", "subtitle", "zoom", "camera", "tilt")
MOVEMENT = ("zoom", "camera", "tilt")


def _subtitle(data, begin, end):
    from .inspector import CAPTION_STYLE
    cues = [e for e in data["effects"] if e["type"] == "subtitle"]
    if end - begin < .3:
        end = begin + 2.
    previous = next((q for q in reversed(cues) if q["start"] <= begin < finish(q)), None)
    if previous:
        begin = finish(previous)
    end = min(end, data["duration"], next((q["start"] for q in cues if q["start"] > begin), end))
    if end - begin <= .1:
        return
    values = CAPTION_STYLE | data.get("caption_style", {})
    return values | dict(id=uid(), type="subtitle", start=begin, duration=end - begin,
                         text=tr("新字幕"), second="", x=.5)


def _appearance(kind, duration, start, end, drawn):
    length = max(end - start, .08) if drawn else 3.
    start = min(start, max(duration - length, 0.))
    result = dict(id=uid(), type=kind, start=start, duration=min(length, duration - start))
    if kind == "blur":
        result.update(x=.5, y=.5, w=.30, h=.22, radius=22., roundness=.08, shape="rounded",
                      mode="blur", space="source", transition_style="none", fade_in=.3, fade_out=.3)
    return result


def display_name(item):
    from .inspector import TEXTURES
    from formats.optics import enabled
    parts = []
    if (key := item.get("texture")) and key != "none":
        parts.append(tr(TEXTURES.get(key, key)))
    if enabled(item, "focus"):
        parts.append(tr("景深虚化"))
    if enabled(item, "vignette"):
        parts.append(tr("暗角"))
    return " · ".join(parts) if parts else tr("画面效果")


@dataclass
class RangeDrag:
    kind: str
    origin: float
    start: float
    end: float
    clears: bool

    @classmethod
    def begin(cls, timeline, key, ev):
        start = timeline.at(ev.position().x())
        if key != "subtitle":
            start = timeline.snap(start, ev)
        clears = bool(timeline.doc.selection)
        if clears:
            timeline.doc.choose()
            timeline.selected.emit()
        return cls(key, ev.position().x(), start, start, clears)

    def move(self, timeline, ev):
        value = timeline.at(ev.position().x())
        self.end = value if self.kind == "subtitle" else timeline.snap(value, ev)

    def commit(self, timeline, ev):
        key = self.kind
        doc = timeline.doc
        if key in doc.data["locks"] or doc.duration <= 0:
            return
        self.move(timeline, ev)
        drawn = abs(ev.position().x() - self.origin) >= 4
        if key != "subtitle" and not drawn and self.clears:
            return
        start, end = sorted((self.start, self.end))
        monitor = getattr(timeline.window(), "monitor", None)
        if monitor:
            monitor.pause()
        if key in MOVEMENT:
            if not drawn:
                start, end = self.start, self.start + 3.
            if key == "camera":
                from .camera_layout import manual
                if manual(doc, start, end):
                    timeline.selected.emit()
            else:
                timeline.createMovement.emit("hold" if key == "zoom" else "tilt", start, end)
            return
        if key == "subtitle":
            item = _subtitle(doc.data, start, end)
            reason = "添加字幕"
        else:
            item = _appearance(key, doc.duration, start, end, drawn)
            reason = "添加画面效果" if key == "screen_effects" else "添加柔化"
        if not item:
            return
        with doc.edit(tr(reason)):
            doc.data.setdefault(collection(key), []).append(item)
            doc.choose(item)
        timeline.selected.emit()


def paint(timeline, p, row, rect, inset):
    if row.key not in CREATABLE or row.packed or row.lock(timeline.doc) in timeline.doc.data["locks"]:
        return
    d = timeline.creation
    if d and d.kind == row.key and abs(d.end - d.start) > .01:
        x = min(timeline.x(d.start), timeline.x(d.end))
        bar = QRectF(x, rect.top() + inset, max(3., abs(d.end - d.start) * timeline.pps), rect.height() - inset * 2)
        p.setBrush(QColor(ink.action))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(bar, CORNER, CORNER)
    if (timeline.drag or timeline.drag_line is not None or timeline.mode != "select"
            or timeline.hover_x is None or timeline.hover_track != row.key):
        return
    t = timeline.at(timeline.hover_x)
    if any(q["start"] - .05 <= t <= authored_end(q) + .05 for q in row.entries):
        return
    size = 16 if row.key in MOVEMENT else 18
    center = QPointF(timeline.hover_x, rect.center().y())
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(ink.body))
    p.drawEllipse(center, size / 2, size / 2)
    glyph(p, "plus", QRectF(center.x() - size * .3, center.y() - size * .3, size * .6, size * .6), "#FFFFFF")

