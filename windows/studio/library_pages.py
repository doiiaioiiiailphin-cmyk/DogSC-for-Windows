"""Lazy, stateful EditorLibraryPanel pages and measured LibraryPageReveal motion."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget
from shiboken6 import isValid

from ui_motion import Motion, reduced
from .theme import col

KEY = "editor.libraryPanel.page"
TITLES = {"media": "素材", "titles": "标题", "captions": "字幕", "stickers": "贴图", "music": "声音", "assistant": "AI"}
PAGES = {name: key for key, name in TITLES.items()} | {"图层": "titles", "文本": "captions"}
REFERENCES = ("shelf", "media", "clips", "sounds", "cues", "assistant_page", "ink_shelf")
TRANSPARENT = Qt.WidgetAttribute.WA_TransparentForMouseEvents


def _catalog(library):
    root = library.host.settings.value("library/folder", str(library.host.data / "Library"))
    file = Path(root) / "dogsc-library.json"
    try:
        stat = file.stat()
        return file, stat.st_mtime_ns, stat.st_size
    except OSError:
        return file, None, None


class Page(QWidget):
    """A page owns its actual controls for the lifetime of the editor."""

    def __init__(self, viewport, key):
        super().__init__(viewport)
        self.library = viewport.library
        self.key = key
        self.column = col(self)
        self.enter = Motion(self, "libraryEnter", self.progress)
        self.leave = Motion(self, "monoOut", self.progress)
        for motion in (self.enter, self.leave):
            motion.finished.connect(self.settle)
        self.opacity = 0.0
        self.offset = 4.0
        self.active = False
        self.effect = None
        self.policies = []
        self.refs = {}
        self.catalog = None
        self.revision = None
        self.scroll = 0
        self.hide()

    def save(self):
        self.refs = {key: getattr(self.library, key, None) for key in REFERENCES}

    def suspend(self):
        """A page leaving the viewport can finish fading but cannot keep focus."""
        self.save()
        ui = self.library
        if popup := QApplication.activePopupWidget():
            if self.isAncestorOf(popup):
                popup.close()
        if focus := QApplication.focusWidget():
            if self.isAncestorOf(focus):
                focus.clearFocus()
        if self.key == "media":
            ui.shelf.preview_pending = None
            ui.shelf.view.stop()
            self.scroll = ui.shelf.view.verticalScrollBar().value()
            self.catalog = _catalog(ui)
            self.revision = ui.doc.revision
        elif self.key == "music":
            ui.sounds.stop()
            self.scroll = self.column.itemAt(0).widget().verticalScrollBar().value()
        elif self.key == "captions":
            ui.cues.finish()
            ui.cues.deferred.stop()
        elif self.key == "assistant":
            panel = ui.assistant_page
            panel.scroll_motion.stop()
            if panel.history:
                panel.history.dismiss()
            if panel.composer.popup:
                panel.composer.popup.close()
        self.setAttribute(TRANSPARENT, True)
        self.policies = []
        for child in self.findChildren(QWidget):
            policy = child.focusPolicy()
            if policy != Qt.FocusPolicy.NoFocus:
                self.policies.append((child, policy))
                child.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def restore(self):
        for child, policy in self.policies:
            if isValid(child):
                child.setFocusPolicy(policy)
        self.policies.clear()
        self.setAttribute(TRANSPARENT, False)
        for key, value in self.refs.items():
            setattr(self.library, key, value)

    def sync(self, *, restoring):
        ui = self.library
        if self.key == "media":
            ui.find_button.setChecked(ui.shelf.search_bar.opened)
            if self.revision != ui.doc.revision or self.catalog != _catalog(ui):
                ui.shelf.populate()
                ui.shelf.view.verticalScrollBar().setValue(self.scroll)
        elif self.key == "assistant" and not restoring:
            # Only an explicit visit (never startup restoration) can ask
            # the local CLI integrations for status.
            ui.chat.providers.scan()
        elif self.key == "captions":
            visible = ui.host.settings.value("editor.subtitles.styleExpanded", False, type=bool)
            if ui.style_disclosure.expanded != visible:
                ui.style_disclosure.toggle()
        ui.sync_cues()

    def dispose(self):
        self.enter.stop()
        self.leave.stop()
        if self.key == "media":
            self.refs["shelf"].shutdown()
        elif self.key == "stickers":
            self.refs["ink_shelf"].cancel_import()
        elif self.key == "music":
            self.refs["sounds"].shutdown()
        elif self.key == "assistant":
            self.refs["assistant_page"].detach()
        elif self.key == "captions":
            self.refs["cues"].finish()
        self.hide()
        self.deleteLater()

    def reveal(self, active, animate):
        self.enter.stop()
        self.leave.stop()
        self.active = active
        if not animate:
            self.settle()
            return
        self.origin = self.opacity, self.offset
        if self.effect is None:
            self.effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self.effect)
        self.effect.setOpacity(self.opacity)
        if active:
            self.move(0, round(self.offset))
            self.show()
            self.raise_()
        (self.enter if active else self.leave).play(1.0, start=0.0)

    def progress(self, t):
        alpha, y = self.origin
        self.opacity = alpha + (float(self.active) - alpha) * t
        self.effect.setOpacity(max(0.0, min(1.0, self.opacity)))
        if self.active:
            self.offset = y * (1 - t)
            self.move(0, round(self.offset))

    def settle(self):
        if not self.active:
            self.hide()
        if self.effect is not None:
            self.setGraphicsEffect(None)
            self.effect = None
        self.opacity = float(self.active)
        self.offset = 0.0 if self.active else 4.0
        self.move(0, round(self.offset))
        if self.active:
            self.show()
            self.raise_()


class LibraryPages(QWidget):
    """Only the page itself moves. The grid and scroll area are never animated."""

    def __init__(self, library):
        super().__init__(library)
        self.library = library
        self.pages = {}
        self.current = None
        self.setMinimumSize(1, 1)

    def resizeEvent(self, event):
        for page in self.pages.values():
            page.resize(event.size())
        super().resizeEvent(event)

    def hideEvent(self, event):
        for page in self.pages.values():
            if page.effect is not None:
                page.reveal(page.active, False)
        super().hideEvent(event)

    def activate(self, key, *, force=False, restoring=False):
        if key not in TITLES:
            raise ValueError(key)
        ui = self.library
        before = self.current
        if before is not None and before.key == key and not force:
            if key == "assistant" and not restoring:
                ui.chat.providers.scan()
            return
        animate = before is not None and not restoring and not force and self.isVisible() and not reduced()
        if before is not None:
            before.suspend()
            before.reveal(False, animate)
        ui.section = key
        for name in REFERENCES:
            setattr(ui, name, None)
        current = self.pages.get(key)
        scroll = None
        if current is not None and (force or key == "music" and current.catalog != _catalog(ui)):
            scroll = current.scroll if key == "music" else None
            current.dispose()
            current = None
        new = current is None
        if new:
            current = self.pages[key] = Page(self, key)
            current.resize(self.size())
        self.current = current
        ui.body = current.column
        current.restore()
        ui._heading(key, animate)
        if new:
            ui._build_page(restoring=restoring)
            current.save()
            if key == "music":
                current.catalog = _catalog(ui)
                if scroll is not None:
                    view = ui.body.itemAt(0).widget()
                    QTimer.singleShot(0, view, lambda: view.verticalScrollBar().setValue(scroll))
        else:
            current.sync(restoring=restoring)
        current.reveal(True, animate)
        if before is not None and not restoring and not force:
            ui.host.settings.setValue(KEY, TITLES[key])

    def shutdown(self):
        for page in tuple(self.pages.values()):
            page.dispose()
        self.pages.clear()
        self.current = None
