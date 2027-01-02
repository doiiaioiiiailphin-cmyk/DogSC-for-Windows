"""The left rail, project library, titles, timed captions and assistant."""

from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import (
    QWidget,
    QAbstractButton,
)
from ui_motion import Motion, continuous
from .button_surfaces import install
from .library_header import HeaderActions, Heading, RecorderButton
from .library_notice import Removals
from .library_pages import KEY, PAGES, TITLES, LibraryPages
from .measured_text import draw_line
from .measurements import data, identify
from .theme import col, row, tool, line, scroll, panel, ink, tr
from .timeline import pill

SECTIONS = {
    "media": ("素材", "film"),
    "titles": ("标题", "text"),
    "captions": ("字幕", "subtitle"),
    "stickers": ("贴图", "stickers"),
    "music": ("配乐", "waveform"),
    "assistant": ("助手", "sparkle"),
}


class RailButton(QAbstractButton):
    def __init__(self, text, page):
        super().__init__()
        self.setText(tr(text))
        self.page = page
        self.amount = 0.0
        self.compact = False
        self.setAccessibleName(tr("配乐与音效" if page == "music" else text))
        self.setToolTip(self.accessibleName())
        identify(self, "editor.library." + TITLES[page])
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCheckable(True)
        self.setFixedSize(60, 55)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.anim = Motion(self, "snappy", self.phase)
        self.fade = Motion(self, "fade", lambda _: self.update())
        self.contact = Motion(self, "contact", lambda _: self.update())
        self.toggled.connect(self.set_active)

    def phase(self, value):
        self.amount = float(value)
        self.update()

    def set_active(self, active):
        self.setToolTip(tr("收起") if active else self.accessibleName())
        for motion in (self.anim, self.fade):
            motion.play(float(active), start=None if self.isVisible() else float(active))
        self.contact.play(float(self.underMouse() and not active))

    def enterEvent(self, event):
        self.contact.play(float(not self.isChecked()))
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.contact.play(0.0)
        super().leaveEvent(event)

    def paintEvent(self, ev):
        from .drawing import shelf_symbol

        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            base, focus = QColor(ink.body), QColor(ink.focus)
            amount = max(0.0, min(1.0, self.fade.current))
            color = QColor.fromRgbF(*(a + (b - a) * amount for a, b in zip(base.getRgbF(), focus.getRgbF())))
            show = self.height() >= (35 if self.compact else 39)
            size = 18 if self.compact else 21
            bottom = (2 if self.compact else 4) + 13 if show else 0
            y = (self.height() - size - bottom + 1) // 2
            if self.contact.current > 0:
                wash = QColor.fromRgbF(*data()["colors"]["dark" if ink.dark else "light"]["controlWell"])
                wash.setAlphaF(wash.alphaF() * min(1.0, self.contact.current))
                p.fillPath(continuous(QRectF(7, 0, 46, self.height()), 12), wash)
            shelf_symbol(p, self.page, QRectF((self.width() - size) / 2, y, size, size), self.amount, color)
            if show:
                p.setPen(QColor(color))
                # LibraryViews reports a 13-pt typographic box. SwiftUI
                # retains its half-point origin even when snapping the icon.
                top = (self.height() + size + (2 if self.compact else 4) - 13) / 2
                draw_line(
                    p,
                    QRectF(7, top, 46, 13),
                    self.text(),
                    10.5,
                    600 if self.isChecked() else 500,
                    Qt.AlignmentFlag.AlignHCenter,
                    minimum_scale=0.78,
                )


class Rail(QWidget):
    switch = Signal(str)
    record = Signal()
    projects = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("tools")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(60)
        self.setMinimumHeight(249)
        self.buttons = {}
        self.strip = QWidget(self)
        self.scroll_offset = 0
        self.overflow = 0
        self.indicator = None
        self.position = None
        self.move_tick = Motion(self, "panel", self.tick)
        for key, (title, name) in SECTIONS.items():
            b = RailButton(title, key)
            b.setParent(self.strip)
            b.clicked.connect(lambda checked=False, k=key: self.switch.emit(k))
            self.buttons[key] = b
        self.record_btn = RecorderButton(self)
        self.project_btn = tool("projects", "最近项目", self.projects.emit, 34, 16)
        self.project_btn.setParent(self)
        self.project_btn.setStyleSheet("QToolButton{border:0;background:transparent;padding:0;}")
        install(self.project_btn, "toolbar")
        self.update_btn = None

    def attach_updates(self, manager):
        from .update_card import UpdateButton
        self.update_btn = UpdateButton(self, manager)
        self.layout_buttons()

    def tick(self, pos):
        self.position = pos
        self.update()

    def resizeEvent(self, ev):
        self.layout_buttons()

    def layout_buttons(self):
        height = self.height() - 80
        if self.update_btn:
            self.update_btn.move(12, height - 40)
            if self.update_btn.active:
                height -= 40
        self.strip.setGeometry(0, 0, self.width(), height)
        compact = height < 380
        gap = 4 if compact else 8
        count = len(self.buttons)
        cell = min(55, max(30, (height - 18 - (count-1)*gap) // count))
        self.overflow = max(0, 18 + count*cell + (count-1)*gap - height)
        self.scroll_offset = min(self.overflow, self.scroll_offset)
        for i, b in enumerate(self.buttons.values()):
            b.compact = compact
            b.setFixedHeight(cell)
            b.move(0, 9 + i * (cell + gap) - self.scroll_offset)
        self.record_btn.move(13, self.height() - 80)
        self.project_btn.move(13, self.height() - 42)
        self.move_tick.stop()
        if self.indicator:
            self.position = self.indicator.y()
        self.update()

    def wheelEvent(self, event):
        if not self.overflow or event.position().y() >= self.strip.height():
            return super().wheelEvent(event)
        dy = event.pixelDelta().y() or event.angleDelta().y()
        target = max(0, min(self.overflow, self.scroll_offset - dy))
        if target != self.scroll_offset:
            self.move_tick.stop()
            for b in self.buttons.values():
                b.move(0, b.y() + self.scroll_offset - target)
            self.scroll_offset = target
            self.tick(self.indicator.y() if self.indicator else None)
        event.accept()

    def paintEvent(self, ev):
        if self.indicator and self.position is not None:
            with QPainter(self) as p:
                p.setClipRect(self.strip.geometry())
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                tint = QColor(ink.focus)
                tint.setAlphaF(0.123 if ink.dark else 0.081)
                h = self.indicator.height()
                p.fillPath(continuous(QRectF(7, self.position, 46, h), 12), tint)
                pill(p, QRectF(3, self.position + (h - 17) / 2, 2.5, 17), ink.focus, 1.25)

    def choose(self, section):
        for k, w in self.buttons.items():
            w.setChecked(k == section)
        target = self.buttons.get(section)
        if target is self.indicator:
            return
        self.move_tick.stop()
        previous = self.indicator
        self.indicator = target
        if not previous or not target or not self.isVisible() or self.position is None:
            self.tick(float(target.y()) if target else None)
        else:
            self.move_tick.play(float(target.y()), start=float(self.position))


class Library(QWidget):
    action = Signal(str)
    collapse = Signal()
    selected = Signal(object)
    addAsset = Signal(str, str, object)
    playAsset = Signal()
    filesAdded = Signal(list)
    createTitle = Signal(object)
    command = Signal(str)

    def __init__(self, doc, samples, host):
        super().__init__()
        self.doc = doc
        self.host = host
        self.shelf = None
        self.sounds = None
        self.spans = {}
        self.samples = samples
        self.setObjectName("sheet")
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMinimumWidth(182)
        self.setMaximumWidth(450)
        self.section = "media"
        self.clips = None
        self.cues = None
        self.media = None
        self.history = []
        self.query = ""
        self.busy = False
        self.chat = self.assistant_page = None
        layout = col(self)
        header = panel()
        header.setFixedHeight(48)
        top = row(header, (14, 0, 10, 0), 5)
        self.title = Heading()
        top.addWidget(self.title, 1)
        self.header_actions = HeaderActions(self)
        top.addWidget(self.header_actions)
        collapse = tool("sidebar", "收起素材面板", self.collapse.emit, 30, 16)
        self.collapse_button = collapse
        collapse.setToolTip(tr("收起（Ctrl+Alt+L）"))
        collapse.setStyleSheet("QToolButton{background:transparent;padding:0;}")
        top.addWidget(install(collapse, "toolbar"))
        layout.addWidget(header)
        layout.addWidget(line())
        self.pages = LibraryPages(self)
        self.removals = Removals(self)
        layout.addWidget(self.pages, 1)

    def dragEnterEvent(self, event):
        if (self.section != "assistant" and event.source() is None and
                any(url.isLocalFile() for url in event.mimeData().urls())):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.section != "assistant" and event.source() is None:
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if paths:
                event.acceptProposedAction()
                self.filesAdded.emit(paths)

    def restore_page(self):
        saved = self.host.settings.value(KEY, "")
        self.pages.activate(PAGES.get(saved, "media") if isinstance(saved, str) else "media", restoring=True)

    def switch(self, section):
        self.pages.activate(section)

    def refresh(self):
        self.pages.activate(self.section, force=True)

    def _heading(self, section, animate):
        self.header_actions.change(self.section == "media", animate)
        self.title.change(tr("配乐与音效" if section == "music" else SECTIONS[section][0]), animate)

    def _build_page(self, *, restoring=False):
        if self.section == "media":
            self._media()
        elif self.section == "music":
            from .sound_library import SoundShelf

            self.sounds = self.media = SoundShelf(self)
            view = scroll(self.sounds)
            view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.body.addWidget(view, 1)
        elif self.section == "captions":
            self._captions()
        elif self.section == "titles":
            self._titles()
        elif self.section == "stickers":
            from .ink_library import build_stickers
            build_stickers(self)
        elif self.section == "assistant":
            self._assistant(check_local=not restoring)

    def _media(self):
        from .shelf import Shelf

        self.find_button.setChecked(False)
        self.shelf = Shelf(self)
        self.shelf.insert.connect(self.addAsset.emit)
        self.shelf.play.connect(self.playAsset.emit)
        self.shelf.dropped.connect(self.filesAdded.emit)
        self.shelf.request.connect(self.action.emit)
        self.media = self.shelf.view
        self.body.addWidget(self.shelf, 1)
        self.removals.attach(self.shelf)

    def _populate(self):
        if self.shelf:
            self.shelf.populate()

    def reveal_recording(self, path):
        self.window().switch("media")
        if path:
            self.shelf.reveal(path, kind="recording")
        else:
            self._populate()

    def reveal(self, path):
        if self.sounds is not None:
            item = self.sounds.tiles.get(path)
            if item is not None:
                self.body.itemAt(0).widget().ensureWidgetVisible(item)
                return
            self.window().switch("media")
            self.shelf.reveal(path)
            self.shelf.choose_type("audio")
            return
        if self.shelf:
            self.shelf.reveal(path)

    def stop(self):
        self.removals.forget()
        self.pages.shutdown()
        self.assistant_page = self.sounds = self.shelf = self.cues = self.clips = self.media = None
        if self.chat is not None and self.chat.editor.is_closed:
            self.chat.shutdown()

    def toggle_search(self):
        if self.shelf:
            self.shelf.toggle_search()

    def _captions(self):
        from .captions import build_captions

        build_captions(self)

    def sync_cues(self):
        if self.clips is not None:
            self.clips.sync()
        if self.cues is not None:
            entries = [e for e in self.doc.data["effects"] if e["type"] == "subtitle"]
            self.empty.setVisible(not entries)
            self.cues.sync(entries)

    def _titles(self):
        from .title_library import build_titles

        build_titles(self)

    def _assistant(self, *, check_local=True):
        from .assistant_chat import Chat
        from .assistant_panel import AssistantPanel

        if self.chat is None:
            self.chat = Chat(self)
            toolbar = getattr(self.window(), "assistant_toolbar", None)
            if toolbar:
                toolbar.attach(self.chat)
        self.assistant_page = AssistantPanel(self.chat, check_local=check_local)
        self.ask = self.assistant_page.composer.ask
        self.body.addWidget(self.assistant_page, 1)

    def _bottom(self):
        if self.assistant_page is not None:
            self.assistant_page.bottom()

    def _send(self):
        if self.chat is None:
            return
        prompt = self.ask.toPlainText().strip()
        if self.chat.running and not prompt and not self.chat.pending:
            self.chat.stop()
        else:
            self.chat.submit(prompt)

    def reply(self, text):
        if self.chat is not None:
            self.chat.reply(text)
        else:
            self.busy = False
            self.history.append(("DogSC", text))
