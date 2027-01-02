"""Self-contained preview and original-quality export segments.

Each block starts on its own keyframe. Committed segments survive cancellation.
Only verified video packet streams are reused. Audio always comes from the live
sample clock, including the sound of a clip edited after preview preparation.
"""
from __future__ import annotations

import logging
import math
import time
import os
from contextlib import ExitStack, closing, contextmanager
from fractions import Fraction
from pathlib import Path
from tempfile import mkstemp

import av
import cv2

from .audio import AudioMix, CLOCK, RATE
from .cache_store import Cache, Profile, lease, _block_sizes, _safe
from .errors import EngineError, ExportCancelled, check_cancel
from .export import _AudioWriter, _encode_frame, _streams
from .media import VideoReader, image_as_array
from .output import interval
from .render import Renderer
from .style import resolved_style
from .sync import intervals
from . import timeline_preview

_LOG = logging.getLogger(__name__)


class _UnusableBlock(Exception):
    pass


def preview_spec(project):
    if timeline_preview.enabled(project):
        return timeline_preview.dimensions(project)
    w, h = max(1, int(project.get("width", 1920))), max(1, int(project.get("height", 1080)))
    settings = project.get("_cache") or {}
    edge = max(2, min(1920, int(settings.get("preview_edge", 960))))
    fps = max(1., min(60., float(settings.get("preview_fps", 30))))
    unit = edge / max(w, h)
    return (max(2, round(w * unit / 2) * 2), max(2, round(h * unit / 2) * 2),
            max(1., min(fps, float(project.get("fps", 30)))))


def _preview_profile(project, width, height, fps):
    w, h, f = preview_spec(project)
    if not timeline_preview.enabled(project):
        w, h, f = int(width or w), int(height or h), float(fps or f)
    if w < 2 or h < 2 or w > 8192 or h > 8192 or w % 2 or h % 2 or not 1 <= f <= 240:
        raise EngineError("预览尺寸需要偶数宽高和有效帧率。")
    rate = Fraction(str(f)).limit_denominator(100_000)
    return Profile("preview", w, h, rate, "h264", "medium", False, *interval(project))


def preview_blocks(project, ranges=None, *, width=None, height=None, fps=None):
    """Precise frame-grid boundaries for idle scheduling at any project rate."""
    if project.get("duration", 0) <= 0:
        return []
    if timeline_preview.enabled(project):
        request=timeline_preview.frames(ranges,project["duration"])
        return [(part.begin,part.end) for part in timeline_preview.splits(project,request)]
    profile = _preview_profile(project, width, height, fps)
    return [(part.begin, part.end) for part in profile.blocks(ranges)]


def preview_ranges(project, *, width=None, height=None, fps=None, cancel=None):
    """Coalesced time ranges whose visual dependencies still match the project."""
    cache = Cache(project)
    if not cache.enabled or project.get("duration", 0) <= 0:
        return []
    folder = cache.folder("preview")
    if not folder.is_dir():
        return []
    result = []
    profile = _preview_profile(project, width, height, fps)
    if timeline_preview.enabled(project):
        return timeline_preview.spans(timeline_preview.ready(cache,profile,project,cancel),profile.end)
    cache.snapshot_assets()
    for part in profile.blocks():
        try:
            if not cache.valid(cache.path(project, profile, part)):
                continue
        except EngineError:
            continue
        if result and abs(result[-1][1] - part.begin) < 1e-7:
            result[-1] = result[-1][0], part.end
        else:
            result.append((part.begin, part.end))
    return result


def beauty_sections(project, profile):
    """Protect camera tracking across cuts and the outgoing camera transition."""
    result = []
    tail, previous, fps = 0., None, float(profile.fps)
    for clip in project.get("clips", ()):
        if not clip.get("camera") or clip.get("hidden") or not clip.get("enabled", True):
            continue
        style = resolved_style(project, clip)
        if not style["camera_visible"]:
            tail = 0.
            continue
        for start, stop, source, scale in intervals(clip, "camera"):
            if style.get("camera_beauty", 0) > 0 or style.get("camera_whitening", 0) > 0:
                tail = stop + .36
            end = min(stop, tail)
            if start >= end:
                continue
            first = max(0, math.floor((start - profile.start) * fps))
            last = min(profile.total, math.ceil((end - profile.start) * fps))
            if first >= last:
                continue
            if (previous and previous[0] == clip["camera"] and source + scale / fps >= previous[1]
                    and source <= previous[2] + .3):
                first = min(first, previous[3])
            if result and first <= result[-1][1]:
                first = result.pop()[0]
            result.append((first, last))
            previous = clip["camera"], source, source + (end - start) * scale, last
    return result


def export_sections(cache, project, profile, cancel=None):
    """Yield exact-frame parts with validated checkpoint prefixes and protected spans."""
    folder = cache.folder("export")
    candidates = {}
    if _safe(folder):
        for _, path, _, match in _block_sizes(folder):
            check_cancel(cancel)
            begin, end = (int(match.group(i)) for i in (1, 2))
            candidates.setdefault(begin, {}).setdefault(end, set()).add(path)

    def pieces(first, last):
        while first < last:
            check_cancel(cancel)
            stop = min(last, (first // profile.step + 1) * profile.step)
            whole = profile.block(first, stop-first)
            ends = candidates.get(round(whole.begin * 1e6), {})
            selected = whole
            for end in sorted(ends, reverse=True):
                if end > round(whole.end * 1e6):
                    continue
                final = round((end / 1e6 - profile.start) * float(profile.fps))
                if not first < final <= stop:
                    continue
                part = profile.block(first, final-first)
                path = cache.path(project, profile, part)
                if path not in ends[end]:
                    continue
                with lease(path):
                    if cache.valid(path, cancel=cancel):
                        selected = part
                        break
            yield selected, True
            first += selected.count

    cursor = 0
    for first, last in beauty_sections(project, profile):
        yield from pieces(cursor, first)
        yield profile.block(first, last - first), False
        cursor = last
    yield from pieces(cursor, profile.total)


def _encode_block(temporary, renderer, profile, part, progress, cancel):
    folder, video, _ = _streams(temporary, profile.codec, profile.quality, profile.width,
                                profile.height, profile.fps, False, profile.hardware,
                                segmented=True, preview=profile.kind == "preview")
    with folder:
        converter = av.video.reformatter.VideoReformatter()
        for i in range(part.count):
            check_cancel(cancel)
            stamp = profile.start + float((part.first + i) / profile.fps)
            _encode_frame(folder, video, renderer, converter, stamp, profile.width,
                          profile.height, i, profile.fps)
            if progress and progress(i + 1) is True and profile.kind == "export":
                part = profile.block(part.first, i + 1)
                break
        for packet in video.encode(None):
            check_cancel(cancel)
            folder.mux(packet)
    with av.open(str(temporary), mode="r") as finished:
        track = finished.streams.video[0]
        if track.frames != part.count or track.width != profile.width or track.height != profile.height:
            raise _UnusableBlock("片段帧数或输出尺寸与预期不符。")
        first = next(finished.demux(track), None)
        if first is None or not first.is_keyframe:
            raise _UnusableBlock("片段没有独立的首个关键帧。")
    return part


@contextmanager
def _block(cache, renderer, profile, part, progress, cancel, *, reusable=True):
    check_cancel(cancel)
    target = cache.path(renderer.project, profile, part)
    with lease(target):
        if reusable and cache.valid(target, touch=True, cancel=cancel):
            yield target, True
            return
    fd, name = mkstemp(dir=target.parent, prefix=".dogsc-", suffix=".part.mp4")
    os.close(fd)
    temporary = Path(name)
    try:
        encoded = _encode_block(temporary, renderer, profile, part, progress, cancel)
        check_cancel(cancel)
        if target != cache.path(renderer.project, profile, part):
            raise EngineError("准备期间素材发生了变化，请重新开始。")
        if not reusable:
            yield temporary, False
        elif encoded is not None and encoded.count < part.count:
            # The foreground export recomputes this key against its own snapshot.
            cache.commit(temporary, cache.path(renderer.project, profile, encoded), cancel=cancel)
            raise ExportCancelled()
        elif cache.commit(temporary, target, cancel=cancel):
            with lease(target):
                yield target, False
        elif profile.kind == "export":
            # No space for persistence. This block still feeds the final movie.
            yield temporary, False
        else:
            raise EngineError("可用空间或预览缓存容量不足，请清理缓存或增加容量。")
    finally:
        temporary.unlink(missing_ok=True)


def prepare_preview(project, ranges=None, *, width=None, height=None, fps=None,
                    progress=None, cancel=None, block_ready=None, block_started=None, scan=True):
    """Prepare only the independent blocks intersecting the selected intervals."""
    check_cancel(cancel)
    cache = Cache(project)
    profile = _preview_profile(project, width, height, fps)
    native=timeline_preview.enabled(project)
    if native:
        request=timeline_preview.frames(ranges,profile.end)
        present=timeline_preview.ready(cache,profile,project,cancel)
        parts=list(timeline_preview.splits(project,timeline_preview.subtract(request,present)))
    else:
        parts = list(profile.blocks(ranges))
    total = sum(part.count for part in parts)
    done = 0
    prepared = []
    if progress:
        progress(0.)
    try:
        cache.setup("preview")
        with Renderer(project) as renderer:
            for part in parts:
                check_cancel(cancel)
                if block_started:
                    block_started(part.begin,part.end)
                def advance(n):
                    if progress:
                        progress((done + n * .99) / total)
                with _block(cache, renderer, profile, part, advance, cancel) as (file,_):
                    if native:
                        timeline_preview.published(file)
                    done += part.count
                    prepared.append((part.begin, part.end))
                    if block_ready:
                        block_ready(part.begin, part.end)
                    if progress:
                        progress(done / total)
        if not parts and progress:
            progress(1.)
        if not scan:
            return prepared
        return preview_ranges(project, width=width, height=height, fps=fps, cancel=cancel)
    except EngineError:
        raise
    except (av.error.FFmpegError, OSError, ValueError, _UnusableBlock) as exc:
        raise EngineError(f"预览准备失败：{exc}") from exc


class PreviewPlayback:
    """Hold one compressed segment in RAM. No lock on evictable MP4 files."""
    def __init__(self, project):
        self.display_transfer = None
        self.cache = Cache(project)
        self.reader = self.path = None
        self.config = dict(project.get("_cache") or {})
        self.window = self.checked = None
        self.refresh = 0.
        self.exists = False
        self.index = -1
        self.catalog_stamp = None
        self.pieces = {}

    def close(self):
        if self.reader is not None:
            self.reader.close()
        self.reader = self.path = None

    def _piece(self, project, profile, idx, now):
        # A timeline cache can contain a partial clip, and matching ranges
        # for unrelated revisions. Index filenames only, then validate every
        # candidate against the slice in the currently displayed document.
        folder = self.cache.folder("preview")
        stamp = (profile, folder.stat().st_mtime_ns)
        if stamp != self.catalog_stamp:
            self.pieces.clear()
            for piece in timeline_preview.catalog(self.cache, profile):
                for a,b in piece.visible:
                    for second in range(a // timeline_preview.RATE, (b - 1) // timeline_preview.RATE + 1):
                        self.pieces.setdefault(second, []).append((a,b,piece))
            self.catalog_stamp = stamp
            self.window = None
        if self.window is None or idx < self.index or now >= self.refresh:
            self.cache.snapshot_assets()
            self.checked = None
            self.refresh = now + .5
        self.index = idx
        self.window = profile
        for a,b,piece in self.pieces.get(idx // timeline_preview.RATE, ()):
            if not a <= idx < b or self.cache.path(project,profile,piece.part) != piece.path:
                continue
            if self.checked != piece.path:
                if not self.cache.valid(piece.path, touch=True):
                    continue
                self.checked = piece.path
            return piece
        return None

    def frame(self, project, t, width, height, fps):
        if not self.cache.enabled:
            return None
        try:
            profile = _preview_profile(project, width, height, fps)
            t = max(0., min(float(t), profile.end))
            idx = min(profile.total - 1, math.floor(t * float(profile.fps) + 1e-8))
            now = time.monotonic()
            if timeline_preview.enabled(project):
                piece = self._piece(project,profile,idx,now)
                if piece is None:
                    self.close()
                    return None
                frame = self._decode(profile,piece.part,piece.path,idx)
                if frame is not None and (profile.width,profile.height) != (width,height):
                    mode = cv2.INTER_AREA if profile.width > width else cv2.INTER_LINEAR
                    frame = cv2.resize(frame,(width,height),interpolation=mode)
                return frame
            part = profile.block(idx // profile.step * profile.step)
            window = profile, part
            if self.window != window or idx < self.index or now >= self.refresh:
                # Verify on block changes and seeks. While playing inside a block
                # use its immutable in-memory copy and hash live project edits,
                # without re-opening several source and checksum files per frame.
                self.cache.snapshot_assets()
                self.window, self.checked = window, None
                self.refresh = now + .5
                self.exists = self.cache.folder("preview").is_dir()
            self.index = idx
            if not self.exists:
                self.close()
                return None
            path = self.cache.path(project, profile, part)
            if self.checked != path:
                self.checked = path
                self.hit = self.cache.valid(path, touch=True)
            if not self.hit:
                self.close()
                return None
            return self._decode(profile,part,path,idx)
        except (av.error.FFmpegError, OSError, EngineError, ValueError, cv2.error):
            self.close()
            return None

    def _decode(self, profile, part, path, idx):
        if self.path != path:
            self.close()
            self.reader = VideoReader(path, in_memory=True)
            self.reader.display_transfer=self.display_transfer
            self.path = path
        frame = self.reader.at(float((idx - part.first) / profile.fps))
        if frame.size().toTuple() != (profile.width, profile.height):
            self.close()
            return None
        return cv2.cvtColor(image_as_array(frame), cv2.COLOR_BGRA2BGR)


def _join(container, video, source, track, profile, part, writer, cancel):
    """Retime packet PTS from a new GOP onto the global integer frame grid."""
    seen = 0
    base = track.start_time or 0
    for packet in source.demux(track):
        if packet.pts is None or not packet.size:
            continue
        check_cancel(cancel)
        pts = round((packet.pts - base) * packet.time_base * profile.fps)
        dts = round((packet.dts - base) * packet.time_base * profile.fps) if packet.dts is not None else pts
        if pts != seen or pts != dts or not (seen or packet.is_keyframe):
            raise _UnusableBlock("片段时间戳需要连续重编码。")
        index = part.first + seen
        packet.stream = video
        packet.time_base = 1 / profile.fps
        packet.pts, packet.dts, packet.duration = index, index, 1
        container.mux(packet)
        seen += 1
        if writer:
            while writer.written < round((index + 1) * RATE / profile.fps):
                if not writer.step():
                    break
    if seen != part.count:
        raise _UnusableBlock("缓存关键帧数量与预期不符。")


def write_cached(project, path, start, end, width, height, rate, codec, quality, progress,
                 cancel, hardware, cache_progress):
    """Return False to transparently fall back to continuous encoding."""
    cache = Cache(project)
    if not cache.enabled or codec == "aac":
        return False
    profile = Profile("export", width, height, rate, codec, quality, bool(hardware), start, end)
    check_cancel(cancel)
    if beauty_sections(project, profile) == [(0, profile.total)]:
        return False
    try:
        cache.setup("export")
        mix = AudioMix(project, start, end, cancel)
        total, hits = profile.total, 0
        with ExitStack() as stack:
            renderer = stack.enter_context(Renderer(project))
            container = stack.enter_context(av.open(str(path), mode="w", format="mp4",
                                             options={"movflags": "+faststart",
                                                      "video_track_timescale": "90000"}))
            video = writer = expected = None
            for part, reusable in export_sections(cache, project, profile, cancel):
                def advance(n):
                    if progress:
                        progress(.985 * (part.first + .99 * n) / total)
                with _block(cache, renderer, profile, part, advance, cancel, reusable=reusable) as (piece, hit):
                    with av.open(str(piece), mode="r") as source:
                        track = source.streams.video[0]
                        if track.frames != part.count or track.width != width or track.height != height:
                            raise _UnusableBlock("缓存的帧数或尺寸已经变化。")
                        metadata = (track.codec_context.name, track.codec_context.extradata)
                        if expected is None:
                            # Remux the exact source parameters. Some decoders
                            # (notably libdav1d) have no encoder of the same name.
                            video = container.add_stream_from_template(track, opaque=True)
                            expected = metadata
                            if mix.audible:
                                audio = container.add_stream("aac", rate=RATE)
                                audio.layout = "stereo"
                                audio.bit_rate = 192_000
                                audio.codec_context.time_base = CLOCK
                                blocks = stack.enter_context(closing(mix.blocks()))
                                writer = _AudioWriter(container, audio, blocks)
                            container.start_encoding()
                        elif expected != metadata:
                            raise _UnusableBlock("编码器参数变化，无法直接拼接。")
                        _join(container, video, source, track, profile, part, writer, cancel)
                    if hit:
                        hits += part.count
                    if cache_progress:
                        cache_progress(hits / total)
                    if progress:
                        progress(.985 * (part.first + part.count) / total)
            if writer:
                while writer.step():
                    check_cancel(cancel)
                writer.finish()
        # The public destination still does not exist. Verify the complete
        # container before the caller makes the final atomic rename.
        with av.open(str(path), mode="r") as movie:
            track = movie.streams.video[0]
            if track.frames != total or abs(track.duration * track.time_base - total / rate) > 1 / 1000:
                raise _UnusableBlock("缓存拼接的总时长有偏差。")
        return True
    except ExportCancelled:
        raise
    except (_UnusableBlock, av.error.FFmpegError, OSError, ValueError, IndexError) as exc:
        _LOG.warning("Cache unavailable, retrying continuous encode: %s", exc)
        if cache_progress:
            cache_progress(0.)
        return False

