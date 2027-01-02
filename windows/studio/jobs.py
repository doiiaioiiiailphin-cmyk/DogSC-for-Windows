"""Run bounded decode, import, render and export jobs without blocking the UI."""

from __future__ import annotations
from collections import OrderedDict
import hashlib
import json
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal, Slot, Qt
from PySide6.QtGui import QImage
from . import media

pool = ThreadPoolExecutor(3, thread_name_prefix="DogSC-IO")
thumb_pool = ThreadPoolExecutor(2, thread_name_prefix="DogSC-Samples")
title_pool = ThreadPoolExecutor(2, thread_name_prefix="DogSC-Title")
title_samples = ThreadPoolExecutor(1, thread_name_prefix="DogSC-TitleSample")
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
        self.titles = None
        self.latest = self.next_title = self.waiting = None
        self.sampling = False
        self.warm_request = None
        self.thread = threading.Thread(target=self._worker, name="DogSC-Preview", daemon=True)
        self.thread.start()

    def title_player(self):
        with self.condition:
            if self.titles is None:
                from .title_playback import TitlePlayback
                self.titles = TitlePlayback(lambda: self.closed, accelerated=sys.platform == "win32")
            return self.titles

    def warm_title(self, item):
        with self.condition:
            if not self.closed:
                self.title_player()
                self.warm_request = item["html_path"], item["title_scene_id"]
                self._start_sampling()

    def _start_sampling(self):
        if not self.sampling:
            self.sampling = True
            title_samples.submit(self._sample_titles)

    def submit(self, doc, t, w, h, revision, epoch, cache=None):
        with self.condition:
            if self.closed:
                return
            self.latest = (doc, t, w, h, revision, epoch, cache)
            self.request = self.latest, None
            self.next_title = self.waiting = None
            self.condition.notify()

    def _sample_titles(self):
        # The canvas worker and the compositor each own one replaceable slot.
        # Neither waits on the other. An exact sample wakes a stationary viewer.
        while True:
            with self.condition:
                target = self.next_title
                self.next_title = None
                if self.closed or (target is None and self.warm_request is None):
                    self.sampling = False
                    return
                if target is None:
                    warm = self.warm_request
                    self.warm_request = None
            if target is None:
                try:
                    self.titles.warm(*warm)
                except Exception:
                    # The next visible sample retries, including CPU fallback.
                    logging.getLogger(__name__).debug("Title prewarm failed", exc_info=True)
                continue
            doc, t, w, h, seq, epoch, _ = target
            try:
                frames = self.titles.frames(doc, t, max(w, h))
            except Exception as exc:
                if not self.closed and self.latest is target:
                    self.failed.emit(str(exc), seq, epoch)
                continue
            with self.condition:
                if self.closed:
                    return
                # Fast scrubs can outrun the replay window on every tick.
                # Present a completed pair at its own timestamp in that case.
                # Never overwrite a queued seek or cross edit/seek boundaries.
                if self.latest is target or (
                    self.request is None and self.waiting is self.latest
                    and target[4:6] == self.latest[4:6]
                ):
                    self.request = target, frames
                    self.condition.notify()

    def _ready_titles(self, target):
        doc, t, w, h, *_ = target
        if not isinstance(doc, dict):
            return {}
        from .title_playback import TitlePlayback
        active = TitlePlayback.active(doc, t)
        if not active:
            return {}
        player = self.title_player()
        with self.condition:
            frames, exact = player.ready(doc, t, max(w, h), active)
            moving = doc.get("_scrubbing") or "_paused_selection" not in doc
            self.waiting = target if frames is None and moving else None
            if not exact and self.latest is target and not self.closed:
                self.next_title = target
                self._start_sampling()
        return frames

    def close(self):
        with self.condition:
            self.closed = True
            self.latest = self.next_title = self.request = self.waiting = self.warm_request = None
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
                    target, frames = self.request
                    doc, t, w, h, seq, epoch, cache = target
                    self.request = None
                try:
                    if frames is None:
                        frames = self._ready_titles(target)
                        if frames is None:
                            continue
                    if frames:
                        # A cached movie may still contain the old text.
                        doc = doc | {"_title_frames": frames}
                        cache = None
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
                    if hasattr(getattr(renderer, "media", None), "set_scrubbing"):
                        renderer.media.set_scrubbing(bool(doc.get("_scrubbing")))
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
            if self.titles is not None:
                title_samples.submit(self.titles.close)
            if renderer is not None:
                renderer.close()


def shutdown():
    for job in list(done):
        job.cancel()
    for group in (pool, thumb_pool, title_pool, title_samples):
        group.shutdown(wait=True, cancel_futures=True)
