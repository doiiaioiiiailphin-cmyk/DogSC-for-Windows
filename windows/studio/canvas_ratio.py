"""EditorCanvasRatioSelector.swift, including exact custom proportions."""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QLineEdit

from .editor_tools import ToolCard, ToolRow, CENTER, LEFT, chrome, rounded, row_wash
from .theme import font, glyph, ink, tr


LANDSCAPE = (("16:9", "B站 · YouTube"), ("4:3", "课件 · iPad"), ("5:4", ""),
             ("2.4:1", "宽银幕"), ("2.39:1", "电影宽银幕"), ("1:1", "方形"))
PORTRAIT = (("9:16", "抖音 · 视频号 · Reels"), ("3:4", "小红书"), ("4:5", "Instagram"),
            ("1:2.4", ""), ("1:2.39", ""), ("1:1", "方形"))
CUSTOM = ("5:4", "4:5", "2.4:1", "1:2.4")


def number(value):
    return f"{value:.3f}".rstrip("0").rstrip(".")


def pair(width, height):
    try:
        a, b = float(width), float(height)
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isfinite(a) and math.isfinite(b) and min(a,b) > 0 and .1 <= a/b <= 10.:
        return a, b
    return None


def custom(doc):
    values = doc.get("custom_ratio")
    if isinstance(values, (tuple, list)) and len(values) == 2:
        if result := pair(*values):
            return result
    if doc.get("ratio") == "自定义":
        return pair(doc.get("width"), doc.get("height")) or (16., 9.)
    return 16., 9.


def preset(doc):
    name = doc.get("ratio", "适应")
    if name != "自定义":
        return name
    width, height = custom(doc)
    for alias in CUSTOM:
        a, b = map(float, alias.split(":"))
        if abs(width / height - a / b) < 1e-9:
            return alias
    return name


def caption(doc):
    name = preset(doc)
    if name == "自定义":
        w, h = custom(doc)
        if w/h < 10 and len(number(w)) + len(number(h)) <= 6:
            return number(w) + ":" + number(h)
    return tr(name)


def oriented(doc, portrait):
    """Swap exact native partners only. Arbitrary authored ratios stay as entered."""
    name = preset(doc)
    if name in ("适应", "自定义", "1:1"):
        return None
    for (lhs, _), (rhs, _) in zip(LANDSCAPE, PORTRAIT):
        before, after = (lhs, rhs) if portrait else (rhs, lhs)
        if name == before:
            if name in CUSTOM:
                return "自定义", tuple(reversed(custom(doc)))
            return after, None
    return None


def set_ratio(doc, name, values=None):
    from engine.canvas_size import output_size
    from formats.styles import RATIOS

    data = doc.data
    if name in CUSTOM:
        values = tuple(map(float, name.split(":")))
        name = "自定义"
    if name not in ("适应", "自定义") and name not in RATIOS:
        raise ValueError(name)
    ratio = pair(*values) if values is not None else custom(data)
    if not ratio:
        return False
    side = (data.get("export_settings") or {}).get("side", 0)
    w, h = output_size(data | dict(ratio=name, custom_ratio=ratio), side)
    with doc.edit(tr("画布比例")):
        data.update(ratio=name, width=w, height=h)
        if name == "自定义":
            data["custom_ratio"] = list(ratio)
    return True


class Orientation(ToolRow):
    def __init__(self, panel, portrait):
        super().__init__(panel, tr("竖屏" if portrait else "横屏"), lambda: panel.orient(portrait))
        self.symbol = "portrait" if portrait else "shapeWide"
        self.setGeometry(131 if portrait else 10, 8, 119, 26)

    def paintEvent(self, event):
        selected = self.property("selected")
        color = ink.title if selected else ink.secondary
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if selected:
                p.setBrush(QColor(ink.raised))
                p.setPen(QPen(chrome(.055), .65))
                p.drawRoundedRect(QRectF(.325, .325, self.width() - .65, self.height() - .65), 7, 7)
            p.setFont(font(13, True))
            w = p.fontMetrics().horizontalAdvance(self.text())
            x = (self.width() - w - 19) / 2
            glyph(p, self.symbol, QRectF(x, 6.5, 13, 13), color)
            p.setPen(QColor(color))
            p.drawText(QRectF(x+19, 0, w, 26), CENTER, self.text())


class RatioRow(ToolRow):
    def __init__(self, panel, i):
        super().__init__(panel, "", lambda: panel.choose(self.ratio))
        self.setGeometry(4, 42 + i*30, 252, 30)

    def assign(self, ratio, hint, selected):
        self.ratio = ratio
        self.setText(tr("适应素材" if ratio == "适应" else ratio))
        self.hint = tr(hint)
        self.setAccessibleName(self.text() + ("、" + self.hint if self.hint else ""))
        self.setProperty("selected", selected)
        self.update()

    def paintEvent(self, event):
        from .timeline import label_font
        selected = self.property("selected")
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            row_wash(p, self, 9)
            if self.ratio in ("适应", "自定义"):
                glyph(p, "expand" if self.ratio == "适应" else "pencil", QRectF(10.5, 8.5, 13, 13), ink.secondary)
                p.setFont(font(13, selected))
            else:
                # EditorCanvasRatioSelector.presetRow, 16pt bounding box and
                # a strokeBorder of 1.2pt on a 1.5pt rounded rectangle.
                a, b = map(float, self.ratio.split(":"))
                w, h = 16 * a / max(a,b), 16 * b / max(a,b)
                p.setPen(QPen(QColor(ink.secondary), 1.2))
                p.drawRoundedRect(QRectF(17 - w/2, 15 - h/2, w, h).adjusted(.6, .6, -.6, -.6), .9, .9)
                p.setFont(label_font(p, 13, selected, digits=True))
            p.setPen(QColor(ink.title))
            p.drawText(QRectF(34, 0, 190, 30), LEFT, self.text())
            if self.hint:
                x = 42 + p.fontMetrics().horizontalAdvance(self.text())
                p.setPen(QColor(ink.mark))
                p.setFont(label_font(p, 11.5))
                p.drawText(QRectF(x, 0, 224-x, 30), LEFT, self.hint)
            if selected:
                glyph(p, "checkmark", QRectF(232, 9, 12, 12), ink.title)


class Apply(ToolRow):
    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.5)
            rounded(p, self.rect(), 9, chrome(.058))
            row_wash(p, self, 9)
            p.setFont(font(12, True))
            p.setPen(QColor(ink.title))
            p.drawText(self.rect(), CENTER, self.text())


class CanvasRatio(ToolCard):
    def __init__(self, editor, edit=False):
        super().__init__("画布比例")
        self.editor = editor
        data = editor.doc.data
        current = preset(data)
        self.portrait = (custom(data)[0] < custom(data)[1] if current == "自定义"
                         else current in {name for name, _ in PORTRAIT} - {"1:1"})
        self.editing = False
        self.orientation = [Orientation(self, portrait) for portrait in (False, True)]
        self.rows = [RatioRow(self, i) for i in range(8)]
        self.apply = Apply(self, tr("应用"), self.submit)
        self.apply.setGeometry(208, 291, 44, 28)
        self.fields = []
        for label, name, x in [("宽", "width", 8), ("高", "height", 113)]:
            field = QLineEdit(self)
            field.setAlignment(CENTER)
            field.setGeometry(x, 291, 89, 28)
            field.setPlaceholderText(tr(label))
            field.setAccessibleName(tr(label))
            field.setProperty("accessibilityIdentifier", "editor.canvas.custom." + name)
            field.setStyleSheet("QLineEdit,QLineEdit:focus{color:" + ink.title + ";background:" + ink.inset + ";border:0;border-radius:9px;"
                                "padding:0;font-size:12px;font-weight:500;}")
            field.returnPressed.connect(self.submit)
            field.textChanged.connect(self.validate)
            self.fields.append(field)
        if edit:
            self.choose("自定义")
        else:
            self.refresh()

    def validate(self):
        value = pair(*(field.text() for field in self.fields))
        self.apply.setEnabled(value is not None)
        return value

    def orient(self, portrait):
        if self.portrait == portrait:
            return
        self.portrait = portrait
        if update := oriented(self.editor.doc.data, portrait):
            self.editor.ratio(*update)
        self.refresh()

    def choose(self, ratio):
        self.editing = ratio == "自定义"
        if self.editing:
            for field, value in zip(self.fields, custom(self.editor.doc.data)):
                field.setText(number(value))
        else:
            self.editor.ratio(ratio)
        self.refresh()

    def submit(self):
        if self.editing and (values := self.validate()):
            if self.editor.ratio("自定义", values):
                self.editing = False
                self.refresh()

    def refresh(self):
        for i, button in enumerate(self.orientation):
            button.setProperty("selected", self.portrait == bool(i))
            button.update()
        choices = PORTRAIT if self.portrait else LANDSCAPE
        selected = "自定义" if self.editing else preset(self.editor.doc.data)
        if selected in CUSTOM and selected not in {name for name, _ in choices}:
            selected = "自定义"
        for row, (name, hint) in zip(self.rows, (("适应",""), *choices, ("自定义",""))):
            row.assign(name, hint, name == selected)
        for widget in (*self.fields, self.apply):
            widget.setVisible(self.editing)
        self.validate()
        self.setFixedSize(260, 325 if self.editing else 286)
        if self.isVisible():
            self.window().reposition()
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rounded(p, QRectF(8, 6, 244, 30), 9, ink.inset)
            if self.editing:
                p.fillRect(4, 286, 252, 1, chrome(.10))
                p.setPen(QColor(ink.mark))
                p.drawText(QRectF(97, 291, 16, 28), CENTER, ":")


def show_ratio(editor, edit=False):
    return CanvasRatio(editor, edit).show_at(editor.monitor.aspect)

