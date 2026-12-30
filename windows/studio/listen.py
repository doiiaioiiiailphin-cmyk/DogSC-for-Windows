"""Bounded streaming mix for long recordings. The audio device stays on the GUI thread."""

from __future__ import annotations
from contextlib import closing
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
import numpy as np
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from engine.audio import AudioMix, RATE, _stretched
from engine.errors import ExportCancelled

BYTES_PER_SEC = RATE * 4
STREAM_AFTER = 45.0


class Source:
    """Produce no more than about one second of PCM ahead of playback."""

    def __init__(self, project, start, rate):
        self.cancel = Event()
        self.blocks = Queue(12)
        self.expected = max(1, round((project["duration"] - start) * RATE / rate)) * 4
        self.thread = Thread(target=self._work, args=(project, start, rate), daemon=True, name="DogSC-Listen")
        self.thread.start()

    def _put(self, data):
        while not self.cancel.is_set():
            try:
                self.blocks.put(data, timeout=0.04)
                return True
            except Full:
                continue
        return False

    def _work(self, project, start, rate):
        try:
            mix = AudioMix(project, start, project["duration"], cancel=self.cancel.is_set)
            left = self.expected
            with closing(mix.blocks()) as pcm, closing(_stretched(pcm, rate)) as output:
                for samples in output:
                    if self.cancel.is_set() or left <= 0:
                        break
                    # Saturate after the playback-rate filter and keep stereo interleaved.
                    data = np.rint(np.clip(samples.T, -1.0, 1.0) * 32767).astype("<i2").tobytes()[:left]
                    if data and not self._put(data):
                        return
                    left -= len(data)
                while left > 0 and not self.cancel.is_set():
                    silence = bytes(min(16384, left))
                    self._put(silence)
                    left -= len(silence)
            self._put(None)
        except ExportCancelled:
            return
        except Exception as exc:
            self._put(exc)

    def close(self):
        self.cancel.set()


class Stream:
    """Push only from the UI thread and pace the monitor on the device clock."""

    def __init__(self, parent, project, start, rate, output):
        self.source = None
        self.sink = None
        self.pending = b""
        self.done = False
        self.written = 0
        self.last_sample = 0.0
        self.start = start
        self.rate = rate
        self.created = self.last_progress = monotonic()
        self.output = output
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            raise OSError("No audio output")
        fmt = QAudioFormat()
        fmt.setChannelCount(2)
        fmt.setSampleRate(RATE)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not device.isFormatSupported(fmt):
            raise OSError("48 kHz stereo unavailable")
        self.sink = QAudioSink(device, fmt, parent)
        self.sink.setBufferSize(4 * 8192)
        self.sink.setVolume(self.volume())
        self.io = self.sink.start()
        if self.io is None:
            self.close()
            raise OSError("Audio output unavailable")
        self.source = Source(project, start, rate)

    def volume(self):
        return 0.0 if self.output.isMuted() else self.output.volume()

    def advance(self):
        sink = self.sink
        if sink.state() == QAudio.State.StoppedState and sink.error() != QAudio.Error.NoError:
            raise OSError(str(sink.error()))
        volume = self.volume()
        if abs(volume - sink.volume()) > 1e-4:
            sink.setVolume(volume)
        free = sink.bytesFree()
        while not self.done and free >= 4:
            if not self.pending:
                try:
                    data = self.source.blocks.get_nowait()
                except Empty:
                    break
                if isinstance(data, Exception):
                    raise data
                if data is None:
                    self.done = True
                    break
                self.pending = data
            n = self.io.write(self.pending[: free - free % 4])
            if n < 0:
                raise OSError(self.io.errorString())
            if n == 0:
                break
            self.pending = self.pending[n:]
            self.written += n
            free -= n
        now = monotonic()
        processed = min(self.written / BYTES_PER_SEC, sink.processedUSecs() / 1_000_000)
        # Some Windows audio drivers count packets submitted to WASAPI. Never
        # allow that estimate to lead the wall clock or jump ahead on underrun.
        if self.done and sink.state() == QAudio.State.IdleState:
            return self.start + self.rate * self.source.expected / BYTES_PER_SEC + 1e-4
        if processed > self.last_sample:
            self.last_sample = processed
            self.last_progress = now
        elif now - self.last_progress > 3.0:
            raise OSError("Audio clock stalled")
        return self.start + self.rate * min(processed, now - self.created)

    def close(self):
        if self.source:
            self.source.close()
            self.source = None
        if self.sink:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = None
