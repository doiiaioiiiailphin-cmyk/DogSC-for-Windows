"""EditorTimelineFreezeFrame and TimelineFreezeFrame. Immutable one-frame inserts."""
from __future__ import annotations

from copy import deepcopy
import math
from pathlib import Path

from .document import clamp, clip_at, finish, new_clip, project_for_render, slice_item, uid

VISUAL = {"video","image","motion","text"}
TOLERANCE = .002


def target(doc, at):
    if not math.isfinite(at) or not -TOLERANCE <= at <= doc.duration + TOLERANCE:
        return None
    selection = doc.selected()
    if len(selection) == 1 and selection[0].get("type") == "video":
        video = selection[0]
        if video["start"]-TOLERANCE <= at <= finish(video)+TOLERANCE:
            return video
    return clip_at(doc.data, at)


def _shift(data, layer, at, amount):
    for e in data["effects"]:
        if (e.get("type") in VISUAL and e.get("layer",0)==layer and e["start"] >= at-1e-9):
            e["start"] += amount


def fit_tail(data):
    """Only a generated overlay tail may grow and shrink with the last visual."""
    clips = data["clips"]
    previous = clips[-1] if clips and clips[-1].get("overlay_tail") else None
    base = sum(c["duration"] for c in (clips[:-1] if previous else clips))
    visual = max((finish(e) for e in data["effects"] if e["type"] in VISUAL), default=0.)
    if visual <= base and not previous:
        return
    end = max((finish(e) for key in ("effects","camera_motion","screen_effects")
               for e in data.get(key,())), default=base)
    if previous:
        clips.pop()
    if end > base+1e-7:
        tail = previous or new_clip("",end-base,muted=True,speed=0.,inserted_id=uid(),overlay_tail=True)
        tail.update(duration=end-base, start=base)
        clips.append(tail)


def _overlay(doc, video, at, duration, baked):
    if at <= video["start"]+TOLERANCE:
        at = video["start"]
    elif at >= finish(video)-TOLERANCE:
        at = finish(video)
    with doc.edit("定格"):
        effects = doc.data["effects"]
        effects.remove(video)
        hold = deepcopy(video)
        if video["start"] < at < finish(video):
            left = slice_item(video,video["start"],at)
            right = slice_item(video,at,finish(video))
            right["id"] = uid()
            effects.extend((left,right))
        else:
            effects.append(video)
        _shift(doc.data, video.get("layer",0), at, duration)
        hold.update(id=uid(), start=at, duration=duration, speed=0., muted=True, volume=0., is_freeze=True)
        for key in ("audio_group","audio_parts","soundtrack","video_origin"):
            hold.pop(key,None)
        if baked:
            hold.update(path=str(baked), source_duration=1., freeze_baked=True)
            hold["in"] = 0.
        else:
            local = max(0.,min(at,finish(video)-1./600)-video["start"])
            hold["in"] = video.get("in",0.)+local*video.get("speed",1.)
        effects.append(hold)
        fit_tail(doc.data)
        doc.choose(hold)
        doc.position = at
    return hold


def resize_overlay(doc, item, duration):
    if not math.isfinite(duration) or duration <= 0 or doc.locked(item):
        return
    with doc.edit("修剪"):
        _shift(doc.data,item.get("layer",0),finish(item),duration-item["duration"])
        item["duration"] = duration
        fit_tail(doc.data)


def insert(doc, at, duration=2., baked=None):
    """Editing-only path. No disk access from Document.freeze or undo/redo."""
    source = target(doc,at)
    if source is None or doc.locked(source) or not math.isfinite(duration) or duration <= 0:
        return
    if source.get("type") == "video":
        return _overlay(doc,source,at,duration,baked)
    at = clamp(at,0.,doc.duration)
    if baked:
        from formats.project import FLAT
        frozen = new_clip(baked,duration,style=dict(FLAT),source_duration=1.,freeze_baked=True)
    else:
        frozen = deepcopy(source)
        local = min(max(0.,source["duration"]-1./600),max(0.,at-source["start"]))
        frozen["in"] += local*source["speed"]
        for key in ("inserted_name","inserted_image","source_id","recording_id","audio_parts",
                    "audio_group","html_path","source_html","overlay_tail","soundtrack"):
            frozen.pop(key,None)
    frozen.update(duration=duration, speed=0., muted=True, has_audio=False, is_freeze=True,
                  inserted_id=uid(), native_rate=1., native_in=0., uses_frame_style=False)
    doc.insert([frozen],at)
    return doc.selected()[0]


def _pixels(data, source, at):
    """The primary frame excludes independently editable titles and overlays."""
    if source.get("type") == "video":
        from engine.media import MediaPool, image_as_array
        from engine.geometry import source_time
        from PySide6.QtGui import QImage
        pool = MediaPool()
        try:
            t = min(max(at,source["start"]), max(finish(source)-1./600,source["start"]))
            frame = pool.frame(source["path"],source_time(source,t))
            w,h = frame.width(),frame.height()
            if w%2 or h%2:
                frame = frame.scaled(w+w%2,h+h%2)
            image = frame.convertToFormat(QImage.Format.Format_ARGB32)
            return image_as_array(image).copy()
        finally:
            pool.close()
    from engine.render import Renderer
    from .storage import dimensions
    scene = project_for_render(data)
    scene["effects"] = [e for e in scene["effects"] if e["type"] not in VISUAL | {"subtitle","key","audio"}]
    w,h = dimensions(data["width"],data["height"],long_side=min(8192,max(data["width"],data["height"])))
    with Renderer(scene) as r:
        return r.render(clamp(at,0.,max(0.,data["duration"]-1./600)),w,h)


def _write(movie, pixels):
    import av
    import numpy as np
    from engine.output import destination
    with destination(movie,None) as tmp, av.open(str(tmp),"w",format="mov") as container:
        video = container.add_stream("prores_ks",rate=1)
        video.pix_fmt = "yuva444p10le"
        video.width,video.height = pixels.shape[1],pixels.shape[0]
        video.options = {"profile":"4","threads":"4"}
        frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(pixels),format="bgra" if pixels.shape[2]==4 else "bgr24")
        frame.pts = 0
        container.mux(video.encode(frame))
        container.mux(video.encode())


def _directory(editor):
    base = Path(editor.origin.parent if editor.origin else editor.host.data/"imports").resolve()
    directory = base/"Inserted"
    if directory.resolve().parent != base:
        raise ValueError("工程内部路径无效")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def black(editor):
    """EditorPostProductionInspectors.insertBlackOnMainTrack / StillVideoMaker.makeSolid."""
    import av
    import numpy as np
    from engine.output import destination
    from formats.project import FLAT
    from .theme import tr
    doc = editor.doc
    if "screen" in doc.data["locks"]:
        return
    # The native card has a 60-second editable clock, including a terminal
    # sample. Only two seconds are initially placed on the timeline.
    movie = _directory(editor)/("black-"+uid()[:6]+".mov")
    with destination(movie,None) as tmp, av.open(str(tmp),"w",format="mov") as container:
        video = container.add_stream("libx264",rate=1)
        video.pix_fmt = "yuv420p"
        video.width = video.height = 64
        video.options = {"threads":"1"}
        pixels = np.zeros((64,64,3),np.uint8)
        for second in range(61):
            frame = av.VideoFrame.from_ndarray(pixels,format="bgr24")
            frame.pts = second
            container.mux(video.encode(frame))
        container.mux(video.encode())
    clip = new_clip(movie,2.,style=dict(FLAT),source_duration=60.,has_audio=False,
                    inserted_id=uid(), inserted_name=tr("黑场"), uses_frame_style=False)
    try:
        doc.insert([clip])
    except Exception:
        movie.unlink(missing_ok=True)
        raise
    editor.changed_selection()
    editor.timeline.ensure_visible()
    editor.monitor.seek(doc.position)
    return doc.selected()[0]


def freeze(editor):
    """User-initiated stills use a new, package-local ProRes 4444 clock."""
    doc = editor.doc
    at = doc.position
    source = target(doc,at)
    if not source or doc.locked(source):
        return
    movie = _directory(editor)/("freeze-"+uid()+".mov")
    _write(movie, _pixels(doc.data,source,at))
    try:
        hold = insert(doc,at,baked=movie)
    except Exception:
        movie.unlink(missing_ok=True)
        raise
    editor.changed_selection()
    editor.timeline.ensure_visible()
    editor.monitor.seek(at)
    return hold

