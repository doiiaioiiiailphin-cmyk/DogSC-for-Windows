"""DogSC Windows shell appearance exercise using only offscreen synthetic data.

python -B tests/test_recorder_visual.py --visual   # .build/visual/recorder/
"""

# ruff: noqa: E402
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_recorder as tr
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from recorder.widgets import Action
from studio.theme import configure
from studio.preferences import Preferences
from studio import preference_clients as clients
from studio.measurements import ui
from studio.shortcut_sheet import _Caption, _draw_caption

SAVE = "--visual" in sys.argv
if SAVE:
    sys.argv.remove("--visual")


class VisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import BUILD_NUMBER, VERSION
        tr.RecorderTests.setUpClass()
        app = tr.RecorderTests.app
        cls.addClassCleanup(app.setApplicationVersion, app.applicationVersion())
        cls.addClassCleanup(app.setProperty, "buildNumber", app.property("buildNumber"))
        app.setApplicationVersion(VERSION)
        app.setProperty("buildNumber", BUILD_NUMBER)
        if tr.RecorderTests.app.platformName() != "offscreen":
            raise unittest.SkipTest("Offscreen test only")

    def check_shortcut_ink(self, control):
        # The shortcut painter maps its natural advance to the measured
        # original glyph run. Render beyond the control to catch clipped ink.
        width, height = control.measuredPaintWidth(), control.height()
        text = control.text()
        if text in ui()["shortcutLabels"]:
            self.assertEqual([width,height],ui()["shortcutLabels"][text],text)
        else:
            self.assertEqual(height,15)
            self.assertNotRegex(text,"[⌃⌘⌥⇧↩⌫]")
            self.assertGreaterEqual(width,control.fontMetrics().horizontalAdvance(text)-1)
        self.assertEqual(width,control.width(),text)
        self.assertGreaterEqual(control.paintArea().width(),width-2/64,text)
        canvas = QImage(width+12,height+12,QImage.Format.Format_RGBA8888_Premultiplied)
        canvas.fill(0)
        with QPainter(canvas) as painter:
            _draw_caption(painter,control.paintArea().translated(6,6),text)
        alpha = np.frombuffer(canvas.bits(),dtype=np.uint8).reshape(height+12,width+12,4)[:,:,3].copy()
        self.assertGreater(int(alpha[6:6+height,6:6+width].max()),0,text)
        alpha[6:6+height,6:6+width] = 0
        self.assertEqual(int(alpha.max()),0,text)

    def shot(self, name, widget):
        tr.settle(15)
        self.assertTrue(widget.isVisible(), name)
        image = widget.grab()
        self.assertFalse(image.isNull(), name)
        if SAVE:
            self.folder.mkdir(exist_ok=True, parents=True)
            self.assertTrue(image.save(str(self.folder / (name + ".png"))))
        if hasattr(widget, "body"):
            body = widget.body
            if body.height() > self.area.height() or body.width() > self.area.width():
                self.issues.add(f"{name} exceeds work area {body.width()} x {body.height()}")
        for control in (*widget.findChildren(Action), *widget.findChildren(QLabel)):
            if not control.isVisibleTo(widget) or control.window() is not widget or not control.text():
                continue
            text = control.text()
            if isinstance(control,_Caption):
                self.check_shortcut_ink(control)
                continue
            if isinstance(control, QLabel) and not control.wordWrap():
                need = control.fontMetrics().horizontalAdvance(text)
            elif isinstance(control, Action) and not control.detail:
                need = control.sizeHint().width() - control.padding*2
            else:
                continue
            if need > control.width()+2 and len(text) < 80 and "…" not in text and "<" not in text:
                self.notes.add(f"{name} {control.objectName()} {text!r}: {need}>{control.width()}")

    def inspect(self, language, small):
        self.area = QRect(0, 0, 640, 480) if small else QRect(0, 0, 1440, 900)
        self.folder = ROOT/".build"/"visual"/"recorder"/(language+("-small" if small else ""))
        self.issues, self.notes = set(), set()
        fake = SimpleNamespace(availableGeometry=lambda: self.area, geometry=lambda: self.area)
        with ExitStack() as scope:
            for mod in ("widgets", "welcome", "shell", "settings", "studio", "bar", "review", "menus"):
                scope.enter_context(patch(f"recorder.{mod}.screen_for", return_value=fake))
            scope.enter_context(patch.object(clients, "executable", return_value=""))
            scope.enter_context(patch.object(clients, "integration", return_value="connect"))
            fixture = tr.RecorderTests()
            fixture.setUp()
            scope.callback(fixture.tearDown)
            s = fixture.shell
            s.settings.setValue("ui/reduced_motion", True)
            configure(s.resources, language, "light")
            s.set_appearance("language", language)
            self.exercise(fixture)
            if SAVE:
                print(self.folder, *sorted(self.notes), *sorted(self.issues), sep="\n", flush=True)
            self.assertFalse(self.issues)
            self.assertFalse(self.notes)

    def exercise(self, fixture):
        s, shot = fixture.shell, self.shot
        folder = fixture.root / "DogSC"
        folder.mkdir()
        s.prefs.set("folder", str(folder))
        s.theme.reduced = False
        s.replay_intro(s.home)
        s.intro.timer.stop()
        s.intro.seconds = 1.86
        shot("opening", s.intro)
        s.intro.finish()
        s.theme.reduced = True
        shot("home", s.home)
        s._recent = lambda: [Path(n+".dogscproject") for n in ("Sample A", "Sample B")]
        s.home.refresh()
        shot("home-recent", s.home)
        s.show_home(True)
        shot("home-review", s.home)
        s.home._privacy()
        shot("home-privacy", s.home)
        s.show_settings()
        holder = s.settings_dialog
        for key in ("overview", "general", "recording", "shortcuts", "permissions", "about"):
            holder.navigate(key)
            shot("settings-"+key, holder)
            if key == "overview":
                from PySide6.QtWidgets import QWidget
                for section in ("general", "ai", "permissions", "about"):
                    entry = holder.findChild(QWidget,"settings.section."+section)
                    self.assertEqual(entry.toolTip(),holder._titles()[section])
                self.assertTrue(holder.findChild(QWidget,"settings.edit/snap").toolTip())
                self.assertTrue(holder.findChild(QWidget,"settings.edit/high").toolTip())
            bar = holder.scroll.verticalScrollBar()
            if bar.maximum():
                bar.setValue(bar.maximum())
                shot("settings-"+key+"-lower", holder)
            if key == "about":
                def support():
                    dialog = QApplication.activeModalWidget()
                    try:
                        shot("support", dialog)
                    finally:
                        dialog.reject()
                QTimer.singleShot(25,holder,support)
                holder._support()
        for tab in (0, 2):
            manager = Preferences(holder, s.settings, None, tab)
            self.assertTrue(manager._embedded)
            def inside():
                try:
                    key = holder.section
                    shot("settings-"+key, holder)
                    bar = holder.scroll.verticalScrollBar()
                    if bar.maximum():
                        bar.setValue(bar.maximum())
                        shot("settings-"+key+"-lower", holder)
                finally:
                    holder.navigate("overview")
            QTimer.singleShot(50, holder, inside)
            self.assertTrue(manager.exec())
            manager.deleteLater()
        holder.close()
        s.tour()
        fixture.wait(s.bar.guide.isVisible)
        for i in range(3):
            fixture.wait(lambda: not s.bar.guide.entrance.state().value and
                                not s.bar.guide.change.state().value and not s.bar.guide.glide.state().value)
            shot("guide-"+str(i+1), s.bar.guide)
            s.bar.guide.step(1)
        shot("shortcut", s.bar.shortcut)
        for mode in ("camera", "device", "window", "region", "display"):
            s.set_mode(mode)
            shot("bar-"+mode, s.bar)
            if mode in ("window","region"):
                s.begin()
                fixture.phase("selecting")
                panel = s.selector.active
                if mode == "region":
                    QTest.mousePress(panel, Qt.MouseButton.LeftButton, pos=QPoint(85,130))
                    QTest.mouseMove(panel, QPoint(465,400))
                    QTest.mouseRelease(panel, Qt.MouseButton.LeftButton, pos=QPoint(465,400))
                else:
                    QTest.keyClick(panel,Qt.Key.Key_2)
                shot("select-"+mode,panel)
                QTest.keyClick(panel,Qt.Key.Key_Escape)
                fixture.phase("setup")
            if mode == "device":
                s.begin()
                fixture.wait(lambda: s.popup and s.popup.devices)
                shot("device", s.popup)
                s.close_menu()
                s.input_menu(2)
                shot("device-sound", s.popup)
                s.close_menu()
            elif mode == "window":
                s.input_menu(2)
                shot("window-sound", s.popup)
                s.close_menu()
        for i in range(4):
            s.input_menu(i)
            if i < 2:
                fixture.wait(lambda: s.popup and s.popup.devices)
            topic = s.popup.topic
            shot("menu-"+topic, s.popup)
            if i < 2:
                s.set_pref(topic, True)
                s.popup.rebuild()
                tr.settle(110)
                shot("menu-"+topic+"-on", s.popup)
                if topic == "camera":
                    s.popup._toggle_list()
                    shot("menu-camera-list", s.popup)
                    s.popup.select_device(0)
                    s.popup._toggle_resolution()
                    shot("menu-camera-resolution", s.popup)
                    s.popup._toggle_resolution()
                    beauty = s.popup.findChild(Action,"menu.beauty-toggle")
                    beauty.click()
                    self.assertEqual((s.prefs.get("beauty"),s.prefs.get("whitening")),(25,10))
                    shot("menu-camera-beauty", s.popup)
                    s.set_pref("beauty",85)
                    s.set_beauty(False)
                    s.set_beauty(True)
                    self.assertEqual(s.prefs.get("beauty"),85)
                    s.set_beauty(False)
                s.set_pref(topic, False)
            if i == 3:
                s.popup.navigate("file")
                shot("menu-file", s.popup)
                s.popup._expand()
                shot("menu-file-more", s.popup)
            s.close_menu()
        s.toggle_memo()
        self.assertTrue(s.memo)
        script = ("First line.\nSecond line.\nThird line.\nFourth line."
                  if s.theme.language == "en" else "第一行 🌤。\n第二行。\n第三行。\n第四行。")
        s.memo.editor.setPlainText(script)
        shot("memo", s.memo)
        s.toggle_memo()
        s.camera_studio()
        fixture.wait(lambda: s.studio.ready)
        shot("camera-studio", s.studio)
        s.studio.options.click()
        shot("camera-studio-options", s.popup)
        s.popup.findChild(Action,"menu.beauty-toggle").click()
        shot("camera-studio-beauty", s.popup)
        s.set_beauty(False)
        s.close_menu()
        if not s.memo:
            s.toggle_memo()
        memo = s.memo
        memo.begin_editing()
        self.assertEqual(memo.editor.toPlainText(), script)
        cursor = memo.editor.textCursor()
        offset = len((script.split("\n")[0]+"\n").encode("utf-16-le"))//2
        cursor.setPosition(offset)
        memo.editor.setTextCursor(cursor)
        shot("prompt-edit", memo)
        memo.finish_editing(True)
        fixture.wait(lambda: memo.lines)
        self.assertEqual(memo.offset, offset)
        shot("prompt-read", memo)
        memo.step(1)
        self.assertGreater(memo.offset, offset)
        memo.step(-1)
        self.assertEqual(memo.offset, offset)
        s.toggle_memo()
        s.set_pref("countdown", 3)
        s.studio.record.click()
        fixture.phase("countdown")
        self.assertFalse(s.bar.isVisible())
        shot("camera-countdown", s.studio)
        s.studio.cancel.click()
        fixture.phase("studio")
        s.studio.record.click()
        fixture.phase("countdown")
        s.studio.countdown.click()
        fixture.phase("recording")
        shot("camera-live", s.studio)
        s.studio.pause.click()
        fixture.phase("paused")
        shot("camera-paused", s.studio)
        with patch.object(s, "_confirm", return_value=False):
            s.studio.restart.click()
            s.studio.discard.click()
            self.assertEqual(s.phase, "paused")
        s.studio.record.click()
        fixture.phase("review")
        self.assertTrue(s.complete("save"))
        s.set_mode("display")
        s.set_pref("countdown", 3)
        s.prefs.title = "DogSC"
        s.begin()
        fixture.phase("selecting")
        shot("select-display",s.selector.active)
        QTest.keyClick(s.selector.active, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
        fixture.phase("countdown")
        shot("countdown", s.bar)
        QTest.keyClick(s.bar, Qt.Key.Key_Return)
        fixture.phase("recording")
        shot("recording", s.bar)
        s.toggle_pause()
        fixture.phase("paused")
        shot("paused", s.bar)
        s.live_menu()
        shot("live-menu", s.popup)
        s.close_menu()
        s.bar.toggle_compact()
        fixture.wait(lambda: s.bar.body.width() == 162)
        shot("compact", s.bar)
        s.stop()
        fixture.phase("review")
        fixture.wait(lambda: s.review.canvas.image is not None)
        shot("review", s.review)
        s.complete("save")

    def test_take_feedback_keeps_separate_glyph_and_plate_opacity(self):
        from recorder.paint import take_key
        for dark, paper, pressed in [(False, 0xffffffff, (200,217,241)), (True, 0xff141414, (41,64,92))]:
            for preview, stop in [(False, False), (True, False), (False, True)]:
                image = QImage(88, 88, QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(paper)
                with QPainter(image) as painter:
                    painter.scale(2, 2)
                    painter.setOpacity(.62)
                    take_key(painter, 22, 22, stopping=stop, preview=preview, dark=dark)
                center = image.pixelColor(44,44).getRgb()[:3]
                with self.subTest(dark=dark, preview=preview, stop=stop):
                    for got, expected in zip(center, pressed):
                        self.assertAlmostEqual(got, expected, delta=3)
                    self.assertEqual(image.pixel(0,0), paper)

    def test_zh(self):
        self.inspect("zh", False)

    def test_en(self):
        self.inspect("en", False)

    def test_zh_small(self):
        self.inspect("zh", True)

    def test_en_small(self):
        self.inspect("en", True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
