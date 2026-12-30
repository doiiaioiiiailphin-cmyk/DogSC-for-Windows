"""Timed camera shots and RecordingLens values in RecorderCore v28."""
from __future__ import annotations

from engine.optics import TEXTURES

from .common import number, position, unit, uuid_for

SHAPES = {"circle": "圆形", "square": "方形", "horizontal": "横向", "vertical": "纵向", "original": "原始比例"}
CURVE = {"linear": "线性", "spring": "弹簧", "smooth": "三次方缓动",
         "quadratic": "二次方缓动", "quintic": "五次平滑", "custom": "自定义曲线"}


def control_points(curve):
    curve = curve if isinstance(curve, dict) else {}
    return {name: unit(curve.get(name), default) for name, default in
            (("x1", .65), ("y1", 0.), ("x2", .35), ("y2", 1.))}


def _inverse(mapping, value, default):
    return next((k for k, v in mapping.items() if v == value), default)


DEFAULT_LEVEL={"motion_blur":.4,"focus":.55,"vignette":.3}
COMPONENTS={"tracking":("lens_mode","lens_threshold"),"texture":("texture","texture_strength","scanline"),
            **{key:(key,key+"_active",key+"_strength") for key in DEFAULT_LEVEL}}
COMPONENTS["focus"]+=("focus_angle","focus_angle_saved")
SHOT_DEFAULTS=("focus","vignette")


def enabled(fields,key):
    return bool(fields.get(key,0.)>0 or fields.get(key+"_active",False))


def strength(fields,key):
    raw=fields.get(key) if enabled(fields,key) else fields.get(key+"_strength")
    return unit(raw,DEFAULT_LEVEL[key])


def level(key,on,value):
    value=unit(value,DEFAULT_LEVEL[key])
    # The legacy Windows interface uses a positive value to mean enabled.
    # Keep the last slider value and make an enabled zero distinguishable.
    return {key:value if on else 0.,key+"_active":bool(on and value==0.),key+"_strength":value}


def read_lens(lens, *, region=False, scene=False):
    if not lens:
        return {}
    bits = lens.get("overrides", 31)
    if isinstance(bits, dict):
        bits = bits.get("rawValue", 31)
    bits = int(number(bits, 31, 0, 31))
    out = {}
    if bits & 1 and not region:
        out["lens_mode"]="continuous" if lens.get("mode") in ("连续","电影") else "classic"
        out["lens_threshold"]=number(lens.get("threshold"),.22,.08,.38)
    if bits & 2 and not region:
        out.update(level("motion_blur",lens.get("motionBlurEnabled",lens.get("mode")=="电影"),
                         lens.get("motionBlurStrength")))
    if bits & 4:
        out.update(level("focus",lens.get("diagonalFocus",lens.get("mode")=="电影"),lens.get("depth")))
        out["focus_angle_saved"]=number(lens.get("focusAngle"),-18,-90,90)
        out["focus_angle"]=out["focus_angle_saved"] if lens.get("focusDirection")=="手动" else None
    if bits & 8:
        out.update(level("vignette",lens.get("vignetteEnabled"),lens.get("vignetteStrength")))
    if bits & 16:
        texture = lens.get("texture", "none")
        out.update(texture=texture if texture in TEXTURES else "none",
                   texture_strength=unit(lens.get("textureStrength"), .55), scanline=unit(lens.get("scanlineStrength"), .5))
    if scene:
        active = enabled(out,"vignette") or enabled(out,"focus") or out.get("texture", "none") != "none"
        out["lens_scope"] = lens.get("effectScope") or ("shotsOnly" if active else "whole")
    return out


def write_lens(fields, *, region=False, scene=False):
    lens = {}
    bits = 0
    if not region and ("lens_mode" in fields or "lens_threshold" in fields):
        bits |= 1
        lens.update(mode="连续" if fields.get("lens_mode")=="continuous" else "经典",
                    threshold=number(fields.get("lens_threshold"),.22,.08,.38))
    if "motion_blur" in fields and not region:
        bits |= 2
        lens.update(motionBlurEnabled=enabled(fields,"motion_blur"),motionBlurStrength=strength(fields,"motion_blur"))
    if "focus" in fields:
        bits |= 4
        manual = fields.get("focus_angle") is not None
        lens.update(diagonalFocus=enabled(fields,"focus"), depth=strength(fields,"focus"),
                    focusDirection="手动" if manual else "自动",
                    focusAngle=number(fields.get("focus_angle" if manual else "focus_angle_saved"), -18, -90, 90))
    if "vignette" in fields:
        bits |= 8
        lens.update(vignetteEnabled=enabled(fields,"vignette"), vignetteStrength=strength(fields,"vignette"))
    if "texture" in fields:
        bits |= 16
        lens.update(texture=fields["texture"] if fields["texture"] in TEXTURES else "none",
                    textureStrength=unit(fields.get("texture_strength"), .55),
                    scanlineStrength=unit(fields.get("scanline"), .5))
    if scene:
        lens.update(effectScope="shotsOnly" if fields.get("lens_scope") == "shotsOnly" else "whole")
    else:
        # LensComponents is a Swift OptionSet with UInt8 raw-value coding.
        lens.update(overrides=bits)
    return lens


def shot_defaults(values):
    """RecorderCore permits only explicit focus/vignette groups in shotCreationLens."""
    return {key:values[key] for group in SHOT_DEFAULTS if group in values
            for key in COMPONENTS[group] if key in values}


def consistent_defaults(project, *, observed=None):
    """Recover unambiguous, explicit choices when opening a pre-preference project.

    A legacy full lens (absent override mask) and an inherited parent appearance
    carry no evidence of an edit. Compare complete groups, including saved angle
    and disabled slider values, as RecordingLens.editedComponents does.
    """
    groups={}
    for item in project.get("effects",()):
        if (item.get("type") not in ("zoom","tilt") or item.get("target")=="video"
                or item.get("legacy_lens") or not item.get("lens")):
            continue
        local=shot_defaults(item["lens"])
        if not local:continue
        local=read_lens(write_lens(local))
        for group in SHOT_DEFAULTS:
            if group not in local:continue
            if observed is not None:observed.add(group)
            patch={key:local[key] for key in COMPONENTS[group]}
            if groups.setdefault(group,patch)!=patch:groups[group]=None
    return {k:v for group in groups.values() if group for k,v in group.items()}


def read_tracks(tl):
    motion = []
    shots = sorted(tl.get("cameraMotionClips") or [], key=lambda x: number(x["timing"]["startTime"]))
    for i, item in enumerate(shots):
        timing = item["timing"]
        start = number(timing.get("startTime"), 0, 0)
        body = number(timing.get("duration"), 0, 0)
        leave = number(timing.get("returnDuration"), 0, 0, 5)
        requested_leave=leave
        if i+1 < len(shots):
            gap = shots[i+1]["timing"]["startTime"] - start - body
            if abs(gap) <= 1/120:
                body, leave = max(0., body+gap), 0.
        target = item.get("target") or {}
        layout = target.get("layout") or {}
        shape = "fullscreen" if layout.get("kind") == "fullscreen" else _inverse(SHAPES, layout.get("shape"), "square")
        shot = dict(id=uuid_for(item.get("id") or f"camera-{i}"), type="camera_motion", start=start, duration=body+leave,
                    transition=number(timing.get("leadInDuration"), .55, 0, 5), exit_transition=leave,
                    enter_progress=unit(timing.get("leadInProgressOffset")), exit_progress=unit(timing.get("returnProgressOffset")),
                    easing=_inverse(CURVE, timing.get("easing"), "smooth"), shape=shape,
                    size=number(target.get("size"), .35, .01, 1.), roundness=unit(target.get("roundness"), .5),
                    opacity=unit(target.get("opacity"), 1.), **position(target.get("position") or {}, x=.86, y=.82))
        if timing.get("customCurve"):
            shot["custom_curve"] = control_points(timing["customCurve"])
        for name,key in (("preferred_enter","preferredLeadInDuration"),("preferred_exit","preferredReturnDuration")):
            if timing.get(key) is not None:
                shot[name]=number(timing[key],0.,0.,5.)
        if requested_leave>leave+1e-8:shot.setdefault("preferred_exit",requested_leave)
        if item.get("groupID"):
            shot["group_id"] = uuid_for(item["groupID"])
        if shot["duration"] > 0:
            motion.append(shot)
    effects = []
    for i, item in enumerate(tl.get("screenEffectClips") or []):
        timing = item["timing"]
        lens = read_lens(item.get("lens"), region=True)
        if timing["duration"] > 0:
            effects.append(dict(id=uuid_for(item.get("id") or f"look-{i}"), type="screen_effects",
                                start=number(timing.get("startTime"), 0, 0),
                                duration=number(timing["duration"], 0, 0), **lens))
    out={"camera_motion": motion, "screen_effects": effects}
    saved=tl.get("shotCreationLens")
    if isinstance(saved,dict):
        out["shot_creation_lens"]=shot_defaults(read_lens(saved)) if "overrides" in saved else {}
    return out


def write_tracks(project):
    def visible(name):
        return sorted((e for e in project.get(name) or () if e.get("enabled", True) and not e.get("hidden")
                       and e["duration"] > 0), key=lambda e: e["start"])

    motion = []
    shots = visible("camera_motion")
    for i, item in enumerate(shots):
        start = number(item.get("start"), 0, 0)
        length = number(item["duration"], 0, 0)
        if i+1 < len(shots):
            length = min(length, shots[i+1]["start"]-start)
        if length <= 1e-7:
            continue
        requested_leave = number(item.get("exit_transition"), 0, 0, 5.)
        leave = min(max(0.,length-1e-7),max(0.,length-(item["duration"]-requested_leave)))
        timing = dict(startTime=start, duration=length-leave,
                      leadInDuration=number(item.get("transition"), .55, 0, 5), returnDuration=leave,
                      leadInProgressOffset=unit(item.get("enter_progress")),
                      returnProgressOffset=unit(item.get("exit_progress")),
                      easing=CURVE.get(item.get("easing"), CURVE["smooth"]))
        for name,key in (("preferred_enter","preferredLeadInDuration"),("preferred_exit","preferredReturnDuration")):
            if item.get(name) is not None:
                timing[key]=number(item[name],0.,0.,5.)
        if requested_leave>leave+1e-8:timing.setdefault("preferredReturnDuration",requested_leave)
        if item.get("custom_curve") or item.get("easing") == "custom":
            timing["customCurve"] = control_points(item.get("custom_curve"))
        shape = item.get("shape", "square")
        layout = dict(kind="fullscreen") if shape == "fullscreen" else dict(kind="shape", shape=SHAPES.get(shape, "方形"))
        target = dict(layout=layout, position=position(item, x=.86, y=.82), size=number(item.get("size"), .35, .01, 1),
                      roundness=unit(item.get("roundness"), .5), opacity=unit(item.get("opacity"), 1))
        shot = dict(id=uuid_for(item.get("id") or f"camera-{i}"), timing=timing, target=target)
        if item.get("group_id"):
            shot["groupID"] = uuid_for(item["group_id"])
        motion.append(shot)
    effects = []
    for i, item in enumerate(visible("screen_effects")):
        lens = write_lens(item, region=True)
        effects.append(dict(id=uuid_for(item.get("id") or f"look-{i}"), lens=lens,
                            timing=dict(startTime=number(item["start"], 0, 0), duration=number(item["duration"]))))
    out=dict(cameraMotionClips=motion, screenEffectClips=effects)
    saved=project.get("shot_creation_lens")
    if isinstance(saved,dict):
        # An explicit empty patch prevents relearning old choices after reset.
        out["shotCreationLens"]=write_lens(shot_defaults(saved))
    return out
