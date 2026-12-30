"""Self-contained interaction sound checks. No playback or audio input."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
import wave

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion.foley import PALETTE, RATE, synthesize


class FoleyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.wav = self.folder / "短点击.wav"

    def read(self):
        with wave.open(str(self.wav), "rb") as sound:
            self.assertEqual(sound.getparams()[:3], (2, 2, 48000))
            return np.frombuffer(sound.readframes(sound.getnframes()), dtype="<i2").reshape(-1, 2)

    def test_clock_pan_and_deterministic_click(self):
        events = [
            {"type": "click", "at": .0625, "pan": -1},
            {"type": "tick", "at": .1875, "pan": 1, "volume": .65},
        ]
        self.assertAlmostEqual(synthesize(events, self.wav, length=.375), .375)
        pcm = self.read()
        self.assertEqual(len(pcm), 18000)
        self.assertFalse(pcm[:3000].any())
        self.assertFalse(pcm[3000:5400, 1].any())
        self.assertFalse(pcm[5400:9000].any())
        self.assertFalse(pcm[9000:11400, 0].any())
        self.assertFalse(pcm[11400:].any())
        self.assertGreater(np.abs(pcm[3000:5400, 0]).max(), 5000)
        self.assertGreater(np.abs(pcm[9000:11400, 1]).max(), 3000)
        synthesize(events, self.wav, length=.375)
        np.testing.assert_array_equal(self.read(), pcm)

    def test_gesture_clock_rate_resampling_and_level(self):
        self.assertEqual(len(PALETTE), 24)
        seconds = synthesize([{"type": "press.clear", "at": .08, "volume": .9}], self.wav)
        self.assertAlmostEqual(seconds, .286)
        pcm = self.read()
        self.assertFalse(pcm[:3840].any())
        self.assertFalse(pcm[3840 + int(RATE * .156):].any())
        self.assertAlmostEqual(int(np.abs(pcm).max()), 5318, delta=10)
        self.assertFalse(np.array_equal(pcm[:, 0], pcm[:, 1]))
        fast = synthesize([{"type": "glyph.soft", "rate": 1.25}], self.wav)
        self.assertAlmostEqual(fast, .12/1.25+.05)
        self.assertEqual(len(self.read()), int(fast * RATE))

    def test_noise_envelope_limit_and_silent_tail(self):
        events = [{"type": "whoosh", "at": .01, "duration": .07, "volume": 1.5}] * 4
        synthesize(events, self.wav, length=.11)
        pcm = self.read()
        self.assertEqual(len(pcm), 5280)
        self.assertFalse(pcm[:480].any())
        self.assertFalse(pcm[3840:].any())
        self.assertGreater(np.abs(pcm).max(), 12000)
        self.assertLessEqual(np.abs(pcm.astype(np.int32)).max(), 32767)
        self.assertTrue(np.array_equal(pcm[:, 0], pcm[:, 1]))

    def test_aac_stream_has_exact_clock_after_priming(self):
        target = self.folder / "噪声.m4a"
        seconds = synthesize([{"type": "glitch", "at": .1, "duration": .035}], target, length=.47)
        with av.open(str(target)) as source:
            stream = source.streams.audio[0]
            self.assertEqual(stream.codec_context.name, "aac")
            self.assertEqual(stream.sample_rate, RATE)
            self.assertEqual(stream.layout.name, "stereo")
            self.assertEqual(stream.start_time, 0)
            self.assertAlmostEqual(float(stream.duration * stream.time_base), seconds, delta=1/RATE)
            frames = list(source.decode(audio=0))
            self.assertEqual(frames[0].time, 0.)
            audio = np.concatenate([f.to_ndarray() for f in frames], axis=1)
            self.assertGreater(np.abs(audio[:, 4800:6480]).max(), .01)
            self.assertLess(np.abs(audio[:, :2200]).max(), .001)

    def test_invalid_event_and_output_validation(self):
        for events, length in (
            ([], None), ([{"type": "unsupported"}], None), ([{"type": "click"}]*257, None),
            ([{"type": "press.soft", "rate": 1.3}], None), ([{"type": "glyph.clear", "pitch": 1500}], None),
            ([{"type": "click", "rate": .99}], None), ([{"type": "click", "pitch": 30000}], None),
            ([{"type": "tick", "duration": 0}], None), ([{"type": "glitch", "at": 60}], None),
            ([{"type": "click", "pan": float("inf")}], None), ([{"type": "click"}], float("nan")),
        ):
            with self.subTest(events=events[:1]), self.assertRaises(ValueError):
                synthesize(events, self.wav, length=length)
        with self.assertRaises(ValueError):
            synthesize([{"type": "click"}], self.wav.with_suffix(".mp3"))
        self.assertFalse(self.wav.exists())

    def test_cancel_never_replaces_prior_file(self):
        self.wav.write_bytes(b"original")
        def interrupted():
            return any(path.name.endswith(".part.wav") for path in self.folder.iterdir())
        with self.assertRaises(InterruptedError):
            synthesize([{"type": "click"}], self.wav, cancel=interrupted)
        self.assertEqual(self.wav.read_bytes(), b"original")
        self.assertEqual(list(self.folder.iterdir()), [self.wav])


if __name__ == "__main__":
    unittest.main(verbosity=2)
