"""Original scene scope and replacement semantics. No real device, source or settings."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from studio import scene_store as scenes, storage
from studio.document import Document, new_project, new_clip
from studio.scene_presets import SavePreset, SceneMenu, show_menu
from studio.scene_scope import SceneScope
from test_engine_video import make_video


app = QApplication.instance() or QApplication([])


class ScenePresets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.settings = QSettings(str(self.base / "prefs.ini"), QSettings.Format.IniFormat)
        clips = [new_clip("synthetic.mp4", 1., source_id="shared") for _ in range(3)]
        self.doc = Document(new_project("Synthetic", clips, 1920, 1080, 30,
                            recordings=[dict(id="shared",crop=list(scenes.FULL))]))
        self.editor = QWidget()
        self.editor.doc = self.doc
        self.editor.settings = self.settings
        self.editor.header = SimpleNamespace(refresh=lambda:None)
        self.editor.host = SimpleNamespace(data=self.base)
        self.editor.show()
        self.addCleanup(self.dispose)
        self.preset = scenes.snapshot(self.doc,"Scene 1")
        self.preset["style"].update(camera_visible=False, cursor="dogsc.ink.arrow", shadow=.4,
                                    key_visible=False, click_sounds=True, system_volume=.2)
        self.preset.update(crop=[.125,.1,.75,.8],ratio="4:3")
        self.patch = patch("studio.media.probe",return_value=dict(width=1920,height=1080))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def dispose(self):
        self.editor.close()
        self.editor.deleteLater()
        QTest.qWait(15)

    def test_scope_inheritance_and_undo(self):
        clips = self.doc.data["clips"]
        before = deepcopy(self.doc.data)
        selected = {clips[0]["id"]}
        self.assertTrue(scenes.apply_scene(self.doc,self.preset,selected))
        self.assertEqual(clips[0]["style"]["cursor"],"dogsc.ink.arrow")
        self.assertEqual(clips[0]["crop"],self.preset["crop"])
        self.assertEqual(clips[1:],before["clips"][1:])
        self.assertEqual(self.doc.data["recordings"],before["recordings"])
        self.assertNotIn("key_visible",clips[0]["style"])
        self.assertNotIn("system_volume",clips[0]["style"])
        self.assertNotIn("click_sounds",self.doc.data["style"])
        self.assertEqual((self.doc.data["width"],self.doc.data["height"]),(1152,864))
        self.assertEqual(len(self.doc.undo_stack),1)
        self.doc.undo()
        self.assertEqual(self.doc.data,before)
        self.assertTrue(scenes.apply_scene(self.doc,self.preset,{c["id"] for c in clips}))
        self.assertEqual(self.doc.data["recordings"][0]["crop"],self.preset["crop"])
        self.assertFalse(self.doc.data["style"]["key_visible"])
        self.assertTrue(self.doc.data["style"]["click_sounds"])
        self.assertNotIn("system_volume",self.doc.data["style"])

    def test_editor_sheets_release_only_their_own_window(self):
        from PySide6.QtCore import QEvent
        from studio.app_dialog import _SheetBackdrop, project_deletion
        from studio.shortcut_sheet import Keys
        self.editor.setGeometry(40,40,620,550)
        other=QWidget()
        other.show()
        self.addCleanup(other.close)
        for popup in (Keys(self.editor,self.settings), SavePreset(self.editor), SceneScope(self.editor,self.preset)):
            for close in (popup.reject,popup.close):
                popup.show()
                app.processEvents()
                self.assertIs(app.activeModalWidget(),popup)
                shade=popup._backdrop
                self.assertTrue(shade.isVisible())
                self.assertEqual(self.editor.findChildren(_SheetBackdrop),[shade])
                other.activateWindow()
                self.editor.resize(630 if self.editor.width()==620 else 620,560)
                app.processEvents()
                self.assertEqual(shade.geometry(),self.editor.rect())
                self.assertFalse(other.findChildren(_SheetBackdrop))
                close()
                self.assertIsNone(popup._backdrop)
                self.assertFalse(shade.isVisible())
                app.sendPostedEvents(None,QEvent.Type.DeferredDelete)
                self.assertFalse(self.editor.findChildren(_SheetBackdrop))
            popup.deleteLater()
        # AppDialog is an independent confirmation card, not a document sheet.
        confirm=project_deletion(self.editor)
        confirm.show()
        self.assertFalse(self.editor.findChildren(_SheetBackdrop))
        confirm.reject()
        confirm.deleteLater()

    def test_scope_ui(self):
        clips = self.doc.data["clips"]
        self.doc.choose(clips[1])
        sheet = SceneScope(self.editor,self.preset)
        sheet.show()
        self.assertEqual(sheet.selected(),{clips[1]["id"]})
        sheet.mode.setCurrentIndex(1)
        self.assertEqual(sheet.selected(),{c["id"] for c in clips})
        sheet.rows[0].click()
        self.assertFalse(sheet.mode.currentData())
        self.assertEqual(sheet.selected(),{c["id"] for c in clips[1:]})
        sheet.rows[1].click()
        sheet.rows[2].click()
        self.assertFalse(sheet.apply.isEnabled())
        sheet.accept()
        self.assertTrue(sheet.isVisible())
        sheet.reject()

    def test_save_update_star_delete(self):
        self.doc.data["style"].update(opening_order=("title","image"),
                                      opening_elements=({"id":"title", "offset":(.1,.2)},))
        save = SavePreset(self.editor)
        save.show()
        self.assertEqual((save.width(),save.height()),(460,487))
        save.field.setText("   ")
        self.assertFalse(save.save.isEnabled())
        save.field.setText(" Night ")
        save.accept()
        self.assertEqual(scenes.active_label(self.editor),("Night",False))
        self.doc.data["style"]["opening_order"]=("image","title")
        self.assertEqual(scenes.active_label(self.editor),("Night",True))
        self.doc.data["style"]["opening_order"]=("title","image")
        self.doc.data["style"]["padding"]=33
        self.assertEqual(scenes.active_label(self.editor),("Night",True))
        duplicate = SavePreset(self.editor)
        duplicate.field.setText("night")
        self.assertFalse(duplicate.save.isEnabled())
        scene = scenes.load(self.settings)[0]
        edit = SavePreset(self.editor,scene)
        edit.field.setText("Night 2")
        edit.accept()
        self.assertEqual(scenes.active_label(self.editor),("Night 2",False))
        self.assertEqual(len(scenes.load(self.settings)),1)
        card = SceneMenu(self.editor)
        card.star(scene)
        self.assertEqual(self.settings.value(scenes.DEFAULT),scene["id"])
        card.remove(scene)
        self.assertEqual(scenes.load(self.settings),[])
        self.assertFalse(self.settings.contains(scenes.DEFAULT))
        card.deleteLater()

    def test_new_take_cursor_default_and_preserved_source(self):
        from capture import CaptureResult
        self.settings.setValue("editor/cursor_theme","dogsc.ink.coral")
        base = deepcopy(self.doc.data)
        scenes.apply_default(base,self.settings)
        self.assertEqual(base["style"]["cursor"],"dogsc.ink.coral")
        scenes.store(self.settings,[self.preset])
        scenes.set_default(self.settings,self.preset["id"])
        base = deepcopy(self.doc.data)
        scenes.apply_default(base,self.settings)
        self.assertEqual(base["style"]["cursor"],"dogsc.ink.arrow")
        self.assertEqual(base["clips"][0]["crop"],scenes.FULL)
        self.settings.setValue(scenes.WITH_CROP,self.preset["id"])
        path = self.base / "Synthetic.dogscproject" / "media" / "screen-0001.mp4"
        path.parent.mkdir(parents=True)
        make_video(path)
        screen = CaptureResult(path,1.,320,180,30)
        project = storage.capture_project(screen, [], False, settings=self.settings)
        loaded, _, _ = storage.load(project)
        self.assertEqual(loaded["style"]["cursor"],"dogsc.ink.arrow")
        self.assertEqual(loaded["clips"][0]["crop"],self.preset["crop"])
        self.assertTrue(path.is_file())
        scenes.set_default(self.settings,None)
        self.assertFalse(self.settings.contains(scenes.WITH_CROP))

    def test_retained_background(self):
        original = self.base / "test.png"
        original.write_bytes(b"Synthetic asset")
        self.preset["style"].update(background="image",image=str(original))
        retained = scenes.retain(self.preset,self.base)
        copied = Path(retained["style"]["image"])
        self.assertEqual(copied.read_bytes(),original.read_bytes())
        self.assertNotEqual(original,copied)
        original.unlink()
        self.assertEqual(scenes.effective(retained)["image"],str(copied))
        self.assertNotIn("image",scenes.effective(self.preset))

    def test_saved_background_is_not_reported_as_manual_edit(self):
        original = self.base / "background.png"
        original.write_bytes(b"Synthetic image bytes")
        self.doc.data["style"].update(background="image",image=str(original))
        form = SavePreset(self.editor)
        form.show()
        form.field.setText("Scene")
        form.accept()
        for _ in range(100):
            if not form.isVisible():
                break
            QTest.qWait(20)
        self.assertFalse(form.isVisible())
        self.assertEqual(scenes.active_label(self.editor),("Scene",False))
        saved = scenes.active_preset(self.editor)
        self.assertNotEqual(saved["style"]["image"],str(original))
        self.assertEqual(Path(saved["style"]["image"]).read_bytes(),original.read_bytes())
        self.doc.data["style"]["image"] = str(self.base/"replacement.png")
        self.assertEqual(scenes.active_label(self.editor),("Scene",True))

    def test_popup_cancel_returns_to_editor_without_writing_settings(self):
        anchor = QWidget(self.editor)
        self.editor.header.preset = anchor
        anchor.setGeometry(170,20,105,28)
        anchor.show()
        QTest.qWait(10)
        popup = show_menu(self.editor)
        QTest.qWait(15)
        self.assertEqual(popup.size().toTuple(),(264,52))
        opened = []
        def cancel():
            for dialog in self.editor.findChildren(SavePreset):
                if dialog.isVisible():
                    opened.append(dialog.size().toTuple())
                    dialog.reject()
        QTimer.singleShot(100, self.editor, cancel)
        QTimer.singleShot(500, self.editor, cancel)
        QTest.mouseClick(popup.content.widgets[0],Qt.MouseButton.LeftButton)
        QTest.qWait(140)
        self.assertEqual(opened,[(460,487)])
        self.assertEqual(scenes.load(self.settings),[])
        self.assertTrue(self.editor.isVisible())

    def test_legacy(self):
        self.settings.setValue(scenes.PRESETS,json.dumps({"Legacy":{"shadow":.7,"camera_visible":False}}))
        entry = scenes.load(self.settings)[0]
        self.assertEqual(entry["version"],1)
        self.assertEqual(scenes.effective(entry),{"shadow":.7})

