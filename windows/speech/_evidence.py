"""Read-only MCP evidence from the edited program. No capture device is opened."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import math
import re
import wave

import numpy as np

from .local import Cancelled, SpeechError

STEP = .01


def check(cancel):
    if cancel():
        raise Cancelled("操作已取消。")


def number(value, field):
    if type(value) not in (int, float) or not -1e12 < value < 1e12:
        raise SpeechError(f"{field} 需要有限数值。")
    return float(value)


def index(value, count, field):
    v = number(value, field)
    if not v.is_integer() or not 0 <= v < count:
        raise SpeechError(f"{field} 的序号无效。")
    return int(v)


def flag(params, key, default=False):
    v = params.get(key, default)
    if type(v) is not bool:
        raise SpeechError(f"{key} 需要布尔值。")
    return v


def rows(params, key):
    value = params.get(key, [])
    if type(value) is not list or any(type(x) is not dict for x in value):
        raise SpeechError(f"{key} 需要对象数组。")
    return value


def interval(row, duration, start=None, end=None):
    a = number(row.get("start", start), "start")
    b = number(row.get("end", end), "end")
    if not 0 <= a < b <= duration + 1e-7:
        raise SpeechError("需要有效的时间范围，起止秒数应在当前时间线内。")
    return a, min(b, duration)


@dataclass(frozen=True)
class Gap:
    start: float
    end: float
    seconds: float
    regions: tuple[int, ...]

    @property
    def duration(self):
        return self.end-self.start


def _levels(path, cancel):
    levels, peaks = [], []
    with wave.open(str(path), "rb") as wav:
        rate, channels = wav.getframerate(), wav.getnchannels()
        if wav.getsampwidth() != 2 or rate < 8000 or rate % 100:
            raise SpeechError("需要标准 16 位 PCM 工程混音。")
        unit = rate//100
        while chunk := wav.readframes(unit*500):
            check(cancel)
            x = np.frombuffer(chunk, "<i2").astype(np.float32).reshape(-1, channels) / 32768
            if len(x) % unit:
                x = np.pad(x, ((0,(-len(x))%unit),(0,0)))
            block = x.reshape(-1, unit, channels)
            # Anti-phase stereo must never be summed down to apparent silence.
            levels.append(10*np.log10(np.maximum((block*block).mean(axis=1).max(axis=1),1e-12)))
            peaks.append(20*np.log10(np.maximum(np.abs(block).max(axis=(1,2)),1e-6)))
    if not levels:
        raise SpeechError("未生成可分析的音频。")
    return np.concatenate(levels), np.concatenate(peaks)


def _floor_mask(levels, peaks, cancel):
    """Estimate room tone per source with a moving 5 s noise reference."""
    floor, voice = np.percentile(levels,[15,90])
    if voice-floor < 14:
        louder = levels[levels>floor+14]
        if len(louder)>=6:
            voice = float(np.percentile(louder,80))
    mask = np.empty(len(levels),bool)
    for left in range(0,len(levels),100):
        if left%1000 == 0:
            check(cancel)
        right = min(len(levels),left+100)
        window = levels[max(0,left-200):right+200]
        low,high = np.percentile(window,[15,90])
        if high-low >= 14:
            db = min(low+6,high-14)
            if voice-floor>=22 and high>=voice-14:
                db = max(db, min(voice-25,high-14))
        elif voice-floor>=14 and high<=min(floor+8,voice-14):
            db = min(max(low,floor)+6,voice-14)
        else:
            db = -65.
        db = max(-65.,min(-36.,db))
        mask[left:right] = (levels[left:right]<=db) & (peaks[left:right]<db+14)
    return mask


def _runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False,mask,False].astype(np.int8)))
    return edges.reshape(-1,2)


class Evidence:
    def __init__(self, path, project, cancel):
        self.duration = float(project["duration"])
        self.levels, self.peaks = _levels(path, cancel)
        clips = project.get("clips") or [dict(start=0,duration=self.duration)]
        self.sources, self.edits = [], []
        self.quiet = []
        self.silent = np.zeros(len(self.levels),bool)
        for i,c in enumerate(clips):
            check(cancel)
            a = float(c.get("start",0))
            b = min(self.duration,a+float(c["duration"]))
            key = str(c.get("source_id") or c.get("id") or i)
            self.sources.append(dict(i=i,sourceId=key,segmentId=str(c.get("id",i)),start=a,end=b))
            if i:
                prev = clips[i-1]
                same = prev.get("path")==c.get("path")
                last = float(prev.get("in",0)) + float(prev["duration"])*float(prev.get("speed",1))
                skip = max(0.,float(c.get("in",0))-last) if same else 0.
                self.edits.append((a,skip))
            lo, hi = max(0,math.ceil(a*100-1e-7)), min(len(self.levels),math.floor(b*100+1e-7))
            if hi<=lo:
                continue
            mask = _floor_mask(self.levels[lo:hi],self.peaks[lo:hi],cancel)
            for start,end in _runs(mask):
                if end-start<4:
                    continue
                left,right = int(start)+lo,int(end)+lo
                self.silent[left:right] = True
                self.quiet.append(Gap(left/100,right/100,(right-left)/100,(i,)))
        self.groups = []
        for gap in self.quiet:
            prev = self.groups[-1] if self.groups else None
            if (prev and gap.start-prev.end<=.020001 and
                    prev.seconds+gap.seconds>=.85*(gap.end-prev.start)):
                self.groups[-1] = Gap(prev.start,gap.end,prev.seconds+gap.seconds,
                                      tuple(sorted(set(prev.regions+gap.regions))))
            else:
                self.groups.append(gap)
        self.group_starts = [g.start for g in self.groups]
        self.edit_times = [e[0] for e in self.edits]

    def near(self, stamp, radius=.01):
        i = bisect_right(self.group_starts,stamp+radius)-1
        if i>=0 and self.groups[i].end>=stamp-radius:
            return self.groups[i]
        return None

    def edit(self, a, b):
        i = bisect_left(self.edit_times,a)
        return self.edits[i] if i<len(self.edits) and self.edit_times[i]<=b else None

    def refined(self, a, b, *, cue=False):
        """Trim only silence already inside the requested span."""
        x,y = a,b
        start,end = self.near(a,.005),self.near(b,.005)
        margin = .08 if cue else .055
        if start and start.end-a>=margin:
            x = min(b,max(a,start.end-.015))
        if end and b-end.start>=margin:
            y = max(a,min(b,end.start+.02))
        if y-x < (.12 if cue else .035):
            return a,b
        return round(x,6),round(y,6)

    def energy(self, a, b):
        samples = self.levels[max(0,math.floor(a*100)):math.ceil(b*100)]
        return float(np.max(samples)) if len(samples) else -120.

    def description(self, a, b, waveform):
        result = dict(measurementStep=STEP, measuredDuration=min(self.duration,len(self.levels)*STEP))
        if b-a<=30.00001:
            result["quietIntervals"] = [dict(start=g.start,end=g.end,region=g.regions[0])
                                         for g in self.quiet if g.start<b and g.end>a]
        if waveform:
            lo = max(0,math.floor(a*100))
            hi = min(len(self.levels),math.ceil(b*100))
            step = max(1,math.ceil((hi-lo)/800))
            values = self.levels[lo:hi]
            bins = np.maximum.reduceat(values,np.arange(0,len(values),step)).round().astype(int).tolist() if len(values) else []
            result["waveform"] = dict(start=lo/100,end=b,step=step/100,peakDBFS=bins)
        return result

    def summary(self):
        def count(groups):
            out = {}
            for key,minimum in (("over350ms",.35),("over500ms",.50),("over1s",1.)):
                times = [g.duration for g in groups if g.duration+1e-8>=minimum]
                out[key+"Count"] = len(times)
                out[key+"Seconds"] = round(sum(times),3)
            return out
        info = {}
        for s in self.sources:
            key = s["sourceId"]
            row = info.setdefault(key,dict(sourceId=key,start=s["start"],duration=0.))
            row["end"] = s["end"]
            row["duration"] += s["end"]-s["start"]
        groups = {k:[] for k in info}
        for gap in self.groups:
            for key in {self.sources[i]["sourceId"] for i in gap.regions}:
                groups[key].append(gap)
        return dict(count(self.groups),bySource=[dict(row,**count(groups[k])) for k,row in info.items()])


def screen_review(project, groups, a, b, cancel):
    """Sample existing source tracks only. Ignore cross-clip differences."""
    jobs = [(i,max(a,g.start),min(b,g.end)) for i,g in enumerate(groups)
            if min(b,g.end)-max(a,g.start)>=1.5]
    if not jobs:
        return []
    from PySide6.QtGui import QImage
    from engine.media import MediaPool, EngineError
    from engine.pointer import PointerTrack
    jobs = sorted(sorted(jobs,key=lambda x:x[1]-x[2])[:8])
    clips = project.get("clips",[])
    clicks = {}
    results = []
    with closing(MediaPool(capacity=2)) as pool:
        for i,start,end in jobs:
            check(cancel)
            count = 0
            valid = [(k,c) for k,c in enumerate(clips)
                     if c["start"]<end and c["start"]+c["duration"]>start]
            for k,c in valid:
                path = c.get("pointer")
                speed = float(c.get("speed",1))
                if not path or speed<=0:
                    continue
                if path not in clicks:
                    try:
                        clicks[path] = PointerTrack(path).click_times
                    except (OSError,EngineError):
                        clicks[path] = []
                offset = float(c.get("in",0)) + float((c.get("offsets") or {}).get("pointer",0))
                first = offset+max(0.,start-c["start"])*speed
                last = offset+min(c["duration"],end-c["start"])*speed
                count += bisect_left(clicks[path],last)-bisect_left(clicks[path],first)
            changes = []
            previous = None
            for fraction in (.08,.35,.65,.92):
                check(cancel)
                stamp = start+fraction*(end-start)
                item = next(((k,c) for k,c in valid if c["start"]<=stamp<c["start"]+c["duration"]),None)
                if not item or not item[1].get("path") or Path(item[1]["path"]).suffix.lower() in MediaPool.STILL:
                    previous = None
                    continue
                k,c = item
                origin = float(c.get("in",0))+(stamp-c["start"])*float(c.get("speed",1))
                try:
                    image = pool.frame(c["path"],origin,limit=128).scaled(80,48)
                    mono = image.convertToFormat(QImage.Format_Grayscale8)
                    if mono.isNull():
                        previous = None
                        continue
                    gray = np.frombuffer(mono.constBits(),np.uint8).reshape(48,-1)[:,:80].astype(np.int16)
                except (EngineError,OSError,ValueError):
                    previous = None
                    continue
                if previous and previous[0]==k:
                    changes.append(float(np.mean(abs(previous[1]-gray)>16)))
                previous = (k,gray)
            status = ("changing" if sum(v>=.025 for v in changes)>=2 else
                      "interaction_or_change" if count or max(changes,default=0)>=.01 else
                      "little_change" if len(changes)==3 else "unknown")
            results.append(dict(pauseGroup=i,start=start,end=end,clicks=count,screen=status,
                                changedPercent=[round(v*100,1) for v in changes]))
    return results


def spoken(text):
    return any(ch.isalnum() for ch in text)


def lexical(text):
    return "".join(x for x in text.casefold() if x.isalnum())


def raw_text(words):
    return "".join(w["t"] for w in words).strip()


def spoken_units(units,words,removed=()):
    """Retain original word IDs when a leading hesitation separates takes."""
    out=[]
    for u in units:
        tokens=[w for w in words[u["from"]:u["to"]+1]
                if w["i"] not in removed and spoken(caption(w))]
        if tokens:
            first,last=tokens[0],tokens[-1]
            out.append({"from":first["i"],"to":last["i"],"start":first["s"],"end":last["e"],
                        "text":"".join(caption(w) for w in tokens).strip()})
    return out


def caption(word):
    return word.get("captionText",word["t"])


def bounds(word):
    return word.get("captionStart",word["s"]),word.get("captionEnd",word["e"])


def words_in(words, starts, a, b):
    first = bisect_left(starts,a)
    while first and words[first-1]["e"]>a:
        first -= 1
    return words[first:bisect_left(starts,b)]


def review_pairs(units):
    """Nearby literal repetitions and shared opening phrases, with global IDs."""
    found = {}
    prior = {}
    for u in units:
        text = lexical(u["text"])
        if len(text)<2:
            continue
        keys = (text,text[:5]) if len(text)>5 else (text,)
        for key in keys:
            before = prior.get(key)
            if before and u["start"]-before["end"]<=60 and before["from"]!=u["from"]:
                if key==text or lexical(before["text"])!=text:
                    found.setdefault(key,{})[before["from"]] = before
                    found[key][u["from"]] = u
            prior[key] = u
    return [dict(text=key,wordIDs=list(refs),seconds=[u["start"] for u in refs.values()],
                 occurrences=list(refs.values())) for key,refs in found.items()]


def isolated_sounds(audio, words, starts, a, b, cuts=()):
    """Short acoustic islands lacking a matched spoken word."""
    out = []
    lo = max(0,math.floor(a*100))
    hi = min(len(audio.silent),math.ceil(b*100))
    for first,last in _runs(~audio.silent[lo:hi]):
        if not 2 < last-first <= 45:
            continue
        x,y = (lo+int(first))/100,(lo+int(last))/100
        if any(spoken(w["t"]) for w in words_in(words,starts,x,y)):
            continue
        if any(l<=x and y<=r for l,r in cuts):
            continue
        db = audio.energy(x,y)
        if db<-65:
            continue
        out.append(dict(start=x,end=y,peakDBFS=round(db,1),
                        quieterByDB=round(max(0.,audio.energy(x-2,y+2)-db),1)))
    return out

