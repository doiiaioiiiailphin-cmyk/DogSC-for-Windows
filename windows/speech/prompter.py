"""Local follow-along for camera takes. The manuscript stays in this process."""
from __future__ import annotations

import base64
import json
import os
import subprocess
from bisect import bisect_right
from pathlib import Path
from threading import Event, Lock, Thread
from unicodedata import normalize

import numpy as np

from . import local


def _simplified(text: str) -> str:
    if os.name != "nt" or text.isascii():
        return text
    import ctypes as ct
    buf = ct.create_unicode_buffer(len(text) * 2 + 1)
    count = ct.windll.kernel32.LCMapStringEx("zh-CN", 0x02000000, text, -1, buf, len(buf), None, None, 0)
    # NLS deliberately leaves ambiguous forms such as 後 untouched. These
    # substitutions are for alignment only, and never change the manuscript.
    return (buf.value if count else text).translate(str.maketrans("後裡週臺", "后里周台"))


def _tokens(text):
    """Keep Qt's UTF-16 offsets, including punctuation, spaces and surrogate pairs."""
    offset = 0
    for ch in _simplified(text):
        offset += 1 + (ord(ch) > 0xffff)
        for short in normalize("NFKC", ch).casefold():
            if short.isalnum():
                yield short, offset


class Script:
    def __init__(self, text: str):
        self.cue = []
        self.ends = []
        for token, end in _tokens(text):
            self.cue.append(token)
            self.ends.append(end)
        probe = "".join(self.cue[:1200])
        self.language = ("ja" if any("\u3040" <= x <= "\u30ff" for x in probe)
                         else "ko" if any("\uac00" <= x <= "\ud7af" for x in probe)
                         else "zh" if sum("\u3400" <= x <= "\u9fff" for x in probe) >= len(probe)*.22
                         else "en" if probe.isascii() else "auto")
        self.seek(0)

    def seek(self, offset: int):
        self.index = bisect_right(self.ends, offset)
        self.position = max(0, int(offset))
        self.last = ""
        self.off_script = False

    def update(self, text: str) -> int:
        heard = "".join(ch for ch, _ in _tokens(text))[-64:]
        if not heard or self.last == heard:
            return self.position
        self.last = heard
        lo = max(0, self.index - 52)
        excerpt = self.cue[lo:self.index + 132]
        required = 7 if heard.isascii() else 4
        required = min(required, max(1, len(self.cue)))
        if min(len(heard), len(excerpt)) < required:
            return self.position
        # Align near the latest speech. Prefer nearby, forward evidence in ties.
        # A small local look-back supports retakes without rewinding an entire talk.
        empty = (0, 0, 0)
        previous = [empty] * (len(excerpt) + 1)
        best = None
        for i, ch in enumerate(heard):
            lag = len(heard) - i - 1
            row = [empty]
            for j, expected in enumerate(excerpt):
                score, matches, start = previous[j]
                if score == 0:
                    start = i
                equal = ch == expected
                score += 3 if equal else -2
                matches += int(equal)
                if (equal and lag <= 2 and matches >= required and score >= 2 * required
                        and matches * 3 >= (i + 1 - start) * 2):
                    end = lo + j + 1
                    distance = end - self.index
                    rank = (score - lag * 3 - abs(distance)//35, distance >= 0, -abs(distance), end)
                    if best is None or rank > best:
                        best = rank
                gap, hits, origin = max(previous[j+1], row[j])
                if gap - 2 > score:
                    score, matches, start = gap - 2, hits, origin
                row.append((score, matches, start) if score > 0 else empty)
            previous = row
        self.off_script = best is None and len(heard) > required + 8
        if best is not None:
            self.index = best[-1]
            self.position = self.ends[self.index - 1]
        return self.position


def _encode(parts, rate, fresh):
    """Downmix in memory and resample with PyAV's anti-aliasing filter."""
    import av
    samples = np.concatenate(parts, axis=0)[-rate*5:]
    mono = samples[:,0] if samples.shape[1] == 1 else samples.mean(axis=1)
    tail = mono[-min(fresh,rate*4):]
    if not len(tail) or np.max(np.abs(tail)) < .0025 or np.mean(tail*tail) < 4.e-7:
        return None
    frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(mono[None,:]), format="fltp", layout="mono")
    frame.sample_rate = rate
    converter = av.AudioResampler(format="s16", layout="mono", rate=16000)
    pieces = converter.resample(frame) + converter.resample(None)
    pcm = b"".join(part.to_ndarray().tobytes() for part in pieces)
    return base64.b64encode(pcm).decode("ascii")


class Follower:
    """Own a single child and at most one inference request. Superseded audio expires."""
    def __init__(self, feed, text, position=0, *, model="", program=""):
        self.feed = feed
        self.position = position
        self.script = Script(text)
        self.script.seek(position)
        self._model = model
        self._program = program
        self._guard = Lock()
        self._stop = Event()
        self._proc = None
        self._thread = Thread(target=self._work, name="DogSC-Prompter", daemon=True)
        self.failed = False
        self.done = Event()

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self.feed.close()
        # Interrupt a slow model load or decoder without blocking Qt on process shutdown.
        self._interrupt()

    def _interrupt(self):
        proc = self._proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass

    def seek(self, position):
        with self._guard:
            self.feed.reset()
            self.script.seek(position)
            self.position = self.script.position

    def _work(self):
        try:
            if not self.script.cue or self._stop.is_set():
                return
            model = Path(self._model) if self._model else None
            if model is None or not model.is_dir():
                available = local.local_models()
                model = local.translation_model(available) or next(iter(available), None)
            if model is None:
                raise RuntimeError("missing local model")
            program = self._program or local.python_path()
            if not Path(program).is_file() and Path(program).name.casefold() == local.WORKER_NAME.casefold():
                program = local.python_path()
            if self._stop.is_set():
                return
            # CPU inference avoids competing for GPU memory with the capture pipeline.
            self._proc = local._spawn(program)
            if self._stop.is_set():
                return
            self._send(dict(mode="follow", model=str(model.absolute()), language=self.script.language,
                            device="cpu"))
            self._receive("ready")
            seen = None
            while not self.feed.closed and not self._stop.is_set():
                frame = self.feed.snapshot(seen)
                if frame is None:
                    self._stop.wait(.08)
                    continue
                token, rate, samples = frame
                fresh = token[1] if seen is None or token[0] != seen[0] else token[1]-seen[1]
                seen = token
                pcm = _encode(samples, rate, fresh)
                if not pcm or self.feed.epoch != token[0] or self._stop.is_set():
                    continue
                self._send(dict(pcm=pcm))
                heard = self._receive("words")
                with self._guard:
                    if token[0] == self.feed.epoch and not self._stop.is_set():
                        self.position = self.script.update(heard.get("text",""))
        except Exception:
            self.failed = not self._stop.is_set()
        finally:
            self.feed.close()
            self._interrupt()
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                try:
                    proc.stdin.close()
                except OSError:
                    pass
                proc.stdout.close()
            self.done.set()

    def _send(self, request):
        self._proc.stdin.write(json.dumps(request, ensure_ascii=False)+"\n")
        self._proc.stdin.flush()

    def _receive(self, expected):
        for line in self._proc.stdout:
            if self._stop.is_set():
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event,dict):
                if event.get("event") == expected:
                    return event
                if event.get("event") == "error":
                    break
        raise RuntimeError("speech worker unavailable")


