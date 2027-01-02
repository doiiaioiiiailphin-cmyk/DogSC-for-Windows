"""Shared presentation geometry for compositor, inspector and canvas hit tests."""
from __future__ import annotations

from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import local
from types import SimpleNamespace

from PySide6.QtCore import QRect, QRectF, QSize
from PySide6.QtGui import QColor

from .camera import camera_box
from .geometry import Layout, active, clamp, mix, smooth, source_time, visual_transition
from .slots import camera_host, camera_pose, slot_for
from .style import resolved_style
from .stickers import authoring_effects, sample as sample_stickers
from .sync import stamp

CARD_TIME = .24
CAMERA_TIME = .36
_measurements = local()
_CARD_FIELDS = ("padding", "scale", "x", "y", "radius", "shadow", "border", "background_blur")
_CAMERA_FIELDS = ("camera_border", "camera_shadow", "camera_zoom", "camera_scale",
                  "camera_beauty", "camera_whitening", "camera_focus_x", "camera_focus_y")


def empty():
    return dict(screen=None, screen_quad=None, source_transform=None, overlays={}, key=None,
                camera=None, camera_radius=0., camera_focus=None,
                camera_scale=1., camera_mirror=False, camera_source=None)


def overlay_bounds(result, item, rect):
    if result is not None and rect is not None and not rect.isEmpty() and item.get("id") is not None:
        result["overlays"][item["id"]] = list(rect.getRect())


def screen_bounds(result, pose, layout=None):
    if pose.opacity <= .001:
        return
    points = [pose.project(x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
    result["screen_quad"] = [[p.x(), p.y()] for p in points]
    xs = [p.x() for p in points]
    ys = [p.y() for p in points]
    result["screen"] = [min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys)]
    if layout is not None:
        m = layout.source_transform(pose)
        result["source_transform"] = [m.m11(), m.m12(), m.m13(), m.m21(), m.m22(), m.m23(),
                                      m.m31(), m.m32(), m.m33()]


def _dimensions(path):
    stat = Path(path).stat()
    return _dimensions_at(path, stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=128)
def _dimensions_at(path, size, timestamp):
    from studio.media import probe
    info = probe(path)
    return max(1, info["width"]), max(1, info["height"])


@lru_cache(maxsize=4)
def _pointer(path, size, timestamp):
    from .pointer import PointerTrack
    return PointerTrack(path)


def _family(frame):
    if frame in ("phone", "tablet") or frame.startswith("device"):
        return "device"
    if frame.startswith("browser"):
        return "browser"
    if frame.startswith(("mac", "window")):
        return "window"
    return None


def _card_aspect(clip, style):
    w, h = _dimensions(clip["path"])
    crop = clip.get("crop") or (0., 0., 1., 1.)
    ratio = w * max(.00001, crop[2]) / (h * max(.00001, crop[3]))
    turns = (clip.get("media_rotation") or {}).get("quarterTurns",0)
    return 1/ratio if (round(style.get("rotation", 0)/90)+turns) % 2 else ratio


def _settle(project, clips, index, t, style):
    if index <= 0:
        return
    current, prior = clips[index], clips[index-1]
    elapsed = max(0., t-current["start"])
    if elapsed >= CAMERA_TIME or not all(c.get("path") and c.get("speed", 1.) > 0
                                         and not c.get("hidden") and c.get("enabled", True)
                                         for c in (prior, current)):
        return
    old = resolved_style(project, prior)
    if elapsed < CARD_TIME:
        p = smooth(elapsed / CARD_TIME)
        for key in _CARD_FIELDS:
            if old[key] != style[key]:
                style[key] = mix(old[key], style[key], p)
        if old["border_color"] != style["border_color"]:
            a, b = QColor(old["border_color"]), QColor(style["border_color"])
            if a.isValid() and b.isValid():
                style["border_color"] = QColor(*(int(mix(x, y, p) + .5)
                    for x, y in zip(a.getRgb(), b.getRgb()))).name()
        if old["frame"] == style["frame"]:
            for key in ("frame_scale", "toolbar_scale"):
                if old[key] != style[key]:
                    style[key] = mix(old[key], style[key], p)
        if old["pattern"] == style["pattern"] and old["background"] == style["background"]:
            for key in ("pattern_opacity", "pattern_scale"):
                if old[key] != style[key]:
                    style[key] = mix(old[key], style[key], p)
        family = _family(style["frame"])
        if family and family == _family(old["frame"]) and (
                prior.get("path") != current.get("path") or prior.get("crop") != current.get("crop")
                or prior.get("media_rotation") != current.get("media_rotation")):
            try:
                style["_card_aspect"] = mix(_card_aspect(prior, old), _card_aspect(current, style), p)
            except (ValueError, RuntimeError, OSError):
                pass
    if prior.get("camera") and current.get("camera") and old["camera_visible"] and style["camera_visible"]:
        p = smooth(elapsed / min(CAMERA_TIME, max(.000001, current["duration"])))
        if any(old[k] != style[k] for k in ("camera_w", "camera_h", "camera_x", "camera_y", "camera_radius",
                                              "camera_shape", "camera_fullscreen", "camera_zoom")):
            style["_camera_transition"] = (old, p)
        for key in _CAMERA_FIELDS:
            if old[key] != style[key]:
                style[key] = mix(old[key], style[key], p)


def scene(project, t, width=0, height=0):
    """Resolve visible clips, segment transitions and grouped layer visibility."""
    length = float(project.get("duration", 0))
    t = clamp(t, 0, max(0., length-1e-7)) if length else max(t, 0)
    clips = project.get("clips", ())
    index = next((i for i, c in enumerate(clips) if active(c, t)), -1)
    clip = clips[index] if index >= 0 else None
    style = resolved_style(project, clip)
    _settle(project, clips, index, t, style)
    effects = authoring_effects(project, t)
    if width and height and clip and clip.get("path") and clip.get("speed",1)>0:
        from .native_scene import resolve
        stickers,backdrop=resolve(project,clip,effects,t,width,height,style)
    else:
        stickers, backdrop = sample_stickers(effects, t, suppress_initial=bool(style.get("opening_stickers")))
    layers = [stickers.get(i, e) for i, e in enumerate(effects) if i in stickers or active(e, t)]
    if any("layer" in e for e in layers):
        layers = [e for _, e in sorted(enumerate(layers), key=lambda pair: pair[1].get("layer", pair[0]))]
    screen_alpha, camera_alpha = 1.-backdrop[0], 1.-backdrop[1]
    if clip and clip.get("camera_only"):
        style["_camera_only"]=True
        screen_alpha=0.
    # SharedFrameRenderer fades the screen filter along with suppression.
    # The camera lives on an independent plane and keeps its authored radius.
    style["_sticker_blur"] = (backdrop[2] * (1. - clamp(backdrop[0])), backdrop[3])
    for item in layers:
        if "_transition" in item:
            continue
        if item.get("hide_screen") or item.get("hide_camera"):
            remaining = 1. - visual_transition(item, t)[2]
            if item.get("hide_screen"):
                screen_alpha = min(screen_alpha, remaining)
            if item.get("hide_camera"):
                camera_alpha = min(camera_alpha, remaining)
    if screen_alpha <= 0.:
        style["screen_visible"] = False
    if camera_alpha <= 0.:
        style["camera_visible"] = False
    style["camera_alpha"] = camera_alpha
    return t, clip, style, layers, screen_alpha, source_time(clip, t) if clip else 0.


def camera_crop(width, height, style):
    full = QRect(0, 0, width, height)
    if style.get("camera_crop"):
        x, y, w, h = style["camera_crop"]
        region = QRectF(width*x, height*y, width*w, height*h).toAlignedRect().intersected(full)
        if not region.isEmpty():
            return region
    return full


def camera_bounds(result, canvas, project, host, t, style, zoom, sw, sh):
    width, height = canvas.width(), canvas.height()
    track = project.get("camera_motion") or ()
    x, y, fw, fh, radius, full, alpha = camera_box(style, track, t, zoom, width, height, sw / sh)
    native=style.get("_scene")
    border = float(style["camera_border"]) * min(width,height)/1080 * (1-full)
    before = bool(style.get("camera_behind") or style.get("_camera_only") and style["camera_fullscreen"])
    if host:
        before = (not host["cameraSlot"].get("aboveGraphics",True)
                  if slot_for(host) else host.get("camera_mode")=="behind")
    if native and native[61] and (not host or host.get("type")=="video"):
        x,y,fw,fh=native[62:66]
        radius,alpha=native[69],native[71]
        border,before = native[70],bool(native[99])
        # Dragging and the stored editor position use visual coordinates.
        # The incoming Swift field is the focus in the unmirrored source.
        style.update(camera_focus_x=1.-native[66] if native[72] else native[66],camera_focus_y=native[67],
                     camera_scale=native[68],camera_mirror=bool(native[72]),camera_shadow=native[73])
    if alpha <= .001:
        return None
    fx, fy = clamp(style["camera_focus_x"]), clamp(style["camera_focus_y"])
    scale = clamp(style["camera_scale"], 1, 4)
    matte = None
    if slot_for(host):
        placement, matte = camera_pose(canvas, project, host, t, (x, y, fw, fh, radius, fx, fy, scale))
        x, y, fw, fh, radius, fx, fy, scale = placement
    from .native_canvas import geometry
    mode = 2 if slot_for(host) else 1 if host and host.get("type")=="video" else 0
    depth = geometry(17,width,height,0,0,before,mode,host.get("layer",0) if host else 0)[0]
    result.update(camera=[x, y, fw, fh], camera_radius=radius, camera_focus=[fx, fy],
                  camera_border=border, camera_alpha=alpha, camera_host=host.get("id") if host else None,
                  camera_before=before, camera_hit_layer=depth,
                  camera_scale=scale, camera_mirror=style["camera_mirror"], camera_source=[sw, sh])
    return x, y, fw, fh, radius, full, alpha, fx, fy, scale, matte


def frame_geometry(project: dict, t: float, width: int, height: int) -> dict:
    """Compute the displayed rectangles at a canvas size without composing pixels."""
    result = empty()
    if width <= 0 or height <= 0:
        return result
    t, clip, style, layers, screen_alpha, source = scene(project, t,width,height)
    size = QSize(int(width), int(height))
    layout = pose = None
    zoom = 1.
    if (clip and style["screen_visible"] and clip.get("path") and stamp(clip, "path", source) >= 0. and screen_alpha > .001):
        sw, sh = _dimensions(clip["path"])
        layout = Layout.create(sw, sh, clip, style, width, height)
        point = None
        pointer = clip.get("pointer")
        if pointer and any(e.get("follow") for e in layers):
            pointer_time = stamp(clip, "pointer", source)
            if pointer_time >= 0.:
                stats = Path(pointer).stat()
                point = _pointer(pointer, stats.st_size, stats.st_mtime_ns).position(pointer_time, style)
        pose = layout.pose(project.get("effects", ()), style, t, point)
        zoom = pose.zoom
        screen_bounds(result, pose, layout)
        if "_scene" in style and style.get("fit", "contain") == "contain":
            result["canvas_frame"] = tuple(style["_scene"][:116])
    if layers:
        from .overlays import measure_layers
        if not hasattr(_measurements, "text"):
            _measurements.text = OrderedDict()
        viewer = SimpleNamespace(project=project, _text=_measurements.text, geometry=result)
        measure_layers(size, viewer, style, layers, t, layout, pose)
    camera = clip.get("camera") if clip else None
    if camera and style["camera_visible"] and stamp(clip, "camera", source) >= 0.:
        host = camera_host(layers, t, camera_only_full=bool(clip.get("camera_only") and style["camera_fullscreen"]),
                           canvas_ratio=width/height)
        if host and host.get("camera_mode") == "hidden":
            return result
        if host and host.get("camera_mode") == "inset":
            style["camera_fullscreen"] = False
        rect = camera_crop(*_dimensions(camera), style)
        camera_bounds(result, QSize(int(width), int(height)), project, host, t, style, zoom, rect.width(), rect.height())
    return result
