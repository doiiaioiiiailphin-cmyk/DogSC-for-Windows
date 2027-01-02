"""48 kHz stereo K-weighting and the native editor's programme gain policy."""
from __future__ import annotations

import math
from fractions import Fraction

import av
import numpy as np

# ITU-R BS.1770-4, 48 kHz. b0, b1, b2, a1, a2. Histories continue
# across all packet, filter and 100 ms boundaries.
_STAGES = ((1.53512485958697, -2.69169618940638, 1.19839281085285, -1.69065929318241, .73248077421585),
           (1., -2., 1., -1.99004745483398, .99007225036621))
_HOP = 4800
_RATE = 48000
_CLOCK = Fraction(1, _RATE)
_CEILING = .84140


def integrated(hops, floor=-42.):
    """100 ms mean square samples, summing the two channel energies."""
    if len(hops) < 4:
        return None
    energy = np.convolve(hops, [.25] * 4, mode="valid")
    if (energy > 10 ** ((floor + .691) / 10)).sum() < 8:
        return None
    passed = energy[energy > 10 ** ((-70 + .691) / 10)]
    gated = passed[passed > passed.mean() * .1]
    if not len(gated):
        return None
    value = -.691 + 10 * math.log10(gated.mean())
    return value if math.isfinite(value) and value >= floor else None


class Meter:
    def __init__(self):
        self.graph = g = av.filter.Graph()
        self.source = current = g.add_abuffer(sample_rate=_RATE, format="fltp", layout="stereo", time_base=_CLOCK)
        for b0, b1, b2, a1, a2 in _STAGES:
            args = f"a0=1:a1={a1}:a2={a2}:b0={b0}:b1={b1}:b2={b2}:precision=f64"
            node = g.add("biquad", args)
            current.link_to(node)
            current = node
        self.sink = g.add("abuffersink")
        current.link_to(self.sink)
        g.configure()
        self.peak, self.energy = 0., 0.
        self.samples, self.pos = 0, 0
        self.hops = []

    def _read(self):
        while True:
            try:
                filtered = self.sink.pull().to_ndarray()
            except (av.error.BlockingIOError, av.error.EOFError):
                return
            start = 0
            while start < filtered.shape[1]:
                n = min(_HOP - self.samples, filtered.shape[1] - start)
                self.energy += float(np.square(filtered[:, start:start+n]).sum(dtype=np.float64))
                self.samples += n
                start += n
                if self.samples == _HOP:
                    self.hops.append(self.energy / _HOP)
                    self.samples = 0
                    self.energy = 0.

    def feed(self, block):
        self.peak = max(self.peak, float(np.max(np.abs(block))))
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(block, dtype=np.float32),
                                           format="fltp", layout="stereo")
        frame.pts, frame.sample_rate, frame.time_base = self.pos, _RATE, _CLOCK
        self.pos += frame.samples
        self.source.push(frame)
        self._read()

    def calibration(self, system=False):
        """AudioLoudnessAnalyzer.Calibration, applied before track faders."""
        self.source.push(None)
        self._read()
        measured = integrated(self.hops, -48. if system else -42.)
        if measured is None:
            return 1., self.peak > .01
        boost = min(max(-16. - measured, 0.), 24. if system else 14.)
        return 10 ** (boost / 20.), True

    def finish(self):
        self.source.push(None)
        self._read()
        measured = integrated(self.hops)
        gain = 1. if measured is None else 10 ** (min(-16. - measured, 14.) / 20.)
        return min(_CEILING / self.peak, gain) if self.peak > 0 else 1.


class SourceProcessor:
    """AudioSourceProcessor's linked stereo envelope and soft knee."""
    _knee = .66834
    _attack = math.exp(-1 / (.0008 * _RATE))
    _release = math.exp(-1 / (.065 * _RATE))

    def __init__(self, gain):
        self.gain = min(16., max(0., gain))
        self.envelope = 1.

    def process(self, block):
        scaled = block * self.gain
        peak = np.max(np.abs(scaled), axis=0)
        knee, span = self._knee, _CEILING - self._knee
        if not np.isfinite(peak).all():
            scaled[~np.isfinite(scaled)] = 0
            peak = np.max(np.abs(scaled), axis=0)
        envelope = self.envelope
        if envelope >= .9999 and not (peak > knee).any():
            return scaled
        targets = (knee + .5 * span) / np.maximum(peak, knee + .5 * span)
        attack, release = self._attack, self._release
        weights = np.empty_like(peak)
        for i, target in enumerate(targets.tolist()):
            rate = attack if target < envelope else release
            envelope = rate * envelope + (1. - rate) * target
            weights[i] = envelope
        self.envelope = envelope
        scaled *= weights
        hot = np.abs(scaled) > knee
        values = scaled[hot]
        scaled[hot] = np.copysign(knee + span * np.tanh((np.abs(values) - knee) / span), values)
        return scaled
