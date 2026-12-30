"""Opt-in activity markers. The only event the worker can return is a boolean."""
from __future__ import annotations
import ctypes as c
from ctypes import wintypes
from threading import Event, Thread
from contextlib import contextmanager
from ._native import apartment
from . import devices


class FieldActivity:
    def __init__(self, hwnd, bounds, clock):
        self.hwnd, self.bounds, self.clock = hwnd, bounds, clock
        self.stop = Event()
        self.indication = None
        self.thread = Thread(target=self._listen, name="DogSC-Activity", daemon=True)

    def _listen(self):
        with apartment() as dll, devices.physical_pixels():
            dll.dc_hint_open.argtypes=[wintypes.HWND,c.POINTER(wintypes.RECT)]
            dll.dc_hint_open.restype=c.c_void_p
            dll.dc_hint_poll.argtypes=[c.c_void_p,c.c_int]
            dll.dc_hint_poll.restype=c.c_int
            dll.dc_hint_close.argtypes=[c.c_void_p]
            dll.dc_hint_close.restype=None
            x,y,w,h=self.bounds or (0,0,0,0)
            rect=wintypes.RECT(x,y,x+w,y+h)
            handle=dll.dc_hint_open(self.hwnd,c.byref(rect))
            if not handle:
                return
            try:
                previous_span=None
                while not self.stop.is_set():
                    _,span=self.clock.snapshot()
                    if previous_span is not None and span is not None and previous_span!=span:
                        # Pause and resume can both occur between polls. Drop the
                        # old subscription before acknowledging the new interval.
                        dll.dc_hint_poll(handle,0)
                        self.indication=None
                    previous_span=span
                    if dll.dc_hint_poll(handle,int(span is not None)) and span is not None:
                        if span==self.clock.snapshot()[1]:
                            self.indication=span
                    self.stop.wait(.048 if span is not None else .12)
            finally:
                dll.dc_hint_close(handle)

    def take(self,span):
        changed=self.indication
        self.indication=None
        return span is not None and span==changed


@contextmanager
def activity(enabled, hwnd, bounds, clock):
    if not enabled:
        yield None
        return
    source=FieldActivity(hwnd,bounds,clock)
    source.thread.start()
    try:
        yield source
    finally:
        source.stop.set()
        source.thread.join(2.)
