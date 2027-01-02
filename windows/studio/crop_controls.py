"""The crop inspector, its compact popover, and the matching monitor bar."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel, QWidget

from ui_motion import Motion

from . import crop_geometry as geo
from .crop_canvas import CropCanvas
from .crop_scope import Draft
from .inspector import Inspector, Switch
from .overlay_controls import Scrub, section
from .popover import EditorPopover
from .segmented import Segments
from .theme import button, col, font, icon, ink, label, line, panel, row, scroll, symbol, tool, tr


def _tag(widget, key):
    widget.setProperty("accessibilityIdentifier", "editor.crop." + key)
    return widget


def _width(title, size, bold=False):
    return round(QFontMetricsF(font(size, bold)).horizontalAdvance(title)) if not all(
        "\u4e00" <= ch <= "\u9fff" for ch in title) else size * len(title)


def _quiet(enabled=True, *, inside_tile=False):
    if inside_tile:
        # In a section tile the idle control uses the panel surface. Match the
        # half-point outline with a half-opacity 1px border at Windows scale.
        rgb = "244,246,249" if ink.dark else "24,28,36"
        return (f"QPushButton{{font-size:12px;font-weight:500;padding:0;border-radius:8px;"
                f"color:{ink.title};background:{ink.sheet};border:1px solid rgba({rgb},6);}}"
                f"QPushButton:enabled:hover{{background:rgba({rgb},18);border-color:rgba({rgb},12);}}"
                f"QPushButton:enabled:pressed{{background:rgba({rgb},31);}}")
    rgb = "255,255,255" if ink.dark else "0,0,0"
    return ("QPushButton{font-size:12px;font-weight:500;padding:0;border-radius:8px;"
            f"background:rgba({rgb},{15 if enabled else 6})}}"
            f"QPushButton:enabled:hover{{background:rgba({rgb},23)}}"
            f"QPushButton:enabled:pressed{{background:rgba({rgb},32)}}")


def _scope(session):
    result = Segments(((False, "整份录制", ""), (True, "仅这一段", "")), session.draft.segment_only, session.scope)
    for key, item in result.buttons.items():
        _tag(item, "scope")
        item.setToolTip(tr("只有这一段用这个裁切，其余仍跟随整份录制" if key else "这份录制的每一处都用同一个裁切"))
    return _tag(result, "scope")


def segment_actions(ui, clip):
    """EditorInspectorScopeControls.segmentCropScope."""
    from .crop_scope import inherit, spread

    def change(callback):
        callback(ui.doc, clip)
        ui.refresh(True)

    layout = col(margin=(8, 6, 8, 0), gap=6)
    note = label("已单独裁切此段，不跟随整份录制")
    note.setStyleSheet(f"font-size:11px;color:{ink.secondary};")
    note.setFixedHeight(14)
    layout.addWidget(note)
    actions = row(gap=8)
    for title, fn in (("恢复跟随整份录制", inherit), ("把此段裁切用于整份录制", spread)):
        b = button("", lambda f=fn: change(f))
        b.setAccessibleName(tr(title))
        # EditorGhostButtonStyle wraps the second action at the available width.
        caption = label(title)
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setStyleSheet("font-size:12px;font-weight:500")
        caption.setWordWrap(True)
        caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row(b, (10, 0, 10, 0)).addWidget(caption)
        if ink.language == "zh":
            b.setFixedSize(116 if fn is inherit else 128, 28 if fn is inherit else 30)
        else:
            b.setMinimumHeight(32)
            b.setMinimumWidth(0)
        b.setStyleSheet("padding:0;")
        b.setEnabled(not ui.doc.locked(clip))
        actions.addWidget(b, 0 if ink.language == "zh" else 1)
    if ink.language == "zh":
        actions.addStretch(1)
    layout.addLayout(actions)
    ui.form.addLayout(layout)


def _sync(choices, key):
    if choices.selected == key:
        return
    choices.buttons[key].setChecked(True)


class _Follow(QWidget):
    def __init__(self, session):
        super().__init__()
        self.session = session
        self.setFixedHeight(18)
        self.caption = label("画布跟随")
        layout = row(self, 0, 8)
        layout.addWidget(self.caption)
        self.toggle = _tag(Switch(False), "follow")
        self.toggle.setAccessibleName(tr("画布跟随"))
        self.toggle.clicked.connect(session.follow)
        layout.addWidget(self.toggle)
        layout.addStretch(1)
        self.setToolTip(tr("同时改变整个工程的画布比例"))

    def refresh(self):
        d = self.session.draft
        self.toggle.setChecked(d.can_follow and d.follow)
        self.toggle.setAccessibleDescription(tr("开启" if self.toggle.isChecked() else "开关状态 · 关闭"))
        self.setEnabled(d.can_follow)
        self.caption.setStyleSheet(f"font-size:11px;color:{ink.secondary if d.can_follow else ink.dim};")


class _Margin(Scrub):
    """The same paired readouts, bound to the draft rather than the document."""
    def __init__(self, ui, index, title):
        super().__init__(ui, index, title, tr("裁切") + " · " + tr(title), ui.margin)
        self.scale, self.unit = 1., ""
        self.previous = None

    def begin(self):
        self.previous = list(self.ui.session.monitor.canvas.crop)

    def finish(self, cancel=False):
        if not (self.typing or self.dragging):
            return
        # Hiding the focused QLineEdit emits editingFinished synchronously.
        # Consume the original crop before that nested callback can clear it.
        previous, self.previous = self.previous, None
        rollback = cancel or not self.valid
        super().finish(cancel)
        if rollback and previous is not None and not self.ui.session.closed:
            self.ui.session.view.set_box(previous)


class CropPanel(QWidget):
    page = "crop"
    item = None
    end_section = Inspector.end_section

    def __init__(self, session, owner=None):
        super().__init__(owner)
        self.session = session
        self.inputs, self.disclosures = {}, {}
        self.quick = owner is None
        d = session.draft
        title = tr("裁切 · %@").replace("%@", d.name)
        self.setAccessibleName(title)
        root = col(self)
        if self.quick:
            self.setFixedWidth(336)
            self.content = self
            self.page_form = root
            root.setContentsMargins(16, 0, 16, 10)
        else:
            self.setObjectName("sheet")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            self.header = label(title, "title")
            self.header.setContentsMargins(16, 1, 16, 0)
            self.header.setFixedHeight(49)
            root.addWidget(self.header)
            root.addWidget(line())
            self.content = panel()
            self.page_form = col(self.content, (16, 4, 16, 24))
            self.viewport = scroll(self.content)
            self.viewport.verticalScrollBar().setStyleSheet(owner.viewport.verticalScrollBar().styleSheet())
            root.addWidget(self.viewport, 1)
            owner.installEventFilter(self)
            self.setGeometry(owner.rect())
        self.page_form.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scope = self.follow = self.note = None
        if d.choice and not self.quick:
            section(self, "范围", "fit")
            self.scope = _scope(session)
            self.form.addWidget(self.scope)
            self.note = self._note()
            self.form.addWidget(self.note)
        section(self, "比例", "aspect")
        self.aspects = Segments([(k, d.captions.get(k,k), "") for k in d.aspect_choices], d.aspect, session.choose)
        _tag(self.aspects, "aspect")
        for k, b in self.aspects.buttons.items():
            _tag(b, "aspect")
            b.setToolTip(tr({"自由": "自由裁切", "原始": "原始比例"}.get(k, d.captions.get(k,k))))
        self.form.addWidget(self.aspects)
        section(self, "边距", "layout")
        for i, (caption, a, b) in enumerate((("水平", "左", "右"), ("垂直", "上", "下"))):
            line_layout = row(gap=10)
            title = label(caption)
            title.setStyleSheet(f"font-size:13px;color:{ink.secondary};")
            title.setFixedWidth(64)
            line_layout.addWidget(title)
            pair = row(gap=6)
            pair.addWidget(_Margin(self, i * 2, a), 1)
            pair.addWidget(_Margin(self, i * 2 + 1, b), 1)
            line_layout.addLayout(pair, 1)
            self.form.addLayout(line_layout)
        self.end_section()
        footer = col()
        self.form.addLayout(footer)
        self.form = footer
        if d.choice or self.quick:
            self.follow = _Follow(session)
            self.form.addSpacing(10)
            self.form.addWidget(self.follow)
        if not self.quick:
            caption = label("裁切后尺寸")
            caption.setStyleSheet(f"font-size:12px;color:{ink.mark};")
            self.pixels = label("")
            self.pixels.setStyleSheet(f"font-size:12px;color:{ink.secondary};")
            self.pixels.setFixedHeight(22)
            info = row()
            info.addWidget(caption)
            info.addStretch(1)
            info.addWidget(self.pixels)
            self.form.addSpacing(12)
            self.form.addLayout(info)
            self.form.addSpacing(10)
            self.reset = _tag(button("还原", session.reset, "refresh", size=13), "inspector-reset")
            self.reset.setFixedHeight(28)
            self.reset.setStyleSheet(_quiet())
            self.reset.setToolTip(tr("还原为完整画面"))
            self.form.addWidget(self.reset)
            self.form.addSpacing(10)
            self.form.addWidget(self._note("在画面上拖动边缘或四角，拖动框内可整体移动。"))
            self.form.addSpacing(12)
        self.adjust_form()

    def _note(self, title=""):
        note = label(title)
        note.setWordWrap(True)
        if ink.language == "zh":
            note.setFixedHeight(14)
            note.setWordWrap(False)
        else:
            note.setMinimumHeight(14)
        note.setStyleSheet(f"font-size:11px;color:{ink.mark};")
        return note

    def section(self, title, glyph):
        Inspector.section(self, title, glyph)

    def adjust_form(self):
        self.page_form.invalidate()
        if self.quick:
            self.updateGeometry()
        else:
            Inspector.adjust_form(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize and obj is self.parentWidget():
            self.setGeometry(obj.rect())
            self.raise_()
        return super().eventFilter(obj, event)

    def margin(self, key, value):
        d = self.session.draft
        d.aspect = "自由"
        box = self.session.monitor.canvas.crop
        if box is None:
            return
        axis = key // 2
        values = list(geo.margins(box, d.size))
        values[key] = value
        self.session.view.set_box(geo.with_margins(box, d.size, axis, *values[axis * 2:axis * 2 + 2]))

    def refresh(self, box, text):
        d = self.session.draft
        if self.scope:
            _sync(self.scope, d.segment_only)
            self.note.setText(tr("仅第 %lld 段使用此裁切。").replace("%lld", str(d.number)) if d.segment_only
                              else tr("已单独裁切的其他片段保留各自的选区。"))
        _sync(self.aspects, d.aspect)
        limits = geo.limits(box, d.size)
        for key, value in enumerate(geo.margins(box, d.size)):
            field = self.inputs[key]
            field.maximum = limits[key]
            field.show_value(value)
        if self.follow:
            self.follow.refresh()
        if not self.quick:
            self.pixels.setText(text)
            can_reset = tuple(box) != geo.FULL
            if can_reset != self.reset.isEnabled():
                self.reset.setStyleSheet(_quiet(can_reset))
                self.reset.setEnabled(can_reset)


class _Disclosure(QLabel):
    def __init__(self):
        super().__init__()
        self.setFixedSize(11, 11)
        self.turn = Motion(self, "snappy", lambda _: self.update())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(5.5, 5.5)
            p.rotate(180. * self.turn.current)
            p.translate(-5.5, -5.5)
            icon("chevronDown", 11, ink.focus).paint(p, self.rect())


class CropBar:
    def __init__(self, session):
        self.session = session
        m = session.monitor
        self.options = _tag(button("", session.quick_panel), "options")
        self.options.setToolTip(tr("裁切比例与像素边距"))
        self.options.setAccessibleName(self.options.toolTip())
        self.options.setObjectName("cropOptions")
        self.options.setStyleSheet("QPushButton#cropOptions{padding:0;border-radius:8px;"
                                   f"background:{ink.selection}}}")
        options = row(self.options, (8, 0, 8, 0), 6)
        mark = label("")
        mark.setPixmap(icon("crop", 15, ink.focus).pixmap(15, 15))
        self.current = label("")
        self.current.setStyleSheet(f"font-size:12px;font-weight:600;color:{ink.focus};")
        self.arrow = _Disclosure()
        for w in (mark, self.current, self.arrow):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            options.addWidget(w)
        self.grid = _tag(tool("grid", "构图参考线，仅预览", session.grid, 28, 15, check=True), "grid")
        self.grid.setAccessibleName(tr("构图参考线"))
        self.reset = _tag(tool("refresh", "还原为完整画面", session.reset, 28, 15), "reset")
        self.preview = _tag(button("", session.preview, "eye", size=15), "preview")
        self.pixels = _tag(label(""), "pixels")
        self.pixels.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pixels.setStyleSheet(f"font-size:12px;font-weight:600;color:{ink.secondary};")
        self.scope = _scope(session) if session.draft.choice else _Follow(session)
        self.cancel = _tag(button("取消", lambda: m.end_crop(False)), "cancel")
        self.cancel.setStyleSheet("font-size:12px;font-weight:500;padding:0;")
        self.cancel.setToolTip(tr("取消裁切（Esc）"))
        self.confirm = _tag(button("完成", lambda: m.end_crop(True), "check", "primary", 14), "confirm")
        self.confirm.setStyleSheet("font-size:12px;font-weight:600;padding:0;")
        self.confirm.setToolTip(tr("完成裁切（Enter）"))
        self.confirm.setAccessibleName(self.confirm.toolTip())
        self.children = (self.options, self.grid, self.reset, self.preview, self.pixels, self.scope, self.cancel, self.confirm)
        for child in self.children:
            child.setParent(m)
            child.show()

    def refresh(self, box, text):
        d = self.session.draft
        if d.choice:
            _sync(self.scope, d.segment_only)
        else:
            self.scope.refresh()
        self.current.setText(tr(d.captions.get(d.aspect,d.aspect)))
        self.options.setAccessibleDescription(self.current.text())
        self.grid.setChecked(d.grid)
        self.grid.setEnabled(not d.previewing)
        symbol(self.grid, "grid", ink.focus if d.grid else ink.secondary)
        self.grid.setStyleSheet(f"QToolButton:checked{{background:{ink.selection};border-radius:8px}}")
        self.reset.setEnabled(tuple(box) != geo.FULL or d.aspect != "自由")
        title = tr("继续裁切" if d.previewing else "预览选区")
        self.preview.setAccessibleName(title)
        self.preview.setToolTip(title + "  " + "Space")
        color = ink.focus if d.previewing else ink.title
        self.preview.setStyleSheet(_quiet() + f"QPushButton{{color:{color}}}")
        symbol(self.preview, "crop" if d.previewing else "eye", color)
        self.pixels.setText(text)
        self.pixels.setAccessibleName(text)

    def layout(self, inset, width, y, tools_y, stacked):
        def place(widget, x, cy, w, h=28):
            widget.setGeometry(inset + max(0, round(x)), cy - h // 2, w, h)
        compact = width < 400
        self.current.setVisible(width >= 450)
        # SwiftUI intrinsic widths from the macOS crop toolbar's AX frames.
        measured = {"9:16": 26, "16:9": 26, "1:1": 16, "4:3": 20}
        ow = 48 if width < 450 else 54 + measured.get(self.current.text(), _width(self.current.text(), 12, True))
        start = 0 if stacked else 186
        place(self.options, start, tools_y, ow)
        place(self.grid, start + ow + 4, tools_y, 28)
        place(self.reset, start + ow + 36, tools_y, 28)
        self.confirm.setText(tr("完成") if width >= 435 else "")
        confirm = 45 + _width(self.confirm.text(), 12, True) if self.confirm.text() else 40
        cancel = 14 + _width(self.cancel.text(), 12)
        actions = width - confirm - cancel - 5
        place(self.confirm, width - confirm, tools_y, confirm, 29)
        place(self.cancel, actions, tools_y, cancel)
        if self.session.draft.choice:
            scope, h = (145 if width < 510 else 172), 30
        else:
            self.scope.caption.setVisible(width >= 360)
            scope = 31 if width < 360 else 39 + _width(self.scope.caption.text(), 11)
            h = 18
        scope_x = (width if stacked else actions - 10) - scope
        place(self.scope, scope_x, y, scope, h)
        title = self.preview.accessibleName()
        self.preview.setText("" if compact else title)
        preview = 35 if compact else 41 + _width(title, 12)
        pixels = round(62 + (len(self.pixels.text()) - 9) * 7.5)
        pixels_x = (width - pixels) / 2 if stacked else scope_x - 10 - pixels
        if stacked:
            pixels_x = min(actions - 12 - pixels, max(start + ow + 76, pixels_x))
        place(self.pixels, pixels_x, tools_y, pixels, 15)
        left = 70 if self.session.monitor.duration_label.isHidden() else 161
        if not stacked:left = start + ow + 64
        right = scope_x if stacked else pixels_x
        x = min(right - 12 - preview, max(left + 12, (width - preview) / 2))
        place(self.preview, x, y, preview)

    def close(self):
        for child in self.children:
            child.hide()
            child.deleteLater()


class CropSession(QObject):
    def __init__(self, monitor, clip):
        super().__init__(monitor)
        self.monitor = monitor
        self.closed = False
        self.popup = self.panel = None
        self.disabled = []
        self.editor = monitor.window()
        image = monitor.canvas.crop_source
        self.draft = Draft(monitor.doc.data, clip, (image.width(), image.height()))
        monitor.canvas.crop = list(self.draft.selection)
        self.view = CropCanvas(self)
        self.bar = CropBar(self)
        owner = getattr(self.editor, "inspector", None)
        if owner is not None:
            self.panel = CropPanel(self, owner)
            self.panel.show()
            self.panel.raise_()
            header = self.editor.header
            self.export_hint = header.export.toolTip()
            header.export.setToolTip(tr("请先完成或取消裁切"))
            if not header.export.graphicsEffect():
                self.disabled_export = QGraphicsOpacityEffect(header.export)
                self.disabled_export.setOpacity(.4)
                header.export.setGraphicsEffect(self.disabled_export)
            for item in (header.disclosure, header.preset, header.delete, header.options,
                         header.export, self.editor.timeline, self.editor.bar, owner.header_bar, owner.viewport):
                if item.isEnabled():
                    item.setEnabled(False)
                    self.disabled.append(item)

    def quick_panel(self):
        if self.popup:
            self.popup.close()
            return
        content = CropPanel(self)
        self.popup = EditorPopover(self.bar.options, content, edge="bottom", content_sized=True, animates_entrance=True)
        self.popup.dismissed.connect(self._dismiss)
        self.bar.arrow.turn.play()
        self.refresh()
        self.popup.popup()

    def _dismiss(self):
        self.popup = None
        if not self.closed:
            self.bar.arrow.turn.play(0.)

    def refresh(self):
        if self.closed:
            return
        box = self.monitor.canvas.crop
        w, h = geo.pixel_size(box, self.draft.size)
        text = f"{w} × {h}"
        if self.panel:
            self.panel.refresh(box, text)
        if self.popup:
            self.popup.content.refresh(box, text)
        self.bar.refresh(box, text)
        self.monitor._layout_stage()

    def scope(self, value):
        if self.draft.choice:
            self.draft.segment_only = value
            self.refresh()

    def follow(self, value):
        if self.draft.can_follow:
            self.draft.follow = value
            self.refresh()

    def choose(self, aspect):
        if self.draft.aspect == aspect:
            return
        self.draft.aspect = aspect
        ratio = geo.ratio_of(aspect, self.draft.size)
        if ratio is not None:
            self.view.set_box(geo.fitted(ratio, self.monitor.canvas.crop), True)
        else:
            self.refresh()

    def reset(self):
        self.draft.aspect = "自由"
        self.view.set_box(geo.FULL, True)

    def grid(self):
        self.draft.grid = not self.draft.grid
        self.view.grid_fade.play(float(self.draft.grid))
        self.refresh()

    def preview(self):
        self.draft.previewing = not self.draft.previewing
        self.view.hover(None)
        self.view.fade.play(float(self.draft.previewing))
        self.refresh()

    def close(self):
        self.closed = True
        if self.popup:
            self.popup.close()
        for motion in self.findChildren(Motion):
            motion.stop()
        self.monitor.canvas.unsetCursor()
        if self.panel:
            self.editor.inspector.removeEventFilter(self.panel)
            self.panel.hide()
            self.panel.deleteLater()
            self.editor.header.export.setToolTip(self.export_hint)
            if getattr(self, "disabled_export", None):
                self.editor.header.export.setGraphicsEffect(None)
        for item in self.disabled:
            item.setEnabled(True)
        self.bar.close()
        self.deleteLater()

