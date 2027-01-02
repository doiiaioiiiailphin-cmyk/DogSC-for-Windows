"""Conversions for timed effects. Windows durations include the outgoing transition."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF

from engine.geometry import Layout, OPPOSITE
from engine.style import resolved_style
from engine.typography import card_fields
from engine.video_layout import original_aspect as video_aspect, corner as video_corner, legacy_threshold
from studio.media import probe

from .common import number, position, relative, rgb, unit, uuid_for
from .attachments import audio_clip, read_attachment, read_origin, read_sound, write_attachment, write_sound
from .motion import element_edits, read_motion, slot
from .optics import CURVE, control_points, read_lens, write_lens
from .styles import inverse, native_style, read_style, card_style

PACE = {"hold": "定格聚焦", "push": "缓缓推进", "pull": "缓缓拉远"}
MASK = {"rectangle": "矩形", "rounded": "圆角矩形", "circle": "圆形"}
CAMERA = {"behind": "videoInFront", "inset": "pictureInPicture", "hidden": "hidden", "original": "original",
          "automatic":"automatic"}
ANIMATION = {key: key for key in ("none", "fade", "pop", *OPPOSITE)} | {"rise": "slideUp"}
SUB_ANIMATIONS = ("none", "fade", "rise", "pop", "typewriter")
SUB_FONTS = ("system", "rounded", "serif", "mono")
TRACKS = ("zoomClips", "screenMotionClips", "mosaicClips", "stickerClips", "animationClips",
          "audioClips", "videoClips", "subtitleCues")


def timing(start, duration):
    return dict(startTime=max(0., start), duration=duration)


def _source_box(fx, resources):
    """Native mosaics follow media. Invert a Windows canvas mask at its midpoint."""
    w, h = number(fx.get("w"), .28, .01, 1), number(fx.get("h"), .22, .01, 1)
    x, y = number(fx.get("x"), .5) - w/2, number(fx.get("y"), .5) - h/2
    if fx.get("space") != "source":
        width, height = resources.size
        t = fx["start"] + fx["duration"] * .5
        clips = resources.doc.get("clips", [])
        item = next((c for c in clips if c["start"] <= t < c["start"] + c["duration"]), None)
        if item and item.get("path") and item.get("speed", 1) > 0:
            sw, sh = width, height
            if resources.folder:
                info = probe(resources.source_path(item["path"]))
                sw, sh = info["width"], info["height"]
            style = resolved_style(resources.doc, item)
            layout = Layout.create(sw, sh, item, style, width, height)
            pose = layout.pose(resources.doc.get("effects", ()), style, t)
            inverse_transform, ok = layout.source_transform(pose).inverted()
            if ok:
                scene = QRectF(x * width, y * height, w * width, h * height)
                source = inverse_transform.mapRect(scene)
                x, y, w, h = source.getRect()
    w, h = number(w, .28, .01, 1), number(h, .22, .01, 1)
    return dict(x=number(x, 0, 0, 1-w), y=number(y, 0, 0, 1-h), width=w, height=h)


def _add_motion(tl, items, kind):
    # The native editor rejects overlap on a single movement lane. A later
    # edit takes priority, matching the compositor's last active pose.
    ordered = sorted((e for e in items if e["type"] == kind), key=lambda e: e["start"])
    for i, fx in enumerate(ordered):
        start = fx["start"]
        duration = fx["duration"]
        if i + 1 < len(ordered):
            duration = min(duration, ordered[i + 1]["start"] - start)
        if duration < 1e-7:
            continue
        enter = number(fx.get("transition"), .6 if kind == "zoom" else .5, 0, 5)
        leave = number(fx.get("exit_transition"), enter, 0, 5)
        requested_enter,requested_leave = enter,leave
        pace = fx.get("pace", "hold")
        if pace == "pull" and kind == "zoom":
            leave = 0.
        elif "exit_transition" in fx:
            # An explicit return follows the authored end. A neighbour can
            # make it dormant without shortening the visible hold.
            body = min(duration,max(1e-7,fx["duration"]-leave))
            leave = max(0.,duration-body)
            # ZoomTransitionResolution fits the evaluated entrance. The
            # authored duration survives a split inside that entrance.
            if kind != "zoom":
                enter = min(enter, body)
        elif enter + leave > duration:
            ratio = duration / (enter + leave)
            enter, leave = enter * ratio, leave * ratio
        body = max(1e-7, duration - leave)
        leave = max(0., duration - body)
        curve = CURVE.get(fx.get("easing"), CURVE["smooth"])
        item = dict(id=fx["id"], origin="automatic" if fx.get("automatic") else "manual")
        clock = {"enterProgressOffset" if kind == "zoom" else "leadInProgressOffset": unit(fx.get("enter_progress")),
                 "exitProgressOffset" if kind == "zoom" else "returnProgressOffset": unit(fx.get("exit_progress"))}
        if fx.get("custom_curve") or fx.get("easing") == "custom":
            clock["customCurve"] = control_points(fx.get("custom_curve"))
        if fx.get("group_id"):
            item["movementGroupID" if kind == "zoom" else "groupID"] = uuid_for(fx["group_id"])
        before="preferredEnterDuration" if kind=="zoom" else "preferredLeadInDuration"
        after="preferredExitDuration" if kind=="zoom" else "preferredReturnDuration"
        for field,key in (("preferred_enter",before),("preferred_exit",after)):
            if fx.get(field) is not None:clock[key]=number(fx[field],0.,0.,5.)
        if "exit_transition" in fx:
            if requested_enter>enter+1e-8:clock.setdefault(before,requested_enter)
            if requested_leave>leave+1e-8 and pace!="pull":clock.setdefault(after,requested_leave)
        if fx.get("lens"):
            local=write_lens(fx["lens"])
            if fx.get("texture_override") and local["overrides"]&16:
                item["textureOverride"]=dict(style=local.pop("texture"),strength=local.pop("textureStrength"),
                    scanlineStrength=local.pop("scanlineStrength"))
                local["overrides"]&=~16
            if local["overrides"]:
                if fx.get("legacy_lens") and local["overrides"]==31:
                    local.pop("overrides")
                item["lensOverride"]=local
        if kind == "zoom":
            item.update(clock)
            item.update(startTime=start, endTime=start + body, scale=number(fx.get("scale"), 2, 1, 6),
                        focus=position(fx), enterDuration=enter, exitDuration=leave, easing=curve,
                        paceMode=PACE.get(pace, PACE["hold"]), transitionIntentVersion=int(number(fx.get("intent_version"),1,0,1)),
                        target="overlayVideo" if fx.get("target") == "video" else "recording")
            tl["zoomClips"].append(item)
        else:
            target = dict(position=position(fx), scale=number(fx.get("scale"), 1, .05, 8),
                          rotationX=number(fx.get("pitch"), 0, -75, 75),
                          rotationY=number(fx.get("yaw"), -18, -75, 75),
                          rotationZ=number(fx.get("roll"), 0, -180, 180),
                          perspective=number(fx.get("perspective"), .65, 0, 2))
            item.update(timing=timing(start, body) | dict(leadInDuration=enter, returnDuration=leave, easing=curve) | clock,
                        target=target, paceMode=PACE["push"] if pace == "push" else PACE["hold"])
            if fx.get("dynamic_tilt"):item["dynamicTilt"]=True
            if isinstance(fx.get("follow_reference"),dict):item["followReference"]=position(fx["follow_reference"])
            if fx.get("screen_entrance") in ("下方","左侧","右侧","上方"):item["entrance"]=fx["screen_entrance"]
            tl["screenMotionClips"].append(item)


def _subtitle(fx):
    movement = fx.get("animation")
    s = dict(fontScale=number(fx.get("size"), 32.4, 1, 540) / 1080,
             bottomMargin=1-unit(fx.get("y"), .95), textColor=rgb(fx.get("color")),
             backgroundOpacity=unit(fx.get("box"), 1), showsSecondary=bool(fx.get("second_visible", True)),
             bold=bool(fx.get("bold", True)),
             font=fx.get("font_design") if fx.get("font_design") in SUB_FONTS else "system",
             entrance=movement if movement in SUB_ANIMATIONS else "none")
    if fx.get("font"):
        s["fontFamily"] = str(fx["font"])
    item = dict(text=str(fx.get("text") or ""), styleOverride=s)
    if fx.get("second"):
        item["secondaryText"] = str(fx["second"])
    return item


def _sticker(fx, resources):
    animation = ANIMATION.get(fx.get("animation"), "none")
    fade = number(fx.get("enter_duration", fx.get("fade_in")),
                  min(.35, fx["duration"] * .4) if animation != "none" else 0, 0, 5)
    leave = number(fx.get("exit_duration", fx.get("fade_out")), 0, 0, 5)
    if animation == "none" and fade and "enter_duration" not in fx:
        animation = "fade"
    item = dict(rotationDegrees=number(fx.get("rotation"), 0, -1080, 1080),
                cornerRadius=number(fx.get("radius"), 0, 0, 500),
                borderWidth=number(fx.get("border"), 0, 0, 60), borderColor=rgb(fx.get("border_color")),
                shadowOpacity=unit(fx.get("shadow")), shadowRadius=number(fx.get("shadow_radius"), 0, 0, 160),
                shadowOffsetX=number(fx.get("shadow_x")), shadowOffsetY=number(fx.get("shadow_y")),
                animation=animation,
                animationCurve=fx.get("animation_curve") if fx.get("animation_curve") in ("smooth", "gentle") else "swift",
                enterDuration=fade, exitDuration=leave, backdropBlur=number(fx.get("backdrop_blur"), 0, 0, 96),
                backdropBlurIncludesCamera=bool(fx.get("blur_camera")),
                hidesCamera=bool(fx.get("hide_camera")), hidesScreen=bool(fx.get("hide_screen")))
    # A native nil exit is a live link to the entrance, not its current
    # resolved value. Older Windows fades predate independent durations.
    if fx.get("exit_animation") in ANIMATION:
        item["exitAnimation"] = ANIMATION[fx["exit_animation"]]
    elif "enter_duration" not in fx and leave:
        item["exitAnimation"] = OPPOSITE.get(animation, animation)
    if fx["type"] == "image" and (fx.get("design") or {}).get("motion"):
        item["design"] = fx["design"]
        item["relativePath"] = resources.ink(fx)
        item["playbackRate"] = number(fx.get("speed"), 1, .01, 100)
    elif fx["type"] == "image":
        item["relativePath"] = relative(fx.get("path"))
    else:
        item["relativePath"], item["titleCard"] = resources.title(fx)
    return item


def _motion_properties(values):
    """Swift's synthesized associated-value enums wrap their payload in '_0'."""
    properties = {}
    for name, value in (values or {}).items():
        if isinstance(value, bool):
            tag = "boolean"
        elif isinstance(value, (int, float)):
            value = number(value)
            tag = "number"
        elif isinstance(value, str):
            tag = "color" if value.startswith("#") and rgb(value, "") else "string"
        else:
            continue
        properties[str(name)] = {tag: {"_0": value}}
    return properties


def write_effects(doc, resources):
    tl = {k: [] for k in TRACKS}
    items = []
    for index, e in enumerate(doc.get("effects", ())):
        if e.get("hidden") or not e.get("enabled", True):
            continue
        start = number(e.get("start"), 0, 0)
        duration = number(e.get("duration"), 0, 0)
        if duration > 0:
            items.append(e | dict(start=start, duration=duration, id=uuid_for(e.get("id") or f"effect-{index}")))
    _add_motion(tl, items, "zoom")
    _add_motion(tl, items, "tilt")
    w, h = resources.size
    for index, fx in enumerate(items):
        resources.check()
        kind = fx["type"]
        item = dict(id=fx["id"], timing=timing(fx["start"], fx["duration"]))
        if kind in ("zoom", "tilt") or (kind == "key" and fx.get("activity")):
            continue
        if kind in ("blur", "spotlight"):
            transition = fx.get("transition_style")
            authored = transition in ("none", "smooth", "linear")
            left, right = (number(fx.get(k), .3 if authored else 0, 0, 5) for k in ("fade_in", "fade_out"))
            shape = fx.get("shape", "rounded")
            radius = 0. if shape == "rectangle" else .5 if shape == "circle" else number(fx.get("roundness"), .08, 0, .5)
            item.update(sourceRect=_source_box(fx, resources), cornerRadius=radius, style=kind,
                        intensity=unit(number(fx.get("radius"), 22) / 40),
                        spotlightDimming=number(fx.get("opacity" if kind == "spotlight" else "dim"), .22, 0, .75),
                        transitionStyle=transition if authored else ("smooth" if left or right else "none"),
                        transitionInDuration=left, transitionOutDuration=right)
            tl["mosaicClips"].append(item)
            continue
        if kind == "subtitle":
            item.update(_subtitle(fx))
            tl["subtitleCues"].append(item)
            continue
        source = number(fx.get("in"), 0, 0)
        speed = number(fx.get("speed"), 1, .01, 100)
        path = relative(fx.get("path"))
        if kind == "audio" and path:
            tl["audioClips"].append(audio_clip(fx["id"], path, fx["start"], fx["duration"], source,
                                                speed, fx.get("volume", 1), muted=fx.get("muted"),
                                                fade_in=fx.get("fade_in"), fade_out=fx.get("fade_out"),
                                                lane=fx.get("lane"), kind=fx.get("audio_kind") or fx.get("kind", "music"),
                                                duck=fx.get("duck"), origin=fx.get("video_origin")))
            continue
        width = number(fx.get("w"), 1 if kind == "motion" else .32, .001 if kind=="video" else .02,
                       8. if kind=="video" else 1.5)
        item.update(position=position(fx), width=width, opacity=unit(fx.get("opacity"), 1),
                    layerIndex=int(number(fx.get("layer"), index, -1000000, 1000000)), playbackRate=speed)
        if isinstance(origin:=fx.get("main_origin"),dict):
            # VisualTrackTransfer.MainTrackVisualStyle travels with the overlay.
            # Rebuild references using this package's asset names.
            uses=bool(origin.get("uses_frame_style"))
            original=dict(usesFrameStyle=uses)
            if uses or origin.get("style"):
                scene=native_style(resolved_style(resources.doc,origin),resources,scene=True)
                if uses:
                    original["screenAppearance"]=scene["canvas"]
                if origin.get("style"):
                    original["sceneStyle"]=scene
            item["mainTrackStyle"]=original
        html = relative(fx.get("html_path") or fx.get("source_html")) if kind == "motion" else ""
        if html:
            item.update(sourcePath=html, timeOffset=source, properties=_motion_properties(fx.get("properties")),
                        elementEdits=element_edits(fx.get("elementEdits"), resources=resources))
            if placement := slot(fx.get("cameraSlot")):
                item["cameraSlot"] = placement
            if sound := write_sound(fx):
                item["soundtrack"] = sound
            for key in ("artboard", "stateMachine"):
                if isinstance(fx.get(key), str):
                    item[key] = fx[key]
            if path:
                item["windowsPreviewPath"] = path
            if fx.get("title_scene_id"):
                item["titleSceneID"] = fx["title_scene_id"]
            tl["animationClips"].append(item)
        elif kind in ("video", "motion") and path:
            item.update(sourcePath=path, sourceStart=source, aspect=video_aspect(fx,w/h) if kind=="video" else
                        number(fx.get("h"),1,.001,8)*h/(width*w),
                        volume=0. if fx.get("muted") or kind == "motion" else number(fx.get("volume"), 1, 0, 3),
                        maskShape=MASK.get(fx.get("shape"), MASK["rectangle"]),
                        maskCornerRadius=video_corner(fx,w/h),
                        contentPosition=position(fx, "focus_"), contentScale=number(fx.get("content_scale"), 1, 1, 4),
                        cameraMode=CAMERA.get(fx.get("camera_mode"), "original"),
                        isFreezeFrame=fx.get("speed") == 0)
            if item["isFreezeFrame"]:
                item.update(playbackRate=1.,volume=0.)
            if item["cameraMode"]=="automatic":
                minimum=fx.get("legacy_minimum_aspect",legacy_threshold(fx,w/h))
                item["legacyAutoCoverage"]={} if minimum is None else {"minimumCanvasAspect":minimum}
            if number(fx.get("source_duration"))>0:
                item["sourceFileEnd"]=number(fx["source_duration"])
            if fx.get("recording_id"):
                item["recordingSourceID"]=uuid_for(fx["recording_id"])
            if attachment := write_attachment(fx):
                item["videoAudio"] = attachment
            if fx.get("media_rotation"):
                from .rotation import normalized
                item["mediaRotation"] = normalized(fx["media_rotation"])
            tl["videoClips"].append(item)
        elif (kind == "image" and (path or fx.get("design"))) or (kind in ("text", "key", "motion") and fx.get("text")):
            item.update(_sticker(fx, resources))
            item["sourceStart"] = source
            tl["stickerClips"].append(item)
    if tl["subtitleCues"]:
        tl["subtitleStyle"] = tl["subtitleCues"][0]["styleOverride"].copy()
    return tl


def _read_motion(items, role):
    entries = sorted(items, key=lambda x: number((x.get("timing") or x).get("startTime")))
    for i, item in enumerate(entries):
        zoom = role == "zoom"
        window = item.get("timing") or item
        start = number(window.get("startTime"), 0, 0)
        body = number(window.get("endTime")) - start if zoom else number(window.get("duration"))
        if body < 0:
            continue
        pace = inverse(PACE, item.get("paceMode"), "hold")
        enter = number(window.get("enterDuration" if zoom else "leadInDuration"), .55, 0, 5)
        leave = number(window.get("exitDuration" if zoom else "returnDuration"), .55 if zoom else 0, 0, 5)
        requested_leave = leave
        if pace == "pull":
            leave = 0.
        if i + 1 < len(entries):
            nxt = entries[i+1].get("timing") or entries[i+1]
            gap = number(nxt.get("startTime")) - start - body
            if abs(gap) <= 1/120:
                body = max(0., body + gap)
                leave = 0.
        target = {} if zoom else (item.get("target") or {})
        focus = (item.get("focus") if zoom else target.get("position")) or {}
        fx = dict(id=item.get("id"), type=role, start=start, duration=body + leave, transition=enter,
                  exit_transition=leave, pace=pace, easing=inverse(CURVE, window.get("easing"), "smooth"),
                  enter_progress=unit(window.get("enterProgressOffset" if zoom else "leadInProgressOffset")),
                  exit_progress=unit(window.get("exitProgressOffset" if zoom else "returnProgressOffset")),
                  automatic=item.get("origin") == "automatic", **position(focus))
        if window.get("customCurve"):
            fx["custom_curve"] = control_points(window["customCurve"])
        for field,tag in (("preferred_enter","preferredEnterDuration" if zoom else "preferredLeadInDuration"),
                          ("preferred_exit","preferredExitDuration" if zoom else "preferredReturnDuration")):
            if window.get(tag) is not None:fx[field]=number(window[tag],0.,0.,5.)
        if requested_leave>leave+1e-8 and pace!="pull":
            fx.setdefault("preferred_exit",requested_leave)
        group = item.get("movementGroupID" if zoom else "groupID")
        if group:
            fx["group_id"] = uuid_for(group)
        if item.get("lensOverride"):
            fx["lens"] = read_lens(item["lensOverride"])
            if item["lensOverride"].get("overrides") is None:
                fx["legacy_lens"]=True
        if item.get("textureOverride"):
            texture = item["textureOverride"]
            fx["texture_override"]=True
            fx.setdefault("lens", {}).update(texture=texture.get("style", "none"),
                                              texture_strength=unit(texture.get("strength"), .55),
                                              scanline=unit(texture.get("scanlineStrength"), .5))
        if zoom:
            fx.update(scale=number(item.get("scale"), 1.6, 1, 6))
            fx["intent_version"]=int(number(item.get("transitionIntentVersion"),0,0,1))
            if item.get("target") == "overlayVideo":
                fx["target"] = "video"
        else:
            if item.get("dynamicTilt"):fx["dynamic_tilt"]=True
            if item.get("followReference"):fx["follow_reference"]=position(item["followReference"])
            if item.get("entrance") in ("下方","左侧","右侧","上方"):fx["screen_entrance"]=item["entrance"]
            fx.update(pitch=number(target.get("rotationX")), yaw=number(target.get("rotationY")),
                      roll=number(target.get("rotationZ")), perspective=number(target.get("perspective"), .65, 0, 2),
                      scale=number(target.get("scale"), 1, .05, 8), fade_in=enter, fade_out=leave)
        yield fx


def _read_mask(item, e):
    rect = item.get("sourceRect") or {}
    w, h = number(rect.get("width"), .30, .01, 1), number(rect.get("height"), .22, .01, 1)
    radius = number(item.get("cornerRadius"), .08, 0, .5)
    e.update(x=number(rect.get("x"), .35, 0, 1-w) + w/2, y=number(rect.get("y"), .39, 0, 1-h) + h/2,
             w=w, h=h, radius=unit(item.get("intensity"), .55) * 40, space="source",
             roundness=radius, shape="rounded" if radius else "rectangle")
    e["dim"] = number(item.get("spotlightDimming"), .22, 0, .75)
    if item.get("style") == "spotlight":
        e.update(type="spotlight", opacity=e["dim"])
    default = "smooth" if e["type"] == "spotlight" else "none"
    transition = item.get("transitionStyle")
    e.update(transition_style=transition if transition in ("none", "smooth", "linear") else default,
             fade_in=number(item.get("transitionInDuration"), .3, 0, 5),
             fade_out=number(item.get("transitionOutDuration"), .3, 0, 5))


def _read_subtitle(tl, item, e):
    s = item.get("styleOverride") or tl.get("subtitleStyle") or {}
    e.update(text=str(item.get("text") or ""), second=str(item.get("secondaryText") or ""),
             second_visible=bool(s.get("showsSecondary", True)), size=number(s.get("fontScale"), .03, .001, .5)*1080,
             x=.5, y=1-unit(s.get("bottomMargin"), .05), anchor="bottom",
             w=.94, box=unit(s.get("backgroundOpacity"), 1), bold=bool(s.get("bold", True)),
             font=str(s.get("fontFamily") or ""), font_design=s.get("font", "system"),
             color=rgb(s.get("textColor")), animation=s.get("entrance", "none"))


def _read_visual(pkg, item, e, w, h):
    kind = e["type"]
    if isinstance(stored:=item.get("mainTrackStyle"),dict):
        style={}
        if stored.get("screenAppearance"):
            style.update(card_style(stored["screenAppearance"]))
        if stored.get("sceneStyle"):
            style.update(read_style(stored["sceneStyle"],pkg,w,h,scene=True))
        e["main_origin"]=dict(uses_frame_style=bool(stored.get("usesFrameStyle")),style=style)
    width = number(item.get("width"), .32, .001, 8)
    e.update(**position(item.get("position") or {}), w=width, opacity=unit(item.get("opacity"), 1),
             rotation=number(item.get("rotationDegrees")), layer=int(number(item.get("layerIndex"))))
    if kind == "image":
        transition = inverse(ANIMATION, item.get("animation"), "none")
        if item.get("exitAnimation") in ANIMATION:
            e["exit_animation"] = item["exitAnimation"]
        e.update(animation=transition, preserve_aspect=True, animation_curve=item.get("animationCurve", "swift"),
                 enter_duration=number(item.get("enterDuration")),
                 exit_duration=number(item.get("exitDuration")),
                 radius=number(item.get("cornerRadius")), border=number(item.get("borderWidth")),
                 border_color=rgb(item.get("borderColor")), shadow=unit(item.get("shadowOpacity")),
                 shadow_radius=number(item.get("shadowRadius")), shadow_x=number(item.get("shadowOffsetX")),
                 shadow_y=number(item.get("shadowOffsetY")), backdrop_blur=number(item.get("backdropBlur")),
                 blur_camera=bool(item.get("backdropBlurIncludesCamera")), hide_screen=bool(item.get("hidesScreen")),
                 hide_camera=bool(item.get("hidesCamera")))
        if (item.get("design") or {}).get("motion"):
            from engine.ink import is_ink
            if is_ink(item):
                e["design"] = item["design"]
                return True
        title = item.get("titleCard")
        if title:
            e.update(type="text", text=str(title.get("text") or ""), color=rgb(title.get("ink")),
                     face=title.get("face", "bold"), size=52)
            # Use the native raster until a change to the title itself. This
            # preserves Apple font metrics even on unrelated Windows machines.
            path = pkg.asset(item.get("relativePath"))
            if path:
                e.update(path=path, card_original=list(card_fields(e)))
            return True
    path = item.get("relativePath") or item.get("sourcePath")
    if kind == "motion" and (sound := read_sound(pkg, item.get("soundtrack"))):
        e["soundtrack"] = sound
    if kind == "motion" and Path(str(path)).suffix.lower() in (".riv", ".dmotion", ".html", ".htm", ".dmhtml"):
        return read_motion(pkg, item, e, path)
    path = pkg.asset(path)
    if not path:
        return False
    if kind == "video":
        if item.get("mediaRotation"):
            from .rotation import normalized
            e["media_rotation"] = normalized(item["mediaRotation"])
        e.update(read_attachment(pkg, item.get("videoAudio")))
        shape = inverse(MASK, item.get("maskShape"), "rectangle")
        source_aspect=number(item.get("aspect"),9/16,.001,100)
        turned = (e.get("media_rotation") or {}).get("quarterTurns", 0) % 2
        aspect = 1. if shape == "circle" else 1./source_aspect if turned else source_aspect
        focus = position(item.get("contentPosition") or {})
        e.update(shape=shape, camera_mode=inverse(CAMERA, item.get("cameraMode"), "original"),
                 fit="cover", video_aspect=source_aspect,preserve_aspect=True,
                 mask_radius=number(item.get("maskCornerRadius"),.12,0,.5),
                 volume=number(item.get("volume"), 1, 0, 3),
                 content_scale=number(item.get("contentScale"), 1, 1, 4),
                 focus_x=focus["x"], focus_y=focus["y"])
        if shape == "rounded":
            e["radius"] = e["mask_radius"] * width * w * min(1., aspect) * 1080 / min(w, h)
        if e["camera_mode"]=="automatic":
            legacy=item.get("legacyAutoCoverage")
            if isinstance(legacy,dict):
                minimum=legacy.get("minimumCanvasAspect")
                e["legacy_minimum_aspect"]=number(minimum) if isinstance(minimum,(float,int)) else None
            else:
                e["legacy_minimum_aspect"]=legacy_threshold(e,w/h)
        if number(item.get("sourceFileEnd"),0)>0:
            e["source_duration"]=number(item["sourceFileEnd"],0)
        if item.get("recordingSourceID"):
            e["recording_id"]=uuid_for(item["recordingSourceID"])
        if item.get("isFreezeFrame"):
            e.update(speed=0., muted=True, is_freeze=True,freeze_baked=True)
    else:
        try:
            info = pkg.info(path)
            aspect = info["height"] / max(info["width"], 1)
        except (OSError, ValueError):
            pkg.warn(f"无法读取叠加素材 {Path(path).name}")
            return False
    e.update(path=path, h=width * w * aspect / h)
    return True


def read_effects(tl, pkg, w, h):
    output = list(_read_motion(tl.get("zoomClips", []), "zoom"))
    output.extend(_read_motion(tl.get("screenMotionClips", []), "tilt"))
    for key, kind in (("mosaicClips", "blur"), ("subtitleCues", "subtitle"), ("stickerClips", "image"),
                      ("videoClips", "video"), ("audioClips", "audio"), ("animationClips", "motion")):
        for item in tl.get(key, []):
            window = item.get("timing") or item
            start = number(window.get("startTime"), 0, 0)
            duration = number(window.get("duration"), 0, 0)
            if duration <= 0:
                continue
            e = dict(id=item.get("id"), type=kind, start=start, duration=duration)
            if kind == "blur":
                _read_mask(item, e)
            elif kind == "subtitle":
                _read_subtitle(tl, item, e)
            else:
                e["in"] = number(item.get("sourceStart", item.get("timeOffset")), 0, 0)
                e["speed"] = number(item.get("playbackRate"), 1, .01, 100)
                if kind == "audio":
                    path = pkg.asset(item.get("sourcePath"))
                    if not path:
                        continue
                    if origin := read_origin(item):
                        e.update(video_origin=origin, microphone=origin["microphone"])
                    e.update(path=path, volume=number(item.get("volume"), .6, 0, 3),
                             muted=bool(item.get("isMuted")), fade_in=number(item.get("fadeIn"), 0, 0),
                             fade_out=number(item.get("fadeOut"), 0, 0), lane=int(number(item.get("lane"))),
                             audio_kind=item.get("kind", "music"), kind=item.get("kind", "music"),
                             duck=bool(item.get("ducksUnderSpeech", item.get("kind", "music") == "music")))
                elif not _read_visual(pkg, item, e, w, h):
                    continue
            output.append(e)
    return output
