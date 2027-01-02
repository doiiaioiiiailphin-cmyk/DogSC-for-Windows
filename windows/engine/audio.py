"""Sample-clock based mixing for editor monitors and MP4/M4A export.

Each trimmed segment owns a decoder and (when retimed) its own atempo filter.
A speed change can therefore never leave the following 1× segment in a stale
filter graph. A bounded sweep over the audible tracks avoids a full-length
uncompressed array for long screen recordings.
"""
from __future__ import annotations

import math
import threading
import wave
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import chain
from pathlib import Path

import av
import numpy as np

from .errors import EngineError, check_cancel
from . import interaction
from .media import MediaPool, media_origin, open_local
from .output import destination, interval
from .style import resolved_style
from .attachments import linked_effects, soundtrack
from .sync import intervals

RATE = 48_000
CLOCK = Fraction(1, RATE)
BLOCK = 4096
_profiles = OrderedDict()
_profile_lock = threading.Lock()


@dataclass(frozen=True)
class _Span:
    path: str
    first: int        # Output sample index relative to the exported range
    stop: int         # Exclusive
    source: float     # Source media time at first, including trim and speed
    rate: float
    volume: float
    clip_begin: int   # Uncropped timeline bounds for fades
    clip_end: int
    fade_in: int
    fade_out: int
    loop_samples: int = 0
    duck: tuple[tuple[int, int], ...] = ()
    role: str = ""
    group: str = ""
    source_samples: int = 0
    calibration: float = 0.


def _duck_windows(speech, first, stop, fade_in, fade_out):
    """RecorderCore uses caption times and audible voiceovers as speech cues."""
    windows = []
    ramp = RATE // 4
    for start, end in speech:
        a = max(first + fade_in, start - ramp)
        b = min(stop - fade_out, end + ramp)
        if b - a <= 2 * ramp:
            continue
        if windows and a <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], b))
        else:
            windows.append((a, b))
    return tuple(windows)


def _plan(project, begin, end):
    checked: dict[str, tuple[bool, int]] = {}
    result: list[_Span] = []
    size = round((end - begin) * RATE)
    speech = sorted((round((item["start"] - begin) * RATE),
                     round((item["start"] + item["duration"] - begin) * RATE))
                    for item in project.get("effects", ())
                    if not item.get("hidden") and item.get("enabled", True)
                    and (item.get("type") == "subtitle" or
                         (item.get("type") == "audio" and (item.get("audio_kind") or item.get("kind")) == "voiceover"
                          and not item.get("muted") and item.get("volume", 1) > 0)))

    def add(item, path, volume, *, explicit=False, offset=0.0, domain=None, fading=None,
            role="", group=""):
        if not path or volume <= 0 or item.get("muted") or item.get("hidden") or not item.get("enabled", True):
            return
        if domain and (item.get("sync") or {}).get(domain):
            for a, b, origin, velocity in intervals(item, domain):
                segment = item | {"in": origin, "speed": velocity, "start": a, "duration": b - a}
                add(segment, path, volume, explicit=explicit, fading=item, role=role, group=group)
            return
        path = str(path)
        if Path(path).suffix.lower() in MediaPool.STILL:
            return
        speed = float(item.get("speed", 1))
        if speed == 0:
            return
        if not math.isfinite(speed) or not 1/100 <= speed <= 100.000001:
            raise EngineError(f"素材的音频倍速超出范围：{speed:g}")
        start = float(item.get("start", 0))
        duration = float(item["duration"])
        left = round((start - begin) * RATE)
        right = round((start + duration - begin) * RATE)
        first, stop = max(0, left), min(size, right)
        if first >= stop:
            return
        if path not in checked:
            with open_local(path) as media:
                stream = next(iter(media.streams.audio), None)
                duration = (float(stream.duration * stream.time_base)
                            if stream and stream.duration and stream.time_base else (media.duration or 0) / av.time_base)
                checked[path] = bool(stream), max(0, round(duration * RATE))
        has_audio, loop_samples = checked[path]
        if not has_audio:
            if explicit:
                raise EngineError(f"指定的声音素材没有音轨：{path}")
            return
        src = float(item.get("in", 0)) + (first - left) / RATE * speed + offset
        if fading:
            left = round((fading["start"] - begin) * RATE)
            right = round((fading["start"] + fading["duration"] - begin) * RATE)
        fade_in, fade_out = (max(0, round(float(item.get(k + "_audio", item.get(k, 0))) * RATE))
                             for k in ("fade_in", "fade_out"))
        windows = ()
        if item.get("duck") and (item.get("audio_kind") or item.get("kind")) != "voiceover":
            windows = _duck_windows(speech, left, right, fade_in, fade_out)
        origin = item.get("video_origin") or {}
        if origin.get("isRecordingSound"):
            group = str(origin.get("group") or "")
            role = "mic" if origin.get("microphone") else "system"
        elif origin.get("normalizesAsVoice") or item.get("audio_kind", item.get("kind")) == "voiceover":
            role = "voice"
        result.append(_Span(
            path, first, stop, src, speed, min(volume, 27.0), left, right,
            fade_in, fade_out, loop_samples if item.get("loop") else 0, windows,
            role, group, loop_samples,
        ))

    for index, clip in enumerate(project.get("clips", [])):
        group = f"clip-{index}"
        style = resolved_style(project, clip)
        if "audio_parts" in clip:
            for part in linked_effects(clip, style):
                add(part, part["path"], part["volume"], explicit=True)
            continue
        bed = soundtrack(clip, style)
        if bed:
            add(bed, bed["path"], bed["volume"], explicit=True)
            continue
        gain = float(clip.get("volume", 1)) * float(style["volume"])
        offsets = clip.get("offsets") or {}
        if not style["system_muted"]:
            system = clip.get("system_audio")
            domain = "system_audio" if system or "system_audio" in offsets else "path"
            add(clip, system or clip.get("path"), gain * float(style["system_volume"]),
                explicit=bool(system), offset=float(offsets.get(domain, 0)), domain=domain,
                role="" if clip.get("inserted_id") else "system", group=group)
        if not style["mic_muted"]:
            add(clip, clip.get("microphone"), gain * float(style["mic_volume"]),
                explicit=True, offset=float(offsets.get("microphone", 0)), domain="microphone",
                role="mic", group=group)
        if clip.get("camera") != clip.get("path"):
            add(clip, clip.get("camera"), gain * float(style["camera_volume"]),
                offset=float(offsets.get("camera", 0)), domain="camera")
    for fx in project.get("effects", []):
        if "audio_parts" in fx and fx.get("type") in ("video", "motion", "image"):
            for part in linked_effects(fx):
                add(part, part["path"], part["volume"], explicit=True)
        elif bed := soundtrack(fx):
            add(bed, bed["path"], bed["volume"], explicit=True)
        elif fx.get("type") in ("audio", "video", "motion"):
            add(fx, fx.get("path"), float(fx.get("volume", 1)), explicit=fx["type"] == "audio")
    return sorted(result, key=lambda span: span.first)


def _zeros(count: int) -> Iterator[np.ndarray]:
    while count > 0:
        n = min(count, BLOCK)
        yield np.zeros((2, n), np.float32)
        count -= n


def _decode(span: _Span, cancel) -> Iterator[np.ndarray]:
    # The encoder and monitor both consume planar stereo at exactly 48 kHz.
    # Respect stream PTS (including silent holes and encoder delay) before time
    # stretching. Reusing frame counts here drifts on long 44.1 kHz captures.
    source_first = round(span.source * RATE)
    source_end = source_first + round((span.stop - span.first) * span.rate)
    if not span.loop_samples:
        yield from _slice(span.path, source_first, source_end, cancel)
        return
    while source_first < source_end:
        check_cancel(cancel)
        local = source_first % span.loop_samples
        count = min(span.loop_samples - local, source_end - source_first)
        yield from _slice(span.path, local, local + count, cancel)
        source_first += count


def _slice(path, source_first, source_end, cancel):
    cursor = source_first
    with open_local(path) as media:
        stream = media.streams.audio[0]
        origin = media_origin(media, stream)
        converter = av.AudioResampler(format="fltp", layout="stereo", rate=RATE)
        if source_first > RATE * .25:
            tick = math.floor((origin + source_first / RATE - 0.2) / float(stream.time_base))
            try:
                media.seek(tick, stream=stream, backward=True, any_frame=False)
            except (av.error.FFmpegError, ValueError, OSError):
                # Some packet streams don't have an index and must be scanned.
                pass
        for decoded in chain(media.decode(stream), (None,)):
            check_cancel(cancel)
            for frame in converter.resample(decoded):
                stamp = cursor if frame.pts is None else round((frame.time - origin) * RATE)
                if abs(stamp - cursor) <= 1:
                    stamp = cursor
                if stamp > cursor:
                    gap = min(stamp, source_end) - cursor
                    yield from _zeros(gap)
                    cursor += gap
                if cursor >= source_end:
                    return
                skip = max(0, cursor - stamp)
                take = min(frame.samples - skip, source_end - cursor)
                if take > 0:
                    yield frame.to_ndarray()[:, skip:skip + take]
                    cursor += take
                if cursor >= source_end:
                    return
    yield from _zeros(source_end - cursor)


def _stretched(samples, speed):
    """FFmpeg tempo filters preserve pitch, splitting extreme ratios into stages."""
    if abs(speed - 1) < 1e-10:
        yield from samples
        return
    graph = av.filter.Graph()
    source = graph.add_abuffer(sample_rate=RATE, format="fltp", layout="stereo", time_base=CLOCK)
    node = source
    stages = max(1, math.ceil(abs(math.log2(speed))))
    for _ in range(stages):
        tempo = graph.add("atempo", f"{speed ** (1 / stages):.12g}")
        node.link_to(tempo)
        node = tempo
    planar = graph.add("aformat", "sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo")
    sink = graph.add("abuffersink")
    node.link_to(planar)
    planar.link_to(sink)
    graph.configure()
    pts = 0
    # Explicitly flush through silence. Tiny selections and final phonemes
    # should reach the overlap-add windows before the enclosing span ends.
    for block in chain(samples, _zeros(4096), (None,)):
        frame = None
        if block is not None:
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(block),
                                               format="fltp", layout="stereo")
            frame.sample_rate, frame.time_base, frame.pts = RATE, CLOCK, pts
            pts += frame.samples
        source.push(frame)
        while True:
            try:
                yield sink.pull().to_ndarray()
            except (av.error.BlockingIOError, av.error.EOFError):
                break


def _source_profile(span, cancel):
    from .loudness import Meter
    info = Path(span.path).stat()
    system = span.role == "system"
    key = span.path, info.st_ino, info.st_size, info.st_mtime_ns, system
    with _profile_lock:
        if key in _profiles:
            _profiles.move_to_end(key)
            return _profiles[key]
    meter = Meter()
    for samples in _slice(span.path, 0, span.source_samples, cancel):
        meter.feed(samples)
    profile = meter.calibration(system)
    with _profile_lock:
        _profiles[key] = profile
        if len(_profiles) > 256:
            _profiles.popitem(last=False)
    return profile


def _calibrate(spans, cancel):
    """A recording's digital audio is lifted only when its microphone is absent."""
    profiles, voices = {}, {}
    for s in spans:
        check_cancel(cancel)
        if not s.role:
            continue
        key = s.path, s.role
        if key not in profiles:
            profiles[key] = _source_profile(s, cancel)
        if s.role == "mic" and s.group and profiles[key][1]:
            voices.setdefault(s.group, []).append((s.clip_begin, s.clip_end))
    result = []
    for s in spans:
        if not s.role:
            result.append(s)
            continue
        gain = profiles[s.path, s.role][0]
        under_voice = s.role == "system" and any(
            a < s.clip_end and b > s.clip_begin for a, b in voices.get(s.group, ()))
        result.append(replace(s, calibration=gain, volume=s.volume / gain if under_voice else s.volume))
    return result


class _Track:
    def __init__(self, span, cancel):
        self.span = span
        self.decoder = _decode(span, cancel)
        samples = self.decoder
        if span.calibration:
            from .loudness import SourceProcessor
            processor = SourceProcessor(span.calibration)
            samples = (processor.process(block) for block in self.decoder)
        self.samples = _stretched(samples, span.rate)
        self.pending = np.empty((2, 0), np.float32)
        self.duck_index = 0

    def close(self):
        self.samples.close()
        self.decoder.close()

    def mix(self, output, pos):
        s = self.span
        begin = max(pos, s.first)
        end = min(pos + output.shape[1], s.stop)
        if end <= begin:
            return
        while begin < end:
            if self.pending.size == 0:
                self.pending = next(self.samples, None)
                if self.pending is None:
                    self.pending = np.zeros((2, end - begin), np.float32)
                elif not self.pending.size:
                    continue
            count = min(end - begin, self.pending.shape[1])
            samples = self.pending[:, :count] * s.volume
            if s.fade_in and begin < s.clip_begin + s.fade_in:
                samples *= np.minimum(1, (np.arange(count) + begin - s.clip_begin) / s.fade_in)
            if s.fade_out and begin + count >= s.clip_end - s.fade_out:
                samples *= np.minimum(1, (s.clip_end - begin - np.arange(count) - 1) / s.fade_out)
            while self.duck_index < len(s.duck):
                a, b = s.duck[self.duck_index]
                if a >= begin + count:
                    break
                lo, hi = max(a, begin), min(b, begin + count)
                if hi > lo:
                    t = np.arange(lo, hi)
                    weight = np.minimum(1., np.minimum(t - a, b - t) / (RATE / 4))
                    samples[:, lo - begin:hi - begin] *= 1 - .7 * weight
                if b > begin + count:
                    break
                self.duck_index += 1
            output[:, begin - pos:begin - pos + count] += samples
            begin += count
            self.pending = self.pending[:, count:]


class AudioMix:
    def __init__(self, project, start, end, cancel=None):
        self.count = max(1, round((end - start) * RATE))
        self.cancel = cancel
        self.spans = _plan(project, start, end)
        self.cues = interaction.plan(project, start, end, cancel)
        self.audible = bool(self.spans or self.cues)
        self.match = resolved_style(project)["match_loudness"] and self.audible
        self._calibrated = False

    def _blocks(self):
        active: list[_Track] = []
        index = cue_index = 0
        try:
            for pos in range(0, self.count, BLOCK):
                check_cancel(self.cancel)
                count = min(BLOCK, self.count - pos)
                block = np.zeros((2, count), np.float32)
                while index < len(self.spans) and self.spans[index].first < pos + count:
                    active.append(_Track(self.spans[index], self.cancel))
                    index += 1
                for track in tuple(active):
                    track.mix(block, pos)
                    if track.span.stop <= pos + count:
                        track.close()
                        active.remove(track)
                if self.cues:
                    cue_index = interaction.mix(self.cues, cue_index, block, pos)
                yield block
        finally:
            for track in active:
                track.close()

    def _match_gain(self):
        from .loudness import Meter
        if not self._calibrated:
            self.spans = _calibrate(self.spans, self.cancel)
            self._calibrated = True
        meter = Meter()
        for block in self._blocks():
            meter.feed(block)
        return meter.finish()

    def blocks(self):
        gain = self._match_gain() if self.match else 1.0
        with closing(self._blocks()) as blocks:
            for block in blocks:
                if gain != 1.0:
                    block *= gain
                np.clip(block, -1.0, 1.0, out=block)
                yield block


def build_audio(project: dict, path: Path, start: float = 0, end: float | None = None,
                cancel: Callable[[], bool] | None = None) -> None:
    """Write a sample-aligned stereo PCM16 WAV, including silent ranges."""
    try:
        start, end = interval(project, start, end)
        with destination(path, cancel) as temporary:
            mix = AudioMix(project, start, end, cancel)
            if mix.count * 4 > 0xFFFFFFFF - 36:
                raise EngineError("试听音频超过 WAV 容量，请缩短试听区间。")
            with wave.open(str(temporary), "wb") as writer, closing(mix.blocks()) as blocks:
                writer.setparams((2, 2, RATE, mix.count, "NONE", "not compressed"))
                for block in blocks:
                    samples = np.rint(block.T * 32767.0).astype("<i2")
                    writer.writeframesraw(samples.tobytes())
    except EngineError:
        raise
    except (ValueError, TypeError, KeyError, wave.Error, av.error.FFmpegError) as exc:
        raise EngineError(f"音频混合失败：{exc}") from exc

