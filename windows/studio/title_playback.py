"""Render the latest title values at the playhead while the export movie bakes."""
from __future__ import annotations

import base64
from collections import OrderedDict
from copy import deepcopy
from hashlib import sha256
import json
from threading import Lock
import time

from PySide6.QtGui import QImage

from motion.placement import frame_time, video_spec


class TitlePlayback:
    """A small set of warm Canvas pages, owned by one background thread.

    Use the designer's upstream dogsc.design / dogsc.params protocol to change
    text without launching Chromium again. Never run an HTML page in the GUI.
    """
    def __init__(self, closed, *, accelerated=False):
        self.closed = closed
        self.accelerated = accelerated
        self.pages = OrderedDict()
        self.sources = OrderedDict()
        self.page_limit = 2
        self.lock = Lock()
        self.last = OrderedDict()
        self.used = 0

    def close(self):
        while self.pages:
            self.pages.popitem()[1][0].close()
        self.sources.clear()
        with self.lock:
            self.last.clear()
            self.used = 0

    @staticmethod
    def _page_key(source):
        # A finished bake gets a new HTML path even for a one-letter edit.
        # Playback.js takes field order from the page and values from params().
        # Share a browser only when every other byte (including art, scripts,
        # duration and field order) matches the standalone document.
        # HTML parsers normalize Windows newlines before running scripts.
        source = source.replace("\r\n", "\n")
        head, start, tail = source.partition('<script type="application/json" id="dogsc-params">')
        if start and 'id="dogsc-design"' in source:
            raw, end, body = tail.partition("</script>")
            try:
                fields = json.loads(raw)
            except ValueError:
                fields = None
            if end and isinstance(fields, dict):
                ordered = json.dumps(list(fields), ensure_ascii=False)
                return sha256((head + start + ordered + end + body).encode("utf8")).digest(), fields
        return sha256(source.encode("utf8")).digest(), {}

    def _load(self, path, scene):
        from .title_design import read_design, bounded, MAX_SIZE
        from motion.render import _Worker
        if self.closed():
            raise InterruptedError()
        source = None
        if path not in self.sources:
            source = bounded(path, MAX_SIZE).decode("utf8")
            self.sources[path] = self._page_key(source)
            if len(self.sources) > 16:
                self.sources.popitem(last=False)
        token, defaults = self.sources[path]
        self.sources.move_to_end(path)
        if token in self.pages:
            self.pages.move_to_end(token)
            child, design = self.pages[token]
            return child, design, defaults
        if source is None:
            source = bounded(path, MAX_SIZE).decode("utf8")
        design = read_design(source, scene)
        while len(self.pages) >= self.page_limit:
            _, (old, _) = self.pages.popitem(last=False)
            old.close()
        child = _Worker()
        try:
            child.send(dict(html=source, width=640, height=360, duration=1., fps=30,
                            output="", sample_times=[0.], title_canvas=True, designer=True,
                            live_preview=self.accelerated))
            if child.receive(self.closed, time.monotonic()+25) is None:
                raise RuntimeError("标题预览已中断")
        except BaseException:
            child.close()
            raise
        self.pages[token] = child, design
        return child, design, defaults

    def warm(self, path, scene):
        if not self.closed():
            self._load(path, scene)

    def _frame(self, project, item, t, edge):
        try:
            return self._sample(project, item, t, edge)
        except (OSError, RuntimeError, ValueError):
            if not self.accelerated or self.closed():
                raise
            # Remote desktops and some older drivers cannot create an ANGLE
            # surface. Relaunch once using the same software path as export.
            self.accelerated = False
            self.close()
            return self._sample(project, item, t, edge)

    @staticmethod
    def _key(project, item, t, edge):
        spec = video_spec(project, item)
        ratio = min(1., edge / max(spec["width"], spec["height"]))
        width, height = (max(2, round(spec[k]*ratio)) for k in ("width", "height"))
        return (item["html_path"], width, height, item.get("html_duration") or item["duration"],
                frame_time(project, item, t))

    def _cached(self, key, properties, moving=False):
        with self.lock:
            if key in self.last and self.last[key][0] == properties:
                self.last.move_to_end(key)
                return self.last[key][1], True
            if moving:
                # As in PreviewMotionFrames, use only an earlier pose of the
                # same content. Never borrow text from the preceding edit.
                best = max((k for k, (props, _) in self.last.items()
                            if key[-1] - .2 <= k[-1] <= key[-1] and k[:-1] == key[:-1]
                            and props == properties), key=lambda k:k[-1], default=None)
                if best is not None:
                    return self.last[best][1], False
        return None, False

    def _sample(self, project, item, t, edge):
        key = self._key(project, item, t, edge)
        path, width, height, duration, sample = key
        size = dict(width=width, height=height)
        properties = item["properties"]
        existing, _ = self._cached(key, properties)
        if existing is not None:
            return existing
        child, design, defaults = self._load(path, item["title_scene_id"])
        try:
            child.send(dict(time=sample, design=design, seconds=duration,
                            size=size, params=defaults | properties, selected="", rgba=True))
            msg = child.receive(self.closed, time.monotonic()+15)
            if msg and "rgba" in msg:
                pixels = msg["rgba"]
                offset = msg["offset"]
                image = QImage(size["width"], size["height"], QImage.Format.Format_RGBA8888)
                if offset < 0 or offset + len(pixels) > image.sizeInBytes():
                    raise ValueError("标题预览帧大小错误")
                if len(pixels) != image.sizeInBytes():
                    image.fill(0)
                image.bits()[offset:offset+len(pixels)] = pixels
            elif msg and msg.get("png"):
                image = QImage.fromData(base64.b64decode(msg["png"], validate=True), "PNG")
            else:
                raise RuntimeError("标题预览已中断")
            if image.isNull():
                raise ValueError("无法读取标题预览")
        except BaseException:
            self.pages.pop(self.sources[path][0])
            child.close()
            raise
        with self.lock:
            if key in self.last:
                self.used -= self.last.pop(key)[1].sizeInBytes()
            self.last[key] = deepcopy(properties), image
            self.used += image.sizeInBytes()
            while self.used > 96 << 20:
                self.used -= self.last.popitem(last=False)[1][1].sizeInBytes()
        return image

    @staticmethod
    def active(project, t):
        active = [item for group in ("clips", "effects") for item in project.get(group, ())
                  if item.get("_title_pending") and item["start"] <= t < item["start"] + item["duration"]]
        # Prioritize edits over provisional shelf movies. Cycling three or
        # more pages through two slots would restart Chromium on every tick.
        if len(active) > 2:
            edited = [item for item in active if item["_title_pending"] == "edit"]
            drafts = [item for item in active if item["_title_pending"] is True]
            return edited + drafts[:max(0, 2-len(edited))]
        return active

    def ready(self, project, t, edge, active):
        moving = project.get("_scrubbing") or "_paused_selection" not in project
        frames = {}
        complete = True
        for item in active:
            key = self._key(project, item, t, edge)
            image, exact = self._cached(key, item["properties"], moving)
            complete &= exact
            if image is not None:
                frames[item["id"]] = image
            elif item["_title_pending"] == "edit":
                return None, False
        return frames, complete

    def frames(self, project, t, edge):
        active = self.active(project, t)
        self.page_limit = max(2, min(4, len(active)))
        active.sort(key=lambda item: self.sources.get(item["html_path"], (None,))[0] not in self.pages)
        return {item["id"]: self._frame(project, item, t, edge) for item in active}
