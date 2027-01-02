"""Encode recoverable, independently editable recording tracks using PyAV."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Iterable

import av
import numpy as np

from ._clock import TICKS, Timeline
from .beauty import FaceTracker, beautify
from ._native import AudioSample, VideoSample
from .model import CaptureConfig, CaptureError

# Keep a readable fragmented file as recording progresses. FFmpeg replaces the
# fragments with a conventional index on a clean stop, without recoding frames.
_MUX = {"movflags": "hybrid_fragmented+frag_keyframe+default_base_moof",
        "frag_duration": "1000000", "flush_packets": "1"}


def fit_rect(source: tuple[int, int], canvas: tuple[int, int]) -> tuple[int, int, int, int]:
    """Same even-pixel content rect for resized WGC frames and pointer samples."""
    sw, sh = source
    w, h = canvas
    scale = min(w / sw, h / sh)
    fw, fh = min(w, max(2, round(sw * scale / 2) * 2)), min(h, max(2, round(sh * scale / 2) * 2))
    return ((w - fw) // 2) & ~1, ((h - fh) // 2) & ~1, fw, fh


def camera_rgb(frame: VideoSample, mirror: bool, beauty: float, whitening: float = 0., *,
               tracker=None) -> np.ndarray:
    """Camera-only adjustments, shared by the preview and recorded camera master."""
    import cv2
    code = cv2.COLOR_YUV2RGB_NV12 if frame.format == "nv12" else cv2.COLOR_BGRA2RGB
    rgb = cv2.cvtColor(frame.pixels, code)
    if mirror:
        rgb = cv2.flip(rgb, 1)
    return beautify(rgb, beauty, whitening, tracker=tracker)


def _choices(config: CaptureConfig) -> Iterable[tuple[str, dict]]:
    if config.codec == "prores":
        yield "prores_ks", {"profile": "2", "vendor": "apl0"}
        return
    codec = config.codec
    qp = {"standard": 22, "lossless": 0}.get(config.quality, 17)
    if config.quality == "lossless" and not config.bitrate:
        # Keep the requested transformed samples lossless instead of pretending
        # that a manufacturer's QP 0 alone implies its lossless mode.
        if codec == "h264":
            yield "libx264", {"preset": "ultrafast", "tune": "zerolatency", "qp": "0"}
        else:
            yield "libx265", {"preset": "ultrafast", "tune": "zerolatency",
                              "x265-params": "lossless=1:log-level=error:pools=4"}
        return
    opts = {"preset": "p3", "tune": "ll", "bf": "0", "rc-lookahead": "0"}
    opts.update({"rc": "vbr"} if config.bitrate else {"rc": "constqp", "qp": str(qp)})
    yield codec + "_nvenc", opts
    yield codec + "_qsv", ({"preset": "veryfast"} if config.bitrate else
                           {"preset": "veryfast", "global_quality": str(qp)})
    yield codec + "_amf", ({"quality": "speed"} if config.bitrate else
                           {"quality": "speed", "rc": "cqp", "qp_i": str(qp), "qp_p": str(qp)})
    options = {"preset": "ultrafast", "tune": "zerolatency"}
    if not config.bitrate:
        options["crf"] = str(qp)
    if codec == "hevc":
        options["x265-params"] = "log-level=error:pools=4"
    yield ("libx264" if codec == "h264" else "libx265"), options


class _TrackWriter:
    def __init__(self, path: Path):
        self.path = path
        self.file = path.open("x+b")
        self.mux = None
        self.stream = None

    def _write(self, frame):
        for packet in self.stream.encode(frame):
            self.mux.mux(packet)

    def _reset(self):
        if self.mux is not None:
            try:
                self.mux.close()
            except av.FFmpegError:
                pass
            self.mux = None
        self.file.seek(0)
        self.file.truncate(0)

    def close(self):
        if self.file.closed:
            return
        try:
            if self.mux is not None:
                try:
                    self._write(None)
                finally:
                    self.mux.close()
                    self.mux = None
        finally:
            self.stream = None
            self.file.close()


class VideoWriter(_TrackWriter):
    def __init__(self, path: Path, width: int, height: int, config: CaptureConfig,
                 *, camera: bool = False, overlay: bool = False):
        super().__init__(path)
        self.size = config.output_size(width, height)
        self.fps = config.fps
        self.camera = camera
        self.overlay = overlay
        self.latest_rgb = None
        self.request_rgb = False
        self.face_tracker = FaceTracker() if camera else None
        self.config = config
        self.count = 0
        self.duplicates = 0
        self.dropped = 0
        self.time_base = Fraction(1, self.fps)
        self.format = "yuv422p10le" if config.codec == "prores" else "yuv420p"
        self.converter = av.video.reformatter.VideoReformatter()
        self.last = None
        self.encoder = ""
        errors = []
        try:
            for name, options in _choices(config):
                if name not in av.codecs_available:
                    continue
                try:
                    self.mux = av.open(self.file, "w", format=path.suffix[1:], options=_MUX.copy())
                    stream = self.mux.add_stream(name, rate=self.fps, options=options)
                    stream.width, stream.height = self.size
                    stream.pix_fmt = self.format
                    codec = stream.codec_context
                    codec.time_base = self.time_base
                    codec.gop_size = self.fps
                    codec.max_b_frames = 0
                    codec.colorspace = codec.color_primaries = codec.color_trc = 1  # BT.709
                    codec.color_range = 1  # limited-range YUV
                    if config.bitrate and config.codec != "prores":
                        stream.bit_rate = int(config.bitrate)
                    if config.codec == "hevc":
                        codec.codec_tag = "hvc1"
                    # Probe the encoder now, but defer the mux header until
                    # the first real packet. A failed sibling input can cancel
                    # startup before any frame exists. FFmpeg's hybrid MOV
                    # trailer cannot finalize an empty fragment index.
                    codec.open()
                    self.encoder, self.stream = name, stream
                    break
                except (av.FFmpegError, ValueError, RuntimeError) as e:
                    errors.append(f"{name}: {e}")
                    self._reset()
            if not self.encoder:
                raise CaptureError("无法启动视频编码器。\n" + "\n".join(errors))
        except BaseException:
            self.file.close()
            raise

    def close(self):
        try:
            super().close()
        finally:
            # The editor may retain the Recorder for metadata. Do not keep a
            # live encoder, the last video frame or a scaler thread pool with it.
            self.last = None
            self.latest_rgb = None
            self.face_tracker = None
            self.converter = None

    def prepare(self, sample: VideoSample) -> av.VideoFrame:
        mode = sample.format
        pixels = sample.pixels
        effects = self.camera and not self.overlay and (self.config.camera_mirror or self.config.camera_beauty
                                   or self.config.camera_whitening)
        if effects or self.request_rgb:
            rgb = camera_rgb(sample, self.config.camera_mirror if self.camera else False,
                             self.config.camera_beauty if self.camera else 0.,
                             self.config.camera_whitening if self.camera else 0.,
                             tracker=self.face_tracker)
            if self.request_rgb:
                self.latest_rgb = rgb
                self.request_rgb = False
            if effects:
                pixels, mode = rgb, "rgb24"
        frame = av.VideoFrame.from_numpy_buffer(pixels, format=mode)
        x, y, fw, fh = fit_rect((sample.width, sample.height), self.size)
        frame = self.converter.reformat(frame, width=fw, height=fh, format=self.format,
                                        dst_colorspace="ITU709", threads=4)
        if (fw, fh) == self.size:
            return frame
        # A moving or resized window keeps its aspect ratio. New borders are
        # neutral, never uninitialized pixels from the previous captured image.
        boxed = av.VideoFrame(*self.size, self.format)
        wide = self.format == "yuv422p10le"
        for i, (src, dst) in enumerate(zip(frame.planes, boxed.planes)):
            tx = x // 2 if i else x
            ty = y // 2 if i and not wide else y
            dtype = np.uint16 if wide else np.uint8
            pixels = np.frombuffer(dst, dtype).reshape(dst.height, -1)
            pixels[:] = (128 if i else 16) * (4 if wide else 1)
            pixels[ty:ty+src.height, tx:tx+src.width] = np.frombuffer(
                src, dtype).reshape(src.height, -1)[:, :src.width]
        return boxed

    def advance(self, target: int, sample: VideoSample | None):
        """Advance to a wall-clock frame count, never speeding up a slow machine."""
        if target <= self.count:
            return
        if self.last is None and sample is None:
            raise CaptureError("没有收到首帧。")
        # If rendering has fallen well behind, bridge an interval with one
        # longer-held frame rather than accumulating an unbounded encode queue.
        if target - self.count > max(4, self.fps // 4) and self.last is not None:
            skipped = target - self.count - 2
            self.dropped += skipped
            self.count += skipped
        while self.count < target:
            if sample is not None and (self.last is None or self.count + 1 == target):
                self.last = self.prepare(sample)
                sample = None
            else:
                self.duplicates += 1
            self.last.time_base = self.time_base
            self.last.pts = self.count
            self._write(self.last)
            self.count += 1


def peak(samples: np.ndarray) -> float:
    if not samples.size:
        return 0.
    return float(np.clip(np.max(np.abs(samples)), 0., 1.))


class AudioWriter(_TrackWriter):
    """AAC with timestamp-aware silence and pause cuts, independent per endpoint."""
    def __init__(self, path: Path, rate: int, channels: int):
        super().__init__(path)
        self.rate = rate
        self.channels = channels
        self.layout = "stereo" if channels == 2 else "mono"
        self.count = 0
        self.time_base = Fraction(1, rate)
        self.discontinuities = 0
        self._wall_offset = None
        self.silence = np.zeros((4096, channels), np.float32)
        try:
            # Delay moov until the first AAC packet has supplied its negative
            # DTS. Otherwise hybrid fragmentation forgets the 1024-frame edit
            # list and shifts every microphone / loopback clip by ~21 ms.
            options = dict(_MUX, movflags=_MUX["movflags"] + "+delay_moov")
            self.mux = av.open(self.file, "w", format="ipod", options=options)
            self.stream = self.mux.add_stream("aac", rate=rate)
            self.stream.layout = self.layout
            self.stream.bit_rate = 192000 if channels == 2 else 128000
            self.stream.codec_context.open()
        except BaseException:
            self.file.close()
            raise

    def _append(self, samples: np.ndarray):
        if samples.size:
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples.T),
                                                format="fltp", layout=self.layout)
            frame.pts = self.count
            frame.time_base = self.time_base
            frame.sample_rate = self.rate
            self._write(frame)
            self.count += len(samples)

    def pad(self, target: int):
        while target > self.count:
            self._append(self.silence[:min(len(self.silence), target - self.count)])

    def consume(self, sample: AudioSample, clock: Timeline, subscriber=None):
        if sample.discontinuity:
            self.discontinuities += 1
        last = sample.ticks + round(len(sample.samples) * TICKS / self.rate)
        for a, b, start in clock.slices(sample.ticks, last):
            pos = round(start * self.rate / TICKS)
            # Every active interval uses one QPC-to-stream offset. A resume
            # is a hard seam, even when both edges fit in a single packet.
            seam = self._wall_offset != a - start
            self._wall_offset = a - start
            i = round((a - sample.ticks) * self.rate / TICKS)
            j = round((b - sample.ticks) * self.rate / TICKS)
            # WASAPI timestamps can jitter by a few samples. Correct gaps and
            # long-term drift without introducing tiny edits in every packet.
            if seam or abs(pos - self.count) > self.rate // 500 or sample.discontinuity:
                self.pad(pos)
                i += max(0, self.count - pos)
            if j > i:
                data = sample.samples[i:j]
                np.nan_to_num(data, copy=False)
                clipped = np.clip(data, -1., 1.)
                self._append(clipped)
                if subscriber is not None:
                    subscriber.offer(self.rate, clipped)

