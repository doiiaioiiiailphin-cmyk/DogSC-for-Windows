"""TitleTemplate v1 documents. Keep all assets local and content-addressed."""
from __future__ import annotations

import base64
from collections import Counter
from copy import deepcopy
import hashlib
import io
import json
from math import isfinite
from pathlib import Path
import re
import uuid

from .title_design import (
    AUDIO, CHANGED, EMPTY, ENTRANCE, FONT, INVALID, KIND, LARGE, MAX_ASSET, MAX_SIZE,
    MISSING, SCENES, UNSUPPORTED, bounded, content_key, ensure, identifier, image_keys, sound_duration, unpack,
)


def items(t):
    return [m["clip"] for m in t["motions"]] + t["stickers"] + t["sounds"]


def duration(t):
    return max((c["timing"]["startTime"]+c["timing"]["duration"] for c in items(t)),default=0.)


def primary(t):
    return next((m for m in t["motions"] if m["primary"]),None)


def single(t):
    return (len(t["motions"])==1 and t["motions"][0].get("design") is not None
            and not t["stickers"] and not t["sounds"])


def poster(t):
    if t["motions"]:
        m = primary(t) or t["motions"][0]
        c = m["clip"]
        speed, offset, timing = c["playbackRate"], c["timeOffset"], c["timing"]
        key = (m.get("design") or {}).get("scene")
        position = (SCENES[key]["poster"]-offset)/speed if key else timing["duration"]*.62
        return timing["startTime"] + max(0,min(position,timing["duration"]*.85))
    return t["stickers"][0]["timing"]["startTime"] + t["stickers"][0]["timing"]["duration"]*.58


def resize(part, seconds):
    c = part["clip"]
    c["timing"]["duration"] = seconds
    end = c["timeOffset"] + c["playbackRate"]*seconds
    key = part["design"].get("scene")
    values = c["properties"]
    if not key:
        values["dogscTitleDuration"] = {"number":{"_0":end}}
    if not key or end > SCENES[key]["duration"]+1e-6:
        values["dogscTitleSpan"] = {"number":{"_0":end}}
    else:
        values.pop("dogscTitleSpan",None)


def change_role(t, main):
    if main is None or main==bool(primary(t)):
        return
    ensure(single(t),UNSUPPORTED)
    m=t["motions"][0]
    c=m["clip"]
    ensure(not main or c["playbackRate"]>=1,UNSUPPORTED)
    m["primary"]=main
    if main:
        scale=max(.25,min(c["width"],4.))
        def align(value):
            return max(0.,min((value-scale/2)/(1-scale),1.)) if abs(scale-1)>1e-6 else .5
        m["framing"]=dict(scale=scale,x=align(c["position"]["x"]),y=align(c["position"]["y"]))
    else:
        framing=m.pop("framing",{})
        scale=max(.25,min(framing.get("scale",1.),4.))
        c.update(width=scale,position={k:scale/2+(1-scale)*framing.get(k,.5) for k in ("x","y")})


def references(t):
    keys={c["relativePath"] for c in t["stickers"]} | {c["sourcePath"] for c in t["sounds"]}
    for m in t["motions"]:
        c = m["clip"]
        if m.get("design"):
            keys.update(image_keys(m["design"]))
        else:
            keys.add(c["sourcePath"])
            keys.update(e["image"] for e in c["elementEdits"].values() if e.get("image"))
        if c.get("soundtrack"):
            path=c["soundtrack"]["path"]
            if not (path.startswith("effect:") and path[7:] in SCENES):
                keys.add(path)
    return keys


def _number(n,a,b):
    ensure(type(n) in (int,float) and isfinite(n) and a<=n<=b)


def _design(d):
    ensure(d.get("scene") is None or d["scene"] in SCENES)
    s=d["style"]
    ensure(isinstance(s["badges"],dict) and set(s["badges"])<=set("012"))
    ensure(len(d["layers"])<=32 and len({a["id"] for a in d["layers"]})==len(d["layers"]))
    for key in ("noseX","noseY","noseScale","strength"):
        _number(s[key],0.,2. if key in ("strength","noseScale") else 1.)
    for key in ("pictureX","pictureY","layerX","layerY"):
        _number(s.get(key,.5),0.,1.)
    _number(s.get("pictureZoom",1.),1.,3.)
    if s.get("layerAspect"):
        _number(s["layerAspect"],.05,20.)
    for key in ("textColor","background","accent"):
        ensure(key not in s or re.fullmatch("#[0-9a-fA-F]{6}",s[key]))
    ensure(s.get("font","modern") in FONT and type(s["fromRight"]) is bool)
    for a in d["layers"]:
        uuid.UUID(a["id"])
        ensure(a["kind"] in KIND and a["font"] in FONT and a["entrance"] in ENTRANCE)
        ensure(isinstance(a["text"],str) and len(a["text"])<=160 and len(a["text"].encode())<=2048)
        ensure(re.fullmatch("#[0-9a-fA-F]{6}",a["color"]) and (a["kind"]=="image")==bool(a.get("asset")))
        for key in ("x","y","opacity"):
            _number(a[key],0.,1.)
        for key in ("width","height"):
            _number(a[key],.002,1.)
        for key in ("enter","exit"):
            _number(a[key],0.,10.)
        _number(a["angle"],-180.,180.)
        _number(a["radius"],0.,.5)
        _number(a["weight"],100,900)
        _number(a["delay"],0.,600.)


def validate(t):
    name=t["name"]
    ensure(isinstance(name,str) and 1<=len(name.strip())<=64 and len(name.encode())<=1024 and
           not re.search(r"[\r\n\v\f\x85\u2028\u2029]",name),"请输入 1 到 64 个字符作为模板名称。")
    ensure(t["motions"] or t["stickers"], EMPTY)
    all_items=items(t)
    ensure(len(all_items)<=96 and len(t["motions"])<=24 and len(t["files"])<=128)
    ensure(min(c["timing"]["startTime"] for c in all_items)==0 and duration(t)<=600.000001)
    ensure(len({uuid.UUID(c["id"]) for c in all_items})==len(all_items))
    for c in all_items:
        _number(c["timing"]["startTime"],0,600)
        _number(c["timing"]["duration"],1e-7,600.000001)
        _number(c.get("playbackRate",1),.01,100)
        _number(c.get("sourceStart",c.get("timeOffset",0)),0.,86400.)
        _number(c.get("lane",c.get("layerIndex",0)),-10000,10000)
    ensure(sum(m["primary"] for m in t["motions"])<=1)
    if main:=primary(t):
        c=main["clip"]
        ensure(c["timing"]["startTime"]==0 and abs(c["timing"]["duration"]-duration(t))<1e-6
               and c["playbackRate"]>=1 and c["timeOffset"]+duration(t)*c["playbackRate"]<=3600,UNSUPPORTED)
    ensure(set(t["files"])==references(t),MISSING)
    ensure(sum(map(len,t["files"].values()))<=45<<20,LARGE)
    uses=Counter()
    for m in t["motions"]:
        uses.update(image_keys(m["design"]) if m.get("design") else
                    {e["image"] for e in m["clip"]["elementEdits"].values() if e.get("image")})
    image_area=embedded=0
    sound_lengths={}
    for key,blob in t["files"].items():
        ensure(0<len(blob)<=MAX_ASSET,LARGE)
        ext=key.split(".")[-1]
        ensure(key==content_key(blob,ext) and ext in (*AUDIO,"png","html"))
        if ext=="png":
            from PIL import Image
            with Image.open(io.BytesIO(blob)) as pic:
                ensure(pic.format=="PNG" and pic.n_frames==1 and max(pic.size)<=8192 and
                       pic.width*pic.height<=12000000,MISSING)
                factor=max(1,uses[key])
                image_area+=pic.width*pic.height*factor
                embedded+=len(blob)*factor
                ensure(image_area<=64000000 and embedded<=MAX_SIZE,LARGE)
                pic.verify()
        elif ext=="html":
            from motion.document import MotionDocument
            MotionDocument.parse(blob.decode("utf8"))
        else:
            sound_lengths[key]=sound_duration(blob)
    for m in t["motions"]:
        c=m["clip"]
        ensure(not c.get("mainTrackStyle") and type(m["primary"]) is bool)
        if c.get("cameraSlot"):
            from formats.motion import slot
            ensure(slot(c["cameraSlot"]))
        _number(c["width"],.001,10)
        _number(c["opacity"],0,1)
        for xy in ("x","y"):
            _number(c["position"][xy],-10,10)
        if m.get("framing"):
            _number(m["framing"]["scale"],.05,8.)
            for xy in ("x","y"):
                _number(m["framing"][xy],0,1)
        ensure(len(c["properties"])<=256 and len(c["elementEdits"])<=1024)
        for k,v in unpack(c["properties"]).items():
            ensure(isinstance(k,str) and len(k.encode())<=256 and type(v) in (bool,int,float,str))
            if type(v) in (int,float):
                _number(v,-1e9,1e9)
            if isinstance(v,str):
                ensure(len(v.encode())<=32768)
        if d:=m.get("design"):
            _design(d)
            ensure(not c["sourcePath"] and not c["elementEdits"] and c["titleSceneID"]==(d.get("scene") or "studio"))
            ensure(all(k.endswith(".png") for k in image_keys(d)))
            ensure(d.get("scene") or any(a["opacity"] and a["delay"]<c["timeOffset"]+c["timing"]["duration"]*c["playbackRate"]
                     and (a["kind"]!="text" or a["text"].strip()) for a in d["layers"]),EMPTY)
        else:
            ensure(c["sourcePath"].endswith(".html") and not c.get("titleSceneID"))
            for k,e in c["elementEdits"].items():
                ensure(len(k.encode())<=1024 and (not e.get("image") or e["image"].endswith(".png")))
                ensure(len(e.get("text","").encode())<=32768)
                for axis in ("dx","dy"):
                    _number(e.get(axis,0.),-100000,100000)
                _number(e.get("scale",1.),.001,100)
                _number(e.get("opacity",1.),0,1)
                _number(e.get("rotation",0.),-36000,36000)
                for field in ("radius","strokeWidth"):
                    _number(e.get(field,0.),0,10000)
        if bed:=c.get("soundtrack"):
            ensure(bed["path"].startswith("effect:") or bed["path"].split(".")[-1] in AUDIO)
            _number(bed["volume"],0,1)
            _number(bed["fadeIn"],0,600)
            _number(bed["fadeOut"],0,600)
    for c in t["stickers"]:
        ensure(c["relativePath"].endswith(".png") and not c.get("mainTrackStyle") and
               not (c.get("design") and c.get("titleCard")))
        _number(c["width"],.001,10)
        _number(c.get("rotationDegrees",0.),-36000.,36000.)
        _number(c.get("opacity",1.),0.,1.)
        for xy in ("x","y"):
            _number(c["position"][xy],-10,10)
    for c in t["sounds"]:
        ensure(c["sourcePath"].split(".")[-1] in AUDIO and not c.get("videoOrigin"))
        ensure(c.get("sourceStart",0.)<sound_lengths.get(c["sourcePath"],float("inf")),MISSING)
        _number(c["volume"],0,4)
        _number(c.get("fadeIn",0.),0,600)
        _number(c.get("fadeOut",0.),0,600)


def _header(t,body):
    return dict(version=1,name=t["name"],duration=duration(t),primary=bool(primary(t)),
                count=len(items(t)),scripts=any(not m.get("design") for m in t["motions"]),
                singleDesign=single(t),titleLane=bool(t["motions"][0].get("design") if t["motions"] else
                                                  t["stickers"][0].get("titleCard")),
                digest=hashlib.sha256(body).hexdigest())


def _json(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf8")


def encode(t):
    validate(t)
    body=_json(dict(t,files={k:base64.b64encode(blob).decode("ascii") for k,blob in t["files"].items()}))
    h=_header(t,body)
    value=_json(h)+b"\n"+body
    ensure(len(value)<=MAX_SIZE,LARGE)
    return h,value


def _index(blob):
    line,sep,_=blob[:4096].partition(b"\n")
    ensure(sep)
    h=json.loads(line)
    ensure(h["version"]==1,"此模板需要更新版本的 DogSC。")
    ensure(isinstance(h["name"],str) and 1<=len(h["name"])<=64 and len(h["name"].encode())<=1024
           and not re.search(r"[\r\n\v\f\x85\u2028\u2029]",h["name"])
           and type(h["count"]) is int and 1<=h["count"]<=96
           and type(h["duration"]) in (int,float) and 0<h["duration"]<=600.000001
           and re.fullmatch("[0-9a-f]{64}",h["digest"])
           and all(type(h[k]) is bool for k in ("primary","singleDesign","titleLane","scripts")))
    return h


def decode(blob):
    try:
        ensure(len(blob)<=MAX_SIZE,LARGE)
        h=_index(blob)
        body=blob.split(b"\n",1)[1]
        ensure(h["digest"]==hashlib.sha256(body).hexdigest())
        t=json.loads(body)
        t["files"]={key:base64.b64decode(data,validate=True) for key,data in t["files"].items()}
        validate(t)
        ensure(h==_header(t,body))
        return h,t
    except (UnicodeError,json.JSONDecodeError,KeyError,TypeError,AttributeError,OverflowError,IndexError,RecursionError) as e:
        raise ValueError(INVALID) from e


class Library:
    def __init__(self, data):
        self.root=Path(data)/"Titles"
        self.refresh()

    def refresh(self):
        self.entries=[]
        self.unreadable=False
        for path in self.root.glob("*.dogsctitle"):
            try:
                ensure(not path.is_symlink() and path.is_file())
                key=str(uuid.UUID(path.stem)).upper()
                with path.open("rb") as f:
                    info=_index(f.read(4096))
                self.entries.append(dict(info,id=key,mtime=path.stat().st_mtime_ns))
            except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
                self.unreadable=True
        self.entries.sort(key=lambda e:e["mtime"],reverse=True)

    def path(self,key):
        return self.root/(str(uuid.UUID(key)).upper()+".dogsctitle")

    def get(self,key,digest):
        entry=next((e for e in self.entries if e["id"]==key.upper() and e["digest"]==digest),None)
        ensure(entry,CHANGED)
        return entry

    def load(self,entry):
        h,t=decode(bounded(self.path(entry["id"]),MAX_SIZE))
        ensure(h["digest"]==entry["digest"],CHANGED)
        return t

    def save(self,draft,original=None):
        value=deepcopy(draft)
        keep=references(value)
        value["files"]={key:v for key,v in value["files"].items() if key in keep}
        key=original["id"] if original else identifier()
        base=value["name"].strip()
        self.refresh()
        used={e["name"].casefold() for e in self.entries if e["id"]!=key}
        name=base
        n=2
        while name.casefold() in used:
            tail=" "+str(n)
            name=base[:64-len(tail)]+tail
            n+=1
        value["name"]=name
        h,blob=encode(value)
        self.root.mkdir(parents=True,exist_ok=True)
        path=self.path(key)
        if original:
            self.load(original)
        else:
            ensure(not path.exists(),CHANGED)
        write_file(path,blob)
        self.refresh()
        return self.get(key,h["digest"])

    def remove(self,entry):
        from PySide6.QtCore import QFile
        self.load(entry)
        path=self.path(entry["id"])
        ensure(QFile.supportsMoveToTrash() and not path.is_symlink(), CHANGED)
        result=QFile.moveToTrash(str(path))
        ensure(result[0] if isinstance(result,tuple) else result, CHANGED)
        self.refresh()


def write_file(path,blob):
    from PySide6.QtCore import QSaveFile,QIODevice
    file=QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(file.errorString())
    if file.write(blob)!=len(blob) or not file.commit():
        raise OSError(file.errorString())
