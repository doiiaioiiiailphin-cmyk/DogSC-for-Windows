"""Check popup class flags before Qt creates their first native window."""
import os
import sys
import unittest
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import QApplication, QLabel, QWidget, QMenu, QPushButton, QToolTip
from PySide6.QtTest import QTest

from app import resources_dir
from recorder.widgets import POPUP
from studio import theme
from studio.dialogs import choose
from studio.export_widgets import Sheet
from studio.inspector import Choice
from studio.popover import EditorPopover


class PopupSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("Requires an isolated test surface")
        cls.before = theme.ink.language, "dark" if theme.ink.dark else "light"
        theme.configure(resources_dir(), "zh", "light")

    @classmethod
    def tearDownClass(cls):
        theme.configure(resources_dir(), *cls.before)

    def setUp(self):
        self.host = QWidget()
        self.host.setStyleSheet(theme.style_sheet())
        self.host.setGeometry(150,100,400,320)
        self.host.show()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        QTest.qWait(5)

    def check_popup(self, widget):
        self.assertEqual(widget.windowType(), Qt.WindowType.Popup)
        self.assertTrue(widget.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(widget.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)
        self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))

    def test_help_tags_ignore_button_background_and_keep_multiline_text(self):
        button = theme.tool("play", "播放或暂停  Space", None, 36, 18, theme.ink.sheet)
        button.setParent(self.host)
        button.show()
        # A pending host activation closes an already visible QTipLabel.
        # Deliver the hover after the target window has actually been shown.
        self.app.processEvents()
        point = button.rect().center()
        self.addCleanup(theme.configure, resources_dir(), "zh", "light")
        self.addCleanup(QToolTip.hideText)
        for mode, background in (("light", "#f6f6f6"), ("dark", "#383838")):
            theme.configure(resources_dir(), "zh", mode)
            self.host.setStyleSheet(theme.style_sheet())
            button.setStyleSheet(f"background:{theme.ink.title};border-radius:18px;")
            for text in ("播放或暂停  Space", "双击恢复默认值", "<qt>输入设备<br>麦克风</qt>"):
                button.setToolTip(text)
                self.app.sendEvent(button, QHelpEvent(QEvent.Type.ToolTip, point, button.mapToGlobal(point)))
                QTest.qWait(15)
                tip = next(w for w in self.app.topLevelWidgets() if isinstance(w, QLabel)
                           and w.isVisible() and w.windowType() == Qt.WindowType.ToolTip)
                self.assertEqual(tip.text(), text)
                self.assertTrue(tip.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)
                if "<br>" in text:
                    self.assertGreater(tip.height(), 30)
                else:
                    self.assertAlmostEqual(tip.height(), 18, delta=1)
                pixels = tip.grab().toImage()
                corner = pixels.pixelColor(0, 0)
                self.assertEqual(corner.name(), background)
                self.assertTrue(any(abs(pixels.pixelColor(x, y).lightness()-corner.lightness()) > 100
                                    for y in range(pixels.height()) for x in range(pixels.width())))

    def test_export_family_and_all_four_arrows(self):
        self.assertTrue(POPUP & Qt.WindowType.NoDropShadowWindowHint)
        self.check_popup(Sheet(self.host, "导出偏好", 354, popup=True))
        self.assertNotEqual(Sheet(self.host,"导出",600).windowType(), Qt.WindowType.Popup)
        for edge in ("top","bottom","leading","trailing"):
            body = QWidget()
            body.setFixedSize(186,104)
            pop = EditorPopover(self.host,body,edge=edge,pinned=True)
            self.check_popup(pop)
            pop.popup()
            QTest.qWait(10)
            image = pop.grab().toImage()
            for x in (0,image.width()-1):
                for y in (0,image.height()-1):
                    self.assertEqual(image.pixelColor(x,y).alpha(),0)
            pop.close()
            QTest.qWait(5)

    def test_menu_levels_and_combos(self):
        menu = QMenu(self.host)
        theme._menu_items(menu,[("列表",[("项目",lambda:None)])])
        self.check_popup(menu)
        self.check_popup(menu.findChild(QMenu))
        for combo in (Choice(), choose({0:"甲",1:"乙"},0)):
            combo.setParent(self.host)
            if not combo.count(): combo.addItems(["甲","乙"])
            combo.setGeometry(10,10,166,30)
            combo.show()
            self.assertIs(combo.window(),self.host)
            for _ in range(2):
                pane = combo.view().window()
                self.check_popup(pane)
                combo.showPopup()
                QTest.qWait(10)
                im = pane.grab().toImage()
                self.assertEqual(im.pixelColor(im.width()-1,im.height()-1).alpha(),0)
                self.assertTrue(pane.isVisible())
                combo.hidePopup()
            combo.close()
        self.assertFalse(self.host.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)

    def test_assistant_options_preserve_transparency_after_opening(self):
        from types import SimpleNamespace
        from studio.assistant_panel import AssistantPanel
        more = theme.tool("ellipsis","更多")
        more.setParent(self.host)
        more.show()
        chat = SimpleNamespace(messages=[1], running=False, workspace=lambda:None,
                               copy_instructions=lambda:None)
        AssistantPanel.options(SimpleNamespace(more=more, chat=chat))
        menu = self.app.activePopupWidget()
        self.assertIsInstance(menu, QMenu)
        try:
            self.check_popup(menu)
            image = menu.grab().toImage()
            for x in (0, image.width()-1):
                for y in (0, image.height()-1):
                    self.assertEqual(image.pixelColor(x,y).alpha(), 0)
            self.assertEqual(image.pixelColor(6, image.height()//2).alpha(), 255)
        finally:
            menu.close()

    def test_only_the_presenting_button_suppresses_press_replay(self):
        trigger = QPushButton(self.host)
        other = QPushButton(self.host)
        for x, button in ((30,trigger),(210,other)):
            button.setGeometry(x,20,118,28)
            button.show()
        for button in (trigger, other):
            content = QWidget()
            content.setFixedSize(160,100)
            popup = EditorPopover(trigger,content,animates_entrance=True)
            flags = []
            popup.dismissed.connect(lambda:flags.append(popup.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)))
            popup.popup()
            QTest.qWait(15)
            self.assertIs(self.app.activePopupWidget(),popup)
            QTest.mouseClick(self.host.windowHandle(),Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier,button.geometry().center())
            self.assertEqual(flags,[button is trigger])
            self.assertIsNone(self.app.activePopupWidget())

    def test_return_to_initial_focus_refreshes_only_uncommitted_frame(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from studio.movement_views import _finish_edit
        from studio.document import Document,new_clip,new_project
        doc=Document(new_project("focus",[new_clip("",3.)],640,360))
        doc.begin("调整取景")
        monitor=SimpleNamespace(_live_gesture=doc._gesture,closed=False,refresh=Mock())
        ui=SimpleNamespace(doc=doc,window=lambda: SimpleNamespace(monitor=monitor),inputs={})
        focus=ui.inputs["focus_map"]=SimpleNamespace(ui=ui,readouts=[])
        _finish_edit(focus)
        monitor.refresh.assert_called_once()
        self.assertFalse(doc.undo_stack)
        doc.begin("调整取景")
        monitor._live_gesture=doc._gesture
        doc.data["style"]["scale"]=1.3
        _finish_edit(focus)
        monitor.refresh.assert_called_once()
        self.assertEqual(len(doc.undo_stack),1)
