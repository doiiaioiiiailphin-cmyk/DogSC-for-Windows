"""AppSupportSheet, shared by the original About and Export actions."""
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter
from PySide6.QtWidgets import QDialog, QLabel, QWidget
from shiboken6 import isValid

import ui_motion
from .paint import ink, rounded_path
from .widgets import Action, Surface, layout, measured_line, text_line, within

SUPPORT_TITLE = ("请原作者喝杯咖啡", "Buy the Original Author a Coffee")
WINDOWS_SOURCE = "https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows"


def open_windows_source():
    return QDesktopServices.openUrl(QUrl(WINDOWS_SOURCE))


class _Shade(QWidget):
    def __init__(self, owner):
        parent = owner.body if isinstance(owner, Surface) else owner
        super().__init__(parent)
        self.setObjectName("support.shade")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(parent.rect())
        self.radius = getattr(owner, "radius", 0)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(rounded_path(QRectF(self.rect()), self.radius), ink("#000000", .20))


class _Code(QLabel):
    def __init__(self, path, edge, c, t):
        super().__init__()
        self.setFixedSize(edge, edge)
        self.setAccessibleName(t("赞赏码", "Support code"))
        self.setAccessibleDescription(t("使用手机扫描图片中的赞赏码", "Scan the code with your phone."))
        self.image = QImage(str(path))
        self.scaled = None
        self.dpr = 0.
        self.c = c
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(f"color:{c.secondary};background:transparent;border:none;padding:0")
        if self.image.isNull():
            self.setText(t("赞赏码暂时无法显示", "Support code unavailable"))

    def paintEvent(self, event):
        if self.image.isNull():
            return super().paintEvent(event)
        rect = QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            border = rounded_path(rect, 12)
            p.setClipPath(border)
            dpr = self.devicePixelRatioF()
            if self.dpr != dpr:
                self.scaled = self.image.scaled(self.size()*dpr, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation)
                self.dpr = dpr
            area = QRectF(self.scaled.rect())
            area.setSize(area.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio))
            area.moveCenter(rect.center())
            p.drawImage(area, self.scaled)
            border.setFillRule(Qt.FillRule.OddEvenFill)
            border.addPath(ui_motion.continuous(rect, 12, 1))
            p.fillPath(border, ink(self.c.title, .10))


class _Dismiss(Action):
    """EditorDismissIconButtonStyle, EditorControls.swift."""
    def __init__(self, c, t, close):
        super().__init__(c, icon="close", fn=close, width=28, height=28, isize=16, radius=14,
                         name="settings.close-support", tip=t("关闭 (Esc)", "Close (Esc)"))
        self.setAccessibleName(t("关闭赞赏码", "Close Support Code"))
        self.hover = ui_motion.Motion(self, "hover", lambda _: self.update())

    def _hover_changed(self, inside):
        self.hover.play(float(inside))

    def draw(self, p):
        from studio.theme import glyph
        hover = min(1., max(0., self.hover.current))
        opacity = .14 if self.isDown() else .05 + .05 * hover
        p.fillPath(rounded_path(QRectF(self.rect()), 14), ink(self.c.title, opacity))
        color = ink("#FFFFFF" if self.c.dark else "#000000", .68 + .28 * hover)
        glyph(p, "close", QRectF(6, 6, 16, 16), color)


class _SupportSheet(QDialog):
    def __init__(self, owner, resources, c, t):
        from studio.theme import icon
        super().__init__(owner, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.c = c
        self.setObjectName("settings.support-sheet")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setStyleSheet("QDialog {background:transparent;border:none}")
        title = t(*SUPPORT_TITLE)
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        area = owner.screen().availableGeometry()
        edge = max(1, min(352, area.height()-114, area.width()-52))
        box = layout(self, margin=20, spacing=16)
        head = layout(horizontal=True, spacing=10)
        mark = QLabel()
        mark.setFixedSize(20, 20)
        mark.setPixmap(icon("cup", 20, c.focus).pixmap(20, 20))
        head.addWidget(mark)
        words = layout(spacing=3)
        heading = text_line(title, c.title, 17, 600, 20)
        note = text_line(t("免费开源 · 自愿支持", "Free and open source · voluntary support"), c.secondary, 12, 400, 15)
        # The editor has a 12 pt QWidget stylesheet. Keep AppSupportSheet's
        # own type scale when it is presented from the export dialog.
        for label, size, weight in ((heading, 17, 600), (note, 12, 400)):
            label.setStyleSheet(label.styleSheet()+f"font-size:{size}px;font-weight:{weight};")
        measured_line(heading, 20)
        measured_line(note, 15)
        words.addWidget(heading)
        words.addWidget(note)
        head.addLayout(words)
        head.addStretch()
        head.addWidget(_Dismiss(c, t, self.reject))
        box.addLayout(head)
        box.addWidget(_Code(Path(resources)/"Support"/"AppreciationCode.jpg", edge, c, t))
        self.setFixedSize(edge+40, self.sizeHint().height())
        frame = owner.card() if isinstance(owner, Surface) else owner.frameGeometry()
        self.move(within(frame.x()+(frame.width()-self.width())//2,
                         frame.y()+(frame.height()-self.height())//2,
                         self.width(), self.height(), area))

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(rounded_path(QRectF(self.rect()), 14), QColor(self.c.sheet))


def show_support_sheet(owner, resources, c=None, t=None):
    if c is None or t is None:
        from studio.theme import ink as c, tr
        t = lambda zh, en: tr(zh)
    sheet = _SupportSheet(owner, resources, c, t)
    shade = _Shade(owner)
    shade.show()
    shade.raise_()
    try:
        sheet.exec()
    finally:
        for widget in (shade, sheet):
            if isValid(widget):
                widget.hide()
                widget.deleteLater()
