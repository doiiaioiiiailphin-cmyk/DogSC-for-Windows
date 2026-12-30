"""DogSC's bundled local sound cues and per-project source selections."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QMimeData, QObject, QRectF, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDrag, QPainter, QPainterPath, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from . import media
from .asset_bin import AssetStore, add_asset
from .asset_chrome import CardStates
from .button_surfaces import install
from .document import clamp, timecode
from .theme import col, glyph, icon, ink, label, row, tool, tr
from .title_library import transport_time


@dataclass(frozen=True, slots=True)
class Cue:
    filename: str
    title: str
    kind: str

    def path(self, resources):
        return Path(resources) / "Support" / "Soundtrack" / self.filename


CUES = (
    Cue("Drift.m4a", "低空飞行", "music"),
    Cue("NightRadio.m4a", "夜间电台", "music"),
    Cue("Glass.m4a", "玻璃和弦", "effect"),
    Cue("Sweep.m4a", "轻扫", "effect"),
)


def score_for(path, resources):
    if resources and Path(path).suffix.lower() == ".m4a":
        for cue in CUES:
            if Path(path) == cue.path(resources):
                return cue
    return None


def audio_lane(doc,start,length,preferred=None,*,respect_locks=False):
    """EditorTimelineMediaDrop.AudioDropPlacement.lane(for:preferred:clips:locks:)."""
    clips=[e for e in doc.data["effects"] if e["type"]=="audio"]
    lanes={e.get("lane",0) for e in clips}
    used={e.get("lane",0) for e in clips if
          start<e["start"]+e["duration"] and e["start"]<start+length}
    locks=doc.data["locks"] if respect_locks else ()
    def free(n):
        return n not in used and f"audio:{n}" not in locks
    if preferred is not None and free(preferred):
        return preferred
    available=next((n for n in sorted(lanes) if free(n)),None)
    if available is not None:
        return available
    lane=max(lanes,default=-1)+1
    while not free(lane):
        lane+=1
    return lane


def _asset_kind(path):
    """AudioClipKind.forAsset uses the original voiceover package convention."""
    from uuid import UUID
    filename=Path(path)
    if (filename.parent.name=="assets" and filename.suffix==".m4a"
            and filename.stem.startswith("voiceover-")):
        try:
            UUID(filename.stem[len("voiceover-"):])
        except ValueError:
            pass
        else:
            return "voiceover"
    return "music"


def add_score(editor, cue, info, time, span=None, *, dropped=False, preferred=None):
    """Apply AudioDropPlacement and EditorAudioClipDefaults in one undo step."""
    doc = editor.doc
    path = info["path"]
    seconds = info["duration"]
    a, b = span if span is not None else (0., seconds)
    if not all(map(math.isfinite, (a, b, seconds, time))) or max(0, a) >= min(seconds, b):
        raise ValueError(tr("音频选段超出了文件时长，请重新选取。"))
    a, b = max(0., a), min(seconds, b)
    start = clamp(time, 0., max(0., doc.duration - min(.25, b - a)))
    length = min(b - a, doc.duration - start)
    kind = cue.kind if cue else _asset_kind(path)
    title = tr(cue.title) if cue else Path(path).stem
    music = kind == "music"
    # A click uses the kind's default. A drag honors an available hovered row,
    # then the lowest free row, creating an unlocked one only when necessary.
    lane = audio_lane(doc,start,length,preferred if dropped else (0 if music else 1),respect_locks=dropped)
    fade_in = min(.8,length/4) if music else (.015 if kind=="voiceover" else 0.)
    fade_out = min(1.5,length/3) if music else (.04 if kind=="voiceover" else 0.)
    doc.begin(tr({"music":"添加音乐","voiceover":"添加旁白","effect":"添加音效"}[kind]))
    try:
        item = doc.add_effect("audio", start, length, _reveal=True, path=path, name=title,
                              source_duration=seconds, audio_kind=kind, lane=lane,
                              volume=.4 if music else .9, muted=False, speed=1., duck=music,
                              fade_in=fade_in,fade_out=fade_out,**{"in": a})
        add_asset(doc.data,path,"audio",title if cue else None)
        doc.commit()
    except Exception:
        doc.commit(cancel=True)
        raise
    from .clip_placement import reveal_tracks
    reveal_tracks(editor.timeline, [item])
    editor.monitor.seek(item["start"])
    editor.changed_selection()
    editor.timeline.ensure_visible()
    return item


def peaks(values, columns):
    """Equivalent of WaveformBars.peaks, including uneven column widths."""
    if columns < 1 or not len(values):
        return np.empty(0)
    if columns >= len(values):
        return np.asarray(values)
    indices = np.arange(columns) * len(values) // columns
    return np.maximum.reduceat(values, indices)


@lru_cache(maxsize=4)
def _bundled_envelope(filename, byte_count, modified_ns):
    """Accept precomputed artwork only for an exact match to the local cue."""
    source = Path(filename)
    if byte_count > 2 * 1024 * 1024:
        return None
    try:
        import av
        path = Path(__file__).resolve().parent / "title_assets" / "waveforms.json"
        item = json.loads(path.read_bytes())[source.name]
        if sha256(source.read_bytes()).hexdigest() != item["sha256"]:
            return None
        values = np.asarray(item["peaks"], np.float64)
        if values.shape != (200,) or not np.all((values >= 0.) & (values <= 1.)):
            return None
        # The native asset preview clock leaves out the AAC priming packet.
        # The decoder and edit range continue to use the complete stream.
        duration = float(item["duration"])
        with av.open(filename, options={"protocol_whitelist": "file,crypto,data"}) as source:
            track = source.streams.audio[0]
            packet = next(source.demux(track))
            priming = max(0., float(((track.start_time or 0) - (packet.pts or 0)) * track.time_base))
        return duration, values, duration - priming
    except (OSError, ValueError, KeyError, TypeError):
        return None


def envelope(path, duration, cancelled):
    """The native track uses 1200 time buckets over every source channel."""
    import av

    level = np.zeros(1200, dtype=np.float64)
    with av.open(str(path), options={"protocol_whitelist": "file,crypto,data"}) as source:
        track = source.streams.audio[0]
        origin = float((track.start_time or 0) * track.time_base)
        convert = av.AudioResampler(format="s16", layout=track.layout, rate=track.rate)
        boundaries = np.arange(1201) * (duration / 1200.)
        clock = 0.
        for audio in source.decode(track):
            if cancelled():
                return None
            for frame in convert.resample(audio):
                start = float(frame.pts * frame.time_base) - origin if frame.pts is not None else clock
                clock = start + frame.samples / frame.sample_rate
                if clock <= 0 or start >= duration:
                    continue
                first = max(0, math.floor(start * 1200 / duration))
                stop = min(1200, 1 + math.floor((clock - .5 / frame.sample_rate) * 1200 / duration))
                if first >= stop:
                    continue
                values = frame.to_ndarray().reshape(frame.samples, -1)
                edges = [0]
                for point in boundaries[first+1:stop]:
                    raw = (point - start) * frame.sample_rate
                    edges.append(max(0, min(frame.samples, math.ceil(raw - max(1, abs(raw)) * 3.553e-15))))
                edges.append(min(frame.samples, math.ceil((duration - start) * frame.sample_rate)))
                for i, (lo, hi) in enumerate(zip(edges, edges[1:]), first):
                    if hi > lo:
                        part = values[lo:hi]
                        level[i] = max(level[i], int(part.max()), -int(part.min()))
    normalized = np.clip((level / 32768. - .012) / .988, 0., 1.) ** .95
    samples = peaks(normalized, 200)
    audible = samples[samples >= .03]
    if len(audible):
        histogram = np.bincount((audible * 255).astype(int), minlength=256)
        threshold = np.searchsorted(histogram.cumsum(), max(1, int(.9 * len(audible))))
        gain = clamp(.90 / max(threshold / 255, .03), 1., 12.)
        samples = np.clip(samples * gain, 0., 1.)
    return samples


def adjusted(bounds, leading, dx, width, duration, fine=False):
    """Use the latest delta so toggling Alt mid-trim does not move the cut."""
    step = duration / max(1., width)
    delta = dx * (min(.01, step / 4) if fine else step)
    minimum = min(.05, duration)
    a, b = bounds
    if leading:
        return (clamp(a + delta, 0., b - minimum), b)
    return (a, clamp(b + delta, a + minimum, duration))


def _asset(name, scale, dark=False):
    from .title_library import native_art
    return native_art(f"{name}-{'dark' if dark or ink.dark else 'light'}-{2 if scale > 1 else 1}x.png")


def _duration(seconds):
    return timecode(math.floor(seconds + .5), False)


def _color(name, opacity):
    c = QColor(name)
    c.setAlphaF(opacity)
    return c


class Waveform(QWidget):
    """Peak data and the played interval share a single native bar mask."""

    def __init__(self, tile, monitored=False, *, parent=None):
        # Bin excerpts use an AssetSession (QObject) as their playback
        # source. Only a shelf card is itself a suitable QWidget parent.
        super().__init__(parent if parent is not None else tile)
        self.tile = tile
        self.monitored = monitored
        self.setFixedHeight(132 if monitored else 26)
        self.setMouseTracking(True)
        self.setAccessibleName(tr("试听") + " " + tile.title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.origin = self.side = self.trim = None
        self.samples = ()
        self._mask = None
        self._width = -1

    @property
    def gutter(self):
        return 6 if self.width() < 100 else 8

    @property
    def span(self):
        return max(1, self.width() - 2 * self.gutter)

    def at(self, x):
        return self.tile.duration * clamp((x - self.gutter) / self.span, 0., 1.)

    def offset(self, time):
        return self.gutter + self.span * clamp(time / max(self.tile.duration, 1.e-8), 0., 1.)

    def handle(self, x, y=None):
        if self.tile.duration <= .05 or (y is not None and abs(y - self.height()/2) > 21):
            return None
        left, right = [self.offset(t) for t in self.tile.bounds]
        inset = clamp((right - left - 10.) / 2, 0., 5.)
        extent = clamp(self.width() * .12, 11, 16)
        if left - extent <= x <= left + inset:
            return True
        if right - inset <= x <= right + extent:
            return False
        return None

    def _move(self, event):
        x = event.position().x()
        side = self.handle(x, event.position().y())
        if side is None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(tr("点击波形试听，拖动两端选段，拖到时间线添加。"))
        else:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            self.setToolTip(tr("入点" if side else "出点") + " · " +
                            tr("按住 Alt 拖动微调，双击恢复整段"))
        # The shelf's range grips own their hit area. Moving from the
        # waveform onto a grip keeps the last skim time until a trim begins.
        # The monitor uses an independent readout.
        if side is None or self.monitored:
            self.hint(self.at(x))

    def hint(self, point):
        if self.monitored:
            preview = self.tile.shelf.preview_view
            if preview is not None:
                preview.hint_time(point)
        else:
            self.tile.hint = point
            self.tile.sync_time()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.side = self.handle(event.position().x(), event.position().y())
            self.origin = event.globalPosition()
            self.trim = None
            event.accept()

    def mouseMoveEvent(self, event):
        if not self.origin or not event.buttons() & Qt.MouseButton.LeftButton:
            self._move(event)
            return
        movement = event.globalPosition() - self.origin
        if self.side is None:
            if movement.manhattanLength() >= QApplication.startDragDistance():
                self.origin = None
                self.tile.drag()
            return
        if self.trim is None:
            if movement.manhattanLength() < 1:
                return
            self.tile.shelf.pause(self.tile)
        self.trim = adjusted(self.trim or self.tile.bounds, self.side, movement.x(), self.span,
                             self.tile.duration, bool(event.modifiers() & Qt.KeyboardModifier.AltModifier))
        self.origin = event.globalPosition()
        self.hint(self.trim[0 if self.side else 1])
        self.update()

    def mouseReleaseEvent(self, event):
        if self.origin is None or event.button() != Qt.MouseButton.LeftButton:
            return
        if self.side is not None:
            dx = (event.globalPosition() - self.origin).x()
            if self.trim is not None or abs(dx) >= 1:
                self.tile.select(adjusted(self.trim or self.tile.bounds, self.side, dx, self.span,
                                          self.tile.duration, bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)))
        elif self.side is None:
            self.tile.shelf.audition(self.tile, self.at(event.position().x()))
        self.origin = self.side = self.trim = None
        self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.handle(event.position().x(), event.position().y()) is not None:
            self.origin = self.side = self.trim = None
            self.tile.select(None)

    def leaveEvent(self, event):
        if self.trim is None:
            self.hint(None)
        super().leaveEvent(event)

    def bars(self):
        if self._mask is not None and self._width == self.width():
            return self._mask
        mask = QPainterPath()
        values = peaks(self.samples, max(1, int(self.span / 3)))
        step = self.span / max(1, len(values))
        width = min(step * .62, 2.5)
        height = self.height() - 2 * min(3, self.height() * .1)
        for index, value in enumerate(values):
            h = max(1., height * float(value))
            x = self.gutter + (index + .5) * step - width / 2
            mask.addRoundedRect(QRectF(x, (self.height() - h) / 2, width, h), width / 2, width / 2)
        self._mask, self._width = mask, self.width()
        return mask

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            selected = self.trim is not None or self.tile.span(self.tile.path) is not None
            left, right = [self.offset(t) for t in self.trim or self.tile.bounds]
            selection = QRectF(left, 0, max(0., right - left), self.height())
            if selected:
                p.fillRect(selection, QColor(ink.accent))
            if len(self.samples):
                mask = self.bars()
                if selected:
                    p.fillPath(mask, _color(ink.mark, .35))
                    p.save()
                    p.setClipRect(selection)
                p.fillPath(mask, _color("#AAB2BD" if self.monitored else ink.secondary, .70))
                if selected:
                    p.restore()
                origin = self.offset(self.tile.listening[0])
                played = self.offset(self.tile.position) - origin
                if self.trim is None and played > 0:
                    p.save()
                    p.setClipRect(QRectF(origin, 0, played, self.height()))
                    p.fillPath(mask, QColor(ink.action))
                    p.restore()
            else:
                glyph(p, "waveform", QRectF(self.width() / 2 - 6, 7, 12, 12), ink.mark)
            hovered = self.underMouse() if self.monitored else self.tile.hovered
            if self.tile.duration > .05 and (hovered or selected):
                h = round(clamp(self.width() * .11, 17., 26.))
                if selected:
                    p.setPen(QPen(QColor(ink.action), 1.5))
                    r = min(4., max(0., (self.height() - h) / 2))
                    p.drawRoundedRect(selection.adjusted(.75, .75, -.75, -.75), r, r)
                for side, x in (("in", left - self.gutter), ("out", right - 1)):
                    graphic = _asset(f"{side}-{h}", self.devicePixelRatioF(), self.monitored)
                    if not graphic.isNull():
                        p.drawImage(QRectF(x, (self.height() - h) / 2, self.gutter + 1., h), graphic)

class _InsertSurface(QObject):
    """Use the media bin's original MediaActionStyle with a fixed hit area."""

    def __init__(self, control):
        super().__init__(control)
        self.control = control
        self.states = CardStates(self)
        control.installEventFilter(self)
        control.pressed.connect(lambda: self.states.press.select(("cue", "plus")))
        control.released.connect(lambda: self.states.press.select(None))

    def viewport(self):
        return self.control

    def highlight(self, active):
        self.states.accent.select("cue" if active else None)

    def eventFilter(self, control, event):
        kind = event.type()
        if kind == QEvent.Type.Enter:
            self.states.hot.select(("cue", "plus"))
        elif kind in (QEvent.Type.Leave, QEvent.Type.Hide):
            self.states.hot.select(None)
            self.states.press.select(None)
        elif kind == QEvent.Type.Paint:
            ratio = control.devicePixelRatioF()
            idle, lit = _asset("insert", ratio), _asset("insert-hover", ratio)
            if idle.isNull() or lit.isNull():
                return False
            with QPainter(control) as painter:
                if not control.isEnabled():
                    painter.setOpacity(.35)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                self.states.badge(painter, QRectF(control.rect()), lit, "cue", "plus",
                                  accent=True, unlit=idle)
            return True
        return False


def excerpt(marks, duration):
    """EditorMediaExcerpt.clamped. Full-file marks belong to the monitor only."""
    if marks:
        start, end = max(0., marks[0]), min(duration, marks[1])
        if end - start >= .05 - 1.e-8 and (start > 0 or end < duration):
            return start, end
    return None


class SoundTile(QWidget):
    """The tile itself owns no playback clock or persistent edit data."""

    def span(self, path):
        return self.shelf.ui.spans.get(path)

    def __init__(self, shelf, path, title, favorite=False):
        super().__init__(shelf)
        self.shelf, self.path, self.title = shelf, path, title
        self.hovered = self.whole = self.playing = False
        self.duration = self.position = self.display_duration = 0.
        self.hint = self.press = None
        self._appearance = None
        self.setFixedHeight(75)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setObjectName("soundCard")
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = col(self, (10, 9, 10, 9), 5)
        top = row(gap=6)
        self.play = tool("play", "试听", lambda: shelf.audition(self), 26, 11, ink.action)
        install(self.play,"toolbar")
        top.addWidget(self.play)
        self.info = QWidget()
        self.info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.info.setFixedHeight(26)
        self.info.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        h = row(self.info, gap=4)
        self.caption = label("")
        self.caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.caption.setStyleSheet("font-size:12px;font-weight:600;")
        self.readout = label("", "small")
        self.readout.setTextFormat(Qt.TextFormat.RichText)
        self.readout.setStyleSheet(f"font-size:12px;color:{ink.secondary};")
        h.addWidget(self.caption, 1)
        h.addWidget(self.readout)
        top.addWidget(self.info, 1)
        self.reset = tool("undo", "恢复整段", lambda: self.select(None), 20, 12, ink.secondary)
        self.reset.setFixedHeight(22)
        self.reset.setStyleSheet("QToolButton{border:none;background:transparent;padding:0;}")
        install(self.reset,"toolbar")
        top.addWidget(self.reset)
        if favorite:
            top.addWidget(tool("starFilled", "取消收藏", lambda: shelf.unfavorite(self), 20, 14, ink.action))
        self.insert = tool("plus", "在播放头添加", lambda: shelf.insert(self), 23, 14, ink.body)
        self.insert.setStyleSheet("QToolButton{border:none;background:transparent;padding:0;}")
        self.insert_surface = _InsertSurface(self.insert)
        # SwiftUI rounds the centred 23pt plate to the next pixel on the
        # 26pt name row. Keep its actual click target at the same location.
        insert_slot = row(margin=(0, 2, 0, 1))
        insert_slot.addWidget(self.insert)
        top.addLayout(insert_slot)
        layout.addLayout(top)
        self.wave = Waveform(self)
        layout.addWidget(self.wave)
        self.sync()

    @property
    def bounds(self):
        return self.span(self.path) or (0., self.duration)

    @property
    def listening(self):
        return (0., self.duration) if self.whole else self.bounds

    def display_time(self, point):
        return transport_time(point * self.display_duration / self.duration if self.duration else 0.)

    def set_duration(self, duration, display_duration=None):
        self.duration = duration
        self.display_duration = display_duration or duration
        current = self.span(self.path)
        if current:
            self.select((max(current[0], 0), min(self.duration, current[1])))
        else:
            self.sync()

    def select(self, marks, *, monitor=False):
        if not monitor:
            self.shelf.pause(self)
        self.whole = False
        self.hint = None
        marks = excerpt(marks, self.duration)
        if marks:
            self.shelf.ui.spans[self.path] = marks
        else:
            self.shelf.ui.spans.pop(self.path, None)
        if not monitor:
            self.position = self.bounds[0]
        elif self.playing and self.shelf.current is self and marks and self.position >= marks[1]:
            self.shelf._position(round(self.position * 1000))
        self.sync()

    def sync(self):
        marked = self.span(self.path) is not None
        self.reset.setVisible(marked)
        self.play.setEnabled(self.duration > 0)
        self.insert.setEnabled(self.duration > 0)
        label = tr("添加选段到播放头" if marked else "在播放头添加")
        self.insert.setAccessibleName(label)
        self.insert.setToolTip(label)
        status = (self.playing, self.hovered, self.devicePixelRatioF())
        if self._appearance != status:
            self._appearance = status
            hot = self.playing
            background = ink.accent if hot else ("#1E1E1E" if ink.dark else "#F2F2F2")
            self.setStyleSheet("QWidget#soundCard{border-radius:12px;background:" + background + ";}")
            self.play.setIcon(icon("pause" if hot else "play", 11, ink.inverse if hot else ink.action))
            tint = "#292F35" if ink.dark else "#DCE3EE"
            self.play.setStyleSheet("QToolButton{padding:0;border:none;border-radius:13px;background:"
                                    + (ink.action if hot else tint) + ";}")
            action = tr("暂停试听" if hot else "试听")
            self.play.setAccessibleName(action + " " + self.title)
            self.play.setToolTip(action)
            self.insert_surface.highlight(self.hovered)
        self.sync_time()
        self.wave.update()

    def sync_time(self):
        a, b = self.listening
        length = b - a
        elapsed = clamp(self.position - a, 0., length)
        active = self.playing or elapsed > 0
        compact = self.info.width() < (194 if length >= 3600 or length < 10 else 158)
        text = ""
        if length > 0:
            if not self.playing and self.hint is not None:
                text = f'<span style="color:{ink.focus}">{self.display_time(self.hint)}</span>'
            else:
                if active:
                    current = transport_time(elapsed) if length < 10 else _duration(math.floor(elapsed))
                    text = f'<span style="color:{ink.focus}">{current}</span>'
                    if not compact:
                        text += " / "
                if not active or not compact:
                    precise = self.span(self.path) and (not active or length < 10)
                    text += transport_time(length) if precise else _duration(length)
        self.readout.setText(text)
        available = self.info.width() - self.readout.sizeHint().width() - 4
        self.caption.setText(self.caption.fontMetrics().elidedText(
            self.title, Qt.TextElideMode.ElideMiddle, max(0, available)))
        preview = self.shelf.preview_view
        if preview is not None and preview.tile is self:
            preview.sync()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_time()

    def enterEvent(self, event):
        self.hovered = True
        self.sync()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False
        self.hint = None
        self.sync()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.info.geometry().contains(event.pos()):
            self.press = event.pos()

    def mouseReleaseEvent(self, event):
        if self.press is not None and self.info.geometry().contains(event.pos()):
            self.shelf.preview(self)
        self.press = None

    def mouseMoveEvent(self, event):
        if self.press is not None and (event.pos() - self.press).manhattanLength() >= QApplication.startDragDistance():
            self.press = None
            self.drag()

    def drag(self):
        if not self.duration:
            return
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(self.path)])
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.setPixmap(self.caption.grab())
        drag.exec(Qt.DropAction.CopyAction)


class SoundShelf(QWidget):
    """One independent audition transport, shared between all visible cues."""

    def __init__(self, ui):
        super().__init__()
        from .title_library import ClipList
        self.ui = ui
        self.tiles = {}
        self.pending = {}
        self.closed = False
        self.preview_view = None
        self.current = None
        self.output = None
        self.player = QMediaPlayer(self)
        self.player.positionChanged.connect(self._position)
        self.player.playbackStateChanged.connect(self._state)
        self.player.errorOccurred.connect(self._failure)
        self._seeking = None
        self.player.mediaStatusChanged.connect(self._loaded)
        self.track = QTimer(self, interval=16)
        self.track.timeout.connect(self._progress)
        self.setObjectName("sheet")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = col(self, (12, 14, 12, 14), 3)
        self.body = col(gap=10)
        layout.addLayout(self.body)
        root = ui.host.settings.value("library/folder", str(ui.host.data / "Library"))
        self.store = AssetStore(root)
        try:
            favorites = [s for s in self.store.load()["assets"] if Path(s).is_file() and
                         Path(s).suffix.lower() in media.AUDIO]
        except (OSError, ValueError):
            favorites = []
        self.favorites = []
        self.starred = self.section("收藏的声音") if favorites else None
        for path in favorites:
            name = Path(path).stem
            key, _, title = name.partition("-")
            if len(key) not in (24, 32) or not all(c in "0123456789abcdefABCDEF" for c in key):
                title = name
            self.favorites.append(self.add(path, title, True))
        for kind, title in (("music", "配乐"), ("effect", "短音效")):
            self.section(title)
            for cue in CUES:
                if cue.kind == kind:
                    file = cue.path(ui.host.resources)
                    if file.is_file():
                        self.add(str(file.resolve()), tr(cue.title))
        ui.clips = ClipList(ui, audio=True)
        layout.addWidget(ui.clips)
        layout.addStretch()

    def section(self, title):
        section = label(title, "small")
        section.setFixedHeight(18)
        section.setStyleSheet("padding-top:4px;padding-left:2px;font-size:11px;font-weight:500;")
        self.body.addWidget(section)
        return section

    def add(self, path, title, favorite=False):
        from . import jobs
        tile = SoundTile(self, path, title, favorite)
        self.tiles[path] = tile
        self.body.addWidget(tile)

        def read(progress, cancel):
            info = media.probe(path)
            if cancel() or info["kind"] != "audio":
                return None
            length = info["duration"]
            return length, envelope(path, length, cancel)

        def arrived(value):
            self.pending.pop(path, None)
            if self.closed or path not in self.tiles or not value or value[1] is None:
                return
            tile.wave.samples = value[1]
            tile.wave._mask = None
            tile.set_duration(value[0], value[2] if len(value) == 3 else None)

        cached = None
        if not favorite:
            try:
                stat = Path(path).stat()
                cached = _bundled_envelope(path, stat.st_size, stat.st_mtime_ns)
            except OSError:
                pass
        if cached:
            arrived(cached)
        else:
            self.pending[path] = jobs.Job(read, arrived, lambda _: arrived(None), executor=jobs.thumb_pool)
        return tile

    def unfavorite(self, tile):
        from .dialogs import alerts
        if tile is self.current or (self.preview_view is not None and self.preview_view.tile is tile):
            self.stop()
        try:
            self.ui.removals.remove(self.store,[tile.path])
        except (ValueError, OSError) as exc:
            alerts(self, tr("取消收藏"), exc)
            return
        self.favorites.remove(tile)
        self.tiles.pop(tile.path, None)
        job = self.pending.pop(tile.path, None)
        if job:
            job.cancel()
        tile.hide()
        tile.deleteLater()
        self.starred.setVisible(bool(self.favorites))

    def insert(self, tile):
        self.stop()
        self.ui.addAsset.emit(tile.path, "music", tile.span(tile.path))

    def preview(self, tile):
        if tile.duration <= 0:
            return
        from .source_monitor import SourceMonitor
        self.stop()
        self.ui.playAsset.emit()
        self.preview_view = SourceMonitor(self.ui.window().monitor, tile)

    def pause(self, tile=None):
        if tile is None or tile is self.current:
            self.player.pause()

    def audition(self, tile, point=None):
        if self.closed or tile.duration <= 0:
            return
        if self.preview_view is not None and self.preview_view.tile is not tile:
            self.preview_view.dismiss()
        if tile is self.current and self.player.isPlaying() and point is None:
            self.player.pause()
            return
        self.ui.playAsset.emit()
        if self.output is None:
            self.output = QAudioOutput(self)
            self.player.setAudioOutput(self.output)
        if point is not None:
            a, b = tile.bounds
            tile.whole = point < a or point >= b
        start, end = tile.listening
        if point is not None:
            position = clamp(point, start, max(start, end - .01))
        else:
            position = tile.position if start <= tile.position < end - .005 else start
        if self.current is not tile:
            self._stop_transport()
            self.current = tile
            self._seeking = round(position * 1000)
            self.player.setSource(QUrl.fromLocalFile(tile.path))
        else:
            self._seeking = None
            self.player.setPosition(round(position * 1000))
        self.player.play()

    def _loaded(self, status):
        states = QMediaPlayer.MediaStatus
        if self.current and self._seeking is not None and status in (states.LoadedMedia, states.BufferedMedia):
            point, self._seeking = self._seeking, None
            self.player.setPosition(point)
        elif status == states.EndOfMedia and self.current:
            if not self.preview_view or not self.preview_view.loop.isChecked():
                self.current.whole = False
            self.current.position = self.current.listening[0]
            self.current.sync()
            if self.preview_view is not None and self.preview_view.loop.isChecked():
                QTimer.singleShot(0, self, self._repeat)

    def _repeat(self):
        if self.current and self.preview_view and self.preview_view.loop.isChecked():
            self.audition(self.current, self.current.listening[0])

    def _state(self, state):
        if self.current is not None:
            self.current.playing = state == QMediaPlayer.PlaybackState.PlayingState
            self.current.sync()
            if self.current.playing:
                self.track.start()
            else:
                self.track.stop()

    def _progress(self):
        self._position(self.player.position())

    def _position(self, value):
        tile = self.current
        if tile is None or self._seeking is not None:
            return
        a, b = tile.listening
        if value >= round(b * 1000) and self.player.isPlaying():
            if self.preview_view is None or not self.preview_view.loop.isChecked():
                self.player.pause()
                tile.whole = False
                a = tile.bounds[0]
            self.player.setPosition(round(a * 1000))
            tile.position = a
        else:
            # The monitor can scrub the original file on either side of the
            # selection without changing what an insertion will use.
            tile.position = clamp(value / 1000, 0., tile.duration)
        tile.sync_time()
        tile.wave.update()

    def _failure(self, error, message):
        if self.current is not None and not self.closed:
            from .dialogs import alerts
            self.stop()
            alerts(self, tr("试听"), message)

    def stop(self):
        if self.preview_view is not None:
            self.preview_view.dismiss()
        else:
            self._stop_transport()

    def _stop_transport(self):
        self.track.stop()
        tile, self.current = self.current, None
        self._seeking = None
        self.player.stop()
        self.player.setSource(QUrl())
        if tile is not None:
            tile.playing = tile.whole = False
            tile.position = tile.bounds[0]
            tile.sync()

    def shutdown(self):
        self.closed = True
        self.stop()
        for job in self.pending.values():
            job.cancel()
        self.pending.clear()

    def hideEvent(self, event):
        if not self.closed:
            self.stop()
        super().hideEvent(event)


