"""The ink branch of EditorCanvasOverlayQuickControls."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLineEdit, QWidget

from .color_palette import color_popover
from .editor_tools import action_menu
from .ink_library import STYLES, annotation_title, change_style, update_sticker
from .popover import EditorPopover
from .theme import col, ink, tr


class InkActions:
    def __init__(self, bar, item, separator):
        self.bar, self.buttons = bar, bar.buttons
        self.popup = None
        self.draft = None
        bar._button("style", "", "", "贴图风格", self.style, chevron=True)
        bar.content.addWidget(separator())
        bar._button("color", "", "", "标注颜色", self.color)
        if "text" in item["design"]:
            bar._button("text", "", "pencil", "编辑文字", self.text)
        if item["design"]["symbol"] in ("ink.underline", "ink.marker"):
            bar._button("mirror", "", "mirror", "水平翻转", self.mirror)
        bar.content.addWidget(separator())

    def refresh(self, item, animate):
        design = item["design"]
        style = STYLES[design["motion"]["style"]]
        if self.buttons["style"].text() != tr(style):
            self.buttons["style"].label(style)
            self.buttons["style"].setAccessibleDescription(tr(style))
        self.swatch(self.draft or design["ink"])
        if "mirror" in self.buttons:
            self.buttons["mirror"].select(design["mirrored"], animate=animate)

    def swatch(self, value):
        b = self.buttons["color"]
        if b.property("inkSample") != value:
            b.setProperty("inkSample", value)
            b.setAccessibleDescription(value)
            b.update()

    def apply(self, item, **values):
        if self.bar.doc.lookup(item["id"]) is not item or self.bar.doc.locked(item):
            return
        try:
            design = update_sticker(item, values)["design"]
        except ValueError as exc:
            self.bar.window().notify(str(exc))
            return
        if design != item["design"]:
            with self.bar.doc.edit("调整标注"):
                item["design"] = design
                item["name"] = annotation_title(design)
            self.bar.refresh_inspector()

    def style(self):
        item = self.bar.target()
        if not item:
            return
        design = item["design"]
        selected = design["motion"]["style"]

        def choose(key):
            if key == selected or self.bar.target() is not item:
                return
            with self.bar.doc.edit("调整标注"):
                change_style(design, key)
                item["name"] = annotation_title(design)
            self.bar.refresh_inspector()

        action_menu(self.buttons["style"], "贴图风格",
                    [(name, lambda k=k: choose(k), "", k == selected) for k, name in STYLES.items()])

    def mirror(self):
        if item := self.bar.target():
            self.apply(item, mirrored=not item["design"]["mirrored"])

    def color(self):
        item = self.bar.target()
        if not item or self.popup:
            return
        button = self.buttons["color"]
        button.select(True)
        before = item["design"].copy()

        def preview(color):
            self.draft = color
            self.swatch(color)

        def done():
            button.select(False)
            color, self.draft, self.popup = self.draft, None, None
            if color and item["design"] == before:
                self.apply(item, ink=color)
        self.popup = color_popover(button, "标注颜色", before["ink"], preview, edge="bottom")
        self.popup.dismissed.connect(done)

    def text(self):
        item = self.bar.target()
        if not item or self.popup:
            return
        button = self.buttons["text"]
        button.select(True)
        before = item["design"].copy()
        panel = QWidget()
        panel.setFixedSize(260, 48)
        field = QLineEdit(before["text"])
        field.setAccessibleName(tr("文字"))
        field.setStyleSheet("QLineEdit{font-size:12px;border:none;padding:0 8px;border-radius:8px;"
                            f"background:{'#1f1f1f' if ink.dark else '#f2f2f2'};}}")
        field.setFixedSize(240, 28)
        col(panel, 10).addWidget(field)
        self.popup = EditorPopover(button, panel, edge="bottom")
        field.returnPressed.connect(self.popup.close)

        def done():
            button.select(False)
            self.popup = None
            if item["design"] == before:
                self.apply(item, text=field.text())
        self.popup.dismissed.connect(done)
        self.popup.popup()
        QTimer.singleShot(0, field, field.setFocus)
