"""Qt offscreen preferences tests. All clients, network, clipboard and devices are isolated."""

# ruff: noqa: E402
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QDialog, QLabel
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtTest import QTest

from capture.model import CaptureConfig
from recorder import RecorderShell
from recorder.settings import start_updates
from recorder.widgets import Action, Switch
from studio import preference_clients as clients
from studio.preferences import Preferences
from studio.theme import configure


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.session = TemporaryDirectory()
        self.addCleanup(self.session.cleanup)
        self.home = Path(self.session.name).resolve()
        self.data = self.home / "App Data"

    @unittest.skipUnless(sys.platform == "win32", "Windows CLI discovery")
    def test_codex_automatic_desktop_and_explicit_cli(self):
        old = self.home / "codex.cmd"
        old.touch()
        desktop = self.home / "resources" / "codex.exe"
        with patch.dict(os.environ, PATH=str(self.home)), \
                patch.object(clients, "_desktop_codex", return_value=str(desktop)) as installed:
            self.assertEqual(clients.executable("codex"), str(desktop))
            self.assertEqual(clients.executable("codex", str(old)), str(old))
            self.assertEqual(clients.executable("codex", str(self.home / "missing.exe")), "")
            installed.return_value = ""
            self.assertEqual(clients.executable("codex"), str(old))

    def test_mcp_copy_source_and_exe(self):
        entry = json.loads(clients.copy_config(self.data))["mcpServers"]["dogsc"]
        self.assertEqual(Path(entry["args"][0]), ROOT / "bootstrap.py")
        self.assertEqual(entry["args"][1:], ["--mcp", "--data-dir", str(self.data)])
        with patch.object(sys, "frozen", True, create=True):
            self.assertEqual(clients.mcp_entry(self.data)["args"], entry["args"][1:])
        output = clients.copy_config(self.data, instructions=True)
        self.assertIn("app_status", output)
        self.assertIn("无需新建测试项目", output)
        guide = (self.data / "skills/dogsc-editor/SKILL.md").read_text("utf8")
        self.assertIn("project_list", guide)
        self.assertIn("DogSC.exe", guide)
        self.assertNotIn("$HOME/Library/", guide)

    def test_integrations_preserve_unrelated_servers_and_skills(self):
        for target, (name, key, folder) in clients._LOCATIONS.items():
            with self.subTest(client=target):
                path = self.home / name
                path.parent.mkdir(parents=True, exist_ok=True)
                original = {key: {"unrelated": {"command": "example"}}, "saved": True}
                path.write_text(
                    'saved = true\n# keep this comment\n[mcp_servers.unrelated]\ncommand = "example"\n'
                    if target == "codex"
                    else json.dumps(original),
                    "utf8",
                )
                parse = tomllib.loads if target == "codex" else json.loads

                def state(action=None):
                    return clients.integration(
                        target, self.data, action, home=self.home
                    )

                self.assertEqual(state(), "connect")
                self.assertEqual(state(True), "remove")
                self.assertEqual(state(), "remove")
                self.assertEqual(
                    parse(path.read_text("utf8"))[key]["dogsc"],
                    clients.mcp_entry(self.data, target),
                )
                if folder:
                    skills = self.home / folder
                    self.assertTrue((skills / "SKILL.md").is_file())
                    (skills / "SKILL.md").write_text("personal", "utf8")
                    (skills / "other.txt").write_text("mine", "utf8")
                state(False)
                self.assertEqual(parse(path.read_text("utf8")), original)
                if target == "codex":
                    self.assertIn("# keep this comment", path.read_text("utf8"))
                if folder:
                    self.assertEqual(
                        (skills / "SKILL.md").read_text("utf8"), "personal"
                    )
                    self.assertEqual((skills / "other.txt").read_text("utf8"), "mine")
                    self.assertFalse((skills / "Skill-SpeechCut.md").exists())

    def test_malformed_client_config_untouched(self):
        for target, (name, _, _) in clients._LOCATIONS.items():
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"[invalid")
            with self.assertRaises(ValueError):
                clients.integration(target, self.data, True, home=self.home)
            self.assertEqual(path.read_bytes(), b"[invalid")

    def test_client_models_and_versions(self):
        data = "banner\n" + json.dumps(
            {
                "models": [
                    dict(slug="a", visibility="list", priority=10),
                    dict(slug="b", visibility="hidden", priority=1),
                    dict(
                        slug="c",
                        visibility="list",
                        priority=2,
                        display_name="Model C",
                        supported_reasoning_levels=[{"effort": "high"}],
                        default_reasoning_level="high",
                    ),
                ]
            }
        )
        catalog = clients.catalog("codex", data)
        self.assertEqual([m.slug for m in catalog], ["c", "a"])
        self.assertEqual(catalog[0].efforts, ("high",))
        grouped = clients.catalog(
            "agy", "alias  Name\nx  Alpha (High)\ny  Alpha (Medium)\nz\tOther Model\n"
        )
        self.assertEqual(grouped[0].default, "medium")
        self.assertEqual(grouped[0].variants, {"medium": "y", "high": "x"})
        self.assertEqual(grouped[1].slug, "z")
        with (
            patch.object(
                clients, "_run", return_value=SimpleNamespace(stdout="tool v0.9.8")
            ),
            patch.object(clients, "urlopen") as request,
        ):
            request.return_value.__enter__.return_value.read.return_value = (
                b'{"version":"0.10.0"}'
            )
            self.assertEqual(clients.versions("fake.exe", "codex"), ("0.9.8", "0.10.0"))


class PreferencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("requires Qt offscreen")
        configure(ROOT.parent / "dogsc/Resources", "zh", "light")

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(TemporaryDirectory())).resolve()
        self.settings = QSettings(
            str(self.home / "preferences.ini"), QSettings.Format.IniFormat
        )
        self.settings.setFallbacksEnabled(False)
        for key in ("sign_in", "install", "versions", "account", "urlopen", "_run"):
            self.stack.enter_context(
                patch.object(clients, key, side_effect=AssertionError(key))
            )
        self.stack.enter_context(patch.object(clients, "executable", return_value=""))
        self.stack.enter_context(
            patch.object(clients, "integration", return_value="connect")
        )
        self.stack.enter_context(
            patch(
                "recorder.settings.Updates.request",
                side_effect=AssertionError("network"),
            )
        )

    def wait(self, dialog):
        until = monotonic() + 8
        while dialog._jobs and monotonic() < until:
            QTest.qWait(5)
            sleep(0.01)
        self.assertFalse(dialog._jobs)

    def dialog(self, *args, **kwargs):
        dialog = Preferences(None, self.settings, *args, **kwargs)
        dialog.show()
        self.addCleanup(dialog.close)
        self.app.processEvents()
        return dialog

    def shell(self):
        shell = RecorderShell(
            self.settings,
            ROOT.parent / "dogsc/Resources",
            self.home,
            recent=lambda: [],
            open_file=lambda *a: None,
            completed=lambda *a: True,
            quit_app=lambda: None,
            app_settings=lambda *a: None,
            backend=SimpleNamespace(list_microphones=lambda: []),
        )
        self.addCleanup(shell.shutdown)
        shell.show_settings()
        return shell

    def test_native_popup_bounds_and_dismissal(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QMenu
        from recorder.widgets import Action
        shell = self.shell()
        holder = shell.settings_dialog
        shell.backend.list_microphones = lambda: [
            SimpleNamespace(id="null", name="Null Audio Device"),
            SimpleNamespace(id="virtual", name="Apple Virtual Sound Device"),
        ]

        def inspect(key, size, rows):
            button = holder.page.findChild(Action, "settings." + key)
            before = button.value
            seen = []
            def popup():
                menu = self.app.activePopupWidget()
                try:
                    if isinstance(menu, QMenu):
                        items = [menu.actionGeometry(a).height() for a in menu.actions()
                                 if not a.isSeparator()]
                        seen.append((menu.size().toTuple(), items))
                finally:
                    for panel in holder.findChildren(QMenu):
                        panel.close()
            QTimer.singleShot(40, holder, popup)
            button.click()
            self.assertEqual(seen, [(size, [24]*rows)], key)
            self.assertEqual(button.value, before)

        holder.navigate("general")
        inspect("language", (91,82), 3)
        holder.navigate("recording")
        until = monotonic()+5
        while len(holder.microphones.options)<3 and monotonic()<until:
            QTest.qWait(10)
            sleep(.005)
        inspect("microphone-menu", (197,58), 2)
        inspect("camera_shape", (84,82), 3)
        holder.attach_preferences(Preferences(holder, self.settings, None, 0))
        self.wait(holder.manager)
        inspect("export.side", (71,106), 4)
        inspect("cache-mode", (82,285), 11)
        holder.navigate("overview")

    def test_overview_uses_editor_defaults_and_remembers_skimming(self):
        shell = self.shell()
        holder = shell.settings_dialog
        holder.navigate("overview")
        self.assertTrue(holder.findChild(Switch, "settings.edit/snap").isChecked())
        skim = holder.findChild(Switch, "settings.edit/hover")
        self.assertFalse(skim.isChecked())
        skim.click()
        self.assertTrue(self.settings.value("edit/hover", False, type=bool))
        holder.navigate("general")
        holder.navigate("overview")
        self.assertTrue(holder.findChild(Switch, "settings.edit/hover").isChecked())

    def test_cache_inline_custom_and_keyboard(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QMenu
        from recorder.settings import _CacheLimitRow
        shell = self.shell()
        holder = shell.settings_dialog
        manager = Preferences(holder, self.settings, None, 0)
        stats = dict(total=10**6, project=0, others=10**6, free=99*10**9)
        with patch("engine.cache_usage", return_value=stats), patch("engine.clear_cache") as clear:
            holder.attach_preferences(manager)
            self.wait(manager)
            row = holder.page.findChild(_CacheLimitRow)
            self.assertEqual(row.choice.text(), "自动")
            self.assertIn("磁盘可用 99 GB", row.note.text())
            self.assertIn("1 MB", manager.usage.text())
            self.assertTrue(row.clear.isEnabled())
            self.assertEqual(row.clear.accessibleIdentifier(), "settings.exportCache.clear")
            def pick_custom():
                menu = self.app.activePopupWidget()
                if isinstance(menu, QMenu):
                    menu.setActiveAction(menu.actions()[-1])
                    QTest.keyClick(menu, Qt.Key.Key_Return)
            QTimer.singleShot(20, holder, pick_custom)
            row.choice.click()
            self.assertTrue(row.editing)
            self.assertFalse(row.clear.isEnabled())
            self.assertEqual(row.field.text(), "32")
            self.assertEqual(row.field.size().toTuple(), (82, 28))
            self.assertEqual(row.field.accessibleName(), "缓存上限（GB）")
            for invalid in ("", "-1", "0", "65537", "３２", "7.0", "9"*5000):
                row.field.setText(invalid)
                self.assertFalse(row.apply_button.isEnabled())
                QTest.keyClick(row.field, Qt.Key.Key_Return)
                self.assertTrue(row.editing)
                self.assertFalse(row.note.geometry().intersects(row.custom.geometry()))
            self.assertEqual(row.note.text(), "请输入 1 至 65536 的整数")
            QTest.keyClick(row.field, Qt.Key.Key_Escape)
            self.assertFalse(row.editing)
            self.assertIs(holder.manager, manager)
            self.assertTrue(row.clear.isEnabled())
            self.assertFalse(self.settings.contains("cache/limit"))
            row.choose(-1)
            row.field.setText(" 0065536  ")
            self.assertTrue(row.apply_button.isEnabled())
            QTest.keyClick(row.field, Qt.Key.Key_Return)
            self.wait(manager)
            self.assertEqual(row.choice.text(), "65536 GB")
            self.assertEqual(self.settings.value("cache/limit", type=int), 65536)
            self.assertFalse(self.settings.value("cache/automatic", type=bool))
            row.choose(-1)
            self.assertEqual(row.field.text(), "65536")
            row.cancel_button.click()
            row.choose(0)
            self.wait(manager)
            self.assertTrue(self.settings.value("cache/automatic", type=bool))
            self.assertEqual(row.choice.text(), "自动")
            clear.assert_not_called()

    def test_en_custom_limit_reflows_and_recalls_numeric_title(self):
        from recorder.settings import _CacheLimitRow
        self.settings.setValue("ui/language","en")
        self.settings.setValue("cache/limit",45321)
        resources = ROOT.parent / "dogsc/Resources"
        configure(resources, "en", "light")
        self.addCleanup(configure, resources, "zh", "light")
        holder = self.shell().settings_dialog
        manager = Preferences(holder, self.settings, None, 0)
        stats = dict(total=0, project=0, others=0, free=10**12)
        with patch("engine.cache_usage",return_value=stats):
            holder.attach_preferences(manager)
            self.wait(manager)
            row = holder.page.findChild(_CacheLimitRow)
            self.assertEqual(row.choice.text(),"45321 GB")
            self.assertIn("free on disk",row.note.text())
            row.choose(-1)
            self.assertEqual(row.field.text(),"45321")
            row.field.setText("65537")
            self.assertEqual(row.note.text(),"Enter a whole number from 1 to 65536")
            self.assertEqual(row.custom.y()-row.note.geometry().bottom()-1,10)
            self.assertEqual(row.apply_button.text(),"Apply")
            self.assertTrue(row.rect().contains(row.custom.geometry()))
            self.assertTrue(row.rect().contains(row.note.geometry()))
            row.cancel_button.click()
            self.assertEqual(row.choice.text(),"45321 GB")
            self.assertEqual(self.settings.value("cache/limit",type=int),45321)

    def test_cache_reduction_veto_and_failed_usage(self):
        from recorder.settings import _CacheLimitRow
        from studio.app_dialog import AppDialog
        shell = self.shell()
        holder = shell.settings_dialog
        cache = {"_cache":{"root":str(self.home / "segments"), "project_id":"owned"}}
        manager = Preferences(holder, self.settings, cache, 0)
        stats = dict(total=20*2**30, project=18*2**30, others=2*2**30,
                     preview=0, export=18*2**30, free=None)
        with patch("engine.cache_usage", return_value=stats) as usage, patch("engine.clear_cache") as clear:
            holder.attach_preferences(manager)
            self.wait(manager)
            row = holder.page.findChild(_CacheLimitRow)
            decisions = iter(("cancel", "reduce"))
            def decide(dialog):
                self.assertEqual([a.id for a in dialog.actions], ["cancel", "reduce"])
                self.assertEqual(dialog.default_id, "cancel")
                dialog.action_id = next(decisions)
            with patch.object(AppDialog, "exec", decide):
                row.choose(-1)
                row.field.setText("5")
                row.apply_button.click()
                self.assertTrue(row.editing)
                self.assertFalse(self.settings.contains("cache/limit"))
                row.apply_button.click()
                self.wait(manager)
            self.assertFalse(row.editing)
            self.assertEqual(row.choice.text(), "5 GB")
            self.assertEqual(self.settings.value("cache/limit", type=int), 5)
            usage.side_effect = OSError("private mock path")
            manager.show_usage()
            self.assertFalse(row.choice.isEnabled())
            self.wait(manager)
            self.assertTrue(row.choice.isEnabled())
            self.assertFalse(row.clear.isEnabled())
            self.assertEqual(manager.usage.text(), "暂时无法管理缓存")
            clear.assert_not_called()

    def _managed_cache(self, project, owners):
        """Only the UI thread may resolve a live editor's cache configuration."""
        from threading import current_thread
        from app import Host
        from engine.cache_store import Cache
        from recorder.settings import _CacheLimitRow

        class FixtureHost:
            editor = Host.editor
            _settings_cache = Host._settings_cache

        host = FixtureHost()
        ui = current_thread()
        root = str(self.home / "cache/segments")
        def editor(owner):
            def config():
                self.assertIs(current_thread(), ui)
                return {"root":root, "project_id":owner}
            return SimpleNamespace(cache_config=config) if owner else None
        files = {}
        for owner in owners:
            cache = Cache({"_cache":editor(owner).cache_config()})
            file = cache.setup("preview") / ("0-1000000-"+"a"*64+".mp4")
            file.write_bytes(b"synthetic")
            file.with_suffix(".sha256").write_bytes(b"not media")
            files[owner] = file
        host.editor = editor(project)
        holder = self.shell().settings_dialog
        manager = Preferences(holder, self.settings, host._settings_cache()[0], 0)
        manager.cache_source = host._settings_cache
        holder.attach_preferences(manager)
        self.wait(manager)
        row = holder.page.findChild(_CacheLimitRow)
        return host, editor, files, manager, row

    def test_cache_retargets_before_removing_other_projects(self):
        host, editor, files, manager, row = self._managed_cache("one", ("one","two","three"))
        unrelated = files["one"].with_name("owned-by-user.mp4")
        unrelated.write_bytes(b"keep")
        self.assertEqual(row.clear.text(), "清理其他项目")
        host.editor = editor("two")
        row.clear.click()
        self.wait(manager)
        self.assertTrue(all(p.exists() for p in files.values()))
        self.assertEqual(manager.cache["_cache"]["project_id"], "two")
        row.clear.click()
        self.wait(manager)
        self.assertFalse(files["one"].exists())
        self.assertFalse(files["three"].exists())
        self.assertEqual(files["two"].read_bytes(), b"synthetic")
        self.assertTrue(files["two"].with_suffix(".sha256").exists())
        self.assertEqual(unrelated.read_bytes(),b"keep")
        self.assertEqual(manager._usage["others"], 0)
        self.assertFalse(row.clear.isEnabled())
        host.editor = None
        self.assertTrue(manager.refresh_cache_owner())
        self.wait(manager)
        self.assertEqual(row.clear.text(),"清空缓存")
        self.assertTrue(row.clear.isEnabled())
        host.editor = editor("two")
        row.clear.click()
        self.wait(manager)
        self.assertEqual(files["two"].read_bytes(), b"synthetic")
        self.assertEqual(row.clear.text(),"清理其他项目")
        self.assertFalse(row.clear.isEnabled())

    def test_cache_editor_change_cancels_queued_removals(self):
        from threading import Event
        from engine.cache_store import Cache
        host, editor, files, manager, row = self._managed_cache(None, ("one","two","three"))
        first, resume = Event(), Event()
        removed = []
        unlink = Cache._unlink
        def pause_after_one(instance, path):
            ok = unlink(instance, path)
            removed.append(path)
            first.set()
            resume.wait(5)
            return ok
        with patch.object(Cache,"_unlink",pause_after_one):
            row.clear.click()
            try:
                self.assertTrue(first.wait(4))
                self.assertFalse(row.clear.isEnabled())
                self.assertEqual(row.clear.text(), "正在清理")
                selected = next(k for k,p in files.items() if p != removed[0])
                host.editor = editor(selected)
            finally:
                resume.set()
            self.wait(manager)
        self.assertEqual(len(removed), 1)
        self.assertTrue(files[selected].exists())
        self.assertEqual(sum(p.exists() for p in files.values()), 2)
        self.assertEqual(manager.cache["_cache"]["project_id"],selected)
        self.assertFalse(manager.cleared_current)
        self.assertEqual(row.clear.text(),"清理其他项目")

    def test_cache_lower_limit_cannot_apply_to_a_replacement_editor(self):
        from studio.app_dialog import AppDialog
        host, editor, _, manager, row = self._managed_cache("one", ("one","two"))
        manager._usage["project"] = 5*2**30
        def switch(dialog):
            host.editor = editor("two")
            manager.refresh_cache_owner()
            dialog.action_id = "reduce"
        with patch.object(AppDialog,"exec",switch):
            row.choose(1)
        self.wait(manager)
        self.assertFalse(self.settings.contains("cache/limit"))
        self.assertEqual(row.choice.text(),"自动")
        self.assertEqual(manager.cache["_cache"]["project_id"],"two")

    def test_uncommitted_cache_choice_keeps_setup_behind_preferences(self):
        from recorder.selection import Target
        shell = self.shell()
        shell.show_bar()
        holder = shell.settings_dialog
        manager = Preferences(holder, self.settings, None, 0)
        holder.attach_preferences(manager)
        with patch.object(manager, "_confirm_limit", return_value=False) as limit:
            shell.begin()
            shell.camera_studio()
            shell.capture_chosen(Target("display", "sample", "Display"))
            self.assertFalse(shell.shutdown())
            self.assertEqual(limit.call_count, 4)
            self.assertIs(shell.settings_dialog, holder)
            self.assertFalse(manager._closed)
            self.assertEqual(shell.phase, "setup")
            self.assertFalse(shell._quitting)
            self.assertIsNone(shell.selector)
            self.assertIsNone(shell.recorder)
            self.assertIsNone(shell.studio)
            self.assertIsNone(shell.current_folder)
        with patch.object(manager, "_confirm_limit", return_value=True):
            self.assertTrue(shell.shutdown())
        self.assertTrue(manager._closed)
        self.assertIsNone(shell.settings_dialog)

    def test_identity_build_description_and_folder_metrics(self):
        from recorder.widgets import Action
        from app import BUILD_NUMBER, VERSION

        self.addCleanup(self.app.setApplicationVersion, self.app.applicationVersion())
        self.addCleanup(self.app.setProperty, "buildNumber", self.app.property("buildNumber"))
        self.app.setApplicationVersion(VERSION)
        self.app.setProperty("buildNumber", BUILD_NUMBER)
        self.stack.enter_context(patch.object(Path,"home",return_value=self.home))
        media = self.home / "Movies" / "DogSC"
        self.settings.setValue("recorder/folder",str(media / "项目"))
        self.settings.setValue("library/folder",str(media / "素材库"))
        shell = self.shell()
        form = shell.settings_dialog
        for section in ("overview","about"):
            form.navigate(section)
            label = next(l for l in form.page.findChildren(QLabel) if l.text()==f"版本 {VERSION}（{BUILD_NUMBER}）")
            self.assertEqual(label.width(),92 if section=="about" else 86)
            self.assertLess(label.fontMetrics().tightBoundingRect(label.text()).right(),label.width())
        form.navigate("general")
        for key, width in (("folder",161), ("library",174)):
            button = form.page.findChild(Action,"settings."+key)
            self.assertEqual(button.width(),width)
            self.assertTrue(button.text().startswith("~"))
            target = media / ("Long Folder Name " * 6) / "教学素材"
            button.parentWidget().set_path(target)
            self.assertEqual(button.accessibleDescription(),str(target))
            self.assertEqual(button.toolTip(),str(target))
            self.assertIn("…",button.text())
            self.assertTrue(button.text().endswith("教学素材"))
            self.assertLessEqual(button.width(),237)
        shell.set_appearance("language","en")
        form = shell.settings_dialog
        form.navigate("about")
        self.assertIn(f"Version {VERSION} ({BUILD_NUMBER})",[l.text() for l in form.page.findChildren(QLabel)])

    def test_recording_privacy_and_folder(self):
        shell = self.shell()
        form = shell.settings_dialog
        form.navigate("general")
        self.assertEqual(form._library_folder(), self.home / "Library")
        with patch.object(
            QFileDialog, "getExistingDirectory", return_value=str(self.home)
        ) as location:
            form._library()
            self.assertEqual(location.call_args.args[1],"选择素材库位置")
        self.assertEqual(Path(self.settings.value("library/folder")), self.home)
        form.navigate("recording")
        switch = form.findChild(Switch, "settings.keyboard")
        self.assertFalse(switch.isChecked())

        def config(mode):
            opts = shell.prefs.capture_options(
                SimpleNamespace(mode=mode, region=None, target_id="foo")
            )
            return CaptureConfig(folder=self.home, **opts)

        self.assertFalse(config("display").keyboard)
        switch.click()
        self.assertTrue(self.settings.value("recorder/keyboard", False, type=bool))
        for mode in ("display", "window", "region"):
            self.assertTrue(config(mode).keyboard)
        for mode in ("camera", "device"):
            self.assertFalse(config(mode).keyboard)
        switch.click()
        self.assertFalse(config("window").keyboard)

    def test_original_location_errors_keep_last_selected_folder(self):
        from recorder.widgets import Action
        shell = self.shell()
        form = shell.settings_dialog
        form.navigate("general")
        original = shell.prefs.folder
        target = self.home / "not a directory"
        target.write_bytes(b"offline")
        chosen = self.home / "new projects"
        exported = self.home / "new exports"
        with patch.object(QFileDialog,"getExistingDirectory",
                          side_effect=map(str,(target,chosen,target,exported))) as location:
            form._folder()
            self.assertEqual(location.call_args.args[1],"选择项目自动保存位置")
            self.assertEqual(shell.prefs.folder,original)
            self.assertTrue(form._location_note.text().startswith("无法设置项目位置："))
            self.assertFalse(form._location_note.isHidden())
            form._folder()
            self.assertEqual(shell.prefs.folder,chosen)
            self.assertTrue(chosen.is_dir())
            self.assertTrue(form._location_note.isHidden())
            path = form.page.findChild(Action, "settings.folder")
            self.assertEqual(path.accessibleName(), "在文件资源管理器中打开")
            self.assertEqual(path.accessibleDescription(),str(chosen))
            manager = Preferences(form,self.settings,None,0)
            form.attach_preferences(manager)
            self.wait(manager)
            export = manager.entries["export/directory"]
            before = export.text()
            manager._export_directory()
            self.assertEqual(location.call_args.args[1],"选择成片导出位置")
            self.assertEqual(export.text(),before)
            self.assertTrue(form._location_note.text().startswith("无法设置导出位置："))
            manager._export_directory()
            self.assertTrue(form._location_note.isHidden())
            self.assertEqual(Path(export.text()),exported)
            self.assertTrue(exported.is_dir())
        self.assertEqual(target.read_bytes(),b"offline")

    def test_privacy_launch_failure_and_retry(self):
        from recorder.widgets import Action
        shell = self.shell()
        form = shell.settings_dialog
        form.navigate("permissions")
        warning = "未能打开系统设置。请前往「隐私与安全性」手动开启权限。"
        with patch("recorder.shell.QDesktopServices.openUrl",
                   side_effect=[False, True, OSError("mock"), True]) as open_url:
            self.assertFalse(shell.privacy_settings("unknown"))
            open_url.assert_not_called()
            button = form.page.findChild(Action,"settings.privacy.webcam")
            button.click()
            self.assertEqual(form._privacy_note.text(), warning)
            self.assertFalse(form._privacy_note.isHidden())
            self.assertEqual(open_url.call_args.args[0].toString(), "ms-settings:privacy-webcam")
            button.click()
            self.assertTrue(form._privacy_note.isHidden())
            form.close()
            shell.show_home()
            shell.home._privacy()
            home = shell.home
            mic = home.page.findChild(Action,"welcome.microphone")
            before = mic.geometry()
            mic.click()
            self.assertEqual(open_url.call_args.args[0].toString(),"ms-settings:privacy-microphone")
            self.assertEqual(home._privacy_note.text(), warning)
            self.assertEqual(mic.geometry(),before)
            mic.click()
            self.assertEqual(home._privacy_note.text(),"")
            self.assertEqual(open_url.call_count,4)
        self.assertFalse(shell.prefs.get("microphone"))
        self.assertFalse(shell.prefs.get("camera"))
        self.assertIsNone(shell.dialog)

    def test_shared_support_sheet_uses_original_size_and_restores_both_owners(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QWidget
        from recorder.support import _Code
        from recorder.widgets import Action
        from studio.export_ui import _support
        from studio.export_widgets import Sheet

        shell = self.shell()
        form = shell.settings_dialog
        form.navigate("about")
        title = "请原作者喝杯咖啡"
        self.assertIn(title, [w.text() for w in form.findChildren(QLabel) if w.isVisible()])
        export = Sheet(form, "导出", 610)
        export.setFixedHeight(500)
        self.addCleanup(export.close)
        rows = []
        titles = []
        for owner in (form, export):
            owner.show()
            self.app.processEvents()
            def inspect():
                dialog = self.app.activeModalWidget()
                try:
                    text = [w for w in dialog.findChildren(QLabel) if w.text()]
                    titles.append((dialog.windowTitle(), dialog.accessibleName(), text[0].text()))
                    labels = [w.font().pixelSize() for w in text]
                    code = dialog.findChild(_Code)
                    shade = owner.findChild(QWidget, "support.shade")
                    close = dialog.findChild(Action, "settings.close-support")
                    rows.append((dialog.size().toTuple(), labels, code.size().toTuple(), code.image.isNull(),
                                 shade.isVisible(), dialog.grab().toImage().pixelColor(0,0).alpha(),
                                 close.size().toTuple()))
                    if owner is export:
                        close.click()
                    else:
                        QTest.keyClick(dialog, Qt.Key.Key_Escape)
                    rows.append(dialog.isVisible())
                finally:
                    if dialog.isVisible():
                        dialog.reject()
            QTimer.singleShot(30, owner, inspect)
            if owner is export:
                _support(shell, owner)
            else:
                form._support()
            self.app.processEvents()
            self.assertFalse(any(w.isVisible() for w in owner.findChildren(QWidget, "support.shade")))
        self.assertEqual(titles, [(title, title, title)] * 2)
        self.assertEqual(rows, [((392,446), [17,12], (352,352), False, True, 0, (28,28)), False] * 2)

    def test_about_windows_source_above_original(self):
        form = self.shell().settings_dialog
        form.navigate("about")
        self.app.processEvents()
        windows = form.findChild(Action, "settings.windows-source")
        original = form.findChild(Action, "settings.source")
        self.assertLess(windows.mapTo(form, windows.rect().bottomLeft()).y(),
                        original.mapTo(form, original.rect().topLeft()).y())
        with patch("recorder.support.QDesktopServices.openUrl", return_value=True) as opened:
            windows.click()
            original.click()
            self.assertEqual([call.args[0].toString() for call in opened.call_args_list], [
                "https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows",
                "https://github.com/laogou717/dogsc",
            ])

    def test_local_about_no_automatic_requests(self):
        shell = self.shell()
        updates = start_updates(shell)
        form = shell.settings_dialog
        form.navigate("about")
        self.assertFalse(updates.timer.isActive())
        switch = form.findChild(Switch, "settings.updates")
        switch.click()
        self.assertTrue(updates.timer.isActive())
        switch.click()
        self.assertFalse(updates.timer.isActive())
        with patch.object(QDialog, "exec", return_value=0) as modal:
            form._support()
            modal.assert_called_once()
        with patch(
            "recorder.settings.QCoreApplication.applicationVersion",
            return_value="0.4.3",
        ):
            updates.check = SimpleNamespace(
                error=lambda: QNetworkReply.NetworkError.NoError,
                read=lambda n: (
                    b'{"tag_name":"v0.4.4","html_url":"https://example.org/"}'
                ),
                deleteLater=lambda: None,
            )
            updates.finish()
            self.assertEqual(updates.status, "new")
            with patch(
                "recorder.settings.QDesktopServices.openUrl", return_value=True
            ) as opened:
                updates.trigger()
                self.assertEqual(
                    opened.call_args[0][0].toString(),
                    "https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/releases/tag/v0.4.4",
                )
            updates.release({"tag_name": "v0.4.2"})
            self.assertEqual(updates.status, "current")
            with self.assertRaises(ValueError):
                updates.release({"tag_name": "v1/escape"})

    def test_cancel_reset_directory_defaults_preview_and_save(self):
        for k in ("geometry", "split", "stack"):
            self.settings.setValue("window/" + k, "saved")
        w = self.dialog()
        w.reset.click()
        w.reject()
        self.assertFalse(self.settings.contains("window/reset"))
        self.assertTrue(self.settings.contains("window/split"))
        w = self.dialog()
        self.assertEqual(w.entries["export/codec"].currentData(), "h264")
        self.assertEqual(w.entries["export/codec"].count(), 2)
        self.assertEqual(w.entries["export/fps"].currentData(), 60)
        self.assertTrue(w.entries["edit/high"].currentData())
        w.entries["edit/high"].setCurrentIndex(0)
        w.entries["edit/loudness"].setChecked(False)
        w.reset.click()
        with patch.object(
            QFileDialog, "getExistingDirectory", return_value=str(self.home)
        ):
            w._export_directory()
        with patch.object(QApplication, "beep") as beep:
            w.preview.click()
            beep.assert_called_once()
            w.entries["export/sound"].setChecked(False)
            self.assertFalse(w.preview.isEnabled())
        w.accept()
        self.assertEqual(Path(self.settings.value("export/directory")), self.home)
        self.assertTrue(self.settings.value("window/reset", False, type=bool))
        for k in ("geometry", "split", "stack"):
            self.assertFalse(self.settings.contains("window/" + k))
        self.assertFalse(self.settings.value("edit/high", True, type=bool))
        self.assertFalse(self.settings.value("edit/loudness", True, type=bool))
        self.assertEqual(self.settings.value("cache/limit", 0, type=int), 32)
        self.assertTrue(self.settings.value("cache/automatic", False, type=bool))

    def test_cache_presets_custom_and_scopes(self):
        self.settings.setValue("cache/limit", 1100)
        stats = dict(
            total=20 * 2**30,
            project=12 * 2**30,
            others=8 * 2**30,
            preview=0,
            export=12 * 2**30,
        )
        with (
            patch("engine.cache_usage", return_value=stats),
            patch("engine.clear_cache") as clear,
        ):
            context = {
                "_cache": {"root": str(self.home / "cache/segments"), "project_id": "p"}
            }
            w = self.dialog(context, 1)
            self.wait(w)
            self.assertEqual(w.mode.currentData(), -1)
            self.assertEqual(w.limit.value(), 1100)
            self.assertFalse(w._clear["preview"].isEnabled())
            self.assertNotIn("all", w._clear)
            w._clear["others"].click()
            self.wait(w)
            self.assertFalse(w.cleared_current)
            clear.assert_called_once_with(context, scope="others")
            w.mode.setCurrentIndex(w.mode.findData(8))
            with patch.object(w, "_confirm_limit", return_value=False):
                w.accept()
            self.assertTrue(w.isVisible())
            w.mode.setCurrentIndex(w.mode.findData(-1))
            w.limit.setValue(65536)
            w.accept()
            self.assertEqual(self.settings.value("cache/limit", 0, type=int), 65536)
            self.assertFalse(self.settings.value("cache/automatic", True, type=bool))
            other = self.dialog(tab=1)
            self.wait(other)
            other._clear["all"].click()
            self.wait(other)
            self.assertTrue(other.cleared_current)
            clear.assert_called_with(
                {"root": str(self.home / "cache/segments")}, scope="all"
            )

    def test_models_restore_and_do_not_execute_on_open(self):
        self.settings.setValue("ai/provider", "codex")
        self.settings.setValue("ai/path", r"C:\Tools\one.exe")
        self.settings.setValue("ai/model", "existing")
        self.settings.setValue("ai/effort", "medium")
        w = self.dialog(tab=2)
        self.assertEqual(w.model.currentText(), "existing")
        self.assertEqual(w.effort.currentData(), "medium")
        w.provider.setCurrentIndex(w.provider.findData("claude"))
        self.assertEqual(w.model.currentData().slug, "sonnet")
        w.model.setCurrentIndex(w.model.findText("Haiku"))
        w.effort.setCurrentIndex(w.effort.findData("low"))
        w.entries["ai/path"].setText(r"C:\Tools\two.exe")
        w.provider.setCurrentIndex(w.provider.findData("codex"))
        self.assertEqual(w.entries["ai/path"].text(), r"C:\Tools\one.exe")
        w.provider.setCurrentIndex(w.provider.findData("claude"))
        w.accept()
        self.assertEqual(self.settings.value("ai/path"), r"C:\Tools\two.exe")
        self.assertEqual(self.settings.value("ai/model"), "haiku")
        self.assertEqual(self.settings.value("ai/effort"), "low")
        again = self.dialog(tab=2)
        again.provider.setCurrentIndex(again.provider.findData("codex"))
        self.assertEqual(again.model.currentText(), "existing")
        self.assertEqual(again.effort.currentData(), "medium")

    def test_mcp_open_and_copy_never_authorize_or_revoke_manual_setting(self):
        for granted in (None,False,True):
            if granted is None:
                self.settings.remove("ai/mcp")
            else:
                self.settings.setValue("ai/mcp",granted)
            with patch.object(clients,"executable",return_value="cli.exe"), \
                 patch.object(clients,"integration",return_value="remove") as config, \
                 patch.object(clients,"copy_config",return_value="synthetic") as copied, \
                 patch("studio.preferences.QApplication") as qt:
                w=self.dialog(tab=2)
                w.config.click()
                w.instructions.click()
                self.assertEqual(copied.call_count,2)
                self.assertEqual(qt.clipboard().setText.call_count,2)
                self.assertTrue(all(len(call.args)==2 for call in config.call_args_list))
                self.assertNotIn("ai/mcp",w.entries)
                w.accept()
            self.assertEqual(self.settings.contains("ai/mcp"),granted is not None)
            self.assertEqual(self.settings.value("ai/mcp",False,type=bool),bool(granted))
            self.assertFalse(self.settings.contains("ai/mcpClients"))

    def test_mcp_explicit_connect_update_remove_and_failure(self):
        from app import Host
        shell=self.shell()
        holder=shell.settings_dialog
        host=SimpleNamespace(editor=object(),settings=self.settings,data=self.home,bridge=None,
                             application_bridge=None,quitting=False)
        configured={"codex":"update","opencode":"remove"}
        def config(key,data,connect=None):
            if connect is None:
                return configured.get(key,"connect")
            if key=="agy":
                raise OSError("Synthetic failure")
            configured[key]="remove" if connect else "connect"
            return configured[key]
        with patch.object(clients,"executable",return_value="cli.exe"), \
             patch.object(clients,"integration",side_effect=config), \
             patch("studio.assistant.Bridge") as bridge:
            w=Preferences(holder,self.settings,None,2)
            w.mcp_changed=lambda:Host.update_bridge(host)
            holder.attach_preferences(w)
            self.app.processEvents()
            self.assertNotIn("ai/mcp",w.entries)
            self.assertIsNone(holder.page.findChild(Switch,"settings.ai/mcp"))
            self.assertEqual(w.links["codex"].text(),"更新")
            self.assertEqual(w.links["opencode"].text(),"移除")
            self.assertFalse(self.settings.value("ai/mcp",False,type=bool))
            self.assertIsNone(host.bridge)
            def click(key):
                self.assertTrue(w.links[key].isEnabled())
                w.links[key].click()
                self.wait(w)
                self.app.processEvents()
            click("agy")
            self.assertIn("Synthetic failure",w._integration_errors["agy"])
            self.assertFalse(self.settings.value("ai/mcp",False,type=bool))
            bridge.assert_not_called()
            click("codex")
            self.assertTrue(self.settings.value("ai/mcp",False,type=bool))
            self.assertEqual(bridge.call_count,2)
            self.assertEqual(bridge.call_args_list[0].kwargs["scope"],"application")
            bridge.assert_called_with(host.editor,self.home,scope="editor")
            bridge.return_value.editor=host.editor
            bridge.return_value.server.isListening.return_value=True
            self.assertEqual(w.links["codex"].text(),"移除")
            click("claude")
            self.assertEqual(self.settings.value("ai/mcpClients"),["claude","codex"])
            self.assertTrue(holder.page.findChildren(QLabel,"settings.integration.connected"))
            click("codex")
            self.assertTrue(self.settings.value("ai/mcp",False,type=bool))
            self.assertEqual(w.links["codex"].text(),"连接")
            bridge.return_value.close.assert_not_called()
            click("claude")
            self.assertFalse(self.settings.value("ai/mcp",False,type=bool))
            self.assertFalse(self.settings.contains("ai/mcpClients"))
            self.assertEqual(bridge.return_value.close.call_count,2)
            self.assertIsNone(host.application_bridge)
            self.assertIsNone(host.bridge)
            holder.navigate("overview")

    def test_mcp_server_failure_leaves_no_listener(self):
        from PySide6.QtCore import QObject
        from studio.assistant import Bridge
        editor = QObject()
        # The listener and its state-file writer are both isolated doubles.
        for can_listen in (False, True):
            with self.subTest(can_listen=can_listen), \
                 patch("studio.assistant.QLocalServer") as server_type, \
                 patch("studio.assistant.write_json", side_effect=OSError("full")) as write:
                server = server_type.return_value
                server.listen.return_value = can_listen
                server.errorString.return_value = "Unavailable"
                with self.assertRaises(OSError):
                    Bridge(editor, self.home)
                server.close.assert_called_once_with()
                self.assertEqual(write.call_count, int(can_listen))
                server.newConnection.connect.assert_not_called()
                self.assertFalse((self.home / "bridge.json").exists())

    def test_mcp_bridge_reuse_and_failed_connect_can_be_removed(self):
        from app import Host
        shell = self.shell()
        holder = shell.settings_dialog
        host = SimpleNamespace(editor=object(), settings=self.settings, data=self.home, bridge=None,
                               application_bridge=None,quitting=False)
        configured = set()
        def config(key, data, connect=None):
            if connect is not None:
                (configured.add if connect else configured.discard)(key)
            return "remove" if key in configured else "connect"
        with patch.object(clients, "executable", return_value="cli.exe"), \
             patch.object(clients, "integration", side_effect=config), \
             patch("studio.assistant.Bridge", side_effect=OSError("mock pipe")) as factory, \
             patch("app.logging.exception") as log:
            w = Preferences(holder, self.settings, None, 2)
            w.mcp_changed = lambda: Host.update_bridge(host, report_failure=True)
            holder.attach_preferences(w)
            self.app.processEvents()
            w.links["codex"].click()
            self.wait(w)
            self.assertEqual(w.links["codex"].text(), "移除")
            self.assertIn("mock pipe", w._integration_errors["codex"])
            self.assertIsNone(host.bridge)
            Host.update_bridge(host)  # project handoff survives the same failure
            self.assertEqual(log.call_count, 3)
            factory.side_effect = None
            factory.return_value.editor = host.editor
            factory.return_value.server.isListening.return_value = True
            Host.update_bridge(host)
            self.assertIs(host.bridge, factory.return_value)
            Host.update_bridge(host)
            self.assertEqual(factory.call_count, 5)
            host.bridge.close.assert_not_called()
            w.links["codex"].click()
            self.wait(w)
            self.assertEqual(factory.return_value.close.call_count, 2)
            self.assertIsNone(host.application_bridge)
            self.assertIsNone(host.bridge)
            self.assertFalse(self.settings.value("ai/mcp", False, type=bool))
            self.assertFalse(configured)
            holder.navigate("overview")

    def test_mcp_pending_removal_and_previous_manual_disable(self):
        from threading import Event
        closed=Event()
        self.addCleanup(closed.set)
        self.settings.setValue("ai/mcp",True)
        self.settings.setValue("ai/mcpClients",["codex"])
        def config(key,data,connect=None):
            if connect is None:
                return "remove" if key=="codex" else "connect"
            closed.wait(3)
            return "connect"
        calls=[]
        with patch.object(clients,"executable",return_value="cli.exe"), \
             patch.object(clients,"integration",side_effect=config):
            w=self.dialog(tab=2)
            w.mcp_changed=lambda:calls.append(self.settings.value("ai/mcp",type=bool))
            w.links["codex"].click()
            w.accept()
            closed.set()
            self.wait(w)
            self.assertEqual(calls,[False])
            self.settings.setValue("ai/mcpClients",["claude","codex"])
            w=self.dialog(tab=2)
            w.mcp_changed=lambda:calls.append(True)
            w.links["codex"].click()
            self.wait(w)
            self.assertFalse(self.settings.value("ai/mcp",True,type=bool))
            self.assertFalse(self.settings.contains("ai/mcpClients"))
            self.assertEqual(calls,[False])

    def test_assistant_controls_call_only_requested_provider(self):
        models = clients.catalog("agy", "fast  Unified (Medium)\nslow  Unified (High)")
        with (
            patch.object(clients, "executable", return_value="cli.exe"),
            patch.object(clients, "account", return_value=(True, models)) as account,
            patch.object(
                clients,
                "integration",
                side_effect=lambda k, d, c=None: "remove" if c else "connect",
            ) as change,
        ):
            w = self.dialog(tab=2)
            w.provider.setCurrentIndex(w.provider.findData("agy"))
            account.assert_not_called()
            w.accounts["agy"].click()
            self.wait(w)
            account.assert_called_once_with("cli.exe", "agy")
            w.model.setCurrentIndex(1)
            w.effort.setCurrentIndex(w.effort.findData("high"))
            w.links["agy"].click()
            self.wait(w)
            change.assert_called_with("agy", self.home, True)
            self.assertNotIn("ai/mcp",w.entries)
            self.assertTrue(self.settings.value("ai/mcp",False,type=bool))
            w.accept()
            self.assertEqual(self.settings.value("ai/model"), "slow")
            self.assertEqual(self.settings.value("ai/effort"), "high")


if __name__ == "__main__":
    unittest.main(verbosity=2)
