"""Local, presentation-time based decoding for the editor and exporter."""
from __future__ import annotations

import io
import math
from collections import OrderedDict
from pathlib import Path

import av
import cv2
import numpy as np
from PySide6.QtGui import QImage

from .errors import EngineError


# Never resolve project strings through ffmpeg's network or concat protocols.
def local_file(path: str | Path) -> Path:
    value = Path(path)
    if not value.is_file():
        raise EngineError(f"找不到素材文件：{value}")
    return value


def open_local(path: str | Path):
    try:
        return av.open(str(local_file(path)), mode="r", options={"protocol_whitelist": "file"})
    except (OSError, ValueError, av.error.FFmpegError) as exc:
        raise EngineError(f"无法读取素材 {path}：{exc}") from exc


def media_origin(container, stream=None) -> float:
    """Anchor embedded sounds to the first video PTS, including delayed audio."""
    if stream is None or stream.type != "video":
        stream = next((v for v in container.streams.video if not int(v.disposition) & 1024), stream)
    if stream is not None and stream.start_time is not None:
        return float(stream.start_time * stream.time_base)
    return (container.start_time or 0) / av.time_base


def image_as_array(image: QImage) -> np.ndarray:
    """Borrow a writable BGRA view. The caller must retain the QImage."""
    return np.ndarray((image.height(), image.width(), 4), dtype=np.uint8,
                      buffer=image.bits(), strides=(image.bytesPerLine(), 4, 1))


def as_qimage(pixels: np.ndarray, *, opaque: bool = False) -> QImage:
    """Qt retains the underlying contiguous array through its buffer object."""
    pixels = np.ascontiguousarray(pixels)
    fmt = QImage.Format.Format_RGB32 if opaque else QImage.Format.Format_ARGB32
    return QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], fmt)


def display_orientation(frame):
    """Return the stream's counterclockwise rotation and pre-rotation Y flip.

    FFmpeg exposes the first axis as rotation. The signed matrix determinant
    also recovers the reflection used by mirrored portrait-phone recordings.
    """
    rotation = int(getattr(frame, "rotation", 0))
    for item in frame.side_data:
        if item.type.name == "DISPLAYMATRIX" and item.buffer_size >= 36:
            matrix = np.frombuffer(item, np.int32, count=9)
            flipped = int(matrix[0]) * int(matrix[4]) < int(matrix[1]) * int(matrix[3])
            return rotation, flipped
    return rotation, False


def oriented_image(frame: av.VideoFrame, converter=None, reduction=1) -> QImage:
    converter = converter or av.video.reformatter.VideoReformatter()
    rotation, flipped = display_orientation(frame)
    opaque = not any(c.is_alpha for c in frame.format.components)
    # Reuse swscale state and scale in YUV first. A 4K frame on the 960-pixel
    # monitor needs 1/16 of the RGB memory. Keep exact source proportions.
    converted = converter.reformat(frame, format="bgra", width=frame.width // reduction,
                                   height=frame.height // reduction, threads=4)
    plane = converted.planes[0]
    fmt = QImage.Format.Format_RGB32 if opaque else QImage.Format.Format_ARGB32
    image = QImage(memoryview(plane), converted.width, converted.height, plane.line_size, fmt)
    if flipped:
        from PySide6.QtCore import Qt
        image = image.flipped(Qt.Orientation.Vertical)
    if rotation:
        from PySide6.QtGui import QTransform
        image = image.transformed(QTransform().rotate(-rotation))
    if not opaque:
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return image


class _ScrubCache:
    """Keep exact decoded PTS intervals skipped on the way to a seek.

    One budget for all tracks in the interactive viewer. No RGB conversion
    until the user actually asks for the frame. Released on pointer-up.
    """
    def __init__(self, budget=160 << 20):
        self.budget = budget
        self.used = 0
        self.frames = OrderedDict()

    def add(self, path, current, end):
        start, frame = current
        key = (path, start, end)
        if key in self.frames or end <= start:
            return
        size = sum(plane.buffer_size for plane in frame.planes)
        if size > self.budget:
            return
        while self.used + size > self.budget:
            _, (_, cost) = self.frames.popitem(last=False)
            self.used -= cost
        self.frames[key] = (frame, size)
        self.used += size

    def lookup(self, path, t):
        for key, (frame, _) in reversed(self.frames.items()):
            if key[0] == path and key[1] <= t < key[2]:
                self.frames.move_to_end(key)
                return frame
        return None


class VideoReader:
    """One independent decoder per open source.

    The displayed frame is the last PTS at or before the requested time, not
    round(t * average_rate). Keep a single frame of lookahead for variable frame
    rate and newly captured clips. Backward seeks land on a keyframe and decode
    forwards, never on another player's seek pointer.
    """
    def __init__(self, path: str | Path, *, in_memory=False):
        self.display_transfer = None
        self.path = str(path)
        self.scrub_cache = None
        self._buffer = Path(path).read_bytes() if in_memory else None
        self.container = self._open()
        self.stream = next((v for v in self.container.streams.video if not int(v.disposition) & 1024), None)
        if self.stream is None:
            self.close()
            raise EngineError(f"素材没有可解码的画面：{path}")
        # Most camera and desktop files carry few slices. Four-frame decoder
        # parallelism improves sequential 4K and long-GOP seeks on Windows.
        self.stream.thread_type = "FRAME" if self.stream.width >= 1280 else "SLICE"
        self.stream.thread_count = 4 if self.stream.width >= 1280 else 2
        self._converter = av.video.reformatter.VideoReformatter()
        self._reduction = 1
        self.origin = media_origin(self.container, self.stream)
        self.time_base = float(self.stream.time_base)
        self.period = 1.0 / float(self.stream.average_rate or self.stream.guessed_rate or 30)
        self.duration = (float(self.stream.duration * self.stream.time_base)
                         if self.stream.duration is not None else
                         (self.container.duration or 0) / av.time_base)
        self._current = self._ahead = self._image = None
        self._decoder = iter(self.container.decode(self.stream))
        self._next_time = 0.0
        self._ended = False
        self._recent: OrderedDict[tuple[float, float, int], QImage] = OrderedDict()

    def _open(self):
        if self._buffer is not None:
            return av.open(io.BytesIO(self._buffer), mode="r", format="mp4")
        return open_local(self.path)

    def close(self):
        if self.container is not None:
            self.container.close()
            self.container = None
        self._current = self._ahead = self._image = self._decoder = None
        self._recent = OrderedDict()

    def _seek(self, target: float):
        # VFR files written by some encoders report the decode duration, which
        # can end before the final PTS. Use it only as a safe seek hint.
        if self.duration > 0:
            target = min(target, max(0.0, self.duration - self.period))
        tick = math.floor((self.origin + target) / self.time_base + 1e-7)
        try:
            self.container.seek(tick, stream=self.stream, backward=True, any_frame=False)
        except (ValueError, OSError, av.error.FFmpegError):
            # Elementary streams and animated images may be unseekable. Reopen
            # privately to avoid returning a stale frame from another clip.
            self.container.close()
            self.container = self._open()
            self.stream = next(v for v in self.container.streams.video if not int(v.disposition) & 1024)
        self._decoder = iter(self.container.decode(self.stream))
        self._current = self._ahead = self._image = None
        self._next_time = 0.0
        self._ended = False

    def _read(self):
        try:
            frame = next(self._decoder)
        except StopIteration:
            self._ended = True
            return None
        time = float(frame.time) - self.origin if frame.pts is not None else self._next_time
        self._next_time = time + self.period
        return (time, frame)

    def at(self, t: float, limit=0) -> QImage:
        t = max(0.0, t)
        # Only snap sub-tick binary representation noise at clip boundaries.
        eps = min(1e-8, self.time_base * 0.1)
        if self._current is not None and t + eps < self._current[0]:
            for (begin, end, edge), image in reversed(self._recent.items()):
                if edge == limit and begin <= t + eps < end:
                    return image
            if self.scrub_cache is not None:
                prior = self.scrub_cache.lookup(self.path, t + eps)
                if prior is not None:
                    return self._convert(prior, self._scale(prior, limit))
            self._seek(t)
        elif (self._current is None and t > 0.8) or (
                self._current is not None and t - self._current[0] > 0.8 and not self._ended):
            self._seek(t)
        if self._current is None:
            self._current = self._read()
            # Some fragmented containers seek to the following GOP or EOF.
            if self._current is None or self._current[0] > t + max(self.period, 0.05):
                self._seek(0)
                self._current = self._read()
        if self._current is None:
            raise EngineError(f"素材中没有有效视频帧：{self.path}")
        while not self._ended:
            if self._ahead is None:
                self._ahead = self._read()
            if self._ahead is None or self._ahead[0] > t + eps:
                break
            if self.scrub_cache is not None:
                self.scrub_cache.add(self.path, self._current, self._ahead[0])
            self._current, self._ahead, self._image = self._ahead, None, None
        return self._present(limit)

    @staticmethod
    def _scale(frame, limit):
        reduction = 1
        if limit > 0:
            while (max(frame.width, frame.height) >= 2 * reduction * limit
                   and frame.width % (2 * reduction) == frame.height % (2 * reduction) == 0):
                reduction *= 2
        return reduction

    def _convert(self, frame, reduction):
        image = oriented_image(frame, self._converter, reduction)
        if self.display_transfer and not frame.format.is_rgb:
            image = self.display_transfer(image, self.stream.codec_context)
        return image

    def _present(self, limit):
        frame = self._current[1]
        reduction = self._scale(frame, limit)
        if self._image is None or self._reduction != reduction:
            self._image = self._convert(frame, reduction)
            self._reduction = reduction
            # Bound reverse scrubbing memory per source, including 4K streams.
            if self._ahead is not None:
                capacity = min(8, (32 << 20) // max(1, self._image.sizeInBytes()))
                if capacity > 1:
                    self._recent[(self._current[0], self._ahead[0], limit)] = self._image
                    while len(self._recent) > capacity:
                        self._recent.popitem(last=False)
        return self._image


class StillReader:
    duration = 0.0

    def __init__(self, path):
        # QImageReader honors EXIF and preserves alpha in PNG/WebP stickers.
        from PySide6.QtGui import QImageReader

        if Path(path).suffix.lower() == ".heic":
            from .heif import read_heic
            self.image = read_heic(local_file(path))
            return
        reader = QImageReader(str(local_file(path)))
        reader.setAutoTransform(True)
        self.image = reader.read()
        if self.image.isNull():
            raise EngineError(f"无法解码图片 {path}：{reader.errorString()}")
        self.image = self.image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    def close(self):
        self.image = None

    def at(self, t, limit=0):
        return self.image


class MediaPool:
    """Bound handles and independently seek simultaneous uses of the same path."""
    STILL = {".png", ".bmp", ".jpg", ".jpeg", ".ico", ".webp", ".tiff", ".tif", ".svg", ".heic"}

    def __init__(self, capacity=6):
        self.capacity = capacity
        self.display_transfer = None
        self.parallel_camera = False
        self.scrub_cache = None
        self._camera_decode = self._camera_pool = self._camera_request = None
        self._readers: OrderedDict[tuple, VideoReader | StillReader] = OrderedDict()

    def set_scrubbing(self, active):
        if active == (self.scrub_cache is not None):
            return
        self.scrub_cache = _ScrubCache() if active else None
        for reader in self._readers.values():
            if isinstance(reader, VideoReader):
                reader.scrub_cache = self.scrub_cache

    def prepare_camera(self, path, time):
        """Run the camera seek concurrently with the primary seek on cold open and replay.

        Its PyAV containers belong to a single worker for their entire lifetime.
        No decoder or LRU is shared with the main compositor.
        """
        if not self.parallel_camera or not path or time < 0:
            return
        if self._camera_decode is None:
            from concurrent.futures import ThreadPoolExecutor
            self._camera_decode = ThreadPoolExecutor(1, thread_name_prefix="DogSC-CameraPreview")
            self._camera_pool = MediaPool(capacity=2)
            self._camera_pool.display_transfer = self.display_transfer
        previous = self._camera_request
        if previous:
            if previous[:2] == (path, time):
                return
            previous[2].cancel()
        self._camera_request = (path, time, self._camera_decode.submit(self._camera_pool.frame, path, time))

    def close(self):
        if self._camera_decode is not None:
            self._camera_decode.submit(self._camera_pool.close).result()
            self._camera_decode.shutdown()
            self._camera_decode = self._camera_pool = self._camera_request = None
        for reader in self._readers.values():
            reader.close()
        self._readers.clear()

    def frame(self, path, time, *, slot="primary", loop=False, limit=0) -> QImage:
        if slot=="camera" and self.parallel_camera and not loop and not limit and time>=0:
            self.prepare_camera(path, time)
            try:
                return self._camera_request[2].result()
            finally:
                self._camera_request = None
        key = (slot, str(path))
        try:
            if key not in self._readers:
                if len(self._readers) >= self.capacity:
                    self._readers.popitem(last=False)[1].close()
                suffix = Path(path).suffix.lower()
                if suffix == ".gif":
                    from .gif_frames import GifReader
                    cls = GifReader
                else:
                    cls = StillReader if suffix in self.STILL else VideoReader
                self._readers[key] = cls(path)
                if cls is VideoReader:
                    self._readers[key].display_transfer = self.display_transfer
                    self._readers[key].scrub_cache = self.scrub_cache
            reader = self._readers[key]
            self._readers.move_to_end(key)
            if loop and reader.duration > 0:
                time %= reader.duration
            return reader.at(time, limit=limit)
        except EngineError:
            raise
        except (av.error.FFmpegError, ValueError, OSError, cv2.error) as exc:
            raise EngineError(f"素材解码失败 {path}，时间 {time:.3f} 秒：{exc}") from exc

