"""Placement of a paused HTML motion in a composited Windows canvas."""

from __future__ import annotations

from math import ceil, floor

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QTransform, QPolygonF

from engine.geometry import clamp, fit_box, source_time, visual_transition


def video_spec(project, item):
    """Use the aspect and rate of the baked motion even if the project was resized."""
    w, h = item.get("html_size") or (project["width"], project["height"])
    return dict(
        width=int(w), height=int(h), fps=float(item.get("html_fps") or project["fps"])
    )


def frame_time(project, item, at):
    rate = video_spec(project, item)["fps"]
    frame = floor(source_time(item, at) * rate + 1e-7)
    seconds = item.get("html_duration") or item.get("source_duration")
    if seconds:
        last = max(0, ceil(seconds * rate - 1e-7) - 1)
        frame = frame % (last + 1) if item.get("loop") else min(frame, last)
    return frame / rate


class Placement:
    """CSS viewport to canvas and back, including clip transforms and fitting."""

    def __init__(self, frame: QRectF, item, background, t):
        self.frame = QRectF(frame)
        self.viewport = QRectF(0, 0, background["w"], background["h"])
        width = frame.width() * clamp(item.get("w", 1), 0.001, 8)
        height = frame.height() * clamp(item.get("h", 1), 0.001, 8)
        mode = item.get("fit", "contain")
        if item.get("shape") == "circle":
            mode = "cover"
            width = height = min(width, height)
        box = QRectF(0, 0, width, height)
        box.moveCenter(
            frame.topLeft()
            + QPointF(
                frame.width() * item.get("x", 0.5), frame.height() * item.get("y", 0.5)
            )
        )
        x, y, w, h = item.get("crop") or (0.0, 0.0, 1.0, 1.0)
        x, y = clamp(x, 0.0, 0.99999), clamp(y, 0.0, 0.99999)
        w, h = clamp(w, 0.00001, 1 - x), clamp(h, 0.00001, 1 - y)
        mirror = item.get("mirror", False)
        if mirror:
            x = 1 - x - w
        view_w, view_h = self.viewport.width(), self.viewport.height()
        fx, fy = clamp(item.get("focus_x", 0.5)), clamp(item.get("focus_y", 0.5))
        src, dest = fit_box(
            view_w * w, view_h * h, width, height, mode=mode, focus_x=fx, focus_y=fy
        )
        zoom = clamp(float(item.get("content_scale", 1)), 1.0, 10.0)
        sw, sh = src.width() / zoom, src.height() / zoom
        left, top = (
            x * view_w + (view_w * w - sw) * fx,
            y * view_h + (view_h * h - sh) * fy,
        )
        dest.translate(box.topLeft())
        self.box = dest
        preset, progress, _ = visual_transition(item, t)
        center = dest.center()
        transform = QTransform()
        if preset.startswith("slide"):
            leading = min(
                -0.85, -0.06 - max(item.get("w", 1.0), item.get("h", 1.0)) / 2.0
            )
            trailing = 1 - leading
            x = leading if "Left" in preset else trailing if "Right" in preset else None
            y = (
                leading
                if preset == "slideUp" or "Top" in preset
                else trailing
                if preset == "slideDown" or "Bottom" in preset
                else None
            )
            transform.translate(
                0
                if x is None
                else (frame.x() + frame.width() * x - center.x()) * (1 - progress),
                0
                if y is None
                else (frame.y() + frame.height() * y - center.y()) * (1 - progress),
            )
        transform.translate(center.x(), center.y())
        transform.rotate(float(item.get("rotation", 0)))
        if preset == "pop":
            transform.scale(0.72 + 0.28 * progress, 0.72 + 0.28 * progress)
        elif preset == "rise":
            transform.translate(0.0, 0.18 * dest.height() * (1 - progress))
        transform.translate(-dest.width() / 2, -dest.height() / 2)
        transform.scale(dest.width() / sw, dest.height() / sh)
        transform.translate(-left, -top)
        if mirror:
            transform.translate(view_w, 0)
            transform.scale(-1, 1)
        self.map = transform
        self.inverse, self.invertible = transform.inverted()
        self.clip = transform.mapRect(
            QRectF(view_w - left - sw if mirror else left, top, sw, sh)
        ).intersected(frame)

    @classmethod
    def main_track(cls, frame, geometry, background):
        """Use exactly the same crop, orientation and projection as the preview."""
        matrix, corners = geometry.get("source_transform"), geometry.get("screen_quad")
        if matrix is None or not corners:
            return None
        transform = matrix if isinstance(matrix, QTransform) else QTransform(*matrix)
        self = cls.__new__(cls)
        self.frame = QRectF(frame)
        self.viewport = QRectF(0, 0, background["w"], background["h"])
        if self.viewport.isEmpty():
            return None
        normalize = QTransform.fromScale(1 / self.viewport.width(), 1 / self.viewport.height())
        translate = QTransform.fromTranslate(frame.x(), frame.y())
        self.map = normalize * transform * translate
        self.inverse, self.invertible = self.map.inverted()
        if not self.invertible:
            return None
        self.polygon = QPolygonF([QPointF(x, y) + frame.topLeft() for x, y in corners])
        self.box = self.polygon.boundingRect()
        self.clip = self.box.intersected(frame)
        return self

    def rect(self, row):
        raw = QRectF(row["x"], row["y"], row["w"], row["h"])
        if hasattr(self, "polygon"):
            return self.map.map(QPolygonF(raw)).intersected(self.polygon).boundingRect().intersected(self.frame)
        return self.map.mapRect(raw).intersected(self.clip)

    def css_delta(self, delta, origin=QPointF()):
        return self.inverse.map(origin + delta) - self.inverse.map(origin)

    def pick(self, rows, point, edits):
        """Prefer the smallest enclosing element, then the uppermost at equal area."""
        if not self.clip.contains(point):
            return None
        if hasattr(self, "polygon") and not self.polygon.containsPoint(point, Qt.FillRule.OddEvenFill):
            return None
        hits = []
        for i, row in enumerate(rows):
            if (
                row["kind"] == "background"
                or edits.get(row["key"], {}).get("hidden")
                or not row.get("visible", True)
            ):
                continue
            # MotionElementEditingLayer grows the visible box by three canvas
            # points on every side, independent of the page zoom and crop.
            box = self.rect(row)
            hit = box.adjusted(-3, -3, 3, 3)
            if not box.isEmpty() and hit.contains(point):
                hits.append((hit.width() * hit.height(), -i, row["key"]))
        return min(hits)[2] if hits else None
