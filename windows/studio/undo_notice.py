"""EditorUndoToastView, placed on the canvas above the programme preview."""
from math import ceil

from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QFont, QFontMetricsF, QColor, QPainter
from PySide6.QtWidgets import QWidget

from ui_motion import Motion, continuous
from .theme import font, glyph, tr


class UndoNotice(QWidget):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.heading = font(12, True)
        self.face = font(12)
        self.face.setWeight(QFont.Weight.Medium)
        self.fade = Motion(self, "fade", lambda _: self.update())
        self.fade.finished.connect(self._finished)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(1400)
        self.timer.timeout.connect(lambda: self.fade.play(0.))
        canvas.resized.connect(self._place)

    def _place(self):
        self.move(round((self.parentWidget().width() - self.width()) / 2), 12)

    def _finished(self):
        if self.fade.end == 0:
            self.hide()

    def show_change(self, redo, action):
        self.symbol = "redo" if redo else "undo"
        self.verb = tr("重做" if redo else "撤销")
        self.action = tr(action)
        self.setAccessibleName("、".join(filter(None, (self.verb, self.action))))
        self.verb_width = ceil(QFontMetricsF(self.heading).horizontalAdvance(self.verb))
        suffix = 8 + ceil(QFontMetricsF(self.face).horizontalAdvance(self.action)) if self.action else 0
        self.setFixedSize(20 + 13 + 8 + self.verb_width + suffix, 28)
        self._place()
        self.show()
        self.raise_()
        self.fade.play(1., 0.)
        self.timer.start()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self.fade.current)
        p.fillPath(continuous(QRectF(self.rect()), 9), QColor.fromRgbF(.1, .1, .1, .86))
        glyph(p, self.symbol, QRectF(10, 7.5, 13, 13), "#ffffff")
        p.setFont(self.heading)
        p.setPen(Qt.GlobalColor.white)
        p.drawText(QRectF(31, 0, self.verb_width, 28), Qt.AlignmentFlag.AlignCenter, self.verb)
        if self.action:
            x = 39 + self.verb_width
            p.setFont(self.face)
            p.setPen(QColor.fromRgbF(1., 1., 1., .7))
            p.drawText(QRectF(x, 0, self.width() - x - 10, 28), Qt.AlignmentFlag.AlignCenter, self.action)
        p.end()


def present(editor, redo):
    # EditorView responds to didUndo/didRedo by reading the opposite stack.
    history = editor.doc.undo_stack if redo else editor.doc.redo_stack
    if not history:
        return
    canvas = editor.monitor.canvas
    if not hasattr(canvas, "undo_notice"):
        canvas.undo_notice = UndoNotice(canvas)
    canvas.undo_notice.show_change(redo, history[-1][0])
