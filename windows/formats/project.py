"""Loss-minimizing archive adapter for DogSC RecorderProject (v23 through v28)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from engine.style import DEFAULT_STYLE, resolved_style
from studio.document import clip_at, layout, new_clip, new_project
from studio.media import kind

from .common import (FULL_SEGMENT, PRIMARY, Package, child, crop, native_crop,
                     number, relative, unit, uuid_for)
from .attachments import audio_clip, read_attachment, read_sound, write_attachment, write_sound
from .catalog import read_catalog, write_catalog
from .effects import _motion_properties, read_effects, write_effects
from .motion import element_edits, read_motion, slot
from .keyboard import read_keyboard, write_keyboard
from .optics import read_tracks, write_tracks
from .resources import Resources
from .sources import CAPTURE_KINDS, RecordingPool, read_library, read_marker, write_marker
from .styles import (AUDIO, camera_style, card_style, custom_ratio, dimensions, native_style,
                     read_style, resolution)

VERSION = 28
ROLES = {"screen": "path", "camera": "camera", "microphone": "microphone",
         "pointerEvents": "pointer", "systemAudio": "system_audio"}
RATES = (30, 60, 90, 120)
SIDES = {0: "原始素材", 1920: "1080p", 2560: "1440p", 3840: "4K"}
QUALITIES = {"low": "compact", "high": "high", "max": "maximum"}
FLAT = dict(padding=0., radius=0., border=0., shadow=0., scale=1., frame="none", x=.5, y=.5)


def _default_files(pkg, manifest, source):
    """Legacy projects may predate the explicit media manifest."""
    result = dict(manifest or {})
    camera_only = source == "仅摄像头"
    choices = {
        "screen": ("media/screen-0001.mp4", "media/screen-0001.mov", "media/screen.mp4",
                   "media/screen.mov", "media/camera-0001.mov"),
    }
    if not manifest:
        choices["pointerEvents"] = ("events/pointer.jsonl",)
        if not camera_only:
            choices["camera"] = ("media/camera-0001.mov", "media/camera.mp4", "media/camera.mov")
        choices["microphone"] = ("media/microphone.m4a", "media/microphone.wav")
    for role, names in choices.items():
        if role not in result:
            name = next((n for n in names if child(pkg.folder, n).is_file()), None)
            if name:
                result[role] = {"relativePath": name}
    return result


def _sync(reference):
    start = number(reference.get("startOffset"), 0, 0)
    source = number(reference.get("sourceStartTime"), 0, 0)
    scale = number(reference.get("sourceTimeScale"), 1, .001, 1000)
    anchors = []
    for i, a in enumerate(reference.get("syncAnchors") or ()):
        instant = number(a.get("sourceTime"), 0, 0)
        offset = number(a.get("offset"), 0, -10, 10)
        anchors.append(dict(id=uuid_for(a.get("id") or f"anchor-{i}-{instant}"), sourceTime=instant, offset=offset))
    anchors.sort(key=lambda a: (a["sourceTime"], a["id"]))
    value = dict(startOffset=start, sourceStartTime=source)
    if scale != 1.:
        value["sourceTimeScale"] = scale
    if reference.get("sourceEndTime") is not None:
        value["sourceEndTime"] = number(reference.get("sourceEndTime"), 0, 0)
    if anchors:
        value["syncAnchors"] = anchors
        if reference.get("syncAnchorsRelativeToClock") is True:
            value["syncAnchorsRelativeToClock"] = True
    return value


def _load_media(pkg, manifest, source=None):
    result = {}
    if isinstance(source,str) and source in CAPTURE_KINDS:
        result["source_kind"]=CAPTURE_KINDS[source]
    for key, role in ROLES.items():
        value = manifest.get(key)
        if not value:
            continue
        if isinstance(value, str):
            value = {"relativePath": value}
        path = pkg.asset(value.get("relativePath"))
        if not path:
            continue
        result[role] = path
        timing = _sync(value)
        offset = timing["sourceStartTime"] - timing["startOffset"]
        if offset:
            result.setdefault("offsets", {})[role] = offset
        if len(timing) > 2 or (timing["sourceStartTime"] and timing["startOffset"]):
            result.setdefault("sync", {})[role] = timing
    if source=="仅摄像头":
        # RecordingRun.initialMediaManifest uses one movie for the source
        # clock and camera layer. Some older packages only name one of them.
        path=result.get("camera") or result.get("path")
        if path:
            result.setdefault("path",path)
            result.setdefault("camera",path)
            result["camera_only"]=True
    return result


def _manifest(clip, *, system=False):
    manifest = {}
    for key, role in ROLES.items():
        if (role == "system_audio" and not system) or not clip.get(role):
            continue
        offset = number((clip.get("offsets") or {}).get(role))
        spec = (clip.get("sync") or {}).get(role)
        timing = _sync(spec) if spec else dict(startOffset=max(0., -offset), sourceStartTime=max(0., offset))
        manifest[key] = dict(relativePath=relative(clip[role]), **timing)
    return manifest


def _overrides(value):
    # Swift dictionaries with a UUID key are unkeyed alternating arrays, not
    # objects. Accept object-shaped data for compatibility with old converters.
    if isinstance(value, list):
        if len(value) % 2:
            raise ValueError("原版的分段音量数组缺少对应的参数。")
        pairs = zip(value[::2], value[1::2])
    else:
        pairs = (value or {}).items()
    return {uuid_for(key): item for key, item in pairs if isinstance(item, dict)}


def _read_markers(markers, clips, *, inserted_sources=None):
    result, seen = [], set()
    for n, marker in enumerate(markers):
        key = uuid_for(marker.get("id") or f"marker-{n}")
        if key in seen:
            continue
        seen.add(key)
        stamp = number(marker.get("sourceTime"), -1)
        if stamp < 0:
            continue
        inserted = marker.get("insertedSourceID")
        source = uuid_for(inserted or marker.get("sourceID") or PRIMARY)
        raw = read_marker(marker, key, n)
        if inserted and inserted_sources is not None:
            inserted_sources.setdefault(source, []).append(raw)
        for clip in clips:
            if bool(inserted) != bool(clip.get("inserted_id")):
                continue
            if source != (clip.get("inserted_id") or clip.get("source_id", PRIMARY)):
                continue
            rate = clip.get("native_rate") or clip["speed"] or 1
            origin = clip.get("native_in", clip["in"])
            local = (stamp - origin) / rate
            if not 0 <= local < clip["duration"]:
                continue
            result.append(dict(raw, id=uuid_for(f"{key}-{clip['id']}"), source_marker_id=key,
                               start=clip["start"] + local))
    return result


def _camera_aspect(pkg, media):
    if media.get("camera"):
        try:
            info = pkg.info(media["camera"])
            return info["width"] / max(1., info["height"])
        except (OSError, ValueError):
            pkg.warn(f"相机素材无法读取 {Path(media['camera']).name}")
            media.pop("camera", None)
    return 16/9


def _load(pkg, data):
    version = data.get("version", 0)
    if not isinstance(version, int) or not 23 <= version <= VERSION:
        raise ValueError("项目版本不兼容。支持原版 23 至 28 及 DogSC Windows 工程。")
    tl = data.get("timeline") or {}
    canvas = data.get("canvas") or {}
    capture = data.get("capture") or {}
    settings = data.get("exportSettings") or {}
    manifest = _default_files(pkg, data.get("media"), capture.get("source"))
    main = _load_media(pkg, manifest, capture.get("source"))
    # RecordingSource.captureFrameRate(for:) follows the active source, even
    # when the export settings specify a different constant output rate.
    rate = number(capture.get("captureFrameRate"))
    if rate in RATES:
        main["capture_fps"] = int(rate)
    sources = {PRIMARY: (main, {"crop": canvas.get("crop")})}
    for source in data.get("additionalSources") or ():
        key = uuid_for(source["id"])
        if key in sources:
            raise ValueError("工程中存在重复的原始录制标识。")
        config = source.get("capture") or {}
        media = _load_media(pkg, source["media"], config.get("source"))
        source_rate = number(config.get("captureFrameRate"), rate)
        if source_rate in RATES:
            media["capture_fps"] = int(source_rate)
        sources[key] = (media, source)
    sequence = tl.get("sourceSequence") or {}
    mode = sequence.get("kind", "fullRecording")
    if mode not in ("fullRecording", "edited"):
        raise ValueError(f"不支持的原版时间线类型 {mode}")
    segments = [{"id": FULL_SEGMENT}] if mode == "fullRecording" else sequence.get("segments")
    if not segments:
        raise ValueError("此工程没有主画面。")
    overrides = _overrides(tl.get("primarySegmentAudioOverrides"))
    specs = []
    for segment in segments:
        source_id = uuid_for(segment.get("sourceID") or PRIMARY)
        inserted = segment.get("media") or {}
        if inserted:
            image = pkg.asset(inserted.get("imagePath"))
            path = image or pkg.asset(inserted.get("path"), required=True)
            media = dict(path=path, inserted_name=str(inserted.get("name") or Path(path).stem),
                         uses_frame_style=bool(inserted.get("usesFrameStyle")))
            source = {}
            if inserted.get("motionPath"):
                # InsertedMedia.path is only an AVFoundation clock. Leave path
                # empty for the host's HTML pre-renderer until pixels exist.
                motion = dict(w=1.)
                if read_motion(pkg, inserted, motion, inserted["motionPath"]):
                    motion.pop("w", None)
                    motion.pop("h", None)
                    media.update(motion)
            elif image:
                media["inserted_image"] = True
        else:
            if source_id not in sources:
                raise ValueError("工程引用不存在的录制源。")
            media, source = sources[source_id]
            if not media.get("path"):
                raise FileNotFoundError(f"找不到源视频 {source.get('name') or source_id}")
            path = media["path"]
        info = pkg.info(path)
        if inserted:
            info = info | {"duration": number(inserted.get("fileDuration"), info["duration"], 0.)}
        if info["kind"] == "audio":
            raise ValueError(f"主画面素材中没有图像 {Path(path).name}")
        specs.append((segment, source_id, source, media, info))
    base = pkg.info(main["path"]) if main.get("path") else specs[0][-1]
    w, h = dimensions(canvas, settings, base["width"], base["height"])
    global_style = read_style(data, pkg, w, h, camera_aspect=_camera_aspect(pkg, main))
    clips = []
    for index, (segment, source_id, source, media, info) in enumerate(specs):
        inserted = segment.get("media") or {}
        raw_start = number(segment.get("sourceStart"), 0, 0)
        raw_length = number(segment.get("sourceDuration"), info["duration"] - raw_start)
        raw_rate = number(segment.get("playbackRate"), 1, .01, 100)
        if raw_length <= 0:
            raise ValueError(f"第 {index+1} 个主轨片段没有有效时长。")
        key = uuid_for(segment.get("id") or f"segment-{index}")
        local = {}
        aspect = _camera_aspect(pkg, media)
        if source.get("cameraAppearance"):
            local.update(camera_style(source["cameraAppearance"], w, h, aspect))
        if source.get("cameraContentCrop"):
            local["camera_crop"] = crop(source["cameraContentCrop"])
        if source.get("screenAppearance"):
            local.update(card_style(source["screenAppearance"]))
        scene = segment.get("sceneStyle")
        if inserted:
            if not inserted.get("usesFrameStyle"):
                local.update(FLAT)
            elif inserted.get("screenAppearance"):
                local.update(card_style(inserted["screenAppearance"]))
        if scene:
            local.update(read_style(scene, pkg, w, h, scene=True, camera_aspect=aspect))
            # usesFrameStyle changes presentation without discarding the
            # previously edited scene. Keep placement live in full-screen.
            if inserted and not inserted.get("usesFrameStyle") and not inserted.get("imagePath"):
                frame = {k:local[k] for k in FLAT if k not in ("x","y","scale") and k in local}
                if any(value!=FLAT[k] for k,value in frame.items()):
                    media["frame_overrides"] = frame
                local.update({k:FLAT[k] for k in frame})
        mix = overrides.get(key) or {}
        for field, setting in AUDIO.items():
            if field in mix:
                local[setting] = mix[field]
        raw_crop = segment.get("crop")
        if raw_crop is None:
            raw_crop = source.get("crop")
        fields = deepcopy(media)
        fields.update(read_attachment(pkg, mix.get("videoAudio")))
        # RecorderCore.TransferableVisualClip is an associated-value enum.
        # Its dormant appearance is reactivated if this insert is lifted again.
        if isinstance(origin:=inserted.get("overlayOrigin"),dict):
            for enum,track_key in (("sticker","stickerClips"),("video","videoClips"),
                                   ("animation","animationClips")):
                payload=origin.get(enum)
                value=payload.get("_0") if isinstance(payload,dict) else None
                if isinstance(value,dict):
                    saved=read_effects({track_key:[value]},pkg,w,h)
                    if saved:
                        saved[0].pop("main_origin",None)
                        fields["overlay_origin"]=saved[0]
                    break
        if inserted.get("transferSound") or inserted.get("soundPath"):
            sound = read_sound(pkg, inserted.get("transferSound") or {"path": inserted["soundPath"]})
            if sound:
                fields["soundtrack"] = sound
        path = fields.pop("path")
        still = bool(inserted.get("stillRole") or info["kind"] == "image")
        blank = inserted.get("stillRole") == "overlayTail"
        if blank:
            path = ""
        clip = new_clip(path, raw_length / raw_rate, id=key, source_duration=info["duration"],
                        speed=0. if still else raw_rate, has_audio=info["has_audio"] and not still,
                        source_id=source_id, crop=crop(raw_crop), style=local, **fields)
        if segment.get("mediaRotation"):
            from .rotation import normalized
            clip["media_rotation"] = normalized(segment["mediaRotation"])
        if segment.get("crop") is not None:
            clip["crop_override"] = True
        clip["in"] = 0. if still else raw_start
        if inserted:
            clip["inserted_id"] = uuid_for(inserted.get("markerOriginID") or key)
            if inserted.get("stillRole") == "freeze":
                clip.update(is_freeze=True,freeze_baked=True)
            if blank:
                clip["overlay_tail"] = True
            if inserted.get("sourceAspectRatio"):
                clip.update(source_width=info.get("width"),source_height=info.get("height"))
            if still:
                clip.update(native_in=raw_start, native_rate=raw_rate)
        clips.append(clip)
    fps = number(settings.get("frameRate"), number(capture.get("captureFrameRate"), base["fps"]), 1., 480.)
    effects = read_effects(tl, pkg, w, h)
    title = data.get("title") or pkg.folder.stem
    recording_markers = data.get("recordingMarkers") or ()
    # A project consisting solely of inserted stills or HTML needs an AV
    # timing file in its main manifest. It is not a source-bin recording.
    first = segments[0].get("media") or {}
    if (all(seg.get("media") for seg in segments)
            and (first.get("stillRole") or first.get("motionPath") or first.get("imagePath"))
            and first.get("path") == manifest.get("screen", {}).get("relativePath")):
        sources.pop(PRIMARY, None)
    recordings = read_library(pkg, sources, recording_markers, title)
    doc = new_project(str(title), clips, w, h, fps, effects=effects, style=global_style,
                      ratio=canvas.get("aspectRatio", "适应"), recordings=recordings,
                      custom_ratio=list(custom_ratio(canvas.get("customAspectRatio"))),
                      **read_catalog(pkg, tl, recordings),
                      **read_tracks(tl))
    if "capture_fps" in main:
        doc["capture_fps"] = main["capture_fps"]
    inserted_sources = {}
    doc["markers"] = _read_markers(recording_markers, doc["clips"], inserted_sources=inserted_sources)
    if inserted_sources:
        doc["inserted_markers"] = inserted_sources
    if settings:
        doc["export_settings"] = dict(
            codec="hevc" if settings.get("videoCodec") == "hevc" else "h264",
            side=next((key for key, value in SIDES.items() if value == settings.get("resolution")), 0),
            quality=next((key for key, value in QUALITIES.items() if value == settings.get("quality")), "high"),
            fps=int(fps) if fps in RATES else 0)
    read_keyboard(doc, tl)
    layout(doc)
    return doc, pkg.warnings


def load_mac(file: Path, data: dict) -> tuple[dict, list[str]]:
    """Open a native package without writing into it or executing its assets."""
    path = Path(file)
    try:
        if data.get("awaitingFirstImport") is True and data.get("media") is None:
            from studio.projects import empty_document
            if data.get("version") != VERSION or not isinstance(data.get("timeline"), dict):
                raise ValueError("工程规格无效。")
            return empty_document(data["title"], data["canvas"]["aspectRatio"],
                                  data["exportSettings"]["frameRate"]), []
        return _load(Package(path if path.is_dir() else path.parent), data)
    except (KeyError, IndexError, AttributeError, TypeError, OverflowError) as exc:
        raise ValueError(f"原版工程的字段无效或缺失 {exc}") from exc


def _write_markers(doc, segments):
    markers = []
    by_clip = {c["id"]: s for c, s in zip(doc["clips"], segments)}
    for index, m in enumerate(doc.get("markers", [])):
        stamp = number(m.get("start"), 0, 0)
        c = clip_at(doc, stamp)
        if not c:
            continue
        seg = by_clip[c["id"]]
        rate = seg["playbackRate"]
        local = max(0., min(c["duration"] - 1e-8, stamp - c["start"]))
        marker = write_marker(m, m.get("source_marker_id") or m.get("id") or f"marker-{index}",
                              seg["sourceStart"] + local * rate)
        if seg.get("media"):
            marker["insertedSourceID"] = seg["media"].get("markerOriginID") or seg["id"]
        elif seg.get("sourceID"):
            marker["sourceID"] = seg["sourceID"]
        markers.append(marker)
    for source, items in doc.get("inserted_markers", {}).items():
        for item in items:
            marker = write_marker(item, item["id"], item["start"])
            marker["insertedSourceID"] = uuid_for(source)
            markers.append(marker)
    return markers


def _sound_for_segment(clip, seg, style, tl, global_mix):
    """The Mac screen source contains system audio. Preserve a separate Windows
    recording using native timed audio clips and suppress any embedded duplicate.
    """
    muted = bool(clip.get("muted"))
    gain = number(clip.get("volume"), 1, 0, 3) * number(style["volume"], 1, 0, 3)
    system_gain, mic_gain = gain * style["system_volume"], gain * style["mic_volume"]
    system_muted = muted or style["system_muted"]
    mic_muted = muted or style["mic_muted"]
    linked = write_attachment(clip)
    if linked:
        mix = dict(systemVolume=unit(system_gain), microphoneVolume=unit(mic_gain),
                   isSystemMuted=bool(system_muted), isMicrophoneMuted=bool(mic_muted), videoAudio=linked)
        tl["primarySegmentAudioOverrides"].extend([seg["id"], mix])
        return
    if sound := write_sound(clip):
        if seg.get("media"):
            seg["media"].update(soundPath=sound["path"], transferSound=sound)
        else:
            tl["audioClips"].append(audio_clip(
                f"soundtrack:{seg['id']}", sound["path"], clip["start"], clip["duration"],
                seg["sourceStart"], seg["playbackRate"], sound["volume"]*style["volume"]*style["system_volume"],
                muted=system_muted, fade_in=sound["fadeIn"], fade_out=sound["fadeOut"], kind="effect"))
            system_muted = mic_muted = True
    for role, volume, quiet in (("system_audio", system_gain, system_muted), ("camera", gain * style["camera_volume"], muted)):
        path = clip.get(role)
        if not path or (role == "camera" and (path == clip.get("path") or not volume)):
            continue
        speed = seg["playbackRate"]
        start = seg["sourceStart"] + number((clip.get("offsets") or {}).get(role))
        delay = max(0., -start / speed)
        duration = clip["duration"] - delay
        if duration > 1e-7:
            tl["audioClips"].append(audio_clip(f"{role}:{seg['id']}", path,
                                    clip["start"] + delay, duration, max(0., start), speed, volume,
                                    muted=quiet, kind="effect", lane=1))
        if role == "system_audio":
            system_muted = True
    mix = dict(systemVolume=unit(system_gain), microphoneVolume=unit(mic_gain),
               isSystemMuted=bool(system_muted), isMicrophoneMuted=bool(mic_muted))
    changed = {k: v for k, v in mix.items() if global_mix[k] != v}
    if changed:
        tl["primarySegmentAudioOverrides"].extend([seg["id"], changed])


def _insert_appearance(clip, seg, style, resources):
    media=seg["media"]
    origin=clip.get("overlay_origin")
    if isinstance(origin,dict) and origin.get("type") in ("text","image","video","motion"):
        held=write_effects({"effects":[origin]},resources)
        for enum,track_key in (("sticker","stickerClips"),("video","videoClips"),
                               ("animation","animationClips")):
            if held[track_key]:
                media["overlayOrigin"]={enum:{"_0":held[track_key][0]}}
                break
    if clip.get("crop_override") or crop(clip.get("crop")) != [0., 0., 1., 1.]:
        seg["crop"] = native_crop(clip.get("crop"))
    fields = set(clip.get("style") or {}) - set(AUDIO.values()) - {"volume", "camera_volume"}
    if not media["usesFrameStyle"]:
        fields -= {k for k,v in FLAT.items() if style.get(k) == v}
        if retained:=clip.get("frame_overrides"):
            style = style | {k:v for k,v in retained.items() if k in FLAT and k not in ("x","y","scale")}
            fields.update(retained)
    if media["usesFrameStyle"] or fields:
        scene = native_style(style, resources, scene=True)
        if media["usesFrameStyle"]:
            media["screenAppearance"] = scene["canvas"]
        if fields:
            seg["sceneStyle"] = scene


def _insert(clip, key, style, duration, speed, resources):
    """Keep editable inserts on their original clock, including split markers."""
    path = relative(clip.get("path"))
    motion = relative(clip.get("html_path") or clip.get("source_html"))
    still = bool(clip.get("inserted_image"))
    if still:
        speed = number(clip.get("native_rate"), 1., .01, 100)
    start = number(clip.get("native_in") if still else clip.get("in"), 0, 0)
    full = max(start + duration * speed, number(clip.get("source_duration")),
               number(clip.get("html_duration")))
    uses_style = clip.get("uses_frame_style")
    if uses_style is None:
        uses_style = any(style.get(k) != v for k, v in FLAT.items())
    media = dict(path=resources.clock(full) if motion or still else path, fileDuration=full,
                 name=str(clip.get("inserted_name") or clip.get("html_name") or Path(motion or path).stem),
                 usesFrameStyle=bool(uses_style), markerOriginID=uuid_for(clip.get("inserted_id") or key))
    if motion:
        if clip.get("title_scene_id"):
            media["titleSceneID"] = clip["title_scene_id"]
        media.update(motionPath=motion, properties=_motion_properties(clip.get("properties")),
                     elementEdits=element_edits(clip.get("elementEdits"), resources=resources))
        if path:
            media["windowsPreviewPath"] = path
        if placement := slot(clip.get("cameraSlot")):
            media["cameraSlot"] = placement
    elif still:
        media["imagePath"] = path
    if clip.get("source_width") and clip.get("source_height"):
        media["sourceAspectRatio"] = clip["source_width"]/clip["source_height"]
    seg = dict(id=key, sourceStart=start, sourceDuration=duration*speed, playbackRate=speed, media=media)
    _insert_appearance(clip,seg,style,resources)
    return seg


def _build(doc, resources):
    clips = doc.get("clips", [])
    if not clips and not doc.get("awaiting_first_import"):
        raise ValueError("保存工程前请先添加主画面。")
    resources.check()
    fps = number(doc.get("fps"), 30, 1, 480)
    date = doc.get("created_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    draft = doc.get("export_settings") or {}
    rate = number(draft.get("fps") or fps, fps)
    settings = dict(frameRate=min(RATES, key=lambda r: abs(r - rate)),
                    resolution=SIDES.get(draft.get("side"), resolution(*resources.size, resources.ratio)),
                    videoCodec="hevc" if draft.get("codec", doc.get("codec")) in ("hevc", "av1") else "h264",
                    quality=QUALITIES.get(draft.get("quality", doc.get("quality")), "high"))
    graph = native_style(resolved_style(doc), resources)
    tl = write_effects(doc, resources)
    tl.update(write_keyboard(doc, resources))
    tl.update(write_tracks(doc))
    tl.update(primarySegmentAudioOverrides=[])
    if not clips:
        graph.update(version=VERSION, title=doc["title"], createdAt=date,
                     awaitingFirstImport=True, timeline=tl, exportSettings=settings,
                     capture=dict(captureFrameRate=int(fps), recordsSystemAudio=False,
                                  recordsCamera=False, recordsMicrophone=False))
        return graph
    segments = []
    capture_rate = number(doc.get("capture_fps"), fps)
    sources = RecordingPool(graph, doc, min(RATES, key=lambda r: abs(r - capture_rate)), _manifest)
    for index, clip in enumerate(clips):
        resources.check()
        key = uuid_for(clip.get("id") or f"clip-{index}")
        speed = number(clip.get("speed"), 1, 0, 100)
        duration = number(clip.get("duration"))
        if duration <= 0:
            raise ValueError(f"第 {index+1} 个片段时长无效。")
        style = resolved_style(doc, clip)
        path = relative(clip.get("path"))
        still = not path or speed == 0 or kind(path) == "image"
        if clip.get("inserted_image") or (speed and (
                clip.get("html_path") or clip.get("source_html") or (path and clip.get("inserted_id")))):
            seg = _insert(clip, key, style, duration, speed, resources)
            _sound_for_segment(clip, seg, style, tl, graph["audio"])
        elif still:
            movie = path if path and clip.get("freeze_baked") else resources.still(clip, black=not path)
            media = dict(path=movie, fileDuration=1., name="定格" if path else "黑场",
                         stillRole="freeze" if path else "overlayTail", usesFrameStyle=bool(clip.get("uses_frame_style")),
                         sourceAspectRatio=resources.size[0] / resources.size[1])
            rate=number(clip.get("native_rate"),1.,.01,100.)
            seg = dict(id=key, sourceStart=number(clip.get("native_in"),0.,0.), sourceDuration=duration*rate, playbackRate=rate, media=media)
            if clip.get("inserted_id"):
                media["markerOriginID"]=uuid_for(clip["inserted_id"])
            if clip.get("freeze_baked") or media["usesFrameStyle"]:
                _insert_appearance(clip,seg,style,resources)
        else:
            source_id = sources.for_clip(clip, style)
            seg = dict(id=key, sourceStart=number(clip.get("in"), 0, 0),
                       sourceDuration=duration * speed, playbackRate=speed)
            if source_id != PRIMARY:
                seg["sourceID"] = source_id
            if clip.get("crop_override") or (clip.get("crop") is not None and crop(clip["crop"]) != sources.crops[source_id]):
                seg["crop"] = native_crop(clip.get("crop"))
            if clip.get("style") and set(clip["style"]) - set(AUDIO.values()) - {"volume", "camera_volume"}:
                seg["sceneStyle"] = native_style(style, resources, scene=True)
            _sound_for_segment(clip, seg, style, tl, graph["audio"])
        if clip.get("media_rotation"):
            from .rotation import normalized
            seg["mediaRotation"] = normalized(clip["media_rotation"])
        segments.append(seg)
    sources.finish()
    tl.update(write_catalog(doc, sources, date))
    if not sources.crops:
        # A clock is required by RecorderProject even when every occurrence is inserted.
        graph.update(media=dict(screen=dict(relativePath=segments[0]["media"]["path"])),
                     capture=dict(captureFrameRate=sources.fps, recordsSystemAudio=False))
    tl["sourceSequence"] = dict(kind="edited", segments=segments)
    graph.update(version=VERSION, title=str(doc.get("title") or "未命名录制"), createdAt=date,
                 exportSettings=settings, timeline=tl, additionalSources=sources.additional,
                 recordingMarkers=sources.markers(_write_markers(doc, segments)))
    resources.check()
    return graph


def build_mac(portable: dict, *, folder: Path | None = None, staged: list | None = None, cancel=None,
              linked: dict[str, Path] | None = None) -> dict:
    """Build a native v28 projection from a project whose paths are already relative.

    With no folder, this computes structure only. A real package save must pass
    its staging directory, so held frames and title artwork can be materialized.
    """
    resources = Resources(portable, folder, staged, cancel, linked)
    try:
        return _build(portable, resources)
    except BaseException:
        if staged is None:
            for path in resources.staged:
                path.unlink(missing_ok=True)
        raise
