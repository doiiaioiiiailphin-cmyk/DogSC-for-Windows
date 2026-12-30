"""Native DogSC v0.4.3 automatic movements, from recording or timeline clocks."""
from __future__ import annotations

from array import array
import json
from pathlib import Path

from engine.native_auto_zoom import resolve
from .document import uid, number


def _events(path):
    if not path or not Path(path).is_file():
        return
    with open(path,"r",encoding="utf-8-sig") as file:
        for line in file:
            try:
                event=json.loads(line)
                loc=event.get("location") or {}
                stamp,x,y=(number(value,-1) for value in (event.get("time"),loc.get("x"),loc.get("y")))
                if stamp>=0 and 0<=x<=1 and 0<=y<=1:
                    yield stamp,x,y,event.get("kind","move"),event.get("keyboardActivity"),bool(event.get("outsideCaptureClick"))
            except (ValueError,AttributeError):
                continue


def read_events(path):
    for *event,outside in _events(path):
        if not outside:
            yield tuple(event)


def plan(clicks, end, scale=1.6, transition=.7, anticipation=.18):
    """Explicit click lists do not include the capture stop button."""
    samples=array("d")
    for stamp,x,y in clicks:
        samples.extend((stamp,x,y,1.))
    source=dict(id=uid(),begin=0,end=len(samples)//4,offset=0.,sourceStart=0.)
    return resolve(samples,[source],[],mode="clicks",end=end,scale=scale,transition=transition,
                   anticipation=anticipation)


def automatic_zoom(project, scale=1.6, transition=None, *, capture=False, stop_filtered=False):
    """Apply the recording finalizer, or recompute independently per occurrence."""
    from formats.common import uuid_for
    style=project.get("style") or {}
    if transition is None:
        transition=number(style.get("default_zoom_transition"),.7)
    samples=array("d")
    sources={}
    spans=[]
    last_outside=False
    for index,clip in enumerate(project["clips"]):
        rate=number(clip.get("speed"),1.)
        usable=rate>0 and not clip.get("inserted_id")
        path=clip.get("pointer") if usable else None
        start=number(clip.get("in")) if usable else 0.
        sync=(clip.get("sync") or {}).get("pointer") or {}
        delta=number((clip.get("offsets") or {}).get("pointer"))
        offset=number(sync.get("startOffset"),max(-delta,0.))
        source_start=number(sync.get("sourceStartTime"),max(delta,0.))
        key=(clip.get("source_id"),path,offset,source_start)
        if key not in sources:
            entry=dict(id=uid(),begin=len(samples)//4,offset=offset,sourceStart=source_start)
            for t,x,y,kind,keyboard,outside in _events(path):
                if kind in ("leftClick","rightClick"):
                    last_outside=outside
                if not outside and not keyboard:
                    samples.extend((t,x,y,1. if kind=="leftClick" else 2. if kind=="rightClick" else 0.))
            entry["end"]=len(samples)//4
            sources[key]=entry
        speed=rate if usable else 1.
        spans.append(dict(id=uuid_for(clip.get("id") or f"segment-{index}"),source=sources[key]["id"],
                          start=start,duration=clip["duration"]*speed,rate=speed))
    return resolve(samples,list(sources.values()),spans,mode="capture" if capture else "timeline",
                   end=project["duration"],scale=scale,transition=transition,
                   easing=style.get("default_zoom_easing","spring"),anticipation=.5,
                   discard_stop=not (last_outside or stop_filtered))
