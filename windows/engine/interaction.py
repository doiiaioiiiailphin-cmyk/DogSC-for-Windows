"""Sparse, deterministic non-musical interaction sounds from RecorderCore's event clock."""
from __future__ import annotations

import bisect
import json
import math
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import av
import numpy as np

from .errors import EngineError, check_cancel
from .geometry import clamp
from .keyboard import audible, audible_keys
from .media import local_file
from .style import resolved_style
from .sync import intervals

# Bank, frames per take, take count, channel count, optional accent frame.
_BANKS = {
    "felt": ("FeltKeys", 4392, 8, 1, None),
    "walnut": ("Walnut", 4800, 4, 2, None),
    "laptop": ("Laptop", 3816, 3, 2, None),
    "typewriter": ("Typewriter", 4728, 3, 2, None),
    "quiet": ("QuietSwitch", 3192, 2, 2, None),
    "crisp": ("CrispSwitch", 2736, 2, 2, None),
    "trackpad": ("Trackpad", 3600, 2, 2, None),
    "push": ("BassPush", 21502, 1, 2, 12363),
    "release": ("BassReturn", 15684, 1, 2, 6688),
}
_RATE = 24_000


def _legacy(push):
    """Original soft push/slide from MotionSoundPalette, used by legacy projects."""
    if push:
        duration, accent, peak = .606, .245, .225
        layers = [(0, .245, .075, 185, 590, .84, .72, -.11, 0),
                  (.021, .228, .061, 235, 970, .63*.52, .85, .14, 0),
                  (.105, .14, .064, 184, 85, .54*.8, 0, 0, 0),
                  (.174, .088, .057, 2400, 730, .19*.52, 1., 0, 0)]
    else:
        duration, accent, peak = .390, .120, .21
        layers = [(0, .120, .048, 380, 1630, .8, .89, -.24, .46),
                  (.028, .067, .038, 4200, 1860, .32*.52, .81, -.14, .33),
                  (.064, .055, .051, 485, 247, .45, .55, .11, 0)]
    seed = 0x1D0C5C
    out = np.zeros((int(duration * _RATE), 2))
    for start, attack, decay, low_hz, high_hz, level, noise, pan, travel in layers:
        first = int(start * _RATE)
        end = min(len(out), int((start + attack + decay * 7) * _RATE))
        phase = low = band = 0.
        for i in range(first, end):
            t = (i - first) / _RATE
            a = min(1., t / attack)
            u = min(1., t/(attack+decay)) if noise else 1 - math.exp(-t/(attack+.013))
            freq = (low_hz + (high_hz - low_hz) * u) * .91
            if noise:
                seed = (seed * 1664525 + 1013904223) & 0xffffffff
                white = seed / 0xffffffff * 2 - 1
                g = math.tan(math.pi * freq / _RATE)
                v = (band + g * (white - low)) / (1 + g * (g + noise))
                band = 2*v - band
                low += 2*g*v
                signal = v * math.sqrt(noise/g)
            else:
                phase += 2 * math.pi * freq / _RATE
                signal = math.sin(phase)
            value = signal * level * a*a*(3 - 2*a) * math.exp(-max(0., t-attack) / decay)
            p = pan + travel * u
            out[i, 0] += value * (1-p)
            out[i, 1] += value * (1+p)
    floor_l = floor_r = 0.
    for i in range(len(out)):
        floor_l += .011 * (out[i, 0] - floor_l)
        floor_r += .011 * (out[i, 1] - floor_r)
        fade = min(1., (len(out)-1-i) / (.018*_RATE))
        out[i, 0] = (out[i, 0] - floor_l) * fade
        out[i, 1] = (out[i, 1] - floor_r) * fade
    return np.rint(out * peak * 32767 / max(.0001, np.max(np.abs(out)))).astype("<i2"), round(accent * _RATE)


def _convert(raw):
    data = np.ascontiguousarray(raw.T, np.float32) / 32768
    frame = av.AudioFrame.from_ndarray(data, format="fltp", layout="stereo")
    frame.sample_rate = _RATE
    resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
    blocks = resampler.resample(frame) + resampler.resample(None)
    return np.concatenate([f.to_ndarray() for f in blocks], axis=1)


@lru_cache(maxsize=12)
def _bank(voice):
    if voice in ("original-push", "original-release"):
        raw, accent = _legacy(voice == "original-push")
        return [(_convert(raw), accent)]
    if voice not in _BANKS:
        raise EngineError(f"未知的交互音效 {voice}")
    name, frames, count, channels, centre = _BANKS[voice]
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2] / "dogsc"))
    folder = base / "Resources" / "Support" / "Soundtrack"
    path = (folder if channels == 1 else folder / "Interaction") / f"{name}.pcm"
    try:
        raw = np.frombuffer(path.read_bytes(), dtype="<i2").reshape((count, frames, channels))
    except (ValueError, OSError) as exc:
        raise EngineError(f"缺少或损坏的交互音效 {path.name}") from exc
    output = []
    for take in raw:
        if channels == 1:
            take = np.repeat(take, 2, axis=1)
        accent = centre if centre is not None else int(np.argmax(np.abs(take.astype(np.int32)))) // 2
        output.append((_convert(take), accent))
    return output


def _recorded(path, cancel):
    result = []
    with local_file(path).open(encoding="utf-8-sig") as events:
        for i, line in enumerate(events, 1):
            if i % 512 == 1:
                check_cancel(cancel)
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                stamp = float(item["time"])
            except (TypeError, KeyError, ValueError) as exc:
                raise EngineError(f"无法读取交互轨道 {path} 第 {i} 行") from exc
            if not math.isfinite(stamp):
                continue
            if item.get("keyboardActivity") == "typing":
                result.append((stamp, "typing"))
            elif item.get("kind") in ("leftClick", "rightClick", "click", "down"):
                result.append((stamp, "click"))
    return sorted(result)


def _gestures(project):
    candidates = []

    def movement(t, duration, delta):
        length = min(duration, project["duration"] - t)
        if t < 0 or length < .1 or abs(delta) < .11 or abs(delta) / length < .085:
            return
        level = min(1., .38 + abs(delta)) * min(1., 1.25 / length)
        candidates.append((t + length * .5, level, "push" if delta > 0 else "release"))

    for kind in ("zoom", "tilt"):
        effects = sorted((e for e in project.get("effects", ()) if e.get("type") == kind
                          and e.get("target") != "video" and not e.get("hidden") and e.get("enabled", True)),
                         key=lambda e: e["start"])
        prev_end, prev_scale = -1., 1.
        for fx in effects:
            start, length = fx["start"], fx["duration"]
            enter = max(0., fx.get("transition", .6 if kind == "zoom" else .5))
            leave = max(0., fx.get("exit_transition", enter))
            pace = fx.get("pace", "hold")
            if enter + leave > length:
                enter, leave = enter * length / (enter + leave), leave * length / (enter + leave)
            scale = max(.01, fx.get("scale", 2. if kind == "zoom" else 1.))
            source = prev_scale if abs(start - prev_end) < .001 else 1.
            delta = math.log(scale / source)
            if kind == "tilt":
                tilt = math.hypot(fx.get("pitch", 0), fx.get("yaw", -18))
                delta = max(abs(delta), max(tilt, abs(fx.get("roll", 0))) / 42)
            if pace == "pull":
                enter = 0. if start <= 1e-6 else min(.45, length / 6)
                leave = length - enter
            if pace == "push":
                enter = max(0., length - leave)
            movement(start, enter, delta)
            movement(start + length - leave, leave, -math.log(scale) if kind == "zoom" else -delta)
            prev_end, prev_scale = start + length, scale if leave < .001 else 1.
    result = []
    for cue in sorted(candidates):
        if result and cue[0] - result[-1][0] < .48:
            if result[-1][1] < cue[1]:
                result[-1] = cue
        else:
            result.append(cue)
    return result


@dataclass(frozen=True)
class Cue:
    start: int
    samples: np.ndarray
    level: float

    @property
    def end(self):
        return self.start + self.samples.shape[1]


def plan(project, begin, end, cancel=None):
    style = resolved_style(project)
    cues = []

    def add(t, voice, gain):
        if gain <= 0 or t < begin - 1. or t > end + 1.:
            return
        takes = _bank(voice)
        phase = round(t * 1000) * .61803398875 % 1
        pcm, lead = takes[int(phase * len(takes))]
        origin = 2 * (round(t * _RATE) - lead) - round(begin * 48000)
        if origin + pcm.shape[1] > 0 and origin < round((end - begin) * 48000):
            cues.append(Cue(origin, pcm, gain))

    if style.get("motion_sounds"):
        for t, level, direction in _gestures(project):
            check_cancel(cancel)
            name = ("original-" if style.get("motion_sound") == "original" else "") + direction
            add(t, name, level * clamp(style.get("motion_volume", .55)))
    if style.get("click_sounds") or style.get("typing_sounds"):
        tracks = {}
        key_spans = audible_keys(project)
        last_click = -math.inf
        for item in project.get("clips", ()):
            check_cancel(cancel)
            path = item.get("pointer")
            if not path or item.get("hidden") or item.get("speed", 1) <= 0:
                continue
            if path not in tracks:
                tracks[path] = _recorded(path, cancel)
            events = tracks[path]
            for a, b, source, rate in intervals(item, "pointer"):
                i = bisect.bisect_left(events, (source,))
                while i < len(events):
                    stamp, family = events[i]
                    i += 1
                    t = a + (stamp - source) / rate
                    if t >= b - 1e-10:
                        break
                    if family == "click" and style.get("click_sounds") and t - last_click >= .115:
                        level = .30 / .52 if t - last_click < .36 else 1.
                        add(t, style.get("click_sound", "quiet"), level * clamp(style.get("click_volume", .4)))
                        last_click = t
                    if family == "typing" and style.get("typing_sounds") and audible(key_spans, t):
                        voice = style.get("typing_sound", "walnut")
                        level = .69 if voice == "felt" else .87 + .26 * (round(t*1000) * .41421356237 % 1)
                        add(t, voice, level * clamp(style.get("typing_volume", .45)))
    return sorted(cues, key=lambda c: c.start)


def mix(cues, index, output, first):
    """Accumulate PCM tails in float. The index belongs to one sweep, not the project."""
    end = first + output.shape[1]
    while index < len(cues) and cues[index].end <= first:
        index += 1
    for n in range(index, len(cues)):
        cue = cues[n]
        if cue.start >= end:
            break
        a, b = max(first, cue.start), min(end, cue.end)
        if b > a:
            output[:, a-first:b-first] += cue.samples[:, a-cue.start:b-cue.start] * cue.level
    return index
