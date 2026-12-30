"""The original EditorLibraryRemovalNotice anchored above the media footer."""

from __future__ import annotations

from math import ceil

from PySide6.QtCore import QObject, QEvent, QPoint, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QWidget, QGraphicsDropShadowEffect
from shiboken6 import isValid

from ui_motion import continuous
from .asset_chrome import tone
from .button_surfaces import install
from .library_removal import remove
from .measured_text import TextBlock, _run
from .theme import button, ink, tr


def recycle_label(title):
    return tr(title).replace("废纸篓", "回收站").replace("Trash", "Recycle Bin")


class Notice(QWidget):
    def __init__(self, shelf, record, undo):
        super().__init__(shelf)
        self.shelf = shelf
        message = (
            recycle_label("已从素材库移除 %ld 项，文件已移到废纸篓")
            if record.trashed
            else tr("已从素材库移除 %ld 项")
        )
        self.text = message.replace("%ld", str(len(record.entries)))
        self.setAccessibleName(self.text)
        self.label = TextBlock(self.text, 12, 1)
        self.label.tone = ink.title
        self.label.setParent(self)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.undo = button("撤销", undo)
        self.undo.setParent(self)
        self.undo.setFixedSize(20 + ceil(_run(tr("撤销"), 12, 500)[-1]), 28)
        install(self.undo, "ghost")
        self.shadow = QGraphicsDropShadowEffect(self)
        self.shadow.setBlurRadius(24)
        self.shadow.setOffset(0, 4)
        self.shadow.setColor(QColor.fromRgbF(0.0, 0.0, 0.0, 0.6 * (0.45 if ink.dark else 0.12)))
        self.setGraphicsEffect(self.shadow)
        shelf.view.installEventFilter(self)
        self.locate()
        self.show()
        self.raise_()

    def eventFilter(self, obj, event):
        if obj is self.shelf.view and event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            self.locate()
        return False

    def locate(self):
        width = self.shelf.width()
        limit = max(1, width - 24 - 11 - 8 - self.undo.width() - 5)
        face, scale, _, _, _, advance = _run(self.text, 12, 400)
        text_width = min(limit, ceil(advance))
        layout = QTextLayout(self.text, face)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(text_width * scale)
        layout.endLayout()
        lines = max(1, layout.lineCount())
        text_height = ceil(lines * self.label.line_height)
        w = text_width + 11 + 8 + self.undo.width() + 5
        h = max(text_height, 28) + 12
        view = self.shelf.view
        bottom = view.mapTo(self.shelf, QPoint(0, view.height())).y() - 10
        self.setGeometry((width - w) // 2, max(0, bottom - h), w, h)
        self.label.setFixedSize(text_width, text_height)
        self.label.move(11, (h - text_height) // 2)
        self.undo.move(w - 5 - self.undo.width(), (h - 28) // 2)

    def paintEvent(self, event):
        rect = QRectF(self.rect())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = continuous(rect, 20)
            painter.fillPath(path, tone("sheet"))
            path.addPath(continuous(rect, 20, 2))
            painter.fillPath(path, tone("hairline"))


class Removals(QObject):
    def __init__(self, library):
        super().__init__(library)
        self.library = library
        self.shelf = None
        self.notice = None
        self.pending = None
        self.timer = QTimer(self, singleShot=True, interval=8000)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.forget)

    def attach(self, shelf):
        self.shelf = shelf
        self.present()

    def remove(self, store, paths):
        record = remove(store, paths, self.library.doc.data)
        if record:
            self.forget()
            self.pending = record
            self.present()

    def present(self):
        if self.pending is None or self.shelf is None or not isValid(self.shelf) or self.shelf.closed:
            return
        if self.shelf.store.root == self.pending.root:
            self.notice = Notice(self.shelf, self.pending, self.undo)
            # As in .task(id: removal), the timer belongs to the mounted
            # notice. A first visit from Sound may precede the Media page.
            if not self.timer.isActive():
                self.timer.start()

    def undo(self):
        if self.pending is None or not self.shelf or not isValid(self.shelf):
            return
        if self.shelf.store.root != self.pending.root:
            self.forget()
            return
        try:
            self.pending.undo(self.shelf.store)
        except (OSError, ValueError) as error:
            from .dialogs import alerts

            alerts(self.shelf, tr("撤销"), error)
            return
        self.forget()
        self.shelf.populate()

    def forget(self):
        self.timer.stop()
        if self.notice is not None and isValid(self.notice):
            self.notice.hide()
            self.notice.deleteLater()
        self.pending = self.notice = None
