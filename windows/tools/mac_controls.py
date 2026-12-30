"""Batch measurements for the pristine macOS reference. No active app required."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
import re
import sqlite3
from functools import lru_cache
import math
import unicodedata

ROOT=Path(__file__).resolve().parents[1]
AUDIT=ROOT/".build"/"audit"
BASE=ROOT/"原版核对"/"macOS-0.4.3-28"
DEST=ROOT/"原版核对"/"控件参数"
VERSION="f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
HEAD=["id","run","scene","state","step","theme","language","width","height","sha256","png","grid","status","origin","name","scale","method","nodes","source"]
ITEM=["capture","seq","parent","depth","source","role","identifier","label","help","value","selected","enabled","x","y","w","h","in_bounds","actions","font","layer","extra"]
SCHEMA="""
CREATE TABLE shots(id INTEGER PRIMARY KEY,run TEXT,scene TEXT,state TEXT,step INTEGER,theme TEXT,language TEXT,
    width INTEGER,height INTEGER,sha256 TEXT,png TEXT,grid TEXT,status TEXT,origin TEXT,name TEXT,scale REAL,
    method TEXT,nodes INTEGER,source TEXT);
CREATE TABLE controls(capture INTEGER REFERENCES shots(id),seq INTEGER,parent INTEGER,depth INTEGER,source TEXT,
    role TEXT,identifier TEXT,label TEXT,help TEXT,value TEXT,selected INTEGER,enabled INTEGER,
    x REAL,y REAL,w REAL,h REAL,in_bounds INTEGER,actions TEXT,font TEXT,layer TEXT,extra TEXT,
    PRIMARY KEY(capture,seq)) WITHOUT ROWID;
CREATE TABLE design_tokens(capture INTEGER,name TEXT,value TEXT,PRIMARY KEY(capture,name)) WITHOUT ROWID;
CREATE TABLE metadata(name TEXT PRIMARY KEY,value TEXT);
"""
def js(v):
    return json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(",",":"))
def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))
def first(segment):
    return next((v for v in segment if v not in (None,"")),"")
def as_bool(v):
    if v is None:return None
    return int(v is True or v==1 or v=="true")
def scalar(x):
    if isinstance(x,str):return x
    if x is None:return ""
    if isinstance(x,(int,float,bool)):return str(x)
    return js(x)
def valid(box):
    return isinstance(box,(list,tuple)) and len(box)==4 and all(isinstance(n,(float,int)) and math.isfinite(n) for n in box)
def viewbox(row):
    info=row["window"]
    box=info.get("box")
    if not valid(box) and "bounds" in info:
        box=[info["bounds"].get(k) for k in ("X","Y","Width","Height")]
    return box if valid(box) else [0.,0.,row["width"],row["height"]]
def source_for(row):
    path=Path(row["png"])
    return BASE/row["run"]/"原始记录"/path.relative_to(row["run"]+"/原图")
shape=re.compile(r"^( *)([^ |]+)(.*?) \[(-?\d+), (-?\d+), (-?\d+), (-?\d+)\]$")
ident=re.compile(r"^(?:[A-Za-z][\w_-]*\.)+[A-Za-z0-9_.-]+$")
def legacy(path):
    parents={-1:-1}
    for idx,line in enumerate(path.read_text(encoding="utf-8-sig").splitlines()):
        m=shape.fullmatch(line)
        if not m:continue
        depth=len(m[1])//2
        fields=m[3]
        meta=re.sub(r"( \[(?:disabled|selected)\])+$","",fields)
        words=[p.strip() for p in meta.split(" | ") if p.strip()]
        key=words.pop(0) if words and ident.fullmatch(words[0]) else ""
        yield dict(idx=idx,parent=parents.get(depth-1,-1),depth=depth,frame=[int(n) for n in m.groups()[3:]],
                   role=m[2],identifier=key,labels=words,selected=True if "[selected]" in fields else None,
                   enabled=False if "[disabled]" in fields else None)
        parents[depth]=idx

def tree_for(row,path,companions=()):
    """Assign accessibility subtrees to their actual host, including transient sheets."""
    marker=path.with_name(row["label"]+".controls.json")
    if marker.is_file():
        meta=read(marker)
        nodes=meta["controls"]
        source="AX"
    else:
        marker=path.with_name(row["label"]+".txt")
        if not marker.is_file():return [],None,"",{}
        nodes=list(legacy(marker))
        meta={}
        source="AX-text"
    x,y,w,h=viewbox(row)
    parts=[]
    for n in nodes:
        if n["depth"]==0:parts.append([])
        if parts:parts[-1].append(n)
    matches=[]
    for part in parts:
        root=part[0]
        if not valid(root.get("frame")):continue
        left,top,sw,sh=root["frame"]
        if max(abs(sw-row["width"]),abs(sh-row["height"]))>2:continue
        distance=abs(left-x)+abs(top-y)
        # Some early screen records changed screens in the capture interval.
        # Keep those only when the pixel dimensions and window are unambiguous.
        matches.append((distance,part))
    matches.sort(key=lambda it:it[0])
    if not matches:return [],marker,"no-window",meta
    if len(matches)>1 and matches[0][0]==matches[1][0]:return [],marker,"ambiguous-window",meta
    if matches[0][0]>4 and len(matches)>1:return [],marker,"ambiguous-window",meta
    part=matches[0][1]
    ax,ay=part[0]["frame"][:2]
    # Never attach a second panel's controls to a small transient popover.
    if matches[0][0]>4 and (w!=row["width"] or h!=row["height"]):
        return [],marker,"unstable-window",meta
    # A window snapshot can include its attached sheet/popover. Only collect
    # that subtree with its parent if both window captures have identical
    # bytes and an independently reported window frame matches the AX root.
    # Never move another popup based on its title or reuse an adjacent state.
    overlays=[]
    for companion in companions:
        if companion is row:continue
        box=viewbox(companion)
        if box[2:]==[w,h] or not (ax<=box[0] and ay<=box[1] and
                box[0]+box[2]<=ax+w and box[1]+box[3]<=ay+h):continue
        candidates=[part2 for part2 in parts if part2 is not part and
                    valid(part2[0].get("frame")) and part2[0]["frame"]==box]
        if len(candidates)!=1 or candidates[0][0].get("combinedWindow"):continue
        for child in candidates[0]:
            child["combinedWindow"]=[box[0]-ax,box[1]-ay,box[2],box[3]]
        overlays.extend(candidates[0])
    if overlays:part=[*part,*overlays]
    for node in part:
        r=node["frame"]
        node["box"]=[r[0]-ax,r[1]-ay,r[2],r[3]]
        node["source"]=source
    return part,marker,source+("+popover" if overlays else ""),meta

def extracted_text(text):
    # Core Text's print pass sometimes exports a compatibility radical even
    # where the stock string uses its unified form. Always retain rawText.
    mapping=str.maketrans("⻆⻥⻓⻜⻛","角鱼长飞风")
    return unicodedata.normalize("NFKC",text).translate(mapping).replace("㬵片","胶片")

def ink_controls(row,p):
    p=p.with_name(p.stem.rsplit("-",1)[0]+".json")
    meta=read(p)
    nodes=[]
    parents={}
    animated={n["path"]:n.get("animations",{}) for n in meta["animated"]}
    for i,layer in enumerate(meta["layers"]):
        key=layer["path"]
        parent,px,py,hidden=parents.get(key.rpartition(".")[0],(-1,0,0,False))
        x,y,w,h=layer["frame"]
        x+=px
        y+=py
        hidden=hidden or layer["hidden"] or layer["opacity"]==0 or ".mask" in key
        parents[key]=(i,x,y,hidden)
        label=layer.get("label",{})
        data=dict(layer)
        data.update(animations=animated.get(key,{}))
        role="CATextLayer" if label else "CAShapeLayer" if "shape" in layer else "CALayer"
        if key=="0.0.1":role="CAGradientLayer"
        node=dict(idx=i,parent=parent,depth=key.count("."),source="CALayer",role=role,
                  identifier="agentTimeline."+key,box=[x,y,w,h],hidden=hidden,layer=data,
                  label=label.get("text") or (meta["method"] if key=="0" else ""))
        if label:
            node["font"]={k:label[k] for k in ("ascender","descender","leading","pointSize","weight","xHeight","capHeight") if k in label}
        if key=="0":
            node.update({k:meta[k] for k in ("kind","spans","tip","rects","dragFrom","reviewStops","completedCuts") if k in meta})
        nodes.append(node)
    return nodes,p,"CALayer",{"scale":meta["scale"]}

def controls(row,companions=()):
    p=source_for(row)
    if row["scene"]=="AgentTimelineViews":return ink_controls(row,p)
    if "config" not in row["window"]:return tree_for(row,p,companions)
    p=p.with_suffix(".json")
    if not p.is_file():return [],None,"unmeasured",{}
    meta=read(p)
    if isinstance(meta,list):
        return [n|dict(source="AX-host",idx=i) for i,n in enumerate(meta)],p,"AX-host",{}
    groups=[]
    for i,win in enumerate(meta.get("windows",[])):
        if len(meta["windows"])>1 and Path(win.get("file","")).name!=p.with_suffix(".png").name:continue
        groups.append(("NSView",win.get("controls",[])))
    if "accessibility" in meta:groups.append(("AX-host",meta["accessibility"]))
    if "views" in meta:groups.append(("NSView",meta["views"]))
    # A secondary print pass has its own coordinate and paint source. It
    # must never replace the frames reported by the unmodified app's AX tree.
    printing=meta.get("printObservations",{}).get("swift",{})
    def run(span):
        label=span.get("label","")
        return dict(span,role="Text.Run",label=extracted_text(label),rawText=label)
    if printing:
        groups.append(("SwiftUI.ImageRenderer",[run(t) for t in printing.get("text",())]))
        groups.append(("SwiftUI.ImageRenderer",[dict(t,role="Shape") for t in printing.get("shapes",())]))
    inventory=meta.get("textInventory",{})
    lines=[]
    # SwiftUI keeps the root NavigationStack page laid out behind the inspector.
    # A pushed title starts at x=44, replacing the root heading at x=16.
    # Only apply this to the inspector probe with both title anchors.
    rows=inventory.get("lines",())
    def title_at(line,x):
        return (abs(line["box"][0]-x)<.5 and 0<=line["box"][1]<46 and
                bool(line.get("spans")) and abs(line["spans"][0]["font"]["points"]-15)<.1)
    front=0
    if rows and title_at(rows[0],16) and {"ControlViews","SingleViews"}.intersection(p.parts):
        front=next((v["index"] for v in rows if title_at(v,44)),0)
    for line in inventory.get("lines",()):
        metrics={k:v for k,v in line.items() if k not in ("spans","box")}
        observed=inventory.get("observedSamePNG")
        spans=line.get("spans",[])
        hidden=line["index"]<front
        full=extracted_text("".join(s["label"] for s in spans))
        if not spans:lines.append(dict(line,role="Text.Line",samePNG=observed,hidden=hidden))
        for span in spans:
            lines.append(dict(run(span),line=metrics,lineBox=line["box"],lineText=full,
                              samePNG=observed,hidden=hidden))
    if lines:groups.append(("SwiftUI.Text.Layout",lines))
    out=[]
    for source,part in groups:
        base=len(out)
        for i,m in enumerate(part):
            n=m.copy()
            n.update(idx=base+i,source=source)
            if n.get("parent",-1)>=0:n["parent"]+=base
            out.append(n)
    return out,p,"+".join(dict.fromkeys(a for a,b in groups if b)) or "unmeasured",meta

def record(sid,shot,n,scale):
    source=n["source"]
    role=first(n.get(k) for k in ("role","Role","class"))
    key=first(n.get(k) for k in ("identifier","Identifier","id"))
    words=n.get("labels",[])
    name=first([n.get(k) for k in ("AXTitle","AXDescription","Label","Title","label")]+words[:1])
    tip=first(n.get(k) for k in ("AXHelp","Help","help"))
    val=first(n.get(k) for k in ("AXValueDescription","AXValue","Value","value"))
    sel=n.get("selected",n.get("Selected",n.get("state")))
    en=n.get("enabled",n.get("Enabled"))
    if source=="AX":
        # The walker's fallback false (selected) and true (enabled) are
        # conveniences for text rendering, not observations of that state.
        sel=n.get("AXSelected")
        en=n.get("AXEnabled")
    r=n.get("box")
    if valid(r):
        x,y,w,h=r
        intersects=w>0 and h>0 and x*scale<shot["width"] and y*scale<shot["height"] and x+w>0 and y+h>0
        shown=int(intersects and not n.get("hidden",n.get("AXHidden",False)))
    else:x=y=w=h=None; shown=None
    rm={"idx","parent","depth","source","role","Role","class","identifier","Identifier","id","box","frame",
        "enabled","selected","Enabled","Selected","actions","font","layer","label","Help","help"}
    more={k:v for k,v in n.items() if k not in rm and v is not None}
    style=n.get("font") or n.get("typeStyle",{}).get("font")
    return (sid,n["idx"],n.get("parent"),n.get("depth"),source,role,key,name,tip,scalar(val),as_bool(sel),as_bool(en),
            x,y,w,h,shown,js(n["actions"]) if n.get("actions") else None,js(style) if style else None,
            js(n["layer"]) if n.get("layer") else None,js(more) if more else None)

def catalog():
    file=AUDIT/"run-catalog.json"
    return {str(row["databaseId"]):row["displayTitle"] for row in read(file)} if file.is_file() else {}

def traits(shot,meta,runlist):
    config=shot["window"].get("config",{})
    locale=config.get("locale",meta.get("locale",""))
    app=config.get("appearance",meta.get("theme",""))
    title=runlist.get(shot["run"],"").split(" / ")
    if not app and len(title)>1:app=title[1]
    if not locale:
        if (shot["scene"].endswith("-english") or shot["label"].startswith("en-")):locale="en"
        elif len(title)>2:locale=title[2]
        elif len(title)>1:locale="zh-Hans"
    if shot["label"].startswith(("en-","zh-")):
        lang=shot["label"].split("-")
        if len(lang)>1 and lang[1] in ("dark","light"):
            locale="zh-Hans" if lang[0]=="zh" else "en"
            app=lang[1]
    theme=("dark" if "dark" in app.lower() else "light" if "aqua" in app.lower() or app=="light" else "")
    return theme,locale

def summarize(db):
    def count(sql):
        return db.execute("select count(*) from "+sql).fetchone()[0]
    text=dict(shots=count("shots"),windows=count("shots where nodes>0"),
        states=count("(select distinct sha256 from shots where status='ok' and nodes>0)"),
        controls=count("controls"),inBounds=count("controls where in_bounds=1"),
        identifiers=count("controls where identifier!=''"),
        distinctIDs=count("(select distinct identifier from controls where identifier!='')"),
        actions=count("controls where actions not null"),fonts=count("controls where font not null"),
        layers=count("controls where layer not null"),tokens=count("design_tokens"),
        status=dict(db.execute("select method,count(*) from shots group by method")),
        source=dict(db.execute("select source,count(*) from controls group by source")),
        themes=dict(db.execute("select theme,count(*) from shots group by theme")))
    return text

def collect():
    DEST.mkdir(exist_ok=True,parents=True)
    dbfile=DEST/"控件参数.sqlite3"
    temp=dbfile.with_suffix(".part")
    titles=catalog()
    data=read(BASE/"全部截图.json")
    copies=defaultdict(list)
    def frame_id(row):
        return tuple(row[k] for k in ("run","scene","step","label","sha256"))
    for row in data:
        if row["status"]=="ok" and "config" not in row["window"]:
            copies[frame_id(row)].append(row)
    db=sqlite3.connect(temp)
    try:
        db.executescript("DROP TABLE IF EXISTS controls;DROP TABLE IF EXISTS shots;DROP TABLE IF EXISTS design_tokens;DROP TABLE IF EXISTS metadata;"+SCHEMA)
        with db:
            for sid,row in enumerate(data,1):
                scene=row["scene"]
                if row["status"]!="ok":
                    raw,path,method,meta=[],None,"skipped",{}
                else:
                    raw,path,method,meta=controls(row,copies.get(frame_id(row),()))
                scale=meta.get("scale",1.)
                size=meta.get("contentSize")
                if size and size[0]>0 and size[1]>0:
                    scale=row["width"]/size[0]
                theme,locale=traits(row,meta,titles)
                args=(sid,row["run"],scene,row["label"],row["step"],theme,locale,row["width"],row["height"],row["sha256"],
                      row["png"],row["grid"],row["status"],js(viewbox(row)),row["window"].get("name",""),scale,
                      method or "pixels",len(raw),path.relative_to(BASE).as_posix() if path else "")
                db.execute("insert into shots values("+",".join("?"*len(HEAD))+")",args)
                db.executemany("insert into controls values("+",".join("?"*len(ITEM))+")",
                               [record(sid,row,n,scale) for n in raw])
                if meta.get("palette"):
                    db.executemany("insert into design_tokens values(?,?,?)",[(sid,k,js(v)) for k,v in meta["palette"].items()])
            db.execute("insert into metadata values('version',?)",(VERSION,))
            db.execute("create index by_scene on shots(scene,state,theme,language)")
            db.execute("create index by_key on controls(identifier,capture)")
            db.execute("create index by_label on controls(label,capture)")
        assert db.execute("pragma integrity_check").fetchone()[0]=="ok"
        assert not db.execute("pragma foreign_key_check").fetchall()
        result=summarize(db)
        print(js(result),flush=True)
        with (DEST/"截图索引.csv").open("w",encoding="utf-8-sig",newline="") as out:
            writer=csv.writer(out)
            writer.writerow(HEAD)
            writer.writerows(db.execute("select * from shots order by id"))
        with (DEST/"文字排版.csv").open("w",encoding="utf-8-sig",newline="") as out:
            writer=csv.writer(out)
            writer.writerow(("采集批次","界面","状态","主题","语言","原图","序号","行序号","整行文字",
                             "文字片段","字体","字号(pt)","左","上","宽","高","基线 X","基线 Y",
                             "上伸","下伸","行间距","颜色 RGBA","隐藏","窗内","截断","副本像素一致",
                             "行框像素一致","区域像素数","变化像素数","最大通道差"))
            data=db.execute("""select s.run,s.scene,s.state,s.theme,s.language,s.png,c.seq,c.label,c.font,
                                       c.extra,c.in_bounds from controls c join shots s on c.capture=s.id
                              where c.source='SwiftUI.Text.Layout' and c.font is not null
                              order by s.id,c.seq""")
            def excel(label):
                return "'"+label if label.lstrip().startswith(("=","+","-","@")) else label
            for *head,word,style,detail,visible in data:
                font,datum=json.loads(style),json.loads(detail)
                meta=datum["line"]
                area=meta.get("region",{})
                writer.writerow((*head,meta["index"],excel(datum["lineText"]),excel(word),font["name"],font["points"],
                                 *datum["lineBox"],*datum["baseline"],meta["ascent"],meta["descent"],meta["leading"],
                                 js(datum.get("textRGBA")),int(datum["hidden"]),visible,int(meta["truncated"]),
                                 int(datum.get("samePNG") is True),
                                 int(area["same"]) if "same" in area else "",
                                 area.get("pixels"),area.get("changed"),area.get("maxDelta")))
        (DEST/"统计.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    finally:db.close()
    temp.replace(dbfile)
    return dbfile

if __name__=="__main__":
    collect()
