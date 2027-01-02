"""EditorInspectorCommands camera layouts and source-relative sync edits."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
import json

from engine.style import DEFAULT_STYLE, resolved_style
from engine.sync import placement, _correction
from formats.styles import native_camera
from formats.optics import SHAPES

from .document import clip_at, clamp, finish, uid

GEOMETRY=("camera_layout","camera_x","camera_y","camera_shape","camera_w","camera_h","camera_radius")
SAVED="layout-presets"
SHAPE_ID={v:k for k,v in SHAPES.items()}


def presets(settings):
    if settings is None:
        return []
    try:
        saved=json.loads(settings.value(SAVED,"[]"))
    except (TypeError,ValueError):
        return []
    expected={"name","layout","cameraPosition","cameraSize","cameraRoundness","screenPosition","screenScale"}
    def valid(value):
        return type(value) in (int,float) and -1e6<value<1e6 and isfinite(value)
    return [p for p in saved if isinstance(p,dict) and expected<=p.keys() and
            isinstance(p["name"],str) and p["layout"] in tuple(SHAPES) and
            all(valid(p[k]) for k in ("cameraSize","cameraRoundness","screenScale")) and
            all(isinstance(p[k],dict) and all(valid(p[k].get(axis)) for axis in ("x","y"))
                for k in ("cameraPosition","screenPosition"))] if isinstance(saved,list) else []


def save_layout(settings,name,style,project):
    name=name.strip()
    if not name:
        return
    entries=[p for p in presets(settings) if p["name"]!=name]
    if style is not None:
        style=DEFAULT_STYLE|style
        c=native_camera(style,project["width"],project["height"])
        entries.append(dict(name=name,layout=SHAPE_ID[c["shape"]],cameraPosition=c["position"],
                            cameraSize=c["size"],cameraRoundness=c["roundness"],
                            screenPosition=dict(x=style["x"],y=style["y"]),screenScale=style["scale"]))
    settings.setValue(SAVED,json.dumps(entries,ensure_ascii=False))


def body_end(shot):
    return finish(shot)-shot.get("exit_transition",0.)


def motion_limits(shot,shots):
    """MotionInspectorLogic.maximumCameraDuration uses UUID as the ordering tie-breaker."""
    order=lambda item:(item["start"],item["id"])
    rows=sorted(shots,key=order)
    i=rows.index(shot)
    upper=(rows[i+1]["start"]-shot["start"] if i+1<len(rows)
           else max(3.,body_end(shot)-shot["start"]))
    return i+1,max(upper,.08)


def retime(doc,item,field,value):
    """Keep Swift's timing.duration and its optional return distinct on the time line."""
    body=body_end(item)-item["start"]
    with doc.edit("调整摄像运动过渡" if field=="transition" else "调整摄像运动时长",
                  ("motion",item["id"],field)):
        if field=="transition":
            item.update(transition=clamp(value,0,body),enter_progress=0.)
            return
        _,limit=motion_limits(item,doc.data["camera_motion"])
        upper=min((e["start"] for e in doc.data["camera_motion"] if e["start"]>item["start"]),
                  default=doc.duration)-item["start"]
        body=min(upper,clamp(value,.08,limit))
        leave=min(item.get("exit_transition",0.),max(0.,upper-body))
        item.update(duration=body+leave,exit_transition=leave,
                    transition=min(body,item.get("transition",0.)))


def fit(now,items,length,transition=.7,curve="spring",*,requested=0.):
    """RecorderCore EditorTimeline.swift:535–585, manual or point insertion."""
    prev=max((e for e in items if e["start"]<=now),key=lambda e:e["start"],default=None)
    upper=min((e["start"] for e in items if e["start"]>now),default=length)
    touch=body_end(prev) if prev else 0.
    leave=prev.get("exit_transition",0.) if prev else 0.
    lower=touch+(leave if leave>.0001 else transition) if prev else 0.
    start=clamp(now,touch,upper)
    if start<lower:
        start=touch
    duration=clamp(length*.15,.5,1.2) if abs(requested)<.08 else max(abs(requested),.16)
    end=min(start+duration,upper)
    if start+duration>upper:
        start=max(end-duration,touch)
    if end-start<.1599:
        raise ValueError("播放头附近没有空间添加布局动画，请先移动播放头。")
    out=min(transition,max(0.,upper-end))
    return dict(start=start,duration=end-start+out,transition=min(transition,end-start),
                exit_transition=out,easing=curve)


def _make_room(shots,when):
    # Timing.duration excludes the optional return in RecorderCore. Locally
    # both durations share a single interval. Trim the return at an exact join.
    for item in shots:
        if item["start"]<when<finish(item) and body_end(item)<=when+.0001:
            item["duration"]=when-item["start"]
            item["exit_transition"]=0.


def manual(doc,start,end):
    """EditorTimelineMotionEditing.createManualMotionClip for the camera lane."""
    data=doc.data
    if "camera" in data["locks"] or not any(c.get("camera") for c in data["clips"]):
        return
    shots=data.get("camera_motion",[])
    style=data.get("style",{})
    try:
        timing=fit(min(start,end),shots,doc.duration,style.get("default_zoom_transition",.7),
                   style.get("default_zoom_easing","spring"),requested=end-start)
    except ValueError:
        return
    camera=native_camera(resolved_style(data),data["width"],data["height"])
    item=dict(id=uid(),type="camera_motion",**timing,shape=SHAPE_ID[camera["shape"]],**camera["position"],
              size=min(camera["size"]*1.25,1.),roundness=camera["roundness"],opacity=1.)
    with doc.edit("添加摄像运动"):
        _make_room(shots,timing["start"])
        data.setdefault("camera_motion",[]).append(item)
        doc.choose(item)
    return item


def insert_layout(doc,choice="current",preset=None):
    data=doc.data
    shots=data.get("camera_motion",[])
    screens=[e for e in data["effects"] if e["type"]=="tilt"]
    now=doc.position
    active=next((e for e in shots if e["start"]<=now<body_end(e)),None)
    screen=next((e for e in screens if e["start"]<=now<body_end(e)),None) if preset else None
    if choice=="current" and not preset and active:
        doc.choose(active)
        return active
    if "camera" in data["locks"] or preset and "tilt" in data["locks"]:
        raise ValueError("此轨道已锁定。")
    if active:
        timing={k:active[k] for k in ("start","duration","transition","exit_transition",
               "easing","enter_progress","exit_progress","custom_curve") if k in active}
    else:
        timing=fit(now,shots+(screens if preset else []),doc.duration,
                   data.get("style",{}).get("default_zoom_transition",.7),
                   data.get("style",{}).get("default_zoom_easing","spring"))
    clip=clip_at(data,timing["start"])
    camera=native_camera(resolved_style(data,clip),data["width"],data["height"])
    target=dict(shape=SHAPE_ID[camera["shape"]],**camera["position"],size=camera["size"],
                roundness=camera["roundness"],opacity=1.)
    if preset:
        pos=preset["cameraPosition"]
        target.update(shape=preset["layout"],x=pos["x"],y=pos["y"],size=preset["cameraSize"],
                      roundness=preset["cameraRoundness"],group_id=(active or {}).get("group_id")
                      or (screen or {}).get("group_id") or uid())
    elif choice=="fullscreen":
        target.update(shape="fullscreen",x=.5,y=.5,size=1.)
    elif choice=="current":
        if camera["isFullscreen"]:
            target.update(shape="fullscreen",x=.5,y=.5,size=1.)
        previous=max((e for e in shots if e["start"]<=timing["start"]),key=lambda e:e["start"],default=None)
        if previous:
            target.update({k:previous[k] for k in tuple(target) if k in previous})
    with doc.edit("在播放头添加摄像运动" if choice=="current" and not preset else "切换摄像头布局"):
        if not active:
            _make_room(shots,timing["start"])
            active=dict(id=uid(),type="camera_motion",**timing)
            data.setdefault("camera_motion",[]).append(active)
        active.update(target)
        if preset:
            if not screen:
                _make_room(screens,timing["start"])
                screen=dict(id=uid(),type="tilt",**timing)
                from .lens_edits import inherit_lens
                inherit_lens(doc,screen)
                data["effects"].append(screen)
            pos=preset["screenPosition"]
            screen.update(x=pos["x"],y=pos["y"],scale=preset["screenScale"],pitch=0.,yaw=0.,roll=0.,
                          perspective=.65,group_id=active["group_id"])
        for lane in ("camera","tilt") if preset else ("camera",):
            if lane in data.get("hidden",()):
                data["hidden"].remove(lane)
        doc.choose(active)
    return active


def source_match(clip,other):
    if not other.get("camera"):
        return False
    if clip.get("source_id"):
        return (other.get("source_id") or other.get("id"))==clip["source_id"]
    return clip.get("path")==other.get("path") and clip["camera"]==other["camera"]


def sync_state(doc):
    clip=clip_at(doc.data,doc.position)
    if not clip or not clip.get("camera"):
        return None
    lead,source=placement(clip,"camera")
    mic=placement(clip,"microphone")[1] if clip.get("microphone") else 0.
    clock=clip.get("native_in",clip["in"])+(doc.position-clip["start"])*(clip.get("native_rate") or clip["speed"])
    anchors=((clip.get("sync") or {}).get("camera") or {}).get("syncAnchors") or []
    from .media import probe
    try:
        fps=max(1.,float(probe(clip["camera"]).get("fps") or 25.))
    except (OSError,ValueError,RuntimeError):
        fps=25.
    point=min(anchors,key=lambda p:abs(p["sourceTime"]-clock),default=None)
    if point and abs(point["sourceTime"]-clock)>max(.5/fps,.020):
        point=None
    return dict(source=source,lead=lead,mic=mic,clock=clock,anchors=anchors,point=point,
                delta=source-mic,correction=_correction(anchors,clock),frame=1./fps)


def adjust_sync(doc,mode,amount=0.,*,anchor=None):
    state=sync_state(doc)
    if not state:
        return
    if "camera" in doc.data["locks"]:
        raise ValueError("此轨道已锁定。")
    clip=clip_at(doc.data,doc.position)
    lead,source=state["lead"],state["source"]
    anchors=deepcopy(state["anchors"])
    if mode=="reset":
        source=state["mic"]
    elif mode=="nudge":
        source=max(0.,source+amount)
    elif mode in ("replace","delete") and anchor is not None:
        anchors=[a for a in anchors if a["id"]!=anchor["id"]]
        if mode=="replace":
            anchors.append(deepcopy(anchor))
            anchors.sort(key=lambda p:p["sourceTime"])
    elif mode=="remove":
        if not state["point"]:
            return
        anchors.remove(state["point"])
    elif mode=="anchor":
        if state["point"]:
            p=anchors[anchors.index(state["point"])]
            p["offset"]=clamp(p["offset"]+amount,-10.,10.)
        else:
            anchors.append(dict(id=uid(),sourceTime=state["clock"],
                                offset=clamp(state["correction"]+amount,-10.,10.)))
            anchors.sort(key=lambda p:p["sourceTime"])
    else:
        raise ValueError(mode)
    with doc.edit("校正摄像头同步"):
        for item in (*doc.data["clips"],*doc.data.get("recordings",())):
            if not source_match(clip,item):
                continue
            target=item.setdefault("sync",{}).setdefault("camera",{})
            target.update(startOffset=lead,sourceStartTime=source)
            if anchors:
                if not state["anchors"]:
                    target["syncAnchorsRelativeToClock"]=True
                target["syncAnchors"]=deepcopy(anchors)
            else:
                target.pop("syncAnchors",None)
                target.pop("syncAnchorsRelativeToClock",None)
            item.setdefault("offsets",{})["camera"]=source-lead

