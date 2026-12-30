"""Camera drift strip, source anchor edits and bounded audition (EditorTimelineCameraSync)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer
from PySide6.QtGui import QColor, QPainterPath, QPen

from engine.drawing import color, shaped
from engine.sync import _correction, placement
from .camera_layout import adjust_sync, source_match, sync_state
from .document import clamp, clip_at, finish, uid
from .theme import ink, tr, glyph, font
from .timeline_menu import menu

CENTER=Qt.AlignmentFlag.AlignCenter


def source_clock(segment):
    return segment.get("native_in",segment["in"]),segment.get("native_rate") or segment["speed"]


def samples(data,current,anchors):
    """One independent path per segment, including repeated source ranges."""
    for clip in data["clips"]:
        if not source_match(current,clip):
            continue
        start,rate=source_clock(clip)
        if rate<=0:
            continue
        end=start+clip["duration"]*rate
        yield "start",clip["start"],_correction(anchors,start),None
        for item in anchors:
            if start<=item["sourceTime"]<end:
                yield "anchor",clip["start"]+(item["sourceTime"]-start)/rate,item["offset"],item
        yield "end",finish(clip),_correction(anchors,end),None


def ms(t):
    value=int(abs(t)*1000+.5)
    return f"{(-value if t<0 else value):+d} ms"


class SyncLane:
    def __init__(self,timeline):
        self.timeline=timeline
        self.doc=timeline.doc
        self.selected=None
        self.draft=None
        self.reset_regions()
        self.clock=QTimer(timeline)
        self.clock.setInterval(40)
        self.clock.timeout.connect(self.check)

    def active(self):
        ui=getattr(self.timeline.window(),"inspector",None)
        if "camera_sync" not in getattr(ui,"expanded_sections",()):
            return False
        clip=clip_at(self.doc.data,self.doc.position)
        return bool(clip and clip.get("camera"))

    def selected_anchor(self):
        if not self.selected or not self.active():return None
        clip=clip_at(self.doc.data,self.doc.position)
        anchors=((clip.get("sync") or {}).get("camera") or {}).get("syncAnchors") or []
        return next((a for a in anchors if a["id"]==self.selected),None)

    def select(self,uid):
        if self.selected==uid:return
        self.selected=uid
        refresh=getattr(self.timeline.window(),"update_timeline_buttons",None)
        if refresh:refresh()

    def reset_regions(self):
        self.points=[]
        self.actions=[]
        self.bounds=QRectF()

    def paint(self,p,box):
        tl=self.timeline
        clip=clip_at(self.doc.data,self.doc.position)
        if not clip:
            return
        anchors=((clip.get("sync") or {}).get("camera") or {}).get("syncAnchors") or []
        baseline=placement(clip,"camera")[1]-placement(clip,"microphone")[1]
        self.bounds=box
        width=tl.duration*tl.pps
        left=tl.x(0)
        top=box.top()
        limit=max(.1,max((abs(a["offset"]) for a in anchors),default=0.))*1.18
        def ordinate(x):
            return top+box.height()*(41-14*clamp(x/limit,-1.,1.))/62
        base=ordinate(0)
        pen=QPen(color(ink.focus,.30),1.)
        pen.setDashPattern([4.,4.])
        p.setPen(pen)
        p.drawLine(QPointF(left,base),QPointF(left+width,base))
        path=QPainterPath()
        for kind,t,value,item in samples(self.doc.data,clip,anchors):
            pos=QPointF(tl.x(t),ordinate(value))
            if kind=="start":
                path.moveTo(pos)
            else:
                path.lineTo(pos)
            if item:
                self.points.append((pos,item,t))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(ink.focus),2.,Qt.PenStyle.SolidLine,Qt.PenCapStyle.FlatCap,Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        p.setFont(font(10,True,True))
        title=tr("基准 %@").replace("%@",ms(baseline))
        rect=QRectF(left+7,top+5,p.fontMetrics().horizontalAdvance(title)+12,18)
        p.fillPath(shaped(rect,9),color(ink.raised,.92))
        p.setPen(QColor(ink.focus))
        p.drawText(rect,CENTER,title)
        if not anchors:
            p.setPen(color(ink.secondary,.8))
            p.setFont(font(10))
            p.drawText(QRectF(left+104,top+8,width-104,13),Qt.AlignmentFlag.AlignLeft,
                       tr("双击添加同步点 · 单击空白取消选中"))
        target=None
        for pos,item,t in self.points:
            chosen=item.get("id")==self.selected
            if chosen and self.draft:
                pos=QPointF(tl.x(self.draft[0]),ordinate(self.draft[1]["offset"]))
                item=self.draft[1]
            if chosen and target is None:
                target=(pos,item,t)
            p.save()
            p.translate(pos)
            p.rotate(45.)
            p.setBrush(QColor("#ffffff" if chosen else ink.focus))
            p.setPen(QPen(QColor(ink.focus),2 if chosen else 1))
            p.drawRoundedRect(QRectF(-5.5,-5.5,11.,11.),2.,2.)
            p.restore()
        if target:
            pos,item,t=target
            x=clamp(pos.x()+15,left+98,left+max(width-188,98))
            controls=QRectF(x,top+3,178,34)
            p.setPen(QPen(color(ink.focus,.45),.75))
            p.setBrush(color("#000000",.84))
            p.drawRoundedRect(controls,6.,6.)
            p.setFont(font(10,True,True))
            p.setPen(QColor("#88C3FF"))
            p.drawText(controls.adjusted(4,0,-117,0),CENTER,ms(baseline+item["offset"]))
            step=max((sync_state(self.doc) or {}).get("frame",.04),.04)
            title=str(int(step*1000+.5))
            for i,(name,delta) in enumerate((("延"+title,-step),("提"+title,step),("",None))):
                rect=QRectF(x+64+i*38,top+6,34,28)
                if name:
                    p.setFont(font(10,True))
                    p.setPen(QColor("#ffffff"))
                    p.drawText(rect,CENTER,name)
                else:
                    glyph(p,"trash",QRectF(rect.x()+9,rect.y()+6,16,16),"#FF9388")
                self.actions.append((rect,item,t,delta))

    def inside(self,point):
        return (self.timeline.ruler_height<=point.y()<self.timeline.height()-self.timeline.overview_height
                and not self.bounds.isEmpty() and self.bounds.top()<=point.y()<self.bounds.bottom())

    def mapped(self,x):
        t=clamp(self.timeline.at(x),0.,max(0.,self.doc.duration-.000001))
        clip=clip_at(self.doc.data,t)
        current=clip_at(self.doc.data,self.doc.position)
        if not (clip and current and current.get("camera") and source_match(current,clip)):
            return None
        start,rate=source_clock(clip)
        return t,start+max(0.,t-clip["start"])*rate

    def press(self,event):
        pt=event.position()
        if not self.inside(pt):
            self.select(None)
            return False
        for rect,item,t,delta in self.actions:
            if rect.contains(pt):
                if event.button()==Qt.MouseButton.LeftButton:
                    self.nudge(item,t,delta)
                return True
        for pos,item,t in reversed(self.points):
            if abs(pt.x()-pos.x())>14 or abs(pt.y()-pos.y())>14:
                continue
            self.select(item["id"])
            if event.button()==Qt.MouseButton.RightButton:
                step=max(sync_state(self.doc)["frame"],.04)
                n=int(step*1000+.5)
                menu(self.timeline,[(f"画面延后 {n}ms",lambda:self.nudge(item,t,-step)),
                                    (f"画面提前 {n}ms",lambda:self.nudge(item,t,step)),None,
                                    ("删除同步点",lambda:self.nudge(item,t,None))],event.globalPosition().toPoint())
            else:
                self.timeline.drag=("camera_sync",pt,item,t)
            self.timeline.update()
            return True
        self.select(None)
        self.timeline.update()
        return True

    def double_click(self,event):
        pt=event.position()
        if not self.inside(pt):
            return False
        result=self.mapped(pt.x())
        if result and pt.x()>=self.timeline.left and event.button()==Qt.MouseButton.LeftButton:
            t,source=result
            anchors=sync_state(self.doc)["anchors"]
            item=dict(id=uid(),sourceTime=source,offset=_correction(anchors,source))
            self.commit(item,t)
        return True

    def move(self,event):
        drag=self.timeline.drag
        if not drag or drag[0]!="camera_sync":
            return False
        _,pt,item,t=drag
        result=self.mapped(event.position().x())
        if result:
            time,stamp=result
            self.draft=(time,dict(item,sourceTime=stamp,
                                  offset=clamp(item["offset"]-(event.position().y()-pt.y())*.010,-10.,10.)))
            self.timeline.update()
        return True

    def release(self,event):
        drag=self.timeline.drag
        if not drag or drag[0]!="camera_sync":
            return False
        self.timeline.drag=None
        if self.draft and (event.position()-drag[1]).manhattanLength()>=2:
            self.commit(self.draft[1],self.draft[0])
        else:
            self.timeline.seek.emit(drag[3])
        self.draft=None
        self.timeline.update()
        return True

    def nudge(self,item,time,amount):
        if amount is None:
            self.commit(item,time,True)
        else:
            self.commit(dict(item,offset=clamp(item["offset"]+amount,-10.,10.)),time)

    def commit(self,item,time,remove=False):
        try:
            adjust_sync(self.doc,"delete" if remove else "replace",anchor=item)
        except ValueError as exc:
            self.timeline.editError.emit(str(exc))
            return
        self.select(None if remove else item["id"])
        self.timeline.update()
        self.audition(time)

    def cancel(self):
        self.draft=None
        self.select(None)
        if self.clock.isActive():
            self.clock.stop()
            self.timeline.window().monitor.pause()

    def audition(self,time):
        """PlaybackController.swift:843–865 uses the playback clock."""
        monitor=getattr(self.timeline.window(),"monitor",None)
        if monitor is None or monitor.closed or monitor.canvas.crop is not None:
            return
        self.clock.stop()
        monitor.pause()
        self.target=time
        self.start=max(0.,time-.35)
        self.end=min(time+1.25,self.doc.duration)
        self.attempts=0
        monitor.seek(self.start)
        monitor.play()
        self.clock.start()

    def check(self):
        m=self.timeline.window().monitor
        self.attempts+=1
        if m.closed or m.canvas.crop is not None:
            self.clock.stop()
        elif self.doc.position>=self.end-.015 or self.attempts>=100:
            self.clock.stop()
            m.pause()
            m.seek(self.target)
            ui=self.timeline.window().inspector
            if ui.page=="camera" and "camera_sync" in ui.expanded_sections:
                ui.refresh(True)
        elif not m.playing or self.doc.position<self.start-.001:
            self.clock.stop()

