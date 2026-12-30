"""The toolbar menu and save sheet from EditorScenePresets.swift."""

from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QFontMetrics
from PySide6.QtWidgets import QLineEdit, QFrame, QScrollArea, QWidget

from . import scene_store as store
from .app_dialog import DocumentSheet, text_label, alpha
from .editor_tools import LEFT, RIGHT, CENTER, ToolCard, ToolRow, chrome, rounded, row_wash
from .jobs import Job
from .popover import EditorPopover
from .theme import font, glyph, ink, tr


class SheetButton(ToolRow):
    def __init__(self, parent, title, callback, role="quiet", height=28):
        super().__init__(parent, tr(title), callback)
        self.role = role
        self.setFixedHeight(height)
        self.update_title(tr(title))

    def update_title(self, title):
        self.setText(title)
        self.setAccessibleName(title)
        pad = 26 if self.role == "primary" else 20
        self.setFixedWidth(QFontMetrics(font(12, True)).horizontalAdvance(title) + pad)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.4)
            primary = self.role == "primary"
            if primary:
                rounded(p, self.rect(), 9, alpha(ink.action, .82 if self.isDown() else .90 if self.underMouse() else 1))
            else:
                if self.role != "ghost":
                    rounded(p, self.rect(), 9, chrome(.058))
                row_wash(p, self, 9)
            p.setFont(font(12, True))
            p.setPen(QColor(ink.inverse if primary else ink.secondary if self.role == "ghost" else ink.title))
            p.drawText(self.rect(), CENTER, self.text())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and not event.modifiers():
            self.parentWidget().accept()
            event.accept()
            return
        super().keyPressEvent(event)


class IconButton(ToolRow):
    def __init__(self, parent, title, symbol, callback, size=12):
        super().__init__(parent, tr(title), callback)
        self.symbol, self.side = symbol, size
        self.setToolTip(self.text())
        self.setFixedSize(24, 24)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            row_wash(p, self)
            side = self.side
            rect = QRectF((self.width()-side)/2, (self.height()-side)/2, side, side)
            glyph(p, self.symbol, rect, ink.focus if self.symbol=="star.fill" else ink.secondary)


def crop_summary(data, clip):
    x, y, w, h = store.crop((clip or {}).get("crop"))
    if (x,y,w,h) == tuple(store.FULL):
        return tr("完整画面")
    a, b = store.source_size(data, clip)
    edges = [("上", y*b), ("下", (1-y-h)*b), ("左", x*a), ("右", (1-x-w)*a)]
    return " · ".join(f"{tr(label)} {int(v+.5)}" for label,v in edges) + " px"


class Configuration(QWidget):
    # EditorScenePresetSheet.configurationRow. A 16pt inset and 13pt spacing.
    FIELDS = (
        ("rectangle.inset.filled", "画布与屏幕", "比例、大小、位置、裁切、样机、描边与阴影"),
        ("person.crop.rectangle", "摄像头", "显隐、布局、形状、外观与蒙版取景"),
        ("cursorarrow.motionlines", "光标与运镜", "光标效果、开场与新动画默认值"),
        ("speaker.wave.2", "声音与背景", "按键提示、打字声、点击声、运镜音效及音量"),
    )

    def __init__(self, owner, doc):
        super().__init__(owner)
        self.setFixedSize(416, 226)
        self.icons = []
        for y, (symbol, title, detail) in zip((16, 88, 133, 178), self.FIELDS):
            self.icons.append((symbol, y))
            self.line(tr(title), 44, y, 356, 15, 12, ink.title, 500)
            self.line(tr(detail), 44, y+18, 356, 14, 11, ink.secondary)
        self.line(tr("裁切"), 16, 61, 65, 14, 11, ink.secondary)
        crop = crop_summary(doc.data, store.current_clip(doc))
        self.line(crop, 82, 61, 318, 14, 11, ink.title).setAlignment(RIGHT)

    def line(self, text, x, y, width, height, size, color, weight=400):
        label = text_label(text, size, weight, color)
        label.setParent(self)
        label.setGeometry(x, y, width, height)
        return label

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rounded(p, self.rect(), 12, chrome(.045))
            for symbol, y in self.icons:
                glyph(p, symbol, QRectF(18, y, 14, 14), ink.secondary)


class SavePreset(DocumentSheet):
    def __init__(self, editor, scene=None):
        title = "更新场景预设" if scene else "保存场景预设"
        super().__init__(editor, title, 460, radius=12, fill=ink.sheet)
        self.editor, self.original = editor, scene
        self.task = None
        self.source_image = None
        self.entries = store.load(editor.settings)
        self.labels = []
        self.line(title, 22, 19, 15, 600)
        self.line("把这套配置留给下一次录制。", 47, 16, 13, 400, ink.secondary)
        self.line("预设名称", 79, 15, 12, 500)
        self.field = QLineEdit(self)
        self.field.setGeometry(22, 101, 416, 34)
        self.field.setPlaceholderText(tr("例如：全屏上下裁切"))
        self.field.setAccessibleName(tr("预设名称"))
        well = chrome(.058).name(QColor.NameFormat.HexArgb)
        self.field.setStyleSheet(
            f"QLineEdit{{border:1.5px solid transparent;border-radius:9px;background:{well};"
            f"padding:0 8px;font-size:13px;}}QLineEdit:focus{{border-color:{ink.action};}}")
        self.field.setText(scene["name"] if scene else store.preset_name(self.entries))
        self.field.textChanged.connect(self.reflow)
        self.field.returnPressed.connect(self.accept)
        self.conflict = self.line("这个名称已存在，请换一个名称。", 142, 14, 11, 400, ink.signal)
        self.config = Configuration(self, editor.doc)
        self.footer = self.line("保留当前项目的素材、剪辑、分段声音和时间线动画。新录制默认场景可在预设菜单中单独选择。",
                                393, 28, 11, 400, ink.secondary)
        self.footer.setWordWrap(True)
        self.error = self.line("预设未保存。请确认背景文件可读取后重试。", 437, 14, 11, 400, ink.signal)
        self.error.hide()
        self.progress = self.line("正在保存背景与配置…", 437, 28, 11, 400, ink.secondary)
        self.progress.hide()
        self.save = SheetButton(self, "更新预设" if scene else "保存预设", self.accept, "primary")
        self.cancel = SheetButton(self, "取消", self.reject)
        self.reflow()

    def line(self, text, y, h, size, weight, color=None):
        item = text_label(tr(text), size, weight, color)
        item.setParent(self)
        item.setGeometry(22, y, 416, h)
        self.labels.append(item)
        return item

    def showEvent(self, event):
        super().showEvent(event)
        self.field.setFocus()
        self.field.selectAll()

    def reflow(self, *_):
        name = self.field.text().strip()
        conflict = any(entry["name"].casefold()==name.casefold() and entry != self.original for entry in self.entries)
        self.conflict.setVisible(conflict)
        self.save.setEnabled(not self.task and bool(name) and not conflict)
        self.cancel.setEnabled(not self.task)
        self.field.setEnabled(not self.task)
        y = 151 + (21 if conflict else 0)
        self.config.move(22, y)
        y += 242
        self.footer.ensurePolished()
        height = max(28, self.footer.heightForWidth(416)) if ink.language == "en" else 28
        self.footer.setGeometry(22, y, 416, height)
        y += height + 16
        if not self.error.isHidden():
            self.error.move(22, y)
            y += 30
        self.progress.setVisible(bool(self.task))
        self.progress.setGeometry(22, y, 220, 28)
        self.save.move(438-self.save.width(), y)
        self.cancel.move(self.save.x()-10-self.cancel.width(), y)
        self.setFixedHeight(y + 50)

    def accept(self):
        if self.task or not self.save.isEnabled():
            return
        self.error.hide()
        scene = store.snapshot(self.editor.doc, self.field.text(), self.original["id"] if self.original else None)
        self.source_image = scene["style"].get("image")
        if scene["style"].get("image"):
            directory = self.editor.host.data
            self.task = Job(lambda _p,_c:store.retain(scene, directory), self.commit, self.failed)
            self.reflow()
        else:
            self.commit(scene)

    def commit(self, scene):
        try:
            entries = store.load(self.editor.settings)
            if self.original:
                entries = [scene if s["id"] == scene["id"] else s for s in entries]
            else:
                entries.append(scene)
            store.store(self.editor.settings, entries)
        except (OSError, ValueError, TypeError) as exc:
            self.failed(exc)
            return
        self.task = None
        self.editor._saved_scene = (store.current_clip(self.editor.doc)["id"], scene["id"], self.source_image)
        self.editor.header.refresh()
        super().accept()

    def failed(self, error):
        self.task = None
        self.error.show()
        self.reflow()

    def reject(self):
        if not self.task:
            super().reject()


class PresetAction(ToolRow):
    def __init__(self, owner, title, symbol, callback):
        super().__init__(owner, tr(title), callback)
        self.symbol = symbol
        self.setFixedSize(250, 28)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            row_wash(p, self, 9)
            glyph(p, self.symbol, QRectF(9.5, 7.5, 13, 13), ink.secondary)
            p.setFont(font(13))
            p.setPen(QColor(ink.title))
            title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, 210)
            p.drawText(QRectF(32, 0, 210, 28), LEFT, title)


class PresetRow(ToolRow):
    def __init__(self, card, parent, scene, active, default):
        super().__init__(parent, scene["name"], lambda:card.apply(scene))
        self.setFixedSize(250, 28)
        self.selected = scene == active
        self.starred = scene["id"] == default
        self.setProperty("selected", self.selected)
        self.star = IconButton(self, "取消新录制默认" if self.starred else "设为新录制默认",
                               "star.fill" if self.starred else "star", lambda:card.star(scene))
        self.star.move(224, 2)
        self.trash = IconButton(self, tr("删除预设：%@").replace("%@", scene["name"]), "trash", lambda:card.remove(scene))
        self.trash.move(196, 2)
        self.trash.hide()
        self.star.setVisible(self.starred)

    def enterEvent(self, event):
        self.trash.show()
        self.star.show()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.trash.hide()
        self.star.setVisible(self.starred)
        super().leaveEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            row_wash(p, self, 9)
            if self.selected:
                glyph(p, "checkmark", QRectF(10, 8, 12, 12), ink.focus)
            p.setFont(font(13, self.selected))
            p.setPen(QColor(ink.title))
            width = 156 if self.star.isVisible() else 184
            title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, width)
            p.drawText(QRectF(32, 0, width, 28), LEFT, title)


class SceneMenu(ToolCard):
    def __init__(self, editor):
        super().__init__("场景预设")
        self.editor = editor
        self.widgets = []
        self.rebuild()

    def rebuild(self):
        from .scene_scope import CropToggle
        for child in self.widgets:
            child.hide()
            child.deleteLater()
        self.widgets = []
        self.rows = []
        settings = self.editor.settings
        active = store.active_preset(self.editor)
        entries = store.load(settings)
        default = settings.value(store.DEFAULT, "")
        self.line = None
        y = 7
        if entries:
            view = QScrollArea(self)
            view.setFrameShape(QFrame.Shape.NoFrame)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view.setStyleSheet("QScrollArea,QScrollArea > QWidget > QWidget{border:0;background:transparent;}")
            view.setFixedSize(250, min(len(entries)*30, 268))
            area = QWidget()
            area.setFixedSize(250, len(entries)*30)
            for i, scene in enumerate(entries):
                row = PresetRow(self, area, scene, active, default)
                row.move(0, i*30)
                self.rows.append(row)
            view.setWidget(area)
            area.setAutoFillBackground(False)
            view.viewport().setAutoFillBackground(False)
            view.move(7, y)
            self.widgets.append(view)
            y += view.height() + 4
            starred = next((p for p in entries if p["id"] == default), None)
            if starred and starred.get("version",1) >= 2 and store.crop(starred.get("crop")) != store.FULL:
                switch = CropToggle(self, settings, default)
                switch.move(14, y)
                self.widgets.append(switch)
                y += switch.height() + 4
            self.line = y + 3
            y += 11
        if active:
            title = tr("更新“%@”…").replace("%@", active["name"])
            edit = PresetAction(self, title, "arrow.triangle.2.circlepath", lambda:self.name(active))
            edit.move(7, y)
            self.widgets.append(edit)
            y += 32
        create = PresetAction(self, "另存为新预设…" if active else "存为场景预设…", "plus", self.name)
        create.move(7, y)
        self.widgets.append(create)
        y += 28
        if entries:
            label = text_label(tr("星标预设会用于新录制"), 11, color=ink.secondary)
            label.setParent(self)
            label.setGeometry(15, y + 7, 234, 14)
            self.widgets.append(label)
            y += 24
        for child in self.widgets:
            child.show()
        self.setFixedSize(264, y + 7)
        if self.isVisible():
            self.window().reposition()
        self.update()

    def name(self, scene=None):
        editor = self.editor
        self.window().close()
        def show_sheet():
            dialog = SavePreset(editor, scene)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        QTimer.singleShot(0, editor, show_sheet)

    def apply(self, scene):
        from .scene_scope import choose_scope
        editor = self.editor
        self.window().close()
        QTimer.singleShot(0, editor, lambda:choose_scope(editor, scene))

    def star(self, scene):
        settings = self.editor.settings
        ident = scene["id"]
        store.set_default(settings, None if settings.value(store.DEFAULT,"")==ident else ident)
        self.rebuild()

    def remove(self, scene):
        settings = self.editor.settings
        store.store(settings, [r for r in store.load(settings) if r["id"] != scene["id"]])
        if settings.value(store.DEFAULT, "") == scene["id"]:
            store.set_default(settings, None)
        self.editor.header.refresh()
        self.rebuild()

    def paintEvent(self, event):
        if self.line is not None:
            with QPainter(self) as p:
                p.fillRect(13, self.line, 238, 1, chrome(.10))


def show_menu(editor):
    card = SceneMenu(editor)
    popover = EditorPopover(editor.header.preset, card, edge="top", content_sized=True).popup()
    card.setFocus(Qt.FocusReason.PopupFocusReason)
    return popover

