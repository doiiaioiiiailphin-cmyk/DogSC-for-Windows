"""Clock and control image adapters for the measured SwiftUI presentations.

MotionViews sampled the actual Animation.animate callbacks using the original
SpringMotion properties in a SwiftUI host. No Qt easing or fitted curves.
"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
from zipfile import ZipFile
from PySide6.QtCore import QAbstractAnimation, QCoreApplication
from PySide6.QtGui import QImage, QPainterPath

ASSET=Path(__file__).with_name("ui_motion.zip")
ALIASES={"micro":"contact","hover":"contact","lift":"standard","panel":"standard",
         "settle":"standard","interactive":"snappy","monoIn":"libraryEnter"}


@lru_cache(maxsize=1)
def source():
    file=ZipFile(ASSET)
    table=json.loads(file.read("motion.json"))
    library=json.loads((ASSET.parent/"studio"/"project_assets.json").read_bytes())
    if library["hz"] != table["hz"]:
        raise ValueError("Unexpected SwiftUI sampling rate")
    table["values"].update(library["springs"])
    return file,table["hz"],table["values"]


@lru_cache(maxsize=300)
def _read(key):
    image=QImage.fromData(source()[0].read(key),"PNG")
    if image.isNull():
        raise ValueError("Unreadable SwiftUI control "+key)
    return image


def plate(name,dark,dpr):
    return _read(f"{name}-{'dark' if dark else 'light'}-{2 if dpr>1 else 1}x.png")


def reduced():
    app=QCoreApplication.instance()
    return bool(app and app.property("dogsc.reducedMotion"))


@lru_cache(maxsize=1)
def _contours():
    return json.loads(source()[0].read("upstream/corners.json"))


def continuous(rect,radius,half=0):
    """SwiftUI RoundedRectangle, with inset measured in half points."""
    # QPainterPath is implicitly shared. Return a private value, since
    # controls may append an inset path to punch out a border.
    return QPainterPath(_placed_contour(rect.x(),rect.y(),rect.width(),rect.height(),radius,half))


@lru_cache(maxsize=512)
def _placed_contour(x,y,w,h,radius,half):
    radius=f"{radius:g}"
    half=f"{half:g}"
    exact=f"{radius}-{half}-{w:g}-{h:g}"
    table=_contours()
    commands=table.get(exact)
    if commands is None and w>=h:commands=table.get(f"{radius}-{half}-160-{h:g}")
    measured_height=commands is not None
    known=exact in table
    def place(v,axis):
        dim=(160,96)[axis]
        length=(w,h)[axis]
        if not known and not (axis and measured_height):
            if v==dim/2:v=length/2
            elif v>dim/2:v=length-(dim-v)
        return v+(x,y)[axis]
    if commands is None:commands=table[f"{radius}-{half}-160-96"]
    path=QPainterPath()
    ops=(path.moveTo,path.lineTo,path.quadTo,path.cubicTo,path.closeSubpath)
    for op,*coords in commands:
        ops[int(op)](*(place(v,i%2) for i,v in enumerate(coords)))
    return path


def duration(name):
    _,hz,values=source()
    return (len(values[ALIASES.get(name,name)])-1)/hz


def value(name,seconds):
    _,hz,values=source()
    samples=values[ALIASES.get(name,name)]
    return samples[max(0,min(len(samples)-1,int(seconds*hz+.5)))]


class Motion(QAbstractAnimation):
    def __init__(self,parent,name,changed,start=0.):
        super().__init__(parent)
        self.name=name
        self.changed=changed
        self.current=self.begin=self.end=float(start)
        self.instant=False

    def play(self,end=1.,start=None):
        self.stop()
        self.begin=self.current if start is None else float(start)
        self.end=float(end)
        self.instant=reduced() or self.begin==self.end
        self.start()
        return self

    def duration(self):
        return 0 if self.instant else math.ceil(duration(self.name)*1000)

    def updateCurrentTime(self,ms):
        if ms>=self.duration():
            self.current=self.end
        else:
            self.current=self.begin+(self.end-self.begin)*value(self.name,ms*.001)
        self.changed(self.current)


@lru_cache(maxsize=1)
def _window_api():
    import ctypes as c
    from engine.native_core import library
    dll=library()
    double=c.c_double
    point=c.POINTER(double)
    opacity=dll.dogsc_window_opacity
    opacity.restype=double
    opacity.argtypes=[c.c_int32,double]
    rect=dll.dogsc_island_rect
    rect.restype=None
    rect.argtypes=[point,point,double,point]
    return opacity,rect,double*4


def window_opacity(enter,fraction):
    return _window_api()[0](int(bool(enter)),fraction)


def island_rect(start,end,fraction):
    from PySide6.QtCore import QRect
    _,rect,record=_window_api()
    result=record()
    rect(record(*start.getRect()),record(*end.getRect()),fraction,result)
    return QRect(*map(int,result))


@lru_cache(maxsize=4)
def _switch_times(dark,high=False):
    folder=("switch2-" if high else "switch-")+("dark" if dark else "light")
    return folder,tuple(json.loads(source()[0].read(folder+"/times.json")))


@lru_cache(maxsize=256)
def _switch_slice(folder,index,row):
    film=_read(f"{folder}/{index}.png")
    height=film.height()//4
    return film.copy(0,height*row,film.width(),height)


class SwitchFilm(QAbstractAnimation):
    """Timed bitmap samples of SkySwitchTrack, including both directions and hover."""
    def __init__(self,button,registry=None,key=None):
        super().__init__(button)
        self.button=button
        self.registry=registry
        self.key=key
        self.button.toggled.connect(self.play)
        if registry is not None and key in registry:
            from time import monotonic
            state,began=registry[key]
            elapsed=int((monotonic()-began)*1000)
            if 0<=elapsed<self.duration() and state==button.isChecked() and not reduced():
                self.start()
                self.setCurrentTime(elapsed)
            else:registry.pop(key,None)

    def duration(self):
        return math.ceil(1000*max(_switch_times(t,self.button.devicePixelRatioF()>1)[1][-1] for t in (True,False)))

    def play(self,state):
        from time import monotonic
        self.stop()
        if not self.button.isVisible() or reduced():return
        if self.registry is not None:
            self.registry[self.key]=(bool(state),monotonic())
        self.start()

    def updateCurrentTime(self,ms):
        self.button.update()

    def frame(self,dark,hovered=False,pressed=False):
        from bisect import bisect_right
        state=self.button.isChecked()
        if self.state()==QAbstractAnimation.State.Running and not reduced() and not pressed:
            folder,times=_switch_times(bool(dark),self.button.devicePixelRatioF()>1)
            index=max(0,bisect_right(times,self.currentTime()/1000.)-1)
            return _switch_slice(folder,index,int(not state)+2*int(hovered))
        return plate(f"toggle-{int(state)}-{int(hovered)}-{int(pressed)}",dark,self.button.devicePixelRatioF())
