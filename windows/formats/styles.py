"""RecorderCore ProjectModel and PostProductionModel style conversions."""
from __future__ import annotations

import math

from engine.style import DEFAULT_STYLE

from .common import crop, native_crop, number, position, relative, rgb, unit
from .optics import read_lens, write_lens, CURVE, control_points

PATTERNS = {"obsidianGrid": "黑曜石网格", "engineeringWhiteGrid": "工程白网格",
            "midnightDots": "暗夜星阵", "architecturalDots": "建筑极简点", "isometricMesh": "立体等角网"}
DYNAMIC = {"cyberDriftGrid": "赛博微流网格", "starfieldDots": "星辉漫步点阵", "auroraFluid": "极光流体星云"}
OPENINGS = {"converge": "聚拢", "sideSlide": "侧滑", "light3D": "轻 3D", "rise3D": "升起",
            "orbit3D": "侧旋", "focusIn": "入焦", "spotlight": "聚光", "triptych": "三联", "headline": "大字"}
CURSORS = {"system": "system.automatic", "arrow": "system.arrow", "dot": "system.touch-dot",
           "cross": "system.crosshair", "none": "system.hidden",
           **{k:k for k in ("dogsc.rounded-arrow","dogsc.rounded-arrow.white",
               "system.pointing-hand","system.open-hand","system.closed-hand","system.not-allowed","system.ibeam")},
           **{"dogsc.ink."+key:"dogsc.ink."+key for key in ("orbit","glove","puppy","rabbit","lantern","fir","pencil","arcade")}}
FRAMES = {"mac": "windowLight", "macDark": "windowDark", "browser": "browserLight",
          "browserDark": "browserDark", "phone": "devicePhone", "tablet": "deviceTablet"}
FRAME_IDS = set(FRAMES.values()) | {f"device{a}{b}" for a in ("Phone", "Tablet") for b in ("Portrait", "Landscape")}
RATIOS = {"16:9": 16/9, "4:3": 4/3, "9:16": 9/16, "1:1": 1., "3:4": 3/4,
          "2.39:1": 2.39, "1:2.39": 1/2.39}
RESOLUTIONS = {"1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}
MOTION = {"无": 0., "快速": .18, "适中": .42, "平滑": .7, "灵动": .9}
AUDIO = {"systemVolume": "system_volume", "microphoneVolume": "mic_volume",
         "isSystemMuted": "system_muted", "isMicrophoneMuted": "mic_muted"}
SOUNDS = {"click": ("quiet", "crisp", "trackpad"), "typing": ("walnut", "felt", "laptop", "typewriter"),
          "motion": ("bass", "original")}


def _opening_elements(values, complete=False):
    available=DEFAULT_STYLE["opening_order"]
    if not isinstance(values,(tuple,list)):return available
    return tuple(dict.fromkeys([x for x in values if x in available]+(list(available) if complete else [])))


def _opening_sequence(s):
    duration=number(s["opening_duration"],1.5,.4,8)
    active=s["opening"] in OPENINGS
    preset=s["opening"] if active else s.get("opening_preset")
    elements=_opening_elements(s.get("opening_elements"))
    maximum=min(1.2,(duration-.18)/(len(elements)-1)) if len(elements)>1 else 1.2
    curve=s.get("opening_curve")
    return dict(isEnabled=active,preset=OPENINGS.get(preset,"聚光"),
                duration=duration,stagger=number(s.get("opening_stagger"),.14,0,maximum),
                motionCurve=curve if curve in ("smooth","swift","gentle") else "smooth",
                includedElements=list(elements),elementOrder=list(_opening_elements(s.get("opening_order"),True)),
                headline=str(s["opening_headline"] or ""))


def inverse(values, value, default):
    return next((k for k, v in values.items() if v == value or k == value), default)


def even(n):
    return max(2, min(8192, math.floor(n / 2 + .5) * 2))


def custom_ratio(value, fallback=(16., 9.)):
    """CanvasCustomAspectRatio stores the two typed values, even in preset mode."""
    if isinstance(value, dict):
        value = value.get("width"), value.get("height")
    if isinstance(value, (list, tuple)) and len(value) == 2:
        width, height = map(number, value)
        if width > 0 and height > 0:
            return width, height
    return fallback


def dimensions(canvas, settings, sw, sh, *, uncapped=False):
    """CanvasStyle.pixelDimensions, including the different adaptive and fixed cases."""
    ratio = canvas.get("aspectRatio", "适应")
    value = RATIOS.get(ratio)
    if ratio == "自定义":
        x, y = custom_ratio(canvas.get("customAspectRatio"))
        value = min(10., max(.1, x / y))
    _, _, cw, ch = crop(canvas.get("crop"))
    w, h = max(2, sw * cw), max(2, sh * ch)
    preset = RESOLUTIONS.get(settings.get("resolution"))
    if settings.get("resolution") == "720p":  # earlier Windows exports
        preset = (1280, 720)
    if preset:
        if ratio in ("16:9", "4:3", "9:16", "1:1", "3:4"):
            w, h = preset[1] * max(1, value), preset[1] / min(1, value)
        else:
            value = value or number(w / h, 16/9, .2, 5)
            w, h = preset[0] * min(1, value), preset[0] / max(1, value)
    elif value:
        w, h = min(w, h * value), min(h, w / value)
    if uncapped:
        # ExportSettings first resolves the requested grid, then scales
        # both edges together for the selected encoder.
        return tuple(max(2, math.floor(edge / 2 + .5) * 2) for edge in (w, h))
    return even(w), even(h)


def canvas_ratio(w, h, requested=None):
    if requested in ("适应", "自定义"):
        return requested
    return next((k for k, v in RATIOS.items() if abs(w - v * h) <= 1.01), "自定义")


def resolution(w, h, ratio):
    for key, preset in RESOLUTIONS.items():
        expected = dimensions({"aspectRatio": ratio, "customAspectRatio": {"width": w, "height": h}},
                              {"resolution": key}, w, h)
        if expected == (w, h):
            return key
    return "原始素材"


def _read_background(pkg, value):
    kind = value.get("kind")
    if kind in ("projectImage", "projectVideo"):
        path = pkg.asset(value.get("relativePath"))
        if path:
            return {"background": "image" if kind == "projectImage" else "video", "image": path}
    elif kind in ("systemImage", "systemVideo"):
        pkg.warn("原版使用了工程外的系统背景，已改用内置背景。")
    name = value.get("patternPreset") or value.get("dynamicPreset") or value.get("pattern") or value.get("preset")
    return {"background": "pattern", "pattern": inverse(PATTERNS | DYNAMIC, name, "obsidianGrid"), "image": ""}


def _write_background(style, resources):
    kind = style["background"]
    pattern = style["pattern"]
    if kind in ("image", "video") and style.get("image"):
        return dict(kind="projectImage" if kind == "image" else "projectVideo",
                    relativePath=relative(style["image"]))
    if kind in ("solid", "gradient", "none"):
        return dict(kind="projectImage", relativePath=resources.background(style))
    if kind == "pattern" and pattern in DYNAMIC:
        return dict(kind="dynamicFlow", dynamicPreset=DYNAMIC[pattern])
    return dict(kind="pattern", patternPreset=PATTERNS.get(pattern, PATTERNS["obsidianGrid"]))


def _docking(edge, frame, position_value, inset, *, inverse=False):
    # CompositionScene.cameraEdgeInset measures position in the remaining space.
    span = edge - frame - 2 * min(inset, max((edge - frame) / 2, 0))
    if inverse:
        return unit(.5 + (position_value - .5) * edge / span) if abs(span) > 1e-6 else .5
    return unit(.5 + (position_value - .5) * span / edge)


def camera_style(camera, w, h, camera_aspect=16/9):
    shape = camera.get("shape", "方形")
    aspect = {"横向": 1.5, "圆角矩形": 1.5, "纵向": .72, "原始比例": camera_aspect}.get(shape, 1.)
    size = number(camera.get("size"), .29, .01, 1)
    base = min(w, h)
    fh = max(size, 72/1080) * base
    fw = fh * max(aspect, .01)
    fit = min(1., w * 1.2 / fw, h * 1.2 / fh)
    fw, fh = fw * fit, fh * fit
    pos = position(camera.get("position") or {}, x=.96, y=.47)
    focus = position(camera.get("contentPosition") or {})
    beauty = camera.get("beauty") or {}
    border = number(camera.get("borderWidth"), 3, 0, 18)
    inset = base * (.035 + border / 1080)
    radius = unit(camera.get("roundness"), .5) / 2
    result = dict(camera_visible=not camera.get("isHidden", False),
                camera_fullscreen=bool(camera.get("isFullscreen")),
                camera_shape="circle" if shape in ("圆形", "circle") else ("rounded" if radius else "rectangle"),
                camera_x=_docking(w, fw, pos["x"], inset), camera_y=_docking(h, fh, pos["y"], inset),
                camera_w=fw/w, camera_h=fh/h, camera_border=border,
                camera_shadow=unit(camera.get("shadowStrength"), .25), camera_radius=radius,
                camera_mirror=bool(camera.get("isMirrored", True)),
                camera_zoom=number(camera.get("scaleDuringZoom"), .7, .1, 2),
                camera_scale=number(camera.get("contentScale"), 1, 1, 4),
                camera_beauty=unit(beauty.get("smoothing")), camera_whitening=unit(beauty.get("whitening")),
                camera_focus_x=focus["x"], camera_focus_y=focus["y"])
    # Native shape, requested size and dock are not recoverable from the
    # fitted rectangle. Original aspect can equal any other preset, and the
    # 72pt minimum on a 1080pt canvas can mask the requested size entirely.
    if shape in ("方形","横向","纵向","原始比例","圆形"):
        result["camera_layout"]=dict(shape=shape, size=size, position=pos,
                                     projection=[result["camera_"+k] for k in ("w","h","x","y","shape")])
    return result


def native_camera(s, w, h):
    fw, fh = w * unit(s["camera_w"]), h * unit(s["camera_h"])
    if s["camera_shape"] == "circle":
        shape = "圆形"
        fw = fh = min(fw, fh)
    else:
        choices = {"方形": 1., "横向": 1.5, "纵向": .72}
        shape = min(choices, key=lambda k: abs(fw / max(1, fh) - choices[k]))
        fw = fh * choices[shape]
    border = number(s["camera_border"], 3, 0, 18)
    inset = min(w, h) * (.035 + border / 1080)
    pos = dict(x=_docking(w, fw, s["camera_x"], inset, inverse=True),
               y=_docking(h, fh, s["camera_y"], inset, inverse=True))
    size=number(fh / min(w, h), .29, .01, 1)
    layout=s.get("camera_layout")
    if isinstance(layout, dict) and layout.get("shape") in ("方形","横向","纵向","原始比例","圆形"):
        old=layout.get("projection")
        # Respect legacy width/height edits and direct canvas dragging. Only
        # restore fields whose projected values are still the imported ones.
        if isinstance(old,(tuple,list)) and len(old)==5 and (old[0],old[1],old[4])==(
                s["camera_w"],s["camera_h"],s["camera_shape"]):
            shape=layout["shape"]
            size=number(layout.get("size"),size,.01,1.)
            fw,fh=w*s["camera_w"],h*s["camera_h"]
            for name,index,edge,extent in (("x",2,w,fw),("y",3,h,fh)):
                value=s["camera_"+name]
                if old[index]==value and isinstance(layout.get("position"),dict):
                    pos[name]=unit(layout["position"].get(name),pos[name])
                else:
                    pos[name]=_docking(edge,extent,value,inset,inverse=True)
    return dict(isFullscreen=bool(s["camera_fullscreen"]), isHidden=not s["camera_visible"],
                shape=shape, position=pos, size=size,
                borderWidth=border, shadowStrength=unit(s["camera_shadow"]),
                roundness=0. if s["camera_shape"] == "rectangle" else unit(s["camera_radius"] * 2),
                isMirrored=bool(s["camera_mirror"]), scaleDuringZoom=number(s["camera_zoom"], .7, .1, 2),
                contentPosition=position(s, "camera_focus_"), contentScale=number(s["camera_scale"], 1, 1, 4),
                beauty=dict(smoothing=unit(s["camera_beauty"]), whitening=unit(s["camera_whitening"])))


def card_style(canvas):
    icon = canvas.get("windowsFrameIconPNG")
    return dict(radius=number(canvas.get("cornerRadius"), 24, 0, 500),
                shadow=unit(canvas.get("shadowStrength"), .28),
                border=number(canvas.get("borderWidth"), 0, 0, 60),
                border_opacity=unit(canvas.get("insetOpacity"),.125),
                border_color=rgb(canvas.get("borderHex") or canvas.get("borderColor")),
                frame=inverse(FRAMES, canvas.get("screenFrame"), canvas.get("screenFrame", "none")),
                frame_scale=number(canvas.get("screenFrameScale"), 1, .6, 1.6),
                **{key:number(canvas[src],0,0,160) for src,key in
                   (("screenFrameOuterCornerRadius","frame_outer"),("screenFrameContentCornerRadius","frame_inner"))
                   if canvas.get(src) is not None},
                toolbar_scale=number(canvas.get("screenFrameToolbarScale"), 1, .65, 1.6),
                frame_title=str(canvas.get("screenFrameTitle") or "")[:120],
                **({"frame_icon":icon} if isinstance(icon,str) else {}),
                frame_address=str(canvas.get("screenFrameBrowserAddress") or "")[:240])


def creation_style(value):
    """ScreenMotionCreationStyle is independent of the clip's time and identity."""
    if not isinstance(value,dict) or not isinstance(value.get("target"),dict):return None
    t=value["target"]
    xy=t.get("position")
    if not isinstance(xy,dict):return None
    target=dict(position=position(xy),scale=number(t.get("scale"),1.,.0001),
                rotationX=number(t.get("rotationX")),rotationY=number(t.get("rotationY")),
                rotationZ=number(t.get("rotationZ")),perspective=number(t.get("perspective"),.65,0))
    result=dict(target=target,easing=value.get("easing") if value.get("easing") in CURVE.values() else CURVE["spring"],
                customCurve=control_points(value.get("customCurve")),
                leadInDuration=number(value.get("leadInDuration"),.7,0,5),
                returnDuration=number(value.get("returnDuration"),.7,0,5))
    if value.get("entrance") in ("下方","左侧","右侧","上方"):result["entrance"]=value["entrance"]
    return result


def read_style(data, pkg, w, h, *, scene=False, camera_aspect=16/9):
    canvas = data.get("canvas") or {}
    camera = data.get("camera") or {}
    cursor = data.get("cursorStyle") or data.get("cursor") or {}
    motion = data.get("motion") or {}
    s = card_style(canvas) | camera_style(camera, w, h, camera_aspect)
    s.update(read_lens(motion.get("lens"), scene=True))
    s.update(default_zoom_transition=number(motion.get("defaultZoomTransitionDuration"),.7,0,5),
             default_zoom_easing=next((k for k,v in CURVE.items() if v==motion.get("defaultZoomEasing")),"spring"),
             default_zoom_scale=(number(motion.get("defaultZoomScale"),1.6,1,6)
                                 if motion.get("defaultZoomScale") is not None else None),
             default_screen_motion=creation_style(motion.get("defaultScreenMotion")))
    s.update(screen_spring_mass=number(motion.get("screenSpringMass"), 2.4, .01, 20),
             screen_spring_stiffness=number(motion.get("screenSpringStiffness"), 210., 1, 5000),
             screen_spring_damping=number(motion.get("screenSpringDamping"), 42., .1, 1000))
    s.update(_read_background(pkg, canvas.get("backgroundSource") or {}))
    s.update(position(canvas.get("contentPosition") or {}))
    s.update(padding=number(canvas.get("padding"), 100, 0, 1000) / 10.8,
             scale=number(canvas.get("contentScale"), 1, .05, 8),
             pattern_scale=number(canvas.get("patternScale"), 1, .4, 6),
             pattern_opacity=unit(canvas.get("patternOpacity"), 1),
             background_blur=number(canvas.get("backgroundBlur"), 0, 0, 96))
    click = cursor.get("clickEffectStyle") or ("ripple" if cursor.get("showsClickEffect", True) else "none")
    s.update(cursor=inverse(CURSORS, cursor.get("assetID"), "arrow" if not cursor else "system"),
             cursor_hidden_style=inverse(CURSORS, cursor.get("hiddenStyle"), "system"),
             cursor_size=number(cursor.get("size"), 1.25, .25, 6),
             cursor_idle=number(cursor.get("idleDelay"), 1.2, .2, 8) if cursor.get("hideWhenIdle") else 0,
             cursor_delay=number(cursor.get("idleDelay"), 1.2, .2, 8),
             cursor_press=bool(cursor.get("pressesOnClick", True)),
             cursor_smoothing=MOTION.get(motion.get("cursor"), .7),
             cursor_mass=number(motion.get("cursorSpringMass"), 2.8, .2, 8),
             cursor_stiffness=number(motion.get("cursorSpringStiffness"), 450., 40, 1200),
             cursor_damping=number(motion.get("cursorSpringDamping"), 66., 4, 220),
             cursor_tilt=number(cursor.get("motionTiltStrength"), 2, 2, 4),
             click="ring" if click == "ripple" else click,
             click_color=rgb(cursor.get("clickColor"), "") if cursor.get("clickColor") is not None else "",
             click_opacity=unit(cursor.get("clickOpacity"), .8),
             click_scale=number(cursor.get("clickScale"), 1, .1, 6))
    if not scene:
        opening = data.get("openingSequence") or {}
        if opening:
            preset=inverse(OPENINGS,opening.get("preset"),"light3D")
            duration=number(opening.get("duration"),2.2,.4,8)
            elements=_opening_elements(opening.get("includedElements"))
            maximum=min(1.2,(duration-.18)/(len(elements)-1)) if len(elements)>1 else 1.2
            curve=opening.get("motionCurve")
            s.update(opening=preset if opening.get("isEnabled") else "none",opening_preset=preset,
                     opening_curve=curve if curve in ("smooth","swift","gentle") else "swift",
                     opening_stagger=number(opening.get("stagger"),.16,0,maximum),
                     opening_order=_opening_elements(opening.get("elementOrder"),True),
                     opening_elements=elements,opening_duration=duration,
                     opening_headline=str(opening.get("headline") or ""))
        audio = data.get("audio") or {}
        s.update({k: audio.get(field, DEFAULT_STYLE[k]) for field, k in AUDIO.items()})
        s["match_loudness"] = bool(audio.get("matchExportLoudness", False))
        mix = audio.get("soundMix") or {}
        for channel, options in SOUNDS.items():
            volume = channel + "_volume"
            enabled = bool(audio.get(channel + "Sounds", False))
            s[channel + "_sounds"] = enabled
            voice = mix.get(channel)
            if not mix and enabled:
                voice = {"motion": "original", "typing": "felt"}.get(channel)
            s[channel + "_sound"] = voice if voice in options else options[0]
            default = .32 if not mix and enabled else DEFAULT_STYLE[volume]
            gain = unit(mix.get(channel + "Volume", audio.get("interactionVolume")), default)
            if channel == "typing" and not mix and enabled:
                gain = gain * .28 / .69
            s[volume] = gain
    return s


def native_style(s, resources, *, scene=False):
    w, h = resources.size
    frame = FRAMES.get(s["frame"], s["frame"])
    ratio_w, ratio_h = custom_ratio(resources.doc.get("custom_ratio"), (w, h))
    canvas = dict(aspectRatio=resources.ratio, customAspectRatio=dict(width=ratio_w, height=ratio_h),
                  backgroundSource=_write_background(s, resources), padding=number(s["padding"] * 10.8, 100, 0, 1000),
                  contentScale=number(s["scale"], 1, .05, 8), contentPosition=position(s), crop=native_crop(None),
                  patternScale=number(s["pattern_scale"], 1, .4, 6), patternOpacity=unit(s["pattern_opacity"]),
                  cornerRadius=number(s["radius"], 24, 0, 500), borderWidth=number(s["border"], 0, 0, 60),
                  borderHex=rgb(s["border_color"]), shadowStrength=unit(s["shadow"]),
                  insetOpacity=unit(s.get("border_opacity"),.125),
                  backgroundBlur=number(s["background_blur"], 0, 0, 96),
                  screenFrame=frame if frame in FRAME_IDS else "none",
                  screenFrameScale=number(s["frame_scale"], 1, .6, 1.6),
                  **{key:number(s[src],0,0,160) for src,key in
                    (("frame_outer","screenFrameOuterCornerRadius"),("frame_inner","screenFrameContentCornerRadius"))
                    if src in s},
                  screenFrameToolbarScale=number(s["toolbar_scale"], 1, .65, 1.6),
                  screenFrameTitle=str(s["frame_title"])[:120], screenFrameBrowserAddress=str(s["frame_address"])[:240])
    if "frame_icon" in s:
        canvas["windowsFrameIconPNG"] = s["frame_icon"]
    click = s["click"] if s["click"] in ("glow", "pulse", "burst", "none") else "ripple"
    cursor = dict(assetID=CURSORS.get(s["cursor"], CURSORS["system"]), size=number(s["cursor_size"], 1.3, .25, 6),
                  hideWhenIdle=bool(s["cursor_idle"]), idleDelay=number(s["cursor_idle"] or s["cursor_delay"], 1.2, .2, 8),
                  clickEffectStyle=click,
                  clickOpacity=number(s["click_opacity"],.8,.05,1), clickScale=number(s["click_scale"], 1, .4, 3),
                  pressesOnClick=bool(s["cursor_press"]), motionTiltStrength=number(s["cursor_tilt"], 2, 2, 4))
    if s["click_color"]:
        cursor["clickColor"]=rgb(s["click_color"], "#EDA647")
    if s["cursor"]=="none":
        cursor["hiddenStyle"]=CURSORS.get(s["cursor_hidden_style"], CURSORS["system"])
    motion = dict(cursor=min(MOTION, key=lambda k: abs(MOTION[k] - unit(s["cursor_smoothing"]))))
    motion.update(defaultZoomTransitionDuration=number(s.get("default_zoom_transition"),.7,0,5),
                  defaultZoomEasing=CURVE.get(s.get("default_zoom_easing"),CURVE["spring"]))
    if s.get("default_zoom_scale") is not None:
        motion["defaultZoomScale"]=number(s["default_zoom_scale"],1.6,1,6)
    if style:=creation_style(s.get("default_screen_motion")):
        motion["defaultScreenMotion"]=style
    motion.update(cursorSpringMass=number(s["cursor_mass"], 2.8, .2, 8),
                  cursorSpringStiffness=number(s["cursor_stiffness"], 450., 40, 1200),
                  cursorSpringDamping=number(s["cursor_damping"], 66., 4, 220))
    motion.update(screenSpringMass=number(s["screen_spring_mass"], 2.4, .01, 20),
                  screenSpringStiffness=number(s["screen_spring_stiffness"], 210., 1, 5000),
                  screenSpringDamping=number(s["screen_spring_damping"], 42., .1, 1000))
    if write_lens(s,scene=True)!=write_lens(DEFAULT_STYLE,scene=True):
        motion["lens"] = write_lens(s, scene=True)
    result = dict(canvas=canvas, camera=native_camera(s, w, h), motion=motion)
    if scene:
        result["cursor"] = cursor
    else:
        result.update(cursorStyle=cursor,
                      openingSequence=_opening_sequence(s),
                      audio=dict(systemVolume=unit(s["volume"] * s["system_volume"]),
                                 microphoneVolume=unit(s["volume"] * s["mic_volume"]),
                                 isSystemMuted=bool(s["system_muted"]), isMicrophoneMuted=bool(s["mic_muted"]),
                                 matchExportLoudness=bool(s["match_loudness"])))
        mix = result["audio"]["soundMix"] = {}
        for channel, options in SOUNDS.items():
            result["audio"][channel + "Sounds"] = bool(s[channel + "_sounds"])
            voice = s[channel + "_sound"]
            mix[channel] = voice if voice in options else options[0]
            mix[channel + "Volume"] = unit(s[channel + "_volume"])
    return result
