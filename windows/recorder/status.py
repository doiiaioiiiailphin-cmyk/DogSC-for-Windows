"""DogSCApplicationDelegate status actions and app-local menu commands."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QCursor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QKeySequenceEdit, QMenu, QSystemTrayIcon

from project_locations import exports, open_folder, projects
from ui_popups import prepare_menu
from .catalog import recent_packages


def _taskbar_light():
    # Only query the taskbar's contrast, independently of the in-app theme.
    if QApplication.platformName() == "windows":
        try:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as theme:
                return bool(winreg.QueryValueEx(theme, "SystemUsesLightTheme")[0])
        except (OSError, ImportError):
            pass
    return QApplication.styleHints().colorScheme() != Qt.ColorScheme.Dark


def status_icon(fallback):
    """Tint the original DogMark.menuBarImage template for the taskbar."""
    color = QColor("black" if _taskbar_light() else "white")
    icon = QIcon()
    for scale in (1, 2, 3, 4):
        source = Path(__file__).with_name("viewfinder") / f"status-{scale}x.png"
        image = QImage(str(source))
        if image.isNull():
            continue
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(image.rect(), color)
        painter.end()
        icon.addPixmap(QPixmap.fromImage(image))
    return fallback if icon.isNull() else icon


class StatusItem(QObject):
    def __init__(self, host):
        super().__init__(host.shell)
        self.host, self.shell = host, host.shell
        self.app = QApplication.instance()
        self.tray = None
        self.menu = self.recent = None
        self.summaries = ()
        self._pending = False
        self._closed = False

    def install(self):
        # Install only in the primary running app, never in a second-instance
        # handoff, renderer, test utility or command-line worker.
        self.app.installEventFilter(self)
        self.shell.phase_changed.connect(self._phase)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.menu = prepare_menu(QMenu())
        self.recent = prepare_menu(QMenu(self.menu))
        self.recent.setToolTipsVisible(True)
        self.tray = QSystemTrayIcon(self)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._activate)
        self.menu.aboutToShow.connect(self.refresh)
        self.app.styleHints().colorSchemeChanged.connect(self._icon)
        self._icon()
        self.refresh()
        self.tray.show()

    def _icon(self):
        if self.tray and not self._closed:
            self.tray.setIcon(status_icon(self.host.icon))

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.app.removeEventFilter(self)
        if self.tray:
            self.menu.close()
            self.tray.hide()
            self.tray.setContextMenu(None)
            self.menu.deleteLater()
            self.tray.deleteLater()
            self.menu = self.recent = self.tray = None

    def _phase(self, phase):
        if phase == "closed":
            self.close()
        elif self.menu and (self.menu.isVisible() or self.recent.isVisible()):
            # A recording may have started while the popup was open.
            self.recent.close()
            self.menu.close()

    def _activate(self, reason):
        if self.menu and reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.menu.popup(QCursor.pos())

    def _available(self):
        return (not self._closed and not self.host.quitting and not self.host.busy
                and self.app.activeModalWidget() is None)

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.Type.KeyPress or event.modifiers() != Qt.KeyboardModifier.ControlModifier
                or event.key() not in (Qt.Key.Key_Comma, Qt.Key.Key_0, Qt.Key.Key_Q, Qt.Key.Key_N)):
            return False
        # Do not steal input from a shortcut recorder, a modal question or a
        # held key. This is a local Qt event filter, not a global keyboard hook.
        if (not self._available() or isinstance(watched, QKeySequenceEdit)
                or getattr(watched, "listening", False) or self.shell.dialog):
            return False
        if event.isAutoRepeat():
            return True
        if event.key() == Qt.Key.Key_N:
            self.host.show_library(create=True)
        elif event.key() == Qt.Key.Key_Comma:
            self.shell.show_settings()
        elif event.key() == Qt.Key.Key_0:
            self.shell.show_first_guide()
        else:
            self.host.quit_app()
        return True

    def _foreground(self):
        if self._closed:
            return
        modal = self.app.activeModalWidget()
        s = self.shell
        if modal:
            current = modal
        elif getattr(self.host, "project_window", None):
            self.host.project_window.front()
            return
        elif getattr(self.host, "stage", None):
            self.host.stage.front()
            return
        elif s.intro and s.intro.isVisible():
            current = s.intro
        elif s.home and s.home.isVisible() and s.phase == "home":
            current = s.home
        elif s.is_busy():
            s._bring_active()
            return
        elif self.host.editor:
            self.host.raise_editor()
            return
        elif s.bar and s.bar.isVisible():
            current = s.bar
        else:
            s.show_home()
            return
        if current.isMinimized():
            current.showNormal()
        current.raise_()
        current.activateWindow()

    def _folder(self, project):
        if self._available():
            open_folder(self.shell.prefs.folder if project else self._export_directory())

    def _export_directory(self):
        manager = getattr(self.shell.settings_dialog, "manager", None)
        if manager and manager._initial_tab != 2:
            return Path(manager.entries["export/directory"].text())
        return exports(self.shell.settings)

    def _sound(self):
        manager = getattr(self.shell.settings_dialog, "manager", None)
        if manager and manager._initial_tab != 2:
            return manager.entries["export/sound"].isChecked()
        return self.shell.settings.value("export/sound", True, type=bool)

    def _toggle(self, key):
        s = self.shell
        if not self._available():
            return
        if key == "export.sound":
            value = not self._sound()
            s.settings.setValue("export/sound", value)
            manager = getattr(s.settings_dialog, "manager", None)
            if manager and manager._initial_tab != 2:
                manager.entries["export/sound"].setChecked(value)
        else:
            if s.is_busy():
                return
            value = not s.prefs.get(key)
            s.set_pref(key, value)
        settings = s.settings_dialog
        if settings:
            from .widgets import Switch
            item = settings._page_view.findChild(Switch, "settings." + key)
            if item and item.isChecked() != value:
                item.setChecked(value)
        s.settings.sync()

    def _open_recent(self, path):
        if not self._available():
            self._foreground()
            return
        s = self.shell
        if s.is_busy():
            self._foreground()
            return
        if s._close_settings():
            s.open_choice(path)

    def _populate(self):
        t = self.shell.t
        self.recent.clear()
        if not self.recent.isEnabled():
            return
        if not self.summaries:
            self.recent.addAction(t("暂无最近项目", "No Recent Projects")).setEnabled(False)
        for summary in self.summaries:
            item = self.recent.addAction(summary.caption(t).replace("&", "&&"))
            item.setToolTip(str(summary.path.parent))
            item.triggered.connect(lambda checked=False, path=summary.path: self._open_recent(path))

    def _snapshot(self):
        sh = self.shell
        folders = (sh.prefs.folder,)
        # Keep recordings from the previous Windows default in place.
        if folders[0] == projects():
            folders += (folders[0].parent,)
        return tuple(Path(path) for path in (sh._recent() or ()) if path), folders

    def refresh_recent(self):
        if self._closed or self._pending or not self.menu:
            return
        snapshot = self._snapshot()
        self._pending = True

        def ready(summaries, error):
            self._pending = False
            if self._closed:
                return
            if snapshot != self._snapshot():
                self.refresh_recent()
                return
            if error:
                return
            if summaries != self.summaries:
                self.summaries = summaries
                self._populate()
            self.shell.update_catalog(summaries)

        self.shell.jobs.run(lambda: recent_packages(*snapshot), ready, catalogue=True)

    def refresh(self):
        if self._closed or not self.menu:
            return
        s, menu = self.shell, self.menu
        t = s.t
        name = "DogSC"
        css=s.theme.style()+"QMenu{border-radius:10px;}"
        if menu.styleSheet()!=css:
            menu.setStyleSheet(css)
            self.recent.setStyleSheet(css)
        self.tray.setToolTip(name)
        menu.setTitle(name)
        menu.setAccessibleName(t("%@菜单", "%@ Menu").replace("%@", name))
        menu.clear()
        available = self._available()
        editable = available and not s.is_busy()
        # Exclude both menus before inserting any project/device details.
        # A late catalogue callback must keep an unprotected menu empty.
        masked = s.exclude(menu) and s.exclude(self.recent)
        disclose = masked or not (s.is_busy() and getattr(s.target, "mode", None) in ("display", "region"))
        self.recent.setEnabled(disclose)

        def action(title, callback, *, state=None, enabled=True, key=""):
            label = title.replace("&", "&&")
            # Display shortcuts in the stock column. Dispatch at application
            # scope below instead of creating duplicate global accelerators.
            item = menu.addAction(label + ("\t"+key if key else ""))
            if state is not None:
                item.setCheckable(True)
                item.setChecked(state)
            item.setEnabled(enabled)
            item.triggered.connect(lambda _checked=False: callback())
            return item

        action(t("显示%@", "Show %@").replace("%@", name), self._foreground)
        action(t("项目库","Project Library"),s.show_library,
               enabled=editable and not self.host.switching and self.host.project_available())
        self.recent.setTitle(t("最近项目", "Recent Projects"))
        menu.addMenu(self.recent)
        self._populate()
        action(t("打开项目文件夹", "Open Projects Folder"), lambda: self._folder(True), enabled=available)
        action(t("打开导出文件夹", "Open Exports Folder"), lambda: self._folder(False), enabled=available)
        menu.addSeparator()
        action(t("导出完成提示音", "Export Completion Sound"), lambda: self._toggle("export.sound"),
               state=self._sound(), enabled=available)
        menu.addSeparator()
        action(t("下次录制系统声音", "Record System Audio Next Time"), lambda: self._toggle("system_audio"),
               state=s.prefs.get("system_audio"), enabled=editable)
        microphone = s.prefs.get("microphone_name") if disclose else ""
        mic = (t("下次录制麦克风（%@）", "Record Microphone Next Time (%@)").replace("%@", microphone)
               if microphone else t("下次录制麦克风", "Record Microphone Next Time"))
        action(mic, lambda: self._toggle("microphone"), state=s.prefs.get("microphone"), enabled=editable)
        menu.addSeparator()
        action(t("设置…", "Settings…"), s.show_settings, key="Ctrl+,", enabled=available)
        action(t("首次使用引导…", "First-Use Guide…"), s.show_first_guide, enabled=editable)
        menu.addSeparator()
        action(t("退出%@", "Quit %@").replace("%@", name), self.host.quit_app, key="Ctrl+Q", enabled=available)
        self.refresh_recent()
