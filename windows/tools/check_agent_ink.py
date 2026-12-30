"""Offline verification against the unmodified AgentTimelineInk test target."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QImage
from PySide6.QtWidgets import QApplication
from engine.native_agent import AgentTimeline
from studio import theme
from studio.assistant_feedback import metrics
from studio.agent_layers import render
from agent_metrics import references

STAMP=100.
OUT=ROOT/".build"/"audit"/"ink-verified"
TARGETS={"clip":"sticker","clip-hidden":"sticker","audio":"audioClip","video":"videoClip",
         "sticker":"sticker","motion":"animation","highlight":"mosaic","zoom":"zoom",
         "screen-motion":"screenMotion","insert":"primarySegment","update":"sticker",
         "left-clip":"sticker"}


def fixture(source, reduced):
    name=source["case"]
    target=TARGETS.get(name)
    hidden=name in ("captions-folded","clip-hidden")
    revision=source["revision"]
    duration=99999
    tracks=[dict(kind=k,top=y,height=h,rows=[]) for k,y,h in
            (("subtitles",42,37),("zoom",144,38),("screenMotion",144,38))]
    targets=[[target,"x"]] if target else []
    if target and not hidden and target not in ("zoom","screenMotion","primarySegment"):
        tracks.append(dict(kind="post",top=145 if target in ("audioClip","mosaic") else 42,
                           height=40,rows=[targets]))
    view=dict(revision=revision,duration=duration,width=source["bounds"][2],
              height=source["bounds"][3],documentWidth=duration*16,offset=source["offset"],
              ruler=42,primaryTop=79,primaryHeight=65,subtitleHeight=None if hidden else 37,
              waveformOnly=False,tracks=tracks,segments=[],dark="-dark-" in source["modelImage"],
              reduced=reduced,scale=source["scale"])
    spans=source["spans"]
    if source.get("batchTotal"):
        spans=[[i*2,i*2+1] for i in range(1,13)]
    work=dict(turn="52F65429-565F-43D6-B046-3D8EF3B7AF7B",call="98409F4E-2171-4B1D-9EFB-B4730CE5192E",
              duration=duration,revision=41,method=source["method"],
              phase="succeeded" if source["committed"] else "resolved",spans=spans,targets=targets,
              commit=spans if source["committed"] else None,processedCuts=source.get("completedCuts"))
    return dict(view=view,work=work,labels={k:theme.tr(k) for k in metrics()["keys"]},sizes=metrics()["sizes"])


def find(frame):
    layers=frame["layers"]
    if not layers:
        return {}, {}, {}
    badge=text=cursor={}
    for x in layers[0].get("children",()):
        for child in x.get("children", ()):
            if "text" in child:
                badge,text=x,child
        if x.get("size")==[0,0]:
            cursor=x
    return badge,text,cursor


def pixels(image):
    img=image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    return np.frombuffer(img.constBits(),np.uint8).reshape(img.height(),img.width(),4).copy()


def draw(view, frame):
    w,h,s=view["width"],view["height"],view["scale"]
    out=QImage(w*s,h*s,QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(s)
    out.fill(0)
    p=QPainter(out)
    try:
        render(p,frame["layers"],QRectF(0,0,w,h),s)
    finally:
        p.end()
    return out


def error(a,b):
    if a is None or b is None:
        return 0 if a is b else 1e6
    a,b=np.asarray(a),np.asarray(b)
    return float(np.abs(a-b).max(initial=0)) if a.shape==b.shape else 1e6


def point(layer):
    return [x+y*.5 for x,y in zip(layer["origin"],layer["size"])]


def layer_checks(frame,ref):
    # Swift omits invisible children in the transport packet. Use the
    # original sublayer order at each depth, with exactly the same filter.
    tree={}
    for layer in ref["layers"]:
        path=layer["path"]
        if ".mask" in path or layer["hidden"] or layer["opacity"]<=0:
            continue
        tree.setdefault(path.rpartition(".")[0],[]).append(layer)
    items=[]
    def visit(parent,children,x,y):
        match=tree.get(parent,[])
        if len(match)!=len(children):
            raise AssertionError((ref["modelImage"],parent,len(match),len(children)))
        for source,child in zip(match,children,strict=True):
            name=source["path"]
            box=child["origin"]+child["size"]
            # A reflected pointer has a zero-area anchor, and is reported
            # independently as a point rather than as a clickable control.
            dx,dy=box[:2]
            assert bool(source.get("label"))==("text" in child), (name,source,child)
            items.append(dict(path=name,box=[x+dx,y+dy,*box[2:]],label=child.get("text"),
                              delta=error(source["frame"],box),
                              opacity=error(source["opacity"],child["opacity"]),
                              radius=error(source.get("corner",0),child.get("cornerRadius",0)),
                              border=error(source.get("borderWidth",0),child.get("borderWidth",0))))
            visit(name,child.get("children",()),x+dx,y+dy)
    visit("",frame["layers"],0.,0.)
    return items


def inspect(row,ref):
    inputs=fixture(ref,True)
    native=AgentTimeline()
    frame=native.step(STAMP,**inputs)
    native.close()
    checks={}
    for name,key in (("rects","rects"),("pointer","tip"),("visits","reviewStops"),("drag","dragFrom")):
        checks[name]=error(frame.get(name),ref.get(key))
    checks["kind"]=int(frame.get("phase")!=ref["kind"])
    badge,text,cursor=find(frame)
    checks["target"]=error(cursor.get("origin"),ref["layers"][-3]["position"])
    checks["arrow"]=int(bool(cursor.get("children"))==ref["layers"][-2]["hidden"])
    checks["badgeHidden"]=int(bool(badge)==row["tagHidden"])
    if not row["tagHidden"]:
        checks["tag"]=error(badge.get("origin",[])+badge.get("size",[]),row["tag"])
        checks["label"]=error(text.get("origin",[])+text.get("size",[]),row["frame"])
        checks["text"]=int(text.get("text")!=row["text"])
        checks["size"]=error(text.get("textSize"),row["size"])
        checks["color"]=error((np.array(text.get("color",[]))/[255,255,255,1]).tolist(),row["rgba"])
    picture=draw(inputs["view"],frame)
    ref_img=QImage(str(IN/row["modelImage"]))
    assert not ref_img.isNull()
    a,b=pixels(picture),pixels(ref_img)
    assert a.shape==b.shape,(row["case"],a.shape,b.shape)
    delta=np.abs(a.astype(np.int16)-b)
    selected=(a[:,:,3]>0)|(b[:,:,3]>0)
    err=dict(mae=float(delta.mean()),active=float(delta[selected].mean()),
             max=int(delta.max()),over32=int(np.count_nonzero(delta.max(axis=-1)>32)))
    if not row["tagHidden"]:
        s=ref["scale"]
        x,y,w,h=row["tag"]
        err["label"]=float(delta[round((y+3)*s):round((y+h-3)*s),round((x+20)*s):round((x+w-8)*s)].mean())
    path=OUT/row["modelImage"]
    assert picture.save(str(path))
    return checks,err,layer_checks(frame,ref),hashlib.sha256(path.read_bytes()).hexdigest()


def motion(ref):
    native=AgentTimeline()
    inputs=fixture(ref,False)
    start=native.step(STAMP,**inputs)
    tests=0
    worst=0
    def sample(t):
        return native.step(STAMP+max(1e-7,t))
    observations=[]
    for layer in ref["animated"]:
        for key,anim in layer.get("animations",{}).items():
            if key!="position" or layer["path"] not in ("0.2","0.3"):
                continue
            if layer.get("hidden"):
                continue
            values=anim["values"] if "values" in anim else [anim["from"],anim["to"]]
            for k,t in enumerate(anim.get("times",[0.,1.])):
                observations.append((t*anim["duration"],layer["path"],values[k]))
    for t,path,coords in sorted(observations):
        badge,text,cursor=find(sample(t))
        layer=badge if path=="0.2" else cursor
        worst=max(worst,error(point(layer) if layer else None,coords))
        tests+=1
    # Check the cursor when an animation is interrupted and the track
    # changes. A frame after clear must not resurrect a click or a label.
    native.step(STAMP+2.,clear=True)
    assert not native.step(STAMP+3.)["layers"]
    native.close()
    return dict(stops=tests, max=worst, duration=start["until"]-STAMP)


def run():
    global IN
    app=QApplication.instance() or QApplication([])
    IN=references(metrics()["runs"][0])
    OUT.mkdir(exist_ok=True,parents=True)
    rows=json.loads((IN/"labels.json").read_bytes())
    previous=None
    ledger=[]
    for row in rows:
        group=row["group"]
        if group!=previous:
            language="zh" if group.startswith("zh-") else "en"
            theme.configure(ROOT.parent/"dogsc"/"Resources",language,"dark" if "-dark-" in group else "light")
            previous=group
        name=group+"-"+row["case"]
        ref=json.loads((IN/(name+".json")).read_bytes())
        checks,stats,layers,sha=inspect(row,ref)
        observed=motion(ref)
        ledger.append(dict(name=name,checks=checks,pixels=stats,position=observed,layers=layers,sha256=sha))
    issues=[(r["name"],{k:v for k,v in r["checks"].items() if v>1.e-5}) for r in ledger
            if max(r["checks"].values())>1.e-5]
    summary=dict(total=len(ledger),parameters=sum(len(r["checks"]) for r in ledger),
                 mismatches=sum(len(e) for _,e in issues),mismatchedCases=len(issues),
                 positionChecks=sum(r["position"]["stops"] for r in ledger),
                 maxPositionDelta=max(r["position"]["max"] for r in ledger),
                 meanPixelError=float(np.mean([r["pixels"]["mae"] for r in ledger])),
                 activePixelError=float(np.mean([r["pixels"]["active"] for r in ledger])),
                 labelPixelError=float(np.mean([r["pixels"]["label"] for r in ledger if "label" in r["pixels"]])))
    records=[x for entry in ledger for x in entry["layers"]]
    summary.update(layerCount=len(records),layerDeltas={
        key:sum(x[key]>1e-5 for x in records) for key in ("delta","opacity","radius","border")})
    print(summary)
    print("issues",issues[:5])
    report=dict(run=metrics()["runs"][0],summary=summary,frames=ledger)
    (OUT.parent/"verified-agent-ink.json").write_text(json.dumps(report,indent=1,ensure_ascii=False),encoding="utf-8")
    assert not issues and summary["maxPositionDelta"]<.001


if __name__=="__main__":
    run()
