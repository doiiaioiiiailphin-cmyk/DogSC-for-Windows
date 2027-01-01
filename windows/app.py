"""DogSC for Windows — local, non-destructive recording and editing."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
from pathlib import Path
import sys
from threading import Event
import time
import traceback

from PySide6.QtCore import QObject, QSettings, QTimer, QLocale
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from recorder import RecorderShell
from project_locations import projects
from ui_app_icon import taskbar_image
from studio import jobs, media, storage
from studio.dialogs import Preferences, Progress, alerts, flag, hotkeys
from studio.document import Document, clamp
from studio.editor import Editor
from studio.theme import configure, ink, font, tr

VERSION = "0.4.4"
BUILD_NUMBER = "29"
UPSTREAM = "81b45fb3f5818812ffa73ea0c754b34aabda4469"


def resources_dir():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "Resources"
    return Path(__file__).resolve().parent.parent / "dogsc" / "Resources"


def initial_settings(data):
    data.mkdir(parents=True, exist_ok=True)
    settings = QSettings(str(data / "preferences.ini"), QSettings.Format.IniFormat)
    settings.setFallbacksEnabled(False)
    return settings


class Host(QObject):
    """Own windows and jobs independently of transient Qt activation changes."""

    @property
    def editor(self):
        return self._editor

    @editor.setter
    def editor(self, window):
        # A cache cleanup may outlive the editor that authorized it. The
        # worker only sees this event, never an editor or its Qt properties.
        if hasattr(self, "_editor_changed"):
            if self._editor is window:
                return
            self._editor_changed.set()
        self._editor = window
        self._editor_changed = Event()

    def __init__(self, app, data, recordings=None):
        super().__init__()
        self.app = app
        self.data = Path(data).resolve()
        from studio import recordings as recording_bin

        recording_bin.configure(self.data)
        self.cache_dir = self.data / "cache"
        self.cache_dir.mkdir(exist_ok=True, parents=True)
        self.settings = initial_settings(self.data)
        if self.settings.value("ui/follow_language", False, type=bool):
            self.settings.setValue("ui/language", "zh" if QLocale.system().language() == QLocale.Language.Chinese else "en")
        self.resources = resources_dir()
        self.icon = QIcon(str(self.resources / "AppIconMaster.png"))
        self.app.setProperty("dogsc.originalIcon", self.icon)
        shell = taskbar_image(self.resources)
        self.app.setWindowIcon(QIcon(QPixmap.fromImage(shell)) if not shell.isNull() else self.icon)
        self.app.setQuitOnLastWindowClosed(False)
        self.editor = None
        from studio.projects import Index
        self.index = Index(self)
        self.project_window = self.stage = None
        self.project_restyle = QTimer(self, singleShot=True, interval=150)
        self.project_restyle.timeout.connect(self._refresh_project_windows)
        self.switching = False
        self.return_bar = False
        self.editors = {}
        self.busy = False
        self.quitting = False
        self.quit_wait = QTimer(self, singleShot=True, interval=40)
        self.quit_wait.timeout.connect(self.quit_app)
        self.quit_deadline = 0.
        self.back = "home"
        self.bridge = None
        self.application_bridge = None
        self.server = None
        self.sockets = {}
        self.recordings = Path(recordings or projects())
        configure(
            self.resources,
            self.settings.value("ui/language", "zh"),
            self.settings.value("ui/theme", "system"),
        )
        self.app.setFont(font(12))
        self.app.setProperty("dogsc.reducedMotion",self.settings.value("ui/reduced_motion",False,type=bool))
        self.shell = RecorderShell(
            self.settings,
            self.resources,
            self.recordings,
            recent=self.recent,
            open_file=self.open_file,
            completed=self.completed,
            quit_app=self.quit_app,
            app_settings=self.app_settings,
            show_library=self.show_library,
        )
        self.shell.appearance_changed.connect(self.appearance)
        self.shell.editor_tour = self.replay_editor_tour
        self.shell.editor_front = self.raise_editor
        self.status = None
        from recorder.settings import start_updates
        start_updates(self.shell).can_install = self.ready_for_update
        self.shell.editor_shortcuts = lambda:hotkeys(self.settings)
        self._delete_old_audio()

    def _delete_old_audio(self):
        folder = self.cache_dir / "mix"
        if not folder.is_dir() or folder.resolve().parent != self.cache_dir:
            return
        # Mixdown WAVs can be recreated. Voiceovers and project media never
        # participate in this eviction policy.
        total = 0
        try:
            for p in sorted(folder.glob("*.wav"), key=lambda f: f.stat().st_mtime, reverse=True):
                if len(p.stem) != 64 or not all(c in "0123456789abcdef" for c in p.stem):
                    continue
                total += p.stat().st_size
                if total > 1536 * 1024 * 1024 or p.stat().st_mtime < time.time() - 14 * 86400:
                    p.unlink(missing_ok=True)
        except OSError:
            logging.exception("Mix cache maintenance")

    def instance(self, path=None, library=False):
        name = "DogSC-Windows-" + jobs.fingerprint(str(self.data).casefold())[:24]
        socket = QLocalSocket()
        socket.connectToServer(name)
        if socket.waitForConnected(400):
            socket.write(
                json.dumps({"open": str(path) if path else None, "library":library}, ensure_ascii=False).encode("utf8") + b"\n"
            )
            socket.flush()
            socket.waitForBytesWritten(550)
            socket.disconnectFromServer()
            return False
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._connection)
        if not self.server.listen(name):
            raise OSError(self.server.errorString())
        return True

    def _connection(self):
        while self.server.hasPendingConnections():
            s = self.server.nextPendingConnection()
            self.sockets[s] = bytearray()
            s.readyRead.connect(lambda s=s: self._read_open(s))
            s.disconnected.connect(lambda s=s: self._drop(s))
            self._read_open(s)

    def _drop(self, s):
        self.sockets.pop(s, None)
        s.deleteLater()

    def _read_open(self, s):
        buf = self.sockets.get(s)
        if buf is None:
            return
        buf.extend(s.readAll().data())
        if len(buf) > 32768:
            s.abort()
        elif b"\n" in buf:
            try:
                request = json.loads(bytes(buf).split(b"\n", 1)[0])
                path = request.get("open")
                if path and isinstance(path, str) and Path(path).exists() and not self.shell.is_busy():
                    QTimer.singleShot(0, self, lambda: self.open_file(Path(path)))
                elif request.get("library") is True:
                    self.show_library()
                elif self.project_window:
                    self.project_window.front()
                elif self.editor or self.stage:
                    self.raise_editor()
                elif not self.shell.is_busy():
                    self.shell.show_home()
            except (ValueError, OSError, AttributeError):
                logging.warning("Invalid local open request")
            s.disconnectFromServer()

    def start(self, path=None, bar=False, library=False):
        self.update_bridge()
        if self.status is None:
            from recorder.status import StatusItem
            self.status = StatusItem(self)
            self.status.install()
        if path:
            self.shell.prefs.set("introduced", True)
            self.shell.start()
            self.open_file(path)
        elif bar:
            self.shell.prefs.set("introduced", True)
            self.shell.start()
            self.shell.show_bar()
        elif library:
            self.shell.prefs.set("introduced", True)
            self.shell.start()
            self.show_library()
        else:
            self.shell.start()

    def _get_json(self, key, default):
        try:
            return json.loads(self.settings.value(key, ""))
        except (ValueError, TypeError):
            return default

    def _write_recent(self, entries):
        self.settings.setValue(
            "history/recent", json.dumps([str(p) for p in entries][:10], ensure_ascii=False)
        )
        self.settings.sync()
        if self.status:
            self.status.refresh_recent()

    def recent(self):
        return [Path(p) for p in self._get_json("history/recent", []) if p]

    def remove_recent(self, path):
        if not Path(path).exists():
            self.index.forget(path)
            self.settings.remove("positions/" + jobs.fingerprint(str(path).casefold()))
        self._write_recent([p for p in self.recent() if p != path])

    def remember(self, path):
        self.index.remember(path)
        self._write_recent([path] + [p for p in self.recent() if p != path])

    def _recovery_file(self, source):
        return self.data / "recovery" / (jobs.fingerprint(str(source).casefold()) + ".json")

    def recovery(self, source, doc):
        self.write_recovery(source, doc.data, doc.position)

    def write_recovery(self, source, edit, position):
        file = self._recovery_file(source)
        file.parent.mkdir(exist_ok=True)
        storage.write_json(
            file,
            dict(
                source=str(source),
                edit=edit,
                position=position,
                source_time=source.stat().st_mtime_ns if source.exists() else 0,
            ),
        )

    def forget_recovery(self, source):
        try:
            self._recovery_file(source).unlink(missing_ok=True)
        except OSError:
            logging.exception("Recovery cleanup")

    def _restore_if_needed(self, source, doc):
        file = self._recovery_file(source)
        if not file.is_file():
            return
        try:
            saved = storage._read(file)
            if saved.get("source") != str(source) or file.stat().st_mtime_ns < source.stat().st_mtime_ns:
                return
            from studio.app_dialog import Action, decision
            answer=decision(self.project_window or self.stage or self.editor, "恢复项目", "上次编辑未正常结束，恢复暂存的修改？",
                            [Action("discard","放弃修改","destructive"), Action("recover","恢复","primary")])
            if answer=="recover":
                restored = Document(saved["edit"])
                doc.data = restored.data
                doc.position = clamp(float(saved["position"]), 0.0, doc.duration)
            elif answer=="discard":
                self.forget_recovery(source)
            else:
                return False
        except Exception as exc:
            alerts(self.editor, "恢复失败", exc)

    def raise_editor(self):
        if self.stage:
            self.stage.front()
            return
        if self.editor:
            if self.editor.isMinimized():
                self.editor.showNormal()
            self.editor.show()
            self.editor.raise_()
            self.editor.activateWindow()

    def replay_editor_tour(self):
        guide = getattr(self.editor, "tour", None)
        if guide is None or self.quitting:
            return False
        self.shell.hide_bar()
        self.raise_editor()
        guide.restart()
        return True

    def project_available(self):
        return not (self.busy or self.quitting or self.shell.is_busy() or self.shell.dialog
                    or self.app.activeModalWidget() or getattr(self.editor, "_closing", False)
                    or getattr(getattr(self.editor, "_export_dialog", None), "task", None)
                    or getattr(getattr(self.editor, "voiceover", None), "active", False)
                    or getattr(self.editor, "_manual_save", False))

    def show_library(self, create=False):
        if self.switching or not self.project_available():
            return False
        if not self.project_window:
            from studio.project_library import Library
            self.project_window = Library(self)
            self.return_bar = self.shell.phase == "setup"
            if self.return_bar:
                self.shell.hide_bar()
        if self.editor:
            self.editor.monitor.pause()
            self.capture_position(self.editor)
        self.project_window.front()
        if create and not self.project_window.sheet:
            self.project_window.new_project()
        return True

    def capture_position(self, window):
        if not Path(window.source).is_file():
            return
        self.settings.setValue("positions/" + jobs.fingerprint(str(window.source).casefold()),window.doc.position)
        if Path(window.source).name.casefold()=="project.json":
            self.index.position(Path(window.source), {"edit":window.doc.data}, window.doc.position)

    def return_to_recorder(self):
        if self.project_window:
            self.project_window.front()
        elif self.back == "bar":
            self.shell.show_bar()
        else:
            self.shell.show_home()

    def open_file(self, path=None, position=None, *, reload=False, _switch=False):
        if self.busy or self.quitting or (self.switching and not _switch) or getattr(self.bridge,"confirming",False):
            return False
        if self.project_window and self.project_window.sheet:
            return False
        if not path:
            last = str(self.recordings) if self.project_window else self.settings.value("history/last_folder", str(self.recordings))
            filters = "DogSC (project.json *.dogscproject *.silkyproject)" if self.project_window else media.OPEN_FILTER
            selected, _ = QFileDialog.getOpenFileName(self.project_window or self.stage or self.editor,
                                                      tr("打开项目" if self.project_window else "打开项目…"), last, filters)
            if not selected:
                return False
            path = Path(selected)
        home = self.shell.home if self.shell.phase == "home" and not (self.editor or self.project_window) else None
        if home is not None and not home.isVisible():
            home = None
        self.busy = True
        try:
            source = Path(path).resolve()
            if source.is_dir():
                source = source / "project.json"
            current = self.editor or self.stage
            if not reload and current and source == current.source:
                if position is not None and self.editor:
                    self.editor.monitor.seek(position)
                if self.project_window:
                    self.project_window.close()
                self.shell.hide_bar()
                self.raise_editor()
                return True
            if not source.exists():
                raise FileNotFoundError(str(source))
            if not current:
                self.back = "home" if self.shell.phase in ("home", "intro") else "bar"
            def load_project(progress, cancel):
                data, original, notes=storage.load(source)
                if any(e.get("html_path") and not e.get("path")
                       for items in ("effects", "clips") for e in data.get(items, ())):
                    from motion import prepare_project_motion
                    notes.extend(prepare_project_motion(data,self.resources,self.cache_dir,progress=progress,cancel=cancel))
                return (data,original,notes) if not cancel() else None
            result = (home.run_open(load_project) if home is not None else
                      Progress.run(self.project_window or current, tr("打开项目"), load_project))
            if not result:
                return False
            data, origin, notice = result
            doc = Document(data)
            key = "positions/" + jobs.fingerprint(str(source).casefold())
            last = self.settings.value(key, 0.0, type=float)
            if self.index.details(source).get("identity"):
                last = self.index.position(source, {"edit":data})
            doc.position = clamp(
                position if position is not None else last,
                0.0,
                doc.duration,
            )
            if not data.get("awaiting_first_import") and self._restore_if_needed(source, doc) is False:
                return False
            if self.editor:
                if not self.editor.close():
                    return False
            if self.stage:
                self.stage.close()
            if self.project_window:
                self.project_window.close()
            self.shell.hide_bar()
            self.shell.editor_open = True
            if data.get("awaiting_first_import"):
                from studio.project_widgets import ImportStage
                self.stage = ImportStage(self,doc,origin,source)
            else:
                self.editor = Editor(self, doc, origin, source)
                self.editor.closed.connect(self._editor_closed)
            self.raise_editor()
            if self.editor:
                self.editor.timeline.ensure_visible()
            self.settings.setValue("history/last_folder", str(source.parent))
            self.remember(source)
            self.update_bridge()
            if notice:
                alerts(self.editor, "导入提示", "\n".join(notice[:8]))
            return True
        except Exception as exc:
            logging.exception("Opening project")
            if home is not None and self.shell.home is home and home.isVisible():
                home.failed_open(Path(path), exc)
                return False
            alerts(self.editor, "无法打开项目", exc)
            if not (self.editor or self.stage or self.project_window) and not self.shell.is_busy():
                self.shell.editor_open = False
                self.shell.show_home()
            return False
        finally:
            self.busy = False

    def completed(self, result, markers, position, open_editor):
        # A failed editor handoff must not create a second copy or overwrite a
        # different project on retry. The recorder gives every take a new root.
        project = Path(result.screen).parent.parent / "project.json"
        if project.is_file():
            saved, origin, notes = storage.load(project)
            if origin is None or Path(saved["clips"][0]["path"]) != Path(result.screen):
                raise FileExistsError(str(project))
        else:
            project = storage.capture_project(result, markers, flag(self.settings, "edit/zoom", True),
                loudness=flag(self.settings,"edit/loudness",True), settings=self.settings)
        if position is not None:
            self.settings.setValue(
                "positions/" + jobs.fingerprint(str(project.resolve()).casefold()),float(position)
            )
        self.remember(project)
        if open_editor:
            return self.open_file(project, position)
        return True

    def _editor_closed(self, window):
        self.capture_position(window)
        if self.editor is window:
            self.editor = None
            self.shell.editor_open = False
        window.deleteLater()
        self.update_bridge()
        if not self.busy and not self.quitting and not self.shell.is_busy():
            self.return_to_recorder()

    def home(self):
        self.back = "home"
        if self.editor:
            self.editor.close()
        else:
            self.shell.show_home()

    def toggle_record(self):
        self.shell.toggle_bar(editor_open=self.editor is not None or self.stage is not None)

    def show_settings(self):
        self.shell.show_settings()

    def _settings_cache(self):
        context = {"_cache": self.editor.cache_config()} if self.editor else None
        return context, self._editor_changed.is_set

    def app_settings(self, page="editor"):
        anchor = self.shell.settings_dialog or self.editor
        context, _ = self._settings_cache()
        if self.editor:
            self.editor.background_export.pause()
        dlg = Preferences(anchor, self.settings, context, {"cache": 1, "ai": 2}.get(page, 0))
        dlg.cache_source = self._settings_cache
        dlg.mcp_changed = lambda: self.update_bridge(report_failure=True)
        if dlg.exec():
            if self.editor:
                self.editor.apply_settings()
                if flag(self.settings,"window/reset",False):
                    self.settings.remove("window/reset")
                    self.editor._layout_window()
                if self.editor.library.shelf:
                    self.editor.library.shelf.populate()
                self.editor.background_export.refresh()
                self.editor.cache_check()
            self.update_bridge()
        if self.editor and getattr(dlg,"cleared_current",False):
            self.editor.background_export.disarm()

    def _refresh_project_windows(self):
        if self.quitting:
            return
        for window in (self.stage,self.project_window):
            if not window or window.appearance==(ink.dark,ink.language):
                continue
            if self.busy or self.switching or getattr(window.sheet,"busy",False) or self.app.activeModalWidget():
                self.project_restyle.start()
                return
            window.refresh_appearance()

    def appearance(self):
        self.app.setProperty("dogsc.reducedMotion",self.settings.value("ui/reduced_motion",False,type=bool))
        previous = (ink.dark, ink.language)
        configure(
            self.resources,
            self.settings.value("ui/language", "zh"),
            self.settings.value("ui/theme", "system"),
        )
        if self.project_window or self.stage:
            self._refresh_project_windows()
        if not self.editor:
            return
        if previous == (ink.dark, ink.language):
            self.editor.apply_settings()
            return
        old = self.editor
        self.busy = True
        try:
            old.monitor.pause()
            doc = old.doc
            mode = old.library.section
            page = old.inspector.page
            clipboard = old.clipboard
            history = old.library.history
            old._force = True
            if not old.close():
                old._force=False
                return
            saved_version=old._saved_signature
            self.shell.editor_open = True
            self.editor = Editor(self, doc, old.origin, old.source)
            self.editor._saved_signature=saved_version
            self.editor.closed.connect(self._editor_closed)
            self.editor.library.history = history
            self.editor.clipboard = clipboard
            self.editor.switch(mode)
            self.editor.inspector.show_page(page)
            self.editor.show()
            if doc.dirty:
                self.editor.auto_timer.start(300)
            self.update_bridge()
        finally:
            self.busy = False

    def update_bridge(self, *, report_failure=False):
        active = not self.quitting and flag(self.settings, "ai/mcp", False)
        if self.application_bridge and not active:
            self.application_bridge.close()
            self.application_bridge = None
        if active and not self.application_bridge:
            from studio.assistant import Bridge
            from studio.project_commands import perform
            try:
                self.application_bridge = Bridge(self, self.data, lambda n,p:perform(self,n,p), scope="application")
            except OSError:
                logging.exception("Starting application bridge")
                if report_failure:
                    raise
        enabled = self.editor is not None and active
        if self.bridge:
            if enabled and self.bridge.editor is self.editor and self.bridge.server.isListening():
                return
            self.bridge.close()
            self.bridge = None
        if enabled:
            from studio.assistant import Bridge

            try:
                self.bridge = Bridge(self.editor, self.data, scope="editor")
            except OSError:
                # A local pipe or state-file error must not reject an open project.
                logging.exception("Starting editor bridge")
                if report_failure:
                    raise

    def pending_changes(self):
        return (self.busy or self.switching or getattr(self.bridge, "confirming", False)
                or getattr(self.application_bridge, "confirming", False)
                or getattr(getattr(self.project_window, "sheet", None), "busy", False)
                or getattr(self.editor, "_manual_save", False))

    def ready_for_update(self):
        return not (self.pending_changes() or self.shell.is_busy() or self.quitting
                    or getattr(self.editor, "_export_dialog", None)
                    or getattr(self.editor, "_closing", False))

    def quit_app(self):
        if self.quitting:
            return
        if getattr(getattr(self.editor, "_export_dialog", None), "task", None):
            self.editor.notify(tr("请先完成当前项目的打开、保存或导出操作。"))
            return
        if self.pending_changes():
            now = time.monotonic()
            if not self.quit_deadline:
                self.quit_deadline = now + 8.
            if now < self.quit_deadline:
                self.quit_wait.start()
            else:
                self.quit_deadline = 0.
                if self.editor:
                    self.editor.notify(tr("请先完成当前项目的打开、保存或导出操作。"))
            return
        self.quit_wait.stop()
        self.quit_deadline = 0.
        self.quitting = True
        try:
            if self.editor and not self.editor.close():
                return
            if self.stage and not self.stage.close():
                return
            if self.project_window and not self.project_window.close():
                return
            if not self.shell.shutdown():
                return
            if self.server:
                self.server.close()
            self.update_bridge()
            self.settings.sync()
            self.app.quit()
        finally:
            self.quitting = False


def main():
    parser = argparse.ArgumentParser(prog="DogSC")
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--bar", action="store_true")
    parser.add_argument("--library", action="store_true")
    parser.add_argument("--mcp", action="store_true")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args()
    data = args.data_dir or (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DogSC-Windows")
    if args.mcp:
        from studio.mcp_server import serve

        return serve(data)
    os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DogSC.Windows.043")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("DogSC")
    app.setOrganizationName("DogSC")
    app.setApplicationVersion(VERSION)
    app.setProperty("buildNumber", BUILD_NUMBER)
    app.setStyle("Fusion")
    data.mkdir(parents=True, exist_ok=True)
    log = RotatingFileHandler(data / "dogsc.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf8")
    logging.basicConfig(level=logging.WARNING, handlers=[log], format="%(asctime)s %(levelname)s %(message)s")

    def exception_hook(typ, exc, tb):
        logging.error("Application exception", exc_info=(typ, exc, tb))
        if sys.stderr:
            traceback.print_exception(typ, exc, tb)
        if QApplication.instance() and not app.closingDown():
            alerts(app.activeWindow(), "DogSC", str(exc))

    sys.excepthook = exception_hook
    host = Host(app, data)
    path = args.path.resolve() if args.path else None
    if not host.instance(path, args.library):
        host.shell.shutdown()
        return 0
    QTimer.singleShot(0, lambda: host.start(path, args.bar, args.library))
    try:
        return app.exec()
    finally:
        host.settings.sync()
        jobs.shutdown()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
