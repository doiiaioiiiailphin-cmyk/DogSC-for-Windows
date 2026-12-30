"""Opt-in, transient previews. Never open until the user selects the source."""
from __future__ import annotations

from collections import deque
from threading import Event, Lock, Thread
from time import monotonic

import numpy as np

from ._media import camera_rgb, peak
from .beauty import FaceTracker
from ._native import AudioInput, VideoInput, apartment
from .model import CaptureError


class _Preview:
    def __init__(self, device_id: str):
        self.device_id = device_id
        self.error: str | None = None
        self._cancel = Event()
        self._thread = None
        self._lock = Lock()

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._cancel.clear()
            self.error = None
            self._thread = Thread(target=self._work, name="DogSC-" + type(self).__name__, daemon=True)
            self._thread.start()

    def _work(self):
        try:
            with apartment():
                self._run()
        except Exception as e:
            if not self._cancel.is_set():
                self.error = str(e)

    def stop(self):
        self._cancel.set()
        if self._thread:
            self._thread.join(4)
            if self._thread.is_alive():
                self.error = "设备未能及时关闭，请等待设备释放后重试。"
        with self._lock:
            self._clear()

    def _clear(self):
        pass


class MicMeter(_Preview):
    def __init__(self, device_id: str = ""):
        super().__init__(device_id)
        self.mic_level = 0.

    def _clear(self):
        self.mic_level = 0.

    def _run(self):
        with AudioInput(False, self.device_id) as device:
            while not self._cancel.is_set():
                packet = device.read()
                if self._cancel.is_set():
                    return
                if packet is None:
                    self._cancel.wait(.005)
                    self.mic_level *= .96
                else:
                    current = peak(packet.samples)
                    with self._lock:
                        if not self._cancel.is_set():
                            self.mic_level = max(self.mic_level * .94, current)


class _CameraCadence:
    """CameraRuntimeFormatMonitor.swift, with the MF host clock in 100 ns ticks."""
    def __init__(self):
        self.times = deque(maxlen=31)
        self.report = None
        self.report_time = 0

    def observe(self, sample, duration):
        self.times.append(sample.ticks)
        interval = self.times[-1] - self.times[0]
        if len(self.times)>=8 and interval>0:
            count = len(self.times)-1
        elif duration>0:
            interval,count = duration,1
        else:
            return self.report
        # Swift .rounded() rounds half-up on this positive rate.
        rate = ((count*100_000_000+interval//2)//interval)/10.
        current = (sample.width,sample.height,rate)
        if (self.report is None or self.report[:2]!=current[:2] or
                (sample.ticks-self.report_time>=10_000_000 and abs(self.report[2]-rate)>=.5)):
            self.report = current
            self.report_time = sample.ticks
        return self.report


class CameraPreview(_Preview):
    def __init__(self, device_id: str = "", resolution: tuple[int, int] | None = None,
                 mirror: bool = False, beauty: float = 0., whitening: float = 0.):
        super().__init__(device_id)
        self.resolution = resolution or (1920,1080)
        self._requested = resolution
        self.mirror = mirror
        self.beauty = beauty
        self.whitening = whitening
        self._frame = None
        self.available_resolutions: tuple[tuple[int, int], ...] = ()
        self.runtime_format: tuple[int, int, float] | None = None

    def _clear(self):
        self._frame = None
        self.available_resolutions = ()
        self.runtime_format = None

    def frame(self) -> np.ndarray | None:
        """Latest RGB frame. No backing array is reused by the native reader."""
        return self._frame

    def _run(self):
        with VideoInput("camera", self.device_id, (0,0,0,0), 30, self._requested) as device:
            if self._cancel.is_set():
                return
            sizes = device.camera_resolutions()
            with self._lock:
                if self._cancel.is_set():
                    return
                self.available_resolutions = sizes
            cadence = _CameraCadence()
            tracker = FaceTracker()
            last = monotonic()
            while not self._cancel.is_set():
                sample = device.read()
                if self._cancel.is_set():
                    return
                if sample is None:
                    if monotonic() - last > 8:
                        raise CaptureError("摄像头未返回画面，请检查设备权限和占用情况。")
                    self._cancel.wait(.006)
                else:
                    last = monotonic()
                    display = cadence.observe(sample,device.camera_duration())
                    rgb = camera_rgb(sample, self.mirror, self.beauty, self.whitening, tracker=tracker)
                    # A slow driver or filter may return after stop() timed out.
                    # Never republish a late frame or its format after clearing.
                    with self._lock:
                        if self._cancel.is_set():
                            return
                        self.runtime_format, self._frame = display, rgb
