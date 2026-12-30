"""Join real macOS AX captures and Windows widget snapshots by identity.

Matches are independent of the geometry being measured. Non-unique keys with
unequal cardinality are reported, never assigned to the nearest widget.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, re, sqlite3, shutil
from collections import Counter, defaultdict
from pathlib import Path
import numpy as np
from PIL import Image
from mac_controls import AUDIT,BASE,DEST,VERSION,js,read
PAIRS=AUDIT/"editor-pairs"
SETTINGS={"overview":"overview","canvas":"background","mockup":"mockup","cursor":"cursor","effects":"screenEffects"}
EFFECTS=dict(zip("depth manual all crt crt-end macro compare original shots range range-film seek deleted".split(),
                 "fx-depth fx-manual fx-all fx-crt fx-end fx-macro fx-compare fx-original fx-shots fx-range fx-film fx-seek fx-delete".split(),strict=True))
ROLES={"AXButton","AXCheckBox","AXRadioButton","AXUnknown","AXSlider","AXPopUpButton","AXTextField","AXLink","AXDisclosureTriangle","AXScrollArea"}
WIDGETS={"QPushButton","QToolButton","Switch","_Choice","Tile","TextureTile","InspectorTile","QScrollArea","Preview","ParameterSlider","ValueBox"}
WIDGETS.update(("ShelfChoice","Scrub","TiltMap","ZoomEnvelope"))
WIDGETS.update(("Swatch","AuditionButton"))
WIDGETS.update(("Anchor","NameField","_Text","CommittingTextField","_Layer","_Slider"))
FIELDS={"3D 倾斜 X 角度","3D 倾斜 Y 角度","平面旋转角度","缩放焦点 X 坐标","缩放焦点 Y 坐标"}
FIELDS.update({"位置 X 坐标","位置 Y 坐标","入场时长","出场时长"})
KEYS="expanded first manage next previous hidden muted context split removed undo folded".split()
MOVEMENT={
 "pose":(52671800274,52671806182,
     "home 3d rest insert left right above front expand lower upper follow follow-end dynamic top tracking timing push bottom reset hold fx settled",
     "motion mov-3d mov-rest mov-insert mov-left mov-right mov-above mov-front mov-roll mov-lower mov-upper mov-follow mov-follow-end mov-dynamic mov-top mov-tracking mov-timing mov-slow mov-down mov-reset mov-hold mov-effects mov-settled"),
 "zoom":(52596222344,52665575945,
     "home push manual lower top transition transition-end transition-top fx fx-crt fx-end fx-restored back",
     "motion mov-push mov-manual mov-lower mov-zoom-top mov-timing mov-end mov-top mov-effects mov-crt mov-bottom mov-restore mov-back"),
 "tilt":(52596229193,52660750992,
     "home 3d insert lower top transition transition-end transition-top fx fx-macro fx-end back",
     "motion mov-3d mov-insert mov-lower mov-top mov-timing mov-time-end mov-time-top mov-effects mov-macro mov-bottom mov-back"),
 "pace":(52658898506,52660757200,
     "home push tracking timing pull hold hold-bottom expand more top slow blur slow-bottom home-again switch as-pull",
     "motion mov-push mov-tracking mov-timing mov-pull mov-hold mov-end mov-expand mov-more mov-top mov-slow mov-blur mov-bottom mov-back mov-switch mov-as-pull")
}
PANELS={
 "sizes":(52662300491,52662306030,
     "inline-opening opening overview-1560 overview-1366 overview-1180 overview-960",
     "opening open-detail overview-1560 overview-1366 overview-1180 overview-960"),
 "programme":(52561868860,52565187982,
     "keyboard keyboard-lower keyboard-return sound sound-lower sound-return opening opening-lower opening-return layout",
     "keyboard keyboard-lower keyboard-return sound sound-lower sound-return opening opening-lower opening-return layout"),
 "audioOptions":(52580129291,52581087639,
     "sound low motion-on click-on typing-on expanded match upper muted",
     "sound low motion-on click-on typing-on expanded match upper muted"),
 "openCards":(52581054138,52581079554,
     "inline detail start triptych-settled headline-settled spotlight-settled back",
     "opening open-detail open-on open-triptych open-headline open-spotlight open-back"),
 "pointer":(52568083327,52675978509,
     "cursor rounded options puppy idle smooth extra feedback timing timing-lower off reopen on",
     "cursor rounded options puppy idle smooth extra feedback timing timing-lower off reopen on"),
 "properties":(52676586813,52676592369,
     "home over-background over-layout over-mockup over-cursor over-motion over-effects over-keyboard over-sound over-opening layout layout-still folded fx fx-settled back",
     "home over-background over-layout over-mockup over-cursor over-motion over-screenEffects over-keyboard over-sound over-opening layout layout-still folded fx fx-settled back")
}
def union(a,b):
    x,y=min(a[0],b[0]),min(a[1],b[1])
    return [x,y,max(a[0]+a[2],b[0]+b[2])-x,max(a[1]+a[3],b[1]+b[3])-y]
def visible(r,b):
    x,y,w,h=r
    return w>0 and h>0 and x<b[0]+b[2] and y<b[1]+b[3] and x+w>b[0] and y+h>b[1]
def rect(n):
    return [n[k] for k in ("x","y","w","h")]
def selected(n):
    if n["role"]=="AXCheckBox":
        values=[n.get("value")]+(json.loads(n.get("extra") or "{}").get("labels",[]))[1:]
        for s in values:
            if s in ("开启","打开","On","1"):return True
            if s in ("关闭","Off","0"):return False
        return None
    if n["selected"] is not None:return bool(n["selected"])
    return None
def classify(s):
    return re.sub(r"\s+","",s or "").replace("−","-")
def reading(n):
    """Use the value macOS exposed. A legacy AX outline concatenates the
    fields, so take only an unambiguous numeric label from a readout."""
    detail=json.loads(n.get("extra") or "{}")
    raw=n.get("value")
    if raw is not None and str(raw)!="":return str(raw),"AXValueDescription" if "AXValueDescription" in detail else "AXValue"
    if n["role"]=="AXTextField":
        labels=detail.get("labels") or ()
        if len(labels)==2:return str(labels[1]),"text-field-label"
    if n["role"] in ("AXButton","AXStaticText","AXUnknown"):
        labels=detail.get("labels") or ()
        for value in labels[1:]:
            if re.fullmatch(r"[+\-−]?\d+(?:\.\d+)?(?:\s*(?:°|%|×|s|ms|px))?",str(value)):
                return str(value),"numeric-label"
    return None,None
def native(rows,area):
    rows=[n for n in rows if not json.loads(n.get("extra") or "{}").get("combinedWindow")]
    # SwiftUI keeps its previous page for the back animation. Each AXScrollArea
    # is a sibling. Only the front one should be compared after transitions.
    left,top,width,height=area
    scrolls=[n for n in rows if n["role"]=="AXScrollArea" and n["x"] is not None and n["x"]>left-width*.6 and n["w"]>=width*.55]
    if not scrolls:raise ValueError("Reference has no inspector scroll area")
    front=scrolls[0]
    pane=[front["x"],top,front["w"],front["y"]+front["h"]-top]
    nodes={n["seq"]:n for n in rows}
    def nearest(n):
        while n is not None:
            if n["role"] in ("AXScrollArea","AXScrollBar"):return n
            n=nodes.get(n["parent"])
    out=[]
    for n in rows:
        stepper=n["role"]=="AXGroup" and n["label"] in ("开始位置","片段长度") and n["parent"] in nodes and nodes[n["parent"]]["label"]=="片段时间"
        interactive=n["role"] in ROLES or stepper or (n["role"]=="AXStaticText" and n["label"] in FIELDS)
        if not interactive or None in rect(n) or not visible(rect(n),pane):continue
        parent=nearest(n)
        if parent is not None:
            if parent!=front or not visible(rect(n),rect(front)):continue
        elif n["y"]>=front["y"] or n["x"]<pane[0]-12:continue
        label=n.get("label") or n.get("value") or ""
        if n["role"]=="AXScrollArea":label="AXScrollArea"
        if not label and not n["identifier"]:continue
        value,where=reading(n)
        detail=json.loads(n.get("extra") or "{}")
        out.append(dict(seq=n["seq"],role=n["role"],identifier=n["identifier"] or "",name=label,box=rect(n),
                        enabled=n["enabled"],selected=selected(n),help=n["help"],readout=value,readoutSource=where,
                        source=n["source"],explicitEnabled="AXEnabled" in detail,explicitSelected="AXSelected" in detail,
                        domain=[detail.get("AXMinValue"),detail.get("AXMaxValue")]))
    return out,pane

def attached_popup(rows,items):
    if any(n.get("popover") for n in items):
        items=[n for n in items if n.get("popover")]
    children=[(n,json.loads(n.get("extra") or "{}")) for n in rows]
    attached=[(n,d) for n,d in children if d.get("combinedWindow")]
    panes={tuple(d["combinedWindow"]) for n,d in attached if n["role"]=="AXWindow"}
    if len(panes)!=1:raise ValueError(f"expected a single attached window, got {panes}")
    pane=list(panes.pop())
    mac=[]
    for n,d in attached:
        if n["role"] not in ROLES or not n["label"]:continue
        value,source=reading(n)
        mac.append(dict(seq=n["seq"],role=n["role"],identifier=n["identifier"] or "",name=n["label"],box=rect(n),
                        enabled=n["enabled"],selected=selected(n),help=n["help"],readout=value,readoutSource=source,
                        source=n["source"],explicitEnabled="AXEnabled" in d,explicitSelected="AXSelected" in d,
                        domain=[d.get("AXMinValue"),d.get("AXMaxValue")]))
    win=[dict(seq=i,role=n["cls"],identifier=n.get("identifier") or "",name=n["name"],box=n["rect"],
              enabled=n.get("enabled"),selected=n.get("checked"),group=None,
              readout=n.get("readout"),text=n.get("text"),tip=n.get("tip"))
         for i,n in enumerate(items) if n["cls"] in ("SoundChoice","AuditionButton","_Gradient","QPushButton",
                                                   "QToolButton","QLineEdit") and n.get("name")]
    if not mac or not win:raise ValueError("missing controls in attached popover")
    return mac,pane,win

def windows(items,area):
    out=[]
    scroll=next(n["rect"] for n in items if n["cls"]=="QScrollArea" and n["rect"][0]==area[0])
    group=""
    for index,n in enumerate(items):
        box=n["rect"]
        if not visible(box,area) or box[0]<area[0]-12:continue
        c=n["cls"]
        if n.get("editorActive"):continue
        ident=n.get("identifier") or n.get("id") or ""
        name=n.get("name") or n.get("text") or n.get("tip") or ""
        if c=="Segments":group=name
        if ident in ("motion-step","numericStep") and c=="QWidget":c="EditorNumericStepControl"
        elif c=="Choice" and "checked" in n:c="OpeningChoice"
        elif c=="QLineEdit" and n.get("name"):c="AXTextField"
        elif c not in WIDGETS:continue
        if c=="QScrollArea":name="AXScrollArea"
        if c=="Switch" and index>0 and items[index-1]["cls"]=="SwitchLabel":
            box=union(items[index-1]["rect"],box)
        if not name and not ident:continue
        if n.get("parentScroll") and not visible(box,n["parentScroll"]):continue
        # The +/- pair in EditorNumericStepControl is accessibilityHidden on
        # macOS. Its enclosing adjustable AXGroup is the matching control.
        if n.get("stepPart"):continue
        # EditorInteractionSoundControls uses a plain label button as the
        # toggle's second mouse hit target. SwiftUI hides only that label
        # from AX. Its click behavior is verified separately from AX frames.
        if c=="QPushButton" and not ident and any(v["cls"]=="Switch" and v.get("name")==name and
                (v.get("id") or "").startswith("editor.audio.") and v["rect"][1] in range(box[1],box[1]+box[3])
                for v in items):continue
        if c=="_Choice" and group:groupName=group
        else:groupName=None
        out.append(dict(seq=index,role=c,identifier=ident,name=name,box=box,
                        selected=n.get("checked"),enabled=n.get("enabled"),group=groupName,
                        text=n.get("text"),tip=n.get("tip"),glyph=n.get("glyph"),
                        readout=n.get("readout"),domain=n.get("domain"),decimals=n.get("decimals"),suffix=n.get("suffix")))
    return out
def match(mac,win):
    used=set()
    paired={}
    def take(how,lkey,rkey):
        left,right=defaultdict(list),defaultdict(list)
        for v in mac:
            if v["seq"] not in paired:left[lkey(v)].append(v)
        for v in win:
            if v["seq"] not in used:right[rkey(v)].append(v)
        for k,items in left.items():
            if not k or len(items)!=len(right[k]):continue
            # Repeated segments of one control are laid out in semantic order.
            if len(items)>1 and not all(a["role"] in ("_Choice","OpeningChoice","ParameterSlider","_Slider","ValueBox")
                                         for a in right[k]):continue
            for v,w in zip(items,right[k]):
                used.add(w["seq"])
                paired[v["seq"]]=(w,how+("-order" if len(items)>1 else ""))
    def name(v):return classify(v["name"])
    def ident(v):return v["identifier"]
    take("id",ident,ident)
    take("text",lambda v:name(v) if v["role"]=="AXTextField" else None,
                lambda w:name(w) if w["role"] in ("AXTextField","NameField","_Text","CommittingTextField") else None)
    take("slider",lambda v:name(v) if v["role"] in ("AXUnknown","AXSlider") else None,
                  lambda w:name(w) if w["role"] in ("ParameterSlider","_Slider") else None)
    take("layer",lambda v:classify(re.split("、|, ",v["name"],1)[0]) if v["role"]=="AXButton" else None,
                 lambda w:name(w) if w["role"]=="_Layer" else None)
    take("graph",lambda v:name(v) if v["role"]=="AXUnknown" else None,
                 lambda v:name(v) if v["role"]=="ZoomEnvelope" else None)
    take("label",name,name)
    take("group",name,lambda w:classify(w["group"]))
    take("section",lambda n:classify(re.split("、|, ",n["name"],1)[0]),lambda n:name(n) if n["identifier"].startswith("inspector.section.") else None)
    out=[]
    for v in mac:
        w,how=paired.get(v["seq"],(None,None))
        delta=[b-a for a,b in zip(v["box"],w["box"])] if w else None
        status="missing" if w is None else "delta" if any(delta) else "exact"
        if w is None and any(name(v)==name(o) for o in win):status="ambiguous"
        selection="unknown"
        if w and w["selected"] is not None and v["selected"] is not None:
            selection="exact" if w["selected"]==v["selected"] else "delta"
        available="unknown"
        if w and w["enabled"] is not None and v["enabled"] is not None:
            available="exact" if w["enabled"]==v["enabled"] else "delta"
        value="unknown"
        if w and v.get("readout") is not None and w.get("readout") is not None:
            a,b=v["readout"],w["readout"]
            value="exact" if a==b else "format" if classify(a)==classify(b) else "delta"
        out.append(dict(mac=v,windows=w,match=how,delta=delta,status=status,selection=selection,enabled=available,value=value))
    return out,[v for v in win if v["seq"] not in used]

def stats(img1,img2,pane):
    a,b,w,h=map(int,pane)
    region=(a,b,a+w,b+h)
    d=np.abs(np.asarray(img1.crop(region),np.int16)-np.asarray(img2.crop(region),np.int16))
    return dict(area=w*h,mae=round(float(d.mean()),5),different=int(np.any(d,axis=2).sum()),
                over12=int((d.max(axis=2)>12).sum()))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def compare(db,run,state,folder,name):
    cap=PAIRS/folder/(name+".png")
    win=read(cap.with_suffix(".json"))
    with Image.open(cap) as im:w,h=im.size
    rows=list(db.execute("select * from shots where run=? and state=? and status='ok' and nodes>0 and width=? and height=?",
                         (str(run),state,w,h)))
    if len(rows)!=1:raise ValueError((run,state,len(rows)))
    s=rows[0]
    png=BASE/s["png"]
    assert s["theme"]==win["theme"] and s["scale"]==1
    assert s["sha256"]==digest(png) and win["sha256"]==digest(cap)
    popup="popover" in win["panes"]
    area=win["panes"]["popover" if popup else "inspector"]
    with Image.open(png) as a,Image.open(cap) as b:
        assert a.size==b.size==(s["width"],s["height"]),(state,a.size,b.size)
        rgb=a.convert("RGB"),b.convert("RGB")
    original=[dict(n) for n in db.execute("select * from controls where capture=? order by seq",(s["id"],))]
    if popup:
        mac,pane,obs=attached_popup(original,win["items"])
    else:
        mac,pane=native(original,area)
        obs=windows(win["items"],area)
    tests,extra=match(mac,obs)
    for c in tests:
        c["rgb"]=stats(*rgb,c["mac"]["box"])
    out=DEST/"Windows"
    out.mkdir(exist_ok=True)
    dst=out/(win["sha256"]+".png")
    if not dst.exists() or digest(dst)!=win["sha256"]:shutil.copyfile(cap,dst)
    assert digest(dst)==win["sha256"]
    result=dict(id=s["id"],state=state,run=run,theme=s["theme"],language=s["language"],png=s["png"],macSHA=s["sha256"],windowsSHA=win["sha256"],
                macPane=pane,winPane=area,folder=folder,file=name,windows=dst.relative_to(DEST).as_posix(),controls=tests,extra=extra,
                winReduced=win.get("reduced",False),rgb=stats(*rgb,pane))
    return result


def panel_capture(db,run,state,folder):
    """Pair an actual, separately captured Windows sheet/menu with its AX parent.

    Keep the Windows PNG at its original dimensions. The viewer positions it
    using the measured window origin. Uncaptured areas are not compared.
    """
    png=PAIRS/folder/(state+".png")
    win=read(png.with_suffix(".json"))
    rows=list(db.execute("SELECT * FROM shots WHERE run=? AND state=? AND status='ok' AND "
                         "scene='editor-attributes' AND method='AX' AND nodes>0",(str(run),state)))
    if len(rows)!=1:raise ValueError((run,state,"AX",len(rows)))
    s=rows[0]
    assert s["scale"]==1 and s["theme"]==folder.rsplit("-",1)[1]
    reference=BASE/s["png"]
    assert digest(reference)==s["sha256"]
    tree=[dict(n) for n in db.execute("SELECT * FROM controls WHERE capture=? ORDER BY seq",(s["id"],))]
    menus=[n for n in tree if n["role"] in ("AXMenu","AXSheet") and n["w"] and n["h"]]
    root=menus[1 if state=="groups" else 0]
    pane=rect(root)
    area=win["bounds"]
    x,y,w,h=area
    assert x>=0 and y>=0 and x+w<=s["width"] and y+h<=s["height"]
    menu=root["role"]=="AXMenu"
    parents={root["seq"]}
    mac=[]
    breakers=0
    for n in tree:
        if n["parent"] not in parents:continue
        if n["role"]=="AXGroup":
            parents.add(n["seq"])
            continue
        if n["role"] not in ("AXMenuItem","AXButton","AXCheckBox","AXStaticText"):continue
        name=n["label"]
        if menu and not name and n["h"]==11:
            breakers+=1
            name="分隔线 "+str(breakers)
        # AppKit exports zero-width submenus and blank service items over
        # existing rows. They have no visible counterpart or action.
        if not name or not n["w"] or not n["h"]:continue
        detail=json.loads(n["extra"] or "{}")
        mac.append(dict(seq=n["seq"],name=name,identifier=n["identifier"] or "",role=n["role"],
                        box=rect(n),enabled=n["enabled"],selected=selected(n),source=n["source"],
                        explicitEnabled="AXEnabled" in detail,explicitSelected="AXSelected" in detail,
                        readout=None,readoutSource=None,help=n["help"]))
    obs=[]
    breakers=0
    for i,item in enumerate(win["items"]):
        u,v,a,b=item["rect"]
        label=item["text"]
        if item.get("separator"):
            breakers+=1
            label="分隔线 "+str(breakers)
        selection=item.get("checked") if item["role"]=="AXCheckBox" else item.get("selected")
        if item.get("separator"):selection=None
        obs.append(dict(seq=i,name=label,identifier="",group="",role=item["role"],box=[x+u,y+v,a,b],
                        enabled=item.get("enabled"),selected=selection,shortcut=item.get("shortcut")))
    tests,extra=match(mac,obs)
    with Image.open(reference) as first,Image.open(png) as second:
        assert second.size==(w,h)
        orig=np.asarray(first.convert("RGB"),np.int16)
        shot=np.asarray(second.convert("RGBA"),np.int16)
        diff=np.abs(orig[y:y+h,x:x+w]-shot[:,:,:3])
    def measure(box):
        l,t,a,b=box
        l,t=int(l+.5)-x,int(t+.5)-y
        r,d=min(w,l+int(a+.5)),min(h,t+int(b+.5))
        l,t=max(0,l),max(0,t)
        if r<=l or d<=t:raise ValueError((box,area))
        pixels=diff[t:d,l:r][shot[t:d,l:r,3]==255]
        if not pixels.size:raise ValueError("Empty comparable region")
        return dict(area=len(pixels),mae=round(float(pixels.mean()),5),
                    different=int((pixels.max(axis=1)>0).sum()),over12=int((pixels.max(axis=1)>12).sum()))
    for test in tests:
        box=test["mac"]["box"]
        test["rgb"]=measure(box)
        if test["status"]=="delta" and test["windows"]["box"]==[int(q+.5) for q in box]:
            test["status"]="rounded"
    sha=digest(png)
    dst=DEST/"Windows"/(sha+".png")
    dst.parent.mkdir(parents=True,exist_ok=True)
    if not dst.exists() or digest(dst)!=sha:shutil.copyfile(png,dst)
    assert digest(dst)==sha
    return dict(id=s["id"],state=state,run=run,theme=s["theme"],language=s["language"],png=s["png"],
                macSHA=s["sha256"],windowsSHA=sha,macPane=pane,winPane=area,folder=folder,file=state,
                windows=dst.relative_to(DEST).as_posix(),controls=tests,extra=extra,winReduced=False,
                isolated=True,rgb=measure(pane))


def attribute_panels(db):
    for theme,run in (("light",52689383118),("dark",52689390026)):
        folder="attributes-verified-"+theme
        if not (PAIRS/folder).is_dir():continue
        for state in "primary none cursor subtitle subtitle-toggle title source target groups incompatible".split():
            yield panel_capture(db,run,state,folder)


def report(scenes):
    records=[c for s in scenes for c in s["controls"]]
    totals={k:dict(Counter(c[k] for c in records)) for k in ("status","selection","enabled","value")}
    totals.update(uniqueMac=len({s["macSHA"] for s in scenes}),uniqueWindows=len({s["windowsSHA"] for s in scenes}),
                  explicitEnabled=sum(v["mac"]["explicitEnabled"] for v in records),
                  explicitSelected=sum(v["mac"]["explicitSelected"] for v in records))
    totals.update(controls=len(records),scenes=len(scenes),extra=sum(len(s["extra"]) for s in scenes))
    print(totals)
    data=dict(revision=VERSION,totals=totals,scenes=scenes)
    (DEST/"差异.json").write_text(js(data),encoding="utf8")
    (DEST/"差异.js").write_text("window.CHECK="+js(data)+";",encoding="utf8")
    with (DEST/"差异.csv").open("w",encoding="utf-8-sig",newline="") as f:
        wr=csv.writer(f)
        wr.writerow(["云测","界面","外观","Mac 序号","控件名","标识","类型","匹配","Mac X","Y","宽","高","Win X","Y","宽","高",
                     "ΔX","ΔY","Δ宽","Δ高","位置尺寸","选中","可用","RGB 平均绝对误差","原图","Windows 图",
                     "Mac 读数","Windows 读数","读数核验","读数来源","Windows 下限","Windows 上限","Windows 小数位","单位","启用状态原始字段","选中状态原始字段"])
        for s in scenes:
            for c in s["controls"]:
                n=c["mac"]
                win=c["windows"] or {}
                wr.writerow([s["run"],s["state"],s["theme"],n["seq"],n["name"],n["identifier"],n["role"],c["match"],*n["box"],
                             *(win.get("box") or [""]*4),*(c["delta"] or [""]*4),c["status"],c["selection"],c["enabled"],c["rgb"]["mae"],s["png"],s["windows"],
                             n["readout"],win.get("readout"),c["value"],n["readoutSource"],*(win.get("domain") or [None,None]),
                             win.get("decimals"),win.get("suffix"),int(n["explicitEnabled"]),int(n["explicitSelected"])])
    for s in scenes:
        if s["theme"]!="light":continue
        diff=[(c["mac"]["name"],c["delta"],c["selection"] if c["selection"]=="delta" else "") for c in s["controls"]
              if c["status"]!="exact" or c["selection"]=="delta" or c["enabled"]=="delta"]
        print(s["state"],len(s["controls"]),s["rgb"]["mae"],diff,[d["name"] for d in s["extra"]])
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--light",default="calibrated6")
    p.add_argument("--dark",default="calibrated6d")
    p.add_argument("--movement",type=int,default=9)
    p.add_argument("--pose",type=int,default=9)
    p.add_argument("--keyboard",type=int,default=3)
    p.add_argument("--panels",type=int,default=5)
    p.add_argument("--properties",type=int,default=8)
    p.add_argument("--popups",type=int,default=2)
    inspector=AUDIT/"review8-inspector-cases.json"
    if not inspector.is_file():inspector=AUDIT/"verified-inspector-cases.json"
    p.add_argument("--inspector-cases",type=Path,default=inspector if inspector.is_file() else AUDIT/"inspector-cases.json")
    p.add_argument("--skip-attributes",action="store_true")
    args=p.parse_args()
    refs=[]
    for folder,basic,effects in [(args.light,52662300491,52596209461),(args.dark,52662306030,52658909191)]:
        for run,mapping in ((basic,SETTINGS),(effects,EFFECTS)):
            for state,page in mapping.items():refs.append((run,state,folder,page))
    for kind,(light,dark,states,pages) in MOVEMENT.items():
        if not args.movement:continue
        for run,suffix in ((light,""),(dark,"d")):
            folder=f"mov{kind}{args.pose if kind=='pose' else args.movement}{suffix}"
            refs.extend((run,state,folder,page) for state,page in zip(states.split(),pages.split(),strict=True))
    if args.keyboard:
        for run,suffix in ((52672181132,""),(52673760391,"d")):
            refs.extend((run,state,f"tmkeys-check{args.keyboard}{suffix}",state) for state in KEYS)
    if args.panels:
        for kind,(light,dark,states,pages) in PANELS.items():
            versions=[(light,""),(dark,"d")]
            if kind=="properties":versions.append((52676599175,"en"))
            for run,suffix in versions:
                folder=f"{kind}test{args.properties if kind=='properties' else args.panels}{suffix}"
                refs.extend((run,state,folder,page) for state,page in zip(states.split(),pages.split(),strict=True))
    if args.popups:
        for run,suffix in ((52580129291,""),(52581087639,"d")):
            refs.extend((run,state,f"soundPopup{args.popups}{suffix}",state)
                        for state in ("motion-list","click-list","typing-list"))
    if args.inspector_cases.is_file():
        for case in read(args.inspector_cases):
            name=case["name"]
            if case.get("scope")=="popup" and not name.endswith("-full"):
                name+="-full"
            refs.append((int(case["run"]),case["state"],case["folder"],name))
    db=sqlite3.connect(DEST/"控件参数.sqlite3")
    db.row_factory=sqlite3.Row
    try:
        scenes=[compare(db,*spec) for spec in refs]
        if not args.skip_attributes:
            scenes.extend(attribute_panels(db))
        from layer_pairs import ink_pairs
        scenes.extend(ink_pairs(db))
        report(scenes)
    finally:db.close()
if __name__=="__main__":main()
