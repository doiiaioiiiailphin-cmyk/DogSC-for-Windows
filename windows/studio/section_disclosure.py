"""EditorInspectorSection.swift. The same sampled wash drives all three changes."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRect, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsOpacityEffect

from ui_motion import Motion, reduced
from .theme import icon, ink, tr


class SectionDisclosure(QObject):
    """Animate the actual widgets, preserving their full layout during the fade."""

    def __init__(self, owner, key, head, arrow, slot, body_row):
        super().__init__(head)
        self.owner, self.key = owner, key
        self.head, self.arrow, self.slot = head, arrow, slot
        self.stack = slot.parentWidget().layout()
        self.margins = self.stack.contentsMargins()
        self.body_row = body_row
        self.spacing = self.stack.spacing()
        self.opened = owner.disclosures.get(key, True)
        self.fade = None
        self.motion = Motion(self, "wash", self._present, float(self.opened))
        self.motion.finished.connect(self._settle)
        head.clicked.connect(self.toggle)
        head.installEventFilter(self)
        self._remember()
        self.arrow.setFixedSize(12, 12)
        self._icon(float(self.opened))
        self.slot.setVisible(self.opened)
        self._bottom(float(self.opened))

    def _bottom(self, fraction):
        # EditorInspectorSection keeps 10pt below its last visible row.
        # The spacer inside the slot disappears when the slot is hidden.
        # Its shared divider (1pt) and layout gap (8pt) supply the other 9.
        m = self.margins
        self.stack.setContentsMargins(m.left(), m.top(), m.right(), m.bottom() + round(1 - fraction))

    def _remember(self):
        self.owner.disclosures[self.key] = self.opened
        self.head.setAccessibleDescription(tr("已展开" if self.opened else "已收起"))

    def _icon(self, fraction):
        if fraction in (0.0, 1.0):
            name = "chevronDown" if fraction else "chevron"
            self.arrow.setPixmap(icon(name, 12, ink.mark).pixmap(12, 12))
            return
        # Rotate the original AppLineIcon in its fixed-size slot. This must
        # not change the text width as the diagonal bounds grow and shrink.
        scale = self.arrow.devicePixelRatioF()
        side = round(12 * scale)
        source = icon("chevronDown", 12, ink.mark).pixmap(side, side)
        image = QPixmap(side, side)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(side * 0.5, side * 0.5)
            painter.rotate(-90 * (1 - fraction))
            painter.translate(-side * 0.5, -side * 0.5)
            painter.drawPixmap(0, 0, source)
        image.setDevicePixelRatio(scale)
        self.arrow.setPixmap(image)

    def toggle(self):
        self.opened = not self.opened
        self._remember()
        if reduced() or not self.head.isVisible():
            self.motion.stop()
            self._settle()
            return
        if self.fade is None:
            slot = self.slot
            self.limits = slot.minimumHeight(), slot.maximumHeight()
            self.interactive = not slot.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.natural = slot.sizeHint().height()
            slot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            if slot.isHidden():
                margins = self.body_row.contentsMargins()
                width = max(1, slot.parentWidget().width() - margins.left() - margins.right())
                slot.resize(width, self.natural)
                slot.show()
                slot.layout().activate()
                slot.layout().setGeometry(QRect(0, 0, width, self.natural))
            # Clipping the live slot leaves rows at their authored positions;
            # reducing a running layout would instead squeeze them together.
            slot.layout().setEnabled(False)
            self.fade = QGraphicsOpacityEffect(slot)
            slot.setGraphicsEffect(self.fade)
        self.motion.play(float(self.opened))

    def _present(self, fraction):
        self._icon(fraction)
        if self.fade is None:
            return
        self.fade.setOpacity(fraction)
        self._bottom(fraction)
        extent = round((self.natural + self.spacing) * fraction)
        self.slot.setFixedHeight(max(0, extent - self.spacing))
        self.stack.setSpacing(min(self.spacing, round((extent + self.spacing) * 0.5)))
        self._layout()

    def _layout(self):
        # Invalidate the inset row first, or QBoxLayout's old size hint
        # makes the scroll range lag one frame behind the section.
        self.body_row.invalidate()
        self.stack.invalidate()
        self.slot.parentWidget().updateGeometry()
        self.owner.adjust_form()

    def _settle(self):
        self.motion.current = float(self.opened)
        self._icon(self.motion.current)
        self._bottom(self.motion.current)
        self.slot.setVisible(self.opened)
        if self.fade is not None:
            self.slot.setGraphicsEffect(None)
            self.fade = None
            self.slot.setMinimumHeight(self.limits[0])
            self.slot.setMaximumHeight(self.limits[1])
            self.slot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not self.interactive)
            self.slot.layout().setEnabled(True)
            self.slot.layout().invalidate()
            self.stack.setSpacing(self.spacing)
        self._layout()

    def eventFilter(self, obj, event):
        if self.fade is not None and event.type() == QEvent.Type.Hide:
            self.motion.stop()
            self._settle()
        return False
