"""Native v0.4.5 TitleScene, TitleDesign and TitlePage interchange.

The drawing functions and Playback.js are concatenated verbatim from the
pinned upstream resources. Authored text and layer data remain JSON.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import unicodedata
import uuid
from functools import lru_cache
from pathlib import Path

from .theme import tr

_CATALOG = json.loads((Path(__file__).parent/"title_assets"/"scenes.json").read_bytes())
FOLDERS, SCENES = _CATALOG["folders"], _CATALOG["scenes"]
FONT = dict(modern="黑体", serif="宋体", rounded="圆体", mono="等宽")
KIND = dict(text="文字", image="图片", box="矩形", ellipse="椭圆", line="线条", star="星星", arrow="箭头", heart="爱心")
ENTRANCE = dict(still="无", fade="淡入", pop="弹出", rise="上浮", slide="滑入", wipe="展开",
                type="逐字", scan="扫光", spin="旋入")
INVALID = "无法读取标题模板，请检查文件是否完整。"
MISSING = "模板的图片或音效不可用，请重新选择。"
LARGE = "模板过大，请减少图片或缩短音效。"
EMPTY = "请至少添加一个可见的标题元素。"
CHANGED = "项目或模板已更改，请重新打开后再试。"
UNSUPPORTED = "请选择标题、贴图、独立动效和音效。主轨标题需覆盖整组片段。"
AUDIO = ("m4a", "mp3", "wav", "aif", "aiff", "caf", "aac", "flac")
MAX_ASSET = 16 << 20
MAX_SIZE = 64 << 20


def ensure(ok, message=INVALID):
    if not ok:
        raise ValueError(tr(message))


def identifier():
    return str(uuid.uuid4()).upper()


def scene_root(resources):
    return Path(resources)/"Support"/"TitleScenes"


def layer(kind):
    ensure(kind in KIND)
    data = dict(id=identifier(), kind=kind, text="", x=.5, y=.5, width=.74, height=.17,
                color="#FFFFFF", font="modern", weight=800, angle=0., opacity=1., radius=.18,
                entrance="rise", delay=0., enter=.42, exit=.25)
    if kind == "text":
        data["text"] = tr("输入标题")
    elif kind == "image":
        data.update(width=.35, height=.35, entrance="pop")
    elif kind == "box":
        data.update(width=.52, height=.19, color="#145ED0", entrance="wipe")
    elif kind == "line":
        data.update(y=.62, width=.44, height=.014, color="#58B9FF", entrance="wipe")
    else:
        data.update(width=.2, height=.2, color="#FFCA52", entrance="pop")
    return data


def style_keys(scene):
    keys = {"layerAspect", "layerX", "layerY"}
    if not scene:
        return keys | {"background"}
    keys.update(("font", "textColor"))
    if scene in ("clowned", "puzzled", "insolent", "rolling", "moment", "flipTime"):
        keys.add("background")
    if scene in ("profile", "followMe", "chapter", "ending", "rewind", "puzzled", "clowned"):
        keys.update(("picture", "pictureX", "pictureY", "fitPicture", "pictureZoom"))
    if scene in ("holdThree", "tapThree", "profile", "followMe"):
        keys.add("accent")
    if scene in ("holdThree", "tapThree"):
        keys.add("badges")
    if scene == "profile":
        keys.add("fromRight")
    if scene == "clowned":
        keys.update(("noseX", "noseY", "noseScale"))
    if scene in ("bars", "interference", "rewind", "insolent"):
        keys.add("strength")
    return keys


def track(key):
    return dict(path=key, volume=1., fadeIn=0., fadeOut=0.)


def template(scene=None):
    spec = SCENES.get(scene)
    ensure(scene is None or spec)
    design = dict(style=dict(badges={}, noseX=.5, noseY=.59, noseScale=1., strength=1., fromRight=False),
                  layers=[] if scene else [layer("text")])
    clip = dict(id=identifier(), timing=dict(startTime=0., duration=spec["duration"] if spec else 3.),
                titleSceneID=scene or "studio", position=dict(x=.5, y=.5), sourcePath="", width=1.,
                opacity=1., layerIndex=0, playbackRate=1., timeOffset=0., properties={}, elementEdits={})
    if scene:
        design["scene"] = scene
        clip["soundtrack"] = track("effect:" + scene)
        if scene == "blackout":
            clip["soundtrack"]["isMuted"] = True
    return dict(name=tr(spec["name"] if spec else "我的标题"),
                motions=[dict(clip=clip, design=design, primary=bool(spec and not spec["overlay"]))],
                stickers=[], sounds=[], files={})


def normalized(field, value):
    line = str(value).replace("\r\n", "\n")
    line = re.sub(r"[\r\n\v\f\x85\u2028\u2029]", "\n" if field.get("multiline") else " ", line)
    if field.get("digitsOnly"):
        line = "".join(str(unicodedata.digit(c)) for c in line if c.isdigit()) or field["sample"]
    return line[:field["limit"]]


def label_for(item):
    key, values = item.get("title_scene_id"), item.get("properties") or {}
    spec = SCENES.get(key)
    if values.get("dogscTitleName"):
        return values["dogscTitleName"]
    if not spec:
        return item.get("html_name") or tr("标题")
    words = [str(values.get(f["name"], f["sample"])) for f in spec["fields"]]
    if not any(words[i] != f["sample"] for i,f in enumerate(spec["fields"])):
        return tr(spec["name"])
    text = "".join(words) if key == "flipTime" else " · ".join(words) if key == "countdown" else words[0]
    return text.strip() or tr(spec["name"])


def fields(design):
    result = dict((f["name"], f["sample"]) for f in SCENES.get(design.get("scene"), {}).get("fields", []))
    for row in design["layers"]:
        if row["kind"] == "text":
            result["title-" + row["id"].upper()] = row["text"]
    return result


def pack(values):
    return {k:{"boolean" if type(v) is bool else "number" if type(v) in (int, float) else "string":{"_0":v}}
            for k,v in values.items()}


def unpack(values):
    ensure(isinstance(values,dict))
    result={}
    types={"boolean":(bool,),"number":(int,float),"string":(str,),"color":(str,)}
    for key,value in values.items():
        ensure(isinstance(value,dict) and len(value)==1)
        kind,wrapped=next(iter(value.items()))
        ensure(isinstance(wrapped,dict) and type(wrapped.get("_0")) in types.get(kind,()))
        result[key]=wrapped["_0"]
    return result


def image_keys(design):
    style = design["style"]
    keys = {x["asset"] for x in design["layers"] if x.get("asset")}
    if style.get("picture"):
        keys.add(style["picture"])
    return keys | set(style["badges"].values())


def content_key(data, ext):
    return hashlib.sha256(data).hexdigest()+"."+ext


def add_data(draft, data, ext):
    ensure(0 < len(data) <= MAX_ASSET, LARGE)
    key = content_key(data, ext)
    if key not in draft["files"]:
        ensure(sum(map(len,draft["files"].values()))+len(data)<=45<<20,LARGE)
    draft["files"][key] = data
    return key


def bounded(path, limit=MAX_ASSET):
    path = Path(path)
    ensure(not str(path).startswith(("\\\\","//")) and not path.is_symlink() and path.is_file(), MISSING)
    size=path.stat().st_size
    ensure(0<size<=limit,LARGE)
    with path.open("rb") as f:
        blob=f.read(size+1)
    ensure(len(blob)==size,CHANGED)
    return blob


def picture(draft, path):
    if str(path) in draft["files"] and str(path).endswith(".png"):
        return str(path)
    from PIL import Image, ImageOps
    ensure(Path(path).is_absolute(), MISSING)
    with Image.open(io.BytesIO(bounded(path,MAX_SIZE))) as frame:
        ensure(getattr(frame, "n_frames", 1)==1 and frame.width*frame.height<=64000000, MISSING)
        frame.thumbnail((2560,2560), Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(frame).convert("RGBA")
        image.info.clear()
        buf = io.BytesIO()
        image.save(buf, format="PNG")
    return add_data(draft, buf.getvalue(), "png")


def sound_duration(data):
    import av
    try:
        with av.open(io.BytesIO(data),options={"protocol_whitelist":"pipe,file-disabled"}) as f:
            audio=f.streams.audio
            ensure(audio and 8000<=audio[0].rate<=384000 and 1<=audio[0].channels<=8
                   and next(f.decode(audio=0),None) is not None,MISSING)
            if audio[0].duration is not None:
                return float(audio[0].duration*audio[0].time_base)
            if f.duration is not None:
                return float(f.duration/av.time_base)
            return float("inf")
    except (av.error.FFmpegError,ValueError,TypeError) as exc:
        raise ValueError(tr(MISSING)) from exc


def custom_sound(draft, path):
    file = Path(path)
    ext = file.suffix[1:].lower()
    ensure(file.is_absolute() and ext in AUDIO, MISSING)
    data=bounded(file)
    sound_duration(data)
    return track(add_data(draft, data, ext))


def read_design(source, scene, draft=None):
    tag = re.search(r'<script[^>]+id=["\x27]dogsc-design["\x27][^>]*>(.*?)</script>', source, re.S)
    if not tag:
        ensure(scene in SCENES)
        return template(scene)["motions"][0]["design"]
    design = json.loads(tag[1])
    ensure((design.get("scene") or "studio") == scene)
    if draft is not None:
        for key in image_keys(design):
            ref = re.search(r'<img hidden id="'+re.escape(key)+r'" src="data:image/png;base64,([^"]+)">', source)
            ensure(ref and add_data(draft,base64.b64decode(ref[1],validate=True),"png")==key, MISSING)
    return design


def needs_photo(design, overlay):
    return not design["style"].get("picture") and (design.get("scene") in ("chapter","ending")
             or (design.get("scene")=="rewind" and not overlay))


@lru_cache(maxsize=24)
def _js(root, name):
    return (root / "Drawing" / (name+".js")).read_text("utf8")


def page(resources, design, seconds, overlay, files, still=None):
    """Mirror TitlePage.swift without modifying upstream Canvas or Playback."""
    root = scene_root(resources)
    scene = design.get("scene")
    ensure(scene is None or scene in SCENES)
    spec, style = SCENES.get(scene, {}), design["style"]
    duration = spec.get("duration",seconds)
    anchor = 1 if scene in ("profile","holdThree","tapThree","thumbUp","twoCoins","keepIt","followMe") else (
             0 if scene=="disclaim" else .5)
    live = bool(spec["overlay"]) if spec else not style.get("background")
    if scene in ("rewind","blackout"):
        live = bool(overlay and not (scene=="rewind" and style.get("picture")))
    images = ""
    if needs_photo(design,overlay) and still:
        images += '<img hidden id="frozen" src="data:image/jpeg;base64,'+base64.b64encode(still).decode()+'">'
    for key in sorted(image_keys(design)):
        data = files.get(key)
        ensure(data and content_key(data,"png")==key, MISSING)
        images += '<img hidden id="'+key+'" src="data:image/png;base64,'+base64.b64encode(data).decode()+'">'
    def quoted(value):
        return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":")).replace("<","\\u003c")
    preset = dict(id=scene or "studio",duration=duration,poster=spec.get("poster",seconds*.62),
                  anchor=anchor,overlay=live,fields=len(spec.get("fields",())))
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="dogsc-duration" content="{duration}">
<style>html,body,canvas{{display:block;margin:0;width:100%;height:100%;overflow:hidden;background:transparent}}</style>
<script type="application/json" id="dogsc-params">{quoted(fields(design))}</script>
<script type="application/json" id="dogsc-design">{quoted(design)}</script></head>
<body>{images}<canvas id="stage"></canvas><script>
(() => {{
"use strict";
const scene = {quoted(preset)};
{_js(root,"Canvas")}
{_js(root,"Studio")}
{_js(root,spec["drawing"]) if spec else ""}
const draw = {scene or "drawBlank"};
{_js(root,"Playback")}
}})();
</script></body></html>"""
