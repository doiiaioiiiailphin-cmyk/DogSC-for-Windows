"""Per-recording writer drop monitoring via upstream RecordingQualityWarningMonitor."""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache
from typing import NamedTuple
from weakref import finalize


class QualityNote(NamedTuple):
    title: str
    recent: str
    written: str
    total: str
    help: str


@lru_cache(1)
def _api():
    from engine.native_core import library
    dll = library()
    create, release, consume = dll.dogsc_health_new, dll.dogsc_health_release, dll.dogsc_health_sample
    create.argtypes = []
    create.restype = ct.c_void_p
    release.argtypes = [ct.c_void_p]
    release.restype = None
    consume.argtypes = [ct.c_void_p, ct.c_int32, ct.c_double, ct.c_int64, ct.c_int64,
                        ct.c_int32, ct.c_int32, ct.POINTER(ct.c_uint8), ct.c_int32]
    consume.restype = ct.c_int32
    return create, release, consume


class QualityMeter:
    """UI-thread owner of one Swift warning monitor, reused across pauses."""
    def __init__(self, fps, language):
        self.fps = fps
        self.english = language == "en"
        create, release, self._consume = _api()
        self._handle = create()
        self.close = finalize(self, release, self._handle)
        self._buffer = (ct.c_uint8 * 4096)()

    def sample(self, elapsed, written, dropped, paused=False) -> QualityNote | None:
        if not self.close.alive:
            raise RuntimeError("Closed recording monitor")
        count = self._consume(self._handle, self.fps, elapsed, written, dropped, paused, self.english,
                              self._buffer, len(self._buffer))
        if not 0 <= count <= len(self._buffer):
            raise ValueError("Invalid recording measurement")
        if count:
            return QualityNote(*bytes(self._buffer[:count]).decode("utf-8").split("\n"))
        return None
