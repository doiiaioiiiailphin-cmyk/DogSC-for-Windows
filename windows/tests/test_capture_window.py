"""Opt-in Windows integration test, restricted to this test's generated canvas.

Run locally with --own-window. Never reads the desktop, cursor, audio, keyboard,
webcam, external windows or the user's files.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from threading import Event, Thread
from time import sleep, perf_counter
import traceback


def run(soak=False):
    import av
    import numpy as np
    from PySide6.QtCore import Qt, QTimer, Signal, Slot
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from capture import CaptureConfig, Recorder, exclude_from_capture, window_rect
    from capture.recording import VideoInput, VideoWriter

    latencies = {}
    def profile(cls, attr):
        original = getattr(cls, attr)
        def timed(*args, **kwargs):
            start = perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                latencies.setdefault(attr, []).append((perf_counter() - start)*1000)
        setattr(cls, attr, timed)
    for cls, attr in ((VideoInput,"read"), (VideoWriter,"_write"), (VideoWriter,"prepare"),
                      (VideoWriter,"advance")):
        profile(cls, attr)

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    changed = Event()
    result = {"ok": False}

    class Canvas(QWidget):
        step = Signal(int)
        done = Signal()

        def __init__(self):
            super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            self.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.resize(480, 270)
            self.move(50, 50)
            self.setWindowTitle("DogSC • isolated graphics check")
            self.phase = 0
            self.counter = 0
            self.timer = QTimer(self)
            self.timer.setInterval(16)
            self.timer.timeout.connect(self.animate)
            self.timer.start()
            self.step.connect(self.update_scene)
            self.done.connect(app.quit)

        @Slot()
        def animate(self):
            self.counter += 1
            self.update()

        @Slot(int)
        def update_scene(self, phase):
            self.phase = phase
            if phase == 3:
                self.resize(330,330)
            if phase == 4:
                self.resize(480,270)
            self.repaint()
            changed.set()

        def paintEvent(self, event):
            painter = QPainter(self)
            color = [QColor(20,190,37), QColor(232,22,22), QColor(15,32,220),
                     QColor(238,200,20), QColor(20,190,37)][self.phase]
            painter.fillRect(self.rect(), color)
            painter.fillRect(self.counter*9 % self.width(), 24, 45, 12, Qt.white)
            painter.end()

    canvas = Canvas()
    canvas.show()
    hwnd = int(canvas.winId())
    assert exclude_from_capture(hwnd, True)
    assert exclude_from_capture(hwnd, False)
    expected = window_rect(hwnd)[2:]

    def step(n):
        changed.clear()
        canvas.step.emit(n)
        assert changed.wait(3)

    def worker():
        try:
            scratch = Path(__file__).parents[1] / "capture" / ".build"
            scratch.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="canvas-",dir=scratch) as tmp:
                for fps in ((60,) if soak else (30,60)):
                    latencies.clear()
                    step(0)
                    sleep(.17)
                    folder = Path(tmp) / f"DogSC-{fps}.dogscproject"
                    config = CaptureConfig(folder=folder, mode="window", target_id=str(hwnd),
                                           fps=fps, cursor=False, microphone=None,
                                           system_audio=False, camera=None)
                    recorder = Recorder(config)
                    recorder.start()
                    try:
                        for _ in range(4 if soak else 1):
                            sleep(4.0 if soak else .55)
                            recorder.pause()
                            paused = recorder.elapsed
                            step(1)
                            sleep(.35)
                            assert recorder.elapsed == paused
                            step(2)
                            sleep(.1)
                            recorder.resume()
                            sleep(4.0 if soak else .58)
                            step(3)
                            sleep(4.0 if soak else .47)
                            step(4)
                            sleep(4.0 if soak else .40)
                    finally:
                        out = recorder.stop()
                    if recorder.error:
                        raise RuntimeError(recorder.error)
                    assert recorder.stop() is out
                    assert out.width == expected[0] & ~1 and out.height == expected[1] & ~1
                    assert not (out.pointer or out.system_audio or out.camera or out.microphone)
                    with av.open(str(out.screen)) as media:
                        pts, rgb, edges = [], [], []
                        for f in media.decode(video=0):
                            a = f.to_ndarray(format="rgb24")
                            pts.append(f.time)
                            rgb.append(a[f.height//2, f.width//2])
                            edges.append(a[f.height//2, 8])
                        assert abs(media.duration / 1e6 - out.duration) < .003
                    rgb, edges = np.asarray(rgb), np.asarray(edges)
                    green = (rgb[:,1]>130) & (rgb[:,0]<60)
                    red = (rgb[:,0]>155) & (rgb[:,1]<80)
                    blue = (rgb[:,2]>155) & (rgb[:,0]<80)
                    yellow = (rgb[:,0]>175) & (rgb[:,1]>160)
                    manifest = json.loads((folder/"recovery"/"manifest.json").read_text("utf-8"))
                    stats = dict(encoder=out.encoder, fps=fps, size=expected, duration=out.duration,
                                 elapsed=recorder.elapsed, frames=len(pts), warnings=out.warnings,
                                 green=int(green.sum()), yellow=int(yellow.sum()), blue=int(blue.sum()),
                                 paused_red=int(red.sum()), black_borders=int((edges[yellow].max(1)<15).sum()),
                                 received=manifest["receivedFrames"], repeated=manifest["repeatedFrames"])
                    stats["ms_p50_p95_max"] = {k:np.round(np.percentile(v,[50,95,100]),2).tolist()
                                               for k,v in latencies.items()}
                    print(json.dumps(stats), flush=True)
                    assert np.diff(pts).min() > 0 and abs(pts[0]) < .001
                    assert abs(out.duration-recorder.elapsed) <= 1 / fps + .0005
                    assert manifest["state"] == "complete"
                    assert not red.any(), "Paused image leaked into output"
                    assert green.sum() >= 3 and blue.sum() >= 3 and yellow.sum() >= 3
                    assert stats["black_borders"] >= 3
            result["ok"] = True
        except BaseException:
            traceback.print_exc()
        finally:
            canvas.done.emit()

    t = Thread(target=worker, daemon=True)
    QTimer.singleShot(180, t.start)
    QTimer.singleShot(140000 if soak else 60000, app.quit)
    app.exec()
    t.join(2)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if sys.argv[1:] not in (["--own-window"], ["--own-window", "--soak"]):
        raise SystemExit("Use --own-window to test only the generated canvas.")
    raise SystemExit(run("--soak" in sys.argv))
