"""One conversation-scoped receipt for an editor-owned video export."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from PySide6.QtCore import QEventLoop, QTimer

from .export_scope import _resolve
from .export_ui import ExportDialog, _unused, _validation


def _version(path):
    try:
        stat = path.stat()
        if stat.st_size and path.is_file() and not path.is_symlink():
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    except OSError:
        pass
    return None


@dataclass
class Receipt:
    thread: str | None
    revision: str
    name: str | None
    segments: frozenset | None
    output: Path
    duration: float
    id: str = field(default_factory=lambda: str(uuid4()))
    state: str = "exporting"
    error: str = ""
    version: tuple | None = None

    def deliver(self, path):
        self.state = "completed"
        self.version = _version(path) if path == self.output else None

    def fail(self, exc, cancelled):
        self.state = "cancelled" if cancelled else "failed"
        if not cancelled:
            self.error = str(exc) or type(exc).__name__

    def status(self, editor):
        result = dict(exportId=self.id, duration=self.duration, revision=self.revision,
                      selection=bool(self.segments), state=self.state)
        if self.state == "completed":
            if self.version and self.version == _version(self.output):
                result.update(path=str(self.output), progress=1.)
            else:
                result.update(state="unavailable", error="The exported file was removed or changed after delivery.")
        elif self.state == "exporting":
            dialog = getattr(editor, "_export_dialog", None)
            if not dialog or getattr(dialog, "_agent_receipt", None) is not self:
                raise ValueError("The requested export is no longer current.")
            stage = "cancelling" if dialog._cancelling else "rendering"
            if dialog._cancelling:
                result["state"] = stage
            result.update(stage=stage, progress=dialog.fraction)
        elif self.error:
            result.update(error=self.error)
        return result


def _start(editor, params, thread):
    from .connector import revision
    rev = params.get("revision")
    if not isinstance(rev, str) or not rev:
        raise ValueError("Pass the revision from a fresh timeline_get before exporting video.")
    name = None
    if "name" in params:
        name = params["name"]
        if not isinstance(name, str):
            raise ValueError("name must be a filename.")
        name = name.strip()
        if name.lower().endswith(".mp4"):
            name = name[:-4]
        if _validation(name) or name.startswith(".") or len(name.encode("utf8")) > 160:
            raise ValueError("Use a simple filename, without a path. DogSC chooses a free name in the configured export folder.")
    segments = None
    if "segmentIds" in params:
        values = params["segmentIds"]
        if not isinstance(values, list) or not values or not all(isinstance(x,str) and x for x in values):
            raise ValueError("Supply contiguous main-track segmentIds, or omit segmentIds for a full export.")
        segments = frozenset(values)
        if len(segments) != len(values):
            raise ValueError("Invalid or duplicate segmentIds.")
    old = getattr(editor, "_agent_export", None)
    if old and old.state == "exporting" and (
            old.thread, old.revision, old.name, old.segments) == (thread, rev, name, segments):
        return old.status(editor)
    dialog = getattr(editor, "_export_dialog", None)
    if dialog and (dialog.task or dialog.isVisible() or not old or dialog.out != old.output):
        raise ValueError("A different export is running. No new export was started.")
    from .title_scenes import titles_busy
    if (getattr(editor, "_preparing", False) or titles_busy(editor) or editor.doc._gesture or revision(editor.doc) != rev
            or not editor.doc.data["clips"]):
        raise ValueError("The editor is busy or the project changed. Wait for media, then read timeline_get again.")
    scope = _resolve(editor.doc, segments, False) if segments else None
    if dialog:
        dialog.reject()
    dialog = ExportDialog(editor, editor.render_doc(), editor.settings, scope=scope)
    editor._export_dialog = dialog
    try:
        if name:
            dialog.target.setText(_unused(dialog.dest_dir / (name+".mp4")))
        item = Receipt(thread, rev, name, segments, Path(dialog.target.text()), dialog.duration)
        dialog._agent_receipt = item
        dialog.continued = True
        dialog.launch()
        if not dialog.task and item.state == "exporting":
            raise ValueError(dialog.error or "Unable to start export.")
    except Exception:
        dialog.reject()
        raise
    editor._agent_export = item
    return item.status(editor)


def perform(editor, name, params, thread=None, *, cancelled=None):
    if cancelled and cancelled():
        raise InterruptedError()
    if name == "video_export":
        return _start(editor, params, thread)
    if name not in ("video_export_cancel", "video_export_status"):
        raise ValueError("Unknown export command.")
    item = getattr(editor, "_agent_export", None)
    if not item or item.thread != thread:
        raise ValueError("No assistant export for this conversation in this editor.")
    cancel = name == "video_export_cancel"
    if cancel or "exportId" in params:
        try:
            matches = str(UUID(str(params.get("exportId")))) == item.id
        except ValueError:
            matches = False
        if not matches:
            raise ValueError("This exportId is not current. No export was changed.")
    wait = params.get("waitSeconds", 0.)
    if type(wait) not in (int, float) or not 0 <= wait <= 15:
        raise ValueError("waitSeconds must be between 0 and 15.")
    if cancel and item.state == "exporting":
        item.status(editor)  # verify the active writer still belongs to this receipt
        editor._export_dialog._stop()
    deadline = monotonic()+wait
    while item.state == "exporting" and (remaining := deadline-monotonic()) > 0:
        loop = QEventLoop()
        QTimer.singleShot(max(1, min(200, round(remaining*1000))), loop.quit)
        loop.exec()
        if cancelled and cancelled():
            raise InterruptedError()
        if item is not editor._agent_export:
            raise ValueError("The requested export is no longer current.")
    return item.status(editor)
