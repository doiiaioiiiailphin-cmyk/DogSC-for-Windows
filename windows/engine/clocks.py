"""Inspect auxiliary track clocks without decoding pixels or opening a device."""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .media import MediaPool, media_origin, open_local


@dataclass(frozen=True)
class TrackRange:
    # start and end use file PTS. Readers expose seconds relative to origin.
    start: float = 0.
    end: float = math.inf
    origin: float = 0.
    transition: float | None = None


def camera_transition(times, end, stop):
    """Match CameraClockAnalysis. A short file alone never implies drift.

    times traverses presentation timestamps backwards from the last frame.
    An exact 30 Hz tail must be corroborated by 60+ seconds of preceding
    ~29.97 Hz capture. Reject ordinary VFR, gaps and accidental truncations.
    """
    stamps = iter(times)
    boundary = next(stamps, None)
    if boundary is None or not 0 < end - boundary < .1:
        return None
    for earlier in stamps:
        interval = boundary - earlier
        if not 0 < interval < .08:
            return None
        frames = round(interval * 30)
        if frames in (1, 2) and abs(interval - frames / 30) <= 2 / 90000:
            boundary = earlier
            continue
        tail = end - boundary
        drift = (stop - end) / tail
        if tail < 150 or not .0008 <= drift <= .0013:
            return None
        rates, start = [], earlier
        for _ in range(12):
            last = start
            for _ in range(300):
                sample = next(stamps, None)
                if sample is None:
                    break
                if sample >= last:
                    return None
                last = sample
            else:
                rates.append((start - last) / 10 - 1)
                start = last
                continue
            break
        if (len(rates) >= 6 and sum(abs(r - drift) <= .00025 for r in rates) * 4 >= len(rates) * 3
                and abs(statistics.median(rates) - drift) * tail < .10):
            return boundary
        return None
    return None


def stream_range(container, stream, stop=None):
    origin = media_origin(container, stream)
    start = float(stream.start_time * stream.time_base) if stream.start_time is not None else origin
    duration = (float(stream.duration * stream.time_base)
                if stream.duration else (container.duration or 0) / 1_000_000)
    end = start + duration if duration > 0 else math.inf
    transition = None
    if (stream.type == "video" and stop is not None and .2 <= stop - end <= min(10, duration * .0013)
            and not stream.codec_context.has_b_frames):
        # Packet index timestamps are DTS. Only use a complete index without
        # reordering. Never infer a calibration from sparse keyframe entries.
        entries = getattr(stream, "index_entries", ())
        if stream.frames and len(entries) == stream.frames:
            tick = float(stream.time_base)
            times = (entries[i].timestamp * tick for i in range(len(entries) - 1, -1, -1))
            transition = camera_transition(times, end, stop)
    return TrackRange(max(0., start), end, origin, transition)


@lru_cache(maxsize=512)
def _range(path, size, modified, role, stop):
    with open_local(path) as file:
        if role == "camera":
            stream = next((s for s in file.streams.video if not int(s.disposition) & 1024), None)
        else:
            stream = next(iter(file.streams.audio), None)
        return stream_range(file, stream, stop) if stream is not None else TrackRange()


def track_range(clip, role, *, path=None):
    """Primary embedded audio shares the video origin; auxiliary tracks do not."""
    path = path or clip.get(role)
    if not path or role not in ("camera", "microphone", "system_audio"):
        return TrackRange()
    path = Path(path)
    if path.suffix.lower() in MediaPool.STILL:
        return TrackRange()
    ref = (clip.get("sync") or {}).get(role) or {}
    # Measure independently of manual points. Removing a legacy calibration
    # must restore the clock immediately, including on an already open stream.
    stop = None if ref.get("sourceTimeScale") else ref.get("sourceEndTime")
    try:
        stat = path.stat()
    except OSError:
        # The media decoder reports missing files when they are actually used.
        return TrackRange()
    return _range(str(path), stat.st_size, stat.st_mtime_ns, role, stop)

