"""DogSC EditorRecordingDropPreview and EditorTimelineDropPresentation.

Only the local drag has a projection. It never changes the document, playhead,
track visibility preferences, or the sampled clock on either side of a cut.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor, isfinite
from pathlib import Path
import numpy as np

from PySide6.QtCore import QRectF,Qt
from PySide6.QtGui import QColor,QImage,QLinearGradient,QPainter,QPainterPath,QTransform
from ui_motion import Motion,continuous
from .document import clamp
from .theme import ink,glyph,tr
from .timeline_tracks import AUDIO,VISUAL


@dataclass(frozen=True)
class InsertionGap:
    """EditorRecordingDropPreview.swift: TimelineInsertionGap."""
    at:float
    seam:float
    advance:float
    reserve:float
    splits:bool=False

    @classmethod
    def make(cls,timeline,at,seconds,splits=False):
        if (not seconds or not isfinite(at) or not isfinite(seconds) or seconds<=0 or
                not isfinite(timeline.duration) or timeline.pps<=0):
            return None
        duration=timeline.duration
        width=timeline.pps*duration
        advance=timeline.pps*seconds
        if width<=0 or not isfinite(width) or not isfinite(advance):
            return None
        at=clamp(at,0.,duration)
        reserve=min(advance,clamp(width*.14,104,148),width) if at==duration else 0.
        return cls(at,timeline.x(at),advance,reserve,splits)

    @property
    def leading(self):return self.seam-self.reserve

    @property
    def trailing(self):return self.leading+self.advance

    def pieces(self,frame,start,end,split=False):
        """Return whole native plates plus optional per-piece paint clips."""
        if start>=self.at-.000001:
            return ((frame.translated(self.advance-self.reserve,0),None),)
        frame=frame.translated(-self.reserve,0)
        if end<=self.at+.000001:
            return ((frame,None),)
        if not (split or self.splits):
            return ((frame.adjusted(0,0,self.advance,0),None),)
        before=QRectF(frame)
        before.setRight(self.leading)
        tail=frame.translated(self.advance,0)
        after=QRectF(tail)
        after.setLeft(self.trailing)
        return ((frame,before),(tail,after))


def clock(seconds):
    # EditorRecordingImportSheet.swift, RecordingSourcePresentation.duration
    n=max(0,int(seconds)) if isfinite(seconds) else 0
    return f"{n//60}:{n%60:02d}"


@dataclass
class Item:
    kind:str
    name:str
    duration:float|None=None
    path:str=""
    full:float|None=None
    marks:tuple|None=None
    peaks:object=()
    local:bool=False
    poster:QImage|None=None
    main:bool=False
    title_lane:bool=False

    def label(self,seconds=None):
        if seconds is None:seconds=self.duration
        return self.name if seconds is None else self.name+" · "+clock(seconds)


def describe(timeline,payload,source):
    """Read only the supplied in-app tile and the current document index."""
    from .asset_bin import MediaList,PATH,DURATION
    from .sound_library import SoundTile
    kind,value,span=payload
    if kind=="movement":
        return Item(kind,tr({"push":"缓推","pull":"拉远","hold":"定格放大"}[value]))
    if kind=="title":
        from .ink_shelf import StickerTile
        if isinstance(value,StickerTile):
            record=value.item
            if "design" in record:
                from engine.ink import thumbnail as ink_thumbnail
                poster=ink_thumbnail(record["design"],record["width"],192)
            else:
                poster=record.get("thumb")
                if poster is None:
                    from PySide6.QtGui import QImageReader
                    reader=QImageReader(record["path"])
                    reader.setScaledSize(reader.size().scaled(192,192,Qt.AspectRatioMode.KeepAspectRatio))
                    poster=reader.read()
            return Item("sticker",record["title"],3.,poster=poster)
        if hasattr(value,"title_duration"):
            scene=value.scene
            poster=value.shelf.posters.get(scene or value.entry["digest"])
            return Item("titleScene" if scene else "titleTemplate",value.text(),value.title_duration,
                        poster=poster,main=value.main,title_lane=bool(scene or value.entry["titleLane"]))
        return Item(kind,value.text(),3.,title_lane=True)
    if not isinstance(source,(MediaList,SoundTile)):
        # EditorMediaDrag.previewItem exposes no guessed path, duration or
        # title for a native file-manager drag. Only the audio type survives.
        return Item("audio",tr("音频")) if kind=="audio" else Item("file",tr("插入到这里"))
    path=str(value)
    item=Item(kind,Path(path).stem,path=path,marks=span,local=True)
    if isinstance(source,MediaList):
        row=next((source.item(i) for i in range(source.count()) if source.item(i).data(PATH)==path),None)
        if row:
            item.name=row.text() or item.name
            item.full=row.data(DURATION)
    elif isinstance(source,SoundTile):
        item.full=source.duration
        item.name=source.title
        item.peaks=source.wave.samples
    if kind=="recording":
        doc=timeline.doc.data
        record=next((r for r in (*doc.get("recordings",()),*doc["clips"]) if r.get("path")==path),None)
        if record:
            item.name=record.get("name") or item.name
            item.full=item.full or record.get("source_duration")
    if not item.full or not isfinite(item.full) or item.full<=0:item.full=None
    if kind=="image":
        item.duration=3.
    elif span and all(map(isfinite,span)) and span[1]>span[0]:
        item.duration=max(.1 if kind=="animation" else 0.,span[1]-span[0])
    else:
        item.duration=item.full
    return item


def title_time(doc, tile, target, at):
    """Match EditorTimelineMediaDrop's overlay-only rules before drawing a gap."""
    from .ink_shelf import StickerTile
    if isinstance(tile,StickerTile):
        return clamp(at,0.,max(0.,doc.duration-.25))
    if not hasattr(tile,"title_duration"):
        return at
    if target=="screen" and tile.main:
        from .timeline_drop import insertion_time
        return insertion_time(doc,at)
    if tile.entry and tile.main and not tile.entry["singleDesign"]:
        return None
    return clamp(at,0.,max(0.,doc.duration-tile.title_duration))


class Incoming:
    def __init__(self,timeline):
        self.tl=timeline
        self.item=None
        self.target=None
        self.job=None
        self.gap=None
        self.saved_y=None
        self.audio_lane=None
        self.lift=Motion(timeline,"timelineDrop",lambda _: timeline.update())

    @property
    def audio(self):
        return bool(self.item and self.item.kind=="audio")

    @property
    def visual(self):
        return bool(self.item and self.item.kind in ("title","titleScene","titleTemplate","sticker",
                                                     "image","video","recording","animation","file"))

    def begin(self,payload,source):
        self.end()
        if not payload or payload[0] in ("project","subtitle"):
            return
        item=self.item=describe(self.tl,payload,source)
        if self.visual or self.audio:
            self._rebuild()
        # QDrag may refer to an external path. Never probe it merely because
        # the pointer crossed the window. Only in-app items request metadata.
        if item.local and not item.duration and item.kind in ("video","audio","animation","recording"):
            from .jobs import Job
            from .media import probe
            def ready(metadata):
                if self.item is not item:return
                self.job=None
                if metadata and (n:=metadata.get("duration")) and n>0 and isfinite(n):
                    item.duration=item.full=n
                    if self.target:
                        self._project()
                        self.tl.update()
            self.job=Job(lambda progress,cancel:None if cancel() else probe(item.path),
                         ready,lambda error:ready(None))

    def _rebuild(self):
        t=self.tl
        host=t.window()
        if hasattr(host,"reflow") and not getattr(host,"_timeline_height",0):
            host.reflow()
        if t.isVisible():
            t.repaint()
        else:
            t.update()

    def clear_location(self):
        self.gap=self.target=self.audio_lane=None
        self.lift.stop()
        self.tl.update()

    def end(self,committed=False,restore_layout=True):
        if not self.item:return
        temporary=self.visual or self.audio
        if self.job:
            self.job.cancel()
            self.job=None
        if self.saved_y is not None and not (committed and self.audio):
            self.tl.scroll_y=self.saved_y
        self.saved_y=self.item=None
        self.clear_location()
        if temporary and restore_layout:
            self._rebuild()

    def locate(self,entry):
        if not self.item:return
        if self.target!=entry[3]:
            self.lift.play(start=0.)
        self.target=entry[3]
        self._project()

    def _project(self):
        t=self.tl
        item=self.item
        at=t.drag_line
        self.gap=None
        if self.audio:
            from .sound_library import audio_lane
            from .timeline_drop import lane_number
            at=t.drag_line=clamp(at,0.,max(0.,t.duration-min(.25,item.duration or .25)))
            candidate=audio_lane(t.doc,at,min(item.duration or t.duration,t.duration-at),
                                 lane_number(self.target,"audio"),respect_locks=True)
            if self.audio_lane!=candidate:
                self.audio_lane=candidate
                self.lift.play(start=0.)
        elif self.target=="screen" and item.kind not in ("title","movement","sticker"):
            if item.kind not in ("titleScene","titleTemplate") or item.main:
                self.gap=InsertionGap.make(t,at,item.duration,item.main or item.kind=="recording")

    def reveal(self,space):
        if self.audio_lane is None:return
        t=self.tl
        origin=0.
        for row in t._projected:
            if row.key=="key":continue
            if row.audio_lane==self.audio_lane:
                last=origin+row.size*row.count
                scroll=min(t.max_y,max(0.,min(origin,max(t.scroll_y,last-space))))
                if abs(t.scroll_y-scroll)>.5:
                    if self.saved_y is None:self.saved_y=t.scroll_y
                    t.scroll_y=scroll
                return
            origin+=row.size

    def paint(self,p,top,bottom):
        t=self.tl
        if not self.item or not self.target or t.drag_line is None:return
        from .timeline_drop import lane_number
        layer=lane_number(self.target,"layer")
        title=self.item.kind=="title" or self.item.title_lane
        matches=[]
        for row,(_,rect) in zip(t._projected,t.track_rects):
            if row.packed:continue
            if self.target=="screen":
                if row.key!="screen":continue
            elif self.audio:
                if self.audio_lane is None or row.audio_lane!=self.audio_lane:continue
            elif row.key not in VISUAL or (layer is not None and row.layer!=layer):
                continue
            matches.append((row,rect))
        if not matches:return
        row,rect=next((m for m in matches if (m[0].key=="text")==title),matches[0])
        box=QRectF(rect)
        box.setHeight(row.size*row.count)
        left=max(t.gutter,t.x(0.))
        right=min(t.width(),t.x(t.duration))
        x=t.x(t.drag_line)
        p.save()
        try:
            p.setClipRect(QRectF(t.gutter,top,t.width()-t.gutter,bottom-top),Qt.ClipOperation.IntersectClip)
            if self.gap:
                g=self.gap
                width=max(1,min(g.advance,right-g.leading))
                p.fillRect(QRectF(g.leading,box.top(),width,box.height()),QColor(ink.sheet))
                block=QRectF(g.leading,box.top()+6,width,max(1.,box.height()-12))
                self._block(p,block,g.advance,self.item.duration)
                needle(p,g.leading,box,left,right,self.item.label() if width<94 else None)
            elif self.target=="screen":
                label=tr("添加到末尾") if t.drag_line==t.duration else self.item.label()
                needle(p,x,box,left,right,label)
            else:
                height=clamp(box.height()-6,1.,36.)
                duration=self.item.duration
                if self.audio or self.item.kind in ("sticker","titleScene"):
                    duration=min(duration or t.duration,t.duration-t.drag_line)
                if duration:
                    width=min(max(1.,right-x),max(1.,duration*t.pps))
                    self._block(p,QRectF(x,box.center().y()-height/2,width,height),
                                max(1.,(self.item.duration or duration)*t.pps),duration)
                from .timeline import pill
                pill(p,QRectF(x-1,box.top(),2,box.height()),ink.action,1)
        finally:
            p.restore()

    def _block(self,p,r,full,seconds):
        """TimelineIncomingClip. Only pickup moves, never the horizontal clock."""
        from .timeline import pill,label_font,LEFT,tone
        item=self.item
        phase=clamp(self.lift.current,0.,1.)
        p.save()
        try:
            p.translate(0,-4.*(1.-phase))
            p.setOpacity(p.opacity()*(.52+.48*phase))
            # Scale the native 8pt contour to fractional compact pitches.
            radius=min(r.height()/4,r.width()/4,8.)
            scale=radius/8
            edge=continuous(QRectF(0,0,r.width()/scale,r.height()/scale),8.)
            mask=QTransform().translate(r.x(),r.y()).scale(scale,scale).map(edge)
            p.setClipPath(mask,Qt.ClipOperation.IntersectClip)
            p.fillRect(r,QColor(ink.action))
            if isinstance(item.poster,QImage) and not item.poster.isNull():
                thumbnail(p,r,item.poster)
            if item.local and item.kind in ("image","video","recording"):
                image=self.tl.samples.get(item.path,0.,320,200)
                if isinstance(image,QImage) and not image.isNull():
                    thumbnail(p,r,image)
            if self.audio and item.full:
                peaks=item.peaks
                if not len(peaks) and item.local:
                    peaks=self.tl.samples.get(item.path,duration=item.full)
                if peaks is not None and len(peaks):
                    samples=wave_samples(peaks,item.marks,item.full,full,r.width())
                    if len(samples):
                        bars(p,samples,r.adjusted(0,4,0,-4))
            if r.width()>=94:
                p.setFont(label_font(p,11))
                name=p.fontMetrics().elidedText(item.label(seconds),Qt.TextElideMode.ElideMiddle,
                                                int(r.width()-41))
                width=29+p.fontMetrics().horizontalAdvance(name)
                tag=QRectF(r.left()+6,r.center().y()-9.5,width,19)
                pill(p,tag,tone("black",.58),5)
                kind={"audio":"music","video":"pictureTrack","recording":"pictureTrack",
                      "animation":"spark","titleScene":"spark","titleTemplate":"spark"}.get(item.kind,"picture")
                glyph(p,"timeline."+kind,QRectF(tag.left()+6,tag.center().y()-6,12,12),"white")
                p.setPen(QColor("white"))
                p.drawText(tag.adjusted(23,0,-6,0),LEFT,name)
            p.fillRect(QRectF(r.left(),r.bottom()-2,r.width(),2),QColor(ink.action))
        finally:
            p.restore()


def needle(p,x,box,left,right,label):
    """TimelineInsertionNeedle, aligned to the visible part of the primary."""
    from .timeline import pill,label_font,LEFT
    pill(p,QRectF(x-1,box.top()+1,2,box.height()-2),ink.action,1)
    pill(p,QRectF(x-3.5,box.top()-1,7,7),ink.action,3.5)
    if not label:return
    after=right-x>=min(162,x-left)
    available=max(1,min(196,(right-x if after else x-left)-9))
    p.setFont(label_font(p,11,bold=True))
    name=p.fontMetrics().elidedText(label,Qt.TextElideMode.ElideMiddle,int(max(0,available-29)))
    width=min(available,p.fontMetrics().horizontalAdvance(name)+29)
    tag=QRectF(x+5 if after else x-5-width,box.top()+5,width,19)
    pill(p,tag,ink.action,5)
    glyph(p,"timeline.plus",QRectF(tag.left()+7,tag.top()+4,11,11),"white")
    p.setPen(QColor("white"))
    p.drawText(tag.adjusted(22,0,-7,0),LEFT,name)


def thumbnail(p,rect,image):
    """The original 2.1:1 leading preview and 62% opaque mask stop."""
    ratio=p.device().devicePixelRatioF()
    width=min(rect.width(),rect.height()*2.1)
    height=rect.height()
    out=QImage(max(1,ceil(width*ratio)),max(1,ceil(height*ratio)),QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(ratio)
    out.fill(Qt.GlobalColor.transparent)
    dest=QRectF(0,0,width,height)
    scale=min(image.width()/width,image.height()/height)
    src=QRectF((image.width()-width*scale)/2,(image.height()-height*scale)/2,width*scale,height*scale)
    gradient=QLinearGradient(0.,0.,width,0.)
    gradient.setColorAt(.62,QColor("black"))
    gradient.setColorAt(1.,QColor("transparent"))
    with QPainter(out) as mask:
        mask.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        mask.drawImage(dest,image,src)
        mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        mask.fillRect(dest,gradient)
    p.drawImage(rect.topLeft(),out)


def wave_samples(samples,marks,duration,full,width):
    """EditorRecordingDropPreview.Item.envelope + TimelineIncomingClip.envelope."""
    data=np.asarray(samples)
    if marks:
        if not duration or not isfinite(duration) or duration<=0 or not all(map(isfinite,marks)):
            return data[:0]
        n=len(data)
        data=data[floor(n*clamp(marks[0]/duration,0.,1.)):ceil(n*clamp(marks[1]/duration,0.,1.))]
    data=data[:ceil(len(data)*min(1.,width/max(1.,full)))]
    count=min(2048,max(1,int(width/4)))
    if not len(data) or count<=len(data):return data
    return np.interp(np.linspace(0,len(data)-1,count),np.arange(len(data)),data)


def bars(p,samples,r):
    """EditorLibraryPanel.WaveformBars for the visible marked interval."""
    from .sound_library import peaks
    from .timeline import tone
    if r.isEmpty():return
    values=peaks(samples,max(1,int(r.width()/3)))
    if not len(values):return
    audible=samples[np.isfinite(samples)&(samples>=.03)]
    gain=1.
    if len(audible):
        counts=np.bincount((np.minimum(audible,1)*255).astype(np.int32),minlength=256)
        index=int(np.searchsorted(counts.cumsum(),max(1,int(len(audible)*.9))))
        gain=clamp(.9/max(index/255,.03),1.,12.)
    step=r.width()/len(values)
    bar=min(step*.62,2.5)
    path=QPainterPath()
    for i,v in enumerate(values):
        h=max(1,r.height()*clamp(float(v)*gain,0.,1.)) if isfinite(v) else 1
        area=QRectF(r.left()+(i+.5)*step-bar/2,r.center().y()-h/2,bar,h)
        path.addRoundedRect(area,bar/2,bar/2)
    p.fillPath(path,tone("white",.85*.70))

