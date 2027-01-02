"""Exact entry and mixed values for EditorInspectorParameterReadout."""

from __future__ import annotations

import math
import re

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QLineEdit
from shiboken6 import isValid

from .measured_text import measured_line
from .theme import ink, tr


def parse_number(text):
    """EditorSliderValueFormat.value. Values remain in the visible slider units."""
    stripped = re.sub(r"[％%×x倍秒s°度]", "", text.strip().lower())
    stripped = stripped.strip().replace("，", ".").replace(",", ".")
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?", stripped):
        return None
    value = float(stripped)
    return value if math.isfinite(value) else None


class MixedReadout(QObject):
    """Retain the layout of the value box while entering unit-free text.

    A QDoubleSpinBox reserves its suffix even when its text is the mixed
    marker. Giving the editable draft its own field avoids treating the
    marker as a unit or silently replacing a pasted value by the first clip.
    """

    def __init__(self, bar, edit, refresh, reset, *, doc, title, preview, rollback=None, owner=None):
        super().__init__(edit)
        self.bar, self.edit = bar, edit
        self.owner = owner
        self.refresh, self.reset = refresh, reset
        self.doc, self.title = doc, title
        self.preview, self.rollback = preview, rollback
        self.draft = self.gesture = None
        self.active = self.invalid = False
        bar.resetRequested.connect(self.reset)
        edit.installEventFilter(self)
        edit.lineEdit().installEventFilter(self)
        edit.setToolTip(tr("点击输入%@").replace("%@", tr(title)))

    def layout_draft(self):
        # EditorInspectorParameterReadout overlays the 12pt entry on a
        # persistent well. Its 7pt padding is outside the text field.
        bounds = measured_line("", 12)[0]
        h = min(self.edit.height(), bounds[0] if bounds else 15)
        self.draft.setGeometry(7, (self.edit.height() - h + 1) // 2, max(1, self.edit.width() - 14), h)

    def _begin(self):
        if self.active or not self.edit.isEnabled():
            return
        if self.draft is None:
            self.draft = QLineEdit(self.edit)
            self.draft.setAccessibleName(tr("输入%@").replace("%@", tr(self.title)))
            self.draft.setAlignment(self.edit.alignment())
            self.draft.installEventFilter(self)
            self.draft.textEdited.connect(self._update)
        self.active = True
        self.invalid = False
        self.original = (self.edit.value(), self.bar._precise, self.bar.property("mixed"))
        self.normal = "font-size:12px;font-weight:500;min-height:0;padding:0;border:0;background:transparent;"
        self.draft.setStyleSheet(self.normal)
        self.layout_draft()
        self.draft.setText(self.edit.textFromValue(self.edit.value()))
        with QSignalBlocker(self.edit):
            self.edit.lineEdit().hide()
            self.draft.show()
            self.draft.raise_()
            self.draft.setFocus()
            self.draft.selectAll()
        self.bar.setEnabled(False)
        if hasattr(self.edit, "editing"):
            self.edit.editing.play(1.0)
        if self.owner is not None:
            from .parameters import reserve

            reserve(self.owner, self)

    def _update(self, text):
        value = parse_number(text)
        self.invalid = value is None
        if self.draft.styleSheet() != self.normal:
            self.draft.setStyleSheet(self.normal)
        if self.invalid:
            return
        if self.doc._gesture is None:
            self.doc.begin(tr(self.title))
            self.gesture = self.doc._gesture
        if self.gesture is not self.doc._gesture:
            return
        value = max(self.edit.minimum(), min(self.edit.maximum(), value))
        with QSignalBlocker(self.edit):
            self.edit.setValue(value)
        self.preview(value)

    def _finish(self, cancel=False):
        if not self.active:
            return
        self.active = False
        gesture, self.gesture = self.gesture, None
        self.draft.hide()
        self.edit.lineEdit().setVisible(not self.edit.property("sourceReadout"))
        self.bar.setEnabled(True)
        if hasattr(self.edit, "editing"):
            self.edit.editing.play(0.0)
        if gesture is not None and gesture is self.doc._gesture:
            if cancel:
                # The page may be disappearing because the user *already*
                # selected other clips. Roll back only the parameter preview,
                # leaving the new selection and current playback time alone.
                selected, position = self.doc.selection[:], self.doc.position
                with self.doc.edit(tr(self.title)):
                    self.doc.rewind_gesture()
                    self.doc.choose(*selected)
                    self.doc.position = position
                value, position, mixed = self.original
                with QSignalBlocker(self.edit), QSignalBlocker(self.bar):
                    self.edit.setValue(value)
                    self.bar.setValue(position)
                    self.bar.setProperty("mixed", mixed)
                if self.rollback:
                    self.rollback(mixed)
            self.doc.commit()
        if self.owner is not None:
            from .parameters import release

            release(self.owner, self, cancel and gesture is not None)
        self.refresh()

    def _key(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.invalid:
                self.draft.setStyleSheet(
                    self.normal + f"border:1px solid {ink.signal};border-radius:7px;color:{ink.signal};"
                )
            else:
                self._finish()
            return True
        if key == Qt.Key.Key_Escape:
            self._finish(cancel=True)
            return True
        return False

    def _refresh_visible(self):
        # A pending Show/FocusOut can outlive the page that queued it.
        if isValid(self.edit) and self.edit.isVisible() and isValid(self.bar):
            self.refresh()

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.draft:
            if kind == QEvent.Type.KeyPress:
                return self._key(event)
            if kind == QEvent.Type.FocusOut:
                self._finish(cancel=self.invalid)
            return False
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._begin()
            return True
        if kind == QEvent.Type.KeyPress:
            if not self.active and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F2):
                self._begin()
                return True
            if self.active or event.text() or key_is_edit(event.key()):
                self._begin()
                if not self.active:
                    return False
                if not self._key(event):
                    # A rejected key sent through QApplication would bubble
                    # from the child editor straight back to this filter.
                    self.draft.keyPressEvent(event)
                return True
        if obj is self.edit:
            if kind == QEvent.Type.Hide:
                self._finish(cancel=True)
            elif kind in (QEvent.Type.Show, QEvent.Type.FocusOut):
                QTimer.singleShot(0, self, self._refresh_visible)
        return False


def key_is_edit(key):
    return key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_F2)
