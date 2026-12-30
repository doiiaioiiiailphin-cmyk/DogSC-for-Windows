"""DogSC timeline previews in 60 Hz output-frame intervals.

A media piece can cover a larger span than its remaining visible ranges. Clearing
one clip must not invalidate unrelated ranges of that same verified video.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from tempfile import mkstemp

from .cache_store import Block, _LOCK, _block_sizes, _regular, _safe, normalize_ranges
from .canvas_size import preview_size
from .errors import EngineError, check_cancel

RATE = 60


def enabled(project):
    return bool((project.get("_cache") or {}).get("timeline_preview"))


def dimensions(project):
    return (*preview_size(project), RATE)


def first(time):
    return math.ceil(time*RATE-1.e-7)


def merge(intervals):
    result=[]
    for a,b in sorted(intervals):
        if a>=b:
            continue
        if result and a<=result[-1][1]:
            result[-1]=(result[-1][0],max(b,result[-1][1]))
        else:
            result.append((a,b))
    return result


def frames(intervals, duration=86400.):
    """TimelinePreviewRange.frames, with the current document's end as an upper bound."""
    upper=min(86400.,duration)
    values=[]
    for start,end in normalize_ranges(intervals) if intervals is not None else [(0.,upper)]:
        if not (math.isfinite(start) and math.isfinite(end)):
            continue
        start,end=max(0.,start),min(upper,end)
        if start<end:
            a=first(start)
            values.append((a,max(a+1,first(end))))
    return merge(values)


def spans(intervals,duration=86400.):
    return [(a/RATE,min(duration,b/RATE)) for a,b in intervals if a/RATE<duration]


def subtract(whole,removed):
    holes=merge(removed)
    result=[]
    index=0
    for a,b in merge(whole):
        while index<len(holes) and holes[index][1]<=a:
            index+=1
        while index<len(holes) and holes[index][0]<b:
            left,right=holes[index]
            if left>a:
                result.append((a,left))
            a=max(a,right)
            if a>=b:
                break
            index+=1
        if a<b:
            result.append((a,b))
    return result


def _block(a,b,duration):
    return Block(a,b-a,a/RATE,min(duration,b/RATE))


def splits(project,intervals):
    """Split on cuts, with a 3s limit, or 0.5s when rendering a motion page."""
    duration=project["duration"]
    cuts=sorted({first(max(0.,c["start"])) for c in project["clips"]})
    pages=frames([(e["start"],e["start"]+e["duration"]) for e in project.get("effects",())
                  if e.get("type")=="motion"]+[
                  (c["start"],c["start"]+c["duration"]) for c in project["clips"]
                  if c.get("motion_path") or c.get("html_path") or c.get("inserted_kind")=="motion"],duration)
    index=0
    for start,end in intervals:
        stop=min(end,first(duration))
        while start<stop:
            cut=bisect_right(cuts,start)
            limit=min(stop,cuts[cut] if cut<len(cuts) else stop,start+3*RATE)
            while index<len(pages) and pages[index][1]<=start:
                index+=1
            if index<len(pages) and pages[index][0]<limit:
                limit=min(limit,start+RATE//2)
            yield _block(start,limit,duration)
            start=limit


@dataclass(frozen=True)
class Piece:
    path: Path
    part: Block
    visible: tuple
    size: int


def _visible(path,part):
    side=path.with_suffix(".ranges.json")
    try:
        info=side.lstat()
    except FileNotFoundError:
        return ((part.first,part.first+part.count),)
    if not _regular(info) or info.st_size>8_192:
        return ()
    try:
        values=json.loads(side.read_bytes())
        if (not isinstance(values,list) or len(values)>part.count or
            any(not isinstance(pair,list) or len(pair)!=2 or not all(type(v) is int for v in pair)
                or not part.first<=pair[0]<pair[1]<=part.first+part.count for pair in values)):
            return ()
        return tuple(merge(values))
    except (OSError,UnicodeError,ValueError,RecursionError):
        return ()


def _write_visible(path,intervals):
    side=path.with_suffix(".ranges.json")
    if not _safe(side):
        raise EngineError("缓存目录含有重解析点，请使用普通本地目录。")
    fd,raw=mkstemp(prefix=".preview-",suffix=".tmp",dir=path.parent)
    temp=Path(raw)
    try:
        with os.fdopen(fd,"wb") as data:
            data.write(json.dumps(intervals,separators=(",",":")).encode("ascii"))
        temp.replace(side)
    finally:
        temp.unlink(missing_ok=True)


def published(path):
    # A previously partially-cleared piece may have the exact requested bounds.
    with _LOCK:
        side=path.with_suffix(".ranges.json")
        if not _safe(side):
            raise EngineError("缓存目录含有重解析点，请使用普通本地目录。")
        side.unlink(missing_ok=True)


def catalog(cache,profile):
    if not cache.enabled:
        return
    folder=cache.folder("preview")
    if (not all(_safe(p) for p in (cache.base.parent,cache.base,folder.parent,folder))
            or not folder.is_dir()):
        return
    total=first(profile.end)
    for _,path,size,match in _block_sizes(folder):
        a=round(int(match[1])*RATE/1e6)
        us=int(match[2])
        b=total if us==round(profile.end*1e6) else round(us*RATE/1e6)
        if not (0<=a<b<=total and b-a<=3*RATE):
            continue
        part=_block(a,b,profile.end)
        if visible:=_visible(path,part):
            yield Piece(path,part,visible,size)


def verified(cache,profile,project,cancel=None):
    cache.snapshot_assets()
    for piece in catalog(cache,profile):
        check_cancel(cancel)
        expected=cache.path(project,profile,piece.part)
        if expected==piece.path and cache.valid(expected,cancel=cancel):
            yield piece


def ready(cache,profile,project,cancel=None):
    return merge(pair for p in verified(cache,profile,project,cancel) for pair in p.visible)


def clear(cache,profile,project,intervals,cancel=None):
    removed=frames(intervals,profile.end)
    freed=0
    for piece in verified(cache,profile,project,cancel):
        check_cancel(cancel)
        with _LOCK:
            current=_visible(piece.path,piece.part)
            remaining=subtract(current,removed)
            if tuple(remaining)==current or not piece.path.exists():
                continue
            if not remaining and cache._unlink(piece.path):
                freed+=piece.size
            else:
                _write_visible(piece.path,remaining)
    return freed

