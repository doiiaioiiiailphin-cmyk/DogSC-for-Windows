"""EditorCanvasOverlayQuickControls. Toolbar positions are in the canvas widget's coordinates."""
from __future__ import annotations

from copy import deepcopy
from math import ceil

from PySide6.QtCore import QEvent, QObject, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QGraphicsDropShadowEffect, QPushButton, QSplitter, QSplitterHandle,
    QToolButton, QWidget,
)

from engine.stickers import is_sticker
from ui_motion import Motion, continuous
from .asset_chrome import between, tone
from .button_surfaces import draw_plate
from .document import finish, uid
from .editor_tools import action_menu, chrome
from .measured_text import _run, draw_line, measured_line
from .parameters import ParameterSlider
from .theme import glyph, ink, row, tr

HEIGHT = 34
BUTTON = 28
MARGIN = GAP = 8


def placement(bounds, frame, available, width):
    """Place above, below, or inside the visible portion, in this order."""
    visible = bounds.intersected(frame)
    target = visible if not visible.isEmpty() else bounds
    edges = QRectF(available).adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)
    width = min(width, max(edges.width(), 1))
    x = min(max(target.left(), edges.left()), edges.right() - width)
    above = target.top() - GAP - HEIGHT
    below = target.bottom() + GAP
    if above >= edges.top():
        y = above
    elif below + HEIGHT <= edges.bottom():
        y = below
    else:
        y = min(max(target.top() + GAP, edges.top()), edges.bottom() - HEIGHT)
    return QRectF(x, y, width, HEIGHT)


def editing(canvas):
    """Independent of selection, so motion-element tools share the visibility rules."""
    return not (QApplication.applicationState() != Qt.ApplicationState.ApplicationActive
                or canvas.window().isMinimized() or canvas.quick.resizing
                or canvas.playing or canvas.skimming or canvas.drag is not None
                or canvas.crop is not None or canvas.crop_view is not None
                or canvas.framing or canvas.property("screening")
                or canvas.frame is None or canvas.frame.isNull()
                or getattr(canvas.window(), "is_closed", False))


class _FloatSurface:
    """EditorFloatBarButtonSurface uses micro timing for both hover and selection."""

    def __init__(self, title="", symbol="", help_text="", action=None, *, raised=False, chevron=False):
        super().__init__()
        self.setText(tr(title))
        self.setAccessibleName(tr(title or help_text))
        self.setToolTip(tr(help_text or title))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("QToolButton{border:none;background:transparent;padding:0;}")
        self.setProperty("glyph", symbol)
        self.setCheckable(True)
        self.raised = raised
        self.chevron = chevron
        self.hot = Motion(self, "micro", lambda _: self.update())
        self.lit = Motion(self, "micro", lambda _: self.update())
        self.setFixedHeight(BUTTON)
        self.label(title)
        if action is not None:
            self.clicked.connect(lambda: action())

    def nextCheckState(self):
        # The model owns the selection. Pressing an active preset keeps it active.
        pass

    def label(self, value):
        label = tr(value)
        self.setText(label)
        symbol = self.property("glyph")
        self.icon_size = (14 if label else 16) if symbol else 0
        # The 12.5pt Chinese square advance is sampled by the native
        # single-glyph entrance label. Preserve it for unmeasured CJK runs.
        self.text_width = measured_line(label, 12.5, weight=500)[1] or 0.
        if label and not self.text_width:
            square = measured_line("无", 12.5, weight=500)[1]
            if square and all("\u4e00" <= c <= "\u9fff" for c in label):
                self.text_width = square * len(label)
            else:
                self.text_width = _run(label, 12.5, 500)[-1]
        self.body_width = (self.icon_size + self.text_width
                           + (5 if symbol and label else 0) + (14 if self.chevron else 0))
        self.setFixedWidth(max(BUTTON, ceil(self.body_width + 14)))

    def select(self, enabled, *, animate=True):
        if self.isChecked() == enabled:
            return
        self.setChecked(enabled)
        self.lit.play(float(enabled), start=None if animate else float(enabled))

    def enterEvent(self, event):
        super().enterEvent(event)
        self.hot.play(float(self.isEnabled()))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.hot.play(0.)

    def paintEvent(self, event):
        selected = self.lit.current
        hovered = self.hot.current if self.isEnabled() else 0.
        area = QRectF(self.rect())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            alpha = (.0 if self.raised else .08) * selected + .045 * hovered * (1 - selected)
            if alpha > 0:
                painter.fillPath(continuous(area, 7), chrome(alpha))
            if not self.isEnabled():
                painter.setOpacity(.45)
            color = between(QColor(ink.secondary), QColor(ink.title), max(hovered, selected))
            x = (area.width() - self.body_width) / 2
            size = self.icon_size
            if size:
                glyph(painter, self.property("glyph"), QRectF(x, (BUTTON - size) / 2, size, size), color)
                x += size + 5
            if self.text():
                painter.setPen(color)
                draw_line(painter, QRectF(x, 0, self.text_width, BUTTON),
                          self.text(), 12.5, 500, Qt.AlignmentFlag.AlignHCenter)
                x += self.text_width
            if self.chevron:
                glyph(painter, "chevronDown", QRectF(x + 5, (BUTTON - 9) / 2, 9, 9), ink.mark)
            if color_hex := self.property("inkSample"):
                painter.setPen(QPen(chrome(.18), .75))
                painter.setBrush(QColor(color_hex))
                painter.drawEllipse(area.center(), 7.125, 7.125)
            if self.isDown():
                draw_plate(painter, self, "toolbar", pressed=True, radius=7)


class FloatButton(_FloatSurface, QToolButton):
    pass


class FloatTextButton(_FloatSurface, QPushButton):
    pass


class _Separator(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(7, BUTTON)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(3, 5, 1, 18, tone("hairline"))


class _Shade(QGraphicsDropShadowEffect):
    def __init__(self, parent):
        super().__init__(parent)
        self.amount = 1.
        self.setBlurRadius(22)
        self.setOffset(0, 6)
        self.setColor(QColor.fromRgbF(0, 0, 0, .16))

    def opacity(self, value):
        self.amount = value
        self.update()

    def draw(self, painter):
        painter.save()
        painter.setOpacity(painter.opacity() * self.amount)
        super().draw(painter)
        painter.restore()


class FloatBar(QWidget):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.setFixedHeight(HEIGHT)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.shade = _Shade(self)
        self.setGraphicsEffect(self.shade)
        self.fade = Motion(self, "fade", self.shade.opacity, start=1.)
        self.fade.finished.connect(self._settled)
        self.content = row(self, (3, 3, 3, 3), 1)
        self.groove = None
        self.exiting = False

    def _settled(self):
        if self.exiting:
            self.hide()
            self.deleteLater()

    def present(self, animate):
        self.show()
        self.raise_()
        if animate:
            self.fade.play(start=0.)

    def retire(self, animate):
        self.exiting = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        if self.focusWidget():
            self.focusWidget().clearFocus()
        if animate and self.isVisible():
            self.fade.play(0.)
        else:
            self._settled()

    def place(self, bounds, frame):
        size = self.content.sizeHint()
        rect = placement(bounds, frame, self.parentWidget().rect(), size.width())
        self.setGeometry(round(rect.x()), round(rect.y()), round(rect.width()), HEIGHT)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect())
            shape = continuous(rect, 10)
            painter.fillPath(shape, QColor(ink.raised))
            shape.addPath(continuous(rect, 10, 1))
            painter.fillPath(shape, chrome(.075))
            if self.groove:
                painter.fillPath(continuous(QRectF(self.groove.geometry()), 7), QColor(ink.inset))


class _SliderLabel(QWidget):
    def __init__(self, title):
        super().__init__()
        self.title = tr(title)
        self.setFixedSize(ceil(_run(self.title, 12, 400)[-1]), BUTTON)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(QColor(ink.secondary))
            draw_line(painter, QRectF(self.rect()), self.title, 12)


def _entrance(item):
    style = item.get("animation", "pop")
    return "slide" if style.startswith("slide") else style

class _Actions(FloatBar):
    def __init__(self, canvas, item, kind):
        super().__init__(canvas)
        self.setObjectName("canvas.quick." + kind)
        self.canvas = canvas
        self.doc = canvas.doc
        self.identity = item["id"], kind
        self.buttons = {}
        self.slider = None
        self.mode = None
        self.values = None
        if kind == "mosaic":
            self.groove = QWidget(self)
            group = row(self.groove, 0, 0)
            for mode, name, symbol in (("blur", "柔化", "drop"), ("spotlight", "突出", "spotlight")):
                self.buttons[mode] = button = FloatButton(name, symbol, action=lambda k=mode: self.switch(k),
                                                         raised=True)
                group.addWidget(button)
            from .segmented import SelectionThumb
            self.selection_thumb = SelectionThumb(self.groove, self.buttons.values())
            self.content.addWidget(self.groove)
            self.content.addWidget(_Separator())
            self.slider_area = QWidget(self)
            self.slider_row = row(self.slider_area, (6, 0, 6, 0), 8)
            self.content.addWidget(self.slider_area)
            self.content.addWidget(_Separator())
            self._button("duplicate", "", "duplicate", "复制", self.duplicate)
        elif kind == "ink":
            from .ink_quick import InkActions
            self.ink_actions = InkActions(self, item, _Separator)
        elif kind == "sticker":
            self._button("entrance", "", "", "选择贴图动画", self.animation_menu, chevron=True)
            self.buttons["entrance"].setAccessibleName(tr("贴图动画"))
            self.content.addWidget(_Separator())
            self._button("backdrop", "仅背景", "", "隐藏录屏画面，仅保留画布背景与贴图", self.backdrop)
            self.content.addWidget(_Separator())
        else:
            from .tilt_inspector import POSES
            for name in POSES:
                self._button(name, name, "", name, lambda n=name: self.tilt(n))
            self.content.addWidget(_Separator())
        self._button("delete", "", "trash", "删除", self.delete)
        self.refresh(item, False)

    def _button(self, key, title, symbol, help_text, callback, **options):
        self.buttons[key] = button = FloatButton(title, symbol, help_text, callback, **options)
        self.content.addWidget(button)

    def _slider(self, mode):
        for w in (self.slider, getattr(self, "slider_label", None)):
            if w is not None:
                self.slider_row.removeWidget(w)
                w.hide()
                w.deleteLater()
        self.mode = mode
        blur = mode == "blur"
        self.field, self.factor, self.default = ("radius", 2.5, 22.) if blur else ("opacity", 100., .22)
        self.slider_label = _SliderLabel("强度" if blur else "暗度")
        self.slider_row.addWidget(self.slider_label)
        default = round(self.default * self.factor)
        self.slider = slider = ParameterSlider(0, 100 if blur else 75, default, default, 0)
        slider.setFixedSize(72, BUTTON)
        slider.setAccessibleName(tr("柔化强度" if blur else "突出暗度"))
        slider.bind(self.doc, "调整柔化强度" if blur else "调整突出暗度")
        slider.parameterChanged.connect(self.adjust)
        slider.sliderReleased.connect(self.refresh_inspector)
        self.slider_row.addWidget(slider)
        self.slider_area.adjustSize()
        self.content.invalidate()

    def refresh(self, item, animate=True):
        kind = self.identity[1]
        if kind == "mosaic":
            if self.mode != item["type"]:
                self._slider(item["type"])
            for mode in ("blur", "spotlight"):
                self.buttons[mode].select(mode == self.mode, animate=animate)
            if not self.slider.isSliderDown():
                raw = item.get(self.field, self.default) * self.factor
                raw = min(self.slider.maximum(), max(self.slider.minimum(), raw))
                if raw != self.slider._precise:
                    with QSignalBlocker(self.slider):
                        self.slider.setValue(raw)
        elif kind == "ink":
            self.ink_actions.refresh(item, animate)
        elif kind == "sticker":
            from .sticker_inspector import ENTRANCE
            choice = ENTRANCE.get(_entrance(item), "无")
            button = self.buttons["entrance"]
            if button.text() != tr(choice):
                button.label(choice)
                button.setAccessibleDescription(tr(choice))
            on = bool(item.get("hide_screen"))
            button = self.buttons["backdrop"]
            button.setToolTip(tr("恢复录屏画面" if on else "隐藏录屏画面，仅保留画布背景与贴图"))
            button.select(on, animate=animate)
        else:
            from .tilt_inspector import _pose, _preset, POSES
            angles = item.get("pitch", 0.), item.get("yaw", 0.)
            if self.values != angles:
                self.values = angles
                selected = _preset(_pose(item))
                for name in POSES:
                    self.buttons[name].select(selected == name, animate=animate)

    def target(self):
        if self.exiting or not editing(self.canvas) or self.doc.selection != [self.identity[0]]:
            return None
        item = self.doc.lookup(self.identity[0])
        if item is None or item.get("hidden") or self.doc.locked(item):
            return None
        if self.identity[1] != "screenMotion" and not item["start"] <= self.doc.position < finish(item):
            return None
        return item

    def refresh_inspector(self):
        panel = getattr(self.canvas.window(), "inspector", None)
        if panel and self.doc.selection == [self.identity[0]]:
            panel.refresh(True)

    def switch(self, mode):
        item = self.target()
        if item is None or mode == item["type"]:
            return
        # Keep both intensities, exactly as in the inspector and MosaicClip.
        with self.doc.edit("切换区域效果"):
            if item["type"] == "spotlight":
                item["dim"] = item.pop("opacity", .22)
            item.update(type=mode, mode="blur")
            if mode == "spotlight":
                item["opacity"] = item.get("dim", .22)
        self.refresh_inspector()

    def adjust(self, value):
        item = self.target()
        if item is None or item.get("type") != self.mode:
            return
        with self.doc.edit(self.slider.action):
            item[self.field] = value / self.factor
        if not self.slider.isSliderDown():
            self.refresh_inspector()

    def duplicate(self):
        item = self.target()
        if item is None:
            return
        copy = deepcopy(item)
        copy["id"] = uid()
        for center, size, default in (("x", "w", .30), ("y", "h", .22)):
            half = copy.get(size, default) / 2
            copy[center] = min(copy.get(center, .5) + .03, max(1 - half, half))
        with self.doc.edit("复制柔化区域"):
            self.doc.data["effects"].append(copy)
            self.doc.choose(copy)
        self.canvas.changed.emit()

    def animation_menu(self):
        from .sticker_inspector import ENTRANCE
        item = self.target()
        if item is None:
            return
        selected = _entrance(item)
        choices = [(title, lambda k=key: self.entrance(k), "", selected == key)
                   for key, title in ENTRANCE.items()]
        action_menu(self.buttons["entrance"], "贴图动画", choices)

    def entrance(self, key):
        item = self.target()
        if item is None or key == _entrance(item):
            return
        with self.doc.edit("选择贴图动画"):
            item["animation"] = "slideLeft" if key == "slide" else key
        self.refresh_inspector()

    def backdrop(self):
        item = self.target()
        if item is None:
            return
        hide = not item.get("hide_screen", False)
        with self.doc.edit("开启贴图仅背景" if hide else "关闭贴图仅背景"):
            item["hide_screen"] = hide
        self.refresh_inspector()

    def tilt(self, name):
        from .movement_edits import update
        from .tilt_inspector import POSES, _pose
        item = self.target()
        if item is None:
            return
        offset = 6 + 2 * POSES.index(name)
        pitch, yaw = _pose(item)[offset:offset + 2]
        with self.doc.edit("套用 3D 姿态"):
            update(self.doc, item, "tilt_angles", pitch, yaw)
        self.refresh_inspector()

    def delete(self):
        if self.target() is not None:
            self.doc.delete()
            if self.identity[1] == "screenMotion":
                self.canvas.select_screen()
            else:
                self.canvas.changed.emit()


class CanvasQuick(QObject):
    """The overlay lives on the workspace, outside the image clipping path."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.bar = None
        self.previous = None
        self.resizing = False
        canvas.installEventFilter(self)
        QApplication.instance().applicationStateChanged.connect(self._activity)

    def _activity(self, _):
        if self.canvas.isVisible():
            self.canvas.update()

    def eventFilter(self, obj, event):
        # A splitter can remain grabbed for many frames at its end stop, so
        # relying on changes of canvas size would strand the bar after release.
        kind = event.type()
        if obj is self.canvas and kind == QEvent.Type.Show:
            parent = obj.parentWidget()
            while parent is not None:
                if isinstance(parent, QSplitter):
                    for i in range(1, parent.count()):
                        parent.handle(i).installEventFilter(self)
                parent = parent.parentWidget()
        elif isinstance(obj, QSplitterHandle):
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.resizing = True
                self.canvas.update()
            elif self.resizing and kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse,
                                             QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
                self.resizing = False
                self.canvas.update()
        return False

    def sync(self, frame):
        canvas = self.canvas
        selected = canvas.doc.selection
        key = selected[0] if len(selected) == 1 else None
        changed = self.previous != key
        self.previous = key
        current = canvas.doc.lookup(key) if key and editing(canvas) else None
        target = self._target(current, frame) if current else None
        if self.bar is not None and (not target or self.bar.identity != (key, target[0])):
            old, self.bar = self.bar, None
            old.retire(changed and editing(canvas))
        if not target:
            return
        kind, bounds = target
        if self.bar is None:
            self.bar = _Actions(canvas, current, kind)
            self.bar.place(bounds, frame)
            self.bar.present(changed)
        else:
            self.bar.refresh(current)
            self.bar.place(bounds, frame)

    def _target(self, item, frame):
        c = self.canvas
        if item.get("hidden") or c.doc.locked(item):
            return None
        kind = item.get("type")
        if kind == "tilt":
            # A selected screen movement stays editable outside its time range.
            rect = c.geometry_for_time().get("screen")
            if rect:
                return "screenMotion", QRectF(*rect).translated(frame.topLeft()).adjusted(0, -38, 0, 0)
            return None
        if kind not in ("blur", "spotlight") and not is_sticker(item):
            return None
        if not item["start"] <= c.doc.position < finish(item):
            return None
        rect = c.geometry_for_time().get("overlays", {}).get(item["id"])
        if rect is None:
            return None
        bounds = QRectF(*rect).translated(frame.topLeft())
        if kind in ("blur", "spotlight"):
            return "mosaic", bounds
        handle = getattr(c, "sticker_handle", None)
        point = handle(item) if handle else None
        if point is not None:
            bounds = bounds.united(QRectF(point.x() - 9, point.y() - 9, 18, 18))
        from engine.ink import is_ink
        return ("ink" if is_ink(item) else "sticker"), bounds

