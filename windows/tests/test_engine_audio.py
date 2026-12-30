"""Synthetic-only checks for sample placement, seek, speed and safe output."""
import math
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.audio import RATE, build_audio
from engine.errors import EngineError, ExportCancelled
from engine.output import destination, tick_count


def tone(path, frequency=440, seconds=2.0, rate=48_000, amplitude=.45, *, impulse=None):
    x = np.arange(round(rate * seconds), dtype=np.float64) / rate
    voice = np.sin(x * (2 * math.pi * frequency)) * amplitude
    if impulse is not None:
        voice = np.zeros_like(x)
        voice[round(impulse * rate):round(impulse * rate) + 10] = amplitude
    sound = np.repeat(voice[:, None], 2, axis=1)
    with wave.open(str(path), "wb") as writer:
        writer.setparams((2, 2, rate, len(x), "NONE", "not compressed"))
        writer.writeframesraw(np.rint(sound * 32767).astype("<i2").tobytes())
    return str(path)


def wav(path):
    with wave.open(str(path), "rb") as reader:
        assert reader.getframerate() == RATE
        assert reader.getnchannels() == 2
        return np.frombuffer(reader.readframes(reader.getnframes()), "<i2").reshape(-1, 2) / 32767


def pitch(data):
    a = data[:, 0]
    return np.argmax(np.abs(np.fft.rfft(a * np.hanning(len(a))))) * RATE / len(a)


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="dogsc-audio-test-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.out = self.root / "试听.wav"

    def test_frame_schedule(self):
        self.assertEqual(tick_count(1 / 90, 90), 1)
        self.assertEqual(tick_count(.1 + .2, 30), 9)
        self.assertEqual(tick_count(3 + 1e-7, 30), 91)
        self.assertEqual(tick_count(1, 24000/1001), 24)

    def test_silence_and_no_replace(self):
        project = {"duration": 0.371}
        build_audio(project, self.out)
        result = wav(self.out)
        self.assertEqual(len(result), round(RATE * .371))
        self.assertEqual(np.max(np.abs(result)), 0)
        with self.assertRaises(EngineError):
            build_audio({"duration": 2}, self.out)
        self.assertEqual(len(wav(self.out)), len(result))

    def test_racing_file_not_overwritten(self):
        with self.assertRaises(EngineError):
            with destination(self.out, None) as temporary:
                temporary.write_bytes(b"new")
                self.out.write_bytes(b"external")
        self.assertEqual(self.out.read_bytes(), b"external")
        self.assertEqual(list(self.root.iterdir()), [self.out])

    def test_missing_and_cancelled(self):
        bad = {"duration": 1, "clips": [{"duration": 1, "microphone": str(self.root / "missing.m4a")}]}
        with self.assertRaises(EngineError):
            build_audio(bad, self.out)
        count = 0
        def cancel():
            nonlocal count
            count += 1
            return count > 4
        with self.assertRaises(ExportCancelled):
            build_audio({"duration": 2}, self.out, cancel=cancel)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_split_and_freeze(self):
        first = tone(self.root / "切片 one.wav", 440, rate=44100)
        last = tone(self.root / "next.wav", 972)
        project = {"duration": 2, "clips": [
            {"start": 0., "duration": .5, "system_audio": first, "in": .25, "speed": 2},
            {"start": .5, "duration": .5, "system_audio": last, "in": .5, "speed": 1},
            {"start": 1., "duration": .5, "system_audio": first, "speed": 0},
            {"start": 1.5, "duration": .5, "system_audio": last, "speed": .4},
        ]}
        build_audio(project, self.out)
        signal = wav(self.out)
        self.assertEqual(len(signal), 2 * RATE)
        for i, freq in enumerate((440, 972, None, 972)):
            piece = signal[i*24000 + 500:(i+1)*24000 - 500]
            if freq:
                self.assertLess(abs(pitch(piece) - freq), 5)
                self.assertGreater(np.std(piece), .2)
            else:
                self.assertEqual(np.max(np.abs(piece)), 0)

    def test_trimmed_independent_sources(self):
        system = tone(self.root / "screen.wav", 300)
        mic = tone(self.root / "voice.wav", impulse=.730)
        project = {"duration": 1, "style": {"system_muted": True, "mic_volume": 1.0}, "clips": [
            {"start": 0, "duration": 1, "system_audio": system, "microphone": mic, "in": .25,
             "offsets": {"microphone": .080}},
        ]}
        build_audio(project, self.out, .1, .9)
        signal = wav(self.out)
        self.assertEqual(len(signal), round(.8 * RATE))
        self.assertEqual(np.argmax(signal[:, 0]), round(.3 * RATE))
        self.assertAlmostEqual(np.max(signal), .45, places=3)

    def test_overlay_gain_and_fades(self):
        voice = tone(self.root / "voice.wav", 500)
        project = {"duration": 1.1, "effects": [
            {"type": "audio", "path": voice, "start": .1, "in": 0, "duration": .8,
             "volume": .5, "fade_in": .25, "fade_out": .3},
            {"type": "video", "path": voice, "start": 0, "duration": .8, "muted": True},
        ]}
        build_audio(project, self.out)
        signal = wav(self.out)[:, 0]
        self.assertFalse(np.any(signal[:4800]))
        self.assertLess(np.max(np.abs(signal[4800:5600])), .03)
        self.assertAlmostEqual(np.max(np.abs(signal)), .225, places=3)
        self.assertLess(np.max(np.abs(signal[-10400:])), .03)
        self.assertFalse(np.any(signal[-9600:]))


if __name__ == "__main__":
    unittest.main()

