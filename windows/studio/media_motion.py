"""Original MediaPreview timing and MediaThumbnailCache.posterDetail framing."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
from pathlib import Path
import math
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QImage

from engine.media import MediaPool
from . import jobs


def motion_size(project, edge):
    ratio = max(1, project.get("width", 16)) / max(1, project.get("height", 9))
    width = min(edge, edge * ratio)
    return max(2, round(width)), max(2, round(width / ratio))


def poster_detail(image):
    """Only magnify a small annotation on the still. Never crop a live frame."""
    w, h = image.width(), image.height()
    if w > 512 or h > 512 or image.isNull() or not image.hasAlphaChannel():
        return image
    bgra = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    data = np.frombuffer(bgra.constBits(), np.uint8).reshape(h, bgra.bytesPerLine())
    y, x = np.nonzero(data[:, 3:4*w:4] > 3)
    if not len(x):
        return image
    left, top, right, bottom = int(x.min()), int(y.min()), int(x.max())+1, int(y.max())+1
    width, height = right-left, bottom-top
    if width < 4 or height < 4 or width*2 > w or height*2 > h:
        return image
    pad = max(4, max(width,height)//8)
    dx = math.ceil(max(pad, (w*.25-width)/2))
    dy = math.ceil(max(pad, (h*.25-height)/2))
    x1, y1 = max(0,left-dx), max(0,top-dy)
    return image.copy(x1, y1, min(w,right+dx)-x1, min(h,bottom+dy)-y1)


class MotionFrames(QObject):
    """One bounded poster queue and a separate decoder for an active card."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.posters = OrderedDict()
        self.waiting = {}
        self.closed = False
        self.current = self.live = self.playback = None
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(140)
        self.delay.timeout.connect(self._play)

    def _size(self):
        return motion_size(self.view.window().doc.data, 320)

    def _still(self, path, movie, size):
        editor = self.view.window()
        resources = editor.resources
        cache = editor.cache_dir
        key = path, movie, size

        def read(progress,cancel):
            if movie:
                pool = MediaPool()
                try:
                    frame = pool.frame(movie, 1., limit=320)
                    if max(frame.width(),frame.height()) > 320:
                        frame = frame.scaled(*size,Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation)
                    return poster_detail(frame.copy())
                finally:
                    pool.close()
            from motion import preview_motion
            raw = preview_motion(dict(width=size[0],height=size[1],fps=30.), resources, cache,
                                 Path(path), [1.], cancel=cancel)[0]
            return poster_detail(QImage.fromData(raw, "PNG"))

        def done(frame):
            self.waiting.pop(key, None)
            if self.closed:
                return
            self.posters[key] = frame
            if len(self.posters)>64:
                self.posters.popitem(last=False)
            self.view.viewport().update()

        self.waiting[key] = jobs.Job(read,done,lambda _:done(None),executor=jobs.thumb_pool)

    def get(self,path):
        if self.closed:
            return None
        if self.current == path and self.live is not None:
            return self.live
        key = (path, self.view.poster.get(path), self._size())
        if key in self.posters:
            self.posters.move_to_end(key)
            return self.posters[key]
        if key not in self.waiting and len(self.waiting)<2:
            self._still(*key)
        return None

    def hover(self,path=None):
        if self.closed or path==self.current:
            return
        self.delay.stop()
        if self.playback:
            self.playback.cancel()
            self.playback=None
        self.current,self.live=path,None
        if path:
            self.delay.start()

    def _play(self):
        if not self.current or self.closed or not self.view.isVisible():
            return
        path = self.current
        movie = self.view.poster.get(path)
        editor = self.view.window()
        resources, cache = editor.resources, Path(editor.cache_dir)
        frames = []
        size = self._size()

        def render(progress,cancel):
            cache.mkdir(exist_ok=True, parents=True)
            with (TemporaryDirectory(prefix="cards-",dir=cache,ignore_cleanup_errors=True) as directory,
                  closing(MediaPool()) as pool):
                source = movie
                if not source:
                    from motion import render_motion
                    result = render_motion(dict(width=size[0],height=size[1],fps=30.),resources,
                                           Path(directory),Path(path),cancel=cancel)
                    source = result["path"]
                start = monotonic()
                previous = -1
                while not cancel():
                    elapsed = monotonic()-start
                    number = int(elapsed*30)
                    if number != previous:
                        previous = number
                        frame = pool.frame(source,elapsed,limit=320,loop=True).copy()
                        frames[:] = [frame]
                        progress(float(number))
                    wait = start+(number+1)/30-monotonic()
                    if wait>0:
                        sleep(min(wait,.034))

        def tick(_):
            if not self.closed and self.current==path and frames:
                self.live=frames[0]
                self.view.viewport().update()
        self.playback=jobs.Job(render,progress=tick)

    def close(self):
        self.hover(None)
        self.closed=True
        for task in self.waiting.values():
            task.cancel()
        self.posters.clear()
