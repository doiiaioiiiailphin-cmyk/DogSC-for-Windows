"""Run bounded decode, import, render and export jobs without blocking the UI."""

from __future__ import annotations
from collections import OrderedDict
import hashlib
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal, Slot, Qt
from PySide6.QtGui import QImage
from . import media

pool = ThreadPoolExecutor(3, thread_name_prefix="DogSC-IO")
thumb_pool = ThreadPoolExecutor(2, thread_name_prefix="DogSC-Samples")
done = set()


class Job(QObject):
    finished = Signal(object, object)
    advanced = Signal(float)
    delivered = Signal()

    def __init__(self, fn, ok=None, error=None, progress=None, executor=pool):
        super().__init__()
        self.cancelled = threading.Event()
        self.fn, self.ok, self.error = fn, ok, error
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        if progress:
            self.advanced.connect(progress, Qt.ConnectionType.QueuedConnection)
        done.add(self)
        self.future = executor.submit(self.run)

    def cancel(self):
        self.cancelled.set()

    def run(self):
        try:
            result = self.fn(self.advanced.emit, self.cancelled.is_set)
            self.finished.emit(result, None)
        except Exception as exc:
            if not self.cancelled.is_set():
                logging.getLogger(__name__).debug("Background task failed", exc_info=True)
            self.finished.emit(None, exc)

    @Slot(object, object)
    def _deliver(self, result, exc):
        done.discard(self)
        try:
            if exc is None and self.ok:
                self.ok(result)
            elif exc is not None and self.error:
                self.error(exc)
        finally:
            self.fn = self.ok = self.error = None
            self.delivered.emit()
            self.deleteLater()


def image_bgr(data):
    h, w = data.shape[:2]
    return QImage(data.data, w, h, data.strides[0], QImage.Format.Format_BGR888).copy()


class Samples(QObject):
    ready = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.cache = OrderedDict()
        self.waiting = {}
        self.closed = False

    def get(self, path, t=0, width=152, height=86, duration=None):
        if not path or self.closed:
            return None
        key = (path, round(t, 2), width, height, duration)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if key not in self.waiting and len(self.waiting) < 28:

            def read(progress, cancel):
                if cancel():
                    return None
                if duration is not None:
                    return media.waveform(path, duration, cancel=cancel)
                return image_bgr(media.thumbnail(path, t, width, height))

            def loaded(data):
                self.waiting.pop(key, None)
                if self.closed:
                    return
                self.cache[key] = data
                if len(self.cache) > 420:
                    self.cache.popitem(last=False)
                self.ready.emit()

            self.waiting[key] = Job(read, loaded, lambda e: loaded(None), executor=thumb_pool)
        return None

    def close(self):
        self.closed = True
        for job in self.waiting.values():
            job.cancel()


def fingerprint(obj):
    return hashlib.sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf8")
    ).hexdigest()


class Preview(QObject):
    """Each worker owns exactly one decoder and renders the most recent request.

    Continuous playback must accept completed, slightly late frames. Cancelling
    every result when a request is queued causes starvation on large projects.
    """

    frame = Signal(object, float, int, int)
    failed = Signal(str, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.condition = threading.Condition()
        self.request = None
        self.closed = False
        self.thread = threading.Thread(target=self._worker, name="DogSC-Preview", daemon=True)
        self.thread.start()

    def submit(self, doc, t, w, h, revision, epoch, cache=None):
        with self.condition:
            self.request = (doc, t, w, h, revision, epoch, cache)
            self.condition.notify()

    def close(self):
        with self.condition:
            self.closed = True
            self.request = None
            self.condition.notify()
        self.thread.join(timeout=1.5)

    def _worker(self):
        renderer = None
        revision = None
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.request is not None or self.closed)
                    if self.closed:
                        return
                    doc, t, w, h, seq, epoch, cache = self.request
                    self.request = None
                try:
                    image = None
                    if image is None:
                        if renderer is None:
                            from engine import Renderer

                            renderer = Renderer(doc)
                            if hasattr(renderer,"media"):
                                from .timeline_frames import display_sdr
                                renderer.media.display_transfer=display_sdr
                                renderer.media.parallel_camera=True
                            revision = seq
                        elif seq != revision or renderer.project is not doc:
                            # Paused authoring and playback have the same project
                            # revision but different first-frame presentation.
                            renderer.update(doc)
                            revision = seq
                        if cache and hasattr(renderer, "preview"):
                            image = image_bgr(renderer.preview(t, w, h, min(cache.get("preview_fps",30), doc["fps"])))
                        else:
                            image = image_bgr(renderer.render(t, w, h))
                    if not self.closed:
                        self.frame.emit(image, t, seq, epoch)
                except Exception as exc:
                    if not self.closed:
                        self.failed.emit(str(exc), seq, epoch)
        finally:
            if renderer is not None:
                renderer.close()


def shutdown():
    for job in list(done):
        job.cancel()
    for group in (pool, thumb_pool):
        group.shutdown(wait=True, cancel_futures=True)
