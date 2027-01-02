"""InkInspector.swift. All geometry and times are edited in source units."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLineEdit, QWidget

from engine.ink import paint_preview
from ui_motion import continuous
from .color_palette import parse_hex
from .ink_library import ARROWS, BOXES, ENDPOINTS, LIMITS, STYLES, _modify, annotation_title, change_style, items
from .ink_shelf import Preview
from .overlay_controls import ColorInput, choose, position, remove, section
from .theme import button, col, ink, label, tr


class Sample(QWidget, Preview):
    def __init__(self, item):
        super().__init__()
        self.item = item
        self.setFixedHeight(84)
        self.init_preview()

    def enterEvent(self, ev):
        self.play(self.item["design"])

    def leaveEvent(self, ev):
        self.stop()

    def hideEvent(self, ev):
        self.stop()

    def paintEvent(self, ev):
        item = self.item
        d = item["design"]
        color = QColor(d["ink"])
        light = .2126*color.redF()+.7152*color.greenF()+.0722*color.blueF() > .68
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect())
            p.fillPath(continuous(rect, 8), QColor("#333333" if light else "#f0f0f0"))
            paint_preview(p, rect.adjusted(4, 4, -4, -4), d, item["w"], self.progress, item.get("rotation", 0.))


class InkColor(ColorInput):
    def value(self):
        return self.pending or self.item["design"]["ink"]

    def preview(self, text):
        if not (value := parse_hex(text)) or self.ui.doc.lookup(self.item["id"]) is not self.item:
            return
        self.pending = value
        self.show_color()
        if not self.owns and self.ui.doc._gesture is None:
            self.owns = True
            self.ui.doc.begin("调整标注")
        with self.ui.doc.edit("调整标注"):
            self.item["design"]["ink"] = value
        self.preview_widget.update()


def _field(ui, kind, item, sample):
    name = "步骤编号" if kind == "steps" else "气泡文字"
    box = col(gap=4)
    box.addWidget(label(name, "muted"))
    field = QLineEdit(item["design"]["text"])
    field.setAccessibleName(tr(name))
    field.setProperty("accessibilityIdentifier", "editor.sticker.text")
    field.setFixedHeight(28)
    field.setStyleSheet("QLineEdit{font-size:12px;padding:0 8px;border:0;border-radius:8px;"
                        f"background:{'#1f1f1f' if ink.dark else '#f2f2f2'};}}")
    box.addWidget(field)
    ui.form.addLayout(box)
    ui.inputs["ink_text"] = field

    def commit():
        design = item["design"]
        if ui.doc.lookup(item["id"]) is not item or design.get("text") == field.text():
            return
        proposal = design.copy()
        try:
            _modify(proposal, {"text": field.text()})
        except ValueError as error:
            ui.window().notify(str(error))
        else:
            with ui.doc.edit("调整标注"):
                design["text"] = proposal["text"]
                item["name"] = annotation_title(design)
            sample.update()
        field.setText(design["text"])
    field.editingFinished.connect(commit)


def _timing(ui, item, pen, defaults, change):
    section(ui, "动画", "sparkle")
    rate = max(.001, item.get("speed", 1.))
    start = item.get("in", 0.)/rate
    available = start+item["duration"]
    delay = pen["delay"]/rate
    duration = pen["duration"]/rate

    def update():
        now = pen["delay"]/rate
        left = min(5/rate, max(0., available-now))
        end = max(.01, left, pen["duration"]/rate)
        with QSignalBlocker(duration_bar), QSignalBlocker(duration_editor):
            duration_bar.setMaximum(round(end*100))
            duration_editor.setMaximum(end)
            duration_bar.default = round(min(defaults["duration"]/rate, left)*100)
        warning.setText(tr("贴图将在片段结束后才出现，请缩短延迟。" if now >= available else "时长超过剩余片段，入场将被截断。"))
        warning.setVisible((pen["delay"]+pen["duration"])/rate > available+.0001)

    def write(key, value):
        change(key, value*rate)
        update()

    max_delay = min(5/rate, max(0., available-.05))
    ui.slider("入场延迟", "ink_delay", 0, max(.01, max_delay, delay), 0., "s", decimals=2,
              value=delay, fn=lambda v: write("delay", v))
    max_duration = min(5/rate, max(0., available-delay))
    ui.slider("入场时长", "ink_duration", 0, max(.01, max_duration, duration),
              min(defaults["duration"]/rate, max_duration), "s", decimals=2,
              value=duration, fn=lambda v: write("duration", v))
    duration_bar = ui.inputs["ink_duration"]
    duration_bar.setToolTip(tr("设为 0 秒可直接显示完整贴图"))
    duration_editor = ui.form.itemAt(ui.form.count()-1).layout().itemAt(3).widget()
    warning = label("", "small")
    warning.setWordWrap(True)
    ui.form.addWidget(warning)
    update()

    def animation(key, value):
        if item.get(key) == value:
            return
        with ui.doc.edit("调整贴图动画"):
            item[key] = value
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))
    if start > 0:
        reset = button("从片头重新播放入场动画", lambda: animation("in", 0.))
        reset.setStyleSheet(f"QPushButton{{color:{ink.action};background:transparent;border:0;}}")
        ui.form.addWidget(reset)
    leaving = item.get("exit_animation") or "none"
    choose(ui, {"none": "无", "fade": "淡出", "pop": "收缩"}, leaving,
           lambda value: animation("exit_animation", value), title="退场", access="贴图退场方式")
    if leaving != "none":
        ui.slider("出场时长", "exit_duration", 0, 2, min(.16, item["duration"]/4), "s", decimals=2)


def controls(ui):
    from .sticker_inspector import layer_controls, appearance
    item = ui.item
    design = item["design"]
    kind = design["symbol"][4:]
    pen = design["motion"]
    preset = items()[design["symbol"]+"."+pen["style"]]
    defaults = preset["design"]["motion"]
    ui.section("标注", "shape", detail=tr(preset["name"]))
    ui.form.setContentsMargins(0, 0, 0, 1)
    sample = Sample(item)
    ui.form.addWidget(sample)

    def style(value):
        if pen["style"] == value:
            return
        with ui.doc.edit("调整标注"):
            change_style(design, value)
            item["name"] = annotation_title(design)
        QTimer.singleShot(0, ui, lambda: ui.refresh(True))

    def change(key, value):
        with ui.doc.edit("调整标注", ("ink", key, item["id"])):
            if key in ("mirrored", "w", "rotation"):
                (design if key == "mirrored" else item)[key] = value
            else:
                lo, hi = LIMITS[key]
                pen[key] = max(lo, min(hi, value))
        sample.update()

    styles = choose(ui, STYLES, pen["style"], style, access="贴图风格")
    styles.setProperty("accessibilityIdentifier", "editor.ink.style")
    for tile in ui.group_buttons[-1].buttons():
        tile.setProperty("accessibilityIdentifier", "editor.ink.style")
    if "text" in design:
        _field(ui, kind, item, sample)
    color = InkColor(ui, "标注颜色", "ink_color")
    color.preview_widget = sample

    def slider(label, key, factor=1):
        lo, hi = LIMITS[key]
        ui.slider(label, "ink_"+key, lo*factor, hi*factor, defaults[key], "%" if factor==100 else "", factor,
                  value=pen[key], fn=lambda v: change(key, v))
        if factor == 1:
            ui.inputs["ink_"+key].knee = (hi-lo)/8.
    if kind in ENDPOINTS | {"focus", "encircle"}:
        slider("线宽", "stroke")
    if kind in ARROWS:
        slider("箭头大小", "head")
        slider("弧度", "bend", 100)
    if kind == "focus" or kind == "marker" and pen["style"] == "gloss":
        slider("圆角", "radius")
    if kind in ("underline", "marker"):
        ui.check("水平翻转", "ink_mirrored", value=design["mirrored"], fn=lambda v: change("mirrored", v))
    if kind in ARROWS:
        ui.hint("拖动两端调整起点和终点，拖动菱形调整弧度。")
    elif kind in BOXES:
        ui.hint("拖动边线控制点可单独调整宽度或高度。")
    elif kind == "pointer":
        ui.hint("空心点是指针起点，实心点是点击位置。")
    elif kind == "underline":
        ui.hint("从空心点起笔，向实心点划线。")
    elif kind == "steps":
        ui.hint("用空格分隔，最多 3 个编号，每个编号最多 3 位。")
    section(ui, "位置与尺寸", "move")
    position(ui)
    name = "长度" if kind in ENDPOINTS else "宽度" if kind in BOXES else "大小"
    ui.slider(name, "w", 2, 150, preset["width"], "%", 100, fn=lambda v: change("w", v))
    if kind in BOXES:
        aspect = ui.doc.data["width"]/ui.doc.data["height"]
        height = pen["height"]*aspect
        ui.slider("高度", "ink_height", .5*aspect, 100*min(2*aspect, max(1.5, height)),
                  defaults["height"]*aspect, "%", 100, value=height, fn=lambda v: change("height", v/aspect))
    ui.slider("旋转", "rotation", -180, 180, 0., "°", fn=lambda v: change("rotation", v))
    layer_controls(ui)
    _timing(ui, item, pen, defaults, change)
    appearance(ui, True)
    remove(ui, "删除贴图")
