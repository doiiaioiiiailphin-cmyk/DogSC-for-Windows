"""RecorderCore activity timing. Input consists of anonymous source clocks and activity enums."""
from __future__ import annotations

import ctypes as c
from bisect import bisect_left
from functools import lru_cache
import json

from .native_core import library


@lru_cache(maxsize=1)
def _api():
    fn=library().dogsc_keyboard_clips
    fn.argtypes=[c.c_char_p,c.c_ssize_t,c.POINTER(c.c_ssize_t)]
    fn.restype=c.c_void_p
    return fn


def runs(clips):
    """KeyboardHintIndex's continuous source ranges, regardless of playback rate."""
    previous=None
    for index,clip in enumerate(clips):
        duration=float(clip["duration"])
        start=float(clip.get("in",0.))
        rate=float(clip.get("speed",1.))
        at=float(clip["start"])
        source=clip.get("source_id") or (clip.get("pointer"),clip.get("path"))
        usable=bool(rate>0 and not clip.get("inserted_id"))
        if (not usable or previous is None or previous[0]!=source
            or abs(start-previous[1])>=1e-7 or abs(at-previous[2])>=1e-7):
            run=index
        yield run,clip
        previous=(source,start+rate*duration,at+duration) if usable else None


def limits(project,item):
    """Re-evaluate after every trim or insertion. No clip ID is cached here."""
    clocks={}
    for group,clip in runs(project["clips"]):
        if group not in clocks:clocks[group]=[clip["start"],0.]
        clocks[group][1]=clip["start"]+clip["duration"]
    a=item["start"]
    left,right=next(((start,end) for start,end in clocks.values() if start<=a<end),(0.,project["duration"]))
    for e in project["effects"]:
        if e.get("type")!="key" or e["id"]==item["id"]:continue
        if e["start"]<a:left=max(left,e["start"]+e["duration"])
        else:right=min(right,e["start"])
    return min(left,a),max(right,a+item["duration"])


def resolve(project,windows,edits):
    from formats.common import uuid_for
    from .keyboard import recorded,marker_id,_hint
    spans=[]
    events_seen=False
    for run,clip in runs(project.get("clips",())):
        rate=float(clip.get("speed",1.))
        inserted=rate<=0 or bool(clip.get("inserted_id"))
        if inserted:rate=1.
        start=float(clip.get("in",0.))
        events=[dict(time=start+(instant-clip["start"])*rate,activity=activity)
                for instant,tick,activity in recorded(clip)] if not inserted else []
        events_seen|=bool(events)
        spans.append(dict(id=uuid_for(clip.get("id") or f"segment-{len(spans)}"),source=marker_id(f"run-{run}"),
                          start=start,duration=float(clip["duration"])*rate,rate=rate,events=events))
    if not spans or not events_seen and not (edits or {}).get("parts"):return []
    raw=json.dumps(dict(spans=spans,edits=edits or None),separators=(",",":"),allow_nan=False).encode("utf8")
    n=c.c_ssize_t()
    addr=_api()(raw,len(raw),c.byref(n))
    if not addr:return None
    try:
        result=json.loads(c.string_at(addr,n.value))
    finally:
        library().dogsc_free_bytes(addr)
    ticks_by_part={}
    groups={}
    edits=edits or {}
    for segment,parts in (edits.get("parts") or {}).items():
        overrides=(edits.get("segments") or {}).get(segment,{})
        # A long take may have thousands of activity edits. Each part only
        # references ticks from its own timing group and half-open source span.
        by_group={}
        for stamp,edit in overrides.items():
            group=edit.get("timingGroup")
            if group:
                by_group.setdefault(uuid_for(group),[]).append(int(stamp))
        for ticks in by_group.values():
            ticks.sort()
        for part in parts:
            ident=uuid_for(part["id"])
            group=groups[ident]=uuid_for(part["group"])
            ticks=by_group.get(group,())
            left=bisect_left(ticks,part["start"],key=lambda stamp:stamp/1e6)
            right=bisect_left(ticks,part["end"],lo=left,key=lambda stamp:stamp/1e6)
            ticks_by_part.setdefault(ident,[]).extend(ticks[left:right])
    hints=[]
    seen=set()
    for row in result:
        if row["end"]<=row["start"]:continue
        if row["timed"]:
            key=row["id"]
            group=groups.get(key,key)
            ticks=sorted(ticks_by_part.get(key,()))
        else:
            ticks=row["ticks"]
            key=group=marker_id(f'{row["id"]}:{ticks[0]}')
        if key in seen:key=marker_id(f'{key}:{row["start"]}')
        seen.add(key)
        hints.append(_hint(row["activity"],row["start"],row["end"],key,group,row["edit"],ticks,windows))
    return hints

