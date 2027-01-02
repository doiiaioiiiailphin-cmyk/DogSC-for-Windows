"""Application recording preferences surface and compact quick settings."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import time

from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QObject, QPointF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QIcon, QImage, QPainter, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGraphicsOpacityEffect, QLayout, QLabel, QLineEdit, QMenu, QScrollArea, QWidget,
)

from .menus import countdown_options
from .label_metrics import WIDTHS
from ui_fonts import ui_width
import ui_motion
from .paint import font, glyph, ink, portrait
from .support import SUPPORT_TITLE, WINDOWS_SOURCE, open_windows_source, show_support_sheet
from .update_download import Installer, Transfer
from .widgets import (
    Action, AppearanceToggle, Segments, Surface, Switch, WINDOW, clear_layout, divider, group_heading, key_press,
    label, layout, measured_line, screen_for, set_name, text_line,
)

SOURCE = "https://github.com/laogou717/dogsc"
RELEASES = WINDOWS_SOURCE.replace("https://github.com/", "https://api.github.com/repos/") + "/releases/latest"


def _version(tag):
    match = re.fullmatch(r"[vV]?(\d+)\.(\d+)\.(\d+)(?:\.\d+)?", str(tag).strip())
    if not match:
        raise ValueError(tag)
    return tuple(map(int, match.groups()))


class Updates(QObject):
    """One decision shared between settings, the editor rail and the update card."""
    changed = Signal()
    reminder = "DogSC.update.reminder"

    def __init__(self, shell):
        super().__init__(shell)
        self.shell = shell
        self.settings = shell.settings
        self.check = None
        self.network = None
        self.status = ""
        self.tag = ""
        self.asset = self.transfer = self.card = None
        self.notes = ""
        self.failure = ""
        self.progress = 0.
        self.foreground = False
        self.can_install = lambda: not shell.is_busy()
        self.installed = (QCoreApplication.applicationVersion() or "0.4.5") + "-" + str(
            QCoreApplication.instance().property("buildNumber") or "")
        try:
            record = json.loads(self.settings.value(self.reminder, "null"))
            if record and record["installed"] == self.installed and _version(record["tag"]) > _version(
                    QCoreApplication.applicationVersion() or "0.4.5"):
                self.tag = str(record["tag"])
                self.status = "new"
            elif record:
                self.settings.remove(self.reminder)
        except (KeyError, TypeError, ValueError):
            self.settings.remove(self.reminder)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.automatic)
        self.plan()

    def plan(self):
        self.timer.stop()
        if self.settings.value("updates/auto", False, type=bool):
            last = float(self.settings.value("updates/last", 0., type=float))
            self.timer.start(int(min(86400, max(8, 86400 + last - time.time())) * 1000))

    def enable(self, on):
        self.settings.setValue("updates/auto", bool(on))
        self.plan()

    def automatic(self):
        if not self.settings.value("updates/auto", False, type=bool):
            return
        if self.shell.is_busy():
            self.timer.start(60000)
        elif self.check is None and self.status not in ("download", "waiting", "installing"):
            self.request()
        else:
            self.timer.start(60000)

    def remember(self):
        if self.tag and self.status == "new":
            self.settings.setValue(self.reminder, json.dumps({"installed": self.installed, "tag": self.tag}))

    def failure_message(self):
        from studio.theme import tr
        return tr(self.failure or "版本检查失败，请检查网络连接后重试")

    def show_release(self):
        if self.tag:
            QDesktopServices.openUrl(QUrl(WINDOWS_SOURCE + "/releases/tag/" + self.tag))

    def present(self):
        from studio.update_card import UpdateCard
        from shiboken6 import isValid
        if self.card is None or not isValid(self.card):
            self.card = UpdateCard(self)
        self.card.show()
        self.card.raise_()
        self.card.activateWindow()

    def resume(self):
        if self.status in ("busy", "download", "waiting", "installing"):
            return
        if self.tag and not self.asset and self.status == "new":
            self.request(foreground=True)
        else:
            self.present()

    def cancel(self):
        if self.transfer:
            self.transfer.abort()
        elif self.check is not None:
            self.check.abort()

    def trigger(self):
        if self.check is not None or self.transfer:
            self.cancel()
        elif self.status in ("waiting", "installing") or self.asset and self.status == "new":
            self.present()
        elif self.tag and self.status == "new" and not self.settings.contains(self.reminder):
            self.show_release()
        else:
            self.request(foreground=True)

    def request(self, *, foreground=False):
        from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest

        if self.check is not None or self.transfer or self.status in ("waiting", "installing"):
            return
        self.foreground = foreground
        self.failure = ""
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(RELEASES))
        request.setRawHeader(b"User-Agent", b"DogSC")
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setTransferTimeout(12000)
        self.check = self.network.get(request)
        self.check.finished.connect(self.finish)
        self.status = "busy"
        self.changed.emit()

    def finish(self):
        from PySide6.QtNetwork import QNetworkReply

        reply, self.check = self.check, None
        previous = self.tag
        cancelled = reply.error() == QNetworkReply.NetworkError.OperationCanceledError
        if cancelled:
            self.status = "new" if self.tag else ""
        else:
            self.settings.setValue("updates/last", time.time())
            try:
                if reply.error() != QNetworkReply.NetworkError.NoError:
                    raise ValueError
                self.release(json.loads(bytes(reply.read(2_000_000))))
            except (ValueError, TypeError, KeyError, AttributeError):
                self.status = "error"
        reply.deleteLater()
        self.plan()
        self.changed.emit()
        if not cancelled and (self.foreground or (
                self.status == "new" and self.asset and self.tag != previous and not self.shell.is_busy())):
            self.present()
        self.foreground = False

    def release(self, metadata):
        self.failure=""
        tag = str(metadata["tag_name"]).strip()
        newer = _version(tag) > _version(QCoreApplication.applicationVersion() or "0.4.5")
        self.tag = tag if newer else ""
        self.status = "new" if newer else "current"
        self.asset = Installer.find(tag, metadata.get("assets")) if newer else None
        self.notes = str(metadata.get("body") or "")[:16000] if newer else ""
        if not newer or not self.asset:
            self.settings.remove(self.reminder)
        else:
            self.remember()

    def download(self):
        if self.status != "new" or not self.asset or self.transfer:
            return
        self.failure=""
        try:
            self.transfer = Transfer(self, Path(self.settings.fileName()).parent / "updates", self.asset)
        except OSError as exc:
            self.failure=str(exc)
            self.status = "error"
            self.changed.emit()
            return
        self.transfer.progress.connect(self.advance)
        self.transfer.finished.connect(self.downloaded)
        self.status, self.progress = "download", 0.
        self.changed.emit()
        self.transfer.start(self.network)

    def advance(self, amount):
        if int(amount*100) != int(self.progress*100):
            self.progress = amount
            self.changed.emit()

    def downloaded(self, path, cancelled):
        self.transfer = None
        if not path:
            self.failure="" if cancelled else "更新下载或校验失败"
            self.status = "new" if cancelled else "error"
            self.changed.emit()
            return
        self.status = "waiting"
        self.changed.emit()
        self.install_when_idle(path)

    def install_when_idle(self, path):
        if self.status != "waiting":
            return
        if not self.can_install():
            QTimer.singleShot(500, self, lambda: self.install_when_idle(path))
            return
        self.status = "installing"
        self.changed.emit()
        if QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            self.shell.quit_app()
        else:
            self.failure="无法启动安装程序"
            self.status = "error"
            self.changed.emit()


def start_updates(shell):
    if not hasattr(shell, "_updates"):
        shell._updates = Updates(shell)
    return shell._updates


class Logo(QWidget):
    def __init__(self, size=46):
        super().__init__()
        self.setFixedSize(size, size)

    def paintEvent(self, ev):
        p = QPainter(self)
        portrait(p, self.width()/2, self.height()/2, self.width(), shadow=0)
        p.end()


class _WrappedDetail(QLabel):
    """Keep the measured 15 pt helper line box when fallback metrics are taller."""

    def __init__(self, text, c, face, width, leading):
        super().__init__()
        self.ink = QColor(c.secondary)
        self.leading = leading
        self.setFont(face)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFixedWidth(width)
        self.setText(text)

    def setText(self, value):
        super().setText(value)
        self.lines = QTextLayout(value, self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.lines.setTextOption(option)
        self.lines.beginLayout()
        y = 0
        while (line := self.lines.createLine()).isValid():
            line.setLineWidth(self.width())
            line.setPosition(QPointF(0,y+round((self.leading-line.height())/2)))
            y += self.leading
        self.lines.endLayout()
        self.setFixedHeight(max(y,self.leading))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.ink)
        self.lines.draw(painter,QPointF())
        painter.end()


class _LimitField(QLineEdit):
    cancelled = Signal()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
        elif event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.returnPressed.emit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def value(self):
        # PreparedVideoVault.customLimit accepts only ASCII decimal digits.
        digits = self.text().strip()
        if digits.isascii() and digits.isdecimal():
            significant = digits.lstrip("0")
            if 0 < len(significant) <= 5:
                value = int(significant)
                if value <= 65536:
                    return value
        return None


class _CacheLimitRow(QWidget):
    """ExportCacheSettings' in-place edit, with SettingsLineLayout's two axes."""

    def __init__(self, page, clear):
        from studio.app_dialog import DialogButton

        super().__init__()
        self.page, self.manager, self.clear = page, page.manager, clear
        manager = self.manager
        self.t, self.c = t, c = page.t, page.c
        self.editing = False
        self.heading = text_line(t("缓存上限", "Cache Limit"), c.body, 13, 600, 16)
        self.heading.setParent(self)
        if measured_line(self.heading, 16) is None:
            self.heading.setFixedWidth(ui_width(self.heading.font(), self.heading.text()))
        note_face = font(12,400)
        note_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.5)
        self.note = _WrappedDetail("", c, note_face, 1, 15)
        self.note.setParent(self)
        self.note.setObjectName("settings.cache.detail")
        options = [(manager.mode.itemData(i), manager.mode.itemText(i) if i else t("自动", "Auto"))
                   for i in range(manager.mode.count())]
        self.choice = page._menu(options, self.current(), self.choose, "cache-mode")
        self.choice.setParent(self)
        self.choice.setAccessibleName(self.heading.text())
        self.custom = QWidget(self)
        group = layout(self.custom, horizontal=True, spacing=10)
        self.field = _LimitField()
        self.field.setAccessibleName(t("缓存上限（GB）", "Cache limit in GB"))
        self.field.setPlaceholderText("GB")
        self.field.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        self.field.setFont(font(13,400))
        self.field.setFixedSize(82,28)
        self.field.setStyleSheet(f"QLineEdit {{border:none;border-radius:8px;padding:0px 9px;"
                                 f"background:{c.well};color:{c.body};}}")
        self.field.cancelled.connect(self.cancel)
        self.field.returnPressed.connect(self.apply)
        self.field.textChanged.connect(self.refresh)
        group.addWidget(self.field)
        group.addWidget(text_line("GB", c.secondary, 13, 400, 16))
        self.cancel_button = DialogButton("取消", self.cancel, "ghost", sheet=True)
        self.apply_button = DialogButton("应用", self.apply, "primary", sheet=True)
        group.addWidget(self.cancel_button)
        group.addWidget(self.apply_button)
        self.custom.setFixedSize(group.sizeHint())
        self.custom.hide()
        self.setFixedWidth(page.body.width()-61)
        manager.cache_changed.connect(self.refresh)
        self.refresh()

    def current(self):
        return 0 if self.manager.mode.currentData() == 0 else self.manager.limit.value()

    def choose(self, value):
        if value != -1:
            self.manager.apply_cache_limit(value)
            self.refresh()
            return
        self.editing = True
        self.field.setText(str(self.current() or 32))
        self.refresh()
        self.field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.field.selectAll()

    def cancel(self):
        self.editing = False
        self.refresh()
        self.choice.setFocus(Qt.FocusReason.OtherFocusReason)

    def apply(self):
        value = self.field.value()
        if self.editing and value and self.manager.apply_cache_limit(value):
            self.cancel()

    def refresh(self):
        if self.page.manager is not self.manager or self.manager._closed:
            return
        from studio.preferences import _size

        t, manager = self.t, self.manager
        value = self.current()
        self.choice.set_option(value)
        if value not in self.choice.options:
            self.choice.setText(f"{value} GB")
            self.choice.setFixedWidth(ui_width(self.choice.font(),self.choice.text())+34)
        self.choice.setToolTip(t("仅限制已保存的缓存，不预占磁盘空间。降低上限会优先清理较久未用的缓存。",
                                 "This limit applies to saved cache files. No space is allocated in advance. "
                                 "Lowering it removes older, less recently used files first."))
        self.choice.setEnabled(not manager.cache_clearing and
                               (manager._usage is not None or manager.cache_failed))
        self.choice.setVisible(not self.editing)
        self.custom.setVisible(self.editing)
        self.apply_button.setEnabled(self.field.value() is not None and self.choice.isEnabled())
        clear_title = (t("清理其他项目", "Clear Other Projects") if manager.project
                       else t("清空缓存", "Clear Cache"))
        self.clear.setText(t("正在清理", "Clearing…") if manager.cache_clearing else clear_title)
        self.clear.setFixedWidth(max(78, self.clear.fontMetrics().horizontalAdvance(self.clear.text())+24))
        limit = max(1, self.page.body.width()-70-self.clear.width())
        summary = manager.usage.text()
        width = min(limit,max(1,ui_width(manager.usage.font(),summary)))
        manager.usage.setFixedWidth(width)
        wrapped = "\n" in summary or manager.usage.fontMetrics().horizontalAdvance(summary) > width
        manager.usage.setFixedHeight(max(15, manager.usage.heightForWidth(width)) if wrapped else 15)
        usage = manager._usage or {}
        self.clear.setEnabled(not self.editing and not manager.cache_clearing and
                              bool(usage.get("others" if manager.project else "total")))
        if self.editing and self.field.text() and self.field.value() is None:
            text = t("请输入 1 至 65536 的整数", "Enter a whole number from 1 to 65536")
        else:
            text = (t("所有项目共用", "Shared by all projects") if value
                    else t("自动上限 %@", "Automatic limit %@").replace("%@", "32 GB"))
            if usage.get("free") is not None:
                text += " · " + t("磁盘可用 %@", "%@ free on disk").replace("%@", _size(usage["free"]))
        control = self.custom if self.editing else self.choice
        available = self.width()
        remaining = available - 20 - control.width()
        needed = max(self.heading.width(), ui_width(self.note.font(), text))
        stacked = remaining < min(needed, 204)
        self.note.setFixedWidth(available if stacked else remaining)
        self.note.setText(text)
        if self.note.height() == 15:
            self.note.setFixedWidth(min(self.note.width(), needed))
        height = self.heading.height() + 4 + self.note.height()
        self.heading.move(0,9)
        self.note.move(0,9+self.heading.height()+4)
        y = height+10 if stacked else (height-control.height()+1)//2
        control.move(available-control.width(),9+y)
        self.setFixedHeight(18 + (height+10+control.height() if stacked else height))
        if self.parentWidget() is not None:
            self.page.rows.invalidate()
            self.page.page.setMinimumHeight(self.page.rows.sizeHint().height())


class ProviderLogo(QWidget):
    def __init__(self, provider, dark):
        super().__init__()
        self.provider = "gemini" if provider == "agy" else provider
        self.dark = dark
        self.setFixedSize(28,28)

    def paintEvent(self, event):
        from PySide6.QtCore import QRectF
        from studio.theme import provider_logo
        p = QPainter(self)
        provider_logo(p,self.provider,QRectF(self.rect()),self.dark)
        p.end()


class _ConnectedPill(QLabel):
    """SettingsStatusPill(kind: .ok) in an installed client row."""
    def __init__(self,c):
        super().__init__()
        self.c = c
        self.setText(c.t("已连接","Connected"))
        self.setFont(font(12,500))
        self.setFixedSize(9+12+5+ui_width(self.font(),self.text())+9,24)
        self.setObjectName("settings.integration.connected")

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink(self.c.focus,.13))
            p.drawRoundedRect(self.rect(),12,12)
            glyph(p,"line:check",15,12,12,self.c.focus)
            p.setFont(self.font())
            p.setPen(QColor(self.c.focus))
            p.drawText(self.rect().adjusted(26,0,-9,0),Qt.AlignmentFlag.AlignCenter,self.text())


@lru_cache(40)
def _appearance_plate(name, dark, scale):
    """AppSettingsView.AppearanceChoices illustration or chrome, without labels."""
    scheme = "dark" if dark else "light"
    path = Path(__file__).with_name("viewfinder") / f"appearance-{name}-{scheme}-{scale}x.png"
    plate = QImage(str(path))
    plate.setDevicePixelRatio(scale)
    return plate


class Appearance(Action):
    def __init__(self, c, mode, text, selected, fn):
        super().__init__(c, text, fn=fn, width=82, height=73, size=12, name="settings.theme."+mode)
        self.mode, self.selected = mode, selected
        self.track_only = True
        self.disabled_opacity = .48
        self.wash = ui_motion.Motion(self,"micro",lambda _:self.update())
        self.setAccessibleDescription(c.t("已选择","Selected") if selected else "")

    def enterEvent(self, event):
        super().enterEvent(event)
        self.wash.play(float(self.isEnabled()))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.wash.play(0.)

    def draw(self, p):
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        scale = 2 if self.devicePixelRatioF()>1 else 1
        group = self.parentWidget()
        selected = self.selected and not group.indicator.state().value
        state = "on" if selected else "off"
        image = _appearance_plate(f"choice-{self.mode}-{state}",self.c.dark,scale)
        p.drawImage(QPointF(0,0),image)
        p.setPen(QColor(self.c.focus if self.selected else self.c.body))
        p.setFont(self.font())
        p.drawText(0,54,82,15,Qt.AlignmentFlag.AlignCenter,self.text())
        if self.isEnabled():
            # EditorToolbarPressButtonStyle animates hover. Press is immediate.
            if self.isDown():
                p.drawImage(QPointF(0,0),_appearance_plate("wash-press",self.c.dark,scale))
            elif self.wash.current>0:
                p.setOpacity(p.opacity()*min(1.,self.wash.current))
                p.drawImage(QPointF(0,0),_appearance_plate("wash-hover",self.c.dark,scale))
        p.restore()


class AppearanceChoices(QWidget):
    """Original 74 × 44 illustrations, four-point padding and eight-point gaps."""
    def __init__(self, c, theme, departure, changed):
        super().__init__()
        self.c = c
        t = c.t
        options = {"system": t("跟随系统","System"), "light": t("浅色","Light"), "dark": t("深色","Dark")}
        if theme not in options:
            theme = "system"
        target = tuple(options).index(theme)*90
        start = target if c.reduced or departure is None else departure
        self.indicator = ui_motion.Motion(self,"panel",lambda _:self.update(),start=start)
        row = layout(self,horizontal=True,spacing=8)
        for mode, name in options.items():
            row.addWidget(Appearance(c,mode,name,mode==theme,
                                     lambda key=mode:changed(key,self.indicator.current)))
        self.setFixedSize(row.sizeHint())
        if start!=target:
            self.indicator.finished.connect(self.update)
            self.indicator.play(target)

    def paintEvent(self, event):
        if self.indicator.state().value:
            # AppSelectionIndicator puts the moving stroke behind the labels.
            scale = 2 if self.devicePixelRatioF()>1 else 1
            with QPainter(self) as p:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(QPointF(self.indicator.current,0),_appearance_plate("ring",self.c.dark,scale))


def pack(*controls, gap=10):
    group = QWidget()
    group.adjust_controls = True
    r = layout(group,horizontal=True,spacing=gap)
    for control in controls:
        r.addWidget(control)
    group.setFixedSize(r.sizeHint())
    return group


class Settings(Surface):
    def __init__(self, shell):
        work = screen_for().availableGeometry()
        super().__init__(shell, min(work.width()-20, 490), min(work.height()-18, 490),
                         flags=WINDOW, radius=10, title=shell.t("DogSC 设置", "DogSC Settings"))
        self.stroke_card = False
        self._scroll_positions = {}
        self._theme_departure = None
        self.setObjectName("recorder.settings")
        self.setAccessibleIdentifier("cn.laogou.dogsc.settings-window")
        self.prefs = shell.prefs
        self.manager = None
        self.section = "overview"
        self.previews = None
        self._microphones = []
        self._location_error = ""
        self._privacy_error = ""
        self.page = None
        self.updates = start_updates(shell)
        self.updates.changed.connect(self._update_changed)
        self._frame = layout(self.body)
        self._viewport = QWidget(self.body)
        self._page_view = self._page_section = self._old_page = None
        self._viewport.installEventFilter(self)
        self._swap = ui_motion.Motion(self,"page",self._render_swap)
        self._swap.finished.connect(self._finish_swap)
        self.center()
        self.build()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.Type.ActivationChange and self.isActiveWindow()
                and getattr(self, "section", None) == "editor" and self.manager):
            self.manager.refresh_cache_owner()

    def eventFilter(self,watched,event):
        # The title and separator resolve their final height when the host
        # becomes visible. Keep the inner scroll view's bottom reachable.
        if event.type()==QEvent.Type.Resize and watched is self._viewport:
            for page in (self._page_view,self._old_page):
                if page is not None:
                    page.resize(event.size())
        return super().eventFilter(watched,event)

    def refresh(self):
        if self.manager:
            name = self.section
            if not self._leave():
                return
            self.section = "overview"
            QTimer.singleShot(0,self,lambda:self.navigate(name))
        self.reink()
        self.build()

    def _titles(self):
        t = self.t
        return {"overview": t("体验设置", "Settings"), "general": t("通用", "General"),
                "recording": t("录制", "Recording"), "editor": t("编辑与导出", "Edit & export"),
                "shortcuts": t("快捷键", "Shortcuts"), "ai": "AI",
                "permissions": t("权限", "Privacy"), "about": t("关于 DogSC", "About DogSC")}

    def navigate(self, name):
        self._scroll_positions[self.section] = self.scroll.verticalScrollBar().value()
        if not self._leave():
            return
        if name in ("editor", "ai", "cache"):
            self.shell.app_settings(name)
            return
        self.section = name
        self.build()

    def attach_preferences(self, manager):
        if self.manager is not None and not self._leave():
            manager.reject()
            return
        self.manager = manager
        self.section = "ai" if manager._initial_tab == 2 else "editor"
        self.build()
        if manager._initial_tab == 1:
            QTimer.singleShot(0,self,lambda:self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))
        self.present(True)

    def _leave(self):
        if self.manager is not None:
            manager = self.manager
            manager.accept()
            if not manager._closed:
                return False
            self.manager = None
        return True

    def _render_swap(self, amount):
        if self._old_page is None:
            return
        self._old_page.graphicsEffect().setOpacity(max(0.,(.56-amount)/.56))
        self._page_view.graphicsEffect().setOpacity(max(0.,(amount-.44)/.56))
        self._page_view.move(round(self._shift*(1-amount)),0)

    def _finish_swap(self):
        self._swap.stop()
        if self._old_page is not None:
            self._old_page.hide()
            self._old_page.deleteLater()
            self._old_page = None
            self._page_view.setGraphicsEffect(None)
            self._page_view.move(0,0)

    def build(self):
        c, t = self.c, self.t
        self._finish_swap()
        previous = self._page_view
        transition = (previous is not None and self._page_section != self.section
                      and self.isVisible() and not self.c.reduced)
        if previous is not None:
            if transition:
                previous.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self._old_page = previous
            else:
                previous.hide()
                previous.deleteLater()
        self._frame.removeWidget(self._viewport)
        clear_layout(self._frame)
        self._page_section = self.section
        self._page_view = QWidget(self._viewport)
        self.main = layout(self._page_view)
        header = layout(horizontal=True, margin=(23, 16, 23, 15), spacing=12)
        if self.section != "overview":
            header.addWidget(Action(c, icon="left", fn=lambda: self.navigate("overview"), width=29,
                                    height=29, kind="sheet", radius=8, isize=14, tip=t("返回", "Back"), name="settings.back"))
        title = text_line(self._titles()[self.section], c.title, 19, 600, 23)
        measured_line(title,23)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(AppearanceToggle(self.shell, "settings.appearance"))
        header.addWidget(Action(c, icon="close", fn=self.close, width=29, height=29, isize=14, kind="sheet",radius=8,
                                tip=t("关闭", "Close"), name="settings.close"))
        self._frame.addLayout(header)
        rule = layout(margin=(23,0,23,0))
        rule.addWidget(divider(c))
        self._frame.addLayout(rule)
        self._frame.addWidget(self._viewport,1)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea {background:transparent;border:none;}")
        rail, handle = ("#1B1B1B","#595959") if c.dark else ("#FAFAFA","#C4C4C4")
        self.scroll.verticalScrollBar().setStyleSheet(
            f"QScrollBar:vertical {{width:15px;background:{rail};border-left:1px solid {c.divider};padding:3px;}}"
            f"QScrollBar::handle:vertical {{background:{handle};border-radius:4px;min-height:18px;}}")
        self.scroll.setWidgetResizable(True)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.page = QWidget()
        overview = self.section == "overview"
        available = self.body.height()-62-96
        self.compact = available < 274
        gap = round(min(12,max(7,(available-176)/6)) if self.compact else min(15,max(8,(available-239)/6)))
        self._group_open = False
        self._group_tail = 0
        self.rows = layout(self.page, margin=(23, (9 if self.compact else gap+4) if overview else 6,
                                               23, (9 if self.compact else min(14,gap)) if overview else 24),
                           spacing=gap if overview else 0)
        self.scroll.setWidget(self.page)
        self.page.setAutoFillBackground(False)
        self.main.addWidget(self.scroll, 1)
        switch = {"overview": self._overview, "recording": self._recording, "permissions": self._permissions,
                  "general": self._general, "shortcuts": self._shortcuts, "about": self._about,
                  "editor":self._editing, "ai":self._agent}
        switch[self.section]()
        self._finish_group()
        self._location_note = self._privacy_note = None
        if self.section in ("general","editor","permissions"):
            note = label("",c.signal,13,400,wrap=True)
            note.setFixedWidth(self.body.width()-61)
            self.rows.addWidget(note)
            if self.section=="permissions":
                self._privacy_note = note
                self.set_privacy_error(self._privacy_error)
            else:
                self._location_note = note
                note.setContentsMargins(0,10,0,0)
                self.set_location_error(self._location_error)
        self.rows.addStretch()
        if self.section == "shortcuts":
            self.rows.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        else:
            self.page.setMinimumHeight(self.rows.sizeHint().height())
        if overview:
            self._footer()
        self._frame.activate()
        self._page_view.setGeometry(self._viewport.rect())
        self.main.activate()
        self._page_view.show()
        self.scroll.show()
        if transition:
            self._shift = -12 if overview else 12
            for view in (self._old_page,self._page_view):
                view.setGraphicsEffect(QGraphicsOpacityEffect(view))
            self._swap.play(start=0.)
        saved = self._scroll_positions.get(self.section, 0)
        if saved:
            bar = self.scroll.verticalScrollBar()
            QTimer.singleShot(0,bar,lambda: bar.setValue(saved))

    def _footer(self):
        t, c = self.t, self.c
        footer = layout(margin=(17, 0, 23, 14), spacing=0)
        footer.addSpacing(15)
        row = layout(horizontal=True, spacing=8,margin=(6,0,0,0))
        titles = self._titles()
        icons = self.c.language != "en"
        for key, mark in (("recording", "record"), ("editor", "edit"), ("shortcuts", "keyboard")):
            btn = Action(c, titles[key], mark if icons else "",
                         lambda page=key: self.navigate(page), kind="sheet", radius=8,height=32, size=13,
                         name="settings.section."+key, isize=16, gap=6, padding=12 if icons else 9)
            btn.setFixedWidth({"recording":73,"editor":113,"shortcuts":87}[key] if icons else btn.sizeHint().width())
            row.addWidget(btn)
        row.addStretch()
        row.addWidget(Action(c, t("完成", "Done"), "check" if icons else "", self.close, kind="primary", size=13,
                             name="settings.done", width=82 if icons else 63, padding=5, height=32, isize=17))
        footer.addLayout(row)
        footer.addSpacing(9)
        sub = layout(horizontal=True, spacing=4)
        for key in ("general", "ai", "permissions", "about"):
            if key != "general":
                rule = divider(c)
                rule.setFixedSize(1,11)
                sub.addWidget(rule)
            btn = Action(c, t("关于", "About") if key=="about" else titles[key],
                         fn=lambda p=key: self.navigate(p), kind="quiet", height=26,
                         padding=6, size=12, name="settings.section."+key, tip=titles[key])
            btn.setFixedWidth(24 if key=="ai" else btn.sizeHint().width())
            sub.addWidget(btn)
        sub.addStretch()
        saved = text_line(t("设置自动保存","Settings are saved automatically"), c.secondary, 11, 400, 14)
        measured_line(saved,14)
        if sub.sizeHint().width()+saved.sizeHint().width()+10 <= self.body.width()-46:
            sub.addWidget(saved)
        footer.addLayout(sub)
        self.main.addLayout(footer)

    def _row(self, title, control, detail="", icon="", *, into=None, last=False):
        """SettingsLineLayout uses the label's natural width up to 204 pt."""
        overview = self.section == "overview"
        # The overview's help text remains available in the compact layout,
        # where SwiftUI omits the second line.
        help_text = (detail or title) if overview else ""
        if help_text:
            control.setToolTip(help_text)
            if isinstance(control, Segments):
                for option in control.items.values():
                    option.setToolTip(help_text)
        if self.compact and overview:
            detail = ""
        scrollbar = self.section in ("recording", "editor", "about", "ai")
        full = self.body.width()-46-(15 if scrollbar else 0)
        fixed = control.minimumWidth() == control.maximumWidth()
        control_width = min(full,control.width() if fixed else max(1,control.sizeHint().width()))
        inset = icon.width()+12 if isinstance(icon,QWidget) else 38 if icon else 0
        gap = 12 if overview else 27 if isinstance(icon,ProviderLogo) else 20
        heading = text_line(title, self.c.title if icon else self.c.body, 14 if icon else 13,
                            500 if isinstance(icon,QWidget) else 600, 17 if icon else 16)
        sw = measured_line(heading,heading.height(),fixed=False) or ui_width(heading.font(),title)
        detail_font = font(11 if overview else 12,400)
        detail_height = 14 if overview else 15
        detail_width = WIDTHS.get((detail,detail_height)) or ui_width(detail_font,detail)
        needed = min(204,max(sw,detail_width)+inset)
        stack = full-control_width-gap < needed
        width = max(1,(full if stack else full-control_width-gap)-inset)
        copy = QWidget()
        if help_text:
            copy.setToolTip(help_text)
        text = layout(copy,spacing=3 if overview else 4)
        if sw > width:
            heading.setWordWrap(True)
            heading.setFixedWidth(width)
            heading.setFixedHeight(heading.heightForWidth(width))
        else:
            heading.setFixedWidth(sw)
        text.addWidget(heading)
        if detail:
            if detail_width > width:
                line_height = 14 if overview else 16 if control.objectName()=="settings.keyboard" else 15
                desc = _WrappedDetail(detail,self.c,detail_font,width,line_height)
            else:
                desc = text_line(detail,self.c.secondary,11 if overview else 12,400,detail_height)
                if measured_line(desc,detail_height) is None:
                    desc.setFixedWidth(min(width,ui_width(detail_font,detail)))
            control.description = desc
            text.addWidget(desc)
        elif control.objectName()=="settings.pointer":
            # Preserve the original row height without promising pointer capture when disabled.
            text.addSpacing(text.spacing()+15)
        copy.setFixedSize(text.sizeHint())
        control_height = control.height() if control.minimumHeight()==control.maximumHeight() else control.sizeHint().height()
        top = 0 if overview else 9
        h = max(0 if overview else 30, copy.height(), control_height)
        # SettingsRow has 9 pt above and 8 pt below its final line. The
        # 48 pt minimum adds half a point on either side before pixel rounding.
        offset = int(last and not overview and not stack and h==30)
        row = layout(horizontal=not stack,spacing=0,margin=(0,top+offset,0,top-offset))
        if not overview:
            self._group_tail = int(h>30)
        if icon:
            lead = layout(horizontal=True,spacing=12)
            lead.addWidget(icon if isinstance(icon,QWidget) else self._mark(icon,26))
            lead.addWidget(copy)
            row.addLayout(lead)
        elif not stack and (h-copy.height())%2:
            lead = layout()
            before = (h-copy.height()+1)//2
            lead.addSpacing(before)
            lead.addWidget(copy)
            lead.addSpacing(h-copy.height()-before)
            row.addLayout(lead)
        else:
            row.addWidget(copy)
        if stack:
            row.addSpacing(10)
            row.addWidget(control,0,Qt.AlignmentFlag.AlignRight)
        else:
            row.addStretch()
            block = layout()
            before = (h-control_height+(0 if overview else 1))//2
            block.addSpacing(before)
            block.addWidget(control)
            block.addSpacing(h-control_height-before)
            row.addLayout(block)
        if not control.accessibleName() or isinstance(control,Switch):
            control.setAccessibleName(title)
        (into if into is not None else self.rows).addLayout(row)
        return control

    def _mark(self,icon,size=16,color=None):
        from studio.theme import icon as app_icon
        mark = QLabel()
        mark.setPixmap(app_icon(icon,min(size,20),color or self.c.secondary).pixmap(min(size,20),min(size,20)))
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(size,size)
        return mark

    def _toggle(self, title, key, default, update):
        widget = Switch(self.c, "", default, update, name="settings."+key, height=18)
        widget.padding = 0
        widget.setFixedWidth(31)
        widget.setAccessibleName(title)
        return widget

    def _switch(self, title, key, detail="", *, edit_default=None, last=False):
        if edit_default is not None:
            default = self.shell.settings.value(key, edit_default, type=bool)
            update = lambda value: self.shell.set_edit_pref(key, value)
        elif key == "ui/reduced_motion":
            default = self.c.reduced
            update = lambda value: self.shell.set_appearance("reduced_motion", value)
        else:
            default = self.prefs.get(key)
            update = lambda value: self.shell.set_pref(key, value)
        widget = self._toggle(title,key,default,update)
        if key == "pointer":
            widget.setToolTip(detail)
        return self._row(title, widget, detail,last=last)

    def _segments(self, title, key, options, width=148, *, selected=None, changed=None, detail=""):
        selected = self.prefs.get(key) if selected is None else selected
        changed = changed if changed else (lambda value: self.shell.set_pref(key, value))
        choices = Segments(self.c, options, selected, changed, name="settings."+key,height=32,size=13)
        choices.setFixedWidth(max(width, 4+len(options)*max(button.sizeHint().width() for button in choices.items.values())))
        self._row(title, choices, detail)
        return choices

    def _finish_group(self):
        if not self._group_open:
            return
        self.rows.addSpacing(6-self._group_tail)
        self._group_open = False
        self._group_tail = 0

    def _section(self, title="", icon=""):
        self._finish_group()
        self._group_open = True
        if not title:
            self.rows.addSpacing(5)
            return
        self.rows.addSpacing(14)
        line = layout(horizontal=True,spacing=7)
        mark = self._mark(icon,17,self.c.title) if icon else None
        heading = text_line(title, self.c.title, 14, 600,17)
        group = group_heading(mark,heading)
        if mark and not group:
            line.addWidget(mark)
        line.addWidget(group or heading)
        line.addStretch()
        self.rows.addSpacing(4)
        self.rows.addLayout(line)
        self.rows.addSpacing(8)

    def _info(self, text):
        self.rows.addSpacing(10)
        note = text_line(text,self.c.secondary,12,400,15)
        width = self.body.width()-61
        size = measured_line(note,15,fixed=False) or note.sizeHint().width()
        if size > width:
            note.setWordWrap(True)
            note.setFixedWidth(width)
            note.setFixedHeight(note.heightForWidth(width))
        else:
            note.setFixedWidth(size)
        self.rows.addWidget(note)

    def _identity(self):
        t = self.t
        about = self.section == "about"
        identity = layout(horizontal=True, spacing=16 if about else 12,
                          margin=(0,14,0,22) if about else 0)
        identity.addWidget(Logo(68 if about else 40 if self.compact else 46))
        lines = layout(spacing=6 if about else 4, margin=(0,10 if about else (0 if self.compact else 4),0,9 if about else (0 if self.compact else 3)))
        brand = text_line("DogSC", self.c.title, 24 if about else 17, 600, 28 if about else 20)
        measured_line(brand,brand.height())
        lines.addWidget(brand)
        version = QCoreApplication.applicationVersion() or "0.4.5"
        build = QCoreApplication.instance().property("buildNumber")
        if build:
            version = t(f"{version}（{build}）", f"{version} ({build})")
        text = text_line(t("版本 %@", "Version %@").replace("%@",version), self.c.secondary, 12,
                         500 if about else 400, 15)
        face = text.font()
        if about:
            face.setFeature(QFont.Tag.fromString("tnum"),1)
        # AppKit exposes different advances for the regular and tabular
        # versions of the same 12 pt build label.
        standard = re.fullmatch(r"版本 \d\.\d\.\d（\d{2}）",text.text())
        if not standard:
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.42 if about else -.06)
        text.setFont(face)
        width = measured_line(text,15,width=92 if about else 86) if standard else None
        if text.text().endswith("）") and width is None:
            metrics = text.fontMetrics()
            text.setFixedWidth(max(metrics.horizontalAdvance(text.text()),
                                   metrics.tightBoundingRect(text.text()).right()+1))
        if about:
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lines.addWidget(text)
        identity.addLayout(lines)
        identity.addStretch()
        if not about:
            replay = Action(self.c, t("重播开场", "Replay intro"), "replay", self._replay, kind="sheet",
                            height=32, padding=12, radius=8, size=13, isize=16, gap=6, name="settings.replay-intro")
            replay.setFixedWidth(max(100, replay.sizeHint().width()))
            replay.setEnabled(not self.shell.is_busy())
            replay.setToolTip(replay.text() if replay.isEnabled() else
                              t("请先结束录制再重播开场。","Finish recording to replay the intro."))
            identity.addWidget(replay)
        self.rows.addLayout(identity)

    def _overview(self):
        t = self.t
        self._identity()
        self.rows.addWidget(divider(self.c))
        self._segments(t("倒计时", "Countdown"), "countdown", countdown_options(t), 205)
        self._segments(t("预览画质", "Preview quality"), "edit/high", ((False,t("流畅", "Smooth")),
                       (True,t("原画", "Full"))), 158,
                       selected=self.shell.settings.value("edit/high", True, type=bool),
                       changed=lambda v: self.shell.set_edit_pref("edit/high", v),
                       detail=t("只影响预览，导出画质不变。", "Export quality stays the same."))
        self._switch(t("录完直接进入剪辑台", "Open editor after recording"), "open_editor")
        self._switch(t("时间线吸附", "Timeline snapping"), "edit/snap",
                     t("拖动时吸附到播放头和片段边缘", "Snap to the playhead and clip edges while dragging"), edit_default=True)
        self._switch(t("悬停扫视", "Skim on hover"), "edit/hover",
                     t("鼠标经过片段时临时预览对应画面。", "Hover over a clip to preview its frames."), edit_default=False)

    def _choose_theme(self, mode, departure):
        # Theme refresh rebuilds the page synchronously. Only carry the live
        # selection position through that refresh, including mid-flight taps.
        self._theme_departure = departure
        try:
            self.shell.set_appearance("theme",mode)
        finally:
            self._theme_departure = None

    def _general(self):
        t, c = self.t, self.c
        self._section()
        def language(value):
            follows = value=="system"
            self.shell.settings.setValue("ui/follow_language",follows)
            if follows:
                value = "zh" if QLocale.system().language()==QLocale.Language.Chinese else "en"
            self.shell.set_appearance("language",value)
        current = "system" if self.shell.settings.value("ui/follow_language",False,type=bool) else c.language
        lang = self._menu((("system",t("跟随系统","System")),("zh","简体中文"),("en","English")),
                          current,language,"language")
        lang.setAccessibleName(t("界面语言","Interface Language"))
        self._row(t("语言","Language"),lang)
        theme = self.shell.settings.value("ui/theme","system")
        self._row(t("外观","Appearance"),AppearanceChoices(c,theme,self._theme_departure,self._choose_theme))
        self._section(t("文件", "Files"),"folder")
        self._row(t("项目保存在", "Project folder"), self._path(self.prefs.folder,self._folder,"folder"),
                  t("新录制自动存到这里","Used for new recordings."))
        self._row(t("素材库", "Library"), self._path(self._library_folder(),self._library,"library"),
                  t("跨项目使用的收藏素材","Favorite assets shared across projects"))

    def set_location_error(self, message):
        self._location_error = message
        self._show_inline_error(self._location_note, message)

    def set_privacy_error(self, message):
        self._privacy_error = message
        self._show_inline_error(self._privacy_note, message)

    def _show_inline_error(self, note, message):
        if note is None:
            return
        note.setText(message)
        note.setVisible(bool(message))
        if message:
            note.setFixedHeight(note.heightForWidth(note.width()))
        self.rows.invalidate()
        self.page.setMinimumHeight(self.rows.sizeHint().height())

    def _path(self, folder, fn, key):
        def reveal():
            target = path_button.folder
            try:
                target.mkdir(parents=True, exist_ok=True)
                if target.is_dir():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.absolute())))
            except OSError as error:
                path_button.setToolTip(str(error))

        def assign(value):
            target = Path(value).expanduser()
            path_button.folder = target
            try:
                caption = str(Path("~") / target.relative_to(Path.home()))
            except ValueError:
                caption = str(target)
            fm = path_button.fontMetrics()
            title = fm.elidedText(caption, Qt.TextElideMode.ElideMiddle, 202)
            path_button.setText(title)
            path_button.setToolTip(str(target))
            path_button.setAccessibleDescription(str(target))
            path_button.setFixedWidth(path_button.sizeHint().width())
            group.layout().invalidate()
            group.setFixedSize(group.layout().sizeHint())

        path_button = Action(self.c, "", "folder", reveal, kind="plain", height=30,
                             leading=True, size=12, weight=400, padding=6, isize=15, gap=6, name="settings."+key)
        # SettingsPathControl's 12.5 pt face falls between Windows pixel sizes.
        # Keep the 12 px ink and match the native folder control's advances.
        path_face = path_button.font()
        path_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.46)
        path_button.setFont(path_face)
        path_button.elide = Qt.TextElideMode.ElideMiddle
        path_button.setAccessibleName(self.t("在文件资源管理器中打开","Open in File Explorer"))
        path_button.color = self.c.body
        change = Action(self.c,self.t("更改", "Change"),fn=fn,kind="sheet",radius=8,
                        height=32,size=13,padding=12,name="settings."+key+".change")
        change.setFixedWidth(max(51,change.sizeHint().width()))
        group = pack(path_button,change)
        group.set_path = assign
        assign(folder)
        return group

    def _menu(self, choices, selected, changed, key, width=None):
        t, c = self.t, self.c

        def update(value):
            btn.value = value
            title = btn.options.get(value, "")
            if key=="microphone-menu" and value and not title:
                title = self.prefs.get("microphone_name") or t("已选设备不可用","Device unavailable")
            fm = btn.fontMetrics()
            btn.setText(fm.elidedText(title,Qt.TextElideMode.ElideMiddle,200))
            btn.setToolTip(title)
            btn.setFixedWidth(width or ui_width(btn.font(),btn.text())+34)
            group = btn.parentWidget()
            if group is not None and getattr(group,"adjust_controls",False):
                group.layout().invalidate()
                group.setFixedSize(group.layout().sizeHint())

        def clicked():
            from ui_popups import DismissOnTrigger, menu_highlight, prepare_menu
            menu = prepare_menu(QMenu(self))
            DismissOnTrigger(menu,btn)
            # Match the original 24 pt menu rows. Device labels use the whole
            # text area between the two 16 pt insets, including Latin spacing.
            face = font(13,400)
            if key=="microphone-menu":
                face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
                face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,1/16)
            elif key=="cache-mode" and c.language=="zh":
                face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,-.5)
            elif key=="language" and c.language=="zh":
                face = font(13,600)
                face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
                face.setStretch(98)
                face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.20)
            elif key in ("language","export.side"):
                face = font(13,500 if c.language=="zh" else 400)
                if c.language=="zh":
                    face.setStretch(98)
                    face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.20)
                else:
                    face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.10)
            elif key=="camera_shape" and c.language=="zh":
                face = font(13,500)
            elif key=="camera_shape":
                face = font(13,500)
                face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.20)
            menu.setFont(face)
            pad = "0px 12px 0px 9px" if key=="language" else "0px 16px"
            selected_pad = "0px 7px 0px 4px" if key=="language" else "0px 11px"
            foreground = c.title if c.dark else "#252525"
            menu.setStyleSheet(
                f"QMenu {{background:{c.page};color:{foreground};padding:5px 0px;border:0;border-radius:11px;}}"
                f"QMenu::item {{padding:{pad};height:24px;border-radius:5px;}}"
                "QMenu::indicator {left:7px;}"
                f"QMenu::item:selected {{background:{menu_highlight(c.dark)};color:white;"
                f"margin:0 5px;padding:{selected_pad};border-radius:7px;}}"
                f"QMenu::separator {{height:1px; margin:5px 16px;background:{c.divider};}}")
            for value,title in btn.options.items():
                if key=="cache-mode" and value==-1:
                    menu.addSeparator()
                if key=="microphone-menu" and value=="":
                    if len(btn.options)==1:
                        menu.addAction(t("没有可用的麦克风","No microphones available")).setEnabled(False)
                    continue
                item = menu.addAction(title.replace("&","&&"))
                if key=="language":
                    item.setCheckable(True)
                    item.setChecked(value==btn.value)
                if key=="cache-mode" and value>0:
                    number_face = font(13,600)
                    number_face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
                    number_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.20)
                    item.setFont(number_face)
                item.setData(value)
            if c.language!="en":
                menu.setMinimumWidth({"cache-mode":82,"export.side":71,"language":91}.get(key,0))
            origin = btn.mapToGlobal(btn.rect().bottomLeft())
            origin.setY(origin.y() + (11 if key=="language" else 6))
            choice = self.shell.settings_prompt(menu.exec,origin)
            if choice and choice.isEnabled():
                value = choice.data()
                update(value)
                changed(value)
            menu.deleteLater()

        btn = Action(c,fn=clicked,kind="sheet",height=30,radius=8,leading=True,
                     trailing="down",trailing_size=10,size=13,weight=400,padding=9,gap=6,name="settings."+key)
        btn.options = dict(choices)
        btn.set_option = update
        update(selected)
        return btn

    def _folder(self):
        self.shell.choose_folder()
        self.build()

    def _library_folder(self):
        settings = self.shell.settings
        default = Path(settings.fileName()).resolve().parent / "Library"
        return Path(settings.value("library/folder", "") or default).expanduser()

    def _library(self):
        folder = self._library_folder()
        path = self.shell.settings_prompt(QFileDialog.getExistingDirectory,
            self, self.t("选择素材库位置", "Choose Library Location"), str(folder if folder.is_dir() else folder.parent))
        if path and Path(path).is_dir():
            self.shell.set_edit_pref("library/folder", str(Path(path).resolve()))
            self.shell.settings.sync()
            self.build()

    def _recover(self):
        self.close()
        self.shell.recover_last(browse=True)

    def _agent(self):
        from studio import preference_clients as clients
        from studio.theme import style_sheet
        manager, c, t = self.manager, self.c, self.t
        page = manager.tabs.widget(2).takeWidget()
        page.setStyleSheet(style_sheet())
        page.setMinimumWidth(1)
        form = manager._ai_form
        # Retain the existing editable model, effort and command path fields.
        # Their original bindings update each provider's private draft.
        for row in range(form.rowCount()):
            if row == 0 or row >= 4:
                form.setRowVisible(row,False)
        self._section()
        def choose(value):
            manager.provider.setCurrentIndex(manager.provider.findData(value))
            page.setVisible(value!="local")
            self.rows.invalidate()
            self.page.setMinimumHeight(self.rows.sizeHint().height())
        choices = [("local",t("未选择","Not Selected")),*clients.PROVIDERS.items()]
        default = self._menu(choices,manager.provider.currentData(),choose,"ai.provider")
        default.setAccessibleName(t("默认 AI","Default AI"))
        self._row(t("默认 AI","Default AI"),default,t("对话里也可以随时切换","You can also switch in the chat"))
        self.rows.addWidget(page)
        page.setVisible(manager.provider.currentData()!="local")

        def button(widget, width, *, ghost=False):
            foreground = c.secondary if ghost else c.title
            surface = "transparent" if ghost else c.well
            widget.setFont(font(13,500))
            widget.setFixedHeight(32)
            widget.setMinimumWidth(width)
            widget.setStyleSheet(
                f"QPushButton {{background:{surface};color:{foreground};border:none;"
                "border-radius:8px;padding:0px 12px;}"
                f"QPushButton:hover {{background:{c.inset};}}"
                f"QPushButton:disabled {{color:{c.mark};}}")
            widget.show()
            return widget

        def status(widget):
            widget.setFont(font(12,500))
            widget.setStyleSheet(f"border:none;background:{c.well};color:{c.secondary};"
                                "padding:0px 9px;border-radius:12px;")
            widget.setFixedHeight(24)
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            widget.show()

        self._section("Assistants on this PC" if c.language=="en" else "本机助手","code")
        details = {
            "codex":t("使用 ChatGPT 订阅或 OpenAI API","Use a ChatGPT subscription or the OpenAI API."),
            "claude":t("使用 Claude 订阅，或通过环境变量设置 API 密钥",
                       "Use a Claude subscription or set an API key in your environment."),
            "agy":t("使用 Google 账号登录","Sign in with a Google account."),
        }
        for key, name in clients.PROVIDERS.items():
            actions = QWidget()
            line = layout(actions,horizontal=True,spacing=8)
            info = manager.info[key]
            status(info)
            line.addWidget(info)
            upgrade = button(manager.upgrades[key],51)
            account = button(manager.accounts[key],51)
            line.addWidget(upgrade)
            line.addWidget(account)
            installed = bool(manager._program(key))
            account.setVisible(installed)
            newer = manager._versions.get((key,manager._program(key)),("",""))[1]
            upgrade.setVisible(not installed or bool(newer) or key=="agy")
            actions.setFixedHeight(32)
            self._row(name,actions,"" if installed else details[key],ProviderLogo(key,c.dark))
        self._row(t("版本更新","Updates"),button(manager.check,78),
                  t("检查已安装助手的版本","Check for new versions of installed assistants."))

        self._section(t("从其他应用编辑 DogSC","Edit DogSC from Other Apps"),"link")
        slots, rendered = {}, {}
        for key in ("claude","codex","agy","opencode"):
            if key in manager.links:
                slots[key]=layout()
                self.rows.addLayout(slots[key])

        def show_integrations():
            if self.manager is not manager or self.section != "ai":
                return
            for key,slot in slots.items():
                action = manager.links[key]
                installed = bool(manager._program(key))
                busy = "integration."+key in manager._jobs
                state = manager._state.get(key,"connect")
                error = manager._integration_errors.get(key,"")
                signature = installed,busy,state,error
                if rendered.get(key)==signature:
                    continue
                rendered[key]=signature
                action.hide()
                action.setParent(manager)
                clear_layout(slot)
                detail = ""
                if busy:
                    from studio.assistant_setup import ActivityRing
                    control = ActivityRing()
                    detail = t("正在处理…","Working…")
                else:
                    control = button(action,51)
                    if not installed:
                        action.setFixedHeight(24)
                        action.setStyleSheet(f"QPushButton:disabled {{background:{c.well};color:{c.secondary};"
                                             "font-size:12px;border:0;border-radius:12px;padding:0px 9px;}")
                        action.setMinimumWidth(54)
                    elif error:
                        detail = error
                    elif state == "remove":
                        control = pack(_ConnectedPill(c),action)
                        detail = (t("已添加 DogSC 工具，使用说明随工具一起提供","DogSC tools added; the guide comes with the tools")
                                  if key=="opencode" else t("已添加 DogSC 工具和技能","DogSC tools and skill added"))
                    elif state == "update":
                        detail = t("连接信息过期了，点“更新”","The connection is out of date. Click Update.")
                    else:
                        detail = t("连接后可启动 DogSC、新建项目、导入素材和剪辑","Launch DogSC, create projects, import media and edit after connecting")
                control.setToolTip(t("在它自己的用户配置里添加名为 dogsc 的 MCP 服务器，并安装 dogsc-editor 技能；使用时 DogSC 需要保持打开。",
                                     "Adds an MCP server named dogsc to its own user settings and installs the dogsc-editor skill. Keep DogSC open while using it."))
                self._row(clients.TARGETS[key],control,detail,into=slot)
            self.rows.invalidate()
            self.page.setMinimumHeight(self.rows.sizeHint().height())
        manager.integrations_changed.connect(show_integrations)
        show_integrations()
        copy = pack(button(manager.config,115,ghost=True),button(manager.instructions,105))
        self._row(t("其他 MCP 客户端","Other MCP Clients"),copy,
                  t("连接 Cursor 等工具时，请保持 DogSC 打开。","Keep DogSC open while using Cursor or another client."))

    def _editing(self):
        manager, t = self.manager, self.t
        entries = manager.entries
        def edit_toggle(title, key, detail=""):
            field = entries[key]
            return self._row(title,self._toggle(title,key,field.isChecked(),field.setChecked),detail)

        self._section(t("编辑","Editing"),"scissors")
        preview = entries["edit/high"]
        self._segments(t("默认预览画质","Default Preview Quality"), "edit/high",
                        ((False,t("流畅","Smooth")),(True,t("原画","Original"))),124,
                       selected=preview.currentData(), changed=lambda value:preview.setCurrentIndex(preview.findData(value)),
                       detail=t("编辑器里也可以随时切换","You can switch in the editor at any time"))
        edit_toggle(t("时间线吸附","Timeline snapping"),"edit/snap",
                    t("拖动时吸附到播放头和片段边缘","Snap to the playhead and clip edges while dragging"))
        reset = Action(self.c,t("恢复","Restore"),kind="sheet",radius=8,padding=12,height=32,name="settings.reset")
        reset.setFixedWidth(max(51,reset.sizeHint().width()))
        def reset_layout():
            manager._reset()
            reset.setEnabled(False)
            reset.description.setText(t("已恢复默认大小与位置","Default size and position restored"))
        reset.clicked.connect(reset_layout)
        self._row(t("编辑窗口布局","Editor Window Layout"),reset,
                  t("恢复默认大小和面板宽度","Restore default window size and panel widths"))

        self._section(t("导出","Export"),"export")
        path = entries["export/directory"]
        directory = self._path(Path(path.text()),
                               lambda:self.shell.settings_prompt(manager._export_directory),"export.directory")
        path.textChanged.connect(directory.set_path)
        self._row(t("导出到","Export To"),directory)
        res = entries["export/side"]
        # CanvasResolution exposes four defaults. Keep the old Windows-only
        # 720p value readable for a previously configured preference.
        choices = [(res.itemData(i),res.itemText(i) if i else t("原始","Original"))
                   for i in range(res.count()) if res.itemData(i)!=1280 or res.currentData()==1280]
        self._row(t("默认分辨率","Default Resolution"),
                  self._menu(choices,res.currentData(),lambda key:res.setCurrentIndex(res.findData(key)),"export.side"),
                  t("用于新录制的项目","For newly recorded projects"))
        edit_toggle(t("声音响度自适应","Adaptive Audio Loudness"),"edit/loudness",
                    t("自动提升偏轻的录音并保护混音峰值，剪辑试听与导出一致",
                      "Raise quiet recordings and protect mix peaks in preview and export"))
        sound = entries["export/sound"]
        play = manager.preview
        play.setFixedSize(max(69,play.sizeHint().width()+6),32)
        play.setStyleSheet(f"QPushButton {{border:none;background:transparent;color:{self.c.secondary};padding:0}}"
                           f"QPushButton:hover {{border-radius:8px;background:{self.c.well};}}")
        sound_toggle = self._toggle(t("导出完成提示音","Export Completion Sound"),"export.sound",
                                    sound.isChecked(),sound.setChecked)
        self._row(t("导出完成时播放提示音","Play a Sound When Export Finishes"),pack(play,sound_toggle))
        self._section(t("导出缓存","Export Cache"),"storage")
        background = edit_toggle(t("后台预渲染","Background pre-rendering"),"cache/background",
                                 t("关闭项目后保留，删除项目时清理","Kept when closing a project and cleared when deleting it"))
        background.toggled.connect(lambda value:entries["cache/enabled"].setChecked(True) if value else None)
        clear = manager._clear["others" if manager.project else "all"]
        clear.setIcon(QIcon())
        clear.setStyleSheet(f"QPushButton {{border:none;background:transparent;color:{self.c.secondary};padding:0}}"
                            f"QPushButton:disabled {{color:{self.c.mark};}}"
                            f"QPushButton:hover {{border-radius:8px;background:{self.c.well};}}")
        clear.setFont(font(13))
        clear.setFixedSize(max(78,clear.fontMetrics().horizontalAdvance(clear.text())+24),32)
        set_name(clear,"settings.exportCache.clear")
        self.rows.addWidget(_CacheLimitRow(self,clear))
        line = layout(horizontal=True,margin=(0,9,0,9))
        text = layout(spacing=4)
        usage_title = text_line(t("缓存占用","Cache Usage"),self.c.body,13,600,16)
        measured_line(usage_title,16)
        text.addWidget(usage_title,0,Qt.AlignmentFlag.AlignLeft)
        manager.usage.setWordWrap(True)
        usage_face = font(12,400)
        usage_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.3125)
        manager.usage.setFont(usage_face)
        manager.usage.setStyleSheet("color:"+self.c.secondary+";")
        text.addWidget(manager.usage,0,Qt.AlignmentFlag.AlignLeft)
        line.addLayout(text)
        line.addStretch()
        side = layout(margin=(0,2,0,1))
        side.addWidget(clear)
        line.addLayout(side)
        self.rows.addLayout(line)
        manager.show_usage()

    def _recording(self):
        t, c = self.t, self.c
        self._info(t("下次开始录制时使用这些设置", "These defaults apply to your next recording."))
        self._section(t("声音与镜头", "Sound and camera"),"waveform")
        self._switch(t("录制系统声音", "Record system audio"), "system_audio", t("电脑播放的声音","Audio playing on your computer"))
        title=t("录制麦克风","Record Microphone")
        mic=self._toggle(title,"microphone",self.prefs.get("microphone"),lambda v:self.shell.set_pref("microphone",v))
        def choose_microphone(value):
            if self.microphones is not button or value not in button.options or not value:
                return
            self.prefs.choose_microphone(value,button.options[value])
            if mic.isChecked():
                self.shell.set_pref("microphone",True)
            else:
                mic.setChecked(True)
        button = self.microphones = self._menu((("",t("默认麦克风","Default microphone")),),
                                      self.prefs.get("microphone_id"),choose_microphone,"microphone-menu")
        button.setAccessibleName(t("麦克风","Microphone"))
        self._row(title,pack(button,mic))
        self.shell.jobs.run(self.shell.backend.list_microphones,
                            lambda devices,error:self._mics_loaded(button,devices,error),catalogue=True)
        title=t("摄像头悬浮窗","Camera Bubble")
        shape=self._menu((("circle",t("圆形","Circle")),("square",t("圆角方形","Rounded square")),("source",t("画面比例","Original"))),
                         self.prefs.get("camera_shape"),lambda v:self.shell.set_pref("camera_shape",v),"camera_shape")
        shape.setAccessibleName(t("悬浮窗形状","Bubble Shape"))
        shape.setEnabled(self.prefs.get("camera_overlay"))
        def toggle(value):
            self.shell.set_pref("camera_overlay",value)
            shape.setEnabled(value)
        camera=self._toggle(title,"camera_overlay",self.prefs.get("camera_overlay"),toggle)
        self._row(title,pack(shape,camera),t("录制时在屏幕上显示自己","Show yourself on screen while recording"))
        self._section(t("录制选项","Recording options"),"record")
        self._segments(t("录制帧率","Frame rate"),"fps",((30,"30"),(60,"60")),124,
                       detail=t("30 帧节省空间，60 帧适合快速运动","30 fps saves space, 60 fps suits fast motion"))
        self._segments(t("倒计时","Countdown"),"countdown",countdown_options(t))
        self._switch(t("记录键盘提示","Capture Keyboard Activity"),"keyboard",
                     t("仅在录制时记录可编辑区域的敲击时间。跳过安全输入，不保存文字。录完可在「全片 → 按键」管理。",
                       "During recording, capture typing times in editable fields. Secure input is skipped and no text is saved. Manage hints under Entire Project → Keys."))
        self._switch(t("录完直接进入剪辑台","Open editor after recording"),"open_editor",last=True)
        self._section(t("桌面与指针","Desktop & Pointer"),"display")
        self._switch(t("显示鼠标与点击","Show Pointer and Clicks"),"pointer",
                     t("仍保留指针轨迹，可在剪辑台更改显示方式。",
                       "Pointer data is kept so you can change its appearance in the editor."))
        supported = self.shell.can_filter_desktop()
        self._switch(t("隐藏桌面图标","Hide Desktop Icons"),"hide_desktop",
                     t("录制时自动隐藏","Hide automatically during recording")).require_support(supported)
        self._switch(t("隐藏任务栏","Hide Taskbar"),"hide_taskbar",last=True).require_support(supported)

    def _mics_loaded(self, button, devices, error):
        # Independent catalogue workers can return in either order after
        # navigation or a theme change. Only update the requesting page.
        if (self.shell.settings_dialog is not self or self.section != "recording"
                or self.microphones is not button):
            return
        button.options = {"":self.t("默认麦克风","Default microphone")}
        for d in (devices or []):
            if d.id:
                button.options[d.id] = d.name
        button.set_option(self.prefs.get("microphone_id"))
        if error: button.setToolTip(str(error))

    def _permissions(self):
        t = self.t
        self._section(t("可选", "Optional"),"sliders")
        for key, name, detail, icon in (
                ("webcam", t("摄像头", "Camera"), t("录制时拍摄自己", "Record yourself"), "lens"),
                ("microphone", t("麦克风", "Microphone"), t("录下你的声音","Record your voice"),"microphone")):
            action = Action(self.c, t("打开设置","Open Settings"), fn=lambda d=key:self.shell.privacy_settings(d),
                            name="settings.privacy."+key, kind="sheet", radius=8, trailing="external",
                            height=32, size=13, trailing_size=12, gap=5, padding=12,leading=True)
            action.setFixedWidth(max(95,action.sizeHint().width()))
            self._row(name,action,detail,icon)

    def _shortcuts(self):
        from studio.shortcut_sheet import ShortcutReference
        reference = ShortcutReference(self.page, self.shell.settings, shell=self.shell)
        reference.changed.connect(self.shell.appearance_changed.emit)
        self.rows.addSpacing(10)
        self.rows.addWidget(reference)

    def _about(self):
        t, c = self.t, self.c
        self._identity()
        self._section()
        toggle = self._toggle(t("自动检查更新","Automatically Check for Updates"),"updates",
                              self.shell.settings.value("updates/auto",False,type=bool),self.updates.enable)
        self._row(t("自动检查更新", "Automatically Check for Updates"), toggle)
        detail = {
            "busy": t("正在检查更新…", "Checking for updates…"),
            "download": t("正在下载更新", "Downloading Update") + f" {self.updates.progress:.0%}",
            "waiting": t("等待当前任务完成后自动更新", "Waiting for current tasks to finish"),
            "installing": t("正在安装更新", "Installing Update"),
            "current": t("已是最新版本", "You’re up to date"),
            "new": t("发现新版本", "Update Available") + " " + self.updates.tag,
            "error": self.updates.failure_message(),
        }.get(self.updates.status, "")
        check = (t("取消下载", "Cancel Download") if self.updates.transfer else
                 t("取消", "Cancel") if self.updates.check is not None else
                 t("查看更新", "View Update") if self.updates.tag and self.updates.status != "error" else
                 t("立即检查", "Check Now"))
        inspect = Action(c, check, fn=self.updates.trigger,kind="sheet",height=32,
                         padding=12,radius=8,name="settings.check-updates")
        inspect.setFixedWidth(max(78,inspect.sizeHint().width()))
        self._row(t("检查更新", "Check for Updates"),inspect,detail)
        self._section()
        view_source = t("在 GitHub 上查看","View on GitHub")
        notes = {"feedback":t("在 GitHub 上提交","Submit on GitHub"),
                 "windows-source":view_source, "source":view_source,
                 "guide":t("重新看一遍","View again")}
        for key, title, action, callback in (
            ("feedback", t("反馈问题", "Report a Problem"), t("打开", "Open"),
             lambda: QDesktopServices.openUrl(QUrl(WINDOWS_SOURCE + "/issues"))),
            ("windows-source", t("Windows 版源代码", "Windows Source Code"), t("打开", "Open"),
             open_windows_source),
            ("source", t("源代码", "Source Code"), t("打开", "Open"),
             lambda: QDesktopServices.openUrl(QUrl(SOURCE))),
            ("guide", t("首次使用引导", "First-use guide"), t("重新开始", "Restart"), self._guide),
            ("support", t(*SUPPORT_TITLE), t("赞赏…", "Support…"), self._support),
        ):
            button = Action(c, action, icon="cup" if key=="support" else "", fn=callback,
                            kind="quiet" if key=="support" else "sheet", name="settings."+key,
                            isize=13, gap=6, radius=8, height=32, padding=12)
            button.setFixedWidth(max({"support":82,"guide":78}.get(key,51),button.sizeHint().width()))
            if key=="guide":
                button.setEnabled(not self.shell.is_busy())
            self._row(title, button, notes.get(key,""))

    def _update_changed(self):
        if self.section == "about" and self.shell.settings_dialog is self:
            self.build()

    def _support(self):
        self.shell.settings_prompt(show_support_sheet,self,self.shell.resources,self.c,self.t)

    def _replay(self):
        if self.close():
            self.shell.replay_intro(review=True)

    def _guide(self):
        self.shell.show_first_guide()

    def keyPressEvent(self, ev):
        if key_press(ev, Qt.Key.Key_Escape):
            if self.section == "overview": self.close()
            else: self.navigate("overview")
        elif key_press(ev, Qt.Key.Key_Return, Qt.Key.Key_Enter): self.close()
        else: super().keyPressEvent(ev)

    def mousePressEvent(self, ev): self.drag_start(ev)
    def mouseMoveEvent(self, ev): self.drag_move(ev)
    def mouseReleaseEvent(self, ev): self.drag_end(ev)

    def closeEvent(self, ev):
        if self.shell._settings_prompts or not self._leave():
            ev.ignore()
            return
        self.shell.settings_dialog = None
        self.shell.settings.sync()
        self.hide()
        self.deleteLater()
        ev.accept()
