"""Typed bindings to upstream Swift RecorderCore. No reimplementation of easing curves."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
import json
from pathlib import Path
import weakref
import math
import threading

import numpy as np

from .errors import EngineError

_D = c.c_double
_P = c.POINTER(_D)
_N = c.c_ssize_t
_H = c.c_void_p
_I = c.c_int32
_T = c.c_char_p
HERE = Path(__file__).resolve().parent / "recorder_core"
# On Windows libdispatch records the loading thread as its main queue.
# Bind it when the editor imports the engine, before the first background
# thumbnail / media job can load Swift. Keep the heavy core lazy.
_dispatch = (c.CDLL(str(HERE / "dispatch.dll"))
             if threading.current_thread() is threading.main_thread() and (HERE / "dispatch.dll").is_file()
             else None)
MODES = (.7, .9, .42, .18, 0.)
CLICK_IDS = ("ring", "glow", "pulse", "burst", "none")


@lru_cache(maxsize=1)
def library():
    try:
        dll = c.CDLL(str(HERE / "DogSCCore.dll"))
        for name, ret, params in (
            ("core_version", _I, []),
            ("pointer_create", _H, [_P, _N, _T, _N]),
            ("pointer_demo", _H, []),
            ("pointer_free", None, [_H]),
            ("pointer_evaluate", _I, [_H, _D, _I, _I, _P, _P]),
            ("pointer_layout", _I, [_D, _D, _P, _P]),
            ("click_geometry", _I, [_I, _D, _D, _D, _D, _P]),
            ("subtitles", _H, [_I, _T, _N, c.POINTER(_N)]),
            ("free_bytes", None, [_H]),
        ):
            fn = getattr(dll, "dogsc_" + name)
            fn.argtypes = params
            fn.restype = ret
        # Reject a 0.4.4 DLL before passing the new 116-value frame packet.
        if dll.dogsc_core_version() != 40301 or not all(hasattr(dll, symbol) for symbol in (
                "dogsc_media_rotation", "dogsc_straighten_scale", "dogsc_anchor_begin")):
            raise EngineError("DogSC 核心组件版本不匹配。")
        return dll
    except (OSError, AttributeError) as ex:
        raise EngineError("无法加载 DogSC 核心组件。") from ex


def _subtitle(mode, value):
    dll = library()
    data = value.encode("utf-8")
    count = _N()
    ptr = dll.dogsc_subtitles(mode, data, len(data), c.byref(count))
    if not ptr:
        raise ValueError("字幕数据无效。")
    try:
        return c.string_at(ptr, count.value).decode("utf-8")
    finally:
        dll.dogsc_free_bytes(ptr)


def subtitle_decode(srt: str) -> list[dict]:
    return json.loads(_subtitle(0, srt))


def subtitle_encode(cues, secondary=False) -> str:
    filtered = [{"start": v["start"], "duration": v["duration"], "text": v["text"],
                 "second": v.get("second") or ""} for v in cues]
    return _subtitle(2 if secondary else 1, json.dumps(filtered, ensure_ascii=False, allow_nan=False))


def subtitle_clean(text: str) -> str:
    return _subtitle(3, text)


def _mode(value):
    if value in MODES:
        return MODES.index(value)
    return min(range(len(MODES)), key=lambda i: abs(MODES[i] - value))


def _click(mode):
    return CLICK_IDS.index(mode) if mode in CLICK_IDS else 0


def motion_args(style):
    if isinstance(style, (int, float)):
        return _mode(style), 0, 2.8, 450., 66., 0., 2., 1.
    return (_mode(style.get("cursor_smoothing", .7)), _click(style.get("click", "ring")),
            style.get("cursor_mass", 2.8), style.get("cursor_stiffness", 450.),
            style.get("cursor_damping", 66.), style.get("cursor_idle", 0.),
            style.get("cursor_tilt", 2.), float(style.get("cursor_press", True)))


class NativePointer:
    """A Swift track shared for sequential playback and random scrubbing."""
    @classmethod
    def demo(cls):
        track=cls.__new__(cls)
        track.assets=()
        track.ptr=library().dogsc_pointer_demo()
        track._bind()
        return track

    def __init__(self, rows, assets):
        self.assets = tuple(assets)
        data = np.ascontiguousarray(rows, dtype=np.float64)
        if data.ndim != 2 or data.shape[1] != 6 or len(data) < 1:
            raise ValueError("Invalid pointer samples")
        raw = json.dumps(self.assets, ensure_ascii=False).encode("utf8")
        lib = library()
        self.ptr = lib.dogsc_pointer_create(data.ctypes.data_as(_P), len(data), raw, len(raw))
        if not self.ptr:
            raise EngineError("无法读取指针轨道。")
        self._bind()

    def _bind(self):
        lib=library()
        weakref.finalize(self, lib.dogsc_pointer_free, self.ptr)
        self._api = lib.dogsc_pointer_evaluate
        self._last = None

    def evaluate(self, stamp, style):
        args = motion_args(style)
        prior = self._last
        if prior is not None and prior[0] == stamp and prior[1] == args:
            return prior[2]
        if not all(map(math.isfinite, (stamp, *args))):
            raise ValueError("Invalid pointer time or motion parameters")
        out = (_D*10)()
        status = self._api(self.ptr, stamp, args[0], args[1], (_D*6)(*args[2:]), out)
        if status < 0:
            raise EngineError("无法求取指针位置。")
        sample = tuple(out) if status == 2 else tuple(out[:2]) if status == 1 else ()
        self._last = (stamp, args, sample)
        return sample


@lru_cache(maxsize=256)
def pointer_layout(edge, scale, metrics):
    out = (_D*5)()
    if not library().dogsc_pointer_layout(edge, scale, (_D*5)(*metrics), out):
        raise ValueError("Invalid pointer size")
    return tuple(out)


def click_geometry(kind, progress, height, opacity, scale):
    out = (_D*13)()
    if library().dogsc_click_geometry(_click(kind), progress, height, opacity, scale, out):
        return tuple(out)
    return None

@lru_cache(maxsize=9)
def audition(key):
    """Return the original 24 kHz audition and the 160 WaveformBars peaks."""
    import sys
    folder=Path(getattr(sys,"_MEIPASS",Path(__file__).resolve().parents[2]/"dogsc"))/"Resources"
    func=library().dogsc_audition
    func.argtypes=[_T,_T,_H,_N,_P,_N]
    func.restype=_N
    buf=c.create_string_buffer(3*24000*4+44)
    peaks=(_D*160)()
    used=func(key.encode("ascii"),str(folder).encode("utf8"),buf,len(buf),peaks,len(peaks))
    if not (44<used<=len(buf) and buf[:4]==b"RIFF" and buf[8:12]==b"WAVE"):
        raise EngineError(f"无法载入交互音效 {key}")
    data=np.frombuffer(buf[44:used],dtype="<i2").reshape(-1,2)
    return data,tuple(peaks)
