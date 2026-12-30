"""Immutable draw graph from the official OpeningRenderer.swift."""
from __future__ import annotations
import ctypes as c
from functools import lru_cache
from .native_core import library
from .errors import EngineError

PRESETS=("spotlight","triptych","headline")
_COLUMNS=16
_CAPACITY=32
_PACKET=c.c_double*(_CAPACITY*_COLUMNS)
_HEADER=c.c_double*10


@lru_cache(maxsize=1)
def _api():
    function=library().dogsc_opening
    pointer=c.POINTER(c.c_double)
    function.argtypes=[c.c_int32,pointer,c.c_char_p,pointer,c.c_ssize_t]
    function.restype=c.c_ssize_t
    return function


def graph(preset, width, height, time, seconds, focus=(.5,.5), text="", bounds=(0.,0.,0.,0.)):
    if preset not in PRESETS or not (0<=time<seconds):return ()
    key=PRESETS.index(preset)
    params=_HEADER(width,height,time,seconds,*focus,*bounds)
    buffer=_PACKET()
    n=_api()(key,params,text.encode("utf8"),buffer,len(buffer))
    if not 0<n<=_CAPACITY:raise EngineError("开场画面生成失败。")
    return tuple((int(buffer[i]),tuple(map(int,buffer[i+1:i+4])),tuple(buffer[i+4:i+8]),tuple(buffer[i+8:i+16]))
                 for i in range(0,n*_COLUMNS,_COLUMNS))


@lru_cache(maxsize=1)
def _stage_api():
    fn=library().dogsc_opening_stage
    p=c.POINTER(c.c_double)
    fn.argtypes=[c.c_char_p,c.c_ssize_t,p,p,c.c_ssize_t]
    fn.restype=c.c_int32
    return fn


def stage(values,time,has_camera=False,has_sticker=False,domain=1.,width=0.,index=-1,prev=0.,curr=0.):
    """Original stage view modifiers and timeline bars in element order, in points."""
    import json
    from formats.styles import _opening_sequence
    data=json.dumps(_opening_sequence(values),ensure_ascii=False,allow_nan=False).encode("utf-8")
    out=(c.c_double*48)()
    args=(c.c_double*8)(time,has_camera,has_sticker,domain,width,index,prev,curr)
    if not _stage_api()(data,len(data),args,out,len(out)):raise EngineError("开场预览生成失败。")
    return tuple(out)
