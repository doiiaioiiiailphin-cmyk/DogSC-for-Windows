"""Bridge to the upstream picker geometry compiled in DogSCCore.dll."""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainterPath

from .geometry import Box


@lru_cache(maxsize=1)
def _api():
    from engine.native_core import library
    call = library().dogsc_framing
    ptr = ct.POINTER(ct.c_double)
    call.argtypes = [ct.c_int32,ptr,ct.c_int32,ptr,ct.c_int32]
    call.restype = ct.c_int32
    return call


@lru_cache(maxsize=128)
def _run(operation,*values):
    size = len(values)
    data = (ct.c_double*size)(*values)
    result = (ct.c_double*160)()
    count = _api()(operation,data,size,result,len(result))
    if not 0 <= count <= len(result):
        raise ValueError("Invalid capture geometry")
    return tuple(result[:count])


def path(kind,rect,*options):
    op = {"thirds":0,"handles":1,"brackets":2}[kind]
    values = _run(op,*rect.getRect(),*options)
    result = QPainterPath()
    for i in range(0,len(values),5):
        command,cx,cy,x,y = values[i:i+5]
        if command == 0:
            result.moveTo(x,y)
        elif command == 1:
            result.lineTo(x,y)
        else:
            result.quadTo(cx,cy,x,y)
    return result


def place(kind,available,target,*options):
    # NSView is bottom-left, Qt is top-left. Negating the vertical axis also
    # preserves offsets when the primary monitor starts at negative coordinates.
    op = {"region":3,"window":4,"device":5,"tour":9}[kind]
    def flipped(r):
        return r.x(),-r.y()-r.height(),r.width(),r.height()
    if kind == "tour":
        obstacle, size = options
        options = (*flipped(obstacle), size.width(), size.height())
    x,y,w,h = _run(op,*flipped(available),*flipped(target),*options)
    return QRectF(x,-y-h,w,h)


def island(width, height, *, compact=False, warning=False, keyboard=False):
    """The live target dimensions, current clock offset, and reveal progress."""
    w, h, clock, progress = _run(10, 0., 0., width, height, compact, warning, keyboard)
    return int(w), int(h), clock, progress


def focus(bounds, target):
    return QRectF(*_run(11, *bounds.getRect(), *target.getRect()))


def preset(bounds,box,ratio):
    result = _run(6,*bounds.rect,*(box.rect if box else (0.,0.,0.,0.)),ratio)
    return Box(*map(round,result))


def resize(bounds,box,w,h,ratio):
    result = _run(7,*bounds.rect,*box.rect,w,h,ratio or 0.)
    return Box(*map(round,result))


def drag(bounds,origin,cursor,base,handle,ratio):
    x0,y0 = origin
    x,y = cursor
    if not base or not handle:
        anchor = origin
        direction = (-1 if x < x0 else 1, -1 if y < y0 else 1)
        original = 0,0
    elif handle == "move":
        return base.move(x-x0,y-y0,bounds)
    else:
        dx = 1 if "r" in handle else -1 if "l" in handle else 0
        dy = 1 if "b" in handle else -1 if "t" in handle else 0
        direction = dx,dy
        ax = base.cx-dx*base.w/2
        ay = base.cy-dy*base.h/2
        anchor = ax,ay
        x,y = ax+dx*base.w+x-x0,ay+dy*base.h+y-y0
        original = base.w,base.h
    result = _run(8,*bounds.rect,*anchor,x,y,*direction,*original,ratio or 0.)
    return Box(*map(round,result))
