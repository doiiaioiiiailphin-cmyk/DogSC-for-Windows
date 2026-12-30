"""EditorTitleInspector. The title stays editable until a single commit."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QTextBoundaryFinder
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import QLabel, QLineEdit, QSizePolicy, QWidget

from engine.typography import card_font
from .button_surfaces import install

from .overlay_controls import ColorInput, choose, section
from .theme import icon, ink, tr
from .title_library import FACES


class _TitleWell(QWidget):
    """Keep EditorTitleControls' 32pt row fixed while the field is active."""
    def __init__(self, ui):
        super().__init__()
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setObjectName("editorTitleWell")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.field = NameField(ui, self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place()

    def place(self):
        if self.field.isReadOnly():
            self.field.setGeometry(self.rect())
        else:
            self.field.setGeometry(5, 9, max(1, self.width() - 10), 15)

    def edit(self, active):
        style = (f"QWidget#editorTitleWell{{margin:4px 0;border:1px solid {ink.action};"
                 f"border-radius:4px;background:{'#222222' if ink.dark else '#FFFFFF'};}}")
        self.setStyleSheet(style if active else "")
        self.place()


class NameField(QLineEdit):
    def __init__(self, ui, well):
        self.ui, self.item, self.well = ui, ui.item, well
        super().__init__(self.item.get("text", ""), well)
        self.setAccessibleName(tr("标题"))
        self.setProperty("accessibilityIdentifier", "editor.title.text")
        self.setToolTip(tr("修改标题"))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        color = "#212121" if ink.dark else "#EFEFEF"
        text = "#DDDDDD" if ink.dark else "#252525"
        self._rest = (
            f"QLineEdit{{padding:0 32px 0 9px;border:none;border-radius:8px;background:{color};"
            f"font-size:13px;font-weight:500;color:{text};min-height:32px;max-height:32px;}}")
        self._editing = (
            "QLineEdit,QLineEdit:focus{padding:0;margin:0;border:none;background:transparent;"
            f"selection-background-color:{'#3F638B' if ink.dark else '#B3D7FF'};"
            f"selection-color:{'#FFFFFF' if ink.dark else '#000000'};color:{text};"
            "font-size:12px;font-weight:500;min-height:15px;max-height:15px;}")
        self.setStyleSheet(self._rest)
        self.mark = QLabel(self)
        self.mark.setPixmap(icon("pencil", 14, ink.secondary).pixmap(14, 14))
        self.mark.setFixedSize(14, 14)
        self.mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setReadOnly(True)
        self.editingFinished.connect(self.commit)
        install(self,"toolbarWide")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.mark.move(self.width() - 23, 9)

    def start_edit(self):
        if self.isReadOnly():
            self.setReadOnly(False)
            self._button_surface.overlay.hide()
            self.setStyleSheet(self._editing)
            self.well.edit(True)
            self.mark.hide()
            self.setCursor(Qt.CursorShape.IBeamCursor)
            QTimer.singleShot(0, self, self.selectAll)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.start_edit()
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        super().mousePressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.start_edit()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.commit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.setText(self.item["text"])
            self.commit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def commit(self):
        if self.isReadOnly():
            return
        text = " ".join(self.text().splitlines()).strip()
        finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
        length = 0
        while length <= 96 and finder.toNextBoundary() >= 0:
            length += 1
        valid = 0 < length <= 96 and len(text.encode("utf-8")) <= 1024
        self.setReadOnly(True)
        self.setStyleSheet(self._rest)
        self.well.edit(False)
        self.mark.show()
        self._button_surface.overlay.show()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clearFocus()
        self.setText(text if valid else self.item["text"])
        self.setCursorPosition(0)
        if not valid:
            self.ui.window().notify(tr("请输入 1 到 96 个字符作为标题。"))
        elif self.item["text"] != text and self.ui.doc.lookup(self.item["id"]) is self.item:
            with self.ui.doc.edit("修改标题"):
                self.item["text"] = text
            self.ui.titleEdited.emit()


def title_controls(ui):
    section(ui, "标题", "text")
    well = _TitleWell(ui)
    ui.inputs["text"] = well.field
    ui.form.addWidget(well)
    choose(ui, FACES, ui.values.get("face", "bold"), lambda face: ui._write("face", face))
    sample = QLabel()
    sample.setTextFormat(Qt.TextFormat.PlainText)
    sample.setFixedHeight(44)
    sample.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    sample.setAlignment(Qt.AlignmentFlag.AlignCenter)
    sample.hide()

    def preview(value):
        if value:
            c = QColor(value)
            light = .213*c.redF() + .715*c.greenF() + .072*c.blueF() > .52
            background = "rgba(0,0,0,222)" if light else "rgba(213,232,255,240)"
            sample.setStyleSheet(f"QLabel{{background:{background};color:{value};border-radius:10px;}}")
            face, text = ui.item["face"], ui.item["text"]
            width = QFontMetricsF(card_font(face, 18)).horizontalAdvance(text)
            available = max(well.width() - 16, 1)
            sample.setFont(card_font(face, max(7, min(18, int(18 * available / max(width, 1))))))
            sample.setText(text)
        sample.setVisible(bool(value))
        QTimer.singleShot(0, sample, ui.adjust_form)

    ColorInput(ui, "文字颜色", "color", preview)
    ui.form.addWidget(sample)
