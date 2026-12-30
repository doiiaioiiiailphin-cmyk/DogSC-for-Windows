"""Editing targets mirror ScreenEffectEditing, EditorLensTexturePicker and RecordingLens."""
from __future__ import annotations

from engine.style import DEFAULT_STYLE
from formats.optics import COMPONENTS,SHOT_DEFAULTS,consistent_defaults,enabled,shot_defaults
from .document import uid,clip_at
from .theme import tr

APPEARANCE=("focus","vignette","texture")
MOVEMENT=("tracking","motion_blur")
SHOTS=("zoom","tilt")


def shots(data):
    return (e for e in data["effects"] if e.get("type") in SHOTS and e.get("target")!="video")


def component(values,group):
    return {field:values[field] for field in COMPONENTS[group] if field in values}


def clear_fields(table,groups):
    for group in groups:
        for key in COMPONENTS[group]:table.pop(key,None)


def new_shot_lens(doc):
    """A project preference, never the complete look of the selected shot."""
    return shot_defaults(doc.data.get("shot_creation_lens",getattr(doc,"opening_shot_effects",{})))


def inherit_lens(doc,item):
    # Only called by manual creation commands. Agent additions, generated
    # zooms, pasted clips and existing shots retain their own lens.
    if item.get("target")=="video" or item.get("lens") is not None:return
    values=new_shot_lens(doc)
    if values:item["lens"]=values


def forget_shot_effects(data,groups):
    reset=set(groups).intersection(SHOT_DEFAULTS)
    if not reset:return
    observed=set()
    saved=data.get("shot_creation_lens")
    current=(consistent_defaults(data,observed=observed) if saved is None else shot_defaults(saved))
    if reset.isdisjoint(current) and reset.isdisjoint(observed):return
    clear_fields(current,reset)
    data["shot_creation_lens"]=current


def default_lens(data,clip=None):
    return DEFAULT_STYLE|data.get("style",{})|((clip or {}).get("style") or {})


def active(value):
    return enabled(value,"focus") or enabled(value,"vignette") or value.get("texture","none")!="none"


def summary(data,values,segment=False):
    from .inspector import TEXTURES
    labels=[tr(title) for k,title in (("focus","景深虚化"),("vignette","暗角")) if enabled(values,k)]
    if values.get("texture","none")!="none":labels.append(tr(TEXTURES[values["texture"]]))
    count=0 if segment else len(data.get("screen_effects",()))
    if count:
        text=tr("%lld 个选区").replace("%lld",str(count))
        if labels:return tr("仅运镜" if values.get("lens_scope")=="shotsOnly" else "全片")+" · "+text
        return text
    if labels:
        return " · ".join(labels) if len(labels)<3 else tr("%lld 项已启用").replace("%lld",str(len(labels)))
    if not segment:
        if any(active(c.get("style") or {}) for c in data.get("clips",())):return tr("分段设置")
        if any(active(x.get("lens") or {}) for x in shots(data)):return tr("仅运镜")
    return tr("未启用")


def without_appearance(snapshot):
    """Drop appearance only for the monitor. Never mutate the project or change tracking."""
    result=dict(snapshot,screen_effects=[])
    base=snapshot["style"].copy()
    clear_fields(base,APPEARANCE)
    for group in APPEARANCE:base.update(component(DEFAULT_STYLE,group))
    result["style"]=base
    clips=[]
    for item in snapshot["clips"]:
        style=(item.get("style") or {}).copy()
        clear_fields(style,APPEARANCE)
        clips.append(item|{"style":style})
    result["clips"]=clips
    effects=[]
    for e in snapshot["effects"]:
        if e.get("type") in SHOTS and e.get("lens"):
            local=e["lens"].copy()
            clear_fields(local,APPEARANCE)
            e=e|{"lens":local}
        effects.append(e)
    result["effects"]=effects
    return result


def compare(owner,on):
    monitor=getattr(owner.window(),"monitor",None)
    if not monitor or getattr(monitor,"compare_effects",False)==on:return
    monitor.compare_effects=on
    monitor.epoch+=1
    monitor.request()


def select_range(owner):
    doc=owner.doc
    if doc.duration<=0:return
    monitor=getattr(owner.window(),"monitor",None)
    if monitor:monitor.pause()
    t=min(max(0.,doc.position),max(0.,doc.duration-1e-9))
    ranges=doc.data.get("screen_effects",[])
    region=next((e for e in reversed(ranges) if e["start"]<=t<e["start"]+e["duration"]),None)
    if not region:
        left=max((e["start"]+e["duration"] for e in ranges if e["start"]+e["duration"]<=t),default=0.)
        right=min((e["start"] for e in ranges if e["start"]>t),default=doc.duration)
        length=min(3.,right-left)
        if length<=0:return
        start=max(left,min(t-length/2,right-length))
        region=dict(id=uid(),type="screen_effects",start=start,duration=length)
        with doc.edit("添加画面效果"):
            doc.data.setdefault("screen_effects",[]).append(region)
            doc.choose(region)
    else:doc.choose(region)
    owner.window().changed_selection()


def remove_range(owner,item):
    with owner.doc.edit("删除画面效果"):
        owner.doc.data["screen_effects"].remove(item)
        owner.doc.choose()
    # Removing the overlay returns the active selection to the canvas. The
    # completed navigation (including the selection observer) ends on overview.
    owner.home()


class Target:
    def __init__(self,owner,kind,item=None):
        self.owner=owner
        self.kind=kind
        self.item=item
        self.doc=owner.doc
        data=self.doc.data
        scene=item if kind=="segment" else None
        if kind in ("shot","range"):
            scene=clip_at(data,item["start"])
        values=default_lens(data,scene)
        if kind=="shot":
            self.local=item.get("lens",{})
            values.update(self.local)
        elif kind=="range":
            if values["lens_scope"]!="whole":
                for group in APPEARANCE:values.update(component(DEFAULT_STYLE,group))
            for group in APPEARANCE:values.update(component(item,group))
        self.values=values

    def changed(self,group):
        return self.kind=="shot" and any(k in self.item.get("lens",{}) for k in COMPONENTS[group])

    def reset(self,groups,title):
        with self.doc.edit(title):
            forget_shot_effects(self.doc.data,groups)
            local=self.item.get("lens",{})
            clear_fields(local,groups)
            self.item.pop("legacy_lens",None)
            if "texture" in groups:self.item.pop("texture_override",None)
            if not local:self.item.pop("lens",None)
        self.refresh()

    def refresh(self):
        from PySide6.QtCore import QTimer
        ui=self.owner
        QTimer.singleShot(0,ui,lambda:ui.refresh(True))

    def set(self,group,changes,refresh=False,merge=None,title="调整画面效果"):
        ui=self.owner
        data=self.doc.data
        compare(ui,False)
        if getattr(ui,"compare_button",None):
            ui.compare_button.setChecked(False)
        values=self.values|changes
        fields=component(values,group) if group in COMPONENTS else {}
        fields.update(changes)
        if group in SHOT_DEFAULTS and component(self.values,group)==fields:return
        with self.doc.edit(title,(merge,self.kind,tuple(self.doc.selection)) if merge else None):
            if self.kind=="shot":
                if group in SHOT_DEFAULTS:
                    data["shot_creation_lens"]=new_shot_lens(self.doc)|fields
                self.item.pop("legacy_lens",None)
                local=self.item.setdefault("lens",{})
                local.update(fields)
                if group=="texture":self.item["texture_override"]=True
            elif self.kind=="range":
                self.item.update(fields)
            elif self.kind=="segment":
                self.item.setdefault("style",{}).update(fields)
            else:
                data["style"].update(fields)
                # applyProgrammeEffects propagates to explicit scene styles.
                # Existing shot overrides survive the programme adjustment.
                if group in APPEARANCE or group=="scope":
                    forget_shot_effects(data,[group])
                    for clip in data["clips"]:
                        if clip.get("style"):
                            clip["style"].update(fields)
                            clip["style"]["lens_scope"]=values["lens_scope"]
        self.values.update(fields)
        if ui.scope_button:ui._update_scope()
        if refresh:self.refresh()

    def coverage(self,selection):
        ui=self.owner
        if selection=="range":
            select_range(ui)
            return
        target=self
        if self.kind=="range":
            self.doc.choose()
            target=Target(ui,"programme")
            ui.action.emit("selection_only")
            ui.show_page("screenEffects")
        scope="shotsOnly" if selection=="shotsOnly" else "whole"
        if target.values["lens_scope"]!=scope:target.set("scope",dict(lens_scope=scope),True)

    def apply_texture(self):
        with self.doc.edit("应用到全部运镜"):
            for e in shots(self.doc.data):
                e.setdefault("lens",{}).update(component(self.values,"texture"))
                e["texture_override"]=True
        self.refresh()
