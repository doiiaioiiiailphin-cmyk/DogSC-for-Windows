"""Materialize the same editable title pages on the main track and overlays."""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
from math import isfinite
from pathlib import Path
import re

from . import title_design as art, title_templates as tmpl
from .theme import tr
from .title_design import ensure, SCENES, CHANGED, MISSING, UNSUPPORTED


def _still(project, time):
    from engine.geometry import source_time
    from .media import thumbnail
    import cv2
    clip = next((c for c in reversed(project["clips"]) if c["start"]<=time),None)
    if not clip or not clip.get("path"):
        return
    w,h=clip.get("source_width") or project["width"],clip.get("source_height") or project["height"]
    scale=min(1.,1920/w,1080/h)
    try:
        image=thumbnail(clip["path"],source_time(clip,time),round(w*scale),round(h*scale))
        ok, data=cv2.imencode(".jpg",image,[cv2.IMWRITE_JPEG_QUALITY,88])
        if ok:
            return data.tobytes()
    except (OSError,ValueError,RuntimeError,cv2.error):
        return None


def _materialize(t,cache):
    folder=Path(cache)/"titles"
    folder.mkdir(parents=True,exist_ok=True)
    for key,blob in t["files"].items():
        path=folder/key
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=key[:64]:
            tmpl.write_file(path,blob)
    return folder


def _source(resources,t,m,photo=None,personal=True):
    c=m["clip"]
    params=art.unpack(c["properties"])
    length=c["timeOffset"]+c["timing"]["duration"]*c["playbackRate"]
    if design:=m.get("design"):
        scene=design.get("scene")
        if personal and (tmpl.single(t) or not scene):
            params["dogscTitleName"]=t["name"]
        if not scene:
            params.setdefault("dogscTitleDuration",length)
        seconds=SCENES[scene]["duration"] if scene else params["dogscTitleDuration"]
        html=art.page(resources,design,seconds,not m["primary"],t["files"],photo)
        if length>seconds+1.e-6 or not scene:
            params["dogscTitleSpan"]=length
    else:
        html=t["files"][c["sourcePath"]].decode("utf8")
    return html,params,length


def _bundled_preview(t,resources):
    """Use baked alpha clips for overlays. Upstream MP4s include demo footage."""
    part=t["motions"][0]
    key=part["design"].get("scene")
    if not key or art.needs_photo(part["design"],not part["primary"]):
        return None
    if SCENES[key]["overlay"] or (not part["primary"] and key in ("blackout","rewind")):
        path=Path(__file__).with_name("title_assets")/f"preview-{key}.avi"
    else:
        path=art.scene_root(resources)/"Previews"/(key+".mp4")
    return path if path.is_file() else None


def _draft(project,resources,cache,doc,values,edits,length,poster,movie,cancel):
    """Install the actual editable page immediately. Only the cached pixels
    are provisional. The same revision pipeline handles edits and undo/redo.
    """
    from motion.render import preview_motion
    html=doc.standalone(resources,values=values,duration=length,edits=edits).encode("utf8")
    folder=Path(cache).resolve()/"motion"
    folder.mkdir(parents=True,exist_ok=True)
    page=folder/(hashlib.sha256(html).hexdigest()+".html")
    if not page.is_file() or page.read_bytes()!=html:
        tmpl.write_file(page,html)
    w,h=project["width"],project["height"]
    if movie is None:
        # Custom artwork and scene freezes must come from this cut, not a
        # default shelf example. Sample only its poster on the worker.
        movie=folder/f"{page.stem}-{w}x{h}-{poster:.6f}.png"
        if not movie.is_file():
            frame=preview_motion(project,resources,cache,doc,[poster],values=values,
                                 duration=length,edits=edits,cancel=cancel,max_side=960,
                                 title_canvas=True)[0]
            tmpl.write_file(movie,frame)
    item=dict(type="motion",path=str(movie),html_path=str(page),properties=doc.fields|values,
              html_duration=length,html_size=[w,h],html_fps=project["fps"],
              html_camera_slot=doc.camera_slot,_title_pending=True)
    if doc.edits or edits:
        item["elementEdits"]=doc.edits|edits
    return item


def prepare(project,resources,cache,t,start,progress=lambda _:None,cancel=lambda:False,*,personal=True,photo=None,draft=False,proxy=None):
    from motion.render import render_motion
    from motion.document import MotionDocument
    tmpl.validate(t)
    folder=_materialize(t,cache)
    parts=[]
    for i,m in enumerate(t["motions"]):
        c=m["clip"]
        timing=c["timing"]
        still=photo
        if not still and m.get("design") and art.needs_photo(m["design"],not m["primary"]):
            when=start+(0. if tmpl.primary(t) else timing["startTime"])
            still=_still(project,min(when,max(0.,project["duration"]-1/30)))
        html,values,length=_source(resources,t,m,still,personal)
        doc=MotionDocument.parse(html)
        if m.get("design"):
            # Bake extended holds, but preserve a split title's absolute phase.
            length=max(length,doc.duration,float(values.get("dogscTitleSpan",0)))
        else:
            length=max(length,doc.duration)
        edits=deepcopy(c["elementEdits"])
        for edit in edits.values():
            if edit.get("image"):
                edit["image"]="data:image/png;base64,"+base64.b64encode(t["files"][edit["image"]]).decode()
        if draft:
            poster=c["timeOffset"]+tmpl.poster(t)*c["playbackRate"]
            item=_draft(project,resources,cache,doc,values,edits,length,poster,proxy,cancel)
        else:
            item=render_motion(project,resources,cache,doc,values=values,edits=edits,duration=length,
                               title_canvas=bool(m.get("design")),
                               progress=lambda v:progress((i+v)/len(t["motions"])),cancel=cancel)
        if c.get("titleSceneID"):
            item["title_scene_id"]=c["titleSceneID"]
            item["html_name"]=art.label_for(item)
        else:
            item["html_name"]=t["name"]
        item.update(x=c["position"]["x"], y=c["position"]["y"], w=c["width"], h=c["width"],
                    opacity=c["opacity"], speed=c["playbackRate"], source_duration=length,
                    start=timing["startTime"],duration=timing["duration"],layer=c["layerIndex"])
        item["in"]=c["timeOffset"]
        if c.get("cameraSlot"):
            item["cameraSlot"]=c["cameraSlot"]
        if sound:=c.get("soundtrack"):
            key=sound["path"]
            path=art.scene_root(resources)/"Sounds"/(key[7:]+".m4a") if key.startswith("effect:") else folder/key
            ensure(path.is_file(),MISSING)
            item["soundtrack"]=dict(path=str(path.resolve()),volume=sound["volume"],
                                    fade_in=sound["fadeIn"],fade_out=sound["fadeOut"],
                                    muted=bool(sound.get("isMuted")))
        parts.append((item,m["primary"],m.get("framing",{})))
    if t["sounds"] or t["stickers"]:
        from formats.effects import read_effects
        from formats.common import Package
        tl=dict(stickerClips=t["stickers"],audioClips=t["sounds"])
        extra=read_effects(tl,Package(folder),project["width"],project["height"])
        ensure(len(extra)==len(t["stickers"])+len(t["sounds"]),MISSING)
        parts.extend((item,False,{}) for item in extra)
    return parts


def _main(doc,item,when,framing):
    from .document import new_clip,uid
    from .timeline_drop import insertion_time
    ensure("screen" not in doc.data.get("locks",()),"此轨道已锁定。")
    fields={k:v for k,v in item.items() if k not in ("id","type","path","start","duration","layer","x","y","w","h","opacity")}
    w,h=item["html_size"]
    clip=new_clip(item["path"],item["duration"],**fields)
    clip.update(inserted_id=uid(),inserted_name=item["html_name"],uses_frame_style=False,
                source_width=w,source_height=h,has_audio=False)
    clip["style"].update(padding=0.,frame="none",shadow=0.,border=0.,radius=0.)
    if framing:
        clip["style"].update(framing)
    if clip.get("soundtrack") and clip["soundtrack"].pop("muted",False):
        clip["style"]["system_muted"]=True
    doc.insert([clip],insertion_time(doc,when))
    return doc.selected()[0]


def commit(doc,parts,start,*,layer=None,personal=True,replace=None):
    """Insert every member under one undo boundary; re-fit lanes to the destination."""
    from .sticker_creation import layer_for
    from .sound_library import audio_lane
    from .clip_placement import show_tracks
    ensure(doc._gesture is None,CHANGED)
    action="修改动态标题" if replace else "添加标题模板" if personal else "添加动态标题"
    doc.begin(action)
    try:
        placed=[]
        if replace is not None:
            ensure(doc.lookup(replace["id"]) is replace and not doc.locked(replace),CHANGED)
            new=parts[0][0]
            with doc.edit(action):
                for k in ("path","html_path","html_duration","html_fps","html_size","html_name","source_duration",
                          "title_scene_id","properties","soundtrack","elementEdits","_title_pending"):
                    if k in new:
                        replace[k]=new[k]
                    else:
                        replace.pop(k,None)
                if "type" not in replace:
                    replace["inserted_name"]=new["html_name"]
                    replace["style"]["system_muted"]=replace.get("soundtrack",{}).pop("muted",False)
                doc.choose(replace)
            placed.append(replace)
        else:
            main=next(((e,f) for e,p,f in parts if p),None)
            if main:
                placed.append(_main(doc,main[0],start,main[1]))
                start=placed[0]["start"]
            overlays=sorted((e for e,p,_ in parts if not p),
                            key=lambda e:(e["type"]=="audio",e.get("layer",e.get("lane",0)),e["type"]=="motion"))
            first=overlays[0].get("layer",0) if overlays else 0
            last=None
            for e in overlays:
                at=start+e["start"]
                seconds=e["duration"]
                options={k:v for k,v in e.items() if k not in ("id","type","start","duration")}
                if e["type"]=="audio":
                    options["lane"]=audio_lane(doc,at,seconds,None,respect_locks=True)
                else:
                    preferred=layer+e.get("layer",0)-first if layer is not None else None
                    n=layer_for(doc,at,seconds) if preferred is None else preferred
                    if last is not None:
                        n=max(n,last)
                    while any(x.get("layer",0)==n and x["start"]<at+seconds-1e-6
                              and x["start"]+x["duration"]>at+1e-6 for x in doc.data["effects"]
                              if x["type"] in ("text","image","motion","video")):
                        n+=1
                    options["layer"]=last=n
                placed.append(doc.add_effect(e["type"],at,seconds,**options))
            ensure(placed,art.EMPTY)
            doc.choose(*placed)
            show_tracks(doc.data,placed)
        doc.commit()
        return placed
    except BaseException:
        doc.commit(cancel=True)
        raise


def _range(doc,t,start,personal):
    if tmpl.primary(t):
        from .timeline_drop import insertion_time
        return insertion_time(doc,max(0.,min(start,doc.duration)))
    length=tmpl.duration(t)
    ensure(not personal or length<=doc.duration+1.e-6,"主轨时长不足，无法放下整组标题。请先延长主轨。")
    return max(0.,min(start,doc.duration-length))


def insert(editor,t,start,*,layer=None,personal=True,replace=None,photo=None,synchronous=False):
    from .jobs import Job
    from .clip_placement import reveal_tracks
    doc=editor.doc
    start=replace["start"] if replace else _range(doc,t,start,personal)
    revision=doc.revision
    resources,cache=editor.resources,editor.cache_dir
    editor.monitor.pause()

    draft=not synchronous and tmpl.single(t) and bool(t["motions"][0]["clip"].get("titleSceneID"))
    proxy=_bundled_preview(t,resources) if draft and not personal and photo is None else None
    project=({k:doc.data[k] for k in ("width","height","fps")} if proxy else editor.render_doc())

    def render(progress,cancel):
        return prepare(project,resources,cache,t,start,progress,cancel,personal=personal,photo=photo,
                       draft=draft,proxy=proxy)

    def done(parts):
        ensure(not editor.is_closed and editor.doc is doc and doc.revision==revision,CHANGED)
        placed=commit(doc,parts,start,layer=layer,personal=personal,replace=replace)
        reveal_tracks(editor.timeline,placed)
        editor.monitor.seek(min(start+tmpl.poster(t),start+(doc.duration-start)*.85))
        editor.timeline.ensure_visible()
        editor.changed_selection()
        return placed

    if synchronous or proxy is not None:
        return done(render(lambda v:None,lambda:False))

    def error(exc):
        if not editor.is_closed and not isinstance(exc,InterruptedError):
            editor.notify(str(exc))

    def finish(parts):
        if not editor.is_closed:
            try:
                done(parts)
            except Exception as exc:
                error(exc)

    if not hasattr(editor,"_title_inserts"):
        editor._title_inserts=set()
    job=Job(render,finish,error)
    editor._title_inserts.add(job)
    job.delivered.connect(lambda:editor._title_inserts.discard(job))
    return job


def drop_title(editor,spec,at):
    try:
        if "title_scene_id" in spec:
            t=art.template(spec["title_scene_id"])
            personal=False
        else:
            library=tmpl.Library(editor.host.data)
            t=library.load(library.get(spec["title_template"],spec["digest"]))
            personal=True
        tmpl.change_role(t,spec.get("on_main"))
        return insert(editor,t,at,layer=spec.get("layer"),personal=personal)
    except Exception as exc:
        editor.notify(str(exc))


def describe(entry):
    return dict(id=entry["id"],digest=entry["digest"],name=entry["name"],duration=entry["duration"],
                placement="main" if entry["primary"] else "overlay",editableDesign=entry["singleDesign"],
                items=entry["count"])


def _read(t,answer):
    part=t["motions"][0]
    design,c=part["design"],part["clip"]
    keys=art.style_keys(design.get("scene"))
    fields=SCENES.get(design.get("scene"),{}).get("fields",())
    values=art.unpack(c["properties"])
    answer.update(scene=design.get("scene","studio"),styleKeys=sorted(keys),
                  fields={f["name"]:values.get(f["name"],f["sample"]) for f in fields},
                  limits=[{k:f[k] for k in ("name","limit","digitsOnly")} for f in fields],
                  style={k:v for k,v in design["style"].items() if k in keys},
                  layers=[{k:v for k,v in a.items() if k!="id"} for a in design["layers"]],sound="none")
    if bed:=c.get("soundtrack"):
        key=bed["path"]
        answer.update(sound=key[7:] if key.startswith("effect:") else "custom",
                      volume=bed["volume"],muted=bed.get("isMuted",False))
    return answer


def _create(t,p):
    ensure(tmpl.single(t),UNSUPPORTED)
    t["name"]=p["name"]
    if "placement" in p:
        tmpl.change_role(t,p["placement"]=="main")
    m=t["motions"][0]
    design,c=m["design"],m["clip"]
    scene=SCENES.get(design.get("scene"),{})
    if "duration" in p:
        limit=min(c["timing"]["duration"],max(.15,(scene.get("duration",.25)-c["timeOffset"])/c["playbackRate"]))
        tmpl._number(p["duration"],limit,600)
        tmpl.resize(m,p["duration"])
    for k,v in p.get("fields",{}).items():
        field=next((f for f in scene.get("fields",()) if f["name"]==k),None)
        ensure(field and isinstance(v,str) and art.normalized(field,v)==v)
        c["properties"].update(art.pack({k:v}))
    if "style" in p:
        style=design["style"]
        ensure(set(p["style"])<=art.style_keys(design.get("scene")))
        style.update(deepcopy(p["style"]))
        if style.get("picture"):
            style["picture"]=art.picture(t,style["picture"])
        style["badges"]={k:art.picture(t,v) for k,v in style["badges"].items()}
    if "layers" in p:
        ensure(len(p["layers"])<=32)
        design["layers"]=[]
        for row in p["layers"]:
            a=art.layer(row["kind"])
            ensure("id" not in row and set(row)<=set(a)|{"asset"} and (row["kind"]=="image")==("asset" in row)
                   and (isinstance(row.get("text"),str) if row["kind"]=="text" else not row.get("text")))
            a.update(row)
            if "asset" in a:
                a["asset"]=art.picture(t,a["asset"])
            design["layers"].append(a)
    if "soundPath" in p:
        ensure("sound" not in p)
        c["soundtrack"]=art.custom_sound(t,p["soundPath"])
    elif "sound" in p:
        if p["sound"]=="none":
            c.pop("soundtrack",None)
        else:
            ensure(p["sound"] in SCENES)
            c["soundtrack"]=art.track("effect:"+p["sound"])
    for option,key in (("muted","isMuted"),("volume","volume")):
        if option in p:
            ensure(c.get("soundtrack"))
            c["soundtrack"][key]=p[option]


def title_command(editor,name,params):
    """Match the four AgentTitleTools operations without exposing paths or media."""
    p=params
    library=tmpl.Library(editor.host.data)
    if name=="title_list":
        query=p.get("query","").strip().casefold()
        offset=max(0,p.get("offset",0))
        if p.get("mine"):
            results=[describe(e) for e in library.entries if query in e["name"].casefold()]
        else:
            results=[]
            for category,keys in art.FOLDERS.items():
                for key in keys:
                    s=SCENES[key]
                    if any(query in word.casefold() for word in (key,category,tr(category),s["name"],tr(s["name"]))):
                        results.append(dict(id=key,name=tr(s["name"]),category=tr(category),duration=s["duration"],
                                            sound=tr(s["sound"]),placement="overlay" if s["overlay"] else "main"))
        return dict(titles=results[offset:offset+50],total=len(results))
    key=p.get("baseID") if name=="title_create" else p["id"]
    entry=None
    if key in SCENES and name!="title_place":
        t=art.template(key)
    elif key:
        entry=library.get(key,p.get("digest"))
        if name=="title_read" and not entry["singleDesign"]:
            return describe(entry)
        t=library.load(entry)
    else:
        ensure(name=="title_create" and "layers" in p and "digest" not in p)
        t=art.template()
    if name=="title_read":
        return _read(t,describe(entry) if entry else dict(id=key,name=t["name"],duration=tmpl.duration(t),
                     placement="main" if tmpl.primary(t) else "overlay",editableDesign=True))
    if name=="title_create":
        _create(t,p)
        saved=library.save(t)
        shelf=getattr(getattr(editor,"library",None),"title_shelf",None)
        if shelf:
            shelf.reload()
        return dict(describe(saved),placed=False)
    ensure(name=="title_place" and entry and not entry["scripts"])
    from .connector import revision
    start=p["start"]
    ensure(not p.get("revision") or p["revision"]==revision(editor.doc),CHANGED)
    if "placement" in p:
        tmpl.change_role(t,p["placement"]=="main")
    ensure(0<=start<=editor.doc.duration and (tmpl.primary(t) or start+tmpl.duration(t)<=editor.doc.duration+1.e-6))
    placed=insert(editor,t,start,synchronous=True)
    return dict(ids=sorted(c["id"] for c in placed),start=min(c["start"] for c in placed),revision=revision(editor.doc))


def _span(item):
    if item.get("type")!="motion" or not item.get("title_scene_id") or not item.get("html_path"):
        return
    scene=SCENES.get(item["title_scene_id"])
    p=item.get("properties") or {}
    original=scene["duration"] if scene else p.get("dogscTitleDuration")
    baked=item.get("html_duration")
    if not original or not baked:
        return
    try:
        goal=float(p.get("dogscTitleSpan",original))
        if scene:
            goal=max(goal,original)
        if isfinite(goal) and 0<goal<=3600 and abs(goal-float(baked))>1.e-6:
            return goal
    except (ValueError,TypeError):
        return


def _pending(doc):
    for item in getattr(doc,"data",{}).get("effects",()):
        if item.get("_title_pending"):
            continue
        if span:=_span(item):
            yield (item["id"],item["html_path"],span),item


def titles_busy(editor):
    from .title_edits import edits_pending
    return bool(edits_pending(editor) or getattr(editor,"_title_inserts",None) or getattr(editor,"_title_refresh",None)
                or next(_pending(getattr(editor,"doc",None)),None))


def refresh_spans(editor):
    """Rebake only changed poses after a trim. User history owns the timing,
    so a successful bake only replaces the derived file pair in that state.
    """
    from .jobs import Job
    from motion.render import revise_motion
    doc=editor.doc
    if editor.is_closed or doc._gesture is not None:
        return
    from .title_edits import refresh_edits
    refresh_edits(editor)
    pending=dict(_pending(doc))
    tokens=tuple(pending)
    current=getattr(editor,"_title_refresh",None)
    if current:
        if current.tokens==tokens:
            return
        current.cancel()
        editor._title_refresh=None
    if not pending:
        return
    resources,cache=editor.resources,editor.cache_dir
    items=deepcopy(pending)
    project={k:doc.data[k] for k in ("width","height","fps")}

    def bake(progress,cancel):
        result={}
        for i,(token,item) in enumerate(items.items()):
            updated,_=revise_motion(project,resources,cache,item,edits=item.get("elementEdits",{}),
                                    title_span=token[-1],cancel=cancel,
                                    progress=lambda f:progress((i+f)/len(items)))
            result[token]={k:updated[k] for k in ("path","html_path","html_size","html_fps",
                                                   "html_duration","source_duration")}
        return result

    def failed(exc):
        if editor._title_refresh is job:
            editor._title_refresh=None
            if not editor.is_closed and not isinstance(exc,InterruptedError):
                editor.notify(str(exc))

    def ready(results):
        if editor._title_refresh is not job:
            return
        editor._title_refresh=None
        if editor.is_closed or editor.doc is not doc or doc._gesture is not None:
            return
        updated=False
        for token,item in _pending(doc):
            if token in results:
                item.update(results[token])
                updated=True
        if updated:
            editor.document_changed("更新标题缓存")

    job=editor._title_refresh=Job(bake,ready,failed)
    job.tokens=tokens


def wait_titles(editor):
    """Do not open a save/export snapshot while it would contain old frames."""
    if flush := getattr(getattr(editor, "doc", None), "flush_text", None):
        flush()
    if not titles_busy(editor):
        return True
    import threading
    from .dialogs import Progress
    if editor.doc._gesture is not None:
        return False
    from .title_edits import edit_job, edits_pending
    refresh_spans(editor)
    while True:
        current=getattr(editor,"_title_refresh",None)
        job=current or edit_job(editor) or next(iter(getattr(editor,"_title_inserts",())),None)
        if not job:
            return not editor.is_closed and not edits_pending(editor) and not next(_pending(editor.doc),None)
        event=threading.Event()
        value=[0.]
        job.delivered.connect(event.set)
        job.advanced.connect(lambda n:value.__setitem__(0,n))

        def wait(progress,cancel):
            while not event.wait(.08):
                if cancel():
                    return False
                progress(value[0])
            return True
        if not Progress.run(editor,tr("预渲染"),wait) or editor.is_closed:
            return False
        if job.future.exception():
            return False
