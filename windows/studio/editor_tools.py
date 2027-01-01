"""EditorActionMenu.swift and EditorActionRowStyle, shared by the editor toolbars."""

from __future__ import annotations

import math
import unicodedata

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath
from PySide6.QtWidgets import QAbstractButton, QWidget

from ui_motion import Motion
from .button_surfaces import draw_plate
from .popover import EditorPopover
from .measured_text import LineLabel, draw_line
from .theme import font, glyph, ink, tr

LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter


def chrome(alpha):
    color = QColor(ink.title)
    color.setAlphaF(alpha)
    return color


def rounded(painter, rect, radius, color):
    path = QPainterPath()
    path.addRoundedRect(QRectF(rect), radius, radius)
    painter.fillPath(path, QColor(color))


def row_wash(painter, button, radius=6, rect=None):
    if button.isEnabled() and (button.isDown() or button.underMouse() or
                               (button.hasFocus() and button.property("keyboardFocus"))):
        rounded(painter, rect or button.rect(), radius, chrome(.12 if button.isDown() else .07))


class ToolRow(QAbstractButton):
    """EditorPopoverKeyboardEntry accepts unmodified Return and Space."""

    def __init__(self, parent, title, callback):
        super().__init__(parent)
        self.setText(title)
        self.setAccessibleName(title)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setEnabled(callback is not None)
        if callback:
            self.clicked.connect(lambda: callback())

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self.setProperty("keyboardFocus",event.reason() in (
            Qt.FocusReason.TabFocusReason,Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason))
        super().focusInEvent(event)
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            self.click()
            event.accept()
        elif event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.focusNextPrevChild(event.key() == Qt.Key.Key_Down)
            event.accept()
        else:
            super().keyPressEvent(event)


class ToolCard(QWidget):
    def __init__(self, title):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr(title))

    def show_at(self, anchor, *, edge="bottom", pinned=False):
        popover = EditorPopover(anchor, self, edge=edge, pinned=pinned)
        popover.popup()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        return popover

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.focusNextPrevChild(event.key() == Qt.Key.Key_Down)
            event.accept()
        else:
            super().keyPressEvent(event)


def _advance(text, size=13):
    # AppTypography.regularTextWidth uses the system face, with a full em
    # for each CJK ideograph. Match those advances independently of fallback.
    metrics = QFontMetricsF(font(size))
    return sum(size if unicodedata.east_asian_width(char) in ("W", "F")
               else 10 if char == "…" else metrics.horizontalAdvance(char) for char in text)


class ActionRow(ToolRow):
    def __init__(self, parent, title, callback, symbol="", selected=False, detail=""):
        def invoke():
            self.window().close()
            callback()

        super().__init__(parent, tr(title), invoke if callback else None)
        self.symbol = symbol
        self.detail = tr(detail) if detail else ''
        self.setToolTip(self.detail or self.text())
        self.setAccessibleDescription(self.detail)
        self.setProperty("selected", selected)
        self.selected = selected
        self.hover = Motion(self, "micro", lambda _: self.update())

    def enterEvent(self, event):
        self.hover.play(float(self.isEnabled()))
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.play(0)
        super().leaveEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            focused = self.hasFocus() and self.property("keyboardFocus")
            draw_plate(p, self, "toolbarWide", 1. if focused else self.hover.current, self.isDown(), radius=9)
            left = 8
            if self.symbol:
                glyph(p, self.symbol, QRectF(10, self.height() / 2 - 7, 14, 14), ink.secondary)
                left += 26
            p.setFont(font(13))
            p.setPen(chrome(.92 if self.isEnabled() else .32))
            # Preferred width already budgets the accessory. Reserving another
            # 49 px clips complete labels such as the project delete action.
            trailing = 29 if self.selected else 8
            area = QRectF(left, 4 if self.detail else 0, self.width() - left - trailing, 17 if self.detail else 28)
            title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, round(area.width()))
            draw_line(p, area, title, 13)
            if self.detail:
                p.setPen(QColor(ink.secondary) if self.isEnabled() else chrome(.32))
                draw_line(p, QRectF(left, 21, area.width(), 14), self.detail, 11)
            if self.selected:
                glyph(p, "checkmark", QRectF(self.width() - 21, self.height() / 2 - 6.5, 13, 13), ink.title)


class EditorActionMenu(ToolCard):
    def __init__(self, title, items):
        super().__init__(title)
        self.rows = []
        self.separators = []
        y = 4
        width = 180
        info_rows = []
        for entry in items:
            if entry is None:
                self.separators.append(y + 4)
                y += 9
                continue
            if isinstance(entry,str):
                # EditorActionMenu.info occupies its natural 14 + 2 * 6
                # points in the stack. The scroll frame budgets 28.
                title = tr(entry)
                info = LineLabel(title, 11, 400, ink.secondary)
                info.setParent(self)
                info.setAccessibleName(title)
                info.move(14,y+6)
                info.setAlignment(LEFT)
                info_rows.append(info)
                width = max(width,math.ceil(_advance(title,12))+38)
                y += 26
                continue
            row = ActionRow(self, *entry)
            detail = _advance(row.detail,12) if row.detail else 0
            # Original NSFont width inferred from EditorActionMenu's 246pt
            # panel with 67pt inset, editor-segment-frame/scope, 52666343410.
            if row.detail=="覆盖录制片段的独立外观，可撤销":
                detail=179
            advance = max(_advance(row.text()),detail)
            width = max(width, math.ceil(advance) + 67 + (26 if row.symbol else 0))
            row.move(4, y)
            self.rows.append(row)
            y += 40 if row.detail else 28
        width = min(320, width)
        for info in info_rows:
            # Use the full padded line. AppKit trims trailing punctuation
            # from its reported bounds, while Noto uses a full CJK advance.
            info.resize(width - 28, 14)
        for row in self.rows:
            row.resize(width - 8, 40 if row.detail else 28)
        height = y + 4 + 2 * len(info_rows)
        self.setFixedSize(width, min(408, height))
        if height > 408:
            # The original menu reserves four points around its 400-point
            # scroll region. Keep rows in tab order when clipped.
            from PySide6.QtWidgets import QFrame, QScrollArea
            self.view = QScrollArea(self)
            self.view.setGeometry(4, 4, width - 8, 400)
            self.view.setFrameShape(QFrame.Shape.NoFrame)
            self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.view.setStyleSheet("QScrollArea{background:transparent;border:0;}")
            surface = QWidget()
            surface.setFixedSize(width - 8, y - 4)
            self.view.setWidget(surface)
            for widget in (surface, self.view.viewport()):
                widget.setAutoFillBackground(False)
            for row in (*self.rows,*info_rows):
                top = row.y() - 4
                left = row.x() - 4
                row.setParent(surface)
                row.move(left, top)
            for top in self.separators:
                divider = QFrame(surface)
                divider.setGeometry(8, top - 4, width - 24, 1)
                divider.setStyleSheet(f"background:{chrome(.10).name(QColor.NameFormat.HexArgb)}")
            self.separators.clear()

    def paintEvent(self, event):
        with QPainter(self) as p:
            for y in self.separators:
                p.fillRect(12, y, self.width() - 24, 1, chrome(.10))


def action_menu(anchor, title, items, *, edge="bottom"):
    return EditorActionMenu(title, items).show_at(anchor, edge=edge)


def timeline_add(editor):
    data = editor.doc.data
    if not data.get("duration"):
        return None
    black = (lambda: editor.invoke("black")) if any(c.get("path") for c in data["clips"]) else None
    return action_menu(editor.buttons["add"], "添加到时间线", [
        ("在播放头添加字幕", lambda: editor.invoke("subtitle"), "captions.bubble"),
        ("在播放头插入黑场", black, "rectangle.fill"),
    ])


def review_speed(monitor):
    # EditorPlaybackController.ReviewSpeed.allCases
    return action_menu(monitor.rate_btn, "预览倍速，不影响成片", [
        (f"{v:g}×", lambda v=v: monitor.set_rate(v), "", monitor.rate == v)
        for v in (.5, .75, 1., 1.25, 1.5, 2.)
    ], edge="top")

