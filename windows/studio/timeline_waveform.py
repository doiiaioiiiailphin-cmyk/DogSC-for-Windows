"""DogSC primary and post-lane waveforms, from the source PCM clock.

See MediaAnalysis.TimestampedWaveformAccumulator, EditorTimelineWaveformLoader
and WaveformEnvelopeShape. Work is owned by the editor Samples queue and its
close/cancel lifecycle, independently of library thumbnail normalization.
"""
from __future__ import annotations

from typing import NamedTuple
import math
import av
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainterPath

from .document import clamp, track
from .jobs import Job


class Peaks(NamedTuple):
    samples: np.ndarray
    start: float
    duration: float


def normalize(peaks, narration=False):
    """Apply the original 1.2% noise floor and 90th-percentile display gain."""
    if narration:
        return np.minimum(np.sqrt(np.maximum(peaks, 0)) * 1.35, 1)
    curved = np.clip((peaks - .012) / .988, 0, 1) ** .95
    audible = curved[np.isfinite(curved) & (curved >= .03)]
    if len(audible):
        counts = np.bincount((audible*255).astype(np.int32), minlength=256)
        bucket = int(np.searchsorted(counts.cumsum(), max(1,int(len(audible)*.9))))
        gain = clamp(.9 / max(bucket/255, .03), 1, 12)
        curved = np.minimum(curved * gain, 1)
    return curved


def analyze_audio(path, duration, narration=False, overlay=False, cancel=lambda:False):
    with av.open(str(path), options={"protocol_whitelist":"file,crypto,data"}) as source:
        if not source.streams.audio or cancel():
            return None
        stream = source.streams.audio[0]
        origin = float((stream.start_time or 0)*stream.time_base)
        seconds = float(stream.duration*stream.time_base) if stream.duration else duration
        if not seconds or not math.isfinite(seconds) or seconds <= 0:
            return None
        count = 1200 if overlay else min(max(int(seconds*240), 1024), 36_000)
        peaks = np.zeros(count, dtype=np.float32)
        # Keep every channel at its original rate. A mono mixdown cancels
        # opposite-phase source channels and understates peak energy.
        decoder = av.AudioResampler(format="s16p")
        next_time = 0.
        for frame in source.decode(stream):
            if cancel():
                return None
            for converted in decoder.resample(frame):
                start = (float(converted.pts * converted.time_base) - origin
                         if converted.pts is not None and converted.time_base else next_time)
                rate = converted.sample_rate
                length = converted.samples
                next_time = start + length/rate
                if not length or next_time <= 0 or start >= seconds:
                    continue
                raw = np.abs(converted.to_ndarray().astype(np.int32)).max(axis=0)
                # Use frame boundaries in the source clock. Handle nonzero
                # track origins, packet gaps and delayed first buffers.
                first = max(0, math.floor(start * count / seconds))
                after = min(count, math.floor((next_time-.5/rate) * count / seconds) + 1)
                if first >= after:
                    continue
                boundaries = (np.arange(first,after+1) * (seconds/count) - start) * rate
                edges = np.clip(np.ceil(boundaries - np.maximum(1,np.abs(boundaries)) *
                                        (16*np.finfo(float).eps)), 0, length).astype(np.int32)
                if edges[-1] <= edges[0]:
                    continue
                values = np.maximum.reduceat(raw[:edges[-1]],np.minimum(edges[:-1],edges[-1]-1))
                values[edges[:-1] == edges[1:]] = 0
                np.maximum(peaks[first:after], values / 32768., out=peaks[first:after])
        return Peaks(normalize(peaks,narration),origin,seconds)


def cached_audio(owner, path, duration, narration=False, overlay=False):
    if not path or getattr(owner,"closed",False):
        return None
    if not hasattr(owner,"waiting"):
        # A supplied sample provider may already have the native envelope.
        data = owner.get(path,duration=duration)
        return Peaks(np.asarray(data),0.,duration) if data is not None and duration else None
    key = ("timeline.pcm", path, round(duration,4), narration, overlay)
    if key in owner.cache:
        owner.cache.move_to_end(key)
        return owner.cache[key]
    if key in owner.waiting or sum(k[0]=="timeline.pcm" for k in owner.waiting) >= 2:
        return None
    def read(progress,cancel):
        return analyze_audio(path,duration,narration,overlay,cancel)
    def loaded(peaks):
        owner.waiting.pop(key,None)
        if owner.closed:
            return
        owner.cache[key] = peaks
        if len(owner.cache)>420:
            owner.cache.popitem(last=False)
        owner.ready.emit()
    owner.waiting[key] = Job(read,loaded,lambda e: loaded(None))
    return None


def has_audio(clip):
    if "audio_parts" in clip:
        return any(e.get("path") for e in clip.get("audio_parts") or ())
    return bool((clip.get("soundtrack") or {}).get("path") or clip.get("system_audio") or
                clip.get("microphone") or (clip.get("path") and clip.get("has_audio",True)))


def _channels(project,clip):
    # Follow engine.audio._plan without opening files inside paintEvent.
    # Separate a channel's active interval from its source and fade clocks.
    from engine.attachments import linked_effects, soundtrack
    from engine.style import resolved_style
    from engine.sync import intervals

    kind=track(clip)
    primary=kind=="screen"
    style=resolved_style(project,clip) if primary else None
    muted=project.get("muted_tracks",())
    silent=kind in muted or clip.get("muted") or clip.get("hidden") or not clip.get("enabled",True)
    if not clip.get("speed",1.):
        return
    if "audio_parts" in clip:
        attached=linked_effects(clip,style)
    elif bed:=soundtrack(clip,style):
        attached=(bed,)
    else:
        attached=None
    if attached is not None:
        for part in attached:
            gain=0. if silent or part.get("muted") else part["volume"]
            yield part["path"],part["start"]-clip["start"],part["duration"],part["in"],part["speed"],gain,part
        return

    gain=0. if silent else clip.get("volume",1.)
    first=clip.get("in",0.)
    rate=clip.get("speed",1.)
    if not primary:
        yield clip.get("path"),0.,clip["duration"],first,rate,gain,clip
        return
    gain*=style["volume"]
    offsets=clip.get("offsets") or {}
    system=clip.get("system_audio")
    role="system_audio" if system or "system_audio" in offsets else "path"
    if not system and clip.get("has_audio",True):
        system=clip.get("path")
    sources=[(role,system,"system"),("microphone",clip.get("microphone"),"mic")]
    if style["camera_volume"]>0 and clip.get("camera")!=clip.get("path"):
        sources.append(("camera",clip.get("camera"),"camera"))
    for channel,path,name in sources:
        if not path:
            continue
        silent=style.get(name+"_muted",False) or channel in muted or (name=="system" and "system_audio" in muted)
        volume=0. if silent else clamp(gain*style[name+"_volume"],0.,1.)
        if (clip.get("sync") or {}).get(channel):
            for a,b,start,scale in intervals(clip,channel):
                yield path,a-clip["start"],b-a,start,scale,volume,clip
        else:
            yield path,0.,clip["duration"],first+float(offsets.get(channel,0.)),rate,volume,clip


def envelope(project, clip, owner, left, right, count):
    """Merge all selected channels at each cell's 20%, 50% and 80% time."""
    kind=track(clip)
    primary=kind=="screen"
    output=left+(np.arange(count)[:,None]+np.array([.2,.5,.8]))*((right-left)/count)
    merged=None
    for path,begin,length,origin,speed,gain,part in _channels(project,clip):
        if not path or begin>=right or begin+length<=left:
            continue
        duration=part.get("source_duration") or clip.get("source_duration") or part["duration"]
        pcm=cached_audio(owner,path,duration,kind=="voiceover",not primary)
        if pcm is None or not len(pcm.samples):
            continue
        elapsed=output-begin
        t=origin+elapsed*speed-(pcm.start if primary else 0.)
        if part.get("loop"):
            t%=pcm.duration
        indices=np.clip((t*(len(pcm.samples)/pcm.duration)).astype(np.int64),0,len(pcm.samples)-1)
        eligible=(elapsed>=0)&(elapsed<length)&(t>=0)&(t<pcm.duration)
        cells=np.where(eligible,pcm.samples[indices],0.)
        clock=output if part is clip else elapsed
        for distance,edge in [(clock,"fade_in"),(part["duration"]-clock,"fade_out")]:
            fade=part.get(edge+"_audio",part.get(edge,0.))
            if fade:
                cells=cells*np.clip(distance/fade,0.,1.)
        wave=np.where(cells>.001,cells*gain,0.).max(axis=1)
        merged=wave if merged is None else np.maximum(merged,wave)
    return merged


def audio_clip_path(owner, clip, rect, viewport):
    """TimelineAudioClipWaveform.bars displays source peaks, even when muted.

    Its sourceStart is relative to the audio track. A short track ends before
    its plate. The separate primary waveform still includes mix gain and fades.
    """
    path=QPainterPath()
    length=clip["duration"]*clip.get("speed",1.)
    first=clip.get("in",0.)
    if length<=0 or first<0 or rect.isEmpty() or not math.isfinite(length+first):
        return path
    pcm=cached_audio(owner,clip.get("path"),clip.get("source_duration") or length,
                     track(clip)=="voiceover",True)
    if pcm is None or first>=pcm.duration or not len(pcm.samples):
        return path
    width=rect.width()*min(1.,(pcm.duration-first)/length)
    left=max(0.,viewport.left()-rect.left())
    right=min(width,viewport.right()-rect.left())
    if left>=right:
        return path
    scale=len(pcm.samples)/pcm.duration
    samples=pcm.samples[math.floor(first*scale):math.ceil(min(first+length,pcm.duration)*scale)]
    count=min(len(samples),max(1,min(2400,math.ceil(width))))
    if not count:
        return path
    edges=np.arange(count,dtype=np.int64)*len(samples)//count
    peaks=np.maximum.reduceat(samples,edges)
    heights=np.maximum(rect.height()*.46*np.minimum(peaks,1.),.32)
    xs=(np.arange(count)+.5)*(width/count)
    # Intersect in local coordinates first. A zoomed tile can exceed Qt's
    # raster-coordinate range, which would otherwise erase its visible path.
    middle=(left<xs)&(xs<right)
    h0,h1=np.interp([left,right],xs,heights)
    points=list(zip(xs[middle],heights[middle]))
    cy=rect.center().y()
    path.moveTo(rect.left()+left,cy-h0)
    for x,h in points:
        path.lineTo(rect.left()+x,cy-h)
    path.lineTo(rect.left()+right,cy-h1)
    path.lineTo(rect.left()+right,cy+h1)
    for x,h in reversed(points):
        path.lineTo(rect.left()+x,cy+h)
    path.lineTo(rect.left()+left,cy+h0)
    path.closeSubpath()
    return path


def wave_path(samples, rect, expanded):
    """Use paths for audible runs and keep true rests empty when expanded."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    if samples is None or len(samples)<2:
        return path
    height = rect.height()
    band = height*.32
    progress = min(1.,max(0.,float(expanded)))
    center = rect.bottom()-band/2-(height-band)*.5*progress
    amplitude = band*.38+(height*.30-band*.38)*progress
    step = rect.width() / (len(samples)-1)
    compact = np.minimum(samples,1.)
    peaks = (compact + (samples-compact)*progress)*amplitude
    changes = np.flatnonzero(np.diff(np.r_[False,samples>.0001,False])).reshape(-1,2)
    for first, stop in changes:
        path.moveTo(rect.x()+max((first-.5)*step,0.),center)
        for i in range(first,stop):
            path.lineTo(rect.x()+i*step,center-peaks[i])
        path.lineTo(min(rect.x()+(stop-.5)*step,rect.right()),center)
        for i in range(stop-1,first-1,-1):
            path.lineTo(rect.x()+i*step,center+peaks[i])
        path.closeSubpath()
    if progress<1.:
        half = band*.009*(1.-progress)
        path.addRect(QRectF(rect.left(),center-half,rect.width(),2*half))
    return path

