"""Read-only, output-time traces for the library. Decode audio only on expansion."""
from dataclasses import dataclass
from PySide6.QtCore import QRectF, QPointF
from PySide6.QtGui import QPainterPath, QColor, QPen
from . import media, storage, jobs
from .project_art import block, clock, fill_image, text, CENTER
from .theme import ink


@dataclass
class Trace:
    duration: float
    fps: int
    parts: list
    markers: list
    zooms: list
    position: float
    cover: object = None
    first: object = None
    frames: tuple = ()
    peaks: tuple = ()
    error: str = ""

    @classmethod
    def read(cls, record, position):
        data, _, _ = storage.load(record.source)
        t = data["duration"]
        cues = sorted((float(m["start"]),m.get("text") or "#" + str(m.get("number",1)))
                      for m in data["markers"])
        zooms = [(e["start"],e["start"]+e["duration"]) for e in data["effects"]
                 if e.get("type") in ("zoom","movement") and e["duration"]>0]
        rate = (data.get("export_settings") or {}).get("fps") or data["fps"]
        trace = cls(t,int(rate),data["clips"],cues,zooms,max(0,min(position,t)))
        trace.cover=trace.frame(min(trace.position,max(0,t-.05)))
        trace.first=trace.frame(0.) if trace.position>0 else trace.cover
        return trace

    def frame(self,t):
        if not self.parts:
            return None
        c=next((c for c in self.parts if c["start"]+c["duration"]>t),self.parts[-1])
        stamp=c.get("in",0.)+max(0,min(t-c["start"],c["duration"]-.035))*c.get("speed",1)
        try:
            width,height=c.get("source_width",0),c.get("source_height",0)
            if not width or not height:
                info=media.probe(c["path"])
                width,height=info["width"],info["height"]
            scale=500/max(width,height,1)
            return jobs.image_bgr(media.thumbnail(c["path"],stamp,max(1,round(width*scale)),max(1,round(height*scale))))
        except (KeyError,OSError,ValueError,IndexError):
            return None

    def samples(self,cancel):
        frames=[]
        for i in range(11):
            if cancel():
                return ()
            frames.append(self.frame(self.duration*(i+.5)/11))
        return tuple(frames)

    def waveform(self,cancel):
        from engine.sync import placement
        result=[0.]*390
        waves={}
        if not self.duration:
            return ()
        for clip in self.parts:
            if cancel():
                return ()
            path=clip.get("microphone") or clip.get("system_audio") or clip.get("path")
            if not path or not clip.get("speed"):
                continue
            if path not in waves:
                try:
                    duration=media.probe(path)["duration"]
                    waves[path]=(duration,media.waveform(path,duration,3600,cancel))
                except (OSError,ValueError,IndexError):
                    continue
            length,wave=waves[path]
            if length<=0 or not len(wave):
                continue
            role="microphone" if clip.get("microphone") else "system_audio" if clip.get("system_audio") else None
            lead,start=placement(clip,role) if role else (0.,0.)
            offset=start-lead
            for i in range(390):
                t=self.duration*(i+.5)/390-clip["start"]
                if 0<=t<clip["duration"]:
                    fraction=(clip.get("in",0)+t*clip["speed"]+offset)/length
                    if 0<=fraction<1:
                        result[i]=float(wave[int(fraction*len(wave))])
        return tuple(result)

    def draw(self,p,r,expanded,mini):
        p.save()
        p.translate(r.topLeft())
        w,h=r.width(),r.height()
        def x(t):
            return w*min(1,max(0,t/max(.01,self.duration)))
        def bar(a,y,b,height,color,radius=0):
            if b>0:
                block(p,QRectF(a,y,b,height),color,radius)
        px=x(self.position)
        y,band=(26,42) if expanded else (8,6 if mini else 10)
        end=-1
        for time,title in self.markers:
            left=x(time)
            if left<=end or expanded and abs(left-px)<=35:
                continue
            bar(left,0,5 if expanded else 3,10 if expanded else 5,ink.mark,1)
            end=left+4
            room=min(105,(px-32 if left<px else w)-left-10)
            if expanded and room>32:
                text(p,QRectF(left+9,-2,room,16),title,11,ink.body)
                end=left+room+11
        if expanded:
            for i in range(11):
                rect=QRectF(i*w/11,y,w/11-2,band)
                block(p,rect,ink.textField,5)
                if i<len(self.frames):
                    fill_image(p,self.frames[i],rect,5)
            for i,peak in enumerate(self.peaks):
                if peak>0:
                    v=10*min(1,peak**.5)
                    bar(w*i/len(self.peaks),y+band+13-v,1.3,2*v,ink.mark)
        else:
            for i,c in enumerate(self.parts):
                a=x(c["start"])
                width=max(1,x(c["start"]+c["duration"])-a-1.5)
                dim=QColor(ink.mark)
                dim.setAlphaF(.33 if i%2 else .46)
                accent=QColor(ink.focus)
                accent.setAlphaF(.52)
                bar(a,y,width,band,dim,2)
                bar(a,y,min(width,px-a),band,accent,2)
        if not mini:
            for start,end in self.zooms:
                a,b=x(start),x(end)
                d=min(16,(b-a)/4)
                path=QPainterPath(QPointF(a,h-2))
                path.cubicTo(a+d*.6,h-2,a+d*.45,h-9,a+d,h-9)
                path.lineTo(b-d,h-9)
                path.cubicTo(b-d*.45,h-9,b-d*.6,h-2,b,h-2)
                accent=QColor(ink.focus)
                accent.setAlphaF(.76)
                p.strokePath(path,QPen(accent,1.15))
        if expanded:
            left=min(w-56,max(0,px-28))
            bar(left,0,56,18,ink.focus,5)
            text(p,QRectF(left,0,56,18),clock(self.position),11,ink.inverse,True,CENTER,True)
        bar(px-.75,y-4,1.5,h-y+4,ink.focus)
        bar(px-3,y-6,6,7,ink.focus,2)
        p.restore()
