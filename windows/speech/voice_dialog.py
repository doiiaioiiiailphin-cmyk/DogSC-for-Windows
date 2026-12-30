"""Editor-local voiceover transport with the in-place timeline controls."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from studio.theme import icon, ink, tr
from .local import SpeechError
from .voice import CHANGED, INTERRUPTED, UNAVAILABLE, VoiceTake
from ._voice_ui import VoiceoverSetup, VoiceoverStatus


def _placement(project, start):
    """Reserve a non-overlapping narration lane through the end of the programme."""
    rows, names = {}, set()
    for item in project.get("effects", []):
        if item.get("type") == "audio":
            rows.setdefault(int(item.get("lane", 0)), []).append(item)
        names.add(item.get("name"))
    for item in project.get("assets", []):
        if isinstance(item, dict):
            names.add(item.get("name"))
    locks = project.get("locks", ())

    def available(n):
        if f"audio:{n}" in locks or f"voiceover:{n}" in locks:
            return False
        return all(item.get("audio_kind", item.get("kind")) == "voiceover" and
                   (item.get("start", 0.) + item.get("duration", 0.) <= start or
                    item.get("start", 0.) >= project["duration"]) for item in rows.get(n, ()))

    lane = next((i for i in sorted(rows) if available(i)), None)
    if lane is None:
        lane = max(rows, default=-1) + 1
        while not available(lane):
            lane += 1
    index = 1
    while f"{tr('旁白')} {index}" in names:
        index += 1
    return lane, f"{tr('旁白')} {index}"


def _structure(editor):
    doc = editor.doc
    return (id(doc), getattr(editor, "origin", None), doc.duration,
            tuple(tuple(c.get(key) for key in ("id", "path", "start", "duration", "in", "speed"))
                  for c in doc.data.get("clips", [])))


def _pause(editor):
    editor.monitor.pause()
    editor.monitor.skim(-1.)
    media = getattr(getattr(editor, "library", None), "media", None)
    if media is not None:
        media.player.pause()
    background = getattr(editor, "background_export", None)
    if background:
        background.pause()


class VoiceSession(QObject):
    def __init__(self, editor, project, position, device, cache_dir):
        super().__init__(editor)
        self.editor = editor
        self.start = float(position)
        self.duration = float(project["duration"])
        self.lane, self.name = _placement(project, self.start)
        self.structure = _structure(editor)
        self.take = VoiceTake(Path(cache_dir) / "voiceover", device, self.duration - self.start)
        self.elapsed = 0.
        self.phase = "idle"
        self.missing_signal = self.saving = False
        self.error = ""
        self.loop = QEventLoop(self)
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self._last_frame = -1
        self._started = False
        self.status = None

    @property
    def active(self):
        return self.phase != "idle"

    @property
    def peaks(self):
        return self.take.peaks

    def peaks_between(self, start, end):
        return self.take.peaks_between(start, end)

    def finish(self, keep: bool):
        if self.phase not in ("recording", "preparing"):
            return
        self.saving = bool(keep and self.phase == "recording")
        self.phase = "finishing"
        self.take.stop()
        if self._started:
            self.elapsed = self.take.elapsed
        self.status.refresh()

    def _advance(self):
        editor, doc = self.editor, self.editor.doc
        if _structure(editor) != self.structure:
            self.error = CHANGED
            self.finish(False)
            return
        if self.phase == "preparing" and self.take.ready.is_set():
            if abs(doc.position-self.start) >= .05:
                self.error = CHANGED
                self.finish(False)
                return
            self.phase = "recording"
            self._started = True
        if self.phase == "recording":
            if abs(doc.position - (self.start + self.elapsed)) > .45 or editor.monitor.playing:
                editor.monitor.pause()
                self.error = INTERRUPTED
                self.finish(self.elapsed >= .25)
                return
            self.elapsed = self.take.elapsed
            self.missing_signal = self.elapsed - self.take.last_signal > 1.5
            # Drive only the muted image from the microphone clock. The editor's
            # level, repeat, speed and its playback audio stream remain untouched.
            doc.position = min(self.duration, self.start + self.elapsed)
            index = int(doc.position * min(60., doc.data.get("fps", 30.)))
            if index != self._last_frame:
                self._last_frame = index
                editor.monitor.update_time()
                editor.monitor.request()
                editor.timeline.ensure_visible()
            if self.start + self.elapsed >= self.duration or self.take.done.is_set():
                self.finish(True)
        elif self.phase == "preparing" and self.take.done.is_set():
            self.error = self.take.error
            self.finish(False)

    def _tick(self):
        if self.phase != "finishing":
            try:
                self._advance()
            except Exception as exc:
                self.error = str(exc) or CHANGED
                self.finish(False)
            self.status.refresh()
        if self.phase == "finishing" and self.take.done.is_set():
            self.loop.quit()

    def eventFilter(self, obj, event):
        if not self.active or not isinstance(obj, QWidget):
            return False
        kind = event.type()
        if obj is self.editor.bar and kind == QEvent.Type.Resize:
            self.status.setGeometry(obj.rect())
        if obj.window() is not self.editor.window():
            return False
        if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                if event.key() == Qt.Key.Key_Escape:
                    self.finish(False)
                elif event.key() == Qt.Key.Key_Space:
                    self.finish(self.phase == "recording")
                elif event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    (self.status.stop if self.status.cancel.hasFocus() and self.phase == "recording"
                     else self.status.cancel).setFocus(Qt.FocusReason.TabFocusReason)
                elif event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and obj in (
                        self.status.stop, self.status.cancel):
                    obj.click()
            event.accept()
            return True
        if obj is self.status or self.status.isAncestorOf(obj):
            return False
        if obj is self.editor.timeline and kind in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            return True
        return kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                        QEvent.Type.MouseButtonDblClick, QEvent.Type.Wheel, QEvent.Type.Drop,
                        QEvent.Type.DragEnter, QEvent.Type.ContextMenu, QEvent.Type.Shortcut)

    def run(self):
        editor, bar = self.editor, self.editor.bar
        children = [w for w in bar.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
                    if not w.isHidden()]
        self.phase = "preparing"
        self.status = VoiceoverStatus(bar, self)
        self.status.setGeometry(bar.rect())
        editor.voiceover = self
        app = QApplication.instance()
        published = False
        try:
            for widget in children:
                widget.hide()
            self.status.show()
            self.status.raise_()
            self.status.setFocus(Qt.FocusReason.OtherFocusReason)
            app.installEventFilter(self)
            self.take.start()
            self.timer.start()
            self.loop.exec()
            if self.saving:
                if _structure(editor) != self.structure:
                    raise SpeechError(tr(CHANGED))
                effect = self.take.effect(self.start)
                if self.error:
                    editor.notify(tr(self.error))
                published = True
                return dict(effect, lane=self.lane, name=self.name)
            if self.error:
                raise SpeechError(tr(self.error))
            return None
        finally:
            self.timer.stop()
            app.removeEventFilter(self)
            if not self.take.done.is_set():
                self.take.stop()
            self.phase = "idle"
            editor.voiceover = None
            self.status.hide()
            self.status.deleteLater()
            for widget in children:
                widget.show()
            anchor = getattr(editor, "buttons", {}).get("voice")
            if anchor is not None and anchor.isVisible():
                anchor.setFocus(Qt.FocusReason.OtherFocusReason)
            if self._started and _structure(editor) == self.structure:
                editor.monitor.seek(self.start)
                editor.timeline.ensure_visible()
            editor.timeline.update()
            self.deleteLater()
            if not published:
                self.take.discard()


def voiceover(editor, project, position, settings, cache_dir):
    if getattr(getattr(editor, "voiceover", None), "active", False):
        return None
    _pause(editor)
    identity = _structure(editor)
    setup = VoiceoverSetup(editor, position, project["duration"], settings)
    button = setup.anchor
    original = button.icon() if button is not None else None
    try:
        if original is not None:
            button.setIcon(icon("microphone", 17, ink.focus))
        if not setup.exec():
            return None
        device = setup.device_id
    finally:
        if original is not None:
            button.setIcon(original)
        setup.deleteLater()
    if _structure(editor) != identity:
        raise SpeechError(tr(CHANGED))
    if project["duration"] - position < .25:
        raise SpeechError(tr(UNAVAILABLE))
    _pause(editor)
    try:
        return VoiceSession(editor, project, position, device, cache_dir).run()
    except SpeechError as exc:
        raise SpeechError(tr(str(exc))) from exc
