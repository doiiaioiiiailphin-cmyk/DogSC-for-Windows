"""Opt-in WGC test of this process's own synthetic animation, never the desktop.

The generated window draws a moving square, a frame ID, and primary color
patches. Compare the decoded colors, timing and retained handles with the
originals. Cursor, real audio, camera and keyboard data are never requested.
"""
from __future__ import annotations
import ctypes as c
import gc
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from time import perf_counter, sleep
import traceback


def run(full_hd=False,soak=False):
    if full_hd:
        # Restrict only this test process. PyAV must locate its wheel's own
        # binaries even on a machine without FFmpeg installed on PATH.
        root = Path(os.environ["SystemRoot"])
        os.environ["PATH"] = os.pathsep.join([str(root/"System32"),str(root)])
        assert not shutil.which("ffmpeg.exe") and not shutil.which("ffprobe.exe")
    width, height = (1920,1080) if full_hd else (1280,720)
    import av
    import numpy as np
    import psutil
    from PySide6.QtCore import Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    sys.path.insert(0, str(Path(__file__).parents[1].resolve()))
    from capture import CaptureConfig, Recorder, window_rect, recover_recording
    from capture.recording import VideoInput, VideoWriter

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    process = psutil.Process()
    out = {"ok":False}
    readings = {}
    def profile(cls, name):
        old = getattr(cls,name)
        def wrapper(*args,**kwargs):
            then=perf_counter()
            result=old(*args,**kwargs)
            if name!="read" or result is not None:
                readings.setdefault(name,[]).append((perf_counter()-then)*1000)
            return result
        setattr(cls,name,wrapper)
    profile(VideoInput,"read")
    profile(VideoWriter,"advance")
    profile(VideoWriter,"prepare")
    profile(VideoWriter,"_write")

    palette = [(25,150,205),(231,113,42),(201,32,134),(69,180,84),
               (213,201,23),(236,236,236),(24,24,24),(160,113,224)]
    frames = {}
    changed = threading.Event()

    class Animation(QWidget):
        phase = Signal(int)
        closeTest = Signal()
        def __init__(self):
            super().__init__(None,Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus |
                                  Qt.WindowTransparentForInput)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            self.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.setWindowTitle("DogSC HD • own animated window")
            self.scale = self.devicePixelRatioF()
            self.resize(round(width/self.scale),round(height/self.scale))
            available = app.primaryScreen().availableGeometry()
            # Keep only a narrow strip in view so this synthetic test cannot
            # block the user's foreground editing window or accept input.
            self.move(available.right()-32,available.bottom()-75)
            self.timer = QTimer(self)
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
            self.timer.timeout.connect(self.update)
            self.timer.start(8)
            self.counter = 0
            self.mode = 0
            self.phase.connect(self.change)
            self.closeTest.connect(app.quit)

        def change(self, mode):
            self.mode = mode
            self.repaint()
            changed.set()

        def paintEvent(self, event):
            p = QPainter(self)
            p.scale(1/self.devicePixelRatioF(), 1/self.devicePixelRatioF())
            self.counter += 1
            number = self.counter % 65536
            p.fillRect(0,0,width+10,height+10,QColor(219,12,13) if self.mode == 1 else QColor(22,35,51))
            for i in range(16):
                p.fillRect(30+i*32,35,28,28,Qt.white if number & (1<<i) else Qt.black)
            for i,rgb in enumerate(palette):
                p.fillRect(55+i*145,490,118,108,QColor(*rgb))
            x = 35 + (self.counter*13)%(width-200)
            p.fillRect(x,205,110,110,QColor(10,200,230))
            p.fillRect(x+6,211,98,98,QColor(238,80,150))
            p.end()
            frames[number] = perf_counter()

    canvas = Animation()
    canvas.show()
    hwnd = int(canvas.winId())
    w,h = window_rect(hwnd)[2:]

    def switch(mode):
        changed.clear()
        canvas.phase.emit(mode)
        assert changed.wait(3)

    def resources():
        gc.collect()
        return dict(handles=process.num_handles(),rss_mib=round(process.memory_info().rss/2**20,1),
                    threads=process.num_threads())

    def one(tmp, fps, repeat):
        switch(0)
        sleep(.15)
        readings.clear()
        folder=Path(tmp)/f"HD-{fps}-{repeat}.dogscproject"
        recorder = Recorder(CaptureConfig(folder,mode="window",target_id=str(hwnd),fps=fps,
                                          cursor=False,camera=None,microphone=None,system_audio=False))
        then = perf_counter()
        recorder.start()
        start = perf_counter()-recorder.elapsed
        latency = start-then
        try:
            periods=[(0.,start)]
            interval=12.8 if soak else 2.5
            for _ in range(4 if soak else 1):
                sleep(interval)
                recorder.pause()
                paused=recorder.elapsed
                switch(1)
                sleep(.3)
                assert recorder.elapsed==paused
                switch(0)
                sleep(.09)
                recorder.resume()
                periods.append((paused,perf_counter()-recorder.elapsed))
                if soak:
                    print("elapsed",round(paused,3),resources(),flush=True)
            sleep(interval)
        finally:
            end=perf_counter()
            result=recorder.stop()
            finalize=perf_counter()-end
        assert recorder.error is None,recorder.error
        assert not (result.pointer or result.system_audio or result.microphone or result.camera)
        assert (result.width,result.height)==(w&~1,h&~1)
        assert w>=width-3 and h>=height-3,(w,h)
        assert not any(t.is_alive() for t in recorder._threads)
        restored = recover_recording(folder)
        assert abs(restored.duration-result.duration)<.003
        manifest = json.loads((folder/"recovery"/"manifest.json").read_text("utf8"))
        assert manifest["state"]=="complete"
        lag, errors, ids, pts = [],[],[],[]
        with av.open(str(result.screen)) as media:
            assert abs(media.duration/1e6-result.duration)<.004
            for frame in media.decode(video=0):
                rgb = frame.to_ndarray(format="rgb24")
                assert rgb[400,620,0] < 60,"pause leak or unexpected surface"
                fid=sum(int(rgb[49,44+i*32,1] > 120)<<i for i in range(16))
                assert fid in frames, f"Invalid synthetic frame ID {fid}"
                rendered=frames[fid]
                logical=rendered - next(base for when,base in reversed(periods) if when<=frame.time)
                if frame.time>.3 and all(not -.08<frame.time-when<.20 for when,_ in periods):
                    lag.append((frame.time-logical)*1000)
                sample = [rgb[540,111+i*145,:].astype(float) for i in range(len(palette))]
                errors.append(np.asarray(sample) - np.array(palette))
                pts.append(frame.time)
                ids.append(fid)
        errors = np.asarray(errors)
        stats=dict(fps=fps,size=[w,h],duration=result.duration,elapsed=recorder.elapsed,
                   startup_ms=round(latency*1000),close_ms=round(finalize*1000),
                   samples=manifest["receivedFrames"],decoded=len(ids),distinct=len(set(ids)),
                   expected=round(result.duration*fps),dropped=manifest["estimatedDroppedFrames"],
                   median_p95_age_ms=np.percentile(lag,[50,95]).round(2).tolist(),
                   median_p95_ms={k:np.percentile(v,[50,95]).round(2).tolist() for k,v in readings.items()},
                   rgb_mean_error=round(float(np.mean(abs(errors))),2),rgb_max_error=int(np.max(abs(errors))),
                   bytes=result.screen.stat().st_size,encoder=result.encoder,warnings=result.warnings)
        print(json.dumps(stats),flush=True)
        assert np.diff(pts).min()>0
        assert abs(result.duration-recorder.elapsed)<=1/fps+.001
        assert len(set(ids))>max(40,len(ids)*.30)
        assert len(ids)==stats["expected"]-stats["dropped"]
        assert np.max(abs(errors))<14, "Check SDR color matrix"
        assert max(lag)<1500

    def worker():
        try:
            scratch = Path(__file__).parents[1]/"capture"/".build"
            scratch.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="hd-",dir=scratch) as tmp:
                print("before",resources(),flush=True)
                for repeat,fps in enumerate([60] if soak else [30,60,30,60] if full_hd else [30,60]):
                    one(tmp,fps,repeat)
                    sleep(.2)
                    print("after",fps,resources(),flush=True)
                assert not [t for t in threading.enumerate() if t.name.startswith("DogSC-")]
                # FFmpeg is used only through the application-owned PyAV module.
                assert not [p for p in process.children() if p.name().lower() in ("ffmpeg.exe","ffprobe.exe")]
            out["ok"]=True
        except BaseException:
            traceback.print_exc()
        finally:
            canvas.closeTest.emit()

    thread=threading.Thread(target=worker,daemon=True)
    QTimer.singleShot(200,thread.start)
    QTimer.singleShot(180000 if soak else 90000,app.quit)
    app.exec()
    thread.join(2)
    return 0 if out["ok"] else 1


if __name__=="__main__":
    if sys.argv[1:] not in (["--own-window"], ["--own-window","--fhd"], ["--own-window","--fhd","--soak"]):
        raise SystemExit("Pass --own-window to test the dedicated, synthetic 720p animation.")
    raise SystemExit(run("--fhd" in sys.argv,"--soak" in sys.argv))
