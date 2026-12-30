"""Drag intent and destinations from EditorVisualTrackTransfer and EditorTimelineOverlayTracks."""
from __future__ import annotations
from dataclasses import dataclass
from PySide6.QtCore import QRectF,Qt
from PySide6.QtGui import QColor

from .document import track,clamp
from .timeline_tracks import AUDIO,VISUAL
from .timeline_transfer import transfer, VISUAL_TYPES
from .theme import ink,tr,glyph


@dataclass(frozen=True)
class Target:
    kind:str
    time:float
    lane:int|None
    bounds:QRectF
    length:float=0.


def lane_number(target,kind):
    """Internal drop addresses use the same lane numbers as TimelineTrackLock."""
    prefix=kind+":"
    if target and target.startswith(prefix) and target[len(prefix):].removeprefix("-").isdigit():
        return int(target[len(prefix):])


def media_target(tl,point,kind):
    """EditorTimelineMediaDrop.mediaDropTarget and prepareMediaDrop."""
    row=tl._row_at(point)
    if kind=="audio":
        if row and row.key in AUDIO and not row.collapsed and row.audio_lane is not None:
            return f"audio:{row.audio_lane}"
        return "audio:"
    if kind=="project" or kind=="subtitle":
        return "sticker"
    if row is None:
        return
    if row.key=="screen":
        return "screen"
    if row.key in VISUAL:
        return f"layer:{row.layer}" if row.layer is not None else "sticker"
    # The original rejects a title or recording dropped over an audio lane.
    # Other visual assets are placed on a free visual layer in this case.
    if row.key in AUDIO and not row.collapsed and kind not in ("title","recording"):
        return "sticker"


def media_time(tl,event):
    # EditorTimelineGeometry.endAppendHitZoneWidth refers to the end of the
    # entire zoomed timeline, not to the edge of its scrolled viewport.
    x=event.position().x()
    if tl.pps*tl.duration>44 and x>=tl.x(tl.duration)-44:
        tl.magnet.reset()
        tl.snap_line=None
        return tl.duration
    return tl.snap(tl.at(x),event)


def insertion_time(doc,at):
    # RecorderCore.RecordingProjectImport.insertionTime
    for clip in doc.data["clips"]:
        start=clip["start"]
        end=start+clip["duration"]
        if start<=at<end:
            return start if at-start<1/60 else (end if end-at<1/60 else at)
    return doc.duration


@dataclass(frozen=True)
class PrimaryDraft:
    """EditorPrimaryTimelinePresentation's trim or retime, committed on release."""
    key:str
    edge:str
    rate:float
    source_start:float
    length:float
    proposed:float
    preview:float

    @classmethod
    def propose(cls,tl,item,edge,begin,end,delta,ev):
        from math import floor,ceil
        from .document import frame_rate
        fps=frame_rate(tl.doc.data,tl.doc.position)
        frame=1./fps
        length=end-begin
        rate=item.get("speed") or item.get("native_rate") or 1.
        first=(item.get("in",0.) if item.get("speed") else item.get("native_in",0.))
        source=length*rate
        if edge=="rate":
            # Ctrl activates retiming, not the copy-selection bypass.
            goal=tl.snap(end+delta,ev,item["id"],keep_ctrl=True)
            length=clamp(goal-begin,source/100.,source)
            rate=clamp(source/max(length,.0001),1.,100.)
            at=preview=begin+source/rate
        else:
            left=edge=="left"
            total=max(first+source,item.get("source_duration") or 0.,item.get("html_duration") or 0.)
            if item.get("overlay_tail") or item.get("is_freeze") or not item.get("path"):
                total=float("inf")
            if left:
                origin=begin
                lo,hi=begin-first/rate,end-min(frame,length)
            else:
                origin=end
                lo,hi=begin+min(frame,length),begin+(total-first)/rate
            target=tl.snap(clamp(origin+delta,lo,hi),ev,item["id"],initial=(origin,),limits=(lo,hi))
            if tl.magnet.target is not None:
                at=tl.magnet.target
            elif target-lo<=frame/2:
                at=lo
            elif hi-target<=frame/2:
                at=hi
            else:
                n=target*fps
                at=clamp((floor(n+.5) if n>=0 else ceil(n-.5))/fps,lo,hi)
            length=end-at if left else at-begin
            if left:
                first=max(0.,first+(at-begin)*rate)
            # Preview only the original composition until the ripple commits.
            preview=clamp(at if left else at-frame,begin,max(begin,end-frame))
        tl.magnet.validate((at,))
        tl.snap_line=tl.magnet.target
        return cls(item["id"],edge,rate,first,length,at,preview)

    def display(self,clips):
        # Only the primary clock advances during the draft.
        offset=0.
        for item in clips:
            if item["id"]==self.key:
                offset=self.length-item["duration"]
                changes=({"speed":self.rate,"in":self.source_start} if item.get("speed")
                         else {"native_rate":self.rate,"native_in":self.source_start})
                yield item|changes|{"duration":self.length}
            elif offset:
                yield item|{"start":item["start"]+offset}
            else:
                yield item

    def commit(self,tl,item):
        from .timeline_transfer import primary_rate,primary_trim
        start=item["start"]
        if self.edge=="rate":
            if abs(self.rate-item["speed"])>1e-9:
                primary_rate(tl.doc,item,self.rate)
        else:
            primary_trim(tl.doc,item,self.proposed,self.edge=="left")
        tl.seek.emit(start if self.edge=="left" else self.proposed)


@dataclass(frozen=True)
class Reorder:
    """PrimarySegmentReorderDraft uses the stationary clips' original midpoints."""
    key:str
    ids:tuple
    index:int
    revision:int
    insertion:float
    view:object=None
    error:str=""

    @classmethod
    def propose(cls,tl,item,delta,event):
        from bisect import bisect_left
        from .timeline_transfer import moved_project
        doc=tl.doc
        clips=doc.data["clips"]
        key=item["id"]
        selected=set(doc.selection) if key in doc.selection else {key}
        moving=[c for c in clips if c["id"] in selected]
        ids=tuple(c["id"] for c in moving)
        stationary=[c for c in clips if c["id"] not in selected]
        slot=clips.index(moving[0])
        start=item["start"]
        delta=tl.snap(start+delta,event,key,offsets=(0.,item["duration"]),
                      initial=(start,start+item["duration"]))-start
        edge=(moving[0]["start"] if delta<0 else moving[-1]["start"]+moving[-1]["duration"])+delta
        mids=[c["start"]+c["duration"]/2 for c in stationary]
        index=bisect_left(mids,edge,0 if delta<0 else slot,len(mids) if delta>0 else slot)
        before=tl.primary_draft
        if (isinstance(before,cls) and before.key==key and before.index==index
                and before.ids==ids and before.revision==doc.revision):
            return before
        where=sum(c["duration"] for c in stationary[:index])
        address=(key,ids,index,doc.revision,where)
        if clips==stationary[:index]+moving+stationary[index:]:
            return cls(*address)
        try:
            # Run RecorderCore once per slot, including any attached subtitles,
            # audio and effects. Release reuses the same resolved graph.
            return cls(*address,view=moved_project(doc,ids,index))
        except (ValueError,OSError,RuntimeError) as error:
            return cls(*address,error=str(error))

    def commit(self,tl,item):
        if self.error:
            raise ValueError(self.error)
        if not self.view or self.revision!=tl.doc.revision:
            return
        with tl.doc.edit(tr("调整主片段顺序")):
            tl.doc.data.update(self.view.data)
            tl.doc.choose(self.key,*self.ids)
        tl.seek.emit(tl.doc.lookup(self.key)["start"])


def destination(tl,item,origin,pos,delta,event):
    """A handle always trims. A lifted clip keeps using its original gesture clock."""
    rows=[(row,rect) for row,(_,rect) in zip(tl._projected,tl.track_rects)]
    screen=next((rect for row,rect in rows if row.key=="screen"),None)
    if screen is None:
        return
    dx,dy=pos.x()-origin.x(),pos.y()-origin.y()
    top=screen.top()
    key=track(item)
    selected=tl.doc.selected()
    def clock():
        return tl.snap(clamp(item["start"]+delta,0.,tl.duration),event,item["id"])
    if key=="screen":
        lifting=tl.drop_target is not None and tl.drop_target.kind=="toOverlay"
        wants=(pos.y()<top if lifting else
               pos.y()<top-6 and (dy<-24 or dy<-14 and abs(dy)>abs(dx)*.75))
        if (not wants or len(tl.doc.data["clips"])<2 or not item.get("path") or
                sum(track(x)=="screen" for x in selected)>1 or "sticker" in tl.doc.data["locks"]):
            return
        layer=None
        height=32.
        y=max(top-height-4,tl.ruler_height+2)
        for row,rect in rows:
            if row.key in VISUAL and rect.top()<=pos.y()<rect.bottom():
                layer=row.layer
                height=clamp(rect.height()-6,20.,32.)
                y=rect.center().y()-height/2
                break
        time=clamp(clock(),0.,max(0.,tl.duration-2*item["duration"]))
        return Target("toOverlay",time,layer,QRectF(tl.left,y,tl.span,height),item["duration"])
    if (abs(dy)<=8 or len(selected)>1 or key not in (*VISUAL,*AUDIO)):
        return
    center=next((r.center().y() for r,e in tl.slots if e["id"]==item["id"]),origin.y())
    y=center+dy
    if key in VISUAL:
        if screen.top()<=y<screen.bottom():
            if "screen" in tl.doc.data["locks"] or (item["type"]=="motion" and not item.get("html_path")):
                return
            return Target("toMain",clamp(clock(),0.,tl.duration),None,screen)
        layers=[(row.layer,r) for row,r in rows if row.layer is not None and row.key in VISUAL]
        if y>=top or not layers:
            return
        if y<layers[0][1].top():
            return Target("newLayer",0.,None,layers[0][1])
        for layer,bounds in layers:
            if bounds.top()<=y<bounds.bottom():
                if layer!=item.get("layer",0):
                    return Target("layer",0.,layer,bounds)
                return
        return Target("newLayerBelow",0.,None,layers[-1][1])
    audio=[(row.entries[0].get("lane",0),r) for row,r in rows
           if row.key in AUDIO and row.entries and not row.collapsed]
    for lane,rect in audio:
        if y<rect.bottom():
            if lane!=item.get("lane",0):
                return Target("audio",0.,lane,rect)
            return
    if audio:
        return Target("newAudio",0.,None,audio[-1][1])


def commit(tl,target,item):
    d=tl.doc
    if target.kind in ("toOverlay","toMain"):
        owner=tl.window()
        entry=transfer(d,item,target.time,layer=target.lane,settings=getattr(owner,"settings",None),
                       cache_dir=getattr(owner,"cache_dir",None))
        if entry and target.kind=="toOverlay":
            tl._all_layers=True
            tl.folded.discard("layers")
            tl.save_track_preferences()
        return
    with d.edit("调整音轨" if target.kind in ("audio","newAudio") else "调整层级"):
        effects=d.data["effects"]
        if target.kind=="audio":
            item["lane"]=target.lane
        elif target.kind=="newAudio":
            item["lane"]=1+max((v.get("lane",0) for v in effects if v.get("type")=="audio"),default=0)
        elif target.kind=="layer":
            item["layer"]=target.lane
        elif target.kind=="newLayerBelow":
            visual=[v for v in effects if v.get("type") in VISUAL_TYPES]
            item["layer"]=min((v.get("layer",0) for v in visual),default=0)-1
        # EditorStore.assign leaves the layer unchanged for a .newLayer drop.
        if d.locked(item):
            raise ValueError(tr("此轨道已锁定。"))


def paint(tl,p,target):
    """TimelineRangePreview, TimelineInsertionNeedle and laneDropHighlight."""
    from .timeline import label_font,pill,tone,LEFT,CENTER
    from .timeline_metrics import CORNER
    p.save()
    p.setClipRect(QRectF(tl.left,tl.ruler_height,tl.span,
                         tl.height()-tl.ruler_height-tl.overview_height),Qt.ClipOperation.IntersectClip)
    box=target.bounds
    left,right=tl.left,tl.left+tl.span
    if target.kind in ("toOverlay","toMain"):
        lifting=target.kind=="toOverlay"
        x=tl.x(target.time)
        if lifting:
            start=max(left,x)
            end=min(right,x+target.length*tl.pps)
            if end>start:
                pill(p,QRectF(start,box.top(),end-start,box.height()),ink.action,CORNER)
            x=clamp(x,left+2,right-2)
        y=box.top()
        pill(p,QRectF(x-1,y+1,2,box.height()-2),ink.action,1)
        pill(p,QRectF(x-3.5,y-1,7,7),ink.action,3.5)
        after=right-x>=min(162,x-left)
        available=max(1,min(196,(right-x if after else x-left)-9))
        text=tr("移到画面叠加" if lifting else "插入到这里")
        p.setFont(label_font(p,11,bold=True))
        name=p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideMiddle,int(max(0,available-29)))
        width=min(available,p.fontMetrics().horizontalAdvance(name)+29)
        label=QRectF(x+5 if after else x-5-width,y+5,width,19)
        pill(p,label,ink.action,5)
        glyph(p,"timeline.stack" if lifting else "timeline.plus",
              QRectF(label.left()+7,label.top()+4,11,11),"#FFFFFF")
        p.setPen(QColor("#FFFFFF"))
        p.drawText(label.adjusted(22,0,-7,0),LEFT,name)
    elif target.kind in ("layer","audio"):
        pill(p,QRectF(left+1,box.top()+1,tl.span-2,box.height()-2),tone(ink.body,.08),6)
    else:
        text=tr("新建音轨" if target.kind=="newAudio" else "新建轨道")
        p.setFont(label_font(p,10,bold=True))
        width=p.fontMetrics().horizontalAdvance(text)+12
        y=box.top() if target.kind=="newLayer" else box.bottom()-16
        badge=QRectF(left+4,y,width,16)
        pill(p,badge,ink.body,8)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(badge,CENTER,text)
        p.fillRect(QRectF(badge.right()+6,y+7,right-badge.right()-6,2),QColor(ink.body))
    p.restore()

