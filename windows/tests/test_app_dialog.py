"""Only isolated Qt cards. The owner has no project file or deletion function."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget, QScrollArea

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import theme
from studio.app_dialog import Action, AppDialog, confirm_delete_project, project_deletion

STORE = "--screenshots" in sys.argv


def snapshot(widget, name):
    if STORE:
        output = ROOT/".build"/"visual"/("app-dialog-"+name+".png")
        output.parent.mkdir(exist_ok=True,parents=True)
        if not widget.grab().save(str(output)):
            raise IOError(output)


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.configure,theme.ink.language,"dark" if theme.ink.dark else "light")
        self.configure("zh","light")
        self.owner = QWidget()
        self.owner.resize(580,480)
        self.owner.doc = SimpleNamespace(data={"title":"演示 · 窗口录制"})
        self.owner.show()
        self.addCleanup(self.owner.deleteLater)
        self.addCleanup(self.owner.close)

    def configure(self,language,appearance):
        theme.configure(ROOT.parent/"dogsc"/"Resources",language,appearance)

    def test_delete_card(self):
        for language,appearance in (("zh","light"),("zh","dark"),("en","light")):
            self.configure(language,appearance)
            view = project_deletion(self.owner)
            view.show()
            self.app.processEvents()
            self.assertEqual(view.width(),336)
            self.assertEqual(view.default_id,"cancel")
            self.assertEqual(view.buttons["delete"].height(),32)
            self.assertEqual(view.buttons["delete"].symbol,"trash")
            snapshot(view,"delete-"+language+"-"+appearance)
            view.buttons["delete"].setFocus()
            QTest.keyClick(view.buttons["delete"],Qt.Key.Key_Return)
            self.assertEqual(view.action_id,"cancel")
            self.assertFalse(view.isVisible())
            view.deleteLater()

    def test_explicit_answer(self):
        for answer in ("cancel","delete","escape","return"):
            def respond():
                d = self.app.activeModalWidget()
                if answer in ("cancel","delete"):
                    d.buttons[answer].click()
                else:
                    QTest.keyClick(d,Qt.Key.Key_Escape if answer=="escape" else Qt.Key.Key_Return)
            QTimer.singleShot(50,self.owner,respond)
            self.assertEqual(confirm_delete_project(self.owner),answer=="delete")

    def test_input_and_actions(self):
        view = AppDialog(self.owner,"场景预设","名称",
                         [Action("cancel","取消","cancel"),Action("save","保存","primary",True)],input_text="")
        view.show()
        self.app.processEvents()
        self.assertEqual(view.width(),340)
        self.assertFalse(view.buttons["save"].isEnabled())
        view.field.setText("  ")
        view.accept()
        self.assertTrue(view.isVisible())
        view.field.setText("测试名称")
        self.assertTrue(view.buttons["save"].isEnabled())
        QTest.keyClick(view.field,Qt.Key.Key_Return)
        self.assertEqual((view.action_id,view.input_text),("save","测试名称"))
        view.deleteLater()

    def test_long_message_and_stacked_actions(self):
        view = AppDialog(self.owner,"DogSC","A < B\n"*100,
                         [Action("cancel","取消","cancel"),Action("no","停止","destructive"),
                          Action("yes","继续","primary")])
        view.show()
        self.app.processEvents()
        self.assertEqual(view.findChild(QScrollArea).height(),180)
        self.assertLess(view.buttons["yes"].y(),view.buttons["no"].y())
        self.assertLess(view.buttons["no"].y(),view.buttons["cancel"].y())
        view.reject()
        view.deleteLater()


if __name__=="__main__":
    if STORE:
        sys.argv.remove("--screenshots")
    unittest.main(verbosity=2)

