"""Transitions inside an inspector page, independent of its navigation stack."""
from __future__ import annotations

from contextlib import contextmanager

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from ui_motion import Motion, reduced
from .theme import clear, ink


def replace_body(ui, keep, inputs, build, *, offset=None):
    """Keep the header, live segmented control and any preview above it."""
    root = ui.page_form
    ui.end_section()
    while root.count() > keep:
        item = root.takeAt(keep)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())
    ui.inputs = inputs.copy()
    ui.group_buttons.clear()
    ui.inline_groups.clear()
    build()
    ui.end_section()
    root.addStretch(1)
    ui.adjust_form()
    current = ui.inputs

    def settle():
        if current is not ui.inputs:
            return
        # Qt polishes newly mounted controls on the next event loop pass.
        # Their actual height now includes responsive thumbnail grids.
        ui.adjust_form()
        root.activate()
        if offset is not None:
            ui.viewport.verticalScrollBar().setValue(offset)

    QTimer.singleShot(0, ui, settle)


@contextmanager
def change(ui, tabs, *, below=False, shift=0):
    """Capture the actual presented body, including a mid-flight reversal."""
    from .inspector_navigation import snapshot
    ui.navigation.clear()
    area = ui.viewport
    top = tabs.mapTo(area, QPoint(0, tabs.height() + 8)).y() if below else 0
    animate = not reduced() and area.isVisible() and tabs.isVisible() and top < area.height()
    if animate:
        previous = snapshot(area)
    active = getattr(area, "_tab_swap", None)
    if active:
        active.finish()
    yield
    if animate and tabs.isVisible() and not previous.isNull():
        _BodySwap(area, tabs, max(0, top), previous, shift)


class _BodySwap(QWidget):
    """A passive layer over the scroll area. The real controls stay interactive."""
    def __init__(self, area, tabs, top, previous, shift):
        super().__init__(area)
        area._tab_swap = self
        self.tabs = tabs
        self.shift = shift
        self.previous = previous
        self.arriving = None
        self.progress = 0.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(area.rect().adjusted(0, top, 0, 0))
        tabs.installEventFilter(self)
        area.installEventFilter(self)
        area.verticalScrollBar().sliderPressed.connect(self.finish)
        area.viewport().installEventFilter(self)
        self.show()
        self.raise_()
        if shift:
            # AppPageSwap owns only the changing background source.
            from .inspector_navigation import curve
            self.animation = QVariantAnimation(self)
            self.animation.setDuration(175)
            self.animation.setEasingCurve(curve(.25, .18, .2, 1.))
            self.animation.setStartValue(0.)
            self.animation.setEndValue(1.)
            self.animation.valueChanged.connect(self.present)
            self.animation.start()
        else:
            self.animation = Motion(self, "snappy", self.present)
            self.animation.play()
        self.animation.finished.connect(self.finish)

    def eventFilter(self, source, event):
        if event.type() in (QEvent.Type.Hide, QEvent.Type.Wheel) or (
                event.type() == QEvent.Type.Resize and source is self.parentWidget()):
            self.finish()
        return False

    def finish(self):
        area = self.parentWidget()
        if area._tab_swap is not self:
            return
        area._tab_swap = None
        self.animation.stop()
        self.tabs.removeEventFilter(self)
        area.removeEventFilter(self)
        area.viewport().removeEventFilter(self)
        area.verticalScrollBar().sliderPressed.disconnect(self.finish)
        self.hide()
        self.deleteLater()

    def present(self, fraction):
        self.progress = min(1., max(0., fraction))
        if self.shift and self.arriving is None and .44 < self.progress < 1:
            # Capture only once the incoming grid is visible and laid out.
            # Its wallpaper thumbnails may arrive during the transition.
            from .inspector_navigation import snapshot
            self.arriving = snapshot(self.parentWidget().viewport())
        self.update()

    def paintEvent(self, event):
        p = self.progress
        with QPainter(self) as painter:
            if not self.shift:
                # Standard SwiftUI identity replacement. Fade the old surface
                # over the live one, retaining full coverage at every sample.
                painter.setOpacity(1 - p)
                painter.drawPixmap(0, -self.y(), self.previous)
                return
            # AppPageMotion.swift: only the incoming page moves. Both weights
            # and the translation use the same interpolated sample.
            painter.fillRect(self.rect(), QColor(ink.sheet))
            painter.setOpacity(max(0., (.56 - p) / .56))
            painter.drawPixmap(0, -self.y(), self.previous)
            if self.arriving is not None:
                painter.setOpacity(max(0., (p - .44) / .56))
                painter.drawPixmap(QPointF((1 - p) * self.shift, -self.y()), self.arriving)
