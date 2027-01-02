"""Presentation of EditorInspectorNavigation, independent of the controls' clocks."""
from __future__ import annotations

from math import sqrt

from PySide6.QtCore import QCoreApplication, QEasingCurve, QEvent, QPoint, QPointF, QRect, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRegion
from PySide6.QtWidgets import QWidget

from ui_motion import reduced
from .theme import ink


def curve(x1, y1, x2, y2):
    result = QEasingCurve(QEasingCurve.Type.BezierSpline)
    result.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))
    return result


def snapshot(widget):
    """Capture just the visible surface at its native screen scale."""
    return widget.grab()


class Navigation(QWidget):
    """Composite the two visible surfaces while the new page is already interactive."""
    overview = ("home", "clip")

    def __init__(self, inspector):
        super().__init__(inspector)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.hide()
        self.animation = QVariantAnimation(self)
        self.animation.setEasingCurve(curve(.21, .74, .18, 1))
        self.animation.valueChanged.connect(self.present)
        self.animation.finished.connect(self.clear)
        self.page = self.detail = self.origin = None
        self.return_position = None
        self.source = None
        self.fraction = 0.
        self.front = self.base = None

    def clear(self):
        self.animation.stop()
        self.hide()
        self.front = self.base = None

    def present(self, fraction):
        self.fraction = fraction
        self.update()

    def scroll_position(self, page, keep):
        ui = self.parentWidget()
        bar = ui.viewport.verticalScrollBar()
        if self.page != page:
            if self.page in self.overview:
                self.return_position = (self.page, ui.clip_canvas, bar.value())
            if page in ("group", "effect"):
                self.return_position = None
            if page in self.overview and self.return_position:
                origin, canvas, offset = self.return_position
                self.return_position = None
                if (page, ui.clip_canvas) == (origin, canvas):
                    return offset
        return bar.value() if keep else 0

    def settle_layout(self):
        # Newly shown clip sections can still report their collapsed height.
        # Resolve their size hints and scrollbar width before positioning the
        # returning sheet. Only deliver layout requests for this scroll area.
        ui = self.parentWidget()
        for child in ui.content.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if child.isVisible() and child.layout():
                child.layout().activate()
                child.updateGeometry()
        ui.adjust_form()
        ui.form.activate()
        for widget in (ui.content, ui.viewport.viewport(), ui.viewport):
            QCoreApplication.sendPostedEvents(widget, QEvent.Type.LayoutRequest)
        ui.adjust_form()
        ui.form.activate()

    def row_origin(self, row):
        ui = self.parentWidget()
        if row and row.isVisible():
            pt = row.mapTo(ui, QPoint(34, row.height() // 2))
            if 48 <= pt.y() <= ui.height():
                return pt
        return None

    def begin(self, page, row):
        ui = self.parentWidget()
        old, self.page = self.page, page
        overview = self.overview
        if old in overview and page not in overview:
            self.source = (old, page, tuple(ui.doc.selection)) if row is not None else None
        elif old != page and page not in overview:
            self.source = None
        if (not ui.isVisible() or reduced() or old in (None, 'effect', 'group') or
                page in ('effect', 'group') or (old in overview) == (page in overview)):
            self.clear()
            return None
        opening = old in overview
        reversing = not self.isHidden() and (not opening or self.detail == page)
        start = self.fraction if reversing else float(not opening)
        self.clear()
        if opening:
            self.detail = page
            self.origin = self.row_origin(row)
        else:
            self.detail = old
            if self.source != (page, old, tuple(ui.doc.selection)):
                self.origin = None
        if abs(float(opening) - start) <= .001:
            return None
        if not opening:
            self.detail_rects()
        return opening, start, snapshot(ui)

    def detail_rects(self):
        ui = self.parentWidget()
        self.controls = QRect(ui.viewport.mapTo(ui, QPoint()), ui.viewport.size())
        for name in ('title', 'back', 'collapse_button'):
            child = getattr(ui, name)
            setattr(self, name, QRect(child.mapTo(ui, QPoint()), child.size()))

    def end(self, pending):
        if pending is None:
            return
        opening, start, before = pending
        ui = self.parentWidget()
        if not ui.isVisible() or reduced():
            return
        if opening:
            self.detail_rects()
        elif self.origin is not None:
            self.origin = self.row_origin(ui.home_rows.get(self.detail))
        after = snapshot(ui)
        self.base, self.front = (before, after) if opening else (after, before)
        self.setGeometry(ui.rect())
        self.raise_()
        self.show()
        duration = .335 + min(.095, self.origin.y() * .00019) if self.origin else .19
        self.animation.setDuration(round(duration * 1000 * sqrt(abs(float(opening) - start))))
        self.animation.setStartValue(start)
        self.animation.setEndValue(float(opening))
        self.fraction = start
        self.animation.start()

    def paintEvent(self, event):
        if not self.front:
            return
        f = self.fraction
        remaining = 1 - f
        offset = remaining * max(0, (self.origin.y() if self.origin else 42) - 25)
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor(ink.sheet))
            p.setOpacity(remaining)
            p.drawPixmap(0, 0, self.base)
            shadow = QLinearGradient(0, offset-12, 0, offset)
            shadow.setColorAt(0, QColor(0, 0, 0, 0))
            shadow.setColorAt(1, QColor(0, 0, 0, 22))
            p.setOpacity(1. if self.origin else f)
            p.fillRect(0, round(offset)-12, self.width(), 12, shadow)
            if self.origin:
                p.fillRect(0, round(offset), self.width(), self.height(), QColor(ink.sheet))
            p.save()
            p.translate(0, round(offset))
            fixed = QRegion(self.back) | QRegion(self.collapse_button)
            if self.origin:
                fixed |= QRegion(self.title)
                # InspectorControlsReveal only fades the scroll viewport.
                # The scope badge and divider travel with the solid header.
                p.setClipRegion(QRegion(self.rect()) - fixed - QRegion(self.controls))
                p.drawPixmap(0, 0, self.front)
                p.setClipRect(self.controls)
            else:
                p.setClipRegion(QRegion(self.rect()) - fixed)
            p.setOpacity(f)
            p.drawPixmap(0, 0, self.front)
            p.restore()
            if self.origin:
                p.save()
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                pt = self.title.topLeft() + QPoint(0, self.title.height() // 2)
                p.translate(pt.x() + (self.origin.x()-pt.x())*remaining, pt.y()+offset)
                scale = 1 - .25 * remaining
                p.scale(scale, scale)
                p.translate(-pt)
                p.setClipRect(self.title)
                p.drawPixmap(0, 0, self.front)
                p.restore()
            p.setClipRect(self.back)
            p.setOpacity(f)
            p.drawPixmap(0, 0, self.front)
            p.setClipRect(self.collapse_button)
            p.setOpacity(1.)
            p.drawPixmap(0, 0, self.front)
