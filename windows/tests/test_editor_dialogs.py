"""Synthetic inputs for the editor reference and project cards."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import Qt, QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio import theme
from studio.dialogs import Keys, hotkeys, AttributeDialog
from studio.shortcut_sheet import EDITABLE, ShortcutReference
from studio.recording_sheet import RecordingImport, relinked
from studio.recordings import Preview
from studio import document, media
from test_engine_video import make_video

STORE = "--screenshots" in sys.argv


def shot(widget, name):
    if STORE:
        path = ROOT/".build"/"visual"/("editor-dialog-"+name+".png")
        path.parent.mkdir(parents=True,exist_ok=True)
        if not widget.grab().save(str(path)):
            raise IOError(path)


class EditorDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = QSettings(str(Path(tmp.name)/"settings.ini"),QSettings.Format.IniFormat)
        self.addCleanup(self.settings.sync)
        self.addCleanup(self.configure,theme.ink.language,"dark" if theme.ink.dark else "light")
        self.configure("zh","light")
        self.owner = QWidget()
        self.owner._shortcuts = hotkeys(self.settings)
        self.owner.resize(680,600)
        self.owner.show()
        self.addCleanup(self.owner.deleteLater)
        self.addCleanup(self.owner.close)

    def configure(self,language,appearance):
        theme.configure(ROOT.parent/"dogsc"/"Resources",language,appearance)

    def wait_for(self,condition):
        end = monotonic()+5.
        while not condition() and monotonic()<end:
            self.app.processEvents()
            sleep(.01)
        self.assertTrue(condition())

    def test_recording_cards(self):
        source = str(make_video(self.root/"sample.mp4"))
        rows = [dict(path=source,source_duration=2.,pointer="demo",microphone="demo"),
                dict(path=source,source_duration=2.,camera="demo")]
        preview = Preview(self.root/"project.json","合成项目 · 窗口录制",rows,{})
        for lang,mode in (("zh","light"),("zh","dark"),("en","light")):
            self.configure(lang,mode)
            box = RecordingImport(self.owner,[preview])
            box.show()
            self.wait_for(lambda:box.cards[0].image.frame is not None)
            self.assertEqual(box.width(),472)
            self.assertTrue(box.copy.isChecked())
            self.assertFalse(box.others.isChecked())
            self.assertFalse(box.cards[0].tags["camera"].isVisible())
            self.assertEqual(box.cards[0].meta.text(),"0:02  ·  320 × 180  ·  24 fps")
            shot(box,"recording-"+lang+"-"+mode)
            box.link.click()
            box.others.click()
            self.app.processEvents()
            self.assertTrue(box.cards[0].tags["camera"].isVisible())
            self.assertFalse(box.copy.isChecked())
            shot(box,"recording-link-"+lang+"-"+mode)
            event = Event()
            def fail(copy,others,p,c):
                event.wait(2.)
                raise ValueError("导入失败")
            box.perform=fail
            box.start.click()
            box.reject()
            self.assertTrue(box.isVisible())
            self.assertTrue(box.ring.isVisible())
            self.app.processEvents()
            shot(box,"recording-busy-"+lang+"-"+mode)
            event.set()
            self.wait_for(lambda:box.job is None)
            self.assertTrue(box.error.isVisible())
            box.perform=lambda copy,others,p,c:(copy,others)
            box.start.click()
            self.wait_for(lambda:not box.isVisible())
            self.assertEqual(box.result_value,(False,True))
            box.deleteLater()

    def test_relink_keeps_source_ranges(self):
        old = str(self.root/"missing.mp4")
        new = str(Path(make_video(self.root/"replacement.mp4")).resolve())
        clip = document.new_clip(old,1.)
        clip["in"] = .8
        doc = document.Document(document.new_project("Demo",[clip],640,360,assets=[old]))
        info = media.probe(new)
        with self.assertRaises(ValueError):
            relinked(doc.data,old,dict(info,duration=1.7))
        with self.assertRaises(ValueError):
            relinked(doc.data,old,dict(info,kind="audio"))
        self.assertEqual(doc.data["assets"],[old])
        with doc.edit("重新关联素材"):
            doc.data=relinked(doc.data,old,info)
        self.assertEqual(doc.data["assets"],[new])
        self.assertEqual(doc.data["clips"][0]["path"],new)
        self.assertAlmostEqual(doc.data["clips"][0]["source_duration"],2.)
        self.assertAlmostEqual(doc.data["clips"][0]["in"],.8)
        doc.undo()
        self.assertEqual(doc.data["assets"],[old])

    def test_attribute_groups(self):
        from test_clip_placement import session
        for lang,mode in (("zh","light"),("zh","dark"),("en","light")):
            self.configure(lang,mode)
            # EditorAttributePasteSheet.ClipAttributeGroup and EditorEffectTransfer use
            # group identifiers. Verify the resulting field values on the target itself.
            doc = session()
            source, target = doc.data["clips"][:2]
            source["style"] = dict(camera_mirror=True, vignette=.71, cursor_size=2.2, mic_volume=.71)
            target["style"] = dict(camera_mirror=False, vignette=.10, cursor_size=.8, mic_volume=.3)
            original_path = target["path"]
            payload = doc.copy_selection([source])
            doc.choose(target)
            dialog = AttributeDialog(self.owner, payload, 3)
            dialog.show()
            self.app.processEvents()
            self.assertEqual(len(dialog.fields),5)
            self.assertEqual(dialog.width(),344)
            self.assertEqual(dialog.height(),309)
            self.assertEqual(dialog.card.geometry().getRect(),(20,74,304,169))
            for index,(box,_) in enumerate(dialog.fields):
                self.assertEqual(box.geometry().getRect(),(12,15+31*index,280,16))
            if lang=="zh":
                self.assertEqual(dialog.select_all.geometry().getRect(),(276,32,48,15))
                self.assertEqual(dialog.apply.geometry().getRect(),(274,259,50,30))
            self.assertEqual(dialog.selected(), payload["groups"])
            doc.paste_attributes(payload, dialog.selected())
            for key in ("camera_mirror", "vignette", "cursor_size"):
                self.assertEqual(target["style"][key], source["style"][key])
            self.assertEqual(target["path"], original_path)
            doc.undo()
            self.assertNotIn("path",dialog.selected())
            shot(dialog,"attributes-"+lang+"-"+mode)
            dialog.select_all.click()
            self.assertEqual(dialog.selected(),[])
            self.assertFalse(dialog.apply.isEnabled())
            last=dialog.fields[-1][0]
            QTest.mousePress(last,Qt.MouseButton.LeftButton)
            self.assertTrue(last.isDown())
            from studio.attribute_sheet import _surface
            for down in (True,False):
                for state in (True,False):
                    hi=_surface(mode=="dark", state,down,True)
                    self.assertEqual((hi.width(),hi.height(),hi.devicePixelRatio()),(36,36,2.))
            if dialog.devicePixelRatioF()==1.:
                pressed=_surface(mode=="dark",False,True,False)
                actual=dialog.card.grab().toImage().copy(10,last.y()-1,18,18)
                self.assertEqual(actual.convertToFormat(pressed.format()),pressed)
            QTest.mouseRelease(last,Qt.MouseButton.LeftButton)
            self.assertFalse(last.isDown())
            self.assertTrue(dialog.apply.isEnabled())
            self.assertEqual(dialog.selected(), ["音量与静音"])
            doc.paste_attributes(payload, dialog.selected())
            updated = doc.data["clips"][1]["style"]
            self.assertFalse(updated["camera_mirror"])
            self.assertEqual(updated["mic_volume"], .71)
            self.assertEqual(updated["vignette"], .10)
            self.assertEqual(updated["cursor_size"], .8)
            dialog.reject()
            dialog.deleteLater()

    def test_attribute_sheet_follows_only_its_window_and_releases_shade(self):
        from PySide6.QtCore import QEvent, QPoint
        from PySide6.QtWidgets import QPushButton
        from studio.attribute_sheet import _SheetBackdrop
        from test_clip_placement import session
        doc=session()
        payload=doc.copy_selection(doc.data["clips"][:1])
        self.owner.setStyleSheet("background:#ffffff")
        probe=QPushButton(self.owner)
        probe.setGeometry(6,6,60,26)
        probe.show()
        self.owner.setGeometry(18,20,600,470)
        self.app.processEvents()
        for theme_name, expected in (("light",204),("dark",114)):
            self.configure("zh",theme_name)
            dlg=AttributeDialog(self.owner,payload,1)
            for i in range(4):
                dlg.show()
                self.app.processEvents()
                self.assertIs(self.app.activeModalWidget(),dlg)
                self.assertEqual(dlg.windowModality(),Qt.WindowModality.WindowModal)
                backdrop=dlg._backdrop
                self.assertTrue(backdrop.isVisible())
                self.assertEqual(backdrop.geometry(),self.owner.rect())
                self.assertIs(self.owner.childAt(QPoint(8,8)),probe)
                rgb=self.owner.grab().toImage().pixelColor(92,82).getRgb()[:3]
                self.assertEqual(rgb,(expected,)*3)
                self.owner.move(24+5*i,31+2*i)
                self.owner.resize(560+i*7,430+i*6)
                self.app.processEvents()
                self.assertEqual(backdrop.geometry(),self.owner.rect())
                delta=dlg.frameGeometry().center()-self.owner.frameGeometry().center()
                self.assertLessEqual(abs(delta.x()),1)
                self.assertLessEqual(abs(delta.y()),1)
                QTest.keyClick(dlg,Qt.Key.Key_Escape if i%2 else Qt.Key.Key_Return)
                self.assertIsNone(dlg._backdrop)
                self.assertFalse(backdrop.isVisible())
                self.assertEqual(self.owner.grab().toImage().pixelColor(92,82).getRgb()[:3],(255,255,255))
                self.app.sendPostedEvents(None,QEvent.Type.DeferredDelete)
                self.assertFalse(self.owner.findChildren(_SheetBackdrop))
            dlg.deleteLater()
            direct=AttributeDialog(self.owner,payload,1)
            direct.show()
            self.app.processEvents()
            direct.deleteLater()
            for _ in range(2):
                self.app.sendPostedEvents(None,QEvent.Type.DeferredDelete)
            self.assertFalse(self.owner.findChildren(_SheetBackdrop))

    def test_keys_search_and_reference(self):
        for lang,mode in (("zh","light"),("zh","dark"),("en","light")):
            self.configure(lang,mode)
            box = Keys(self.owner,self.settings)
            box.show()
            self.app.processEvents()
            ref = box.reference
            self.assertEqual(len(EDITABLE),24)
            self.assertEqual(len(ref.sections),5)
            self.assertEqual(len(ref.controls),24)
            from studio.measurements import ui
            from studio.shortcut_sheet import _Caption
            actual={cap.text():[cap.width(),cap.height()] for cap in ref.findChildren(_Caption)}
            self.assertEqual(len(actual),35)
            self.assertTrue({"Ctrl+Z","Ctrl+Y","Ctrl+O","Ctrl+Alt+I","Ctrl+Alt+L","Ctrl+E","Alt+Left",
                             "Ctrl+Alt+M","Ctrl+/","Ctrl+,","Tab / Shift+Tab"} <= actual.keys())
            for text,size in actual.items():
                self.assertNotRegex(text,"[⌃⌘⌥⇧↩⌫]")
                self.assertEqual(size[1],15)
                if text in ui()["shortcutLabels"]:
                    self.assertEqual(size,ui()["shortcutLabels"][text])
            for key,cap in ref.controls.items():
                expected=ui()["ids"]["editor.shortcuts."+EDITABLE[key][0]]
                self.assertEqual(cap.height(),expected[1])
                self.assertGreaterEqual(cap.width(),max(expected[0],cap.cap_width()))
            for action,caption in (("copy","Ctrl+C"),("paste_attrs","Ctrl+Alt+V / Ctrl+Shift+V"),
                                   ("focus_preview","Ctrl+Shift+F"),("prev_five","Shift+Left"),("delete","Delete / D")):
                cap=ref.controls[action]
                self.assertEqual(cap.text(),caption)
                self.assertEqual(cap.height(),28)
            self.assertEqual((box.width(),box.height()),(484,506))
            self.assertGreater(box.area.verticalScrollBar().maximum(),200)
            self.assertEqual(ref.controls["hand"].property("accessibilityIdentifier"),"editor.shortcuts.hand")
            shot(box,"keys-"+lang+"-"+mode)
            if lang=="zh":
                self.assertEqual(ref.restore.sizeHint().toTuple(),(68,28))
                ref.query.setText("s")
                self.assertTrue(ref.controls["split"].isVisible())
                self.assertTrue(ref.controls["focus_preview"].isVisible())
                self.assertTrue(ref.controls["prev_five"].isVisible())
                self.assertTrue(ref.controls["paste_attrs"].isVisible())
                self.assertFalse(ref.controls["copy"].isVisible())
            ref.query.setText("Ctrl+Alt+V")
            self.app.processEvents()
            self.assertTrue(ref.controls["paste_attrs"].isVisible())
            self.assertTrue(ref.controls["play"].isHidden() or not ref.controls["play"].isVisible())
            shot(box,"keys-search-"+lang+"-"+mode)
            ref.query.setText("missing command 999")
            self.assertTrue(ref.empty.isVisible())
            ref.clear_search.click()
            self.assertFalse(ref.empty.isVisible())
            box.close_button.click()
            self.assertFalse(box.isVisible())
            box.deleteLater()

    def test_key_capture_and_hotkey_fallbacks(self):
        box = Keys(self.owner,self.settings)
        box.show()
        self.app.processEvents()
        ref = box.reference
        split = ref.controls["split"]
        self.assertNotIn("M",hotkeys(self.settings))
        self.assertEqual(hotkeys(self.settings)["Ctrl+Shift+V"],"paste_attrs")
        split.click()
        self.app.processEvents()
        self.assertEqual((split.width(),split.height()),(96,28))
        QTest.keyClick(split,Qt.Key.Key_S,Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(ref.hints["split"].isVisible())
        self.assertEqual(hotkeys(self.settings)["Ctrl+S"],"save")
        QTest.keyClick(split,Qt.Key.Key_Q)
        self.assertIn("向前修剪",ref.hints["split"].text())
        shot(box,"keys-conflict-zh-light")
        QTest.keyClick(split,Qt.Key.Key_Escape)
        self.assertIsNone(ref.listening)
        self.assertTrue(box.isVisible())
        split.click()
        QTest.keyClick(split,Qt.Key.Key_G)
        self.assertEqual(hotkeys(self.settings)["G"],"split")
        self.assertEqual(self.owner._shortcuts["G"],"split")
        self.assertTrue(ref.restore.isEnabled())
        marker = ref.controls["marker"]
        marker.click()
        QTest.keyClick(marker,Qt.Key.Key_M)
        self.assertEqual(hotkeys(self.settings)["M"],"marker")
        marker.click()
        QTest.keyClick(marker,Qt.Key.Key_Backspace)
        self.assertNotIn("M",hotkeys(self.settings))
        paste = ref.controls["paste_attrs"]
        paste.click()
        QTest.keyClick(paste,Qt.Key.Key_J)
        self.assertNotIn("Ctrl+Shift+V",hotkeys(self.settings))
        self.assertEqual(hotkeys(self.settings)["J"],"paste_attrs")
        ref.restore.click()
        self.assertNotIn("G",hotkeys(self.settings))
        self.assertNotIn("J",hotkeys(self.settings))
        self.assertEqual(hotkeys(self.settings)["S"],"split")
        self.assertFalse(ref.restore.isEnabled())
        box.reject()
        box.deleteLater()

    def test_setting_narrow_and_reservation(self):
        self.settings.setValue("recorder/key/stop", "Ctrl+Shift+F10")
        ref = ShortcutReference(self.owner,self.settings)
        ref.resize(430,ref.sizeHint().height())
        ref.show()
        self.app.processEvents()
        self.assertLessEqual(ref.minimumSizeHint().width(),430)
        box = Keys(self.owner,self.settings)
        box.fields["save"].setKeySequence("Ctrl+Shift+F10")
        with patch("studio.dialogs.alerts") as alert:
            box.accept()
            alert.assert_called_once()
        self.assertEqual(self.settings.value("shortcuts/save","Ctrl+S"),"Ctrl+S")
        box.reject()
        box.deleteLater()
        ref.deleteLater()

    def test_windows_bindings_and_live_legends(self):
        from studio.shortcut_sheet import _Caption
        from studio.keymap import labels
        self.settings.setValue("shortcuts/select","Alt+Left")
        self.settings.setValue("recorder/key/marker","Ctrl+Alt+F6")
        box=Keys(self.owner,self.settings)
        box.show()
        self.app.processEvents()
        ref=box.reference
        self.assertEqual(hotkeys(self.settings)["Alt+Left"],"select")
        self.assertEqual(labels(hotkeys(self.settings))["back"],"Ctrl+[")
        self.assertIn("Ctrl+Alt+F6",[cap.text() for cap in ref.findChildren(_Caption)])
        ref.controls["paste"].click()
        QTest.keyClick(ref.controls["paste"],Qt.Key.Key_F9)
        self.assertEqual(ref.canvas_key.text(),"F9（画布）")
        self.assertTrue(ref.canvas_key.parentWidget().width()>=ref.canvas_key.width()+12)
        self.assertNotIn("Ctrl+V",self.owner._shortcuts)
        ref.controls["split"].click()
        QTest.keyClick(ref.controls["split"],Qt.Key.Key_V,Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(ref.controls["paste_attrs"].text(),"Ctrl+Alt+V")
        self.assertEqual(self.owner._shortcuts["Ctrl+Shift+V"],"split")
        ref.controls["delete"].click()
        QTest.keyClick(ref.controls["delete"],Qt.Key.Key_G)
        self.assertEqual(ref.controls["delete"].text(),"G / Delete")
        self.assertNotIn("D",self.owner._shortcuts)
        self.assertEqual(labels(self.owner._shortcuts)["delete"],"G")
        ref.restore.click()
        self.assertEqual(ref.canvas_key.text(),"Ctrl+V（画布）")
        self.assertEqual(ref.controls["paste_attrs"].text(),"Ctrl+Alt+V / Ctrl+Shift+V")
        self.assertEqual(self.owner._shortcuts["D"],"delete")
        box.close_button.click()
        self.assertFalse(box.isVisible())
        box.deleteLater()

    def test_windows_hint_catalog(self):
        from recorder.paint import Palette
        from ui_shortcuts import catalog_text
        self.configure("en","light")
        self.settings.setValue("ui/language","en")
        palette=Palette(self.settings,ROOT.parent/"dogsc"/"Resources")
        for catalog in (theme.translations,palette.strings):
            for key, value in catalog.items():
                self.assertNotRegex(key+value,r"[⌘⌃⌥⇧↩⌫␣]|Option-(?:click|drag)|[Pp]ress Return|Return to skip")
        self.assertEqual(theme.tr("导出成片（Ctrl+E）"),"Export video (Ctrl+E)")
        self.assertEqual(theme.tr("重做（Ctrl+Y）"),"Redo (Ctrl+Y)")
        self.assertEqual(theme.tr("返回设置（Alt+Left）"),"Back to Settings (Alt+Left)")
        self.assertIn("Alt-drag",theme.tr("按住 Alt 拖动微调，双击恢复整段"))
        self.assertIn("Ctrl+V",theme.tr("描述你想要的修改，Ctrl+V 粘贴截图…"))
        self.assertEqual(palette.t("按 Enter 跳过倒计时",""),"Enter to skip")
        self.assertEqual(catalog_text("Command path"),"Command path")
        self.assertEqual(catalog_text("Return to Editing (Esc)"),"Return to Editing (Esc)")


if __name__=="__main__":
    if STORE:
        sys.argv.remove("--screenshots")
    unittest.main(verbosity=2)

