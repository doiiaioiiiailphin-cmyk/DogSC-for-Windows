"""Opt-in WASAPI process test. The source process submits only digital silence."""
from __future__ import annotations
import json
import os
from pathlib import Path
import sys
from time import perf_counter

def run():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from PySide6.QtCore import QCoreApplication,QEventLoop,QTimer
    from PySide6.QtMultimedia import QAudioFormat,QAudioSink,QMediaDevices
    from capture._native import AudioInput,apartment
    from concurrent.futures import ThreadPoolExecutor
    import time
    import numpy as np

    app=QCoreApplication([])
    device=QMediaDevices.defaultAudioOutput()
    assert not device.isNull()
    fmt=QAudioFormat()
    fmt.setSampleRate(48000)
    fmt.setChannelCount(2)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    sink=QAudioSink(device,fmt)
    io=sink.start()
    assert io
    timer=QTimer()
    def send():
        space=sink.bytesFree()
        if space>0:
            io.write(bytes(space-space%4))
    timer.timeout.connect(send)
    send()
    timer.start(8)
    def work():
        count=0
        frames=0
        first=last=None
        peak=0.
        with apartment(),AudioInput(True,pid=os.getpid()) as source:
            assert source.rate==48000 and source.channels==2
            start=perf_counter()
            while perf_counter()-start<1.6:
                packet=source.read()
                if packet is None:
                    time.sleep(.003)
                    continue
                if not count:
                    first=packet.ticks
                if last:
                    assert packet.ticks>=last
                last=packet.ticks
                frames+=len(packet.samples)
                peak=max(peak,float(np.max(np.abs(packet.samples))))
                count+=1
        return dict(packets=count,frames=frames,first=first,last=last,peak=peak)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task=pool.submit(work)
            loop=QEventLoop()
            poll=QTimer()
            poll.timeout.connect(lambda:loop.quit() if task.done() else None)
            poll.start(35)
            loop.exec()
            report=task.result()
    finally:
        timer.stop()
        sink.reset()
    print(json.dumps(report))
    assert report['frames']>=48000 and report['peak']<=.0001


if __name__=='__main__':
    run()
