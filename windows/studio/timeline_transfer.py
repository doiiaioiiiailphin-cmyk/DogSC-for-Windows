"""Project the current edit to RecorderCore for cross-track and rate changes.

The bridge only sees logical asset tokens. Windows paths, stream mappings and
editable material properties stay with their owning occurrences in the host.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from engine.native_transfer import edit as native_edit
from formats.common import PRIMARY,uuid_for
from formats.effects import read_effects,_read_motion
from formats.optics import read_tracks
from formats.project import build_mac
from .document import finish,layout,new_clip,number,track,uid
from .storage import map_files
from .theme import tr


VISUAL_TYPES=("video","image","motion","text")
_FIELDS=("source_width","source_height","has_audio","audio_parts","audio_group","cameraSlot",
         "soundtrack","html_path","source_html","elementEdits","properties","capture_fps","camera_only","source_kind",
         "media_rotation","title_scene_id","html_name","html_duration","html_fps","html_size")
_ORDER={"videoClips":"layer","animationClips":"layer","stickerClips":"layer","audioClips":"lane"}
_TIMED=("mosaicClips","subtitleCues",*_ORDER)


def _locked_values(timeline,key):
    """TimelineTrackLocks.swift changes(from:to:), on canonical Codable fields."""
    group,_,index=key.partition(":")
    lane=int(index) if index.removeprefix("-").isdigit() else None
    if group=="screen":
        pairs=timeline.get("primarySegmentAudioOverrides",[])
        return timeline.get("sourceSequence"),dict(zip(pairs[::2],pairs[1::2]))
    if group=="subtitle":
        return timeline.get("subtitleCues"),timeline.get("subtitleStyle")
    row={"zoom":"zoomClips","camera":"cameraMotionClips","tilt":"screenMotionClips",
         "screen_effects":"screenEffectClips","blur":"mosaicClips"}.get(group)
    if row:
        return timeline.get(row)
    if group in ("titles","layer","text","motion","sticker"):
        def matching(name):
            for entry in timeline.get(name,()):
                if lane is not None and entry.get("layerIndex",0)!=lane:
                    continue
                if (entry.get("titleCard") is not None or entry.get("titleSceneID") is not None)==(group in ("text","titles")):
                    yield entry
        return [list(matching(name)) for name in ("stickerClips","videoClips","animationClips")]
    if group in ("audio","music","sound","voiceover"):
        return [clip for clip in timeline.get("audioClips",())
                if (lane is None or clip.get("lane",0)==lane)
                and (group=="audio" or clip.get("kind","music")==("effect" if group=="sound" else group))]


def _check_locks(locks,before,after):
    from .track_locks import explanation
    for key in locks:
        if _locked_values(before,key)!=_locked_values(after,key):
            raise ValueError(explanation(key))


def above(settings):
    from .video_inspector import ORDER_KEY
    return "pictureInPicture" if settings is None or settings.value(ORDER_KEY,True,type=bool) else "videoInFront"


def source_title(data,item):
    if item.get("type") in ("video","motion","image"):
        from .media_catalog import clip_name
        return clip_name(data,item)
    source=item.get("recording_id")
    if source==PRIMARY:
        return tr("本项目录制")
    if source:
        name=next((v.get("name") for v in data.get("recordings",()) if v["id"]==source),None)
        if name:
            return name
    return item.get("name") or Path(item.get("path") or "").name


def _reveal(doc):
    doc.data["hidden"][:]=[k for k in doc.data["hidden"] if k not in ("sticker","motion")]


def _recording_audio(data,clip,duration):
    from formats.attachments import write_attachment
    if "audio_parts" in clip and not clip.get("audio_group"):
        return write_attachment(clip)
    return write_attachment(dict(id=clip["id"],audio_parts=recording_parts(data,clip,duration)))


def recording_parts(data,clip,duration):
    from engine.attachments import _native_parts
    from engine.style import resolved_style
    # Build the recording's full, video-local sound timeline. Offsets and rate
    # changes use the same interval resolver as the real export and monitor.
    full=clip|{"start":0.,"duration":duration,"in":0.,"speed":1.,"volume":1.,"muted":False}
    for key in ("audio_parts","audio_group"):
        full.pop(key,None)
    style=resolved_style(data)
    parts=[]
    for sound in _native_parts(full,style):
        if not clip.get("has_audio",True) and sound["path"]==clip["path"] and not clip.get("system_audio"):
            continue
        if sound["speed"]<=0 or sound["duration"]<=0:
            continue
        group=uid()
        ratio=1./sound["speed"]
        sound.update(id=group,video_origin=dict(group=group,isRecordingSound=True,
                     normalizesAsVoice=sound["microphone"] or not clip.get("microphone"),
                     microphone=sound["microphone"],videoTimeAtAudioZero=sound["start"]-sound["in"]*ratio,
                     videoSecondsPerAudioSecond=ratio,videoRateAtDetach=1.))
        parts.append(sound)
    return parts


class Projection:
    """Match v28 IDs to objects and media aliases for one non-destructive edit."""
    def __init__(self,data):
        self.data=data
        self.paths={}
        self.reverse={}
        self.by_id={uuid_for(e["id"]):e for k in ("clips","effects","camera_motion","screen_effects")
                    for e in data.get(k,())}
        self.width=data["width"]
        self.height=data["height"]
        self.portable=compact=map_files(data,self.logical)
        records=compact.setdefault("recordings",[])
        known={row["id"] for row in records}
        for item in compact["effects"]:
            source=item.get("main_origin")
            rid=item.get("recording_id")
            if rid and rid not in known and source and source.get("path"):
                records.append(source|dict(id=rid))
                known.add(rid)
        compact["title"]="Timeline"
        for e in compact["effects"]:
            if e["type"] in VISUAL_TYPES:
                e.setdefault("layer",0)
        self.project=graph=build_mac(compact)
        self.timeline=native=graph["timeline"]
        # The v28 file writer may add a second mix for Windows-only WAV stems.
        # Those stems are media references, never independently editable rows.
        native["audioClips"]=[s for s in native["audioClips"] if s["id"] in self.by_id]
        # _sound_for_segment suppresses the embedded stream when exporting a
        # separate WAV to macOS. It is an encoding detail, not a user's mute.
        # The transfer instead links that WAV on the recording's source clock.
        from engine.style import resolved_style
        mix=native["primarySegmentAudioOverrides"]
        for key,values in zip(mix[::2],mix[1::2],strict=True):
            clip=self.by_id.get(key)
            if clip and clip.get("system_audio") and "videoAudio" not in values:
                values["isSystemMuted"]=bool(clip.get("muted") or resolved_style(data,clip)["system_muted"])
        self.sources={}
        self.recordings={}
        seq=native["sourceSequence"]["segments"]
        for scene,clip in zip(seq,compact["clips"],strict=True):
            if scene.get("media"):
                continue
            sid=scene.get("sourceID") or PRIMARY
            self._source(sid,clip,scene["sourceStart"]+scene["sourceDuration"])
        for original in compact.get("recordings",()):
            sid=uuid_for(original["id"])
            if sid not in self.sources and original.get("path"):
                self._source(sid,original)
        for source in self.sources.values():
            clip=self.recordings[source["id"]]
            source["audio"]=_recording_audio(compact,clip,source["duration"])

    def _source(self,sid,clip,span=0.):
        length=max(span,number(clip.get("source_duration")),number(clip.get("duration")),.001)
        if sid in self.sources:
            self.sources[sid]["duration"]=max(self.sources[sid]["duration"],length)
            return
        h=clip.get("source_height") or self.height
        w=clip.get("source_width") or self.width
        self.sources[sid]=dict(id=sid,duration=length,path=clip["path"],aspect=h/max(1,w))
        self.recordings[sid]=clip

    def logical(self,filename):
        filename=str(filename)
        if filename not in self.paths:
            suffix=Path(filename).suffix.lower()
            if not suffix[1:].isalnum() or len(suffix)>10:
                suffix=".dat"
            alias=f"media/track-{len(self.paths)}{suffix}"
            self.paths[filename]=alias
            self.reverse[alias]=filename
        return self.paths[filename]

    def asset(self,alias):
        return self.reverse.get(alias)

    def info(self,path):
        for source in self.sources.values():
            if self.asset(source["path"])==path:
                return dict(width=self.width,height=self.width*source["aspect"],duration=source["duration"])
        for obj in self.by_id.values():
            if obj.get("path")==path:
                return dict(width=obj.get("source_width") or self.width,height=obj.get("source_height") or self.height,
                            duration=obj.get("source_duration") or obj["duration"])
        raise ValueError(path)

    def warn(self,message):
        raise ValueError(message)

    def run(self,operation,item=None,**options):
        if item is not None:
            options["target"]=uuid_for(item["id"])
        options.setdefault("transition",number(self.data.get("style",{}).get("default_zoom_transition"),.7))
        try:
            sources=list(self.sources.values())
            result=native_edit(self.timeline,sources,operation,**options)
        except ValueError as error:
            raise ValueError(tr(str(error))) from error
        if locks:=self.data.get("locks"):
            _check_locks(locks,native_edit(self.timeline,sources,"baseline"),result)
        return result

    def apply_order(self,doc,result):
        for key,field in _ORDER.items():
            for wire in result.get(key,()):
                item=self.by_id.get(wire["id"])
                if item and not doc.locked(item):
                    item[field]=wire["lane" if field=="lane" else "layerIndex"]

    def new_overlay(self,source,result,key):
        for kind in ("videoClips","animationClips","stickerClips"):
            row=next((r for r in result.get(kind,()) if r["id"]==key),None)
            if row is None:
                continue
            if kind=="animationClips":
                row=row|{"windowsPreviewPath":self.paths.get(source.get("path"))}
            if source.get("speed")==0 and source.get("path") and row.get("isFreezeFrame"):
                self.reverse[row["sourcePath"]]=source["path"]
            items=read_effects({kind:[row]},self,self.width,self.height)
            if not items:
                raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))
            item=items[0]
            # Preserve the authored overlay attributes across a main-track round trip.
            if original:=source.get("overlay_origin"):
                item=deepcopy(original)|{k:item[k] for k in ("start","duration","speed","in","layer","volume",
                         "path","html_path","source_html","properties","elementEdits","soundtrack","audio_parts",
                         "audio_group","cameraSlot","media_rotation","title_scene_id") if k in item}
                if not row.get("mediaRotation"):
                    item.pop("media_rotation",None)
            item["id"]=key if uuid_for(source["id"])!=key else source["id"]
            item["main_origin"]=deepcopy({k:v for k,v in source.items() if k!="overlay_origin"})
            for name in ("source_width","source_height","has_audio","capture_fps"):
                if name in source:
                    item[name]=source[name]
            if item.get("type")=="video":
                # Keep native volume 0 adjustable, just like the Swift video inspector.
                item["muted"]=False
                if row.get("isFreezeFrame"):
                    item["in"]=source.get("in",0.)
                    item["freeze_baked"]=source.get("freeze_baked",False)
            return item
        raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))

    def prepare(self,item):
        """InsertedMedia parameters from EditorVisualTrackTransfer.moveVisualToMain."""
        key=uuid_for(item["id"])
        role=item["type"]
        source_end=item.get("in",0.)+item["duration"]*(item.get("speed") or 1.)
        aspect=(item.get("source_width") or self.width)/max(1,item.get("source_height") or self.height)
        duration=max(source_end,number(item.get("source_duration")))
        path=self.paths.get(str(item.get("path")))
        info=dict(name=source_title(self.data,item),usesFrameStyle=False)
        if role=="video":
            if item.get("video_aspect"):
                aspect=1./max(.001,item["video_aspect"])
        elif role=="motion" and item.get("html_path"):
            path="media/clock.mov"
            duration=max(.2,source_end+.1)
        elif role in ("text","image"):
            row=next(v for v in self.timeline["stickerClips"] if v["id"]==key)
            info["imagePath"]=row["relativePath"]
            path="media/clock.mov"
            duration=max(1.,duration)
        else:
            raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))
        if not path:
            raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))
        return info|dict(path=path,fileDuration=duration,sourceAspectRatio=aspect)

    def make_primary(self,item,segment,cache_dir):
        media=segment.get("media") or {}
        kind=item["type"]
        path=item.get("path")
        if kind=="text":
            from formats.resources import Resources
            from engine.typography import original_card
            if not original_card(item):
                if cache_dir is None:
                    raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))
                folder=Path(cache_dir)/"inserted"
                name,_=Resources(self.data,folder=folder).title(item)
                path=str(folder/name)
        source=item.get("main_origin")
        if not source and not media and item.get("recording_id"):
            source=next((v for v in self.data.get("recordings",()) if v.get("id")==item["recording_id"]),None)
        clip=new_clip(path or "",item["duration"])
        if source:
            clip.update(deepcopy(source))
            clip.pop("markers",None)
            clip.pop("type",None)
            clip.pop("media_rotation",None)
        clip["id"]=item["id"]
        if media:
            clip.update(inserted_id=media.get("markerOriginID",item["id"]),inserted_name=media["name"],
                        source_duration=media["fileDuration"],uses_frame_style=media["usesFrameStyle"],
                        overlay_origin=deepcopy({k:v for k,v in item.items() if k!="main_origin"}))
            if media.get("imagePath"):
                clip.update(inserted_image=True,muted=True)
        else:
            clip.update(source_id=item["recording_id"],source_duration=self.sources[item["recording_id"]]["duration"])
        for k in _FIELDS:
            if k in item:
                clip[k]=deepcopy(item[k])
        if kind=="video":
            clip["volume"]=item.get("volume",1.)
            clip["muted"]=bool(item.get("muted") or item.get("is_freeze"))
            if "audio_parts" in item:
                # Linked slices already carry recording gains on the source clock.
                clip["style"].update(system_volume=1.,mic_volume=1.,system_muted=False,mic_muted=False)
            if item.get("is_freeze"):
                clip.update(speed=0.,freeze_baked=item.get("freeze_baked",True))
                clip["in"]=item.get("in",0.)
        return clip

    def primary_rows(self,result,added=None,cache_dir=None,*,inserted=None):
        prior=self.timeline["sourceSequence"]["segments"]
        def origin(s):
            media=s.get("media") or {}
            return (media.get("markerOriginID") or media.get("path") if media else s.get("sourceID") or PRIMARY)
        clips=[]
        plan=[]
        for segment in result["sourceSequence"]["segments"]:
            sid=segment["id"]
            first,rate=segment["sourceStart"],segment["playbackRate"]
            length=segment["sourceDuration"]/rate
            if inserted and sid in inserted:
                clip=deepcopy(self.by_id[sid])
                plan.append((None,None,length))
            elif added and sid==uuid_for(added["id"]):
                clip=self.make_primary(added,segment,cache_dir)
                plan.append((None,None,length))
            else:
                source=self.by_id.get(sid)
                if not source:
                    # Insertion through a primary clip gives its right half a fresh
                    # ID. Locate the exact original occurrence on its source clock.
                    matches=[v for v in prior if origin(v)==origin(segment)
                             and v["sourceStart"]-1e-6<=first<v["sourceStart"]+v["sourceDuration"]-1e-7]
                    if not matches:
                        raise ValueError(tr("此片段不支持在主轨道与画面叠加之间移动。"))
                    last=next((v["id"] for v in reversed(clips) if (not added or v["id"]!=added["id"])
                               and (not inserted or v["id"] not in inserted)),None)
                    parent=next((v for v in matches if last and v["id"]==uuid_for(last)),matches[0])
                    source=self.by_id[parent["id"]]
                clip=deepcopy(source)
                if uuid_for(clip["id"])!=sid:
                    clip["id"]=sid
                old_rate=source.get("speed") or source.get("native_rate") or 1.
                old_in=source.get("in",0.) if source.get("speed") else source.get("native_in",0.)
                # Extending a source restores missing frames, not the coinciding
                # host-only markers of an adjacent segment. Isolate the newly
                # inserted portions and remap just the original overlap.
                old_end=old_in+source["duration"]*old_rate
                last=first+segment["sourceDuration"]
                start,stop=max(first,old_in),min(last,old_end)
                if first<start:
                    plan.append((None,None,(start-first)/rate))
                if stop>start:
                    at=source["start"]+(start-old_in)/old_rate
                    plan.append((at,at+(stop-start)/old_rate,(stop-start)/rate))
                if stop<last:
                    plan.append((None,None,(last-stop)/rate))
            if clip.get("speed",1.)>0:
                clip.update(speed=rate)
                clip["in"]=first
            else:
                clip.update(native_in=first,native_rate=rate)
            clip["duration"]=length
            clips.append(clip)
        return clips,plan

    def apply_timing(self,doc,result,plan,*,replacement=None):
        """Restore authored Windows-only fields while adopting native ripple edits."""
        old_ids={row["id"] for field in (*_TIMED,"zoomClips","screenMotionClips")
                 for row in self.timeline.get(field,())}
        # Only markers and host-only tracks need a host remap. Splitting a native
        # overlay twice would leave an extra right half with a host-generated ID.
        doc.data["effects"]=[e for e in doc.data["effects"] if uuid_for(e["id"]) not in old_ids]
        doc._remap(plan)
        effects=doc.data["effects"]
        new_id=uuid_for(replacement["id"]) if replacement else None
        for field in _TIMED:
            originals=self.timeline.get(field,())
            for row in result.get(field,()):
                key=row["id"]
                if key==new_id:
                    effects.append(replacement)
                    continue
                origin=self.by_id.get(key)
                if origin is None:
                    # A native split assigns a new UUID to the right side.
                    # Source alias + timing identifies the matching authored clip.
                    def same_source(other):
                        return all(row.get(k)==other.get(k) for k in
                                   ("relativePath","sourcePath","text","style","layerIndex","lane"))
                    options=[v for v in originals if v["id"] in self.by_id and same_source(v)]
                    if options:
                        inherited=min(options,key=lambda x:abs(x["timing"]["startTime"]-row["timing"]["startTime"]))
                        origin=self.by_id[inherited["id"]]
                if not origin:
                    continue
                value=deepcopy(origin)
                if key!=uuid_for(value["id"]):
                    value["id"]=key
                timing=row["timing"]
                value.update(start=timing["startTime"],duration=timing["duration"])
                if "layerIndex" in row:
                    value["layer"]=row["layerIndex"]
                if "lane" in row:
                    value["lane"]=row["lane"]
                if value.get("speed",1.)!=0 and "playbackRate" in row:
                    value.update(speed=row["playbackRate"])
                    value["in"]=row.get("sourceStart",row.get("timeOffset",0.))
                if field=="audioClips":
                    value.update(fade_in=row.get("fadeIn",0.),fade_out=row.get("fadeOut",0.))
                effects.append(value)
        def authored(value):
            original=self.by_id.get(value["id"])
            if original:
                value=deepcopy(original)|value
                value["id"]=original["id"]
            return value
        for field,kind in (("zoomClips","zoom"),("screenMotionClips","tilt")):
            effects.extend(authored(e) for e in _read_motion(result.get(field,()),kind))
        doc.data["effects"]=effects
        for name,items in read_tracks(result).items():
            if items or name in doc.data:
                doc.data[name]=[authored(e) for e in items]


def transfer(doc,item,at,*,layer=None,settings=None,cache_dir=None):
    """A primary↔visual drop commits the native ripple and selection as one edit."""
    if not item or doc.locked(item) or "screen" in doc.data["locks"]:
        return
    lifting=track(item)=="screen"
    if lifting and (len(doc.data["clips"])<2 or not item.get("path") or "sticker" in doc.data["locks"]):
        return
    packet=Projection(doc.data)
    if lifting:
        result=packet.run("toOverlay",item,time=at,layer=layer,cameraMode=above(settings))
        placed=packet.new_overlay(item,result,uuid_for(item["id"]))
        if doc.locked(placed):
            return
        clips,plan=packet.primary_rows(result)
    else:
        result=packet.run("toMain",item,time=at,prepared=packet.prepare(item))
        clips,plan=packet.primary_rows(result,item,cache_dir)
        placed=next(c for c in clips if c["id"]==item["id"])
    with doc.edit("移到画面叠加" if lifting else "移到主轨道"):
        packet.apply_timing(doc,result,plan,replacement=placed if lifting else None)
        doc.data["clips"]=clips
        if lifting:
            _reveal(doc)
        doc.choose(placed)
    return placed


def primary_rate(doc,item,rate):
    if doc.locked(item) or rate<=0 or not item.get("speed"):
        return
    packet=Projection(doc.data)
    result=packet.run("primarySpeed",item,rate=rate)
    clips,plan=packet.primary_rows(result)
    with doc.edit("调整片段速度",("speed",item["id"])):
        packet.apply_timing(doc,result,plan)
        doc.data["clips"]=clips
        doc.choose(item)


def primary_trim(doc,item,at,left):
    if doc.locked(item):
        return
    old=item["start"] if left else finish(item)
    if abs(old-at)<1e-9:
        return
    packet=Projection(doc.data)
    result=packet.run("trimLeft" if left else "trimRight",item,time=at)
    clips,plan=packet.primary_rows(result)
    with doc.edit(tr("裁切主片段")):
        packet.apply_timing(doc,result,plan)
        doc.data["clips"]=clips
        doc.choose(item)


def moved_project(doc,ids,index):
    """Resolve primary segment order and dependent tracks without touching the active edit."""
    from .document import Document
    projection=Projection(doc.data)
    result=projection.run("move",doc.lookup(ids[0]),index=index,
                          additional=[uuid_for(v) for v in ids[1:]])
    clips,plan=projection.primary_rows(result)
    work=Document(deepcopy(doc.data))
    projection.apply_timing(work,result,plan)
    work.data["clips"]=clips
    layout(work.data)
    return work


def remove_selection(doc,items=None,*,keep_last=True):
    """EditorTimelineMultiSelection.removingSelection and single-clip deletion."""
    from .document import Document
    selected=doc.selected() if items is None else list(items)
    doc.require_unlocked(selected)
    if not selected:
        return
    chosen={entry["id"] for entry in selected if track(entry)=="screen"}
    if not chosen:
        if items is not None:
            doc.choose(*selected)
        return doc.delete()
    clips=doc.data["clips"]
    targets=[c for c in clips if c["id"] in chosen]
    group=len(selected)>1
    if len(targets)==len(clips):
        if not keep_last or not group:
            raise ValueError(tr("项目必须至少保留一个主录屏片段。"))
        targets=targets[:-1]
    # Keep a failed cut completely atomic, including the current selection.
    # Delete the authored effects first, then ripple primary IDs in source order.
    work=Document(deepcopy(doc.data))
    if not keep_last:
        from .timeline_markers import bind_recordings
        bind_recordings(work.data)
    work.choose(*(e for e in selected if track(e)!="screen"))
    if work.selection:
        work.delete()
    if targets:
        packet=Projection(work.data)
        native=packet.timeline
        sources=list(packet.sources.values())
        default=number(doc.data.get("style",{}).get("default_zoom_transition"),.7)
        for entry in targets:
            try:
                native=native_edit(native,sources,"remove",target=uuid_for(entry["id"]),transition=default)
            except ValueError as error:
                raise ValueError(tr(str(error))) from error
        if locks:=doc.data.get("locks"):
            _check_locks(locks,native_edit(packet.timeline,sources,"baseline"),native)
        final,plan=packet.primary_rows(native)
        packet.apply_timing(work,native,plan)
        work.data["clips"]=final
    with doc.edit("删除"):
        doc.data.update(work.data)
        if group:
            doc.choose()
        else:
            index=min(clips.index(targets[0]),len(final)-1)
            doc.choose(final[index])


def organize_tracks(doc):
    projection=Projection(doc.data)
    result=projection.run("organize")
    with doc.edit("整理轨道"):
        projection.apply_order(doc,result)


def copy_to_overlay(doc,item,settings=None):
    if not item.get("path") or "sticker" in doc.data["locks"]:
        return
    key=uid()
    projection=Projection(doc.data)
    result=projection.run("copy",item,copyID=key,cameraMode=above(settings))
    entry=projection.new_overlay(item,result,uuid_for(key))
    with doc.edit("复制到画面叠加"):
        doc.data["effects"].append(entry)
        _reveal(doc)
        doc.choose(entry)
    return entry


def overlay_speed(doc,item,rate):
    if doc.locked(item) or rate<=0:
        return
    projection=Projection(doc.data)
    result=projection.run("overlaySpeed",item,rate=rate)
    row=next(v for v in result["videoClips"] if v["id"]==uuid_for(item["id"]))
    with doc.edit("调整片段速度"):
        item.update(duration=row["timing"]["duration"],speed=row["playbackRate"])
        projection.apply_order(doc,result)
        doc.choose(item)

