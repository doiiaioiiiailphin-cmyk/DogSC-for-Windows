"""A source's independent picture, clock, marks and audition in the editor.

EditorMediaCard previews the full file. A recording also carries its synced
microphone, system audio and portrait, without the programme's cuts or zooms.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel

from . import jobs
from .document import clamp
from .sound_library import Waveform, excerpt
from .source_monitor import SourceMonitor
from .title_library import transport_time


def source_project(info, source=None, style=None):
    """Build a source-clock project without mutating any programme object."""
    style = style or {}
    raw = dict(background="color", color="#000000", radius=0., shadow=0., padding=0.,
               cursor="none", system_volume=1., camera_shadow=0.)
    path = info["path"]
    length = info["duration"]
    clip = dict(id="preview", path=path, start=0., duration=length, speed=1.,
                source_duration=length, **{"in": 0.})
    if source:
        for key in ("camera", "system_audio", "microphone", "offsets", "sync", "camera_crop"):
            if source.get(key):
                clip[key] = deepcopy(source[key])
        for key, value in style.items():
            if key.startswith("camera_") or key in ("volume", "system_volume", "system_muted",
                                                    "mic_volume", "mic_muted"):
                raw[key] = deepcopy(value)
        raw.update(camera_shadow=0., camera_behind=False, camera_volume=0.)
    return dict(width=info["width"] or 1280, height=info["height"] or 720, fps=info["fps"],
                duration=length, clips=[clip], effects=[], style=raw)


class AssetPreview(SourceMonitor):
    """Same transport as music, with a separate unframed source canvas."""

    def _surface(self, tile):
        if tile.kind == "audio":
            return Waveform(tile, monitored=True, parent=self.black)
        picture = QLabel(self.black)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        picture.setStyleSheet("background:black;color:white;")
        picture.setTextFormat(Qt.TextFormat.PlainText)
        picture.setWordWrap(True)
        return picture

    def _fit_surface(self, area):
        if self.tile.kind == "audio":
            return super()._fit_surface(area)
        self.wave.setGeometry(area)
        self.tile.request_frame()

    def seek(self, point):
        self.tile.seek(point)


class AssetSession(QObject):
    """A single selected source with shared bin marks and a bounded reader."""

    def __init__(self, shelf, info, title, kind, recording):
        super().__init__(shelf)
        self.shelf = self
        self.browser = shelf
        self.view = shelf.view
        self.editor = shelf.window()
        self.monitor = self.editor.monitor
        self.kind = kind
        self.path = info["path"]
        self.duration = self.display_duration = max(.001, info["duration"])
        self.title = title
        self.position = self.bounds[0]
        self.whole = self.closed = self.playing = False
        self.scrubbing = False
        self.preview_view = self.reader = self.job = self.stream = None
        self.temporary = None
        self.epoch, self.delivered = 0, -1
        self.pending_frame = None
        self.needs_audio = info["has_audio"] or any((recording or {}).get(k)
                                                    for k in ("system_audio", "microphone"))
        self.project = source_project(info, recording, shelf.doc.data.get("style"))
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)

    def start(self):
        self.browser.play.emit()
        self.preview_view = AssetPreview(self.monitor, self)
        if self.kind not in ("image", "audio"):
            self.preview_view.progress.sliderPressed.connect(self.begin_scrubbing)
            self.preview_view.progress.sliderReleased.connect(self.end_scrubbing)
        if self.kind == "audio":
            from .sound_library import envelope
            self.job = jobs.Job(lambda p, c: envelope(self.path, self.duration, c),
                                self._samples, self._failed, executor=jobs.thumb_pool)
        elif self.kind == "animation":
            from .media_motion import motion_size
            project = self.browser.doc.data
            width, height = motion_size(project, 960)
            self.project.update(width=width, height=height)
            path = self.view.poster.get(self.path)
            if path and Path(path).is_file():
                prepared = next((e for e in (*project["effects"], *project["clips"])
                                 if e.get("html_path") == self.path and e.get("path") == path), None)
                self._motion(prepared or {"path": path})
            else:
                self._build_motion()
        else:
            self._open()

    def _open(self):
        self.reader = jobs.Preview(self)
        self.reader.frame.connect(self._picture)
        self.reader.failed.connect(self._frame_failed)
        self.request_frame()

    def _build_motion(self):
        # The preview movie belongs to this session only. It uses exactly the
        # same isolated HTML worker as an insertion or an export.
        from motion import render_motion
        parent = Path(self.editor.cache_dir) / "motion"
        parent.mkdir(parents=True, exist_ok=True)
        directory = TemporaryDirectory(dir=parent, prefix="bin-", ignore_cleanup_errors=True)
        resources = self.editor.resources
        shape = dict(width=self.project["width"], height=self.project["height"], fps=30.)
        source = Path(self.path)

        def work(progress, cancel):
            return render_motion(shape, resources, Path(directory.name), source, progress=progress, cancel=cancel)

        def ready(item):
            if self.closed:
                directory.cleanup()
                return
            self.temporary = directory
            self._motion(item)

        def failed(error):
            directory.cleanup()
            self._failed(error)

        self.job = jobs.Job(work, ready, failed, executor=jobs.thumb_pool)

    def _motion(self, item):
        self.job = None
        width, height = item.get("html_size") or (self.project["width"], self.project["height"])
        self.project.update(width=width, height=height, fps=item.get("html_fps") or 30., clips=[], effects=[
            dict(id="motion", path=item["path"], type="motion", start=0., duration=self.duration,
                 x=.5, y=.5, w=1., h=1., opacity=1., speed=1.)
        ])
        self.preview_view.arrange()
        self._open()
        if self.playing:
            self._begin_clock()

    def _samples(self, values):
        if not self.closed:
            self.job = None
            wave = self.preview_view.wave
            wave.samples = values
            wave._mask = None
            wave.update()

    def _frame_failed(self, error, revision, epoch):
        if epoch == self.epoch:
            self._failed(error)

    def _failed(self, error, *_):
        if not self.closed:
            self.job = None
            self.pause()
            if self.kind != "audio":
                self.preview_view.wave.setText(str(error))

    def request_frame(self):
        if self.reader is None or self.closed or self.preview_view is None:
            return
        stage = self.preview_view.black
        w, h = self.project["width"], self.project["height"]
        ratio = min(stage.width() / w, stage.height() / h) * stage.devicePixelRatioF()
        width, height = max(2, round(w * ratio)), max(2, round(h * ratio))
        fps = self.project["fps"]
        when = min(max(0., self.duration - .5 / fps), self.position)
        key = (int(when * fps), width, height, self.epoch)
        if key != self.pending_frame:
            self.pending_frame = key
            self.reader.submit(self.project, when, width, height, 1, self.epoch)

    def _picture(self, picture, at, revision, epoch):
        if self.closed or epoch != self.epoch:
            return
        pixmap = QPixmap.fromImage(picture)
        pixmap.setDevicePixelRatio(self.preview_view.black.devicePixelRatioF())
        self.preview_view.wave.setPixmap(pixmap)
        self.delivered = epoch

    def span(self, path):
        return self.view.span(path)

    @property
    def bounds(self):
        return self.span(self.path) or (0., self.duration)

    @property
    def listening(self):
        return (0., self.duration) if self.whole else self.bounds

    def display_time(self, point):
        return transport_time(point)

    def select(self, marks, *, monitor=False):
        if not monitor:
            self.pause()
        self.whole = False
        marks = excerpt(marks, self.duration)
        if marks:
            self.view.spans[self.path] = marks
        else:
            self.view.spans.pop(self.path, None)
        if not monitor:
            self.seek(self.bounds[0])
        elif self.kind == "audio" and self.playing and marks and self.position >= marks[1]:
            self._reached_end()
        else:
            # The source clock continues uninterrupted while placing marks.
            self.sync_time()
            self.view.viewport().update()

    def sync_time(self):
        if self.closed or self.preview_view is None:
            return
        self.preview_view.sync()
        if self.kind == "audio":
            self.view.viewport().update()
        else:
            self.request_frame()

    def begin_scrubbing(self):
        if self.closed or self.scrubbing:
            return
        self.scrubbing = True
        self.epoch += 1
        # EditorAssetPreviewProgress retains the playing state. Keep the
        # pointer in charge of time and restart the source clock only once.
        self.timer.stop()
        self._release_stream()

    def end_scrubbing(self):
        if self.closed or not self.scrubbing:
            return
        self.scrubbing = False
        self.seek(self.position)

    def seek(self, point):
        if self.closed or self.kind == "image":
            return
        self.position = clamp(point, 0., self.duration)
        if not self.scrubbing:
            self.epoch += 1
        self.sync_time()
        self.view.viewport().update()
        if self.playing and not self.scrubbing:
            self._begin_clock()

    def _release_stream(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def _begin_clock(self):
        self._release_stream()
        if self.scrubbing or self.kind == "animation" and self.reader is None:
            return
        if self.needs_audio and not self.monitor.output.isMuted():
            from .listen import Stream
            try:
                self.stream = Stream(self, self.project, self.position, 1., self.monitor.output)
            except OSError:
                self.stream = None
        self.origin = monotonic() - self.position
        self.timer.start()

    def audition(self, tile=None, point=None):
        if self.closed or self.kind == "image":
            return
        if self.playing and point is None:
            self.pause()
            return
        if point is not None:
            a, b = self.bounds
            self.whole = self.kind == "audio" and not a <= point < b
            self.position = point
        start, end = self.listening
        audio = self.kind == "audio"
        if self.position < start - (0 if audio else .01) or self.position >= end - (.005 if audio else .01):
            self.position = start
        self.playing = True
        self.epoch += 1
        self.sync_time()
        self._begin_clock()

    def tick(self):
        if self.closed or self.scrubbing or not self.playing:
            return
        if self.stream is not None:
            try:
                self.position = self.stream.advance()
            except Exception as error:
                self._failed(error)
                return
        else:
            self.position = monotonic() - self.origin
        tolerance = .01 if self.kind not in ("animation", "audio") and self.span(self.path) else 0.
        if self.position >= self.listening[1] - tolerance:
            self._reached_end()
        else:
            self.sync_time()

    def _reached_end(self):
        start, end = self.listening
        if self.preview_view.loop.isChecked():
            self.seek(start)
            return
        self.whole = False
        self.position = self.bounds[0] if self.kind == "audio" else end
        self.pause()

    def pause(self, tile=None):
        self.timer.stop()
        self._release_stream()
        if self.playing:
            self.playing = False
            self.sync_time()

    def drag(self):
        self.view.startDrag(Qt.DropAction.CopyAction)

    def stop(self):
        if self.closed:
            return
        self.closed = True
        self.scrubbing = False
        self.pause()
        if self.job is not None:
            self.job.cancel()
        if self.reader is not None:
            self.reader.close()
        if self.temporary is not None:
            self.temporary.cleanup()
        # Unlike audio/video EditorMediaExcerpt, a motion's marks live in
        # the active monitor only (EditorLibraryPanel.sourceRange).
        if self.kind == "animation":
            self.view.spans.pop(self.path, None)
        if self.view.session is self:
            self.view.session = None
            self.view.reset_tap()
        self.view.viewport().update()
        self.deleteLater()
