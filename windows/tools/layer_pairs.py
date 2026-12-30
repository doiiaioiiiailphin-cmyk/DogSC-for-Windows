"""Match macOS CALayer frames to the live Windows Swift packet by layer path."""
from __future__ import annotations
import hashlib
import math
import shutil

import numpy as np
from PIL import Image

from mac_controls import AUDIT,BASE,DEST,read


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(d,box,scale):
    x,y,w,h=box
    l,t=max(0,math.floor(x*scale)),max(0,math.floor(y*scale))
    r,b=max(0,math.ceil((x+w)*scale)),max(0,math.ceil((y+h)*scale))
    roi=d[t:b,l:r,:3]
    if not roi.size:
        return None
    return dict(area=roi.size//3,mae=round(float(roi.mean()),5),
                different=int(np.any(roi,axis=2).sum()),over12=int((roi.max(axis=2)>12).sum()))


def differences(left,right):
    def channels(path):
        with Image.open(path) as img:
            data=np.array(img.convert("RGBA"),np.uint16)
        data[:,:,:3]=(data[:,:,:3]*data[:,:,3:]+127)//255
        return data.astype(np.int16)
    a,b=channels(left),channels(right)
    if a.shape!=b.shape:
        raise ValueError((left,right))
    return np.abs(a-b).astype(np.uint8)


def ink_pairs(db):
    file=AUDIT/"verified-agent-ink.json"
    if not file.is_file():
        return
    report=read(file)
    if not report["summary"].get("layerCount"):
        return
    run=report["run"]
    root=DEST/"Windows"
    root.mkdir(exist_ok=True)
    for frame in report["frames"]:
        key=frame["name"]+"-layer"
        shot=db.execute("select * from shots where run=? and state=? and status='ok' and method='CALayer'",
                        (str(run),key)).fetchone()
        if not shot:
            raise ValueError((run,key))
        win=AUDIT/"ink-verified"/(key+".png")
        mac=BASE/shot["png"]
        sha=frame["sha256"]
        dst=root/(sha+".png")
        if digest(win)!=sha or digest(mac)!=shot["sha256"]:
            raise ValueError(("Changed image",win))
        if not dst.exists() or digest(dst)!=sha:
            shutil.copyfile(win,dst)
        if digest(dst)!=sha:
            raise ValueError(dst)
        d=differences(mac,win)
        # A browser's difference blend cannot compare translucent pixels. Include
        # alpha coverage as well as premultiplied RGB in the per-pixel distance.
        diff=root/(shot["sha256"]+"-"+sha+".png")
        if not diff.exists():
            Image.fromarray(np.maximum(d[:,:,:3],d[:,:,3:])).save(diff)
        items={n["identifier"]:n for n in db.execute("select * from controls where capture=?",(shot["id"],))}
        scale=shot["scale"]
        checks=[]
        for item in frame["layers"]:
            identifier="agentTimeline."+item["path"]
            src=items[identifier]
            if not src["in_bounds"] or src["w"]<=0 or src["h"]<=0:
                continue
            box=[src[k] for k in ("x","y","w","h")]
            region=measure(d,box,scale)
            if not region:
                continue
            delta=[b-a for a,b in zip(box,item["box"],strict=True)]
            label=src["label"] if src["role"]=="CATextLayer" else None
            state="unknown" if label is None else ("exact" if item["label"]==label else "delta")
            a=dict(seq=src["seq"],role=src["role"],identifier=identifier,name=src["label"] or identifier,
                   box=box,explicitEnabled=False,explicitSelected=False,readout=label,
                   readoutSource="CATextLayer" if label else None)
            b=dict(box=item["box"],readout=item.get("label"))
            checks.append(dict(mac=a,windows=b,match="CALayer",delta=delta,
                               status="exact" if max(map(abs,delta))<1e-5 else "delta",
                               selection="unknown",enabled="unknown",value=state,rgb=region))
        pane=[0,0,shot["width"]/scale,shot["height"]/scale]
        yield dict(id=shot["id"],state=key,run=run,theme=shot["theme"],language=shot["language"],
                   png=shot["png"],macSHA=shot["sha256"],windowsSHA=sha,macPane=pane,winPane=pane,
                   folder="ink-verified",file=key,windows=dst.relative_to(DEST).as_posix(),
                   diff=diff.relative_to(DEST).as_posix(),transparent=True,controls=checks,extra=[],
                   winReduced=True,rgb=measure(d,pane,scale),position=frame["position"])
