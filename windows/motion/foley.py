"""Short, local interaction sounds for DogSC's motion event protocol.

Port of SoundSynth.swift and MotionSoundPalette.swift (DogSC contributors,
MIT). Effects use the original onset clock, gesture layers and gain staging.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from math import cos, exp, isfinite, pi, sin, sqrt, tan
from pathlib import Path
from uuid import uuid4
import wave

import numpy as np

RATE = 48_000
PALETTE_RATE = 24_000
DEFAULT_VOLUME = .65
MAX_EVENTS = 256
MAX_SECONDS = 60.
DURATIONS = {
    "whoosh": .6, "swoosh_down": .6, "riser": 1.5, "hit": .5, "boom": 1.6,
    "click": .05, "tick": .05, "pop": .12, "ding": 1.2, "chime": 1.8,
    "shimmer": 1.4, "tone": .5, "glitch": .3,
}
# Each gesture is defined by cue lead, source duration and the peak after DC removal.
GESTURES = {
    "glyph": (.004, .120, .25), "press": (.006, .156, .28),
    "slide": (.120, .390, .21), "push": (.245, .606, .225),
    "dock": (.060, .247, .28), "erase": (.045, .221, .25),
    "reveal": (.095, .515, .19), "bridge": (.320, .930, .185),
}
FINISHES = {"soft": (.91, .52, .80), "clear": (1.12, 1., .62), "deep": (.72, .64, 1.18)}
PALETTE = {f"{g}.{f}": (g, f) for g in GESTURES for f in FINISHES}


def _layers(gesture, hit, edge, body):
    # Source onset, attack, decay, two resonances, gain, damping, pan and travel.
    e, b = edge, body
    if gesture == "glyph":
        return (
            (0, hit, .011, 2640, 910, e, .87, -.09),
            (.001, .003, .016, 710, 440, b),
            (.002, .002, .009, 1350, 1230, .26*e),
            (.023, .002, .007, 1770, 870, .28*e, .65, .14),
        )
    if gesture == "press":
        return (
            (0, hit, .016, 510, 288, b),
            (.003, .002, .009, 3170, 2200, .74*e, .63, -.08),
            (.005, .001, .012, 1240, 1080, .33*e),
            (.037, .003, .012, 885, 573, .26, 0, .08),
            (.037, .002, .006, 2160, 3050, .28*e, 1.),
        )
    if gesture == "slide":
        return (
            (0, hit, .048, 380, 1630, b, .89, -.24, .46),
            (.028, .067, .038, 4200, 1860, .32*e, .81, -.14, .33),
            (.064, .055, .051, 485, 247, .45, .55, .11),
        )
    if gesture == "push":
        return (
            (0, hit, .075, 185, 590, .84, .72, -.11),
            (.021, .228, .061, 235, 970, .63*e, .85, .14),
            (.105, .14, .064, 184, 85, .54*b),
            (.174, .088, .057, 2400, 730, .19*e, 1.),
        )
    if gesture == "dock":
        return (
            (0, .053, .008, 550, 1830, .48*e, .95, -.13),
            (hit-.004, .004, .028, 344, 183, b),
            (hit-.002, .002, .014, 980, 692, .38*e),
            (hit, .002, .009, 2580, 1095, .56*e, .7, .12),
            (hit+.024, .002, .016, 423, 304, .15),
        )
    if gesture == "erase":
        return (
            (0, hit, .017, 850, 3550, .82*e, .75, -.12, .21),
            (hit-.004, .005, .025, 1320, 211, b, .51, .13, -.23),
            (hit, .002, .013, 774, 255, .46*b),
            (hit+.014, .002, .009, 2420, 1020, .4*e, 1.1),
        )
    if gesture == "reveal":
        return (
            (0, hit, .061, 880, 2040, .52*e, .83, .16),
            (hit-.019, .021, .052, 385, 344, .8*b),
            (hit-.002, .006, .070, 710, 698, .46*e, 0, -.12),
            (hit, .005, .037, 1709, 1716, .13*e, 0, .16),
            (hit+.016, .031, .078, 578, 340, .19, .30, -.15),
        )
    if gesture == "bridge":
        return (
            (0, hit, .105, 298, 1870, .60*e, .66, -.2, .31),
            (.036, .300, .111, 215, 817, .82*b, .93, .14),
            (.232, .13, .121, 1230, 230, .53, .57, .27, -.34),
            (.197, .12, .105, 138, 96, .39*b),
        )
    raise ValueError("Unknown gesture")


@lru_cache(maxsize=len(PALETTE))
def _sample(name):
    """Generate one stereo 24 kHz gesture lazily. All consumers share immutable PCM."""
    gesture, finish = PALETTE[name]
    hit, seconds, peak = GESTURES[gesture]
    pitch, edge, body = FINISHES[finish]
    n = int(seconds * PALETTE_RATE)
    left, right = [0.] * n, [0.] * n
    seed = 0x1D0C5C

    def layer(start, attack, decay, f0, f1, level, noise=0., pan=0., travel=0.):
        nonlocal seed
        first = int(start * PALETTE_RATE)
        end = min(n, int((start + attack + 7 * decay) * PALETTE_RATE))
        low = band = phase = 0.
        f0, f1 = f0 * pitch, f1 * pitch
        for index in range(first, end):
            t = (index - first) / PALETTE_RATE
            a = min(1., t / attack)
            if noise:
                u = min(1., t / (attack + decay))
                seed = (1664525 * seed + 1013904223) & 0xFFFFFFFF
                white = 2 * (seed / 0xFFFFFFFF) - 1
                g = tan(pi * (f0 + (f1 - f0) * u) / PALETTE_RATE)
                v = (band + g * (white-low)) / (1 + g * (g+noise))
                band = 2 * v - band
                low += 2 * g * v
                signal = v * sqrt(noise / g)
            else:
                u = 1 - exp(-t / (attack + .013))
                phase += 2 * pi * (f0 + (f1 - f0) * u) / PALETTE_RATE
                signal = sin(phase)
            gain = level * (a*a*(3-2*a)) * exp(-max(0., t-attack) / decay)
            pos = pan + travel * u
            left[index] += signal * gain * (1-pos)
            right[index] += signal * gain * (1+pos)

    for recipe in _layers(gesture, hit, edge, body):
        layer(*recipe)
    for channel in (left, right):
        floor = 0.
        for index, amplitude in enumerate(channel):
            floor += .011 * (amplitude - floor)
            channel[index] = (amplitude - floor) * min(1., (n-1-index) / (.018*PALETTE_RATE))
    mix = np.array((left, right), dtype=np.float64)
    mix *= peak * 32767 / max(.0001, np.abs(mix).max())
    pcm = np.copysign(np.floor(np.abs(mix)+.5), mix).astype(np.int16)
    pcm.flags.writeable = False
    return pcm


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


@dataclass(frozen=True)
class _Event:
    kind: str
    at: float
    duration: float
    volume: float
    pan: float
    pitch: float | None
    rate: float

    @classmethod
    def parse(cls, values):
        if not isinstance(values, dict) or not isinstance(values.get("type"), str):
            raise ValueError("sound event needs a type")
        kind = values["type"]
        if kind not in DURATIONS and kind not in PALETTE:
            raise ValueError(f"Unknown sound type {kind}")

        def value(name, default=None):
            raw = values.get(name)
            return default if raw is None else _number(raw, name)

        at, duration = value("at", 0.), value("duration")
        volume, pan = value("volume", .8), value("pan", 0.)
        pitch, rate = value("pitch"), value("rate")
        if not 0 <= at <= MAX_SECONDS:
            raise ValueError("event 'at' must be between 0 and 60 seconds")
        if duration is not None and not 0 < duration <= MAX_SECONDS:
            raise ValueError("event 'duration' must be between 0 and 60 seconds")
        if pitch is not None and not 20 <= pitch <= 20000:
            raise ValueError("event 'pitch' must be between 20 and 20000 Hz")
        if kind in PALETTE:
            if pitch is not None or rate is not None and not .75 <= rate <= 1.25:
                raise ValueError("Use rate 0.75–1.25 instead of pitch for DogSC motion sounds.")
            natural = int(GESTURES[PALETTE[kind][0]][1] * PALETTE_RATE) / PALETTE_RATE / (rate or 1.)
            duration = min(natural, duration or natural)
        else:
            if rate is not None:
                raise ValueError("Only DogSC motion sounds use rate. For synthesis use duration or pitch.")
            duration = duration or DURATIONS[kind]
        return cls(kind, at, duration, min(max(volume, 0.), 1.5), min(max(pan, -1.), 1.), pitch, rate or 1.)


def _noise(seed, first, n):
    """SplitMix64 with explicit wraparound, indexed so chunk sizes never alter noise."""
    x = np.arange(first + 1, first + n + 1, dtype=np.uint64)
    x = x * np.uint64(0x9E3779B97F4A7C15) + np.uint64(seed)
    x = (x ^ (x >> 30)) * np.uint64(0xBF58476D1CE4E5B9)
    x = (x ^ (x >> 27)) * np.uint64(0x94D049BB133111EB)
    x ^= x >> 31
    return ((x >> 40).astype(np.float32) * (2. / 0xFFFFFF) - 1.).astype(np.float32)


def _voice(event, frames, seed, cancel):
    """Yield nonmusical, one-shot gesture audio in bounded blocks."""
    kind = event.kind
    fade = min(144, frames // 2)
    phase = low = band = 0.
    for offset in range(0, frames, 12000):
        if cancel():
            raise InterruptedError()
        n = min(12000, frames - offset)
        i = np.arange(offset, offset+n, dtype=np.float64)
        t = i / RATE
        x = i / max(frames - 1, 1)
        if kind in ("whoosh", "swoosh_down"):
            up = kind == "whoosh"
            centre = 300 + 4200*x*x if up else 4500 - 4100*x
            coeff = 2 * np.sin(pi * np.minimum(12000, centre) / RATE)
            out = np.empty(n, np.float32)
            for j, (f, noise) in enumerate(zip(coeff.tolist(), _noise(seed, offset, n).tolist())):
                low += f * band
                band += f * (noise - low - .5 * band)
                out[j] = band
            out *= .9 * np.sin(pi * x ** (.7 if up else .4))
        elif kind == "riser":
            sweep = (event.pitch or 180) * np.exp2(2.5*x)
            angle = phase + np.cumsum(2*pi*sweep/RATE)
            phase = angle[-1]
            out = (.5*np.sin(angle) + .2*np.sin(1.5*angle)) * x*x*.6 + _noise(seed, offset, n)*x**3*.25
        elif kind in ("hit", "boom", "pop"):
            base = event.pitch or {"boom": 55, "hit": 90, "pop": 500}[kind]
            rate, depth = (60, 1.8) if kind == "pop" else (30, 2.5)
            sweep = base * (1 + depth*np.exp(-t*rate))
            angle = phase + np.cumsum(2*pi*sweep/RATE)
            phase = angle[-1]
            out = np.sin(angle) * np.exp(-t*{"boom": 2.2, "hit": 7, "pop": 35}[kind])
            if kind != "pop":
                out += _noise(seed, offset, n)*np.exp(-t*60)*.5
        elif kind in ("click", "tick"):
            hz = event.pitch or (2200 if kind == "click" else 3500)
            out = np.sin(2*pi*hz*t)*np.exp(-t*180)*.8 + _noise(seed, offset, n)*np.exp(-t*400)*.3
        elif kind == "glitch":
            period = RATE // 900
            samples = i.astype(np.int64) // period
            held = _noise(seed, int(samples[0]), int(samples[-1]-samples[0]+1))
            gate = np.where((i // int(RATE*.03)) % 2 == 0, 1., .15)
            out = held[samples-samples[0]] * gate * (1-x)*.6
        else:
            # Legacy one-shot notification presets. No external samples.
            base = event.pitch or {"chime": 660, "shimmer": 1320}.get(kind, 880)
            resonances = [(1, 1, 3)]
            if kind != "tone":
                resonances += [(2.76, .45, 5), (5.4, .25, 8), (8.93, .12, 12)]
            pulses = {
                "chime": ((0, 1), (.12, 1.25), (.24, 1.5)),
                "shimmer": ((0, 1), (.07, 1.5), (.14, 2), (.21, 2.5), (.28, 3)),
            }.get(kind, ((0, 1),))
            out = np.zeros(n, dtype=np.float64)
            for start, multiplier in pulses:
                elapsed = np.maximum(0., (i-int(start*RATE)) / RATE)
                velocity = np.minimum(elapsed/.004, 1.) * .35 / sqrt(len(pulses))
                for ratio, weight, decay in resonances:
                    partial = np.sin(2*pi*base*multiplier*ratio*elapsed)
                    out += partial * weight * np.exp(-elapsed*decay*1.5/max(event.duration,.2))*velocity
        if fade:
            out *= np.minimum(1., np.minimum(i, frames-1-i) / fade)
        yield offset, out.astype(np.float32)


def _mix(events, count, cancel):
    mix = np.zeros((2, count), np.float32)
    for index, event in enumerate(events):
        if cancel():
            raise InterruptedError()
        start = int(event.at * RATE)
        n = min(int(max(event.duration, .01) * RATE), count-start)
        if n <= 0 or not event.volume:
            continue
        angle = (event.pan+1)*pi/4
        gain = np.array([[cos(angle)], [sin(angle)]], dtype=np.float32) * event.volume
        target = mix[:, start:start+n]
        if event.kind in PALETTE:
            pcm = _sample(event.kind).astype(np.float32)
            at = np.arange(n, dtype=np.float64) * (PALETTE_RATE*event.rate/RATE)
            base = np.minimum(at.astype(np.int64), pcm.shape[1]-1)
            next_index = np.minimum(base+1, pcm.shape[1]-1)
            a = pcm[:, base]
            vals = a + (pcm[:, next_index]-a) * (at - np.floor(at)).astype(np.float32)
            scale = np.float32(DEFAULT_VOLUME * sqrt(2) / .9 / 32768)
            tail = np.minimum(1., np.arange(n-1, -1, -1, dtype=np.float32) / 144)
            target += vals * scale * gain * tail
        else:
            seed = (index + 1) ^ int(event.at * 1000) ^ 0xD065C001
            for offset, mono in _voice(event, n, seed, cancel):
                target[:, offset:offset+len(mono)] += mono * gain
    np.tanh(mix * .9, out=mix)
    return mix


def _write_pcm(path, mix, cancel):
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, RATE, mix.shape[1], "NONE", ""))
        for start in range(0, mix.shape[1], RATE):
            if cancel():
                raise InterruptedError()
            block = np.rint(mix[:, start:start+RATE].T*32767).astype("<i2")
            output.writeframesraw(block.tobytes())


def _write_aac(path, mix, cancel):
    import av
    with av.open(str(path), "w", format="ipod", options={"movie_timescale": str(RATE)}) as output:
        stream = output.add_stream("aac", rate=RATE)
        stream.layout = "stereo"
        stream.bit_rate = 192000
        for start in range(0, mix.shape[1], 8192):
            if cancel():
                raise InterruptedError()
            block = np.ascontiguousarray(mix[:, start:start+8192])
            frame = av.AudioFrame.from_ndarray(block, format="fltp", layout="stereo")
            frame.sample_rate, frame.time_base, frame.pts = RATE, Fraction(1, RATE), start
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)


def synthesize(events: list, path: Path, *, cancel=lambda: False, length=None) -> float:
    """Render interaction events to a stereo 48 kHz WAV or M4A, returning seconds."""
    if cancel():
        raise InterruptedError()
    path = Path(path)
    extension = path.suffix.lower()
    if extension not in (".wav", ".m4a"):
        raise ValueError("sound output must be .wav or .m4a")
    if not isinstance(events, list) or not events:
        raise ValueError("sound needs at least one event")
    if len(events) > MAX_EVENTS:
        raise ValueError("sound supports at most 256 events")
    parsed = [_Event.parse(e) for e in events]
    if length is not None:
        total = _number(length, "length")
        if not 0 < total <= MAX_SECONDS:
            raise ValueError("sound length must be between 0 and 60 seconds")
    else:
        total = max(e.at + e.duration for e in parsed) + .05
    total = max(total, .05)
    if total > MAX_SECONDS:
        raise ValueError("total sound duration cannot exceed 60 seconds")
    mixed = _mix(parsed, int(total * RATE), cancel)
    if cancel():
        raise InterruptedError()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{uuid4().hex}.part{extension}")
    try:
        (_write_pcm if extension == ".wav" else _write_aac)(temp, mixed, cancel)
        if cancel():
            raise InterruptedError()
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return total
