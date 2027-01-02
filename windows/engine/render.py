"""A renderer instance belongs to one preview, export or cache worker."""
from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import replace

import cv2
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QTransform

from .drawing import (Backdrop, Shadow, blurred, decoration, painting, surface)
from .errors import EngineError
from .geometry import Layout, clamp
from .inspection import empty, scene, screen_bounds
from .media import MediaPool, image_as_array
from . import optics
from .sync import stamp


def _screen_image(frame, source):
    x, y, w, h = source.x, source.y, source.w, source.h
    if source.correction:
        from .media_rotation import orient
        frame = orient(frame, (x, y, w, h), source.correction)
        x, y, w, h = 0., 0., 1., 1.
    if source.rotation or source.mirror:
        if (x, y, w, h) != (0, 0, 1, 1):
            rect = QRectF(x * frame.width(), y * frame.height(), w * frame.width(),
                          h * frame.height()).toAlignedRect().intersected(frame.rect())
            frame = frame.copy(rect)
        if source.rotation:
            frame = frame.transformed(QTransform().rotate(source.rotation))
        if source.mirror:
            frame = frame.flipped(Qt.Orientation.Horizontal)
        x, y, w, h = 0., 0., 1., 1.
    u = source.cover
    return frame, QRectF((x + u.x() * w) * frame.width(), (y + u.y() * h) * frame.height(),
                         u.width() * w * frame.width(), u.height() * h * frame.height())


class Renderer:
    """Random-access video compositor using the same scene graph at every size.

    Draws fresh output buffers, so the receiver may retain a previous frame.
    All temporal state is a decoding optimization. The rendered result does not
    depend on the order or frequency of calls to render().
    """
    def __init__(self, project: dict):
        self.project = project
        self.geometry = empty()
        self.media = MediaPool()
        self.backdrop = Backdrop()
        self.shadow = Shadow()
        self.camera_shadow = Shadow()
        self._pointer = OrderedDict()
        self._text = OrderedDict()
        self._playback = None
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def update(self, project: dict):
        self.project = project

    def close(self):
        if self._playback is not None:
            self._playback.close()
            self._playback = None
        self.media.close()
        self._pointer.clear()
        self._text.clear()
        self.backdrop = self.shadow = self.camera_shadow = None
        self._closed = True

    def preview(self, t: float, width: int, height: int, fps: float | None = None) -> np.ndarray:
        """Use an exact matching preview when playing. Otherwise compose live."""
        if self._closed:
            raise EngineError("渲染器已经关闭。")
        if self.project.get("_cache"):
            from .cache import PreviewPlayback
            if self._playback is None or self._playback.config != self.project["_cache"]:
                if self._playback:
                    self._playback.close()
                self._playback = PreviewPlayback(self.project)
                self._playback.display_transfer=self.media.display_transfer
            result = self._playback.frame(self.project, t, width, height, fps)
            if result is not None:
                return result
        return self.render(t, width, height)

    def _render_card(self, canvas, frame, layout, pose, style, pointer, pointer_time):
        if pose.opacity <= 0:
            return
        from .native_chrome import compose_screen,project_screen
        card=decoration(pose,style)
        outer,outer_radius=card[:2]
        image, crop = _screen_image(frame, layout.source)
        if pose.defocus and "_scene" not in style:
            image = blurred(image, pose.defocus * min(image.width(), image.height()) / 1080)
        if pose.projection.isIdentity() or not project_screen(canvas,style,pose,card,image,crop):
            shadow=None
            if style["shadow"] and not layout.full_bleed:
                shadow=self.shadow.coverage(layout.width,layout.height,outer.getRect(),outer_radius,
                                            pose.units*22,pose.units*12)
            compose_screen(canvas,style,pose,card,image,crop,shadow)
        if pointer is not None:
            with painting(canvas) as painter:
                pointer.paint(painter, layout, pose, style, pointer_time, float(self.project.get("fps",30)))

    def _exposure(self, canvas, style, layout, effects, t, pose, point):
        strength = clamp(float(style.get("motion_blur", 0)))
        if strength > .001:
            dt = 1 / max(float(self.project.get("fps", 30)), 1) * .5
            before = layout.pose(effects, style, t - dt, point)
            after = layout.pose(effects, style, t + dt, point)
            # A short, deterministic shutter centered at this PTS. Screen
            # cuts never sample a neighboring recording into the present one.
            if before.rect != after.rect or before.projection != after.projection:
                pixels = image_as_array(canvas)
                h, w = pixels.shape[:2]
                current = pose.project(.5, .5)
                current_w = max(1., pose.rect.width())
                basis = pixels.copy()
                for i, neighbor in enumerate((before, after)):
                    target = neighbor.project(.5, .5)
                    scale = 1 + clamp(neighbor.rect.width() / current_w - 1, -.035, .035) * strength
                    dx = clamp(target.x() - current.x(), -32, 32) * strength
                    dy = clamp(target.y() - current.y(), -32, 32) * strength
                    matrix = np.array([[scale, 0, current.x() * (1 - scale) + dx],
                                       [0, scale, current.y() * (1 - scale) + dy]], np.float32)
                    sample = cv2.warpAffine(basis, matrix, (w, h), borderMode=cv2.BORDER_REPLICATE)
                    alpha = .22 * strength / (1 + i * .22 * strength)
                    cv2.addWeighted(pixels, 1 - alpha, sample, alpha, 0., dst=pixels)

    def _compose(self, t, width, height):
        project = self.project
        length = float(project.get("duration", 0))
        self.geometry = empty()
        t, clip, style, layers, screen_alpha, source = scene(project,t,width,height)
        camera = clip.get("camera") if clip and style["camera_visible"] else ""
        if camera and getattr(self.media, "parallel_camera", False):
            self.media.prepare_camera(camera, stamp(clip, "camera", source))
        effects = project.get("effects", ())
        pose = None
        layout = None
        frame = None
        if (not clip or not clip.get("path")) and style["screen_visible"]:
            canvas = surface(width, height)
        else:
            if clip and clip.get("path") and (style["screen_visible"] or style["background"] == "blur"):
                crop = clip.get("crop") or (0, 0, 1, 1)
                zoom = max((item.get("scale", 2.) for item in layers
                            if item["type"] in ("zoom", "tilt") and item.get("target") != "video"), default=1.)
                limit = math.ceil(max(width, height) * max(1., style["scale"] * zoom)
                                  / max(.001, min(crop[2], crop[3])))
                video_time = stamp(clip, "path", source)
                if clip.get("id") in project.get("_title_frames", {}):
                    frame = project["_title_frames"][clip["id"]]
                elif video_time >= 0.:
                    frame = self.media.frame(clip["path"], video_time, limit=limit)
            if frame is not None and style["screen_visible"]:
                layout = Layout.create(frame.width(), frame.height(), clip, style, width, height)
                pointer, position = None, None
                pointer_time = stamp(clip, "pointer", source)
                if pointer_time >= 0 and clip.get("pointer") and (style["cursor"] != "none" or
                        any(e.get("follow") for e in layers)):
                    from .pointer import PointerTrack
                    path = str(clip["pointer"])
                    if path not in self._pointer:
                        if len(self._pointer) >= 4:
                            self._pointer.popitem(last=False)
                        self._pointer[path] = PointerTrack(path)
                    pointer = self._pointer[path]
                    self._pointer.move_to_end(path)
                    position = pointer.position(pointer_time, style)
                pose = layout.pose(effects, style, t, position)
                if screen_alpha < 1.:
                    pose = replace(pose, opacity=pose.opacity * screen_alpha)
                screen_bounds(self.geometry, pose, layout)
                canvas = self.backdrop.draw(style, self.media, t, width, height, frame)
                if "_scene" in style:
                    from .native_scene import optical
                    isolated=optical(style,width,height)
                else:
                    isolated = optics.resolve(style, project.get("screen_effects") or (), layers, t, length)
                screen = surface(width, height, False) if isolated else canvas
                self._render_card(screen, frame, layout, pose, style, pointer, pointer_time)
                if isolated:
                    # Blur sticks to the video plane. Spotlight dims the complete
                    # base picture once, after any lens and backdrop processing.
                    masks = [e for e in layers if e["type"] == "blur" and e.get("space") == "source"]
                    if masks:
                        from .overlays import _redactions
                        _redactions(screen, masks, t, layout, pose, self.geometry)
                        layers = [e for e in layers if e not in masks]
                    if "_scene" in style:
                        from .native_optics import run
                        run(screen,style["_scene"],t)
                    else:
                        self._exposure(screen, style, layout, effects, t, pose, position)
                        optics.apply(screen, style, layout, pose, layers, t, position)
                    from .native_chrome import merge
                    merge(canvas,screen)
                    if "_scene" in style:
                        run(canvas,style["_scene"],t,depth=True)
            else:
                canvas = self.backdrop.draw(style, self.media, t, width, height, frame)
        if layers or camera or style["opening"] != "none":
            from .overlays import composite_layers
            composite_layers(canvas, self, style, layers, t, camera, stamp(clip, "camera", source),
                             pose.zoom if pose else 1, layout, pose, frame if style["screen_visible"] else None)
        return cv2.cvtColor(image_as_array(canvas), cv2.COLOR_BGRA2BGR)

    def render(self, t: float, width: int, height: int) -> np.ndarray:
        """Return H×W×3 BGR uint8. Missing media is never silently replaced."""
        if self._closed:
            raise EngineError("渲染器已经关闭。")
        try:
            w, h, t = int(width), int(height), float(t)
            if not 1 <= w <= 8192 or not 1 <= h <= 8192 or not math.isfinite(t):
                raise EngineError("请使用有效的画布尺寸和预览时间。")
            return self._compose(t, w, h)
        except EngineError:
            raise
        except (KeyError, TypeError, ValueError, ArithmeticError, cv2.error, RuntimeError) as exc:
            raise EngineError(f"在 {t} 秒处无法合成画面：{exc}") from exc

