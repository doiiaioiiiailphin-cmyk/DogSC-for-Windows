"""Text draft lifecycle from EditorCommittingTextField in EditorAnimationInspector."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLineEdit, QSizePolicy

from ui_motion import continuous
from .measurements import data
from .theme import ink, tr


class CommittingTextField(QLineEdit):
    """Keep the draft out of the project until submit, focus loss or disappearance."""

    def __init__(self, title, text, commit):
        super().__init__(text)
        self.original = text
        self.draft = None
        self.on_commit = commit
        self.setAccessibleName(tr(title))
        self.setMinimumWidth(12)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        # QLineEdit reserves 2px on each side in addition to the CSS inset.
        # Match the native 28-pt AX bounds on every subsequent QSS polish.
        self.setStyleSheet(
            "QLineEdit,QLineEdit:focus{background:transparent;border:none;"
            "padding:0 6px;min-height:28px;max-height:28px;font-size:12px;}"
        )
        self.setFixedHeight(28)
        self.textEdited.connect(self._stage)
        self.editingFinished.connect(self.commit)
        self.returnPressed.connect(self.commit)

    def _stage(self, value):
        self.draft = value

    def sync(self, value):
        """Reflect source changes without replacing the editor's current draft."""
        self.original = value
        if self.draft is None:
            self.setText(value)

    def commit(self):
        if self.draft is None:
            return
        value, self.draft = self.draft, None
        if value == self.original:
            return
        if self.on_commit(value) is False:
            self.setText(self.original)
        else:
            self.original = value

    def cancel(self):
        self.draft = None
        self.setText(self.original)
        self.clearFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.commit()

    def hideEvent(self, event):
        self.commit()
        super().hideEvent(event)

    def paintEvent(self, event):
        rgba = data()["colors"]["dark" if ink.dark else "light"]["controlWell"]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(QRectF(self.rect()), 6), QColor.fromRgbF(*rgba))
        super().paintEvent(event)
