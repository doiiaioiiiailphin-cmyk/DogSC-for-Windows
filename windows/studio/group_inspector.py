"""The editor's selection inspector, following EditorGroupInspector.swift."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QFileDialog

from engine.style import DEFAULT_STYLE
from .button_surfaces import install
from .group_properties import Batch, Field
from .mixed_readout import MixedReadout
from .measured_text import LineLabel
from .theme import button, ink, menu, row, symbol, tr

_NAMES = {
    "screen_effects": "画面效果",
    "spotlight": "突出",
    "blur": "柔化",
    "zoom": "缩放",
    "tilt": "3D 运镜",
    "camera_motion": "摄像头运动",
    "image": "贴图",
    "text": "贴图",
    "motion": "动效",
    "audio": "音频",
    "subtitle": "字幕",
    "video": "视频",
}


def selection_title(items):
    nouns = {tr(_NAMES.get(item.get("type"), "片段")) for item in items}
    noun = nouns.pop() if len(nouns) == 1 else tr("片段")
    return tr("%d 个%@").replace("%d", str(len(items))).replace("%@", noun)


class _GroupScroll(QObject):
    """The native mixed-selection page reserves its 17 pt gutter only on overflow."""

    def __init__(self, ui):
        super().__init__(ui.group_subtitle)
        self.ui, self.identity = ui, None
        self.bar = ui.viewport.verticalScrollBar()
        self.normal = self.bar.styleSheet()
        self.group = (
            self.normal
            + """
            QScrollBar:vertical {width:17px;}
            QScrollBar::handle:vertical:!hover:!pressed {background:transparent;}
        """
        )
        ui.group_subtitle.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.ShowToParent:
            self.bar.setStyleSheet(self.group)
        elif event.type() == QEvent.Type.HideToParent:
            self.bar.setStyleSheet(self.normal)
            if self.ui.page != "group":
                self.identity = None
        return False


def _header(ui, items):
    ui.title.setText(selection_title(items))
    ui.header_bar.setFixedHeight(67)
    ui.header_layout.setContentsMargins(10, 1, 11, 18)
    if not hasattr(ui, "group_subtitle"):
        ui.group_subtitle = LineLabel("值不同的显示 —", 12.5, 400, ink.secondary)
        ui.group_subtitle.setParent(ui.header_bar)
        ui.group_subtitle.setProperty("accessibilityIdentifier", "editor.inspector.multiple")
        ui.group_scroll = _GroupScroll(ui)
    ui.group_subtitle.setGeometry(16, 40, max(1, ui.width() - 32), 16)
    ui.group_subtitle.show()


class Group:
    def __init__(self, ui, items):
        self.ui, self.doc = ui, ui.doc
        self.ids = frozenset(item["id"] for item in items)
        self.batch = Batch(self.doc, self.ids)

    def valid(self):
        return (
            self.ui.page == "group"
            and self.ui.doc is self.doc
            and self.ui.group is self
            and self.ids == frozenset(self.doc.selection)
            and self.batch.editable()
        )

    def section(self, scope, title, icon):
        self.scope = scope
        self.items = self.batch.selected(scope)
        if not self.items:
            return False
        n = len(self.items)
        detail = None if n == len(self.ids) else tr("选中 %d 个").replace("%d", str(n))
        self.ui.section(title, icon, detail)
        self.ui.form.setContentsMargins(0, 0, 0, 1)
        self.ui.form.setSpacing(8)
        return True

    def field(self, key, fallback=None):
        return Field(self.ui, self.batch, self.scope, tuple(i["id"] for i in self.items), key, fallback)

    def write(self, field, value, action, refresh=False):
        if not self.valid():
            return False
        with self.doc.edit(tr(action)):
            for item in field.targets():
                field.put(item, value)
        if refresh:
            QTimer.singleShot(0, self.ui, lambda: self.ui.refresh(True) if self.valid() else None)
        return True

    def slider(self, title, key, default, lo=0, hi=100, suffix="%", mult=100, decimals=0):
        field = self.field(key, default)
        initial, mixed = field.read()
        focus = self.field("automatic", False) if field.scope == "zoom" and key in ("x", "y") else None

        def write(value):
            if self.write(field, value, title):
                update_readout()

        self.ui.slider(title, field.name, lo, hi, default, suffix, mult, decimals, value=initial, fn=write)
        bar = self.ui.inputs[field.name]
        bar.setObjectName(field.name)
        bar.setToolTip(tr("双击恢复默认值"))
        if suffix == "" and not decimals and lo >= 0:
            bar.knee = max((hi - lo) / 8, 1.0)
        layout = self.ui.form.itemAt(self.ui.form.count() - 1).layout()
        edit = layout.itemAt(layout.count() - 1).widget()
        edit.setObjectName(field.name + "_field")
        self.ui.inputs[edit.objectName()] = edit

        def update_readout():
            if not self.valid():
                return
            first, unequal = field.read()
            with QSignalBlocker(edit):
                edit.setValue(first * mult)
                value = f"{first:.2f}" if key == "perspective" else edit.textFromValue(edit.value()) + suffix
                edit.lineEdit().setText("—" if unequal else value)
            bar.setAccessibleDescription(tr("多个值") if unequal else value)
            edit.setAccessibleDescription(tr("多个值") if unequal else value)
            bar.setProperty("mixed", unequal)
            if focus and (origin := self.ui.inputs.get(focus.name)):
                automatic, mixed_focus = focus.read()
                origin.setText("—" if mixed_focus else tr("自动跟随" if automatic else "手动定位"))
                origin.setProperty("mixed", mixed_focus)

        def finish():
            update_readout()
            if self.valid():
                with QSignalBlocker(bar):
                    bar.setValue(field.read()[0] * mult * 10**decimals)

        def preview(value):
            with QSignalBlocker(bar):
                bar.setValue(value * 10**decimals)
            write(value / mult)

        edit.editingFinished.connect(finish)
        bar.sliderReleased.connect(finish)
        edit.readout = MixedReadout(
            bar, edit, update_readout, lambda: write(default), doc=self.doc, title=title, preview=preview
        )
        if mixed or key == "perspective":
            update_readout()
        return bar

    def points(self, title, key, default, maximum, mult=1.0):
        return self.slider(title, key, default, 0, maximum, "", mult)

    def multiplier(self, title, key, default, lo, hi):
        return self.slider(title, key, default, lo, hi, "×", 1.0, 2)

    def degrees(self, title, key, maximum):
        return self.slider(title, key, 0.0, -maximum, maximum, "°", 1.0)

    def toggle(self, title, key, default=False):
        field = self.field(key, default)
        value, mixed = field.read()
        caption = tr(title) + "  —" if mixed else title
        switch = self.ui.check(
            caption, field.name, value=value and not mixed, fn=lambda v: self.write(field, v, title, True)
        )
        switch.setProperty("mixed", mixed)
        switch.setObjectName(field.name)

    def choice(self, title, key, options, default=None):
        field = self.field(key, default)
        current, mixed = field.read()
        strip = row(gap=8)
        caption = LineLabel(title, 12, 500, ink.secondary)
        strip.addWidget(caption)
        strip.addStretch()

        def show():
            if not self.valid():
                return
            first, unequal = field.read()
            items = []
            if key == "background":
                items.extend([("选择图片或视频…", lambda: self.choose_image(field)), None])
            for i, (value, text) in enumerate(options.items()):
                if key == "background" and i == 5:
                    items.append(None)
                check = "check" if not unequal and value == first else ""
                items.append((text, lambda v=value: self.write(field, v, title, True), check))
            menu(control, items)

        value = "—" if mixed else options.get(current)
        if value is None and key == "background":
            value = {"image": "图片", "video": "动态壁纸"}.get(current[0])
        if value is None and key == "cursor_smoothing":
            value = "线性" if current == 0 else "灵动"
        control = button(value or "—", show, "chevronDown", size=10)
        control.setAccessibleName(tr(title))
        control.setObjectName(field.name)
        control.setProperty("mixed", mixed)
        control.setFixedHeight(28)
        control.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        # SwiftUI's borderless menu keeps the accent on both parts at rest.
        control.setStyleSheet(
            "font-size:12px;font-weight:500;padding:0 4px;border:0;"
            f"background:transparent;color:{ink.action};"
        )
        symbol(control, "chevronDown", ink.action)
        strip.addWidget(control)
        self.ui.form.addLayout(strip)
        self.ui.inputs[field.name] = control

    def choose_image(self, field):
        from .media import MEDIA_FILTER, kind

        path, _ = QFileDialog.getOpenFileName(self.ui, tr("选择图片或视频…"), "", MEDIA_FILTER)
        if path and kind(path) in ("image", "video"):
            self.write(field, (kind(path), path), "选择自定义壁纸", True)

    def cursor_grid(self):
        from .cursor_inspector import assets, DARK, WHITE, Tile, Swatch
        from .inspector_cards import ChoiceGrid

        field = self.field("cursor")
        current, mixed = field.read()
        if mixed:
            current = "none"
        if current in (DARK, WHITE):
            self.ui.group_arrow = current

        def select(value):
            if self.write(field, value, "调整光标样式", True) and self.ui.settings:
                self.ui.settings.setValue("editor/cursor_theme", value)

        tiles = []
        for key, asset in assets().items():
            if key == WHITE:
                continue
            variant = getattr(self.ui, "group_arrow", DARK) if key == DARK else key
            tile = Tile(self.ui, variant, asset["name"], current == variant, select)
            tile.setObjectName("editor.cursor." + asset["id"])
            tiles.append(tile)
        grid = ChoiceGrid(self.ui, tiles, "cursor")
        self.ui.form.addWidget(grid)
        self.ui.inputs[field.name] = grid
        if current in (DARK, WHITE):
            strip = row(gap=10)
            caption = LineLabel("箭头颜色", 13, 400, ink.secondary)
            caption.setFixedHeight(30)
            strip.addWidget(caption, 1)
            for key, title, color in ((DARK, "黑色", "#0B1424"), (WHITE, "白色", "#FFFFFF")):
                strip.addWidget(Swatch(title, color, key == current, lambda k=key: select(k), arrow=True))
            self.ui.form.addLayout(strip)

    def primary(self):
        from .inspector import PATTERNS
        from engine.native_core import CLICK_IDS

        defaults = DEFAULT_STYLE
        if self.section("primary", "画面", "layout"):
            self.multiplier("缩放", "scale", 1.0, 0.25, 4.0)
            self.slider("水平位置", "x", 0.5)
            self.slider("垂直位置", "y", 0.5)
            self.points("边距", "padding", defaults["padding"], 360, 10.8)
            self.points("圆角", "radius", defaults["radius"], 160)
            self.points("描边", "border", defaults["border"], 40)
            self.slider("阴影", "shadow", defaults["shadow"])
            self.choice("背景", "background", {("pattern", k): v for k, v in PATTERNS.items()})
            self.points("背景模糊", "background_blur", defaults["background_blur"], 80)
        if self.section("recording", "光标", "cursor"):
            self.toggle("显示光标", "cursor_visible")
            self.cursor_grid()
            self.multiplier("大小", "cursor_size", defaults["cursor_size"], 0.25, 6.0)
            self.choice("移动手感", "cursor_smoothing", {0.7: "平滑", 0.42: "适中", 0.18: "快速"})
            self.toggle("静止后隐藏", "cursor_hide_idle")
            self.choice(
                "点击动画",
                "click",
                dict(zip(CLICK_IDS, ("涟漪扩散", "柔和光晕", "弹性双环", "聚焦微闪", "无效果"))),
            )
            self.toggle("按下反馈", "cursor_press")

    def visual(self):
        if self.section("visual", "画面叠加", "stack"):
            has_video = any(row["type"] == "video" for row in self.items)
            self.slider("大小", "w", 1.0, 10 if has_video else 2, 150)
            self.slider("水平位置", "x", 0.5)
            self.slider("垂直位置", "y", 0.5)
            self.slider("不透明度", "opacity", 1.0)
        if self.section("video", "视频", "film"):
            self.multiplier("取景缩放", "content_scale", 1.0, 1.0, 4.0)
            self.slider("圆角", "mask_radius", 0.12, 0, 50)
            self.slider("音量", "volume", 1.0)
        if self.section("sticker", "贴图", "halfCircle"):
            self.degrees("旋转", "rotation", 180)
            self.slider("阴影", "shadow", 0.24)
            self.points("圆角", "radius", 0.0, 160)
            self.points("描边", "border", 0.0, 40)
        if self.section("mask", "柔化与突出", "regionBlur"):
            self.slider("强度", "intensity", 0.55)
            self.slider("圆角", "roundness", 0.08, 0, 50)
            if all(row["type"] == "spotlight" for row in self.items):
                self.slider("四周暗度", "opacity", 0.22)
            self.choice("淡入淡出", "transition_style", {"none": "无", "linear": "线性", "smooth": "平滑"})

    def motion(self):
        from formats.optics import CURVE
        from .inspector import TEXTURES

        curves = {k: CURVE[k] for k in ("linear", "quadratic", "smooth", "quintic", "spring", "custom")}
        if self.section("zoom", "缩放", "zoom"):
            self.multiplier("缩放倍率", "scale", 1.5, 1.0, 6.0)
            if all(row.get("target") != "video" for row in self.items):
                self.choice("焦点", "automatic", {True: "自动跟随", False: "手动定位"}, False)
            self.slider("水平位置", "x", 0.5)
            self.slider("垂直位置", "y", 0.5)
            self.choice("缩放曲线", "easing", curves, "smooth")
        if self.section("tilt", "屏幕 3D", "move"):
            self.multiplier("目标大小", "scale", 1.0, 0.25, 4.0)
            self.degrees("旋转 X", "pitch", 75)
            self.degrees("旋转 Y", "yaw", 75)
            self.degrees("旋转 Z", "roll", 180)
            self.slider("透视", "perspective", 1.0, 0, 2, "", 1.0, 2)
            self.choice("过渡曲线", "easing", curves, "smooth")
        if self.section("camera", "摄像头运动", "camera"):
            self.slider("大小", "size", 0.25, 5, 100)
            self.slider("不透明度", "opacity", 1.0)
            self.slider("圆角", "roundness", 0.0)
            self.choice("过渡曲线", "easing", curves, "smooth")
        if self.section("lens", "画面效果", "lens"):
            self.toggle("景深虚化", "focus_active")
            self.slider("虚化强度", "focus", 0.55)
            self.toggle("暗角", "vignette_active")
            self.slider("暗角强度", "vignette", 0.3)
            self.choice("镜头质感", "texture", TEXTURES | {"none": "原画"})
            self.slider("质感强度", "texture_strength", 0.55)

    def sound(self):
        if self.section("primary", "主轨声音", "speaker"):
            default = DEFAULT_STYLE | self.doc.data.get("style", {})
            self.slider("系统声音", "system_volume", default["system_volume"])
            self.toggle("静音系统声音", "system_muted")
            self.slider("麦克风", "mic_volume", default["mic_volume"])
            self.toggle("静音麦克风", "mic_muted")
        if self.section("sound", "音频", "speaker"):
            self.slider("音量", "volume", 1.0)
            self.slider("淡入", "fade_in", 0.0, 0, 5, "s", 1.0, 2)
            self.slider("淡出", "fade_out", 0.0, 0, 5, "s", 1.0, 2)
            self.toggle("静音", "muted")
            self.toggle("人声出现时降低音量", "duck")

    def subtitles(self):
        if self.section("subtitle", "字幕样式", "subtitle"):
            from .captions import CaptionStyle

            style = CaptionStyle(self.doc, [cue["id"] for cue in self.items], active=self.valid)
            self.ui.form.addWidget(style)
            self.ui.inputs.update(style.inputs)

            def changed(key):
                if key in ("second_visible", "reset"):
                    QTimer.singleShot(0, style, lambda: self.ui.refresh(True) if self.valid() else None)
                else:
                    self.ui.adjust_form()

            style.changed.connect(changed)

    def remove(self):
        if not self.valid():
            return
        from .timeline_transfer import remove_selection
        self.doc.commit()
        self.doc.begin(tr("删除所选"))
        try:
            remove_selection(self.doc)
        except BaseException:
            self.doc.commit(cancel=True)
            raise
        self.doc.commit()
        self.ui.home()

    def contents(self):
        self.primary()
        self.visual()
        self.motion()
        self.sound()
        self.subtitles()
        self.ui.end_section()
        caption = tr("删除 %d 个").replace("%d", str(len(self.ids)))
        delete = button(caption, self.remove, "trash", "danger", 15)
        delete.setFixedHeight(30)
        delete.setStyleSheet("font-size:13px;font-weight:500;padding:0 11px;")
        install(delete, "destructive")
        self.ui.form.addWidget(delete)
        self.ui.inputs["group_delete"] = delete


def show_group(ui):
    items = ui.doc.selected()
    ui.item = None
    ui.form.setContentsMargins(16, 4, 16, 24)
    ui.form.setSpacing(16)
    _header(ui, items)
    group = ui.group = Group(ui, items)
    # The SwiftUI group has .id(items). Retain disclosure state during
    # refreshes of the same selection but start a different group expanded.
    identity = id(ui.doc), group.ids
    if ui.group_scroll.identity != identity:
        for key in list(ui.disclosures):
            if key[0] == "group":
                del ui.disclosures[key]
        ui.group_scroll.identity = identity
    group.contents()
    ui.content.setEnabled(group.valid())
