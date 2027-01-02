"""Offscreen delivery-sheet integration. All files and settings are disposable."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
from PySide6.QtCore import QEvent, QEventLoop, QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/"tests"))
from engine import ExportCancelled
from formats import build_mac, load_mac
from studio import theme
from studio.background import _options
from studio.document import Document, new_clip, new_project
from studio.export_choices import TimeEstimator
from studio.export_ui import export_status, show_export, show_preferences
from test_engine_audio import tone
from test_engine_video import make_video


def until(predicate, timeout=6.):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        loop = QEventLoop()
        QTimer.singleShot(12, loop.quit)
        loop.exec()
    return False


class Host(QWidget):
    def __init__(self, folder, doc):
        super().__init__()
        self.doc = Document(doc)
        self.settings = QSettings(str(folder/"prefs.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("export/directory", str(folder))
        self.settings.setValue("export/sound", False)
        self.resources = ROOT.parent/"dogsc"/"Resources"
        self.events = []
        self.setFixedSize(840, 600)

    def render_doc(self):
        return deepcopy(self.doc.data)

    def export_status_changed(self):
        self.events.append(export_status(self))


class ExportUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="dogsc-delivery-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video = make_video(self.root/"screen.mp4", fps=30, count=60)
        self.sound = tone(self.root/"sound.wav")
        clip = new_clip(self.video, 2., system_audio=self.sound)
        self.host = Host(self.root, new_project("工作区", [clip], 320, 180, 30))
        theme.configure(self.host.resources, "zh", "light")
        self.host.show()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        dialog = getattr(self.host, "_export_dialog", None)
        if dialog:
            dialog.reject()
            until(lambda: not getattr(self.host, "_export_dialog", None))
        popup = getattr(self.host, "_export_preferences", None)
        if popup:
            popup.reject()
        self.host.close()
        self.host.deleteLater()
        QApplication.processEvents()

    def test_assistant_export_receipt_cannot_cross_threads_or_replace_a_file(self):
        from studio.agent_export import perform
        from studio.connector import revision
        w = self.host
        with self.assertRaises(ValueError):
            perform(w, "video_export", dict(revision="stale"), "thread")
        rev = revision(w.doc)
        with self.assertRaises(ValueError):
            perform(w, "video_export", dict(revision=rev, name="../unsafe"), "thread")
        args = dict(revision=rev, name="demo")
        first = self.root/"demo.mp4"
        first.write_bytes(b"preserve")
        job = perform(w, "video_export", args, "thread")
        self.assertEqual(job["state"], "exporting")
        self.assertEqual(perform(w, "video_export", args, "thread")["exportId"], job["exportId"])
        receipt = dict(exportId=job["exportId"], waitSeconds=10.)
        with self.assertRaises(ValueError):
            perform(w, "video_export_cancel", receipt, "other")
        result = perform(w, "video_export_status", receipt, "thread")
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(first.read_bytes(), b"preserve")
        output = Path(result["path"])
        self.assertTrue(output.is_file())
        output.rename(output.with_suffix(".bak"))
        self.assertEqual(perform(w, "video_export_status", receipt, "thread")["state"], "unavailable")

    def test_preferences_cancel_apply_default_and_undo(self):
        from studio.attribute_sheet import _SheetBackdrop
        w = self.host
        draft = show_preferences(w, w)
        self.assertTrue(until(lambda: len(draft.strip.images) == 6))
        self.assertFalse(w.findChildren(_SheetBackdrop))
        self.assertEqual(draft.width(), 354)
        self.assertEqual(draft.boxes["codec"].toolTip(),"兼容好")
        draft.boxes["codec"].setCurrentIndex(1)
        self.assertEqual(draft.boxes["codec"].toolTip(),"更省空间")
        self.assertEqual(draft.captions["quality"].toolTip(),"兼顾画质和文件大小")
        self.assertIn("接通电源后",draft.enabled.toolTip())
        self.assertFalse(w.doc.dirty)
        QApplication.processEvents()
        # EditorExportPreferencesPanel.actions embeds an EditorToggle(title:).
        self.assertTrue(draft.remember_title.isVisible())
        self.assertLess(draft.remember_title.geometry().right(),draft.remember.geometry().left())
        QTest.mouseClick(draft.remember_title,Qt.MouseButton.LeftButton)
        self.assertTrue(draft.remember.isChecked())
        draft.reject()
        self.assertNotIn("export_settings", w.doc.data)
        draft = show_preferences(w, w)
        draft.boxes["fps"].setCurrentIndex(1)
        draft.boxes["codec"].setCurrentIndex(1)
        draft.remember.setChecked(True)
        draft.save()
        self.assertEqual(w.doc.data["export_settings"]["fps"], 60)
        self.assertEqual(w.settings.value("export/codec"), "hevc")
        self.assertEqual(_options(w.settings, w.doc.data)["fps"], 60)
        self.assertEqual(len(w.doc.undo_stack), 1)
        w.doc.undo()
        self.assertFalse(w.doc.dirty)
        self.assertEqual(w.settings.value("export/fps", type=int), 60)

    def test_native_default_suggestions_and_duplicate_file_protection(self):
        # EditorExportRequest.swift:548-601 uses a per-kind suffix and -2
        # disambiguation until a user commits a custom basename.
        exists = self.root/"工作区-60fps.mp4"
        exists.write_bytes(b"existing synthetic file")
        d = show_export(self.host)
        self.assertEqual(d.options()["codec"],"h264")
        self.assertEqual(d.options()["fps"],60)
        self.assertEqual(d.boxes["codec"].values,["h264","hevc"])
        self.assertEqual(Path(d.target.text()).name,"工作区-60fps-2.mp4")
        d.boxes["fps"].setCurrentIndex(0)
        self.assertEqual(Path(d.target.text()).name,"工作区-30fps.mp4")
        d.audio.click()
        self.assertEqual(Path(d.target.text()).name,"工作区-音频.m4a")
        d.rename.click()
        d.filename.setText("最终版本.m4a")
        self.assertTrue(d._commit_name())
        d.video.click()
        d.boxes["fps"].setCurrentIndex(1)
        self.assertEqual(Path(d.target.text()).name,"最终版本.mp4")
        self.assertEqual(exists.read_bytes(),b"existing synthetic file")

    def test_preference_geometry_and_legacy_codec_not_clobbered(self):
        w=self.host
        original=dict(side=0,codec="av1",quality="high",fps=60)
        w.doc.data["export_settings"]=deepcopy(original)
        d=show_preferences(w,w)
        self.assertEqual(d.size().toTuple(),(354,399))
        self.assertEqual(d.boxes["codec"].values,["h264","hevc"])
        self.assertTrue(until(lambda:len(d.strip.images)==6))
        for key in ("side","fps","codec","quality"):
            self.assertEqual(d.boxes[key].size().toTuple(),(262,30))
        self.assertEqual(d.boxes["codec"].currentData(),"h264")
        d.reject()
        self.assertEqual(w.doc.data["export_settings"],original)

    def test_cache_link_does_not_reopen_the_preferences_popover(self):
        calls=[]
        from types import SimpleNamespace
        self.host.host=SimpleNamespace(app_settings=calls.append)
        popup=show_preferences(self.host,self.host)
        popup._cache_settings()
        self.assertEqual(calls,["editor"])
        self.assertFalse(self.host._export_preferences)

    def test_strip_uses_source_midpoints_and_keeps_a_gap(self):
        from studio.export_preferences import _frames
        import numpy as np
        project=dict(duration=6.,clips=[
            dict(start=0.,duration=2.,path="first",speed=2.,**{"in":3.}),
            dict(start=2.,duration=1.,path=""),
            dict(start=3.,duration=3.,path="second",speed=.5)])
        calls=[]
        def sample(path,t,width,height):
            calls.append((path,t))
            return np.zeros((height,width,3),np.uint8)
        with patch("studio.media.thumbnail",sample):
            images=_frames(project,lambda:False)
        self.assertTrue(images[2].isNull())
        self.assertEqual(calls,[("first",4.),("first",6.),("second",.25),("second",.75),("second",1.25)])

    def test_hover_filename_and_audio_result(self):
        w = self.host
        dialog = show_export(w, (.25, 1.25))
        self.assertTrue(until(lambda: not dialog.preview.image.isNull() and dialog._audio_available))
        self.assertTrue(dialog.range_tag.isVisible())
        point = QPointF(dialog.preview.width()*.8, 45)
        event = QMouseEvent(QEvent.Type.MouseMove, point, dialog.preview.mapToGlobal(point),
                            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(dialog.preview, event)
        self.assertGreater(dialog.preview.fraction, .7)
        dialog.rename.click()
        dialog.filename.setText("bad:name")
        self.assertFalse(dialog._commit_name())
        self.assertTrue(dialog.name_warning.isVisible())
        dialog.filename.setText("测试音轨")
        self.assertTrue(dialog._commit_name())
        dialog.audio.click()
        self.assertEqual(dialog.options()["codec"], "aac")
        self.assertTrue(dialog.target.text().endswith("测试音轨.m4a"))
        dialog.go.click()
        self.assertTrue(until(lambda: dialog.task is None, 12))
        self.assertTrue(export_status(w)["done"], dialog.error)
        self.assertEqual(dialog.coffee.text(), "喜欢 DogSC？请原作者喝杯咖啡")
        self.assertTrue(dialog.windows_source.isVisible())
        self.assertLess(dialog.windows_source.geometry().bottom(), dialog.coffee.y())
        with patch("recorder.support.QDesktopServices.openUrl", return_value=True) as opened:
            dialog.windows_source.click()
            opened.assert_called_once()
            self.assertEqual(opened.call_args.args[0].toString(),
                             "https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows")
        with av.open(str(dialog.out)) as result:
            self.assertFalse(result.streams.video)
            self.assertEqual(result.streams.audio[0].codec_context.name, "aac")
            self.assertAlmostEqual(result.duration / av.time_base, 1., delta=.03)
        dialog.cancel.click()  # New Export
        self.assertEqual(dialog.phase, "options")
        self.assertFalse(Path(dialog.target.text()).exists())
        dialog.reject()
        self.assertFalse(export_status(w)["done"])

    def test_sheet_material_tracks_only_its_document_and_releases_on_close(self):
        from studio.attribute_sheet import _SheetBackdrop
        w=self.host
        other=QWidget()
        self.addCleanup(other.close)
        other.show()
        before=w.grab().toImage()
        for mode,neutral in (("light",170),("dark",20)):
            with self.subTest(mode=mode):
                theme.configure(w.resources,"zh",mode)
                before=w.grab().toImage()
                d=show_export(w)
                self.assertEqual(d.windowModality(),Qt.WindowModality.WindowModal)
                self.assertEqual(w.findChildren(_SheetBackdrop),[d._backdrop])
                self.assertEqual(d._backdrop.tint.getRgb(),(neutral,neutral,neutral,153))
                self.assertTrue(d._backdrop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                self.assertFalse(other.findChildren(_SheetBackdrop))
                self.assertNotEqual(before,w.grab().toImage())
                width,height=w.width()-20,w.height()-10
                w.setFixedSize(width,height)
                w.move(8,10)
                QApplication.processEvents()
                self.assertEqual(d._backdrop.geometry(),w.rect())
                self.assertIs(show_export(w),d)
                self.assertEqual(w.findChildren(_SheetBackdrop),[d._backdrop])
                d.close()
                self.assertFalse(any(v.isVisible() for v in w.findChildren(_SheetBackdrop)))
                self.assertTrue(until(lambda:not w.findChildren(_SheetBackdrop)))
                self.assertFalse(w._export_dialog)
        theme.configure(w.resources,"zh","light")

    def test_background_escape_reopen_cancel_and_cleanup(self):
        from studio.attribute_sheet import _SheetBackdrop
        w = self.host
        ready = threading.Event()
        def writer(project, path, *, cancel, progress, **kwargs):
            progress(.42)
            ready.set()
            while not cancel():
                time.sleep(.005)
            raise ExportCancelled()
        with patch("engine.export_video", writer):
            dialog = show_export(w)
            dialog.launch()
            self.assertTrue(until(lambda: ready.is_set() and export_status(w)["progress"] > .4))
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertTrue(export_status(w)["background"])
            self.assertFalse(dialog.isVisible())
            self.assertIsNone(dialog._backdrop)
            self.assertFalse(any(v.isVisible() for v in w.findChildren(_SheetBackdrop)))
            self.assertIs(show_export(w), dialog)
            self.assertFalse(export_status(w)["background"])
            self.assertTrue(dialog._backdrop.isVisible())
            dialog.cancel.click()
            self.assertTrue(until(lambda: not export_status(w)["active"]))
            self.assertIsNone(w._export_dialog)
            self.assertTrue(until(lambda:not w.findChildren(_SheetBackdrop)))
            self.assertFalse(w.events[-1]["active"])
            self.assertTrue(any(event["background"] for event in w.events))

    def test_failed_background_delivery_reopens_and_redacts_diagnostics(self):
        w = self.host
        release = threading.Event()
        def failed(project, path, **kwargs):
            release.wait(4)
            raise OSError(5, "Private path " + str(path))
        with patch("engine.export_video", failed):
            dialog = show_export(w)
            dialog.launch()
            dialog.go.click()
            release.set()
            self.assertTrue(until(lambda: bool(export_status(w)["error"])))
            self.assertTrue(w.events[-1]["background"])
            self.assertIs(show_export(w), dialog)
            self.assertEqual(dialog.phase, "options")
            self.assertTrue(dialog.copy.isVisible())
            self.assertIn("Private path", dialog.error)
            self.assertNotIn(str(self.root), dialog.diagnostics)
            self.assertNotIn("工作区", dialog.diagnostics)
            self.assertIn("OSError", dialog.diagnostics)
            dialog.reject()
            self.assertFalse(w.events[-1]["error"])

    def test_silent_project_no_overwrite_and_legacy_rate(self):
        w = self.host
        w.doc.data["clips"][0]["system_audio"] = ""
        w.doc.data["export_settings"] = dict(codec="h264", fps=90, side=0, quality="high")
        dialog = show_export(w)
        self.assertTrue(until(lambda: dialog._audio_available is False))
        dialog.audio.click()
        self.assertFalse(dialog.go.isEnabled())
        dialog.video.click()
        self.assertEqual(dialog.options()["fps"], 90)
        dialog.target.setText(self.video)
        before = Path(self.video).read_bytes()
        dialog.launch()
        self.assertTrue(dialog.error)
        self.assertFalse(dialog.task)
        self.assertEqual(before, Path(self.video).read_bytes())

    def test_macos_profile_video_codec_rate_and_quality(self):
        doc = self.host.render_doc()
        doc["clips"][0].update(path="screen.mp4", system_audio="sound.wav")
        doc["export_settings"] = dict(codec="hevc", fps=60, side=2560, quality="max")
        native = build_mac(doc)
        self.assertEqual(native["exportSettings"], dict(frameRate=60, videoCodec="hevc",
                                                       resolution="1440p", quality="maximum"))
        restored, warnings = load_mac(self.root, native)
        self.assertFalse(warnings)
        self.assertEqual(doc["export_settings"], restored["export_settings"])

    def test_estimator_needs_stable_rate(self):
        estimator = TimeEstimator()
        self.assertIsNone(estimator.sample(0., 0.))
        self.assertIsNone(estimator.sample(5., .1))
        self.assertEqual(estimator.sample(10., .2), 40)
        self.assertIsNone(estimator.sample(15., .2))


if __name__ == "__main__":
    unittest.main()

