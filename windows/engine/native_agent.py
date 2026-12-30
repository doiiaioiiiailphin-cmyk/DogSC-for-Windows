"""UI-thread binding to the v0.4.3 AgentTimelineFocus, layout and layer code."""
from __future__ import annotations

import ctypes as c
import json
import threading
import time
import weakref
from functools import lru_cache

from .errors import EngineError
from .native_core import library


@lru_cache(maxsize=1)
def _api():
    dll = library()
    for name, result, args in (
        ("new", c.c_void_p, ()),
        ("release", None, (c.c_void_p,)),
        ("step", c.c_int32, (c.c_void_p, c.c_double, c.c_char_p, c.c_int32, c.c_void_p, c.c_int32)),
    ):
        entry = getattr(dll, "dogsc_agent_" + name)
        entry.argtypes = args
        entry.restype = result
    return dll


class AgentTimeline:
    """One transient layer tree per timeline, operated by its owning thread."""

    def __init__(self):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Timeline feedback must be created on the GUI thread")
        self._thread = threading.get_ident()
        self._api = _api()
        self._ptr = self._api.dogsc_agent_new()
        self._release = weakref.finalize(self, self._api.dogsc_agent_release, self._ptr)
        self._buffer = c.create_string_buffer(32768)

    def step(self, now=None, **inputs):
        if self._thread != threading.get_ident() or not self._release.alive:
            raise RuntimeError("Invalid timeline feedback session")
        raw = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        when = time.monotonic() if now is None else float(now)
        step = self._api.dogsc_agent_step
        length = step(self._ptr, when, raw, len(raw), self._buffer, len(self._buffer))
        if not 0 < length <= 64 << 20:
            raise EngineError("Invalid timeline feedback parameters")
        if length > len(self._buffer):
            self._buffer = c.create_string_buffer(length)
            if step(self._ptr, when, None, 0, self._buffer, length) != length:
                raise EngineError("Incomplete timeline feedback")
        return json.loads(self._buffer[:length])

    def close(self):
        self._release()
