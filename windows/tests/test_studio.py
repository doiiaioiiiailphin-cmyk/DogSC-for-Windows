"""Exercise real widgets, the PyAV pipeline and the project handoff."""

from __future__ import annotations
import json
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")
from PySide6.QtWidgets import QApplication, QLineEdit
from PySide6.QtCore import Qt, QPoint, QTimer, QEventLoop
from PySide6.QtTest import QTest
import av
import numpy as np

from app import Host
from studio.storage import load, save
from studio.dialogs import ExportDialog
from studio.inspector import PAGES
from studio.theme import ink
from capture import CaptureResult
from test_storage import make_video

app = QApplication.instance() or QApplication([])
app.setStyle("Fusion")


def until(predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if predicate():
            return True
        loop = QEventLoop()
        QTimer.singleShot(15, loop.quit)
        loop.exec()
    return False


def project(root):
    folder = Path(root) / "录制测试.dogscproject"
    (folder / "media").mkdir(parents=True)
    (folder / "events").mkdir()
    path = folder / "media" / "screen-0001.mp4"
    make_video(path, 640, 360, 5, 30)
    sound = folder / "media" / "system.wav"
    with wave.open(str(sound), "wb") as f:
        f.setnchannels(1)
        f.setframerate(48000)
        f.setsampwidth(2)
        x = np.arange(5 * 48000) / 48000
        f.writeframes(np.int16(950 * np.sin(x * 2 * np.pi * 375)).tobytes())
    track = folder / "events" / "pointer.jsonl"
    rows = [
        dict(
            time=i / 30,
            location=dict(x=i / 200 + 0.1, y=0.4),
            kind="leftClick" if i in (10, 30, 99) else "move",
            modifiers=[],
            cursorAssetID="system.arrow",
        )
        for i in range(150)
    ]
    track.write_text("\n".join(json.dumps(e) for e in rows), encoding="utf8")
    return CaptureResult(path, 5, 640, 360, 30, pointer=track, system_audio=sound)


class Studio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.result = project(cls.base)
        cls.host = Host(app, cls.base / "prefs", cls.base / "takes")
        cls.host.settings.setValue("recorder/introduced", True)
        cls.host.settings.setValue("recorder/show_guide", False)
        cls.host.settings.setValue("onboarding.tour.editor.completed",True)
        cls.host.settings.setValue("onboarding.editor.exportPreferences.v1.seen",True)
        cls.host.settings.setValue("ui/theme", "light")
        cls.host.settings.setValue("edit/autosave", False)
        cls.host.settings.setValue("cache/limit", 1)
        cls.host.start()
        cls.host.completed(cls.result, [0.4, 3.1], 0.4, True)
        cls.editor = cls.host.editor
        assert cls.editor
        cls.editor.monitor.output.setMuted(True)
        cls.file = cls.editor.origin

    @classmethod
    def tearDownClass(cls):
        cls.host.editor._force = True
        cls.host.quit_app()
        QTest.qWait(300)
        cls.tmp.cleanup()

    def setUp(self):
        self.w = self.host.editor
        self.doc = self.w.doc
        self.w.monitor.pause()
        self.w.setFocus()
        QApplication.processEvents()

    def test_00_taskbar_icon_preserves_artwork(self):
        from PySide6.QtGui import QImage
        from ui_app_icon import taskbar_image

        master = QImage(str(self.host.resources / "AppIconMaster.png"))
        shell = taskbar_image(self.host.resources)
        self.assertEqual(shell, master.copy(98, 98, 828, 828))
        self.assertEqual(shell.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(app.property("dogsc.originalIcon").cacheKey(), self.host.icon.cacheKey())
        self.assertEqual(self.w.windowIcon().cacheKey(), app.windowIcon().cacheKey())
        for side in (16, 20, 24, 32, 40, 48, 64):
            with self.subTest(side=side):
                small = self.w.windowIcon().pixmap(side, side).toImage()
                self.assertEqual(small.size().toTuple(), (side, side))
                centre = side // 2
                for x, y in ((0, centre), (side-1, centre), (centre, 0), (centre, side-1)):
                    self.assertGreaterEqual(small.pixelColor(x, y).alpha(), 128)
                original = self.host.icon.pixmap(side, side).toImage()
                self.assertLess(original.pixelColor(0, centre).alpha(), 128)

    def test_01_handoff(self):
        self.assertEqual(self.host.recent()[0], self.file)
        self.assertEqual(self.doc.position, 0.4)
        # These three clicks are separated by uninterrupted motion at 30 fps.
        # AutoZoomPlanner.swift:310–385,434–474 extends the first hold and
        # joins touching automatic envelopes through the end of the recording.
        shot, = self.doc.data["effects"]
        self.assertEqual(shot["type"],"zoom")
        self.assertTrue(shot["automatic"])
        self.assertAlmostEqual(shot["start"],0.)
        self.assertAlmostEqual(shot["duration"],5.)
        self.assertAlmostEqual(shot["x"],.2)
        self.assertAlmostEqual(shot["y"],.4)
        self.assertEqual(len(self.doc.data["markers"]), 2)
        self.assertTrue(until(lambda: not self.w.monitor.canvas.frame.isNull()))
        self.assertTrue(until(lambda: not self.w.monitor.player.source().isEmpty()))
        self.w.monitor.play()
        self.assertTrue(until(lambda: self.doc.position > 0.7))
        self.w.monitor.pause()
        self.w.monitor.seek(1.5)
        self.assertAlmostEqual(self.doc.position, 1.5)
        self.w.monitor.step(1)
        self.assertAlmostEqual(self.doc.position, 1.5 + 1 / 30)

    def test_02_keyboard_edit(self):
        w, d = self.w, self.doc
        w.monitor.seek(1.2)
        QTest.keyClick(w, Qt.Key.Key_S)
        w.monitor.seek(2.2)
        QTest.keyClick(w, Qt.Key.Key_S)
        self.assertEqual(len(d.data["clips"]), 3)
        d.choose(d.data["clips"][1])
        w.changed_selection()
        QTest.keyClick(w, Qt.Key.Key_D)
        self.assertAlmostEqual(d.duration, 4.0)
        QTest.keyClick(w, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertAlmostEqual(d.duration, 5.0)
        QTest.keyClick(
            w, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        )
        self.assertAlmostEqual(d.duration, 4.0)
        w.invoke("undo")
        w.invoke("undo")
        w.invoke("undo")
        self.assertEqual(len(d.data["clips"]), 1)
        w.invoke("freeze")
        self.assertAlmostEqual(d.duration, 7.0)
        w.invoke("undo")
        self.assertAlmostEqual(d.duration, 5.0)

    def test_03_inspector(self):
        w, d = self.w, self.doc
        w.monitor.seek(0.95)
        w.invoke("subtitle")
        field = w.inspector.inputs["text"]
        self.assertIsInstance(field, QLineEdit)
        field.setFocus()
        field.selectAll()
        before = d.selected()[0]["text"]
        QTest.keyClicks(field, "s d b q ")
        self.assertEqual(len(d.data["clips"]), 1)
        self.assertEqual(d.selected()[0]["text"], before)
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual(d.selected()[0]["text"], "s d b q ")
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, "Trail")
        second = w.inspector.inputs["second"]
        second.setFocus()
        self.assertEqual(d.selected()[0]["text"], "Trail")
        QTest.keyClicks(second, "Caption")
        QTest.keyClick(second, Qt.Key.Key_Return)
        self.assertEqual(d.selected()[0]["second"], "Caption")
        self.assertEqual(w.library.cues.count(), 1)
        for page in PAGES:
            w.inspector.show_page(page)
            app.processEvents()
            self.assertGreater(w.inspector.content.height(), 120)
        w.inspector.show_page("canvas")
        self.assertIn("pattern_scale",w.inspector.inputs)
        self.assertNotIn("padding",w.inspector.inputs)
        w.inspector.home()
        w.inspector.show_page("layout")
        self.assertEqual(w.inspector.page,"home")
        w.inspector.inputs["padding"].setValue(54)
        self.assertAlmostEqual(d.data["style"]["padding"], 5.)
        w.invoke("undo")
        self.assertNotIn("padding", d.data["style"])
        w.invoke("redo")

    def test_04_crop(self):
        w, d = self.w, self.doc
        w.monitor.seek(0.2)
        w.invoke("crop")
        self.assertTrue(until(lambda: w.monitor.canvas.crop is not None))
        w.monitor.canvas.crop = [0.05, 0.1, 0.85, 0.8]
        QTest.keyClick(w, Qt.Key.Key_Return)
        self.assertEqual(d.data["clips"][0]["crop"], [0.05, 0.1, 0.85, 0.8])
        w.invoke("undo")
        self.assertEqual(d.data["clips"][0]["crop"], [0.0, 0.0, 1.0, 1.0])

    def test_05_timeline(self):
        w, d = self.w, self.doc
        tl = w.timeline
        tl.fit()
        tl.repaint()
        app.processEvents()
        start = d.position
        x = int(tl.x(2.1))
        QTest.mouseMove(tl, QPoint(x, 16))
        self.assertEqual(d.position, start)
        QTest.mouseClick(tl, Qt.MouseButton.LeftButton, pos=QPoint(x, 10))
        self.assertAlmostEqual(d.position, 2.1, delta=0.02)
        old_x = tl.x(d.position)
        tl.set_zoom(3.0)
        self.assertAlmostEqual(tl.x(d.position), old_x, delta=1.0)
        tl.fit()
        w.invoke("cut")
        app.processEvents()
        rect, _ = next((r, e) for r, e in tl.slots if "speed" in e and "type" not in e)
        QTest.mouseClick(tl, Qt.MouseButton.LeftButton, pos=QPoint(int(tl.x(2.4)), int(rect.center().y())))
        self.assertEqual(len(d.data["clips"]), 2)
        w.invoke("select")
        w.invoke("undo")
        w.invoke("wave")
        app.processEvents()
        self.assertTrue(tl.show_wave)
        w.invoke("thumb")

    def test_06_export(self):
        w = self.w
        dest = self.base / "test film.mp4"
        dialog = ExportDialog(w, w.render_doc(), self.host.settings, (0.12, 1.12))
        dialog.target.setText(str(dest))
        dialog.show()
        QTest.mouseClick(dialog.go, Qt.MouseButton.LeftButton)
        self.assertTrue(until(lambda: dialog.task is None, 30))
        self.assertEqual(dialog.out, dest, dialog.feedback.text())
        with av.open(str(dest)) as f:
            self.assertEqual(len(f.streams.audio), 1)
            self.assertEqual(len(f.streams.video), 1)
            # EditorExportPreferences.swift + ExportSettings initial defaults.
            self.assertEqual(f.streams.video[0].codec_context.codec.id,av.Codec("h264","r").id)
            self.assertEqual(f.streams.video[0].average_rate,60)
            self.assertEqual(len(list(f.decode(video=0))),60)
        dialog.reject()
        self.assertTrue(w.save_project())
        self.assertEqual(load(self.file)[0], w.doc.data)
        self.assertFalse(w.doc.dirty)

    def test_07_cache(self):
        from studio.timeline_menu import _preview
        w = self.w
        w.cache_check()
        self.assertTrue(until(lambda: w._cache_task is None))
        w.invoke("prepare_all")
        self.assertTrue(w.timeline.cache_inflight)
        self.assertEqual(_preview(w,w.doc.data["clips"])[0][0],"取消预渲染")
        self.assertTrue(
            until(lambda: w._preparing is None and bool(w.timeline.cache_ranges), 35),
            (w.timeline.cache_inflight, w.toast.text(), w.timeline.cache_ranges),
        )
        self.assertTrue(w.timeline.cache_ranges)
        self.assertFalse(w.timeline.cache_inflight)
        self.assertIsNone(w.timeline.cache_writing)
        self.assertEqual(_preview(w,w.doc.data["clips"])[0][0],"清除预渲染")
        w.monitor.set_quality(False)
        self.assertTrue(w.timeline.cache_ranges)
        w.monitor.seek(0.3)
        w.monitor.play()
        QTest.qWait(260)
        w.monitor.pause()
        self.assertFalse(w.monitor.canvas.message)
        w.doc.choose(w.doc.data["clips"][0])
        w.invoke("clear_preview")
        self.assertTrue(until(lambda: not w.timeline.cache_ranges))
        w.invoke("prepare_all")
        _preview(w,w.doc.data["clips"])[0][1]()
        self.assertFalse(w.timeline.cache_inflight)
        self.assertIsNone(w._preparing)
        self.assertIsNone(w.timeline.cache_writing)
        self.assertTrue(until(lambda:w._preparing is None and w._cache_task is None))

    def test_07_monitor_width_and_quality_menu(self):
        m=self.w.monitor
        old_size,old_quality,old_compression=m.size(),m.high,m._compression
        try:
            m.set_compression(0)
            for width in (480,479,452,451,438,437,390,389,376,480):
                m.resize(width+44,455)
                m._layout_stage()
                self.assertEqual(not m.duration_label.isHidden(),width>=438)
                self.assertEqual(not m.volume.isHidden(),width>=390)
                self.assertEqual(not m.quality.isHidden(),width>=480)
                self.assertEqual(not m.compact_quality.isHidden(),width<480)
                self.assertEqual(not m.rules[3].isHidden(),width>=452)
                self.assertLess(m.grid_btn.geometry().right(),m.rate_btn.x())
            m.resize(420,455)
            m._layout_stage()
            m.set_quality(True)
            self.assertEqual(m.compact_quality.text(),"原画")
            pop=m.compact_quality.open_menu()
            self.assertEqual([b.selected for b in pop.content.rows],[False,True])
            self.assertEqual(pop.content.rows[0].detail,m.smooth_btn.toolTip())
            QTest.mouseClick(pop.content.rows[0],Qt.LeftButton)
            self.assertFalse(m.high)
            self.assertEqual(m.compact_quality.text(),"流畅")
            self.assertTrue(m.smooth_btn.isChecked())
        finally:
            m.set_quality(old_quality)
            m.resize(old_size)
            m.set_compression(old_compression)

    def test_08_theme(self):
        w = self.w
        self.assertEqual(w.monitor.smooth_btn.toolTip(),"降低预览分辨率，播放更流畅")
        self.assertEqual(w.monitor.orig_btn.toolTip(),"按素材原分辨率预览")
        w.header.begin()
        self.assertEqual(w.header.pencil.accessibleName(),"完成")
        self.assertFalse(w.header.folder.isEnabled())
        w.header.commit(cancel=True)
        self.assertEqual(w.header.pencil.accessibleName(),"重命名项目")
        w.invoke("undo")
        self.host.shell.set_appearance("theme", "dark")
        app.processEvents()
        self.assertTrue(ink.dark)
        self.assertIs(self.doc, self.host.editor.doc)
        self.assertIsNot(self.w, self.host.editor)
        self.host.shell.set_appearance("language", "en")
        self.assertEqual(self.host.editor.header.export.text(), "Export")
        self.assertEqual(self.host.editor.monitor.smooth_btn.toolTip(),"Lower preview resolution for smoother playback")
        self.assertEqual(self.host.editor.monitor.orig_btn.toolTip(),"Preview at the source resolution")
        self.host.editor.switch("music")
        self.host.editor.switch("assistant")
        self.host.editor.switch("titles")
        self.host.editor.switch("media")
        self.host.shell.set_appearance("language", "zh")

    def test_09_autosave(self):
        from unittest.mock import patch
        from threading import Event

        w, d = self.w, self.doc
        w.settings.setValue("edit/autosave", True)
        with d.edit("title"):
            d.data["title"] = "A"
        started = Event()
        release = Event()

        def delayed(*args, **kwargs):
            started.set()
            release.wait(6)
            return save(*args, **kwargs)

        with patch("studio.storage.save", side_effect=delayed):
            w.autosave()
            self.assertTrue(until(started.is_set))
            self.assertEqual(w.header.status.accessibleIdentifier(), "editor.persistence.saving")
            self.assertEqual(w.header.status.width(), 12)
            with d.edit("title"):
                d.data["title"] = "B"
            release.set()
            w.finish_autosave()
        self.assertEqual(load(w.source)[0]["title"], "A")
        self.assertEqual(d.data["title"], "B")
        self.assertTrue(d.dirty)
        self.assertEqual(w.header.status.accessibleIdentifier(), "editor.persistence.editing")
        self.assertEqual(w.header.status.width(), 0)
        w.autosave()
        # Reproduce completion between emitting the worker result and handling
        # the queued GUI callback. Waiting for finished here would hang.
        w._auto_job.future.result(timeout=8)
        self.assertIsNotNone(w._auto_job)
        w.finish_autosave()
        self.assertFalse(d.dirty)
        self.assertEqual(w.header.status.accessibleIdentifier(), "editor.persistence.saved")
        self.assertEqual(w.header.status.width(), 0)
        self.assertEqual(load(w.source)[0], d.data)
        self.assertFalse(w.host._recovery_file(w.source).exists())
        with d.edit("title"):
            d.data["title"] = "C"
        w.autosave()
        with d.edit("title"):
            d.data["title"] = "D"
        self.assertTrue(w.save_project())
        self.assertEqual(load(w.source)[0]["title"], "D")
        self.assertFalse(d.dirty)
        w.settings.setValue("edit/autosave", False)

    def test_09_saved_playhead(self):
        from studio.jobs import fingerprint
        self.assertTrue(self.host.completed(self.result,[.4,3.1],3.5,False))
        key="positions/"+fingerprint(str(self.file.resolve()).casefold())
        self.assertEqual(self.host.settings.value(key,type=float),3.5)

    def test_10_relocate(self):
        from unittest.mock import patch

        w, d = self.w, self.doc
        source = Path(d.data["clips"][0]["path"])
        d.choose(d.data["clips"][0])
        w.invoke("copy")
        w.invoke("split")
        dest = self.base / "重定位.dogscproject"
        with patch("studio.operations.QFileDialog.getSaveFileName", return_value=(str(dest), "")):
            self.assertTrue(w.save_project(True))
        self.assertTrue(source.is_file())
        self.assertTrue(Path(w.clipboard["clips"][0]["path"]).is_relative_to(dest))
        w.invoke("undo")
        self.assertTrue(Path(d.data["clips"][0]["path"]).is_relative_to(dest))
        w.invoke("redo")
        self.assertEqual(load(dest)[0], d.data)
        w.invoke("freeze")
        w.autosave()
        w.finish_autosave()
        self.assertTrue(w.host._recovery_file(w.source).exists())

    def test_11_conflicts_after_appearance_change(self):
        from unittest.mock import patch
        from studio.app_dialog import AppDialog
        from studio.storage import signature
        host=self.host
        before=self.w._saved_signature
        external=load(self.w.source)[0]
        external["title"]="外部已更新"
        save(external,self.w.source.parent)
        self.assertNotEqual(signature(self.w.source),before)
        host.shell.set_appearance("theme","light")
        app.processEvents()
        current=host.editor
        self.assertEqual(before,current._saved_signature)
        current.settings.setValue("edit/autosave",True)
        current.autosave()
        current.finish_autosave()
        self.assertTrue(current.doc.dirty)
        badge=current.header.status
        self.assertEqual(badge.accessibleIdentifier(), "editor.persistence.failed")
        self.assertTrue(badge.isEnabled())
        self.assertGreater(badge.width(), 12)
        with patch("studio.dialogs.alerts") as show:
            badge.click()
            show.assert_called_once()
            self.assertIn(badge.message, show.call_args.args[2])
        self.assertEqual(load(current.source)[0],external)
        with patch("studio.operations.alerts"),patch.object(AppDialog,"respond",return_value=("cancel","")):
            self.assertFalse(current.may_close())
        with patch("studio.operations.alerts"),patch.object(AppDialog,"respond",return_value=("discard","")):
            self.assertTrue(current.may_close())
        self.assertEqual(load(current.source)[0],external)
        current.auto_timer.stop()
        current.settings.setValue("edit/autosave",False)

    def test_12_hotkeys_shared(self):
        from studio.dialogs import Keys
        from unittest.mock import patch
        shortcuts=self.host.shell.hotkeys
        old=shortcuts.shortcut('start')
        self.assertIn('1409',shortcuts.change('start','Ctrl+S'))
        self.assertEqual(old,shortcuts.shortcut('start'))
        # Recorder shortcuts start empty. Seed this isolated profile with an
        # explicit stop binding to exercise conflict detection without a hook.
        self.host.shell.prefs.set("key/stop","Ctrl+Shift+F10")
        self.assertEqual(shortcuts.shortcut("stop"),"Ctrl+Shift+F10")
        box=Keys(self.w,self.w.settings)
        box.fields['save'].setKeySequence(shortcuts.shortcut('stop'))
        with patch('studio.dialogs.alerts') as alert:
            box.accept()
            alert.assert_called_once()
        self.assertEqual(self.w.settings.value('shortcuts/save','Ctrl+S'),'Ctrl+S')
        box.reject()


if __name__ == "__main__":
    unittest.main()
