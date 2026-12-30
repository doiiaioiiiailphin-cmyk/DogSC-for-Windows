"""The inset content of EditorDisclosure, using its recorded standard transition."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from ui_motion import Motion, reduced

from .inspector_disclosure import Chevron, disclosure_button
from .measurements import data
from .theme import col, tr


class DisclosureBody(QWidget):
    """Keep a full size content widget under a clipped, animated viewport."""

    def __init__(self, title, expanded, changed, *, detail=None, bottom=8):
        super().__init__()
        self.expanded = bool(expanded)
        self.changed = changed
        self.detail = detail
        self.header = disclosure_button(title, detail, self.expanded, self.toggle)
        self.header.setMinimumWidth(1)
        self.arrow = self.header.findChild(Chevron)
        self.clip = QWidget()
        self.inner = QWidget(self.clip)
        margin = data()["gaps"]["expandedButton"]
        self.column = col(self.inner, (margin, 4, margin, bottom), 12)
        self.column.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.fade = None
        self.motion = Motion(self, "standard", self._update, float(self.expanded))
        self.motion.finished.connect(self._settle)
        layout = col(self, gap=0)
        layout.addWidget(self.header)
        layout.addWidget(self.clip)
        self.inner.installEventFilter(self)
        self.clip.installEventFilter(self)
        self._settle()

    def _resize(self):
        natural = self.column.sizeHint().height()
        self.inner.resize(max(1, self.clip.width()), natural)
        height = max(0, round(natural * self.motion.current))
        if self.clip.minimumHeight() != height or self.clip.maximumHeight() != height:
            self.clip.setFixedHeight(height)

    def eventFilter(self, widget, event):
        if (
            widget is self.inner
            and event.type() == QEvent.Type.LayoutRequest
            or widget is self.clip
            and event.type() == QEvent.Type.Resize
        ):
            self._resize()
        return False

    def _update(self, fraction):
        if self.fade is not None:
            self.fade.setOpacity(max(0.0, min(1.0, fraction)))
        self._resize()

    def _settle(self):
        self.motion.current = float(self.expanded)
        self.clip.setVisible(self.expanded)
        if self.fade is not None:
            self.inner.setGraphicsEffect(None)
            self.fade = None
        self.clip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._resize()

    def toggle(self):
        self.expanded = not self.expanded
        self.changed(self.expanded)
        state = tr("已展开" if self.expanded else "已折叠")
        self.header.setAccessibleDescription(tr("，").join(filter(None, (tr(self.detail), state))))
        self.arrow.expanded = self.expanded
        if reduced() or not self.isVisible():
            self.motion.stop()
            self.arrow.rotate.play(float(self.expanded), start=float(self.expanded))
            self._settle()
            return
        if self.fade is None:
            self.fade = QGraphicsOpacityEffect(self.inner)
            self.inner.setGraphicsEffect(self.fade)
            self.clip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.clip.show()
        self.arrow.rotate.play(float(self.expanded))
        self.motion.play(float(self.expanded))

    def hideEvent(self, event):
        if self.fade is not None:
            self.motion.stop()
            self.arrow.rotate.play(float(self.expanded), start=float(self.expanded))
            self._settle()
        super().hideEvent(event)
