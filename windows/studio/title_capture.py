"""Convert a timeline selection back to a portable TitleTemplate."""
from __future__ import annotations

from copy import deepcopy
import base64
import io
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import title_design as art, title_templates as tmpl
from .theme import tr


def can_capture(items):
    visual=False
    main=False
    for item in items:
        kind=item.get("type")
        if kind=="audio":
            if item.get("video_origin"):
                return False
            continue
        if kind is None:
            if main or not item.get("html_path"):
                return False
            main=True
        elif kind not in ("text","image","motion"):
            return False
        visual=True
    return visual


def _excerpt(fx):
    # A template must not include speech or other content outside the trim.
    import av
    import numpy as np
    from engine.audio import _slice, RATE
    start=round(fx.get("in",0.)*RATE)
    length=round(fx["duration"]*fx.get("speed",1.)*RATE)
    art.ensure(0<length<=600*RATE,art.LARGE)
    output=io.BytesIO()
    with av.open(output,"w",format="mp4") as file:
        stream=file.add_stream("aac",rate=RATE)
        stream.layout="stereo"
        stream.bit_rate=160000
        for chunk in _slice(fx["path"],start,start+length,None):
            frame=av.AudioFrame.from_ndarray(np.ascontiguousarray(chunk),format="fltp",layout="stereo")
            frame.sample_rate=RATE
            for packet in stream.encode(frame):
                file.mux(packet)
        for packet in stream.encode(None):
            file.mux(packet)
    return output.getvalue()


def _capture_motion(t,fx,resources,folder):
    from formats.common import uuid_for
    from formats.effects import _motion_properties
    from formats.motion import element_edits
    primary=not fx.get("type")
    style=fx.get("style") or {}
    src=art.bounded(fx["html_path"],art.MAX_SIZE)
    values=deepcopy(fx.get("properties") or {})
    c=dict(id=uuid_for(fx["id"]),timing=dict(startTime=fx["start"],duration=fx["duration"]),
           position={k:fx.get(k,.5) for k in ("x","y")},sourcePath="",width=fx.get("w",1.),
           opacity=fx.get("opacity",1.),layerIndex=fx.get("layer",0),playbackRate=fx.get("speed",1.),
           timeOffset=fx.get("in",0.),elementEdits={})
    part=dict(clip=c,primary=primary)
    if primary:
        part["framing"]=dict(scale=style.get("scale",1.),x=style.get("x",.5),y=style.get("y",.5))
    if fx.get("cameraSlot"):
        c["cameraSlot"]=deepcopy(fx["cameraSlot"])
    if key:=fx.get("title_scene_id"):
        c["titleSceneID"]=key
        design=art.read_design(src.decode("utf-8"),key,t)
        for a in design["layers"]:
            if a["kind"]=="text":
                a["text"]=values.pop("title-"+a["id"].upper(),a["text"])
        part["design"]=design
        values.pop("dogscTitleName",None)
        c["properties"]=art.pack(values)
        if not t["name"]:
            t["name"]=art.label_for(fx)
    else:
        c["sourcePath"]=art.add_data(t,src,"html")
        c["properties"]=_motion_properties(values)
        c["elementEdits"]=element_edits(fx.get("elementEdits"),resources=resources)
        for edit in c["elementEdits"].values():
            if edit.get("image"):
                edit["image"]=art.picture(t,folder/edit["image"])
    sound=fx.get("soundtrack")
    if sound and sound.get("path") and not sound.get("detached_group"):
        path=Path(sound["path"])
        blob=art.bounded(path)
        cue=None
        for k in dict.fromkeys([key,*art.SCENES]):
            if k not in art.SCENES:
                continue
            file=art.scene_root(resources.doc["resources"])/"Sounds"/(k+".m4a")
            if file.is_file() and file.stat().st_size==len(blob) and file.read_bytes()==blob:
                cue="effect:"+k
                break
        if cue is None:
            cue=art.add_data(t,blob,path.suffix[1:].lower())
        volume=sound.get("volume",1.)
        c["soundtrack"]=dict(path=cue,volume=style.get("system_volume",volume) if primary else volume,
                             fadeIn=sound.get("fade_in",0.),fadeOut=sound.get("fade_out",0.),
                             isMuted=bool(style.get("system_muted") if primary else sound.get("muted")))
    t["motions"].append(part)


def capture(project,items,resources,cache):
    from formats.effects import write_effects
    from formats.resources import Resources
    art.ensure(can_capture(items),art.UNSUPPORTED)
    t=dict(name="",motions=[],stickers=[],sounds=[],files={})
    zero=min(e["start"] for e in items)
    doc=dict(resources=resources,width=project["width"],height=project["height"],effects=[])
    Path(cache).mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=cache,prefix="title-") as tmp:
        folder=Path(tmp).resolve()
        r=Resources(doc,folder)
        for e in sorted(items,key=lambda e:e.get("type") is not None):
            if e.get("type") in (None,"motion"):
                _capture_motion(t,e,r,folder)
            else:
                fx=deepcopy(e)
                fx.pop("main_origin",None)
                fx.pop("path",None)
                fx.pop("card_original",None)
                fx.update(enabled=True,hidden=False)
                if fx["type"]=="audio":
                    fx["path"]=art.add_data(t,_excerpt(e),"m4a")
                    fx["in"]=0.
                elif fx["type"]=="image" and not (fx.get("design") or {}).get("motion"):
                    fx["path"]=art.picture(t,Path(e["path"]).resolve())
                doc["effects"].append(fx)
        tl=write_effects(doc,r)
        t.update(stickers=tl["stickerClips"],sounds=tl["audioClips"])
        for item in t["stickers"]:
            if item["relativePath"] not in t["files"]:
                item["relativePath"]=art.picture(t,folder/item["relativePath"])
            if not t["name"]:
                t["name"]=(item.get("titleCard") or {}).get("text","")
    t["name"]=" ".join(t["name"].splitlines()).strip()[:64] or tr("组合标题")
    art.ensure(len(tmpl.items(t))==len(items),art.UNSUPPORTED)
    for c in tmpl.items(t):
        c["timing"]["startTime"]-=zero
    tmpl.validate(t)
    return t


def frozen_image(item):
    if item.get("title_scene_id") in ("chapter","ending","rewind"):
        source=art.bounded(item["html_path"],art.MAX_SIZE)
        found=re.search(br'<img hidden id="frozen" src="data:image/jpeg;base64,([^"]+)">',source)
        if found:
            return base64.b64decode(found[1],validate=True)
