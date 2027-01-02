"""Recording lifecycle for DogSC Windows.

Native I/O is serialized separately from Qt. Source menus, pickers and handoff
all use one active session and the destination is reserved before acquisition.
"""
from __future__ import annotations

from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Callable
from uuid import uuid4

from PySide6.QtCore import QFile, QObject, QPoint, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from .bar import Guide, MODES, RecorderBar
from .menus import Menu, StudioInputMenu, StudioMenu
from .ownership import TakeOwnership
from .paint import Palette
from .selection import Selector
from .settings import Settings
from .shortcuts import HotKeys
from .state import Jobs, Preferences, clean_title, reserve_folder, review_title
from .catalog import recording_title
from .studio import FloatingCamera, InputPreview, SetupCamera, Studio, Teleprompter
from .welcome import Introduction, Welcome
from .widgets import screen_for, within

IDLE = ("idle", "home", "setup")
LIVE = ("recording", "paused")


def _settings_owner_enabled(owner):
    if not owner.isEnabled():
        return False
    if QGuiApplication.platformName()!="windows":
        return True
    # Native common dialogs can disable just the HWND of their owner, before
    # QApplication reports a modal widget. Query this Settings window only.
    try:
        import ctypes
        enabled = ctypes.WinDLL("user32").IsWindowEnabled
        enabled.argtypes = [ctypes.c_void_p]
        enabled.restype = ctypes.c_int
        return bool(enabled(int(owner.winId())))
    except (OSError, RuntimeError, AttributeError, TypeError, ValueError):
        return False


class RecorderShell(QObject):
    appearance_changed = Signal()
    phase_changed = Signal(str)

    def __init__(self, settings: QSettings, resources: Path, recordings: Path, *,
                 recent: Callable, open_file: Callable, completed: Callable, quit_app: Callable,
                 app_settings: Callable, backend=None, show_library=None):
        super().__init__()
        if backend is None:
            import capture as backend
        self.backend = backend
        self.settings = settings
        self.resources = Path(resources)
        self.prefs = Preferences(settings, recordings)
        self.theme = Palette(settings,self.resources)
        self.t = self.theme.t
        self._recent, self._open_file = recent, open_file
        self._catalog = ()
        self._catalog_folder = None
        self._completed, self.quit_app, self.app_settings = completed, quit_app, app_settings
        self.phase = "idle"
        self.mode = self.prefs.get("mode")
        self.editor_open = False
        self.editor_tour = None
        self.editor_front = None
        self.show_library = show_library or (lambda: self.open_choice(None))
        self.current_folder = None
        self._take_ownership = None
        self._recovery_source = None
        self._recovery_ownership = None
        self._recording_id = self._completed_recording = None
        self._prepared_target = None
        self.recorder = self.result = self.target = None
        self._framed_window = self._checking_window = None
        self.window_application = None
        self.markers = []
        self.bar = self.popup = self.dialog = self.settings_dialog = None
        self._device_panel = None
        self.home = self.intro = self.selector = self.studio = self.memo = None
        self.review = self.notice = self.overlay = self.interruption = None
        self._hardware_warnings = set()
        self.camera_name = ""
        self._before_studio = None
        self._quitting = self._closed = self._handing_off = False
        self._settings_prompts = 0
        self._changing_pause = False
        self._last_error = ""
        self._token = 0
        self._started = False
        self._discard = self._restart = False
        self._review_location = None
        self._review_title = None
        self._retiring = {}
        self._discard_position = 0.
        self._stop_requested = False
        self._last_screen = None
        self._last_frame = 0.
        self.jobs = Jobs(self)
        self.hotkeys = HotKeys(self)
        self.video_preview = InputPreview(self, video=True)
        self.audio_preview = InputPreview(self)
        self.setup_camera = SetupCamera(self)
        self.tick = QTimer(self, interval=40)
        self.tick.timeout.connect(self._step)
        self.tick.setTimerType(Qt.TimerType.PreciseTimer)
        self.reconfigure = QTimer(self, interval=180, singleShot=True)
        self.reconfigure.timeout.connect(self._update_beauty)
        self._save_position = QTimer(self, interval=320, singleShot=True)
        self._save_position.timeout.connect(self._remember)
        app = QApplication.instance()
        app.setQuitOnLastWindowClosed(False)
        app.styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        app.aboutToQuit.connect(self._end_services)

    def _set_phase(self, phase):
        was_idle = self.phase in IDLE
        if self.phase == "setup" and phase != "setup":
            self.setup_camera.leave()
        if phase in ("idle","home","review","studio","closed"):
            self.setup_camera.center = None
        self.phase = phase
        # showEvent isn't delivered when the existing setup bar morphs into
        # a countdown or recording. Apply and verify before starting capture.
        if self.bar and was_idle != (phase in IDLE):
            for panel in (self.bar, self.bar.shortcut, self.bar.guide):
                if panel and panel.isVisible():
                    panel.sync_capture_policy()
        self.phase_changed.emit(phase)
        self._set_tick()

    def _set_tick(self):
        if self._closed:
            self.tick.stop()
        elif (self.phase in LIVE or self.phase in ("studio", "countdown")
              or self.popup or self.setup_camera.bubble):
            if not self.tick.isActive(): self.tick.start()
        else:
            self.tick.stop()

    def recents(self):
        entries = [Path(path) for path in (self._recent() or ()) if path]
        if self._catalog_folder == self.prefs.folder:
            entries.extend(self._catalog)
        return list(dict.fromkeys(entries))[:10]

    def update_catalog(self, summaries):
        before = self.recents()
        self._catalog = tuple(row.path for row in summaries)
        self._catalog_folder = self.prefs.folder
        if self.recents() == before:
            return
        if (self.phase == "home" and self.home and self.home.isVisible()
                and not (self.home.review or self.home.opening or self.home.open_error or self.home.access)):
            self.home.refresh()
        elif self.phase == "setup" and self.bar and self.bar.shortcut.isVisible():
            self.bar.shortcut.update_title()

    def is_busy(self):
        return ((self.phase not in IDLE and self.phase != "closed") or
                (self.phase == "home" and bool(getattr(self.home,"opening",False))))

    def exclude(self, widget, *, enabled=True):
        if QGuiApplication.platformName() != "windows":
            return True
        try:
            return bool(self.backend.exclude_from_capture(int(widget.winId()), enabled))
        except (OSError, RuntimeError, AttributeError):
            return False

    def start(self):
        if self._closed: return
        if not self._started:
            self.hotkeys.set_live(False)
            self._started = True
        first = not self.prefs.get("introduced")
        self.prefs.set("introduced", True)
        if first and not self.theme.reduced:
            self.replay_intro()
        else:
            self.show_home()

    def _bring_active(self):
        if self.selector and not self.selector.highlight:
            self.selector.active.raise_()
            self.selector.active.activateWindow()
            return
        for widget in (self.review, self.notice if self.phase == "discard" else None, self.studio, self.bar):
            if widget and widget.isVisible():
                widget.raise_()
                if widget.allows_activation():
                    widget.activateWindow()
                return

    def _hide(self, attr):
        widget = getattr(self, attr)
        if widget:
            setattr(self, attr, None)
            widget.hide()
            widget.deleteLater()

    def retire_window(self, window, motion):
        """Keep a retiring panel alive until fade-out or the next capture."""
        self._retiring[window] = motion
        motion.finished.connect(lambda:self._finish_window(window))
        motion.start()

    def _finish_window(self, window):
        motion = self._retiring.pop(window,None)
        if motion is not None:
            motion.stop()
            window.hide()
            window.deleteLater()

    def _finish_windows(self):
        for window in tuple(self._retiring):
            self._finish_window(window)

    def _ensure_bar(self):
        if not self.bar:
            self.bar = RecorderBar(self)
        return self.bar

    def _close_intro(self):
        if self.intro:
            self.intro.finish(False)

    def _hide_home(self, animated=False):
        self._close_intro()
        if self.home:
            if animated and self.home.isVisible() and not self.theme.reduced:
                self.home._window_dissolve(False)
            else:
                self.home.hide()

    def _finish_guide(self):
        if self.bar and self.bar.guide:
            self.bar.guide.finish()

    def _hide_controls(self):
        self._finish_guide()
        self.close_menu()
        if self.bar:
            self.bar.remember_position()
            self.bar.shortcut.hide()
            self.bar.hide()

    def show_home(self, review=False):
        if self._closed: return
        if self.is_busy():
            self._bring_active()
            return
        self._forget_window()
        self._close_intro()
        self.clear_notice()
        self._hide_controls()
        self.close_memo()
        self._hide("home")
        self.home = Welcome(self, review=review)
        self._set_phase("home")
        self.home.present(True)

    def show_first_guide(self):
        # WindowCoordinator.presentReview(.guide) visits the original welcome
        # first. Only its replay action resets the recorder/editor tours.
        if self._closed or self.is_busy() or self.intro or not self._close_settings():
            return
        self.replay_intro(review=True)

    def replay_intro(self, welcome=None, *, review=None):
        if self._closed or self.is_busy(): return
        self._close_intro()
        self._hide_controls()
        self.close_memo()
        if welcome is None:
            self._hide("home")
            self.home = Welcome(self, review=(self._started and self.phase != "idle") if review is None else review)
        else:
            self.home = welcome
        self._set_phase("home")
        if self.theme.reduced:
            self.home.present(True)
            return
        self.intro = Introduction(self, self.home)
        self.intro.play()

    def return_workspace(self):
        self._hide_home()
        if self.editor_open:
            self.hide_bar()
            if self.editor_front:
                self.editor_front()
        else:
            self.show_bar()

    def show_bar(self, editor_open=False):
        if self._closed: return
        if self.is_busy():
            self._bring_active()
            return
        self.editor_open = bool(editor_open)
        self._hide_home(animated=True)
        self.clear_notice()
        self.close_menu()
        bar = self._ensure_bar()
        self._set_phase("setup")
        bar.setup()
        bar.present(True)
        bar.shortcut.present(False)
        bar.shortcut.follow()
        self.restore_memo()
        if self._started and self.prefs.get("show_guide") and not self.editor_open:
            self.prefs.set("show_guide", False)
            self._start_guide()

    def toggle_bar(self, editor_open=True):
        if self.phase == "setup" and self.bar and self.bar.isVisible():
            self.hide_bar()
        else:
            self.show_bar(editor_open)

    def hide_bar(self):
        if self.is_busy() and not self._handing_off:
            return
        self._forget_window()
        self._hide_home()
        self._hide_controls()
        self.close_memo()
        self.clear_notice()
        self.video_preview.close()
        self.audio_preview.close()
        if not self._closed:
            self._set_phase("idle")

    def bar_moved(self):
        if self.bar and self.phase == "setup" and self.bar.isVisible():
            self._save_position.start()

    def _remember(self):
        if self.bar: self.bar.remember_position()

    def tour(self):
        if self.is_busy(): return
        self.settings.setValue("onboarding.tour.editor.completed", False)
        self.settings.setValue("onboarding.tour.recorder.completed", False)
        if self.editor_open and self.editor_tour and self.editor_tour():
            self.prefs.set("show_guide", True)
            return
        self.prefs.set("show_guide", False)
        self.show_bar(self.editor_open)
        self._start_guide()

    def _start_guide(self):
        self._finish_guide()
        self.bar.guide = Guide(self, self.bar)
        self.bar.guide.delay.start()

    def shortcut(self):
        if self.editor_open:
            self.hide_bar()
        else:
            latest = self.recents()
            self.open_choice(latest[0] if latest else None)

    def open_choice(self, path):
        if self.phase not in IDLE or self.is_busy(): return
        self.close_menu()
        self._finish_guide()
        return self._open_file(Path(path) if path is not None else None)

    def set_mode(self, mode):
        if mode not in MODES or self.phase != "setup": return
        self.close_menu()
        if self.mode != mode:
            self._forget_window()
        self.mode = mode
        if mode == "camera":
            self.setup_camera.leave()
        self.prefs.set("mode", mode)
        self.bar.refresh()

    def _system_theme_changed(self, *_):
        if not self._closed and self.settings.value("ui/theme", "system") == "system":
            self._refresh_appearance()

    def set_appearance(self, key, value):
        self.settings.setValue("ui/"+key, value)
        self._refresh_appearance()

    def set_edit_pref(self, key, value):
        self.settings.setValue(key, value)
        self.appearance_changed.emit()

    def _refresh_appearance(self):
        if self._closed: return
        self.theme.refresh()
        if self.home and self.home.isVisible():
            self.home.refresh()
        if self.settings_dialog:
            self.settings_dialog.refresh()
        if self.phase == "setup":
            old_position = self.bar.card().topLeft()
            self._hide_controls()
            self._hide("bar")
            self._ensure_bar().setup(old_position)
            self.bar.present(False)
            self.bar.shortcut.present(False)
        elif self.bar and self.phase in IDLE:
            self._hide("bar")
        elif self.bar:
            self.bar.reink()
        if self.memo:
            self.close_memo()
            self.toggle_memo()
        self.appearance_changed.emit()

    def show_settings(self):
        if self._closed or self._changing_pause or self._settings_prompts: return
        live = self.phase in LIVE
        if live:
            # System file pickers cannot inherit display affinity. For screen
            # sources open only after the capture clock has actually paused.
            mode = getattr(self.target,"mode",None)
            config = getattr(self.recorder,"config",None)
            paused = (mode in ("display","region") and self.phase=="paused"
                      and getattr(self.recorder,"state",None)=="paused")
            if ((not paused and mode not in ("window","camera","device"))
                    or getattr(config,"mode",None)!=mode
                    or self._quitting or self.dialog):
                self._bring_active()
                return
        elif self.is_busy():
            self._bring_active()
            return
        self.close_menu()
        self._finish_guide()
        if live and self.settings_dialog and self.settings_dialog.isVisible():
            # Activating an already protected sheet must not dispose a nested
            # preferences session waiting for a cache-limit decision.
            self.settings_dialog.raise_()
            self.settings_dialog.activateWindow()
            return
        if self.settings_dialog is None:
            self.settings_dialog = Settings(self)
            self.settings_dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if live and not self.exclude(self.settings_dialog):
            self._hide("settings_dialog")
            self._bring_active()
            return
        self.settings_dialog.present(True)
        if live and not self.settings_dialog.excluded:
            self._hide("settings_dialog")
            self._bring_active()

    def _close_settings(self):
        # An embedded preferences page can veto closing while it awaits a
        # cache-limit decision. Never start capture behind a retained page.
        return not self._settings_prompts and (self.settings_dialog is None or self.settings_dialog.close())

    def settings_prompt(self, prompt, *args):
        # Native file pickers run a nested message loop. A global shortcut
        # can arrive even before Qt registers a modal window.
        self._settings_prompts += 1
        try:
            return prompt(*args)
        finally:
            self._settings_prompts -= 1

    def choose_folder(self):
        folder = self.settings_prompt(QFileDialog.getExistingDirectory,
            self.settings_dialog or self.bar or self.home,
            self.t("选择项目自动保存位置", "Select a project folder"), str(self.prefs.folder))
        if folder:
            try:
                chosen = Path(folder).resolve()
                chosen.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                message = self.t("无法设置项目位置：%@", "Could not set the project location: %@").replace(
                    "%@",str(error))
                if self.settings_dialog:
                    self.settings_dialog.set_location_error(message)
                else:
                    self.message(self.t("项目保存在","Project folder"), message)
                return
            if self.settings_dialog:
                self.settings_dialog.set_location_error("")
            self.prefs.set("folder", str(chosen))
            self.settings.sync()

    def privacy_settings(self, device):
        if device not in ("microphone", "webcam"):
            return False
        try:
            opened = QDesktopServices.openUrl(QUrl("ms-settings:privacy-"+device))
        except OSError:
            opened = False
        message = "" if opened else self.t(
            "未能打开系统设置。请前往「隐私与安全性」手动开启权限。",
            "Couldn’t open System Settings. Allow access in Privacy & Security.")
        if self.settings_dialog and self.settings_dialog.section == "permissions":
            self.settings_dialog.set_privacy_error(message)
        elif self.home and self.home.access and self.home.isVisible():
            self.home.set_privacy_error(message)
        elif message:
            self.message(self.t("隐私设置", "Privacy settings"), message)
        return bool(opened)

    def set_pref(self, key, value):
        self.prefs.set(key, value)
        if key=="camera_overlay":
            self.setup_camera.visibility(value)
        elif key=="camera_shape" and self.setup_camera.bubble:
            self.setup_camera.bubble.refresh_shape()
        elif key=="camera" and not value:
            self.setup_camera.selected()
        if self.phase in LIVE and key in ("camera_shape","camera_overlay"):
            self._update_overlay()
        if self.bar and self.phase == "setup":
            self.bar.refresh()
        if self.studio and self.phase == "studio":
            self.studio.refresh()
        if key in ("beauty", "whitening"):
            self.reconfigure.start()
        elif key in ("camera", "camera_id", "mirror", "camera_resolution", "microphone", "microphone_id"):
            self.refresh_devices()

    def can_filter_desktop(self, *, live=False):
        available = getattr(self.backend, "supports_desktop_filter", None)
        if not callable(available):
            return False
        try:
            if not available():
                return False
        except (OSError, RuntimeError):
            return False
        if live:
            return (self.phase in LIVE and getattr(self.target, "mode", None) in ("display", "region")
                    and callable(getattr(self.recorder, "set_desktop_filter", None)))
        return True

    def update_desktop_filter(self, key):
        if key not in ("hide_desktop", "hide_taskbar") or not self.can_filter_desktop(live=True):
            return
        values = {name:self.prefs.get(name) for name in ("hide_desktop","hide_taskbar")}
        values[key] = not values[key]
        try:
            if self.recorder.set_desktop_filter(**values) is False:
                return
        except (OSError, RuntimeError, ValueError) as exc:
            self.message(self.t("无法更新录制画面", "Cannot update recording"), str(exc))
            return
        self.set_pref(key, values[key])

    def set_beauty(self, enabled):
        """Match the original recording model's last-enabled pair."""
        keys = ("beauty", "whitening")
        if enabled == any(self.prefs.get(k) for k in keys):
            return
        if not enabled:
            for key in keys:
                self.prefs.set(key+"_last", self.prefs.get(key))
        for key in keys:
            self.set_pref(key, self.prefs.get(key+"_last") if enabled else 0)

    def _update_beauty(self):
        if self.video_preview.source:
            self.video_preview.source.beauty = self.prefs.get("beauty")/100
            self.video_preview.source.whitening = self.prefs.get("whitening")/100
            # The runtime resolution may differ from the requested format
            # (notably Auto). Retain the request so updates reuse the stream.
            self.video_preview.signature = (*self.video_preview.signature[:3],
                                            self.prefs.get("beauty")/100,self.prefs.get("whitening")/100)

    def input_menu(self, index):
        if self.phase != "setup": return
        if self.mode == "camera" and index == 1:
            self.set_pref("mirror", not self.prefs.get("mirror"))
            return
        topic = ("microphone", "camera", "beauty" if self.mode == "camera" else "system_audio", "save")[index]
        self.open_menu(topic, self.bar.inputs[index])

    def open_menu(self, topic, anchor):
        if self.popup and self.popup.topic == topic:
            self.close_menu(keep_device=topic != "device")
            return
        # IOSDeviceSelectionPanel is a separate window. The bar can open
        # input and destination popovers without discarding the selected ID.
        self.close_menu(keep_device=topic != "device")
        if self.bar:
            self.bar.shortcut.hide()
            if self.bar.guide:
                self.bar.guide.hide()
                self.bar.update()
        if topic == "device":
            from .device_picker import DevicePicker
            self._device_panel = self.popup = DevicePicker(self,anchor)
        elif topic == "studio":
            self.popup = StudioMenu(self,anchor)
        elif topic in ("studio-camera","studio-microphone"):
            if self.phase!="studio" or not self.studio:
                return
            self.popup = StudioInputMenu(self,topic,anchor)
        else:
            self.popup = Menu(self,topic,anchor)
        if self.phase in LIVE and getattr(self.target,"mode","") in ("display","region"):
            if not self.exclude(self.popup):
                self.close_menu()
                return
        self.popup.open()
        self._set_tick()

    def close_menu(self, *, keep_device=False):
        if self.popup and self.popup is not self._device_panel:
            menu = self.popup
            menu.hide()
            if self.popup is menu: self.menu_closed(menu)
        if not keep_device and self._device_panel:
            panel = self._device_panel
            panel.hide()
            if self._device_panel is panel: self.menu_closed(panel)

    def menu_closed(self, menu):
        if self._device_panel is menu:
            self._device_panel = None
            QTimer.singleShot(0, self._restore_device_setup)
        elif self.popup is not menu:
            return
        if self.popup is menu:
            self.popup = self._device_panel
        menu.deleteLater()
        # The next popup may be opened by the very click that dismissed this
        # one. Avoid briefly activating the shortcut panel in between.
        QTimer.singleShot(0, self._restore_shortcut)
        self.refresh_devices()
        self._set_tick()

    def _restore_device_setup(self):
        if (not self._closed and not self.popup and self.phase == "setup" and
                self.bar and self.bar.isVisible() and not self.settings_dialog):
            self.restore_memo()
            if self.bar.allows_activation():
                self.bar.activateWindow()
                self.bar.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _restore_shortcut(self):
        if not self._closed and not self.popup and self.phase == "setup" and self.bar and self.bar.isVisible():
            self.bar.shortcut.follow()
            self.bar.shortcut.present(False)
            if self.bar.guide:
                self.bar.guide.reveal()

    def live_menu(self):
        if self.phase in LIVE: self.open_menu("live", self.bar.more)

    def camera_menu_ready(self):
        menu = self.popup
        return bool(self.phase=="setup" and isinstance(menu,Menu) and menu.topic=="camera"
                    and menu.isVisible() and self.prefs.get("camera") and menu.input_available())

    def refresh_devices(self):
        if self._closed: return
        studio_ready = (self.phase == "studio" and self.studio and self.studio.device is not None)
        camera_menu = self.popup if self.camera_menu_ready() else None
        missing = (isinstance(self.popup, Menu) and self.popup.topic=="camera"
                   and self.popup.devices is not None and not self.popup.input_available())
        mic = bool(self.prefs.get("microphone") and (studio_ready or
                   (self.phase == "setup" and self.popup and self.popup.topic == "microphone"
                    and self.popup.input_available())))
        if studio_ready or camera_menu:
            self.video_preview.configure(True)
        elif missing or not self.setup_camera.keeping():
            if missing:
                self.setup_camera.selected()
            self.video_preview.close()
        self.audio_preview.configure(mic)
        if self.phase=="setup":
            self.setup_camera.sync(camera_menu)

    def camera_studio(self, *, retry=None, resolution=None):
        if self.phase not in IDLE or not self._close_settings(): return
        self.close_menu()
        self.close_memo()
        self._hide_home()
        self._hide_controls()
        # AppModel.openCameraStudio borrows the camera input. Do not persist
        # a studio camera, its format or a change of the recorder wheel.
        self._before_studio = self.mode,self.camera_name
        self.mode = "camera"
        self.prefs.begin_studio()
        if retry is not None:
            self.prefs.set("camera_id",retry.target_id)
            if resolution:
                self.prefs.set("camera_resolution",resolution)
        self._set_phase("studio")
        self.studio = Studio(self)
        self.studio._device_retry = retry
        self.studio.present(True)
        if self.prefs.get("studio_prompt") and not self.memo:
            self.toggle_memo()

    def leave_studio(self):
        if self.phase != "studio": return
        self.close_menu()
        self.close_memo()
        self.studio._save()
        self._release_studio()
        self._set_phase("idle")
        self.show_bar(self.editor_open)

    def _release_studio(self):
        if self._before_studio is None:
            return
        self._hide("studio")
        self.video_preview.close()
        self.audio_preview.close()
        self.mode,self.camera_name = self._before_studio
        self._before_studio = None
        self.prefs.end_studio()

    def restore_memo(self):
        if not self.memo and not self.studio and self.prefs.get("memo_open"):
            self.toggle_memo()

    def toggle_memo(self):
        self.close_menu()
        studio = self.studio is not None
        key = "studio_prompt" if studio else "memo_open"
        if self.memo:
            self.close_memo()
            self.prefs.set(key, False)
            return
        if studio:
            from .prompter import StudioPrompter
            self.memo = StudioPrompter(self)
            self.memo.present(True)
            self.studio.prompt.active = True
            self.studio.prompt.update()
            self.prefs.set(key, True)
            return
        self.memo = Teleprompter(self)
        if self.phase not in LIVE or self.exclude(self.memo):
            self.memo.present(False)
        if not self.memo.excluded and self.phase in LIVE:
            self.close_memo()
            self.message(self.t("提词器未打开", "Teleprompter unavailable"),
                         self.t("Windows 无法从录制中排除提词器。", "Windows could not exclude the script from the recording."))
        else:
            self.prefs.set(key, True)
            if self.bar:
                self.bar.note.active = True
                self.bar.note.setAccessibleName(self.t("收起提词器", "Close Teleprompter"))
                self.bar.note.update()

    def close_memo(self):
        if self.memo:
            if isinstance(self.memo, Teleprompter):
                self.memo.tick_timer.stop()
            self.memo.save()
            self._hide("memo")
            if self.bar:
                self.bar.note.active = False
                self.bar.note.setAccessibleName(self.t("打开提词器", "Open Teleprompter"))
                self.bar.note.update()
            if self.studio:
                self.studio.prompt.active = False
                self.studio.prompt.update()

    def hotkey(self, action):
        if self._closed or self._settings_prompts or self.settings_dialog or self.dialog: return
        if action == "start" and self.phase in IDLE:
            self.show_bar(self.editor_open)
        elif action == "stop": self.stop()
        elif action == "pause": self.toggle_pause()
        elif action == "marker": self.add_marker()

    def _forget_window(self):
        self._recording_plan = None
        self._prepared_target = None
        self._framed_window = self._checking_window = None
        self.window_application = None

    def _keep_window(self):
        # A cancelled lead-in or a failed start can return to the confirmed
        # target. A hover, unlocked choice or cancelled picker never can.
        self._forget_window()
        target = self.target
        if (self.mode == "window" and target and target.mode == "window"
                and getattr(target, "window_pid", 0)):
            self._framed_window = target

    def _resolve_window(self, target):
        lookup = getattr(self.backend, "confirmed_window", None)
        if lookup is None or not str(target.target_id).isdecimal():
            return None
        result = lookup(int(target.target_id), target.window_pid)
        if result:
            device, application = result
            if str(device.id)==str(target.target_id) and device.pid==target.window_pid:
                return device, application or ""
        return None

    def refresh_window_app(self):
        target = self._framed_window
        if self.phase != "setup" or not target or self._checking_window is not None:
            return
        # Cancelling a second countdown can reuse the same target object.
        # A lookup started before that countdown must not clear the new one.
        lookup = self._checking_window = object()
        def refreshed(found, error):
            if self._checking_window is not lookup:
                return
            self._checking_window = None
            if self._framed_window is not target or self.phase != "setup":
                return
            previous = self.window_application
            if error or not found:
                self._forget_window()
            else:
                self.window_application = found[1]
            if (self.popup and self.popup.topic=="system_audio"
                    and self.window_application != previous):
                self.popup.rebuild()
        self.jobs.run(lambda: self._resolve_window(target), refreshed, catalogue=True)

    def begin(self):
        if self.phase != "setup" or not self._close_settings(): return
        self._finish_windows()
        self.close_menu()
        self.clear_notice()
        self._finish_guide()
        self.bar.remember_position()
        if self.mode == "camera":
            self.camera_studio()
            return
        self.close_memo()
        if self.mode == "device":
            self.open_menu("device", self.bar.ready)
            return
        mode = self.mode
        if self._prepared_target and mode == self._prepared_target.mode:
            self.capture_chosen(self._prepared_target)
            return
        framed = self._framed_window if mode=="window" else None
        self._forget_window()
        self._token += 1
        token = self._token
        self._set_phase("discovering")
        self.bar.shortcut.hide()
        self.bar.pending(self.t("正在查找录制范围…", "Finding sources…"))
        backend = self.backend
        def enumerate_targets():
            displays = backend.list_displays()
            found = self._resolve_window(framed) if framed else None
            if found:
                return displays, [found[0]], True
            return displays, (backend.list_windows() if mode == "window" else []), False
        def ready(results, error):
            if self._closed or token != self._token or self.phase != "discovering":
                return
            if error:
                self._failed(error)
                return
            self._set_phase("selecting")
            self.bar.hide()
            try:
                if results[2]:
                    # CaptureSetupController.selectSource reuses only an
                    # already-confirmed, still valid target of this source.
                    if self.prefs.get("countdown"):
                        self.selector = Selector(self,mode,results[0],results[1],
                                                 self.capture_chosen,self.cancel_selection)
                        self.selector.show(confirmed=True)
                    self.capture_chosen(framed)
                    return
                self.selector = Selector(self, mode, results[0], results[1], self.capture_chosen, self.cancel_selection)
                self.selector.show()
            except Exception as exc:
                self._failed(exc)
        self.jobs.run(enumerate_targets, ready, catalogue=True)

    def cancel_selection(self):
        if self.selector: self.selector.dispose()
        self.selector = None
        self.target = None
        self._set_phase("idle")
        self.show_bar(self.editor_open)
        self.refresh_window_app()

    def capture_chosen(self, target):
        if self.phase not in ("setup", "studio", "selecting"): return
        if not self._close_settings():
            if self.phase=="selecting": self.cancel_selection()
            return
        self._forget_window()
        self.close_menu()
        if self.selector and not self.selector.highlight:
            self.selector.dispose()
            self.selector = None
        self.target = target
        self._recording_id = str(uuid4())
        self._completed_recording = None
        self._ensure_bar()
        self.bar.shortcut.hide()
        if not self.bar.isVisible():
            self.bar.restore_position()
        countdown = self.prefs.get("countdown") if target.mode != "device" else 0
        if countdown:
            self.deadline = monotonic() + countdown
            self._set_phase("countdown")
            if self.studio:
                self.studio.count(countdown)
            else:
                self.bar.count(countdown)
                self.bar.present(True)
        else:
            self._start_capture()

    def cancel_countdown(self):
        if self.phase != "countdown": return
        self._recording_id = None
        if self.studio:
            self.bar.hide()
            self._set_phase("studio")
            self.studio.recording(False)
            self.studio.present(True)
            self.refresh_devices()
        else:
            self._keep_window()
            self.cancel_selection()

    def skip_countdown(self):
        if self.phase == "countdown":
            self._start_capture()

    def _start_capture(self):
        self._finish_windows()
        if self.selector is not None:
            self.selector.dispose()
            self.selector = None
        self.close_menu()
        self._hide_home()
        self.clear_notice()
        self._stop_requested = False
        self.current_folder = None
        self._take_ownership = None
        self.markers.clear()
        self._set_phase("starting")
        if self.studio and self.memo:
            self.memo.begin_take()
        self.video_preview.close()
        self.audio_preview.close()
        status = self.t("正在检查设备与权限…", "Checking Devices and Permissions…")
        if self.studio:
            self.studio.pending(status)
        else:
            self.bar.pending(status)
            self.bar.present(False)
        self._last_error = ""
        self._review_location = None
        self._hardware_warnings.clear()
        if self.target.mode in ("display", "region"):
            if not self.bar.excluded or (self.memo and not self.memo.excluded):
                self._failed(self.t("Windows 无法排除录制控件。请切换到窗口录制，或关闭屏幕共享后重试。",
                                    "Windows cannot exclude the recorder. Use Window mode or try again after screen sharing."))
                return
        directory, title = self.prefs.folder, self.prefs.title
        target = self.target
        options = self.prefs.capture_options(self.target)
        if self.target.mode in ("display", "region") and any(
                self.prefs.get(k) for k in ("hide_desktop", "hide_taskbar")):
            if not self.can_filter_desktop():
                self._failed(self.t("无法使用桌面录制过滤功能。", "Desktop recording filters are unavailable."))
                return
            options.update(hide_desktop=self.prefs.get("hide_desktop"),
                           hide_taskbar=self.prefs.get("hide_taskbar"))
        def reserved(ticket, error):
            if error:
                self._failed(error, setup_recovery="projectFolder")
                return
            self._take_ownership = ticket
            path = ticket.folder
            self.current_folder = path
            try:
                self.prefs.track_pending(path)
                config = self.backend.CaptureConfig(folder=path, **options)
                self.recorder = self.backend.Recorder(config)
                self.jobs.run(self.recorder.start, self._recording_started)
            except Exception as exc:
                self._failed(exc)
        def reserve():
            name = clean_title(title)
            application = ""
            if not name and target.mode == "window" and target.window_pid:
                try:
                    resolved = self._resolve_window(target)
                    if resolved:
                        application = resolved[1]
                except (OSError, RuntimeError):
                    # Device validation and recording preflight are independent
                    # of the optional application name used by the package.
                    pass
            path = reserve_folder(directory, name or recording_title(target, application))
            return TakeOwnership.reserve(path)

        self.jobs.run(reserve, reserved)

    def live_microphone(self, recorder=None):
        # AppSettingsView's audio switches are defaults for the next take.
        config = getattr(self.recorder if recorder is None else recorder,"config",None)
        return (config.microphone is not None if hasattr(config,"microphone")
                else self.prefs.get("microphone"))

    def _update_overlay(self):
        # CameraPreviewWindowController.visibilityChanged suspends the
        # floating preview only, keeping the independent recording alive.
        config = getattr(self.recorder,"config",None)
        if self.studio or getattr(config,"camera",None) is None:
            return
        if not self.prefs.get("camera_overlay"):
            if self.overlay:
                self.overlay.hide()
                self.overlay.canvas.update_video(None)
            return
        if "camera" in self._hardware_warnings:
            return
        if self.overlay is None:
            self.overlay = FloatingCamera(self)
            self.setup_camera.restore_position(self.overlay)
        else:
            self.overlay.refresh_shape()
        if not self.overlay.isVisible():
            if not self.exclude(self.overlay):
                self._hide("overlay")
                return
            self.overlay.set_status("connecting",self.camera_name or self.t("摄像头","Camera"))
            self.overlay.present(False)
            if not self.overlay.excluded:
                self._hide("overlay")
                return
            # CaptureWindowLevelPolicy puts active controls and the memo
            # above the floating camera, without taking keyboard focus.
            for surface in (self.bar,self.memo):
                if surface and surface.isVisible():
                    surface.raise_()

    def _recording_started(self, _, error):
        if self._closed: return
        if error:
            self._failed(error)
            return
        self.prefs.title = ""
        self._set_phase("recording")
        self.hotkeys.set_live(True)
        if self.studio:
            self.bar.hide()
            self.studio.recording(True)
            self.studio.present(True)
        else:
            self.bar.live()
            self.bar.present(False)
            self.restore_memo()
            self._update_overlay()
        if self.hotkeys.errors:
            self._notify(self.t("快捷键不可用", "Shortcut unavailable"), "  ·  ".join(
                self.hotkeys.shortcut(k)+" "+v for k, v in self.hotkeys.errors.items()))
        elif self.hotkeys.marker_fallback:
            self._notify(self.t("标记快捷键已被占用", "Marker shortcut in use"),
                         self.t("本次使用 ", "Using ") + self.hotkeys.marker_fallback)
        if self._quitting or self._stop_requested:
            self.stop()

    def _step(self):
        if self._closed: return
        if self.popup: self.popup.tick()
        # The camera menu already handed its exact QImage to the floating
        # window. When detached it becomes the sole reader of this session.
        if self.setup_camera.bubble and not self.camera_menu_ready():
            self.setup_camera.tick()
        if self._device_panel and self._device_panel is not self.popup:
            self._device_panel.tick()
        if self.phase == "countdown":
            remain = self.deadline-monotonic()
            if remain <= 0:
                self.skip_countdown()
            elif self.studio:
                self.studio.tick()
                self.studio.count(remain)
            else: self.bar.count(remain)
            return
        if self.studio and self.phase in ("studio", *LIVE):
            self.studio.tick()
        if self.phase not in LIVE or not self.recorder: return
        if self.recorder.error:
            self._last_error = str(self.recorder.error)
            self.stop()
            return
        if self.bar and self.bar.isVisible(): self.bar.refresh_live()
        for warning in getattr(self.recorder,"warnings",()):
            # These two messages are emitted by capture.recording._launch only
            # if an already-running optional device becomes unavailable.
            if warning.startswith("麦克风录制异常。") and "mic" not in self._hardware_warnings:
                self._hardware_warnings.add("mic")
                self._mic_interrupted(warning.partition("。")[2])
            elif warning.startswith("摄像头录制异常。") and "camera" not in self._hardware_warnings:
                self._hardware_warnings.add("camera")
                if self.overlay and self.overlay.isVisible():
                    self.overlay.set_status("disconnected",self.camera_name or self.t("摄像头","Camera"))
        if self.overlay and self.overlay.isVisible() and "camera" not in self._hardware_warnings:
            image = self.recorder.camera_frame()
            if image is not None: self.overlay.frame(image)

    def _mic_interrupted(self, reason):
        from studio.app_dialog import AppDialog, Action
        self._hide("interruption")
        warning = self.t("画面仍在录制。从中断处开始，后续讲话不会录入。",
                         "Video recording continues. Speech after the interruption will not be recorded.")
        box = AppDialog(None,self.t("麦克风录音已中断","Microphone Recording Interrupted"),
                        warning+"\n"+str(reason),[Action("dismiss",self.t("知道了","OK"),"primary")])
        box.setWindowFlags(Qt.WindowType.Tool|Qt.WindowType.WindowStaysOnTopHint|Qt.WindowType.FramelessWindowHint)
        box.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if not self.exclude(box) and self.phase in LIVE:
            box.deleteLater()
            return
        self.interruption = box
        def dismiss(*_):
            if self.interruption is box:
                self._hide("interruption")
        box.finished.connect(dismiss)
        box.show()
        work = screen_for().availableGeometry()
        box.move(work.x()+(work.width()-box.width())//2,work.y()+32)

    def _resume_blocked(self):
        if (self._quitting or self.dialog or self._settings_prompts or
                QApplication.activeModalWidget() or QGuiApplication.modalWindow()):
            return True
        # Only recorder controls verified for the current take can stay up.
        if self.popup and (self.popup.topic not in ("live","recording-quality")
                           or not self.popup.excluded):
            return True
        popup = QApplication.activePopupWidget()
        if popup and popup is not self.popup:
            return True
        owner = self.settings_dialog
        if owner and (not owner.excluded or not _settings_owner_enabled(owner)):
            return True
        for window in QApplication.topLevelWidgets():
            if window is owner or window is self.popup or not window.isVisible():
                continue
            if (isinstance(window,QDialog) or window.windowType() in (
                    Qt.WindowType.Popup,Qt.WindowType.Sheet,Qt.WindowType.ToolTip)
                    or (owner and owner.isAncestorOf(window))):
                return True
        return False

    def _resume_ready(self, take):
        mode = getattr(self.target,"mode",None)
        source = getattr(getattr(take,"config",None),"mode",None)
        if mode not in ("display","region") and source not in ("display","region"):
            return True
        if (mode != source or getattr(take,"state",None)!="paused" or self._resume_blocked()
                or not self._close_settings()):
            return False
        # Closing an embedded page may spin its own confirmation loop. Never
        # resume a different, stopped or still-obstructed recording afterward.
        return (not self.settings_dialog and self.recorder is take and self.phase=="paused"
                and getattr(self.target,"mode",None)==mode and take.config.mode==mode
                and take.state=="paused" and not self._resume_blocked())

    def toggle_pause(self):
        if self.phase not in LIVE or self._changing_pause: return
        self._changing_pause = True
        try:
            take = self.recorder
            if self.phase == "recording":
                take.pause()
                if getattr(take,"state","paused")!="paused": return
                self._set_phase("paused")
            else:
                if not self._resume_ready(take): return
                take.resume()
                if getattr(take,"state","recording")!="recording": return
                self._set_phase("recording")
            if self.studio: self.studio.tick()
            elif self.bar: self.bar.refresh_live()
        except Exception as error:
            self.message(self.t("无法更改录制状态", "Could not change recording state"), str(error))
        finally:
            self._changing_pause = False

    def marker_time(self):
        if (self.phase != "recording" or self.target is None or self.recorder is None or
                getattr(self.recorder, "state", "recording") != "recording"):
            return None
        value = getattr(self.recorder, "elapsed", None)
        return float(value) if isinstance(value, (float,int)) and isfinite(value) and value >= 0 else None

    def add_marker(self):
        # RecordingMarkers.swift uses the active source clock and rejects
        # repeated presses or double clicks closer than 300 ms.
        pos = self.marker_time()
        if pos is None or self.markers and pos-self.markers[-1] < .3:
            return
        self.markers.append(pos)

    def stop(self):
        if self.phase == "starting":
            self._stop_requested = True
            return
        if self.phase not in LIVE or not self.recorder:
            return
        self._set_phase("stopping")
        # Recording may end through an external stop or device failure while
        # the confirmation's nested event loop is still running.
        if self.dialog:
            self.dialog.reject()
        self.hotkeys.set_live(False)
        self.close_menu()
        self.clear_notice()
        self._hide("overlay")
        self._hide("interruption")
        if self.studio and self.memo and (self._discard or self._restart):
            self.memo.abandon_take()
        else:
            self.close_memo()
        status = self.t("正在结束所有录制轨道…", "Finalizing Recording Tracks…")
        if self.studio:
            self.studio._save()
            self.studio.pending(status)
        else:
            self.bar.pending(status)
            self.bar.present(False)
        recorder, ownership = self.recorder, self._take_ownership
        def finish():
            result = recorder.stop()
            return result, ownership.seal_result(result) if ownership else None
        self.jobs.run(finish, self._stopped)

    def _stopped(self, completed, error):
        # A confirmed abandonment returns to the original live setup. Never
        # throw a recoverable output away on a concurrent track failure.
        self._last_error = self._last_error or str(getattr(self.recorder, "error", None) or "")
        abandon = (self._restart or self._discard) and not (error or self._last_error or self._quitting)
        restart = self._restart
        self._restart = self._discard = False
        if not abandon:
            if self.studio:
                self.close_memo()
            self._release_studio()
        self.recorder = None
        if error:
            self._failed(error)
            return
        result, self._take_ownership = completed
        self.result = result
        if self._last_error and self._last_error not in self.result.warnings:
            self.result.warnings.append(self._last_error)
        self.markers = [min(t, self.result.duration) for t in self.markers]
        self.bar.hide()
        if abandon:
            self._recycle_and_continue(restart=restart, live_studio=self.studio)
            return
        self._set_phase("review")
        if self._quitting:
            self.complete("save")
        elif self.prefs.get("open_editor") and not self.editor_open and not result.warnings:
            self.complete("edit")
        else:
            self._show_review()

    def _show_review(self, position=0.):
        from .review import Review
        if not self._check_current_review():
            return
        self._discard_position = 0.
        self._set_phase("review")
        self.bar.hide()
        previous = self.notice.settled_frame() if self.notice and self.notice.completion else None
        self.clear_notice()
        self.review = Review(self, self._available_result(), position)
        self._place_review(self.review)
        self.review.present_completion(True,previous)

    def _place_review(self, window):
        anchor = self._review_location or (self.bar.card().center() if self.bar else None)
        work = screen_for(anchor).availableGeometry()
        corner = self._review_location or QPoint(work.right()-27,work.bottom()-27)
        w,h = window.body.width(),window.body.height()
        window.place(within(corner.x()-w,corner.y()-h,w,h,work))

    def _release_review(self, *, opening_editor=False):
        if self.review:
            rect = self.review.settled_frame()
            self._review_location = QPoint(rect.right()+1,rect.bottom()+1)
            self.review.release()
            if opening_editor:
                window,self.review = self.review,None
                window.dismiss_completion(opening_editor=True)
            else:
                self._hide("review")
            return rect

    def complete(self, action):
        if self.phase != "review" or not self.result or self._handing_off:
            return False
        if not self._check_current_review():
            return False
        if self.review:
            self.review.finish_name()
            self.review.set_playing(False)
        position = self.review.position if self.review else self._discard_position
        editing = action == "edit" and not self._quitting
        self._handing_off = True
        self._set_phase("handoff")
        if self.review:
            self.review.body.setEnabled(False)
        reason = ""
        try:
            self._commit_review_title()
            accepted = self._completed(self._available_result(), list(self.markers), position, editing)
        except Exception as exc:
            accepted, reason = False, str(exc)
        finally:
            self._handing_off = False
        if not accepted:
            self._quitting = False
            self._set_phase("review")
            if self.review and self.review._released:
                self._release_review()
            if not self.review:
                self._show_review(position)
            else:
                self.review.body.setEnabled(True)
                self.review.trash.setEnabled(self.owns_current_take())
            self.message(self.t("未能保存项目", "Could not save project"), reason or
                         self.t("录制文件已经保留，请重试。", "Your recording is intact. Please try again."))
            return False
        folder = Path(self.result.screen).parent.parent
        self._completed_recording = (getattr(self, "_recording_id", None), folder, editing)
        poster = (self.review.poster or self.review.canvas.image) if self.review else None
        previous = self._release_review(opening_editor=editing)
        self._forget_take()
        if self._quitting:
            QTimer.singleShot(0, self.quit_app)
        elif editing:
            self.editor_open = True
            self.hide_bar()
        else:
            self.show_bar(self.editor_open)
            if action == "again":
                QTimer.singleShot(0, self.begin)
            else:
                self._review_strip(self.t("已保存","Saved"),folder.stem+" · "+folder.parent.name,poster,
                                   previous=previous,
                                   action_text=self.t("打开","Open"),action=lambda:self.open_choice(folder))
        return True

    def _commit_review_title(self):
        folder = self.current_folder or self._recovery_source
        if not folder or self._review_title is None:
            return
        title = review_title(self._review_title, folder.stem)
        if title == folder.stem:
            return
        if self.review:
            self.review.release()  # drop open media handles before moving the package
        owner = self._take_ownership or self._recovery_ownership
        if not owner:
            raise FileNotFoundError(folder)
        moved, self.result = owner.rename_review(self.result, title)
        if self._take_ownership:
            self._take_ownership = moved
            self.current_folder = moved.folder
        else:
            self._recovery_ownership = moved
            self._recovery_source = moved.folder
        self._review_title = moved.folder.stem
        self.prefs.finish_pending(folder)
        self.prefs.track_pending(moved.folder)

    def _forget_take(self, *, retry_later=False):
        folder = self.current_folder or self._recovery_source
        if folder:
            self.prefs.finish_pending(folder, retry_later=retry_later)
        self._recovery_source = None
        self._recovery_ownership = None
        self._review_title = None
        self._recording_id = None
        self.target = None
        self._forget_window()
        self.result = self.recorder = None
        self.current_folder = None
        self._take_ownership = None
        self._discard_position = 0.
        self.markers = []
        self._discard = self._restart = False
        self._set_phase("idle")

    def owns_current_take(self):
        return bool(self._take_ownership and self.result and
                    self._take_ownership.eligible(self.current_folder, self.result.screen))

    def _available_result(self):
        if self._take_ownership is None:
            return self.result
        return self._take_ownership.available_result(self.result)

    def _check_current_review(self):
        # A folder can be replaced while the decoder is closed for undo. Do
        # not open its replacement, save into it on exit, or discard it.
        if not self._take_ownership:
            return True
        matches = self._take_ownership.matches(self.current_folder, self.result.screen)
        if matches:
            return True
        folder = self._take_ownership.folder
        self._quitting = False
        self.clear_notice()
        self._release_review()
        self._forget_take(retry_later=matches is None)
        self.show_bar(self.editor_open)
        self.message(self.t("未能保存项目", "Could not save project"), str(folder))
        return False

    def _take_confirmation(self, restart):
        from studio.app_dialog import AppDialog, Action
        t = self.t
        title = (t("停止当前录制并重新开始？","Start a new recording?") if restart else
                 t("将这次录制移到废纸篓？","Move this recording to the Trash?"))
        detail = (t("当前录制将移到废纸篓，随后使用相同设置重新开始。",
                    "The current recording will move to the Trash, then a new recording will start with the same settings.")
                  if restart else t("当前录制和相关素材将移到废纸篓，随后返回录制准备。",
                    "This recording and its media will move to the Trash, then you will return to recording setup."))
        action = t("重新录制","Record Again") if restart else t("移到废纸篓","Move to Trash")
        return AppDialog(self.studio or self.bar,title,detail,[
            Action("cancel",t("取消","Cancel"),"cancel"),Action("confirm",action,"destructive")])

    def request_restart(self):
        if self.phase not in LIVE: return
        recorder = self.recorder
        if self._confirm(True) and self.phase in LIVE and self.recorder is recorder:
            self._restart = True
            self.stop()

    def request_discard(self):
        if self.phase=="review":
            if self.review and self._check_current_review():
                if not self.owns_current_take():
                    self.review.trash.setEnabled(False)
                    return
                self.review.set_playing(False)
                self._schedule_discard()
            return
        if self.phase not in LIVE: return
        recorder = self.recorder
        if self._confirm(False) and self.phase in LIVE and self.recorder is recorder:
            self._discard = True
            self.stop()

    def _review_strip(self,title,detail,poster,*,dimmed=False,previous=None,**kwargs):
        from .review import Notice
        self.clear_notice()
        self.notice = Notice(self,title,detail,completion=True,poster=poster,dimmed=dimmed,**kwargs)
        self._place_review(self.notice)
        self.notice.present_completion(dimmed,previous)

    def _schedule_discard(self):
        position = self.review.position if self.review else 0.
        self._discard_position = position
        poster = (self.review.poster or self.review.canvas.image) if self.review else None
        previous = self._release_review()
        self._set_phase("discard")
        self._review_strip(self.t("已移到废纸篓","Moved to Trash"),review_title(self._review_title,self.current_folder.stem),
                           poster,dimmed=True,previous=previous,action_text=self.t("撤销","Undo"),
                           action=lambda:self._show_review(position),
                           timeout=self._recycle_and_continue,seconds=5)

    def _recycle_and_continue(self, restart=False, *, live_studio=None):
        def retain():
            if live_studio is not None:
                self.close_memo()
                self._release_studio()
            self._show_review(self._discard_position)
            return self.review is not None
        if not self.owns_current_take():
            retain()
            return
        self._set_phase("recycling")
        folder, screen, ownership = self.current_folder, self.result.screen, self._take_ownership
        def recycle():
            if not QFile.supportsMoveToTrash() or not ownership.eligible(folder, screen):
                return False
            moved = QFile.moveToTrash(str(folder))
            return moved[0] if isinstance(moved, tuple) else moved
        def finished(done, error):
            if not done:
                self._quitting = False
                if retain():
                    self.message(self.t("未能移到废纸篓", "Could not move to Trash"), str(error or folder))
                return
            target = self.target
            self._forget_take()
            if self._quitting:
                QTimer.singleShot(0, self.quit_app)
            elif live_studio is not None:
                # Preserve the borrowed camera configuration, editor and
                # manuscript position. Check the selected device again before
                # allowing an automatic restart or enabling the Record button.
                self._set_phase("studio")
                live_studio.recording(False)
                live_studio.reload()
                live_studio._device_retry = target if restart else None
                live_studio.present(True)
            elif restart and target:
                self.show_bar(self.editor_open)
                self.capture_chosen(target)
            else:
                self.show_bar(self.editor_open)
        self.jobs.run(recycle, finished)

    def recover_last(self, browse=False):
        if self.phase not in IDLE: return
        folder = self.prefs.get("last_pending")
        if browse or not folder:
            folder = QFileDialog.getExistingDirectory(self.bar or self.home,
                     self.t("选择中断的录制项目", "Choose an interrupted project"), str(self.prefs.folder))
        if not folder: return
        path = Path(folder)
        if (path/"project.json").is_file():
            # The editor can decline the handoff, or a partially written
            # project may still fail to open. Keep its recovery ticket.
            opened = self.open_choice(path)
            self.prefs.finish_pending(path,retry_later=not opened)
            return
        self._hide_home()
        self._hide_controls()
        self._set_phase("recovering")
        self._ensure_bar().restore_position()
        self.bar.pending(self.t("正在恢复录制…", "Recovering take…"))
        self.bar.present()
        self.current_folder = None
        self._take_ownership = None
        self.markers.clear()
        self._last_error = ""
        def recovered(result, error):
            if error:
                # Leave inaccessible volumes in the queue, but let the next
                # explicitly requested recovery reach the older recording.
                self.prefs.finish_pending(path, retry_later=True)
                self._failed(error)
                return
            self.bar.hide()
            self.result = result
            # An opened project never acquires the deletion rights of a new
            # recording owned by this session.
            self._recovery_source = path
            self._recovery_ownership = TakeOwnership.reserve(path).seal_result(result)
            if self._quitting:
                self._set_phase("idle")
                QTimer.singleShot(0, self.quit_app)
            else:
                self._show_review()
        self.jobs.run(lambda: self.backend.recover_recording(path), recovered)

    def _notify(self, title, detail, **kwargs):
        from .review import Notice
        self.clear_notice()
        self.notice = Notice(self, title, detail, **kwargs)
        if self.bar and self.bar.isVisible():
            area = self.bar.card()
            if self.bar.shortcut.isVisible():
                area = area.united(self.bar.shortcut.card())
            self.notice.dock(area, gap=10, prefer_top=True)
        elif self.studio:
            self.notice.dock(self.studio.card())
        else:
            self.notice.center()
        self.notice.present(False)
        if not self.notice.excluded and self.phase in LIVE:
            self.clear_notice()

    def clear_notice(self, *, animated=False):
        if self.notice:
            self.notice.timer.stop()
            if animated and self.notice.completion:
                window,self.notice = self.notice,None
                window.dismiss_completion()
            else:
                self._hide("notice")

    def _setup_recovery(self, error):
        """RecorderSetupErrorRecovery plus the explicit Windows denial status."""
        message = str(error)
        cause = getattr(error, "__cause__", None)
        folder_error = (self.current_folder and isinstance(cause, OSError)
                        and isinstance(cause.filename, str)
                        and Path(cause.filename).is_relative_to(self.current_folder))
        if (message.startswith(("保存目录不可用", self.t("保存目录不可用","Project Folder Unavailable"),
                               "保存位置空间不足，请选择其他位置。"))
                or folder_error):
            return "projectFolder"
        if message.startswith(("没有摄像头采集权限","Camera access is not allowed.")):
            return "camera"
        if message.startswith(("没有麦克风权限","Microphone access is not allowed.")):
            return "microphone"
        if message.endswith("(0x80070005)"):
            if "无法打开摄像头或外部设备" in message and not (
                    message.startswith("主画面录制异常。") and self.mode=="device"):
                return "camera"
            if "无法打开麦克风" in message and not message.startswith("设备声音录制异常。"):
                return "microphone"
        return None

    def _failed(self, error, *, setup_recovery=None):
        self._recording_id = None
        quitting_before_start = self._quitting and self.phase == "starting"
        if self.phase == "starting" and not self._quitting:
            self._keep_window()
        self.target = None
        if self.phase == "starting" and not setup_recovery:
            setup_recovery = self._setup_recovery(error)
        if self.phase == "starting" and self.current_folder:
            # The backend's start barrier has not released a single sample.
            # Leave the actual files untouched, including any diagnostics.
            self.prefs.finish_pending(self.current_folder)
            self.current_folder = None
            self._take_ownership = None
        self.hotkeys.set_live(False)
        self._token += 1
        self._quitting = self._discard = self._restart = False
        self.recorder = None
        if self.selector: self.selector.dispose()
        self.selector = None
        self._hide("overlay")
        self.close_memo()
        self._release_studio()
        self._set_phase("idle")
        if quitting_before_start:
            QTimer.singleShot(0, self.quit_app)
            return
        self.show_bar(self.editor_open)
        self.refresh_window_app()
        detail = str(error)
        if setup_recovery=="projectFolder" and isinstance(error, OSError):
            detail = self.t("保存目录不可用","Project Folder Unavailable") + "\n" + detail
        elif setup_recovery=="microphone":
            detail = self.t("没有麦克风权限。","Microphone access is not allowed.")
        elif setup_recovery=="camera":
            detail = self.t("没有%@采集权限。","%@ access is not allowed.").replace("%@",self.t("摄像头","Camera"))
        self._last_error = detail
        self.message(self.t("操作未完成", "Could Not Complete"), detail, setup_recovery=setup_recovery)

    def message(self, title, detail, *, setup_recovery=None):
        from studio.app_dialog import AppDialog, Action
        if self.dialog:
            old, self.dialog = self.dialog, None
            old.close()
        owner = next((w for w in (self.review,self.studio,self.bar,self.home) if w and w.isVisible()),None)
        if setup_recovery=="projectFolder":
            actions = [Action("cancel",self.t("取消","Cancel"),"cancel"),
                       Action("default",self.t("使用默认位置","Use Default")),
                       Action("choose",self.t("重新选择文件夹…","Choose Folder…"),"primary")]
        elif setup_recovery in ("camera","microphone"):
            skip = (self.t("暂不使用摄像头","Don't Use Camera") if setup_recovery=="camera" else
                    self.t("暂不使用麦克风","Don't Use Microphone"))
            actions = [Action("cancel",skip,"cancel"),
                       Action("settings",self.t("打开系统设置","Open System Settings"),"primary")]
        else:
            actions = [Action("dismiss",self.t("知道了","OK"),"primary")]
        box = AppDialog(owner,title,str(detail),actions)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,True)
        box.setWindowModality(Qt.WindowModality.ApplicationModal)
        if (not self.exclude(box) and self.phase in LIVE
                and getattr(self.target,"mode",None) in ("display","region")):
            box.deleteLater()
            return
        self.dialog = box
        def done(*args):
            box.deleteLater()
            if self.dialog is not box or self._closed: return
            self.dialog = None
            if setup_recovery=="projectFolder":
                if box.action_id=="default":
                    self.settings.remove("recorder/folder")
                    self.settings.sync()
                elif box.action_id=="choose":
                    self.choose_folder()
            elif setup_recovery in ("camera","microphone"):
                if box.action_id=="cancel":
                    self.set_pref(setup_recovery,False)
                elif box.action_id=="settings":
                    self.privacy_settings("webcam" if setup_recovery=="camera" else "microphone")
        box.finished.connect(done)
        box.open()

    def _confirm(self, restart):
        if self.dialog: return False
        box = self._take_confirmation(restart)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,True)
        if not self.exclude(box) and self.phase in LIVE:
            box.deleteLater()
            return False
        self.dialog = box
        try:
            box.exec()
            return box.action_id=="confirm"
        finally:
            if self.dialog is box: self.dialog = None
            box.deleteLater()

    def shutdown(self):
        if self._closed: return True
        if self._handing_off or not self._close_settings(): return False
        self._quitting = True
        if self.phase in LIVE or self.phase == "starting":
            self.stop()
            return False
        if self.phase in ("stopping", "recycling", "recovering"):
            return False
        if self.phase in ("review", "discard"):
            self.clear_notice()
            self._set_phase("review")
            self.complete("save")
            return False
        self._token += 1
        if self.selector: self.selector.dispose()
        self.selector = None
        self._close_intro()
        self.close_menu()
        self.close_memo()
        self.clear_notice()
        self._release_review()
        self._finish_windows()
        self._hide_controls()
        self._release_studio()
        for item in ("settings_dialog", "dialog", "interruption", "studio", "overlay", "bar", "home"):
            self._hide(item)
        self._end_services()
        return True

    def _end_services(self):
        if self._closed: return
        self._closed = True
        self.hotkeys.close()
        self.tick.stop()
        self.reconfigure.stop()
        self._save_position.stop()
        self.setup_camera.leave()
        self.audio_preview.close()
        self.jobs.close()
        self.settings.sync()
        self._set_phase("closed")
