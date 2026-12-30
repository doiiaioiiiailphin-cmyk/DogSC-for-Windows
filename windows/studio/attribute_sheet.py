"""Clip attribute selection shared by the paste sheet and its context menu."""
from __future__ import annotations

from base64 import b64decode
from functools import lru_cache
import json
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QCheckBox, QWidget

import ui_motion
from ui_fonts import ui_width
from .app_dialog import DocumentSheet, _SheetBackdrop, text_label
from .recording_sheet import EditorButton
from .theme import button, col, font, ink, row, tr


def groups(source):
    # ClipAttributeGroup.title comes from EditorAttributePasteSheet.swift.
    # Keep the raw localization key as the selection token for the same bridge.
    return [(title, [title]) for title in source["groups"]]


@lru_cache(maxsize=1)
def _surfaces():
    return json.loads(Path(__file__).with_name("attribute_surfaces.json").read_text("utf8"))["samples"]


@lru_cache(maxsize=16)
def _surface(dark, checked, pressed, retina):
    state = ("dark" if dark else "light") + ("." + ("on" if checked else "off"))
    surfaces = _surfaces()
    for mode in (("down", "up") if pressed else ("up",)):
        for scale in ((2, 1) if retina else (1,)):
            data = surfaces.get(f"{state}.{mode}.{scale}")
            if data:
                image = QImage.fromData(b64decode(data["png"]), "PNG")
                image.setDevicePixelRatio(float(scale))
                return image
    raise ValueError(f"Missing native checkbox surface {state}")


class _Check(QCheckBox):
    def paintEvent(self, _):
        # Only the label lives inside the AX checkbox. The native indicator's
        # one-point shadow extends into the 31pt stack row.
        with QPainter(self) as p:
            p.setFont(font(13))
            p.setPen(QColor(ink.title))
            p.drawText(self.rect().adjusted(19,0,0,0), Qt.AlignmentFlag.AlignLeft |
                       Qt.AlignmentFlag.AlignVCenter, self.text())

    def hitButton(self, point):
        return self.rect().contains(point)


class _Choices(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("attributeChoices")
        self.checks = []

    def add_choice(self, title):
        item = _Check(title, self)
        item.setAccessibleName(title)
        item.setChecked(True)
        item.setGeometry(12, 15+31*len(self.checks), self.width()-24, 16)
        item.pressed.connect(self.update)
        item.released.connect(self.update)
        item.toggled.connect(self.update)
        self.checks.append(item)
        self.setFixedHeight(14+31*len(self.checks))
        return item

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for item in self.checks:
            item.setFixedWidth(max(0, self.width()-24))

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            well = _surface(ink.dark,False,False,False).pixelColor(0, 0)
            p.fillPath(ui_motion.continuous(QRectF(self.rect()),9),well)
            for item in self.checks:
                image = _surface(ink.dark,item.isChecked(),item.isDown(),self.devicePixelRatioF()>1)
                p.drawImage(item.x()-2,item.y()-1,image)


class AttributeDialog(DocumentSheet):
    def __init__(self,parent,source,count):
        super().__init__(parent,"粘贴属性",344,radius=12)
        self.fields = []
        body = col(self,20,16)
        header = row()
        titles = col(gap=4)
        title = text_label(tr("粘贴属性"),16,600)
        title.setFixedSize(ui_width(font(16,True),title.text()),19)
        title.setStyleSheet(title.styleSheet()+"padding-bottom:2px;")
        title.setIndent(0)
        titles.addWidget(title)
        detail = text_label(tr("应用到 %lld 个片段").replace("%lld",str(count)),12,color=ink.secondary)
        detail.setFixedSize(ui_width(font(12),detail.text()),15)
        titles.addWidget(detail)
        header.addLayout(titles)
        header.addStretch()
        self.select_all = button("取消全选",self.toggle_all)
        self.select_all.setStyleSheet(f"color:{ink.action};font-size:12px;padding:0;border:0;background:transparent;")
        self.select_all.setFixedHeight(15)
        self.select_all.setAutoDefault(False)
        action = col(gap=0)
        action.addSpacing(12)
        action.addWidget(self.select_all)
        action.addSpacing(11)
        header.addLayout(action)
        body.addLayout(header)
        self.card = _Choices()
        for title,keys in groups(source):
            item = self.card.add_choice(tr(title))
            item.toggled.connect(self.refresh)
            self.fields.append((item,keys))
        body.addWidget(self.card)
        footer = row(gap=10)
        footer.addStretch()
        footer.addWidget(EditorButton("取消",self.reject))
        self.apply = EditorButton("粘贴",self.accept,True,30)
        footer.addWidget(self.apply)
        body.addLayout(footer)
        self.refresh()
        self.adjustSize()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(ui_motion.continuous(QRectF(self.rect()),self.radius), QColor(self.fill))

    def refresh(self):
        label = tr("取消全选" if all(b.isChecked() for b,_ in self.fields) else "全选")
        self.select_all.setText(label)
        self.select_all.setAccessibleName(label)
        self.select_all.setFixedWidth(ui_width(font(12),label))
        self.card.update()
        self.apply.setEnabled(bool(self.selected()))

    def toggle_all(self):
        checked = not all(b.isChecked() for b,_ in self.fields)
        for item,_ in self.fields:
            with QSignalBlocker(item):
                item.setChecked(checked)
        self.refresh()

    def selected(self):
        return [key for b,keys in self.fields if b.isChecked() for key in keys]

    def accept(self):
        if self.selected():
            super().accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
            self.accept()
        else:
            super().keyPressEvent(event)

