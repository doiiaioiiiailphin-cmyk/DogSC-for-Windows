"""MP4/M4A writer shared by full-programme and selected-range export."""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from contextlib import ExitStack, closing
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from .audio import AudioMix, CLOCK, RATE
from .errors import EngineError, ExportCancelled, check_cancel
from .output import destination, interval, tick_count

_LOG = logging.getLogger(__name__)
_CODECS = {
    "av1": ("av1_nvenc", "libsvtav1"),
    "hevc": ("hevc_nvenc", "libx265"),
    "h264": ("h264_nvenc", "libx264"),
}
_FACTORS = {"low": .60, "medium": .80, "high": 1.0, "max": 1.50}


def video_bitrate(width: int, height: int, fps: float, codec="h264", quality="high") -> int:
    """RecorderCore.ExportEncodingPolicy anchors, including portrait canvases."""
    pixels = int(width) * int(height)
    anchors = ((1280 * 720, 5, 7.5), (1920 * 1080, 8, 12),
               (2560 * 1440, 16, 24), (3840 * 2160, 40, 55))
    last_size, last_rate = 0, 0.0
    for size, f30, f60 in anchors:
        if fps <= 30:
            rate = f30 * fps / 30
        elif fps >= 60:
            rate = f60 * fps / 60
        else:
            rate = f30 + (f60 - f30) * ((fps - 30) / 30)
        if pixels <= size:
            mbps = last_rate + (pixels - last_size) / (size - last_size) * (rate - last_rate)
            break
        last_size, last_rate = size, rate
    else:
        mbps = last_rate * pixels / last_size
    factor = _FACTORS[quality] * {"hevc": .75, "av1": .70}.get(codec, 1.0)
    return max(250000, round(mbps * 1_000_000 * factor))


def _video_stream(container, name, codec, quality, width, height, fps, *, segmented=False, preview=False):
    stream = container.add_stream(name, rate=fps)
    stream.width, stream.height = width, height
    stream.pix_fmt = "yuv420p"
    stream.bit_rate = video_bitrate(width, height, float(fps), codec, quality)
    ctx = stream.codec_context
    ctx.gop_size = round(2 * float(fps))
    ctx.time_base = 1 / fps
    ctx.framerate = fps
    # SDR limited-range BT.709 tags match the RGB→YUV conversion below.
    ctx.color_range = 1
    ctx.colorspace = 1
    ctx.color_primaries = 1
    ctx.color_trc = 1
    if codec == "hevc":
        ctx.codec_tag = "hvc1"
    if name.endswith("_nvenc"):
        stream.options = {"preset": "p5", "rc": "vbr", "tune": "hq",
                          "spatial-aq": "1", "aq-strength": "8"}
    elif name == "libsvtav1":
        stream.options = {"preset": "8", "svtav1-params": "lp=4"}
    elif name == "libx265":
        stream.options = {"preset": "fast", "x265-params": "log-level=error:pools=4:open-gop=0"}
    else:
        stream.options = {"preset": "fast", "threads": "4"}
    if segmented:
        # All cached clips start with an independently decodable frame. Keeping
        # PTS and DTS equal makes even a one-frame tail safe to concatenate.
        ctx.max_b_frames = 0
    if preview and name == "libx264":
        stream.options = {"preset": "veryfast", "threads": "4", "tune": "zerolatency"}
    # Match DirectExportPipeline.videoInput. NVENC otherwise selects H.264
    # Main on some drivers even for UHD delivery. Keep the preview independent.
    if not preview and codec in ("h264", "hevc"):
        stream.options = {**stream.options, "profile": "high" if codec == "h264" else "main"}
    return stream


def _streams(path, codec, quality, width, height, fps, sound, use_hardware,
             *, segmented=False, preview=False):
    names = _CODECS.get(codec, (None,))
    if not use_hardware:
        names = names[-1:]
    last = None
    for name in names:
        container = None
        try:
            container = av.open(str(path), "w", format="ipod" if codec == "aac" else "mp4",
                                options={"movflags": "+faststart", "video_track_timescale": "90000"})
            container.metadata["encoder"] = "DogSC Windows"
            video = _video_stream(container, name, codec, quality, width, height, fps,
                                  segmented=segmented, preview=preview) if name else None
            audio = None
            if sound:
                audio = container.add_stream("aac", rate=RATE)
                audio.layout = "stereo"
                audio.bit_rate = 192_000
                audio.codec_context.time_base = CLOCK
            # Probe this actual size/profile. Presence in av.codecs_available
            # does not imply an NVENC-capable device (or free encoding slot).
            container.start_encoding()
            _LOG.info("Export codec %s, audio=%s", name, sound)
            return container, video, audio
        except (av.error.FFmpegError, ValueError, OSError) as exc:
            last = exc
            _LOG.info("Encoder not usable %s: %s", name, exc)
            if container is not None:
                try:
                    container.close()
                except (av.error.FFmpegError, ValueError, OSError):
                    pass
    raise EngineError(f"无法初始化 {codec.upper()} 编码器，请检查分辨率或切换格式：{last}") from last


class _AudioWriter:
    def __init__(self, container, stream, blocks):
        self.container, self.stream, self.blocks = container, stream, blocks
        self.written = 0

    def step(self):
        block = next(self.blocks, None)
        if block is None:
            return False
        af = av.AudioFrame.from_ndarray(block, format="fltp", layout="stereo")
        af.sample_rate, af.pts, af.time_base = RATE, self.written, CLOCK
        for packet in self.stream.encode(af):
            self.container.mux(packet)
        self.written += af.samples
        return True

    def finish(self):
        for packet in self.stream.encode(None):
            self.container.mux(packet)


def _encode_frame(container, video, renderer, converter, stamp, width, height, index, rate):
    bgr = renderer.render(stamp, width, height)
    if (not isinstance(bgr, np.ndarray) or bgr.shape != (height, width, 3)
            or bgr.dtype != np.uint8):
        raise EngineError(f"第 {index + 1} 帧的渲染格式无效。")
    rgb = av.VideoFrame.from_numpy_buffer(bgr, format="bgr24")
    frame = converter.reformat(rgb, format="yuv420p", dst_colorspace="ITU709",
                               dst_color_range="MPEG", threads=4)
    frame.pts, frame.time_base = index, 1 / rate
    for packet in video.encode(frame):
        container.mux(packet)


def _write(project, path, start, end, width, height, rate, codec, quality, progress,
           cancel, hardware):
    from .render import Renderer

    check_cancel(cancel)
    duration = end - start
    mix = AudioMix(project, start, end, cancel)
    if codec == "aac" and not mix.audible:
        raise EngineError("所选时间范围没有可用的声音轨道。")
    container, video, audio = _streams(path, codec, quality, width, height, rate,
                                       mix.audible, hardware)
    with ExitStack() as stack:
        stack.enter_context(container)
        writer = None
        if audio:
            blocks = stack.enter_context(closing(mix.blocks()))
            writer = _AudioWriter(container, audio, blocks)
        if video:
            renderer = stack.enter_context(closing(Renderer(project)))
            count = max(1, tick_count(duration, float(rate)))
            converter = av.video.reformatter.VideoReformatter()
            for index in range(count):
                check_cancel(cancel)
                stamp = start + float(index / rate)
                _encode_frame(container, video, renderer, converter, stamp,
                              width, height, index, rate)
                if writer:
                    while writer.written < min(mix.count, round((index + 1) * RATE / rate)):
                        if not writer.step():
                            break
                if progress:
                    progress((index + 1) / count * .985)
            for packet in video.encode(None):
                check_cancel(cancel)
                container.mux(packet)
        if writer:
            while writer.step():
                check_cancel(cancel)
                if progress and not video:
                    progress(writer.written / mix.count * .985)
            writer.finish()
        check_cancel(cancel)


def export_video(project: dict, path: Path, *, width: int, height: int, fps: float,
                 codec: str, quality: str, start: float = 0, end: float | None = None,
                 progress: Callable[[float], None] | None = None,
                 cancel: Callable[[], bool] | None = None,
                 cache_progress: Callable[[float], None] | None = None,
                 on_encoded: Callable[[Path], None] | None = None) -> None:
    """Export atomically, trying hardware encoding before CPU fallback."""
    try:
        start, end = interval(project, start, end)
        codec, quality = codec.lower(), quality.lower()
        if codec not in (*_CODECS, "aac") or quality not in _FACTORS:
            raise EngineError(f"未知的输出格式或质量：{codec} / {quality}")
        if codec != "aac":
            if not (2 <= width <= 8192 and 2 <= height <= 8192
                    and width % 2 == height % 2 == 0):
                raise EngineError("请使用 2 到 8192 范围内的偶数宽高。")
            if not math.isfinite(fps) or not 1 <= fps <= 240:
                raise EngineError("请选择 1 到 240 之间的帧率。")
        rate = Fraction(str(fps)).limit_denominator(100_000) if codec != "aac" else Fraction(30)
        if progress:
            progress(0.0)
        if cache_progress:
            cache_progress(0.0)
        with destination(path, cancel) as temporary:
            args = (project, temporary, start, end, int(width), int(height), rate, codec,
                    quality, progress, cancel, project.get("hardware_encoding", True))
            used = False
            if project.get("_cache") and codec != "aac":
                from .cache import write_cached
                used = write_cached(*args, cache_progress)
            if not used:
                _write(*args)
            # Let the editor cache only the closed, private output. Never read
            # back a user-editable published path or link it into the cache.
            if on_encoded is not None and codec != "aac":
                check_cancel(cancel)
                on_encoded(temporary)
        if progress:
            progress(1.0)
    except EngineError:
        raise
    except (av.error.FFmpegError, TypeError, KeyError, ValueError, OverflowError) as exc:
        raise EngineError(f"导出失败：{exc}") from exc

