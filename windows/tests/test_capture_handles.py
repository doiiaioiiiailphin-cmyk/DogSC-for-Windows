"""Compare repeated synthetic WGC recordings in fresh vs. reused COM workers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes as c
import gc
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
import threading
from time import perf_counter, sleep
import traceback


def run():
    import av
    import psutil
    from PySide6.QtCore import Qt,QTimer,Signal
    from PySide6.QtWidgets import QApplication,QWidget

    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from capture import CaptureConfig,Recorder
    from capture._native import apartment
    from capture.recording import VideoInput

    app=QApplication([])
    class Pattern(QWidget):
        finish=Signal()

    widget=Pattern(None,Qt.Tool|Qt.FramelessWindowHint|Qt.WindowDoesNotAcceptFocus|Qt.WindowTransparentForInput)
    widget.setAttribute(Qt.WA_ShowWithoutActivating)
    widget.setAttribute(Qt.WA_TransparentForMouseEvents)
    widget.resize(320,180)
    widget.setWindowTitle("DogSC • test process owned window")
    widget.setStyleSheet("background:#2f5577;")
    widget.finish.connect(app.quit)
    rect=app.primaryScreen().availableGeometry()
    widget.move(rect.right()-16,rect.bottom()-24)
    widget.show()
    hwnd=int(widget.winId())
    process=psutil.Process()
    process_handle=c.windll.kernel32.GetCurrentProcess
    process_handle.restype=c.c_void_p
    gui_count=c.windll.user32.GetGuiResources
    gui_count.argtypes=(c.c_void_p,c.c_uint)
    loops=16
    result={"ok":False}
    video_calls=[0,0]
    old_open,old_close=VideoInput.__enter__,VideoInput.__exit__
    def opened(source):
        video_calls[0]+=1
        return old_open(source)
    def closed(source,*exc):
        old_close(source,*exc)
        assert not source.handle
        video_calls[1]+=1
    VideoInput.__enter__,VideoInput.__exit__=opened,closed

    def stats():
        gc.collect()
        memory=process.memory_info()
        return dict(handles=process.num_handles(),threads=process.num_threads(),
                    GDI=gui_count(process_handle(),0),USER=gui_count(process_handle(),1),
                    privateMB=round(memory.private/1e6,2),rssMB=round(memory.rss/1e6,2))

    def capture(factory,folder,k):
        rec=factory(CaptureConfig(folder/k,mode="window",target_id=str(hwnd),fps=30,
                                  cursor=False,system_audio=False,microphone=None,camera=None))
        begin=perf_counter()
        rec.start()
        latency=round((perf_counter()-begin)*1000,2)
        sleep(.18)
        end=perf_counter()
        media=rec.stop()
        closing=round((perf_counter()-end)*1000,2)
        assert not (media.pointer or media.microphone or media.system_audio or media.camera or rec.error)
        assert not any(t.is_alive() for t in rec._threads)
        assert rec._video.file.closed and rec._video.stream is rec._video.mux is None
        with av.open(str(media.screen)) as reader:
            frame=next(reader.decode(video=0)).to_ndarray(format="rgb24")
            r,g,b=map(int,frame[frame.shape[0]//2,frame.shape[1]//2])
            assert abs(r-47)<8 and abs(g-85)<8 and abs(b-119)<8,(r,g,b)
        assert video_calls[0]==video_calls[1]
        return latency,closing,media.encoder

    def series(factory,folder,label):
        startup,closing=[],[]
        capture(factory,folder,label+"-warmup")
        sleep(.5)
        before=stats()
        count=[]
        for i in range(loops):
            a,b,encoder=capture(factory,folder,label+str(i))
            startup.append(a)
            closing.append(b)
            sleep(.12)
            row=stats()
            count.append(row["handles"])
        after=stats()
        summary=dict(kind=label,encoder=encoder,before=before,after=after,
                     handles=count,handleDelta=after["handles"]-before["handles"],
                     startMedianMs=round(median(startup),2),stopMedianMs=round(median(closing),2),
                     totalOpened=video_calls[0],totalClosed=video_calls[1])
        print(json.dumps(summary),flush=True)

    def worker():
        try:
            root=Path(__file__).parents[1]/"capture"/".build"
            root.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="handles-",dir=root) as tmp:
                folder=Path(tmp)
                series(Recorder,folder,"fresh")
                with ThreadPoolExecutor(1,thread_name_prefix="WGC-test") as pool:
                    class Reuse(Recorder):
                        def _video_loop(self,role):
                            pool.submit(super()._video_loop,role).result(timeout=25)
                    # Keep only the MTA initialized across jobs. Every actual
                    # WGC, encoder, staging and file object is closed per job.
                    ctx=apartment()
                    pool.submit(ctx.__enter__).result()
                    try:
                        series(Reuse,folder,"one-MTA")
                    finally:
                        pool.submit(ctx.__exit__,None,None,None).result()
                print("after executor shutdown",stats(),flush=True)
                for seconds in (5,25):
                    sleep(seconds)
                    print("idle",seconds,stats(),flush=True)
                assert not any(t.name.startswith(("DogSC-","WGC-test")) for t in threading.enumerate())
            result["ok"]=True
        except BaseException:
            traceback.print_exc()
        finally:
            VideoInput.__enter__,VideoInput.__exit__=old_open,old_close
            widget.finish.emit()

    thread=threading.Thread(target=worker,daemon=True)
    QTimer.singleShot(200,thread.start)
    QTimer.singleShot(180000,app.quit)
    app.exec()
    thread.join(1)
    return 0 if result["ok"] else 1


if __name__=="__main__":
    if sys.argv[1:]!=["--own-window"]:
        raise SystemExit("Pass --own-window to record only a synthetic color pattern.")
    raise SystemExit(run())

