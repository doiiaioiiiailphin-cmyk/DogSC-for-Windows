"""GIF source clock shared by sticker preview, export and trim gestures."""
from bisect import bisect_right
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

from PIL import Image
from PySide6.QtGui import QImage

from .errors import EngineError


def _revision(path):
    p = Path(path).resolve()
    info = p.stat()
    return str(p), info.st_ino, info.st_size, info.st_mtime_ns


@lru_cache(maxsize=96)
def _ends(revision):
    # Demux without allocating RGBA frames. Preserve even a single-centisecond
    # delay, matching ImageMediaFrameCache rather than a browser playback clock.
    import av
    total = 0.
    ends = []
    try:
        with av.open(revision[0], mode="r", format="gif",
                     options={"protocol_whitelist":"file", "min_delay":"1", "ignore_loop":"1"}) as container:
            for packet in container.demux(video=0):
                if packet.size:
                    delay = float(packet.duration * packet.time_base) if packet.duration else .1
                    total += max(.01, delay) if delay > 0 else .1
                    ends.append(total)
    except (av.error.FFmpegError, ValueError, OSError):
        return ()
    return tuple(ends) if len(ends) > 1 else ()


def gif_period(path):
    try:
        ends = _ends(_revision(path))
    except OSError:
        return None
    return ends[-1] if ends else None


class GifReader:
    def __init__(self, path):
        revision = _revision(path)
        self.ends = _ends(revision)
        self.duration = self.ends[-1] if self.ends else 0.
        self.source = Image.open(revision[0], formats=["GIF"])
        self.frames = OrderedDict()

    def close(self):
        self.source.close()
        self.frames.clear()

    def at(self, t, limit=0):
        index = 0
        if self.duration:
            index = min(len(self.ends)-1, bisect_right(self.ends, max(0., t) % self.duration))
        if index in self.frames:
            self.frames.move_to_end(index)
            return self.frames[index]
        try:
            self.source.seek(index)
        except EOFError as exc:
            raise EngineError("无法解码 GIF 图片帧") from exc
        image = self.source.convert("RGBA")
        result = QImage(image.tobytes(),image.width,image.height,image.width*4,
                        QImage.Format.Format_RGBA8888).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        self.frames[index] = result
        while len(self.frames)>1 and sum(frame.sizeInBytes() for frame in self.frames.values()) > 32*1024**2:
            self.frames.popitem(last=False)
        return result
