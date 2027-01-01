"""Offscreen AppDelegate menu checks. No real system tray, files or capture."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
import hashlib
import json
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/"tests"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QIcon, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QKeySequenceEdit, QLineEdit
import test_recorder as fixtures
from project_locations import projects, exports, open_folder, prepare_default_export
from recorder import RecorderShell
from recorder.catalog import automatic_title, project_summary, recent_packages, recording_title
from recorder.selection import Target
from recorder.status import StatusItem, status_icon
from recorder.widgets import Action, Switch


class Tray(QObject):
    activated = Signal(object)
    visible = False
    title = ""
    menu = icon = None

    @staticmethod
    def isSystemTrayAvailable():
        return True

    def setToolTip(self, text): self.title = text
    def setContextMenu(self, menu): self.menu = menu
    def setIcon(self, icon): self.icon = icon
    def show(self): self.visible = True
    def hide(self): self.visible = False


def package(parent, name, title="", timeline=None):
    folder = parent/f"{name}.dogscproject"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder/"project.json"
    file.write_text(json.dumps({"title":title,"version":28,"timeline":timeline or {}}),"utf8")
    return file


class StatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = fixtures.setup_app()

    def setUp(self):
        errors=[]
        hook=patch.object(sys,"excepthook",lambda t,e,trace: errors.append((e,trace)))
        hook.start()
        def verify_callbacks():
            hook.stop()
            if errors:
                raise errors[0][0].with_traceback(errors[0][1])
        self.addCleanup(verify_callbacks)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root = patch("project_locations.root", return_value=self.root/"DogSC")
        root.start()
        self.addCleanup(root.stop)
        tray = patch("recorder.status.QSystemTrayIcon", Tray)
        tray.start()
        self.addCleanup(tray.stop)
        self.settings = QSettings(str(self.root/"test.ini"),QSettings.Format.IniFormat)
        for key,value in (("recorder/introduced",True), ("recorder/show_guide",False),
                          ("ui/reduced_motion",True),("ui/theme","light")):
            self.settings.setValue(key,value)
        self.files, self.opened, self.exits = [], [], []
        self.shell = RecorderShell(self.settings, ROOT.parent/"dogsc"/"Resources", projects(),
            recent=lambda:self.files, open_file=self.opened.append, completed=lambda *_:True,
            quit_app=lambda:self.exits.append(True), app_settings=lambda page:None,
            backend=SimpleNamespace(list_microphones=lambda:[]))
        self.host = SimpleNamespace(shell=self.shell, quitting=False, busy=False, switching=False,
                                    project_available=lambda:not self.shell.is_busy(),
                                    icon=QIcon(), editor=None, quit_app=self.shell.quit_app)
        self.item = StatusItem(self.host)
        self.shell.start()
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.item.close()
        if not self.shell._closed:
            self.shell.shutdown()
        fixtures.settle(20)

    def ready(self):
        if not self.item.tray:
            self.item.install()
        else:
            self.item.refresh()
        deadline = monotonic()+3
        while self.item._pending and monotonic()<deadline:
            fixtures.settle(10)
            sleep(.01)
        self.assertFalse(self.item._pending)
        return [action for action in self.item.menu.actions() if not action.isSeparator()]

    def test_status_templates_match_all_original_scales_and_alpha(self):
        # DogMark.menuBarImage from native StatusViews run 52678546313.
        digests = ("d4e124fea0d0433d2cacd6937399d6cda545ac635843843a6bffdec98eff0e28",
                   "b1909472563e542bcec30155137d912f4156ab25cacfcbffdad17dbb57e08ab8",
                   "9945dd05acbdb12031e7bd174f1423fbe1b43df9887168c3e8cdae3bcccecf28",
                   "d1b8bf10a06cc6cf5a45f0c2d6f7dba8c85940639a40cd451533f59fde3d1999")
        for light in (True,False):
            with patch("recorder.status._taskbar_light",return_value=light):
                icon = status_icon(QIcon())
            self.assertEqual(sorted(x.width() for x in icon.availableSizes()),[17,34,51,68])
            for scale, digest in enumerate(digests,1):
                source = ROOT/"recorder"/"viewfinder"/f"status-{scale}x.png"
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),digest)
                original = QImage(str(source))
                shown = icon.pixmap(original.size()).toImage()
                self.assertEqual(shown.size(),original.size())
                for y in range(original.height()):
                    for x in range(original.width()):
                        alpha = original.pixelColor(x,y).alpha()
                        dot = shown.pixelColor(x,y)
                        self.assertEqual(dot.alpha(),alpha)
                        if alpha:
                            self.assertEqual(dot.name(),"#000000" if light else "#ffffff")

    def test_locations_and_original_status_commands(self):
        self.assertEqual(projects(),self.root/"DogSC"/"项目")
        folder = exports(self.settings)
        self.assertEqual(folder, self.root/"DogSC"/"导出")
        self.assertFalse(folder.exists())
        self.assertFalse(projects().exists())
        self.shell.prefs.choose_microphone("test", "Demo & Mic")
        visits=[]
        self.shell.show_library=lambda:visits.append(True)
        items = self.ready()
        self.assertTrue(self.item.tray.visible)
        self.assertEqual(self.item.tray.title, "DogSC")
        self.assertEqual([action.text() for action in items],
                         ["显示DogSC", "项目库", "最近项目", "打开项目文件夹", "打开导出文件夹", "导出完成提示音",
                          "下次录制系统声音", "下次录制麦克风（Demo && Mic）", "设置…\tCtrl+,", "首次使用引导…", "退出DogSC\tCtrl+Q"])
        self.assertEqual(sum(a.isSeparator() for a in self.item.menu.actions()),4)
        self.assertEqual([a.text() for a in self.item.recent.actions()],["暂无最近项目"])
        self.assertFalse(self.item.recent.actions()[0].isEnabled())
        self.assertFalse(folder.exists())
        items[1].trigger()
        self.assertEqual(visits,[True])
        with patch("project_locations.QDesktopServices.openUrl",return_value=True) as opened:
            items[3].trigger()
            items[4].trigger()
            self.assertEqual([Path(call.args[0].toLocalFile()) for call in opened.call_args_list],
                             [projects(),folder])
            self.assertFalse(open_folder("relative-directory"))
            self.assertEqual(opened.call_count,2)
        self.assertTrue(folder.is_dir())
        self.assertTrue(projects().is_dir())
        self.settings.setValue("export/directory",str(self.root/"custom"))
        self.assertEqual(exports(self.settings), self.root/"custom")
        prepare_default_export(exports(self.settings))
        self.assertFalse((self.root/"custom").exists())
        self.shell.set_appearance("language","en")
        items = self.ready()
        self.assertEqual([a.text() for a in items],["Show DogSC", "Project Library", "Recent Projects", "Open Projects Folder",
            "Open Exports Folder", "Export Completion Sound", "Record System Audio Next Time",
            "Record Microphone Next Time (Demo && Mic)", "Settings…\tCtrl+,", "First-Use Guide…", "Quit DogSC\tCtrl+Q"])
        items[-1].trigger()
        self.assertEqual(self.exits,[True])

    def test_automatic_titles_match_sources_and_avoid_window_captions(self):
        stamp = datetime(2026,12,24,17,8,15)
        for mode,name,app,expected in (
            ("display","Monitor 2","","屏幕"), ("region","Monitor 2","","区域"),
            ("window","Private caption","Sample App","Sample App"),
            ("window","Private caption","","窗口"),
            ("camera","Camera/HD%","","Camera-HD-"), ("camera","","","摄像头"),
            ("device","USB stream","","USB stream"), ("device","","","iOS 设备")):
            self.assertEqual(recording_title(Target(mode,"test",name),app,stamp),
                             expected+" · 2026-12-24 17-08-15")
        title = recording_title(Target("camera","test","A"*300),"",stamp)
        self.assertEqual(len(title),90)
        self.assertTrue(title.endswith(" · 2026-12-24 17-08-15"))

    def test_offline_status_summary_and_old_folder_compatibility(self):
        old = package(projects().parent,"录屏-2026-12-01-09-42-18")
        current = package(projects(),"New","Custom name")
        self.files[:] = [old, old.parent, self.root/"invalid.dogscproject", self.root/"raw.mov"]
        self.ready()
        self.assertEqual([a.text() for a in self.item.recent.actions()],
                         ["📄 录屏 12-01 09:42 (未编辑)","🎬 Custom name (已编辑)"])
        self.item.recent.actions()[1].trigger()
        self.assertEqual(self.opened,[current])
        self.assertTrue(old.exists())
        self.assertIn(current, self.shell.recents())
        self.shell.show_bar()
        self.assertEqual(self.shell.bar.shortcut.action.toolTip(),old.parent.stem)
        self.shell.hide_bar()
        for i in range(10):
            package(projects(),str(i))
        self.assertEqual(len(recent_packages(self.files,[projects()])),8)
        auto = {"source":"单个窗口","selectedApplicationName":"Sample","windowName":"unselected"}
        date = datetime(2026,1,2,13,14,15).astimezone()
        header = dict(title=automatic_title(auto,date),version=28,createdAt=date.isoformat(),capture=auto,timeline={})
        current.write_text(json.dumps(header), "utf8")
        self.assertEqual(project_summary(current).title,"Sample · 2026-01-02 13-14-15")
        self.assertFalse(project_summary(current).edited)
        for item in ({"sourceSequence":{"kind":"edited"}},{"zoomClips":[{}]},
                     {"screenMotionClips":[{}]},{"cameraMotionClips":[{}]}):
            current.write_text(json.dumps(dict(header,timeline=item)),"utf8")
            self.assertTrue(project_summary(current).edited)
        current.write_text("not json","utf8")
        self.assertFalse(project_summary(current).edited)

    def test_recording_disables_toggles_and_review_keeps_current_take(self):
        sh=self.shell
        self.files.append(package(projects(),"replay"))
        items=self.ready()
        self.assertEqual([i.isChecked() for i in items[5:8]],[True,True,False])
        sh.show_settings()
        sh.settings_dialog.navigate("recording")
        items=self.ready()
        for action in items[5:8]:
            action.trigger()
        self.assertFalse(self.settings.value("export/sound", True, type=bool))
        self.assertTrue(sh.prefs.get("microphone"))
        self.assertFalse(sh.prefs.get("system_audio"))
        for name in ("system_audio","microphone"):
            field=sh.settings_dialog._page_view.findChild(Switch, "settings."+name)
            self.assertEqual(field.isChecked(),sh.prefs.get(name))
        self.assertIsNone(sh.audio_preview.source)
        sh.settings_dialog.close()
        sh.target=SimpleNamespace(mode="display")
        sh._ensure_bar()
        sh.deadline=monotonic()+5
        try:
            for phase in ("countdown","starting","recording","paused","stopping","review"):
                sh._set_phase(phase)
                if phase=="countdown":
                    sh._step()
                    self.assertEqual(sh.bar.status,"countdown")
                items=self.ready()
                self.assertFalse(any(items[n].isEnabled() for n in (1,6,7,9)))
                self.item._toggle("microphone")
                self.assertTrue(sh.prefs.get("microphone"))
                self.item.recent.actions()[0].trigger()
                self.assertFalse(self.opened)
                if phase=="recording":
                    with patch.object(sh,"exclude",return_value=False):
                        sh.prefs.set("microphone_name", "Synthetic Microphone")
                        self.files.insert(0, package(projects(),"second"))
                        items = self.ready()
                        self.assertFalse(self.item.recent.isEnabled())
                        self.assertEqual(self.item.recent.actions(), [])
                        self.assertNotIn("Synthetic Microphone", items[7].text())
                    self.assertIn("Synthetic Microphone",self.ready()[7].text())
                    self.assertEqual(len(self.item.recent.actions()),2)
        finally:
            sh._set_phase("home")
            sh.target=None

    def test_local_shortcuts_guard_modals_and_restore_editor(self):
        self.ready()
        sh = self.shell
        sh.show_bar()
        QTest.keyClick(sh.bar, Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
        self.assertIsNotNone(sh.settings_dialog)
        sh.settings_dialog.navigate("about")
        sh.settings_dialog.findChild(Action, "settings.guide").click()
        self.assertIsNone(sh.settings_dialog)
        self.assertTrue(sh.home.review)
        self.assertIsNone(sh.bar.guide)
        sh.return_workspace()
        QTest.keyClick(sh.bar, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(sh.home.review)
        self.assertIsNone(sh.bar.guide)
        QTest.keyClick(sh.home,Qt.Key.Key_Return)
        self.assertTrue(sh.home.access)
        self.assertEqual(sh.home.page.findChild(Action,"welcome.record").text(),"重看使用引导")
        QTest.keyClick(sh.home,Qt.Key.Key_Escape)
        sh.return_workspace()
        modal = QDialog()
        edit = QLineEdit(modal)
        modal.setModal(True)
        modal.show()
        fixtures.settle()
        QTest.keyClick(edit, Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
        self.assertIsNone(sh.settings_dialog)
        modal.close()
        capture = QKeySequenceEdit()
        capture.show()
        QTest.keyClick(capture, Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
        self.assertIsNone(sh.settings_dialog)
        capture.close()
        front=[]
        sh.editor_open=True
        sh.editor_front=lambda:front.append(True)
        self.ready()[9].trigger()
        self.assertTrue(sh.home.review)
        sh.return_workspace()
        self.assertEqual(front,[True])
        self.assertFalse(sh.bar.isVisible())
        self.item.close()
        self.assertIsNone(self.item.tray)


if __name__=="__main__":
    unittest.main()
