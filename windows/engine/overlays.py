"""Layer ordering, camera, visual tracks and privacy masks."""
from __future__ import annotations

import math

import cv2
import numpy as np
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from .inspection import _dimensions, camera_bounds, camera_crop, overlay_bounds
from .drawing import blurred, color, painting, shaped, surface
from .errors import EngineError
from .geometry import Layout, Source, clamp, effect_alpha, fit_box, mix, smooth, source_time, visual_transition
from .media import as_qimage, image_as_array
from .slots import camera_host, composite_slot, slot_for
from .sticker_blur import apply as _sticker_blur
from .titles import draw_title
from .typography import artwork, cached, card_fields, original_card


def _box(canvas, fx):
    width, height = canvas.width(), canvas.height()
    motion = fx.get("type") == "motion"
    w = max(1, width * clamp(float(fx.get("w", 1. if motion else .28)), .001, 8))
    h = max(1, height * clamp(float(fx.get("h", 1. if motion else .22)), .001, 8))
    if fx.get("type")=="video" and "video_aspect" in fx:
        h=w if fx.get("shape")=="circle" else max(1.,w*fx["video_aspect"])
    elif fx.get("shape") == "circle":
        w = h = min(w, h)
    return QRectF(width * fx.get("x", .5) - w / 2, height * fx.get("y", .5) - h / 2, w, h)


def _mask(canvas, fx):
    rect = _box(canvas, fx)
    shape = fx.get("shape", "rounded")
    radius = min(rect.width(), rect.height()) * clamp(fx.get("roundness", .1), 0, .5)
    path = shaped(rect, 0 if shape == "rectangle" else radius, shape == "circle")
    return rect, path


def _mosaic_progress(fx, t):
    """FrameScene.overlayEffectProgress measures each end independently."""
    style = fx.get("transition_style")
    if style == "none":
        return 1.
    elapsed = t - fx["start"]
    enter = fx.get("fade_in", .3)
    leave = fx.get("fade_out", .3)
    value = min(clamp(elapsed / enter) if enter > 0 else 1.,
                clamp((fx["duration"] - elapsed) / leave) if leave > 0 else 1.)
    if style == "linear":
        return value
    return value ** 3 * (value * (value * 6 - 15) + 10)


def _redactions(canvas, layers, t, layout=None, pose=None, geometry=None, *, measure=False):
    width, height = canvas.width(), canvas.height()
    holes, strength, source_spot = QPainterPath(), 0., False
    for fx in layers:
        if fx["type"] not in ("blur", "spotlight"):
            continue
        if fx.get("space") == "source":
            if layout is None or pose is None:
                continue
            w, h = fx.get("w", .28), fx.get("h", .22)
            box = QRectF(fx.get("x", .5) - w/2, fx.get("y", .5) - h/2, w, h)
            radius = min(w, h) * clamp(fx.get("roundness", .1), 0, .5)
            local = shaped(box, 0 if fx.get("shape") == "rectangle" else radius,
                           fx.get("shape") == "circle")
            card = pose.projection.map(shaped(pose.rect, pose.radius))
            shape = layout.source_transform(pose).map(local).intersected(card)
            rect = shape.boundingRect()
        else:
            rect, shape = _mask(canvas, fx)
        overlay_bounds(geometry, fx, rect)
        if measure:
            continue
        # Older Windows edits crossfaded the filtered image. Only an explicit
        # native transition selects animated radius / quintic interpolation.
        native = fx.get("transition_style") in ("none", "smooth", "linear")
        progress = fx.get("_mask_progress")
        if progress is None:
            progress = _mosaic_progress(fx, t) if native else 1.
        if progress <= .001:
            continue
        alpha = clamp(fx.get("opacity", 1.)) if native else effect_alpha(fx, t)
        if fx["type"] == "spotlight":
            if shape.isEmpty() or not rect.intersects(QRectF(canvas.rect())):
                continue
            strength = max(strength, progress * (alpha if "opacity" in fx else .22 * alpha))
            holes = holes.united(shape)
            source_spot |= fx.get("space") == "source"
            continue
        radius = clamp(float(fx.get("radius", 30)), 0, 400)
        if native:
            radius = (4 + 44 * clamp(radius / 40)) * progress
        radius *= min(width, height) / 1080
        if alpha <= 0 or radius <= 0:
            continue
        pad = max(1, math.ceil(radius * (3 if native else 2)))
        bounds = rect.toAlignedRect().adjusted(-pad, -pad, pad, pad).intersected(canvas.rect())
        if bounds.isEmpty():
            continue
        tile = canvas.copy(bounds)
        if fx.get("mode") == "pixelate":
            w, h = tile.width(), tile.height()
            pixels = image_as_array(tile)
            small = cv2.resize(pixels, (max(1, round(w / max(1, radius))),
                                         max(1, round(h / max(1, radius)))),
                               interpolation=cv2.INTER_AREA)
            cv2.resize(small, (w, h), dst=pixels, interpolation=cv2.INTER_NEAREST)
        else:
            tile = blurred(tile, radius)
        with painting(canvas) as painter:
            painter.setOpacity(alpha)
            painter.setClipPath(shape)
            painter.drawImage(bounds.topLeft(), tile)
    if strength > 0:
        whole = shaped(QRectF(canvas.rect()))
        # Source-space spotlights in SharedFrameRenderer composite black in
        # the linear working profile. Legacy canvas fades used display RGB.
        target = surface(width, height, False) if source_spot else canvas
        with painting(target) as painter:
            painter.fillPath(whole.subtracted(holes), color("#000000", strength))
        if source_spot:
            from .native_chrome import merge
            merge(canvas, target)


def _beauty(frame, size, amount, whitening=0.):
    amount, whitening = clamp(amount), clamp(whitening)
    if max(amount, whitening) <= 0:
        return frame
    from capture.beauty import beautify
    target = int(max(48, min(size, max(frame.width(), frame.height()))))
    scaled = frame.scaled(target, target, Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    pixels = image_as_array(scaled)
    rgb = cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB)
    corrected = beautify(rgb, amount, whitening)
    return as_qimage(cv2.cvtColor(corrected, cv2.COLOR_RGB2BGRA), opaque=True)


def _camera(canvas, renderer, style, path, stamp, zoom, t, host=None):
    if not path or stamp < 0:
        return
    width, height = canvas.width(), canvas.height()
    unit = min(width, height) / 1080
    frame = renderer.media.frame(path, stamp, slot="camera")
    if style.get("camera_crop"):
        frame = frame.copy(camera_crop(frame.width(), frame.height(), style))
    placement = camera_bounds(renderer.geometry, canvas, renderer.project, host, t, style, zoom,
                              frame.width(), frame.height())
    if placement is None:
        return
    x, y, frame_w, frame_h, radius, full, alpha, focus_x, focus_y, scale, matte = placement
    if min(frame_w,frame_h)<=0:return matte
    declared=frame.width(),frame.height()
    frame = _beauty(frame, max(frame_w, frame_h) * 1.4, style["camera_beauty"],
                    style.get("camera_whitening", 0))
    from .native_chrome import camera_card,composite
    line = float(style["camera_border"]) * unit * (1-full)
    native=style.get("_scene")
    mirror=bool(style["camera_mirror"])
    focus=(1.-focus_x if mirror else focus_x,focus_y)
    strength=clamp(style["camera_shadow"])*(1-full)
    blur=unit*14
    slot=slot_for(host)
    circular=bool(slot and not slot.get("aboveGraphics",False))
    if native and native[61] and (not host or host.get("type")=="video"):
        line,strength,blur,circular=native[70],native[73],native[74],bool(native[75])
        focus=tuple(native[66:68])
    rows,info=camera_card((x,y,frame_w,frame_h),(frame.width(),frame.height()),declared,focus,
        scale,radius,line,mirror,circular,(width,height),QColor(style.get("camera_border_color","#FFFFFF")).rgb()&0xffffff)
    opacity=clamp(style.get("camera_alpha",1.))*alpha
    mask=None
    if strength>0:
        mask=renderer.camera_shadow.coverage(width,height,info[4:8],info[8],blur,blur*8/14,circular)
    composite(canvas,rows,{},frame,(0,0,*declared),opacity,mask,strength)
    return matte


def _shadow(painter, outline, fx, unit, glyphs=None):
    strength = clamp(fx.get("shadow", 0))
    if strength <= 0:
        return
    radius = clamp(fx.get("shadow_radius", 15), 0, 160) * unit
    dx = fx.get("shadow_x", 0) * unit
    dy = fx.get("shadow_y", 6) * unit
    bounds = outline.boundingRect().adjusted(-3*radius, -3*radius, 3*radius, 3*radius)
    # Keep large or overscanned cards bounded even at high output resolutions.
    step = max(1., radius/3., max(bounds.width(), bounds.height()) / 1600)
    mask = surface(max(1, math.ceil(bounds.width()/step)), max(1, math.ceil(bounds.height()/step)), False)
    with painting(mask) as p:
        p.scale(1/step, 1/step)
        p.translate(-bounds.topLeft())
        if glyphs is not None:
            p.setClipPath(outline)
            p.drawImage(outline.boundingRect(), glyphs)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillPath(outline, color("#000000", strength))
    painter.drawImage(bounds.translated(dx, dy), blurred(mask, radius/step))


def _visual(canvas, renderer, fx, t, zooms=(), *, measure=False):
    if fx.get("type") == "image" and fx.get("design"):
        from . import ink
        if ink.is_ink(fx):
            return ink.draw(canvas, renderer, fx, t, measure=measure)
    animation, progress, alpha = visual_transition(fx, t)
    if alpha <= 0:
        return
    path = fx.get("path")
    card = fx.get("type") == "text" and fx.get("face")
    sticker = card or fx.get("type") == "image"
    if not path and not card:
        raise EngineError("有画中画片段尚未选择素材。")
    rect = _box(canvas, fx)
    x, y, w, h = fx.get("crop") or (0., 0., 1., 1.)
    x, y = clamp(x, 0., .99999), clamp(y, 0., .99999)
    w, h = clamp(w, .00001, 1 - x), clamp(h, .00001, 1 - y)
    scale = clamp(float(fx.get("content_scale", 1)), 1., 10.)
    maximum_zoom = max((clamp(e.get("scale", 2.), 1., 6.) for e in zooms), default=1.)
    limit = math.ceil(max(rect.width(), rect.height()) * scale * maximum_zoom / min(w, h))
    if card and not original_card(fx):
        fields = card_fields(fx)
        frame = cached(renderer._text, ("card", *fields), lambda: artwork(*fields))
    elif measure:
        frame = QSize(*_dimensions(path))
    elif fx.get("type") == "motion" and fx.get("id") in getattr(renderer, "project", {}).get("_title_frames", {}):
        frame = renderer.project["_title_frames"][fx["id"]]
    else:
        frame = renderer.media.frame(path, source_time(fx, t), slot=fx.get("id", "visual"),
                                     loop=bool(fx.get("loop")), limit=limit)
    if fx.get("media_rotation"):
        from .media_rotation import orient, evaluate
        correction = evaluate(fx["media_rotation"], frame.width()*w/max(.001,frame.height()*h))[2:]
        frame = orient(frame, (x,y,w,h), correction)
        x, y, w, h = 0., 0., 1., 1.
    if fx.get("mirror"):
        if not measure:
            frame = frame.flipped(Qt.Orientation.Horizontal)
        x = 1 - x - w
    fw, fh = frame.width() * w, frame.height() * h
    if card or (sticker and fx.get("preserve_aspect", "h" not in fx)):
        center = rect.center()
        rect.setHeight(rect.width() * fh / fw)
        rect.moveCenter(center)
    fx_x, fx_y = clamp(fx.get("focus_x", .5)), clamp(fx.get("focus_y", .5))
    mode = "cover" if fx.get("shape") == "circle" else fx.get("fit", "contain")
    src, target = fit_box(fw, fh, rect.width(), rect.height(), mode=mode, focus_x=fx_x, focus_y=fx_y)
    sw, sh = src.width() / scale, src.height() / scale
    src = QRectF(x * frame.width() + (fw - sw) * fx_x, y * frame.height() + (fh - sh) * fx_y,
                 sw, sh)
    target.translate(rect.topLeft())
    if zooms:
        # RecorderCore zooms the whole uppermost video card. Its picked focus
        # belongs to the uncropped original even after crop, fill and mirror.
        visible = QRectF(src.x() / frame.width(), src.y() / frame.height(),
                         src.width() / frame.width(), src.height() / frame.height())
        source = Source(0., 0., 1., 1., 0, bool(fx.get("mirror")), visible)
        layout = Layout(canvas.width(), canvas.height(), source, target, target.contains(QRectF(0, 0, canvas.width(), canvas.height())))
        scale, dx, dy = layout.zoom(zooms, t, video=True, style=renderer.project.get("style"))
        cx = target.center().x() + dx * target.width()
        cy = target.center().y() + dy * target.height()
        tw, th = target.width() * scale, target.height() * scale
        target = QRectF(cx - tw / 2, cy - th / 2, tw, th)
    shape = fx.get("shape", "rectangle")
    unit = canvas.width() / 1920 if sticker else min(canvas.width(), canvas.height()) / 1080
    radius = max(0., fx.get("radius", 0)) * (target.width() / 1920 if sticker else unit)
    if fx.get("type")=="video" and "mask_radius" in fx:
        radius=min(target.width(),target.height())*clamp(fx["mask_radius"],0.,.5) if shape=="rounded" else 0.
    elif shape == "rounded" and radius == 0:
        radius = min(target.width(), target.height()) * .09
    transform = QTransform()
    center = target.center()
    if animation == "native":
        dx, dy, ratio = fx["_layer_transform"]
        transform.translate(dx * canvas.width(), dy * canvas.height())
    elif animation.startswith("slide"):
        leading = min(-.85, -.06 - max(fx.get("w", .28), .02) / 2)
        trailing = 1 - leading
        x = leading if "Left" in animation else trailing if "Right" in animation else None
        y = (leading if animation == "slideUp" or "Top" in animation else
             trailing if animation == "slideDown" or "Bottom" in animation else None)
        transform.translate(0. if x is None else (canvas.width() * x - center.x()) * (1 - progress),
                          0. if y is None else (canvas.height() * y - center.y()) * (1 - progress))
    transform.translate(center.x(), center.y())
    transform.rotate(float(fx.get("rotation", 0)))
    if animation in ("native", "pop"):
        if animation == "pop":
            ratio = .72 + .28 * progress
        transform.scale(ratio, ratio)
    if animation == "rise":
        transform.translate(0, .18 * target.height() * (1 - progress))
    transform.translate(-center.x(), -center.y())
    overlay_bounds(renderer.geometry, fx, transform.mapRect(target))
    if measure and sticker and renderer.geometry is not None and fx.get("id") is not None:
        pivot = transform.map(center)
        factor = ratio if animation in ("native", "pop") else 1.
        renderer.geometry.setdefault("sticker_boxes", {})[fx["id"]] = (
            pivot.x(), pivot.y(), target.width() * factor, target.height() * factor,
            float(fx.get("rotation", 0)))
    if measure:
        return
    with painting(canvas) as painter:
        painter.setOpacity(alpha)
        painter.setWorldTransform(transform)
        outline = shaped(target, radius, shape == "circle")
        _shadow(painter, outline, fx, unit, frame if card else None)
        if radius or shape == "circle":
            painter.setClipPath(outline)
        painter.drawImage(target, frame, src)
        if fx.get("border", 0) > 0:
            painter.setClipping(False)
            line = max(.5, clamp(fx["border"], 0., 60.) * unit)
            if sticker and shape != "circle":
                gap = line/2
                outline = shaped(target.adjusted(-gap, -gap, gap, gap), radius + gap, shape == "circle")
            painter.strokePath(outline, QPen(color(fx.get("border_color", "#FFFFFF")), line))


def _video_target(project, layers):
    upper = next((fx for fx in reversed(layers) if fx.get("type") == "video"), None)
    zooms = ()
    if upper and any(fx["type"] == "zoom" and fx.get("target") == "video" for fx in layers):
        zooms = [e for e in project.get("effects", ()) if e["type"] == "zoom" and e.get("target") == "video"]
    return upper, zooms


def measure_layers(canvas, viewer, style, layers, t, layout, pose):
    """Use the same fitted rectangles and title raster as painting, without a canvas allocation."""
    _redactions(canvas, layers, t, layout, pose, viewer.geometry, measure=True)
    upper, zooms = _video_target(viewer.project, layers)
    caption = key = None
    for item in layers:
        kind = item["type"]
        if kind in ("video", "image") or (kind == "motion" and item.get("path")) or (
                kind == "text" and item.get("face")):
            try:
                _visual(canvas, viewer, item, t, zooms if item is upper else (), measure=True)
            except (OSError, RuntimeError, ValueError):
                # An offline sticker should not disable picking the other tracks.
                continue
        elif kind == "key" and item.get("activity"):
            key = item
        elif kind == "motion" and (item.get("source_html") or item.get("html_path")):
            continue
        elif kind in ("text", "subtitle", "motion", "key"):
            rect = draw_title(None, item, t, viewer._text, canvas=canvas)
            overlay_bounds(viewer.geometry, item, rect)
            if kind == "subtitle":
                caption = rect
    if key:
        from .keycaps import key_layout
        placement = key_layout(viewer.project, key, style, t, canvas.width(), canvas.height(), viewer._text, caption)
        if placement:
            viewer.geometry["key"] = list(placement[0].getRect())
            overlay_bounds(viewer.geometry, key, placement[0])


def composite_layers(canvas, renderer, style, layers, t, camera, camera_time, zoom,
                     layout=None, pose=None, main_frame=None):
    if any(fx["type"] == "blur" for fx in layers):
        _redactions(canvas, [fx for fx in layers if fx["type"] == "blur"], t, layout, pose, renderer.geometry)
    primary=bool(style.get("_camera_only") and style.get("camera_fullscreen"))
    behind = style.get("camera_behind") or primary
    host = camera_host(layers, t, camera_only_full=primary,canvas_ratio=canvas.width()/canvas.height())
    matte = None
    if host:
        if host.get("camera_mode") == "hidden":
            camera = None
        elif slot_for(host):
            behind = not host["cameraSlot"].get("aboveGraphics", True)
        else:
            behind = host["camera_mode"] == "behind"
            if not behind:
                style = style | {"camera_fullscreen": False}
    blur, blur_camera = style.get("_sticker_blur", (0., 0.))
    for item in layers:
        if "_transition" in item:
            continue
        if item.get("backdrop_blur", 0) > 0:
            strength = clamp(item["backdrop_blur"], 0, 96) * visual_transition(item, t)[2]
            if item.get("blur_camera"):
                blur_camera = max(blur_camera, strength)
            blur = max(blur, strength)

    def draw_camera():
        # Opting into camera blur changes only the isolated camera layer,
        # never its stacking order relative to a sticker or video.
        if not camera or camera_time < 0:
            return None
        if blur_camera <= .01:
            return _camera(canvas, renderer, style, camera, camera_time, zoom, t, host)
        from .native_chrome import merge
        camera_layer = surface(canvas.width(), canvas.height(), False)
        slot_matte = _camera(camera_layer, renderer, style, camera, camera_time, zoom, t, host)
        _sticker_blur(camera_layer, blur_camera)
        merge(canvas, camera_layer)
        return slot_matte

    if behind and host is None:
        draw_camera()
    spots = [fx for fx in layers if fx["type"] == "spotlight"]
    if spots:
        _redactions(canvas, spots, t, layout, pose, renderer.geometry)
    _sticker_blur(canvas, blur)
    upper, zooms = _video_target(renderer.project, layers)
    for fx in layers:
        kind = fx.get("type")
        if fx is host and behind:
            matte = draw_camera()
        if kind == "motion" and fx.get("path"):
            composite_slot(canvas, renderer, fx, t, main_frame, matte if fx is host else None, _visual)
        elif kind in ("image", "video") or (kind == "text" and fx.get("face")):
            _visual(canvas, renderer, fx, t, zooms if fx is upper else ())
        elif kind == "motion" and (fx.get("html_path") or fx.get("source_html")):
            continue
        elif kind == "key" and fx.get("activity"):
            continue
        elif kind in ("motion", "text", "key"):
            with painting(canvas) as painter:
                rect = draw_title(painter, fx, t, renderer._text)
                overlay_bounds(renderer.geometry, fx, rect)
        if fx is host and not behind:
            draw_camera()
    if host is None and not behind:
        draw_camera()
    if style["opening"] != "none" and t < style["opening_duration"]:
        from .opening import opening,opening_focus
        if layout is not None and "_scene" not in style:
            style["opening_x"],style["opening_y"]=opening_focus(renderer.project,layout)
        opening(canvas, style, t, renderer._text)
    caption = key = None
    for fx in layers:
        if fx.get("type") == "subtitle":
            with painting(canvas) as painter:
                caption = draw_title(painter, fx, t, renderer._text)
                overlay_bounds(renderer.geometry, fx, caption)
        elif fx.get("type") == "key" and fx.get("activity"):
            key = fx
    if key:
        from .keycaps import draw_key
        draw_key(canvas, renderer, key, style, t, caption)

