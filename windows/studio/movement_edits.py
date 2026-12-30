"""Editing commands backed by the unmodified DogSC transport and placement routines."""
from __future__ import annotations

from engine.native_motion import shot
from formats.common import uuid_for
from .document import clamp,finish
from .theme import tr


def current(data,at,kind="zoom"):
    return next((e for e in data["effects"] if e.get("type")==kind and
                 e["start"]<=at<finish(e)-e.get("exit_transition",0.)),None)


def place(ui,mode,at,end=None):
    doc=ui.doc
    host=ui.window()
    kind="tilt" if mode=="tilt" else "zoom"
    if doc.locked(dict(type=kind)):
        ui.info.emit(tr("此轨道已锁定。"))
        return
    if end is not None and end<at:at,end=end,at
    at=clamp(at,0.,doc.duration)
    if end is not None:end=clamp(end,at,doc.duration)
    monitor=getattr(host,"monitor",None)
    if monitor:monitor.pause()
    default=ui.settings.value("editor/zoomCreationScale",1.6,type=float) if ui.settings else 1.6
    item=shot(doc.data,mode,at,default_scale=default,end=end)
    if item is None:
        ui.info.emit(tr("播放头附近没有空间添加屏幕 3D，请先移动播放头。" if kind=="tilt" else
                        "播放头附近没有空间添加缩放，请先移动播放头。"))
        return
    existing=next((e for e in doc.data["effects"] if e["type"]==kind and uuid_for(e["id"])==item["id"]),None)
    title=("调整缩放" if existing else "添加缩放") if kind=="zoom" else "添加屏幕 3D"
    timeline=getattr(host,"timeline",None)
    with doc.edit(title):
        if existing:
            if kind!="tilt" and item.get("pace")!=existing.get("pace","hold"):
                item["id"]=existing["id"]
                existing.update(item)
            item=existing
        else:
            from .lens_edits import inherit_lens
            inherit_lens(doc,item)
            doc.data["effects"].append(item)
        if kind in doc.data["hidden"]:doc.data["hidden"].remove(kind)
        doc.choose(item)
    if timeline:
        timeline.extra.add(kind)
        timeline.folded.discard("lens")
        timeline.save_track_preferences()
    if monitor and end is None and abs(at-doc.position)>.001:monitor.seek(at)
    if hasattr(host,"changed_selection"):
        host.changed_selection()
        host.reflow()
    else:ui.selection()
    return item


# Apply fields owned by the requested binding only. In particular a focus move
# must leave an authored curve and any independent lens overrides unchanged.
FIELDS={
    "focus":("x","y","automatic","follow_reference"),
    "automatic":("automatic","x","y","follow_reference"),
    "transition":("preferred_enter","preferred_exit","transition","enter_progress","intent_version"),
    "exit_transition":("preferred_enter","preferred_exit","duration","exit_transition","exit_progress","intent_version"),
    "start":("start","duration","transition","exit_transition","preferred_enter","preferred_exit",
             "enter_progress","exit_progress","intent_version"),
    "scale":("scale",),
    "screen_entrance":("screen_entrance","transition","preferred_enter","enter_progress","fade_in"),
    "dynamic_tilt":("dynamic_tilt",),
    "tilt_angles":("pitch","yaw"),
    "roll":("roll",),
    "perspective":("perspective",),
}
FIELDS["duration"]=FIELDS["start"]
FIELDS["pace"]=("pace",)+FIELDS["start"]


def body(item):
    return max(0.,item["duration"]-item.get("exit_transition",0.))


def update(doc,item,command,value,y=0.):
    """Run the stock inspector's getter/setter against the current revision."""
    from engine.native_motion import binding
    changed=binding(doc.data,item,doc.position,command,value,y)
    if changed is None:return False
    fields=FIELDS[command]
    if item.get("type")=="tilt" and command in ("duration","transition","exit_transition","pace"):
        fields=fields+("fade_in","fade_out")
    for key in fields:
        if key in changed:
            v=changed[key]
            old=item.get(key)
            if isinstance(v,float) and isinstance(old,(float,int)) and abs(v-old)<1e-10:continue
            item[key]=v
        else:item.pop(key,None)
    return True


def edit(ui,key,value,y=0.,*,title="调整缩放",refresh=False,merge=True):
    item=ui.item
    if not item or ui.doc.locked(item):return
    with ui.doc.edit(title,("movement",item["id"],key) if merge else None):
        update(ui.doc,item,key,value,y)
    if refresh:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0,ui,lambda:ui.refresh(True))
    else:
        for name in ("envelope","focus_map","tilt_map"):
            view=ui.inputs.get(name)
            if view is not None:view.update()

