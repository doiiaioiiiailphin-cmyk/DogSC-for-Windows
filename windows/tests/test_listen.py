"""The mixer may use only a bounded amount of PCM irrespective of project duration."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import unittest
import tempfile
from pathlib import Path
from time import perf_counter
from contextlib import closing
import wave
import numpy as np
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import QApplication
from studio.listen import Source, BYTES_PER_SEC
from studio.monitor import Monitor
from studio.document import new_project, new_clip, Document

app = QApplication.instance() or QApplication([])


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class TestPlayback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        audio = cls.base / "测量.wav"
        with wave.open(str(audio), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            tone = np.rint(1000 * np.sin(np.arange(48000) * 2 * np.pi * 280 / 48000)).astype("<i2").tobytes()
            out.writeframes(tone * 65)
        cls.project = new_project("stream", [new_clip("", 65, system_audio=str(audio))], 320, 180)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rate_and_seek(self):
        for rate in (0.25, 1.0, 1.5, 2.0, 4.0):
            with closing(Source(self.project, 62.5, rate)) as source:
                chunks = []
                while True:
                    b = source.blocks.get(timeout=4)
                    if isinstance(b, Exception):
                        raise b
                    if b is None:
                        break
                    chunks.append(b)
                data = b"".join(chunks)
                self.assertEqual(len(data), round(2.5 * BYTES_PER_SEC / rate))
                signal = np.frombuffer(data, "<i2")[::2].astype(float)
                spectrum = np.abs(np.fft.rfft(signal))
                self.assertAlmostEqual(spectrum.argmax() * 48000 / len(signal), 280.0, delta=2)

    def test_seek_cancel(self):
        for _ in range(4):
            source = Source(self.project, 12.5, 1.0)
            self.assertGreater(len(source.blocks.get(timeout=3)), 0)
            source.close()
            source.thread.join(timeout=2)
            self.assertFalse(source.thread.is_alive())

    def test_monitor(self):
        if QMediaDevices.defaultAudioOutput().isNull():
            self.skipTest("No WASAPI endpoint in this session")
        m = Monitor(Document(self.project), self.base)
        m.output.setMuted(True)
        try:
            m.seek(12.0)
            t = perf_counter()
            m.play()
            wait(750)
            self.assertTrue(m.use_stream)
            self.assertFalse(m.stream_failed)
            self.assertAlmostEqual(m.doc.position, 12.0 + perf_counter() - t, delta=0.25)
            m.set_rate(1.5)
            m.seek(33.0)
            t = perf_counter()
            wait(1100)
            m.pause()
            self.assertAlmostEqual(m.doc.position, 33.0 + 1.5 * (perf_counter() - t), delta=0.35)
            self.assertIsNone(m.audio_stream)
            self.assertFalse(m.stream_failed)
            self.assertEqual(list(self.base.glob("*.wav")), [self.base / "测量.wav"])
            m.seek(64.7)
            m.play()
            wait(520)
            self.assertFalse(m.playing)
            self.assertAlmostEqual(m.doc.position, 65)
        finally:
            m.shutdown()
            m.deleteLater()
            wait(80)
