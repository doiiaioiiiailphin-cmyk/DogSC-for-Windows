"""Playback of the original macOS FirstLight frames.

A complete CARenderer take is authoritative. Native foreground, underlay and
wordmark captures accompany it for screens with a different card position.
Only spatial placement changes, never the source pixels or frame times.
"""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack
import ctypes
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from threading import Condition, Thread
from weakref import finalize

import cv2
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter


RESOURCES = Path(__file__).resolve().with_name("opening")
WIDTH, HEIGHT, FPS, COUNT = 1920, 1080, 60, 215
DURATION_NS = 3_580_000_000
LANDING_NS = 2_510_000_000
_DLL = "b13d4f30b93c96823473d742dda0075f7334cba03a40c33d8a7dc282e37b1500"
_PIXEL = QImage.Format.Format_ARGB32_Premultiplied


@lru_cache(maxsize=1)
def _decoder():
    path = RESOURCES / "libzstd.dll"
    if sha256(path.read_bytes()).hexdigest() != _DLL:
        raise OSError("Opening decoder does not match the bundled build")
    decode = ctypes.CDLL(str(path)).ZSTD_decompress
    decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
    decode.restype = ctypes.c_size_t
    return decode


@dataclass(frozen=True, slots=True)
class Viewport:
    width: int
    height: int
    goal_x: float
    goal_y: float
    card_scale: float

    @classmethod
    def from_window(cls, screen, welcome):
        card = QRectF(welcome.card())
        center = card.center()
        scale = min(1., card.width() / 874., card.height() / 520.)
        return cls(screen.width(), screen.height(), center.x() - screen.x() - 205 * scale,
                   center.y() - screen.y() - 5 * scale, scale)

    @property
    def hero_scale(self):
        # The upstream DogLanding and SequenceArt geometry, in logical points.
        return min(420., max(238., min(self.width, self.height) * .34)) / (HEIGHT * .34)

    def placement(self, box, calibration, goal):
        """Transport an already-rendered rectangle between two viewport layouts.

        X/Y response, size response and pivot are measured during capture.
        Before the flight the original foreground follows the screen center.
        At handoff it follows the destination card, including its inset.
        """
        x, y, w, h = box
        cx, cy = self.width / 2, self.height / 2
        ratio = self.hero_scale
        dx, dy, scale = cx - WIDTH / 2 * ratio, cy - HEIGHT / 2 * ratio, ratio
        if calibration:
            wx, wy, size, px, py = calibration
            scale += size * (self.card_scale - ratio)
            dx += wx * (self.goal_x - dx - goal[0] * ratio) + (ratio - scale) * px
            dy += wy * (self.goal_y - dy - goal[1] * ratio) + (ratio - scale) * py
        return QRectF(dx + x * scale, dy + y * scale, w * scale, h * scale)


@dataclass(slots=True)
class Picture:
    # Keep the NumPy owner alive as long as the zero-copy QImage may paint.
    pixels: np.ndarray
    image: QImage
    destination: QRectF

    @classmethod
    def wrap(cls, pixels, destination):
        h, w = pixels.shape[:2]
        return cls(pixels, QImage(pixels.data, w, h, w * 4, _PIXEL), destination)


@dataclass(slots=True)
class Frame:
    index: int
    pictures: tuple[Picture, ...]

    def paint(self, painter: QPainter):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        background = self.pictures[0]
        painter.drawImage(background.destination, background.image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        for layer in self.pictures[1:]:
            painter.drawImage(layer.destination, layer.image)
        painter.restore()


class Reader:
    """Bounded sequential decoder with independent key frames for seeking."""

    def __init__(self, dark: bool, viewport: Viewport):
        self.viewport = viewport
        self.screen = QRectF(0, 0, viewport.width, viewport.height)
        self._decode = _decoder()
        self._files = ExitStack()
        self._previous = self._scratch = None
        self._available = deque(maxlen=3)
        self._index = -1
        self._last = None
        theme = "dark" if dark else "light"
        try:
            frames, self._video = self._open(theme)
            parts, self._layers = self._open(theme + "-layers")
            if (frames["width"], frames["height"], frames["fps"], frames["durationNs"]) != (
                WIDTH, HEIGHT, FPS, DURATION_NS
            ) or frames["goal"] != parts["goal"] or frames["upstream"] != parts["upstream"]:
                raise ValueError("Incompatible opening resources")
            self._frames = frames["frames"]
            self._parts = parts["frames"]
            self._interval = frames["keyInterval"]
            self._delta = frames.get("delta", "byte")
            if self._delta not in ("byte", "le32") or not 1 <= self._interval <= COUNT:
                raise ValueError("Unsupported opening frame format")
            self._goal = frames["goal"]
            # Matching frames are displayed straight from the complete take.
            scale = viewport.hero_scale
            centered = (abs(viewport.width - WIDTH * scale) < 1.e-5
                        and abs(viewport.height - HEIGHT * scale) < 1.e-5)
            exact = (centered and abs(viewport.goal_x - self._goal[0] * scale) < 1.e-5
                     and abs(viewport.goal_y - self._goal[1] * scale) < 1.e-5
                     and abs(viewport.card_scale - scale) < 1.e-5)
            self._adapt_from = COUNT if exact else parts["firstDisplacement"] if centered else 0
        except BaseException:
            self.close()
            raise

    def _open(self, name):
        data = json.loads((RESOURCES / (name + ".json")).read_bytes())
        path = RESOURCES / (name + ".zst")
        if data["version"] != 1 or len(data["frames"]) != COUNT or data["bytes"] != path.stat().st_size:
            raise ValueError("Incomplete opening resources")
        return data, self._files.enter_context(path.open("rb"))

    def close(self):
        self._files.close()
        self._last = self._previous = self._scratch = None
        self._available.clear()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _block(self, stream, entry, shape, pixels=None):
        offset, size = entry
        if offset < 0 or size < 1 or size > WIDTH * HEIGHT * 5:
            raise ValueError("Invalid opening block")
        stream.seek(offset)
        raw = stream.read(size)
        if pixels is None:
            pixels = np.empty(shape, np.uint8)
        if len(raw) != size or self._decode(pixels.ctypes.data, pixels.nbytes, raw, size) != pixels.nbytes:
            raise ValueError("Cannot decode opening block")
        return pixels

    def _source(self, index):
        if self._index == index:
            return
        start = self._index + 1
        key = index - index % self._interval
        if start > index or start < key:
            start = key
        for i in range(start, index + 1):
            entry = self._frames[i]
            if entry:
                samples = self._block(self._video, entry, (4, HEIGHT, WIDTH), self._scratch)
                if i % self._interval:
                    if self._delta == "le32":
                        # OpenCV CV_32S addition wraps, preserving carries
                        # within each word of four consecutive planar bytes.
                        prior = self._previous.view("<i4").reshape(-1, WIDTH // 4)
                        current = samples.view("<i4").reshape(-1, WIDTH // 4)
                        cv2.add(current, prior, dst=current)
                    else:
                        np.add(self._previous, samples, out=samples)
                self._previous, self._scratch = samples, self._previous
            elif i % self._interval == 0:
                raise ValueError("Missing opening key frame")
            self._index = i

    def frame(self, index: int) -> Frame:
        if not 0 <= index < COUNT:
            raise IndexError(index)
        if self._last is not None and self._last.index == index:
            return self._last
        self._source(index)
        # The UI can hold a frame past the next decode. QImage keeps its
        # memoryview, so recycle the large buffer only after its last use.
        buffer = self._available.pop() if self._available else None
        storage = cv2.merge(tuple(self._previous), dst=buffer)
        pixels = storage.view()
        finalize(pixels, self._available.append, storage)
        pictures = []
        if index >= self._adapt_from:
            row = self._parts[index]
            for key in ("base", "assembly", "wordmark"):
                if key not in row:
                    continue
                x, y, w, h, offset, size = row[key]
                if not (0 <= x < x + w <= WIDTH and 0 <= y < y + h <= HEIGHT):
                    raise ValueError("Invalid opening layer")
                if key == "base":
                    clean = self._block(self._layers, (offset, size), (4, h, w))
                    cv2.merge(tuple(clean), dst=pixels[y:y+h, x:x+w])
                else:
                    image = self._block(self._layers, (offset, size), (h, w, 4))
                    calibration = row["calibration"] if key == "assembly" else None
                    rect = self.viewport.placement((x, y, w, h), calibration, self._goal)
                    pictures.append(Picture.wrap(image, rect))
        pictures.insert(0, Picture.wrap(pixels, self.screen))
        self._last = Frame(index, tuple(pictures))
        return self._last


class Playback:
    """Decode ahead on one worker, never queue more than two future frames."""

    def __init__(self, dark, viewport):
        self.dark = dark
        self.viewport = viewport
        self._pending = deque()
        self._condition = Condition()
        self._target = 0
        self._closed = False
        self.error = None
        self._thread = Thread(target=self._produce, name="DogSC FirstLight", daemon=True)
        self._thread.start()

    def _produce(self):
        try:
            with Reader(self.dark, self.viewport) as reader:
                i = 0
                while i < COUNT:
                    with self._condition:
                        self._condition.wait_for(lambda: self._closed or len(self._pending) < 2)
                        if self._closed:
                            break
                        i = max(i, self._target)
                    frame = reader.frame(i)
                    with self._condition:
                        if self._closed:
                            break
                        self._pending.append(frame)
                    i += 1
        except Exception as error:
            self.error = str(error)

    def advance(self, index):
        result = None
        with self._condition:
            self._target = index
            while self._pending and self._pending[0].index <= index:
                result = self._pending.popleft()
            self._condition.notify()
        return result

    def seek(self, index):
        """Synchronous exact frame for paused snapshots, outside timed playback."""
        with Reader(self.dark, self.viewport) as reader:
            return reader.frame(index)

    def close(self):
        with self._condition:
            self._closed = True
            self._pending.clear()
            self._condition.notify()
        self._thread.join(timeout=.040)

