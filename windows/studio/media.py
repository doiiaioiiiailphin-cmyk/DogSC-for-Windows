"""Metadata and bounded media reads shared by the library and timeline."""

from __future__ import annotations
from pathlib import Path
from functools import lru_cache
from collections import OrderedDict
from threading import Lock
import math
import av
import numpy as np
from .document import new_clip, new_project

VIDEO = {".mkv", ".mov", ".mp4", ".avi", ".webm", ".m4v", ".mts", ".ts", ".wmv", ".flv", ".mpeg", ".mpg"}
AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aiff"}
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".avif", ".heic"}
PROJECT = {".dogscproject", ".json"}
MOTION = {".html",".htm",".dmhtml"}
MEDIA_FILTER = "媒体文件 (" + " ".join("*" + e for e in sorted(VIDEO | IMAGE | AUDIO | MOTION)) + ")"
OPEN_FILTER = (
    "录制工程或媒体 (project.json *.dogscproject *.json "
    + " ".join("*" + e for e in sorted(VIDEO | IMAGE))
    + ");;所有文件 (*)"
)


def kind(path):
    ext = Path(path).suffix.lower()
    if ext in AUDIO:
        return "audio"
    if ext in IMAGE:
        return "image"
    if ext in PROJECT:
        return "project"
    if ext in MOTION:
        return "animation"
    return "video"


# The main thread must be able to size a paused canvas or check idle work
# without opening a movie. Retain just the oriented dimensions from successful
# metadata requests. A later probe of the same name replaces its observation.
_display_sizes = OrderedDict()
_display_lock = Lock()


def known_dimensions(path):
    if not path:
        return None
    with _display_lock:
        return _display_sizes.get(Path(path))


def probe(path):
    path = Path(path).resolve(strict=True)
    st = path.stat()
    info = dict(_probe(str(path), st.st_size, st.st_mtime_ns))
    if info.get("width") and info.get("height"):
        with _display_lock:
            _display_sizes[path] = (info["width"], info["height"])
            _display_sizes.move_to_end(path)
            while len(_display_sizes) > 512:
                _display_sizes.popitem(last=False)
    return info


@lru_cache(maxsize=512)
def _probe(path, size, timestamp):
    if Path(path).suffix.lower() == ".heic":
        from engine.heif import read_heic
        image = read_heic(path)
        return dict(path=path, duration=5., fps=30., width=image.width(), height=image.height(),
                    kind="image", has_audio=False, name=Path(path).name, size=size)
    if kind(path)=="animation":
        from motion.document import MotionDocument,read_local
        doc=MotionDocument.parse(read_local(Path(path)))
        return dict(path=path, duration=doc.duration or 3., fps=30., width=0,height=0,
                    kind="animation",has_audio=False,name=Path(path).name,size=size)
    with av.open(path, options={"protocol_whitelist": "file,crypto,data"}) as media:
        video = next((v for v in media.streams.video if not (int(v.disposition) & 1024)), None)
        audio = next(iter(media.streams.audio), None)
        if not video and not audio:
            raise ValueError("没有可读取的视频或声音轨道")
        stream = video or audio
        role = "image" if video and kind(path) == "image" else ("video" if video else "audio")
        length = (
            float(stream.duration * stream.time_base)
            if stream.duration and stream.time_base
            else float(media.duration or 0) / av.time_base
        )
        fps = 30.0
        width = height = 0
        if video:
            width, height = video.width, video.height
            fps = float(video.average_rate or video.guessed_rate or 30)
            if not math.isfinite(fps) or not (1 <= fps <= 480):
                fps = 30.0
            if role == "image":
                length = 5.0
            elif length <= 0 and video.frames:
                length = video.frames / fps
            try:
                first = next(media.decode(video))
            except StopIteration:
                raise ValueError("视频中没有可解码画面。") from None
            rotation = abs(int(getattr(first, "rotation", 0))) % 180
            if rotation == 90:
                width, height = height, width
        if not math.isfinite(length) or length <= 0:
            raise ValueError("未能识别素材时长。")
        return dict(
            path=path,
            duration=length,
            fps=fps,
            width=width,
            height=height,
            kind=role,
            has_audio=bool(audio),
            name=Path(path).name,
            size=size,
        )


def from_video(path):
    info = probe(path)
    if info["kind"] == "audio":
        raise ValueError("请先打开视频或录制项目，再将音频拖到配乐轨。")
    clip = new_clip(info["path"], info["duration"], has_audio=info["has_audio"])
    if info["kind"] == "image":
        clip.update(speed=0.0, muted=True)
    return new_project(
        Path(path).stem, [clip], info["width"], info["height"], info["fps"], assets=[info["path"]]
    )


def thumbnail(path, t=0.0, width=180, height=100):
    if Path(path).suffix.lower() == ".heic":
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
        from engine.heif import read_heic
        from engine.media import image_as_array
        image = read_heic(path)
        source_w = min(image.width(), max(1, round(image.height()*width/height)))
        source_h = min(image.height(), max(1, round(image.width()*height/width)))
        tile = image.copy((image.width()-source_w)//2, (image.height()-source_h)//2,
                          source_w, source_h)
        scaled = tile.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        scaled = scaled.convertToFormat(QImage.Format.Format_RGB32)
        return image_as_array(scaled)[:, :, :3].copy()
    with av.open(str(path), options={"protocol_whitelist": "file,crypto,data"}) as container:
        stream = container.streams.video[0]
        stream.thread_type = "SLICE"
        stream.codec_context.thread_count = 2
        offset = stream.start_time or 0
        if t > 0 and kind(path) != "image":
            try:
                container.seek(offset + int(t / stream.time_base), stream=stream, backward=True)
            except av.error.FFmpegError:
                pass
        frame = None
        for i, frame in enumerate(container.decode(stream)):
            if frame.pts is None or (frame.pts - offset) * stream.time_base >= t - 1 / 60 or i >= 120:
                break
        if frame is None:
            raise ValueError("此处没有画面")
        rotation = int(getattr(frame, "rotation", 0)) % 360
        rw, rh = (height, width) if rotation % 180 else (width, height)
        scale = max(rw / frame.width, rh / frame.height)
        data = frame.reformat(
            width=max(rw, round(frame.width * scale)),
            height=max(rh, round(frame.height * scale)),
            format="bgr24",
        ).to_ndarray()
        if rotation:
            data = np.rot90(data, k=rotation // 90)
        y = max(0, (data.shape[0] - height) // 2)
        x = max(0, (data.shape[1] - width) // 2)
        result=np.ascontiguousarray(data[y : y + height, x : x + width])
        if kind(path)=="video" and not frame.format.is_rgb:
            from .timeline_frames import display_rgb_array
            codec=stream.codec_context
            result=display_rgb_array(result,codec.color_trc,codec.color_primaries)
        return result


def waveform(path, duration, buckets=4096, cancel=lambda: False):
    out = np.zeros(buckets, dtype=np.float32)
    with av.open(str(path), options={"protocol_whitelist": "file,crypto,data"}) as f:
        if not f.streams.audio:
            return out
        stream = f.streams.audio[0]
        resample = av.AudioResampler(format="fltp", layout="mono", rate=8000)
        pos = 0
        for frame in f.decode(stream):
            if cancel():
                break
            for samples in resample.resample(frame):
                a = np.abs(samples.to_ndarray().reshape(-1))
                offsets = ((np.arange(len(a)) + pos) * (buckets / (8000 * duration))).astype(np.int32)
                np.maximum.at(out, np.clip(offsets, 0, buckets - 1), a)
                pos += len(a)
    return np.sqrt(out / max(0.02, out.max()))
