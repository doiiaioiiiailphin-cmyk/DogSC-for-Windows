"""An explicitly armed, independent microphone take on the programme clock."""
from __future__ import annotations

from array import array
from math import ceil, floor, isfinite
import os
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

import av
import numpy as np

from capture._clock import TICKS, Timeline, ticks
from capture._media import AudioWriter, peak
from capture._native import AudioInput, apartment
from .local import SpeechError


SHORT = "录音太短，请至少录制 0.25 秒。"
UNAVAILABLE = "请把播放头移到片尾之前，再开始录音。"
CHANGED = "录音时项目或主轨发生了变化，未插入旁白。"
INTERRUPTED = "画面播放中断，旁白已在中断处停止。"
SILENT = "麦克风没有收到声音，未添加旁白。请检查麦克风是否静音，或换一个输入设备。"
UNREADABLE = "录音文件中没有可播放的声音，未添加旁白。请重新录制。"


class Waveform:
    """100 Hz history indexed by written samples, including gaps between packets."""
    rate = 100

    def __init__(self, duration):
        self.duration = duration
        self.history = array("f")
        self.last_signal = 0.
        self.lock = Lock()

    def append(self, samples, rate, offset):
        end = offset + len(samples)
        if not len(samples) or offset < 0 or end > (self.duration + 5.) * rate:
            return
        first = offset * self.rate // rate
        last = (end * self.rate + rate - 1) // rate
        values = []
        a = 0
        for i in range(first, last):
            b = min(len(samples), ((i+1)*rate + self.rate-1)//self.rate-offset)
            values.append(float(np.abs(samples[a:b]).max(initial=0.)))
            a = b
        with self.lock:
            if last > len(self.history):
                self.history.extend(array("f", [0.]) * (last - len(self.history)))
            for i, value in enumerate(values, first):
                if value > 0:
                    self.history[i] = max(self.history[i], value)
                    self.last_signal = max(self.last_signal, min(end / rate, (i+1) / self.rate))

    def peaks_between(self, start, end):
        if not isfinite(start) or not isfinite(end) or end <= max(start, 0.):
            return ()
        a = floor(max(0., start) * self.rate)
        b = ceil(end * self.rate)
        with self.lock:
            return tuple(self.history[a:b])


def verify(path, duration, had_signal):
    """Verify decoded sound within the actual take, excluding AAC trailer padding."""
    if duration < .25:
        raise SpeechError(SHORT)
    try:
        with av.open(str(path)) as media:
            if not media.streams.audio:
                raise SpeechError(UNREADABLE)
            decoded = False
            for frame in media.decode(audio=0):
                rate = frame.sample_rate
                start = round(float((frame.pts or 0) * frame.time_base) * rate)
                first = max(0, -start)
                last = min(frame.samples, floor(duration * rate) - start)
                if last <= first:
                    if start >= duration * rate:
                        break
                    continue
                decoded = True
                block = frame.to_ndarray()
                if not frame.format.is_planar:
                    block = block.reshape(-1, len(frame.layout.channels)).T
                if peak(block[:, first:last]) > 1.e-7:
                    return
    except (av.error.FFmpegError, OSError, ValueError) as error:
        raise SpeechError(UNREADABLE) from error
    raise SpeechError(UNREADABLE if had_signal or not decoded else SILENT)


class VoiceTake:
    def __init__(self, directory: Path, device: str, limit: float):
        self.directory = Path(directory)
        self.path = self.directory/("voiceover-" + uuid4().hex + ".m4a")
        self.device = device
        self.limit = float(limit)
        self.duration = 0.
        self.error = ""
        self.meter = 0.
        self.max_level = 0.
        self._clock = Timeline()
        self._wave = Waveform(limit)
        self._stop = Event()
        self.ready = Event()
        self.done = Event()
        self._thread = None
        self._writer = None
        self._identity = None

    @property
    def elapsed(self):
        return min(self._clock.elapsed, self.limit)

    @property
    def last_signal(self):
        return self._wave.last_signal

    @property
    def peaks(self):
        return self.peaks_between(0., self.limit)

    def peaks_between(self, start, end):
        return self._wave.peaks_between(start, end)

    def offer(self, rate, samples):
        # AudioWriter calls this after padding/skipping any timestamp discontinuity.
        self._wave.append(samples, rate, self._writer.count - len(samples))
        level = peak(samples)
        self.max_level = max(self.max_level, level)
        self.meter = max(self.meter * .88, level)

    def start(self):
        if self._thread is not None:
            raise SpeechError("这次录制已结束。")
        if self.limit < .25 or not isfinite(self.limit):
            raise SpeechError(UNAVAILABLE)
        self._thread = Thread(target=self._run, name="DogSC-Voiceover", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self.ready.is_set():
            self._clock.stop()

    def discard(self):
        """Remove only our own closed, unpublished take after cancellation."""
        if self.done.is_set() and self._identity is not None:
            try:
                if os.path.samestat(self._identity, self.path.lstat()):
                    self.path.unlink()
            except FileNotFoundError:
                pass

    def _preroll(self, source, retry):
        # Only a quarter second of actual all-zero packets can trigger a retry.
        started, frames = monotonic(), 0
        while not self._stop.is_set():
            packet = source.read()
            if packet is not None:
                frames += len(packet.samples)
                if retry or peak(packet.samples) > 0:
                    return packet
                if frames >= source.rate * .25:
                    return None
                if monotonic() - started >= .30:
                    return packet
            elif monotonic() - started > 4.:
                raise SpeechError(SILENT)
            else:
                self._stop.wait(.004)
        return None

    def _write(self, source, packet):
        writer = self._writer = AudioWriter(self.path, source.rate, source.channels)
        try:
            self._identity = os.fstat(writer.file.fileno())
            # Drop device warm-up before starting the programme, preserving its
            # first voiced packet. Both playback and AAC use the same QPC epoch.
            now = ticks()
            start = min(now, max(now - TICKS//10, packet.ticks))
            end = start + round(self.limit*TICKS)
            self._clock.start(start)
            self.ready.set()
            finish = None
            while True:
                now = ticks()
                if finish is None and (self._stop.is_set() or now >= end):
                    self._clock.stop(min(end, now))
                    finish = monotonic() + .045
                if finish is not None and monotonic() >= finish:
                    break
                if packet is None:
                    writer.pad(round((self.elapsed - .3) * writer.rate))
                    self.meter *= .96
                    sleep(.004)
                elif packet.ticks > now + TICKS//2:
                    raise SpeechError(INTERRUPTED)
                else:
                    writer.consume(packet, self._clock, subscriber=self)
                packet = source.read()
            writer.pad(round(self.elapsed * writer.rate))
            self.duration = min(self.limit, self.elapsed, writer.count / writer.rate)
        finally:
            writer.close()
            self._writer = None

    def _run(self):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with apartment():
                for retry in (False, True):
                    if self._stop.is_set():
                        return
                    with AudioInput(False, self.device) as source:
                        packet = self._preroll(source, retry)
                        if self._stop.is_set():
                            return
                        if packet is not None:
                            self._write(source, packet)
                            break
            verify(self.path, self.duration, self.last_signal > 0)
        except Exception as e:
            self.error = str(e) or type(e).__name__
        finally:
            self._clock.stop()
            self.meter = 0.
            self.done.set()

    def effect(self, position: float) -> dict:
        if not self.done.is_set() or self.error or self.duration < .25:
            raise SpeechError(self.error or SHORT)
        return {"type": "audio", "audio_kind": "voiceover", "path": str(self.path.resolve()),
                "start": float(position), "duration": self.duration, "in": 0., "speed": 1.,
                "volume": .9, "muted": False, "fade_in": .015, "fade_out": .04}
