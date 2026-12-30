"""The timeline edits the authored motion, excluding its dormant return."""
from __future__ import annotations

from PySide6.QtCore import Qt,QRectF
from PySide6.QtGui import QColor,QPen,QFontMetricsF

from .theme import tr,ink,glyph

TYPES = ("zoom","tilt","camera_motion")


def length(item):
    size = item["duration"]
    if item.get("type") not in TYPES or item.get("pace")=="pull":
        return size
    return max(0.,size-max(0.,item.get("exit_transition",0.)))


def end(item):
    return item["start"] + length(item)


def split(doc,item,at):
    """Replace only the selected movement. Camera splits assign *two* fresh IDs."""
    from copy import deepcopy
    from engine.native_timeline import cut
    from formats.common import uuid_for
    from .document import collection
    bucket=doc.data[collection(item["type"])]
    old_id=uuid_for(item["id"])
    retained={uuid_for(x["id"]) for x in bucket if x is not item}
    generated=cut(doc.data,[item],at=at)
    pieces=sorted((v for k,v in generated.items() if k not in retained),key=lambda v:v["start"])
    if len(pieces)!=2:return
    updates=[]
    for change in pieces:
        part=deepcopy(item)
        for name in ("lens","texture_override","group_id","screen_entrance","preferred_enter","preferred_exit"):
            part.pop(name,None)
        part.update(change)
        if change["id"]==old_id:part["id"]=item["id"]
        updates.append(part)
    with doc.edit("分割"):
        index=bucket.index(item)
        bucket[index:index+1]=updates
        doc.choose(updates[-1])
        doc.position=at


def restore_after_removal(doc,selected):
    """Use the reducer's surviving return windows before the enclosing delete commits."""
    relevant=[e for e in selected if e.get("type") in TYPES]
    if not relevant:return
    from engine.native_timeline import cut
    from formats.common import uuid_for
    result=cut(doc.data,relevant)
    for target in doc.items(auxiliary=True):
        if target.get("type") not in TYPES:continue
        change=result.get(uuid_for(target["id"]))
        if not change or change["type"]!=target["type"]:continue
        if abs(target.get("exit_transition",0.)-change["exit_transition"])<1e-9:continue
        for key in ("duration","exit_transition","preferred_exit","exit_progress","intent_version","fade_out"):
            if key in change:target[key]=change[key]


def edit(doc, item, edge, delta):
    """Update coupled lanes and neighbouring transitions in the same undo step."""
    from engine.native_timeline import moved
    from formats.common import uuid_for
    if doc.locked(item) or abs(delta)<1e-10:
        return
    result=moved(doc.data,item,edge,delta)
    if not result:return
    fields=("start","duration","transition","exit_transition","enter_progress","exit_progress",
            "preferred_enter","preferred_exit","intent_version","lens","texture_override")
    with doc.edit("移动效果" if not edge else "修剪"):
        for target in doc.items(auxiliary=True):
            if target.get("type") not in TYPES:
                continue
            change=result.get(uuid_for(target["id"]))
            if not change or change["type"]!=target["type"]:
                continue
            this=target["id"]==item["id"]
            relocated=abs(change["start"]-target["start"])>=1e-9
            if not this and not relocated and all(abs(change.get(k,0.)-target.get(k,0.))<1e-9
                   for k in ("duration","exit_transition","transition")):
                continue
            for k in fields:
                if k in ("lens","texture_override") and not relocated:continue
                if k in change:
                    previous=target.get(k)
                    value=change[k]
                    if isinstance(value,(int,float)) and isinstance(previous,(int,float)) and abs(value-previous)<1e-10:
                        continue
                    target[k]=value
                else:
                    target.pop(k,None)


def camera_title(item):
    # EditorTimelineInteraction.EditorMotionTimelineClip.trackLabel
    if item.get("opacity",1.)<=0:
        name="隐藏"
    elif item.get("shape")=="fullscreen":
        name="全屏"
    else:
        def third(v):return 0 if v<1./3 else 2 if v>2./3 else 1
        names=(("左上","上方","右上"),("左侧","居中","右侧"),("左下","下方","右下"))
        name=names[third(item.get("y",.82))][third(item.get("x",.86))]
    return tr("镜头 · %@").replace("%@",tr(name))


def paint(p, item, index, frame, view, active, hover=False):
    from engine.native_timeline import zoom_mark
    from .timeline import label_font,LEFT,tone,pill,plate_color
    label=ink.inverse if active else ink.title
    detail=ink.inverse if active else ink.body
    kind=item["type"]
    left,mid,width=view.left(),view.center().y(),view.width()
    text=""
    symbol=""
    icon_size=12
    gap=4
    p.setFont(label_font(p,11.5,bold=kind=="zoom"))
    if kind=="zoom":
        extended=item.get("target")=="video" and width>152
        show,icon,inset,room,path=zoom_mark(width,view.height(),length(item),
            item.get("transition",.7),item.get("exit_transition",.7),item.get("pace","hold"),extended,active)
        if not path.isEmpty():
            pen=QPen(tone(detail,.88 if active else .62),1.25,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin)
            p.strokePath(path.translated(left,view.top()),pen)
        if not show:return
        text=f"{item.get('scale',1.6):.2f}".rstrip("0").rstrip(".")+"×"
        if extended:text+=" · "+tr("叠加视频")
        if icon:symbol="timeline.zoom"
        left+=inset
    elif kind=="camera_motion":
        if width<28:return
        gap,icon_size=5,13
        inset=11 if active else 10
        left+=inset
        room=max(1.,width-inset*2)
        symbol="timeline.video"
        if width>=60:text=camera_title(item)
    else:
        # TimelineMotionMark: its original diamond is a rotated square.
        side=5 if frame.width()>25 else 2.5
        inset=2 if frame.width()<24 else 10 if (active or hover) else 6
        x0=frame.left()+inset
        x1=frame.right()-inset
        if x1-x0>2*side:
            p.fillRect(QRectF(x0+side,mid-.5,x1-x0-2*side,1),tone(detail,.42))
        for x in (x0+side/2,x1-side/2):
            p.save()
            p.translate(x,mid)
            p.rotate(45)
            p.fillRect(QRectF(-side/2,-side/2,side,side),tone(detail,.64))
            p.restore()
        if width<=68:return
        if width>96:symbol="timeline.cube"
        text=tr("3D %lld").replace("%lld",str(index+1))
        x=max(left,frame.left()+(16 if (active or hover) else 12))
        size=QFontMetricsF(p.font()).horizontalAdvance(text)+10+(icon_size+gap if symbol else 0)
        box=QRectF(x,mid-7,min(width-30,size),14)
        pill(p,box,ink.action if active else plate_color("tilt"),4)
        room=box.width()-10
        left=x+5
    if symbol:
        glyph(p,symbol,QRectF(left,mid-icon_size/2,icon_size,icon_size),label)
        left+=icon_size+gap
        room-=icon_size+gap
    if text and room>1:
        p.setPen(QColor(label))
        s=p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,round(room))
        p.drawText(QRectF(left,view.top(),room,view.height()),LEFT,s)

