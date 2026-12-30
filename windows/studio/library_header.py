"""EditorLibraryPanel header — localized, live controls and SpringMotion.fade."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGraphicsOpacityEffect, QPushButton, QToolButton, QWidget

from ui_motion import Motion, continuous
from .button_surfaces import install
from .measured_text import LineLabel, draw_line
from .measurements import data, identify, measured
from .theme import glyph, ink, row, tr


def _selection():
    theme = "dark" if ink.dark else "light"
    return QColor.fromRgbF(*data()["colors"][theme]["selection"])


class Heading(LineLabel):
    def __init__(self):
        super().__init__("素材", 15, 600)
        self.start = {}
        self.fade = Motion(self, "fade", lambda _: self.update(), start=1.0)
        self.setProperty("role", "title")

    def _weights(self):
        amount = max(0.0, min(1.0, self.fade.current))
        weights = {
            text: opacity * (1 - amount) for text, opacity in self.start.items() if opacity * (1 - amount) > 0
        }
        weights[self.text()] = weights.get(self.text(), 0.0) + amount
        return weights

    def change(self, text, animate):
        if text == self.text() and animate:
            return
        # A quick reversal starts from every label's displayed opacity.
        self.start = self._weights() if animate else {}
        self.setText(text)
        self.fade.play(1.0, start=0.0 if animate else 1.0)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(QColor(ink.title))
            for text, opacity in self._weights().items():
                if opacity > 0:
                    painter.setOpacity(opacity)
                    draw_line(painter, QRectF(self.rect()), text, self.point_size, self.weight, self.alignment())


class SearchButton(QToolButton):
    def __init__(self, library):
        super().__init__()
        key = "editor.library.search"
        identify(self, key)
        self.setProperty("glyph", "search")
        self.setFixedSize(*measured(key, 26, 26))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("搜索素材"))
        self.setToolTip(tr("搜索素材") + "  Ctrl+F")
        self.setCheckable(True)
        self.wash = Motion(self, "wash", lambda _: self.update())
        self.toggled.connect(self._lit)
        self.clicked.connect(library.toggle_search)
        install(self, "toolbar")

    def _lit(self, on):
        self.wash.play(float(on), start=None if self.isVisible() else float(on))

    def paintEvent(self, event):
        amount = max(0.0, min(1.0, self.wash.current))
        base = QColor(ink.body).getRgbF()
        focus = QColor(ink.focus).getRgbF()
        color = QColor.fromRgbF(*(a + (b - a) * amount for a, b in zip(base, focus)))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if amount:
                wash = _selection()
                wash.setAlphaF(wash.alphaF() * amount)
                painter.fillPath(continuous(QRectF(self.rect()), 8), wash)
            glyph(painter, "search", QRectF((self.width() - 16) / 2, (self.height() - 16) / 2, 16, 16), color)


class ImportButton(QPushButton):
    def __init__(self, library):
        super().__init__(tr("导入"))
        key = "editor.library.import"
        identify(self, key)
        self.setProperty("glyph", "plus")
        self.setFixedSize(*measured(key, 57, 28))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(tr("导入素材"))
        self.setToolTip(tr("导入素材"))
        self.clicked.connect(lambda: library.action.emit("import_asset"))
        install(self, "toolbarWide")

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(QRectF(self.rect()), 8), _selection())
            glyph(painter, "plus", QRectF(8, (self.height() - 13) / 2, 13, 13), ink.focus)
            painter.setPen(QColor(ink.focus))
            draw_line(
                painter,
                QRectF(25, 0, self.width() - 33, self.height()),
                self.text(),
                12,
                500,
                Qt.AlignmentFlag.AlignHCenter,
                minimum_scale=0.99,
            )


class RecorderButton(QToolButton):
    """EditorRecorderControl.Action, driven by the same recorder as the menu."""

    def __init__(self, rail):
        super().__init__(rail)
        identify(self, "editor.recorder")
        self.setProperty("glyph", "record")
        self.setFixedSize(34, 34)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: rail.record.emit())
        self.shell = None
        self.update_action("idle")
        install(self, "toolbar")

    def showEvent(self, event):
        super().showEvent(event)
        shell = getattr(getattr(self.window(), "host", None), "shell", None)
        if shell is not None and shell is not self.shell:
            if self.shell is not None:
                self.shell.phase_changed.disconnect(self.update_action)
            self.shell = shell
            shell.phase_changed.connect(self.update_action)
            self.update_action(shell.phase)

    def update_action(self, phase):
        beside = self.shell is not None and self.shell.editor_open
        self.active = beside and phase not in ("idle", "home", "closed", "handoff")
        if not self.active:
            title = "显示录制条"
        elif phase == "review":
            title = "回看录制"
        elif phase in ("selecting", "discovering"):
            title = "正在选择录制范围"
        elif phase == "setup":
            title = "隐藏录制条"
        else:
            title = "显示录制控件"
        self.setToolTip(tr(title))
        self.setAccessibleName(tr(title))
        self.setEnabled(not self.active or phase not in ("selecting", "discovering"))
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                painter.setOpacity(0.48)
            if self.active:
                painter.fillPath(continuous(QRectF(self.rect()), 11), _selection())
            glyph(painter, "record", QRectF((self.width() - 17) / 2, (self.height() - 17) / 2, 17, 17), ink.focus)


class HeaderActions(QWidget):
    """Only the media header owns search and import; collapse remains fixed."""

    def __init__(self, library):
        super().__init__()
        controls = row(self, gap=5)
        library.find_button = SearchButton(library)
        library.import_button = ImportButton(library)
        controls.addWidget(library.find_button)
        controls.addWidget(library.import_button)
        self.setFixedSize(library.find_button.width() + 5 + library.import_button.width(), 28)
        self.opacity = QGraphicsOpacityEffect(self)
        self.opacity.setOpacity(1.0)
        self.setGraphicsEffect(self.opacity)
        self.fade = Motion(self, "fade", self.opacity.setOpacity, start=1.0)
        self.fade.finished.connect(self._finish)
        self.active = True

    def change(self, visible, animate):
        if visible == self.active and animate:
            return
        self.active = visible
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not visible)
        if visible:
            self.show()
        self.fade.play(float(visible), start=None if animate else float(visible))

    def _finish(self):
        if not self.active:
            self.hide()
