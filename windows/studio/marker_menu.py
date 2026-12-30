"""EditorMarkerListControl.swift and EditorTimelineRecordingMarkers.swift."""

from __future__ import annotations

from bisect import bisect_left

from PySide6.QtCore import QEvent, QObject, Qt, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

from .document import clamp, clip_at, finish, frame_rate
from .timeline_markers import display_name, next_number
from .editor_tools import ToolCard, ToolRow, LEFT, CENTER, RIGHT, chrome, rounded, row_wash
from .theme import font, glyph, icon, ink, tr
from .timeline_menu import menu


def current(doc, t):
    """A near start only toggles if both addresses are in the same segment."""
    marks = doc.data["markers"]
    if not marks:
        return None
    half = .5 / frame_rate(doc.data, t) + .000001
    index = bisect_left(marks, t - half, key=lambda item: item["start"])
    clip = clip_at(doc.data, t)
    while index < len(marks):
        marker = marks[index]
        if marker["start"] > t + half:
            break
        if clip_at(doc.data, marker["start"]) is clip:
            return marker
        index += 1
    return None


def remove(doc, item):
    if doc.locked(item):
        raise ValueError(tr("此轨道已锁定。"))
    with doc.edit(tr("删除录制标记")):
        doc.remove_markers({item["id"]})


def mark(doc, t, duration=None):
    if not doc.data["clips"] or doc.duration <= 0:
        return None
    if duration is None and (hit := current(doc, t)):
        remove(doc, hit)
        return None
    number = next_number(doc.data)
    return doc.add_effect("marker", t, duration or 0., number=number, implicit_name=True,
                          text=tr("标记 %d").replace("%d", str(number)))


def timestamp(marker):
    def clock(t):
        value = max(int(t * 100), 0)
        return f"{value // 6000:02d}:{value // 100 % 60:02d}.{value % 100:02d}"
    start = clock(marker["start"])
    return start + "–" + clock(finish(marker)) if marker["duration"] > 0 else start


def key(editor):
    from .keymap import label_for
    return label_for(editor._shortcuts,"marker")


class MarkerControl(QObject):
    def __init__(self, editor, button):
        super().__init__(button)
        self.editor = editor
        self.button = button
        self.opened = None
        self.signature = None
        button.setProperty("accessibilityIdentifier", "editor.timeline.markers")
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        editor.timeline.installEventFilter(self)
        self.refresh()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Paint:
            self.refresh()
        return super().eventFilter(obj, event)

    def refresh(self):
        doc = self.editor.doc
        opened = self.opened is not None
        active = opened or current(doc, doc.position) is not None
        count, shortcut = len(doc.data["markers"]), key(self.editor)
        signature = (opened, active, count, shortcut, ink.dark, ink.language)
        if signature == self.signature:
            return
        self.signature = signature
        button = self.button
        tip = tr("在播放头添加或移除录制标记") + (f" ({shortcut})" if shortcut else "")
        button.setAccessibleName(tr("录制标记"))
        button.setAccessibleDescription(str(count))
        button.setToolTip(tip)
        color = ink.focus if active else ink.secondary
        button.setIcon(icon("bookmark", 14, color))
        button.setProperty("tint", color)
        if opened:
            rgb = QColor(ink.action)
            button.setStyleSheet("background:rgba(%d,%d,%d,26);border-radius:7px;" % rgb.getRgb()[:3])
        else:
            button.setStyleSheet("")

    def show(self):
        if self.opened is not None:
            self.opened.close()
            return None
        card = MarkerCard(self.editor)
        self.opened = card.show_at(self.button, edge="top")
        self.opened.dismissed.connect(self.dismissed)
        self.refresh()
        return self.opened

    def dismissed(self):
        self.opened = None
        self.refresh()


class MarkerButton(ToolRow):
    def __init__(self, parent, title, callback, symbol, size):
        super().__init__(parent, tr(title), callback)
        self.symbol = symbol
        self.side = size

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.symbol == "trash":
                color = chrome(.55 if self.parentWidget().underMouse() else .28)
            else:
                row_wash(p, self)
                color = ink.secondary
            size = self.side
            glyph(p, self.symbol, QRectF((self.width()-size)/2, (self.height()-size)/2, size, size), color)


class Toggle(ToolRow):
    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.5)
            rounded(p, self.rect(), 8, chrome(.058))
            row_wash(p, self, 8)
            glyph(p, "trash" if self.parentWidget().active else "plus", QRectF(10, 9, 14, 14), ink.title)
            p.setFont(font(12, True))
            p.setPen(QColor(ink.title))
            p.drawText(self.rect().adjusted(31, 0, -10, 0), LEFT, self.text())
            p.setPen(QColor(ink.secondary))
            p.setFont(font(11))
            p.drawText(self.rect().adjusted(31, 0, -10, 0), RIGHT, key(self.parentWidget().editor))


class MarkerRow(ToolRow):
    def __init__(self, card, parent, marker, width):
        self.card = card
        self.item = marker
        self.stamp = timestamp(marker)
        super().__init__(parent, display_name(marker), self.jump)
        self.setAccessibleName(self.text() + " · " + self.stamp)
        self.setFixedSize(width, 41)
        self.trash = MarkerButton(self, "删除录制标记", self.discard, "trash", 13)
        self.trash.setGeometry(width - 29, 6, 24, 30)
        self.trash.setAccessibleName(tr("删除录制标记") + " · " + self.text())
        self.trash.setToolTip(tr("删除录制标记"))
        self.trash.setEnabled(not card.editor.doc.locked(marker))

    def jump(self):
        editor = self.card.editor
        at = self.item["start"]
        self.window().close()
        editor.doc.choose(self.item)
        editor.monitor.pause()
        editor.monitor.seek(at)
        editor.changed_selection()
        timeline = editor.timeline
        if timeline.x(at) < timeline.gutter + 24 or timeline.x(at) > timeline.width() - 24:
            timeline.scroll = clamp(at - timeline.visible * .4, 0., timeline.duration - timeline.visible)
        timeline.update()

    def discard(self):
        remove(self.card.editor.doc, self.item)
        self.card.rebuild()

    def clear(self):
        editor = self.card.editor
        self.window().close()
        editor.invoke("clear_markers")

    def contextMenuEvent(self, event):
        enabled = self.trash.isEnabled()
        menu(self, [("跳转到标记", self.jump), ("删除录制标记", self.discard if enabled else None),
                    None, ("清除所有标记", self.clear if enabled else None)], event.globalPos())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            row_wash(p, self)
            glyph(p, "bookmark", QRectF(12, 13, 15, 15), ink.focus)
            x = self.width() - 48
            p.save()
            p.translate(x + 5.5, 20.5)
            p.rotate(180)
            glyph(p, "chevronLeft", QRectF(-5.5, -5.5, 11, 11), chrome(.38))
            p.restore()
            p.setPen(QColor(ink.title))
            p.setFont(font(11, mono=True))
            size = p.fontMetrics().horizontalAdvance(self.stamp) + 14
            x -= size + 9
            box = QRectF(x, 9, size, 22)
            rounded(p, box, 4, chrome(.035))
            p.drawText(box, CENTER, self.stamp)
            p.setFont(font(12))
            title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, x - 42)
            p.drawText(QRectF(36, 0, x - 42, 41), LEFT, title)


class MarkerCard(ToolCard):
    def __init__(self, editor):
        super().__init__("录制标记")
        self.editor = editor
        self.close_button = MarkerButton(self, "关闭标记列表", lambda: self.window().close(), "close", 12)
        self.toggle = Toggle(self, "", self.toggle_marker)
        self.toggle.setProperty("accessibilityIdentifier", "editor.timeline.toggleMarker")
        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setStyleSheet("QScrollArea,QScrollArea > QWidget > QWidget{border:0;background:transparent;}")
        self.scroll.viewport().setAutoFillBackground(False)
        self.rebuild()

    def toggle_marker(self):
        self.editor.invoke("marker")
        self.rebuild()

    def rebuild(self):
        doc = self.editor.doc
        marks = doc.data["markers"]
        available = bool(doc.duration and doc.data["clips"])
        self.active = current(doc, doc.position) is not None
        self.toggle.setEnabled(available and not doc.locked({"type":"marker"}))
        self.toggle.setText(tr("删除录制标记" if self.active else "添加录制标记"))
        self.toggle.setAccessibleName(self.toggle.text())
        width = 338 if any(marker["duration"] > 0 for marker in marks) else 274
        self.close_button.setGeometry(width-41, 10, 24, 24)
        self.toggle.setGeometry(10, 42, width - 20, 32)
        self.hint = ""
        y = 74
        if not marks or not available:
            if not available:
                self.hint = tr("移到主轨片段上添加标记")
            elif any(row.get("markers") for row in doc.data.get("recordings", ())) or any(doc.data.get("inserted_markers", {}).values()):
                self.hint = tr("标记所在素材已被剪掉，恢复剪辑后可重新定位")
            elif shortcut := key(self.editor):
                self.hint = tr("双击时间尺或按 %@ 添加标记").replace("%@", shortcut)
            else:
                self.hint = tr("双击时间尺添加标记")
            y += 30
        previous = self.scroll.takeWidget()
        if previous:
            previous.hide()
            previous.deleteLater()
        self.rows = []
        if marks:
            height = min(44 * len(marks) - 3, 261)
            area = QWidget()
            area.setFixedSize(width - 20, 44 * len(marks) - 3)
            for i, marker in enumerate(marks):
                row = MarkerRow(self, area, marker, width - 20)
                row.move(0, 44 * i)
                self.rows.append(row)
            self.scroll.setGeometry(10, y + 8, width - 20, height)
            self.scroll.setWidget(area)
            area.setAutoFillBackground(False)
            y += 8 + height
        self.scroll.setVisible(bool(marks))
        self.setFixedSize(width, y + 10)
        if self.isVisible():
            self.window().reposition()
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setPen(QColor(ink.title))
            p.setFont(font(14, True))
            label = tr("录制标记")
            p.drawText(QRectF(17, 10, self.width() - 66, 24), LEFT, label)
            x = 25 + p.fontMetrics().horizontalAdvance(label)
            p.setPen(QColor(ink.secondary))
            p.setFont(font(11))
            p.drawText(QRectF(x, 10, 62, 24), LEFT, str(len(self.rows)))
            if self.hint:
                p.drawText(QRectF(17, 86, self.width() - 34, 14), LEFT, self.hint)

