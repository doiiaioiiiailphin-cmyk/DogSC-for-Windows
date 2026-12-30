"""LibraryScopeButton, MediaFilterRows and the original inline search field."""

from __future__ import annotations

from math import ceil

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QGraphicsOpacityEffect,
    QLineEdit,
    QLabel,
    QPushButton,
    QWidget,
    QSizePolicy,
)
from ui_motion import Motion, continuous, reduced
from ui_segment import thumb, track

from .asset_chrome import between, tone
from .button_surfaces import install
from .measured_text import draw_line, _run
from .parameters import ParameterSlider
from .theme import glyph, icon, ink, row, tool, tr


def inline_name_style():
    return (
        "QLineEdit,QLineEdit:focus{font-size:12px;font-weight:500;padding:0 5px;min-height:0;"
        f"selection-background-color:{'#3F638B' if ink.dark else '#B3D7FF'};"
        f"selection-color:{'#FFFFFF' if ink.dark else '#000000'};"
        f"background:{ink.raised};border:1.5px solid {ink.action};border-radius:5px;}}"
    )


class FolderHeader(QWidget):
    """MediaFolderBackIndicator and inline title for the active folder."""

    def __init__(self, shelf):
        super().__init__()
        self.shelf = shelf
        self.setAcceptDrops(True)
        self.setFixedHeight(34)
        layout = row(self, (12, 0, 12, 10), 6)
        self.back = tool("chevronLeft", "返回上一级", lambda: shelf.folder(None), 24, 14)
        layout.addWidget(self.back)
        glyph = QLabel()
        glyph.setPixmap(icon("folder", 16, ink.action).pixmap(16, 16))
        layout.addWidget(glyph)
        self.name = QLabel()
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setStyleSheet("font-size:13px;font-weight:600;")
        layout.addWidget(self.name, 1)
        self.edit = QLineEdit()
        self.edit.setFixedHeight(24)
        self.edit.setMinimumWidth(0)
        self.edit.setAccessibleName(tr("文件夹名称"))
        self.edit.setStyleSheet(inline_name_style())
        self.edit.installEventFilter(self)
        self.edit.editingFinished.connect(self.finish)
        self.edit.hide()
        layout.addWidget(self.edit, 1)
        self.more = tool("ellipsis", "文件夹选项", self.menu, 24, 16)
        layout.addWidget(self.more)
        self.folder = None

    def menu(self):
        if self.folder:
            from .theme import menu

            folder = self.folder
            menu(
                self.more,
                [
                    ("重命名文件夹", self.rename),
                    None,
                    ("解散文件夹并保留素材", lambda: self.shelf.manage_folder(folder, True)),
                ],
                self.more.mapToGlobal(self.more.rect().bottomLeft()),
            )

    def sync(self, folder):
        self.folder = folder
        self.setVisible(folder is not None)
        if self.edit.isHidden() and folder:
            self.name.setToolTip(folder["name"])
            self._size_name()

    def _size_name(self):
        if self.folder:
            self.name.setText(
                self.name.fontMetrics().elidedText(
                    self.folder["name"], Qt.TextElideMode.ElideMiddle, max(12, self.name.width())
                )
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_name()

    def rename(self):
        if not self.folder:
            return
        self.name.hide()
        self.edit.setText(self.folder["name"])
        self.edit.setProperty("key", self.folder["id"])
        self.edit.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def finish(self, discard=False):
        if self.edit.isHidden():
            return
        value = self.edit.text().strip()
        self.edit.hide()
        self.name.show()
        if value and not discard and self.folder and self.edit.property("key") == self.folder["id"]:
            self.shelf.rename(self.folder["id"], value)
        self._size_name()

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if event.key() == Qt.Key.Key_Escape:
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    self.finish(discard=True)
                return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event):
        if event.source() is self.shelf.view and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.source() is self.shelf.view:
            files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if files:
                self.shelf.organize(self.shelf.view.folder_targets(files[0]))
                event.acceptProposedAction()


def toolbar(name, tip, callback, size, glyph_size, *, radius=9, color=None):
    control = tool(name, tip, callback, size, glyph_size, color or ink.secondary)
    control.setStyleSheet("QToolButton,QToolButton:hover,QToolButton:pressed{background:transparent;}")
    return install(control, "toolbar", radius=radius)


class _SearchSurface(QWidget):
    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(QRectF(self.rect()), 9), tone("controlWell"))


class _Count(QLabel):
    def set_count(self, n):
        self.setText(str(n))
        self.setFixedSize(ceil(_run(self.text(), 11, 400, True)[-1]), 15)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setPen(tone("secondary"))
            draw_line(painter, QRectF(self.rect()), self.text(), 11, mono=True)


class MediaSearch(QWidget):
    """EditorSwap(.top) arrives over 6pt. The vacated space closes on wash."""

    dismissed = Signal()

    def __init__(self, open_library):
        super().__init__()
        self.opened = False
        self.surface = surface = _SearchSurface(self)
        self.fade = None
        self.reflow = Motion(self, "wash", self._height)
        self.enter = Motion(self, "standard", self._arrival)
        self.reflow.finished.connect(self._finish_height)
        self.enter.finished.connect(self._finish_arrival)
        self.setFixedHeight(0)
        self.setMinimumWidth(0)
        surface.setObjectName("mediaSearch")
        contents = row(surface, (8, 0, 8, 0), 6)
        search = QLabel()
        search.setFixedWidth(12)
        search.setPixmap(icon("search", 12, ink.mark).pixmap(12, 12))
        contents.addWidget(search)
        self.field = QLineEdit()
        self.field.setPlaceholderText(tr("搜索素材"))
        self.field.setAccessibleName(tr("搜索素材"))
        self.field.setStyleSheet(
            "QLineEdit,QLineEdit:focus{background:transparent;padding:0;border:0;font-size:13px;min-height:0;}"
        )
        if ink.dark:
            palette = self.field.palette()
            palette.setColor(QPalette.ColorRole.PlaceholderText, tone("mark"))
            self.field.setPalette(palette)
        self.field.setFixedHeight(18)
        self.field.setMinimumWidth(0)
        self.field.installEventFilter(self)
        contents.addWidget(self.field, 1)
        self.count = _Count()
        self.folder = toolbar("folder", "在资源管理器中打开素材库文件夹", open_library, 24, 13)
        self.clear = tool("clear", "清除", self.field.clear, 10, 10, ink.secondary)
        self.clear.setStyleSheet("QToolButton,QToolButton:hover,QToolButton:pressed{background:transparent;}")
        for widget in (self.count, self.folder, self.clear):
            contents.addWidget(widget)
            widget.hide()

    def _arrival(self, value):
        self.surface.setGeometry(12, round(-6 * (1 - value)), max(0, self.width() - 24), 28)
        if self.fade is not None:
            self.fade.setOpacity(max(0.0, min(1.0, value)))

    def _height(self, value):
        self.setFixedHeight(max(0, round(37 * value)))

    def _finish_height(self):
        if not self.opened:
            self.hide()

    def _finish_arrival(self):
        self.surface.setGraphicsEffect(None)
        self.fade = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrival(self.enter.current)

    def set_open(self, opened, *, animate=True):
        if opened == self.opened:
            return
        self.opened = opened
        animate = animate and not reduced() and self.parentWidget().isVisible()
        if opened:
            self.show()
            self.surface.show()
            if animate:
                self.fade = QGraphicsOpacityEffect(self.surface)
                self.surface.setGraphicsEffect(self.fade)
            self.enter.play(1.0, start=0.0 if animate else 1.0)
        else:
            # The removal is instantaneous. Do not leave an invisible editable
            # field holding keyboard focus during the container's wash.
            self.field.clearFocus()
            self.surface.hide()
            self.enter.stop()
            self._finish_arrival()
        self.reflow.play(float(opened), start=None if animate else float(opened))

    def eventFilter(self, obj, event):
        if obj is self.field and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if event.key() == Qt.Key.Key_Escape:
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    if self.field.text():
                        self.field.clear()
                    else:
                        self.dismissed.emit()
                return True
        return super().eventFilter(obj, event)

    def sync(self, shared, filtered, count):
        self.count.set_count(count)
        self.count.setVisible(bool(filtered))
        self.folder.setVisible(shared)
        self.clear.setVisible(bool(self.field.text()))


def _medium():
    # The 12.5/13 pt Chinese medium faces resolve to the next local weight.
    # Checked on the two EditorLibraryPanel scope and filter crops.
    return 600 if ink.language == "zh" else 500


class _Choice(QPushButton):
    """LibraryScopeButton and LibraryFilterChip share the same hover wash."""

    def __init__(self, parent, title, *, scope=False):
        self.title = tr(title)
        super().__init__(self.title, parent)
        self.setCheckable(True)
        self.setAccessibleName(self.title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(24 if scope else 26)
        self.scope = scope
        self.count = ""
        self.visibility = 1.0
        self.hover = Motion(self, "micro", lambda _: self.update())

    def set_count(self, count):
        self.count = str(count) if count > 0 else ""
        self.setText(self.title + ("  " + self.count if self.count else ""))
        self.setAccessibleName(self.text())
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.hover.play(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.hover.play(0.0)

    def hideEvent(self, event):
        self.hover.play(0.0, start=0.0)
        super().hideEvent(event)

    def paintEvent(self, event):
        selected = self.isChecked()
        hover = max(0.0, min(1.0, self.hover.current))
        bounds = QRectF(self.rect())
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setOpacity(self.visibility)
            if hover and not selected:
                wash = tone("title")
                wash.setAlphaF(0.07 * hover)
                painter.fillPath(continuous(bounds, 9 if self.scope else 7), wash)
            secondary = tone("secondary")
            primary = tone("title")
            foreground = between(secondary, primary, hover)
            if not self.scope:
                painter.setPen(tone("focus") if selected else foreground)
                draw_line(
                    painter,
                    bounds.adjusted(4, 0, -4, 0),
                    self.title,
                    12.5,
                    _medium(),
                    Qt.AlignmentFlag.AlignHCenter,
                    minimum_scale=0.85,
                )
                return
            painter.setPen(primary if selected else foreground)
            count_width = _run(self.count, 11, 400, True)[-1] if self.count else 0.0
            gap = 4 if self.count else 0
            width = max(0.0, min(_run(self.title, 13, _medium())[-1], bounds.width() - count_width - gap))
            x = (bounds.width() - width - count_width - gap) / 2
            draw_line(painter, QRectF(x, 0, width, bounds.height()), self.title, 13, _medium())
            if self.count:
                primary.setAlphaF(0.72)
                painter.setPen(primary if selected else between(secondary, primary, hover))
                draw_line(
                    painter,
                    QRectF(x + width + gap, 0, count_width, bounds.height()),
                    self.count,
                    11,
                    400,
                    mono=True,
                )


def _interpolate(start, end, phase):
    return QRectF(*(a + (b - a) * phase for a, b in zip(start.getRect(), end.getRect())))


class _Indicator(QWidget):
    """AppSelectionIndicator follows the live bounds and reverses in place."""

    def __init__(self, selected):
        super().__init__()
        self.selected = selected
        self.buttons = {}
        self.group = QButtonGroup(self)
        self.slide = Motion(self, "panel", lambda _: self.update(), start=1.0)
        self.origin = QRectF()

    def select(self, key):
        if key != self.selected:
            self.origin = self.presented()
            self.selected = key
            self.buttons[key].setChecked(True)
            self.slide.play(1.0, start=0.0 if self.isVisible() else 1.0)

    def presented(self):
        return _interpolate(self.origin, QRectF(self.buttons[self.selected].geometry()), self.slide.current)


class MediaScope(_Indicator):
    def __init__(self, selected, changed):
        super().__init__(selected)
        self.setFixedHeight(28)
        layout = row(self, 2, 2)
        for key, title in ((False, "本项目"), (True, "素材库")):
            b = self.buttons[key] = _Choice(self, title, scope=True)
            b.setChecked(selected == key)
            b.clicked.connect(lambda checked=False, value=key: changed(value) if value != self.selected else None)
            self.group.addButton(b)
            layout.addWidget(b, 1)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            track(painter, self.rect(), ink.dark)
            thumb(painter, self.presented(), ink.dark)


class _LayoutButton(_Choice):
    def __init__(self, parent, title, mark):
        super().__init__(parent, title)
        self.setFixedSize(24, 24)
        self.setProperty("glyph", mark)
        self.setToolTip(self.title)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setText("")

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = ink.title if self.isChecked() else ink.secondary
            glyph(painter, self.property("glyph"), QRectF(5.5, 5.5, 13, 13), color)
            hot = 0.0 if self.isChecked() else self.hover.current
            if self.isDown() or hot:
                wash = tone("title")
                wash.setAlphaF(0.12 if self.isDown() else min(1.0, max(0.0, hot)) * 0.07)
                painter.fillPath(continuous(QRectF(self.rect()), 9), wash)


class MediaLayout(_Indicator):
    def __init__(self, grid, changed):
        super().__init__(grid)
        self.setFixedSize(50, 24)
        for key, mark, title in ((True, "grid", "网格"), (False, "list", "列表")):
            b = self.buttons[key] = _LayoutButton(self, title, mark)
            b.move(0 if key else 26, 0)
            b.setChecked(key == grid)
            b.clicked.connect(lambda checked=False, value=key: changed(value))
            self.group.addButton(b)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(self.presented(), 9), tone("selection"))


class ThumbnailSize(ParameterSlider):
    """EditorSlider with MediaThumbnailSizeControl's explicit 2pt keyboardStep."""

    def __init__(self):
        super().__init__(64, 480, 102, 102, None)
        self.continuous = True
        self.setSingleStep(2)
        self.setFixedHeight(28)
        self.setMinimumWidth(25)
        self.setAccessibleName(tr("缩略图大小"))

    def increment(self, delta):
        self.setValue(self._precise + delta)

    def keyPressEvent(self, event):
        keys = Qt.Key
        mods = Qt.KeyboardModifier
        if event.key() not in (keys.Key_Left, keys.Key_Right, keys.Key_Up, keys.Key_Down):
            return super().keyPressEvent(event)
        if event.modifiers() & (mods.ControlModifier | mods.AltModifier | mods.MetaModifier):
            event.ignore()
            return
        self.previous = None
        self.increment(self.singleStep() * (1 if event.key() in (keys.Key_Right, keys.Key_Up) else -1))
        event.accept()


class MediaFilters(QWidget):
    """Balance the native 26pt rows and animate category and scope independently."""

    def __init__(self, options, selected, changed):
        super().__init__()
        self.group = QButtonGroup(self)
        self.buttons = {}
        self.selected = selected
        self._visible = list(options)
        self._from = {}
        self._to = {}
        self._start = QRectF()
        self.scope = Motion(self, "page", self.arrange_at, start=1.0)
        self.scope.finished.connect(self._settle)
        self.motion = Motion(self, "wash", lambda _: self.update(), start=1.0)
        for key, title in options.items():
            b = self.buttons[key] = _Choice(self, title)
            b.setChecked(key == selected)
            b.clicked.connect(lambda checked=False, value=key: changed(value) if value != self.selected else None)
            self.group.addButton(b)
        self.ideal = {key: _run(b.text(), 12.5, _medium())[-1] + 8 for key, b in self.buttons.items()}
        self.setFixedHeight(26)

    def presented(self):
        return _interpolate(self._start, QRectF(self.buttons[self.selected].geometry()), self.motion.current)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(continuous(self.presented(), 7), tone("selection"))

    def sync(self, shared, selected):
        keys = [k for k in self.buttons if not (shared and k == "recording")]
        animate = self.isVisible() and not reduced()
        previous = self.presented()
        if keys != self._visible:
            self._visible = keys
            self.arrange(animate=animate)
        self.buttons[selected].setChecked(True)
        if self.selected != selected:
            self._start = previous
            self.selected = selected
            self.motion.play(1.0, start=0.0 if animate else 1.0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self, *, animate=False):
        keys = self._visible
        width = max(1, self.width())
        required = sum(self.ideal[k] + 2 for k in keys) - 2
        split = (len(keys) + 1) // 2
        rows = (keys[:split], keys[split:]) if required > width else (keys,)
        self.setFixedHeight(28 * len(rows) - 2)
        self._from = {k: QRectF(b.geometry()) for k, b in self.buttons.items()}
        self._to = {}
        for i, entries in enumerate(rows):
            extra = (width + 2 - sum(self.ideal[k] + 2 for k in entries)) / len(entries)
            x = 0.0
            for k in entries:
                w = max(0.0, self.ideal[k] + extra)
                self._to[k] = QRectF(x, i * 28, w, 26)
                x += w + 2
        b = self.buttons["recording"]
        self._recording = 0.0 if b.isHidden() else b.visibility
        if "recording" in keys:
            if b.isHidden():
                self._from["recording"] = self._to["recording"]
            b.show()
        b.setEnabled("recording" in keys)
        self.scope.play(1.0, start=0.0 if animate else 1.0)

    def arrange_at(self, phase):
        for k, box in self._to.items():
            self.buttons[k].setGeometry(_interpolate(self._from[k], box, phase).toRect())
        b = self.buttons["recording"]
        b.visibility = self._recording + (float("recording" in self._visible) - self._recording) * phase
        b.update()
        self.update()

    def _settle(self):
        self.buttons["recording"].setVisible("recording" in self._visible)
