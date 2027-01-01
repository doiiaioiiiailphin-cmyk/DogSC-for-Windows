"""Interaction checks for the project library's normally hidden controls."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QIcon, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QToolTip

from app import Host
from studio import projects


class ProjectInteractions(TestCase):
    def test_elapsed_time_in_library(self):
        from studio.project_view import relative
        with patch("studio.project_view.time.time", return_value=10000):
            for age, label in [(0, "0秒"), (59, "59秒"), (60, "1分钟"),
                               (67, "1分钟7秒"), (100, "1分钟40秒"),
                               (3599, "59分钟59秒"), (3600, "1小时")]:
                self.assertEqual(relative(10000-age), label)
        self.w.hide()
        self.assertFalse(self.w.view.age_timer.isActive())

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        restore = self.app.property("dogsc.reducedMotion")
        self.addCleanup(self.app.setProperty, "dogsc.reducedMotion", restore)
        self.host = h = Host(self.app, root / "state", root / "projects")
        self.addCleanup(self.close_windows)
        h.settings.setValue("ui/reduced_motion", True)
        h.shell.set_appearance("language", "zh")
        h.shell.set_appearance("theme", "dark")
        self.folder = projects.folder("A&B")
        h.index.save_folder(self.folder)
        for title in ("片段 1", "片段 11", "片段 2"):
            h.remember(projects.create(h.recordings, title))
        self.assertTrue(h.show_library())
        self.w = h.project_window
        self.w.resize(1000, 640)
        self.view = self.w.view
        self.wait(lambda: self.w.loaded and len(self.w.results) == 3)

    def close_windows(self):
        h = self.host
        h.quitting = True
        QToolTip.hideText()
        if m := self.app.activePopupWidget():
            m.close()
        for w in [h.stage,h.project_window]:
            if w:
                w.close()
        h.shell.shutdown()
        self.app.processEvents()
        self.app.sendPostedEvents(None,QEvent.DeferredDelete)
        h.deleteLater()

    def wait(self, ready=lambda: True):
        end = time.monotonic() + 4
        while not ready() and time.monotonic() < end:
            QTest.qWait(10)
        self.app.processEvents()
        QTest.qWait(12)
        self.assertTrue(ready())

    def point(self, op):
        self.wait(lambda: any(k == op for _, k, _ in self.view.hits))
        return next(r.center().toPoint() for r, k, _ in self.view.hits if k == op)

    def test_library_caption_reaches_both_edges_and_reverses_on_leave(self):
        from studio.windows_frame import hit_test
        w=self.w
        bar=w.header
        controls=bar.caption
        self.assertEqual(bar.height(),57)
        self.assertEqual(controls.geometry().top(),0)
        self.assertEqual(controls.geometry().bottom(),bar.rect().bottom())
        for b,hit in ((controls.minimize,1),(controls.maximize,9),(controls.close_button,1)):
            self.assertEqual(b.height(),bar.height())
            for y in (0,1,bar.height()-1):
                p=b.mapTo(w,QPoint(b.width()//2,y))
                self.assertEqual(hit_test(w,p,False),hit)
                self.assertEqual(hit_test(w,p,True),hit)
        self.assertEqual(hit_test(w,QPoint(400,1),False),12)
        self.assertEqual(hit_test(w,QPoint(w.width()-2,1),False),14)
        self.app.setProperty("dogsc.reducedMotion",False)
        b=controls.close_button
        away=QPoint(325,36)
        QTest.mouseMove(w.windowHandle(),away)
        self.wait(lambda:b.hover.current==0.)
        source=b.grab().toImage().pixelColor(20,1)
        QTest.mouseMove(w.windowHandle(),b.mapTo(w,QPoint(20,1)))
        fade=b.hover
        self.assertEqual(fade.end,1.)
        fade.setCurrentTime(fade.duration()//3)
        intermediate=b.grab().toImage().pixelColor(20,1)
        self.assertNotEqual(source,intermediate)
        self.assertNotEqual(intermediate.name(),"#c42b1c")
        QTest.mouseMove(w.windowHandle(),away)
        self.assertGreater(fade.begin,0.)
        self.assertLess(fade.begin,1.)
        self.wait(lambda:fade.current==0.)
        self.app.setProperty("dogsc.reducedMotion",True)
        QTest.mouseMove(w.windowHandle(),b.mapTo(w,QPoint(20,2)))
        self.assertEqual(fade.current,1.)
        painted=bar.grab().toImage()
        x=round((bar.width()-20)*painted.devicePixelRatio())
        for y in (0,painted.height()-1):
            self.assertEqual(painted.pixelColor(x,y).name(),"#c42b1c")

    def test_library_label_spacing_and_expanded_primary_button(self):
        from studio.project_widgets import LibraryLabel
        w,v=self.w,self.view
        for b in w.header.findChildren(LibraryLabel):
            gap=8 if b.text()=="项目库" else 7
            self.assertEqual(b.label_width()-b.iconSize().width()-b.fontMetrics().horizontalAdvance(b.text()),gap)
        item=w.results[0]
        w.page.grid=False
        def action_size():
            v.grab()
            r=next(r for r,op,target in v.hits if op=="open" and target.id==item.id)
            return r.width(),r.height()
        self.assertEqual(action_size(),(109,31))
        v.expand(item)
        self.wait()
        self.assertEqual(action_size(),(103,33))
        v.expand(item)
        self.wait()
        self.assertEqual(action_size(),(109,31))

    def test_hover_and_nested_badge_dismissal(self):
        w,v = self.w,self.view
        QTest.mouseMove(v,self.point("folder"))
        p = self.point("edit")
        self.app.sendEvent(v,QHelpEvent(QEvent.ToolTip,p,v.mapToGlobal(p)))
        self.assertEqual(QToolTip.text(),"编辑文件夹")
        QToolTip.hideText()
        QTest.mouseClick(v,Qt.LeftButton,pos=p)
        s=w.sheet
        self.assertTrue(s)
        s.picker.click()
        self.assertTrue(s.popup.isVisible())
        QTest.keyClick(s,Qt.Key_Escape)
        self.assertFalse(s.popup.isVisible())
        self.assertIs(w.sheet,s)
        s.picker.click()
        QTest.mouseClick(s.name,Qt.LeftButton)
        self.assertFalse(s.popup.isVisible())
        s.picker.click()
        s.tabs.buttons[2].click()
        self.assertFalse(s.popup.isVisible())
        s.set_photo(QImage(str(self.host.resources/"AppIconMaster.png")))
        self.assertFalse(s.picker.isEnabled() or s.switch.isEnabled())
        s.reset()
        self.assertTrue(s.picker.isEnabled() and s.switch.isEnabled())
        QTest.keyClick(s.name,Qt.Key_Escape)
        self.assertIsNone(w.sheet)

    def test_restyle_restores_drafts_and_tab_contents(self):
        w = self.w
        w.visit("all")
        w.search.setText("段 1")
        w.select(w.results[0],Qt.NoModifier)
        selected=set(w.selected)
        w.edit_folder(self.folder)
        s=w.sheet
        s.name.setText("abc&DEF")
        s.tabs.buttons[2].click()
        s.set_photo(QImage(str(self.host.resources/"AppIconMaster.png")))
        self.host.shell.set_appearance("theme","light")
        self.wait()
        w=self.host.project_window
        self.assertEqual((w.appearance,w.page.scope,w.search.text(),w.selected),((False,"zh"),"all","段 1",selected))
        s=w.sheet
        self.assertEqual((s.name.text(),s.tab(),s.tabs.selected),("abc&DEF",2,2))
        self.assertTrue(s.upload.isVisible())
        self.assertFalse(s.scroll.isVisible() or s.picker.isEnabled())
        s.dismiss()
        w.new_project()
        w.sheet.name.setText("Draft")
        w.sheet.rate.buttons[30].click()
        w.sheet.ratio.buttons["9:16"].click()
        self.host.shell.set_appearance("language","en")
        self.wait()
        w=self.host.project_window
        self.assertEqual(w.windowTitle(),"Project Library")
        self.assertEqual((w.sheet.name.text(),w.sheet.rate.selected,w.sheet.ratio.selected),("Draft",30,"9:16"))
        self.assertFalse(self.host.open_file(w.results[0].source))
        self.assertIsNotNone(w.sheet)

    def test_selection_shortcuts_and_blank_drag(self):
        w,v = self.w,self.view
        w.visit("all")
        self.wait()
        v.setFocus()
        QTest.keyClick(v,Qt.Key_A,Qt.ControlModifier)
        self.assertEqual(len(w.selected),3)
        QTest.keyClick(v,Qt.Key_Escape)
        self.assertFalse(w.selected)
        w.select(w.results[0],Qt.NoModifier)
        with patch.object(w,"open_project") as opened:
            QTest.keyClick(v,Qt.Key_Return,Qt.ControlModifier)
            opened.assert_not_called()
            QTest.keyClick(v,Qt.Key_Return)
            opened.assert_called_once_with(w.results[0].source)
        start=QPoint(380,435)
        end=QPoint(601,435)
        for dest,scope in [(start,"all"),(end,"home")]:
            QTest.mousePress(v,Qt.LeftButton,pos=start)
            QTest.mouseMove(v,end,delay=8)
            QTest.mouseRelease(v,Qt.LeftButton,pos=dest)
            self.wait()
            self.assertEqual(w.page.scope,scope)
        w.travel(1)
        self.wait()
        QTest.mousePress(v,Qt.LeftButton,pos=start)
        QTest.mouseMove(v,QPoint(start.x(),90))
        QTest.mouseRelease(v,Qt.LeftButton,pos=QPoint(start.x(),90))
        self.assertEqual(len(w.selected),3)

    def test_remove_folder_confirmation_preserves_project_and_cancels(self):
        w=self.w
        project=w.results[0]
        w.move_projects({project.id},self.folder["id"])
        w.visit(self.folder["id"])
        w.remove_folder(self.folder)
        self.wait()
        self.assertEqual(w.sheet.box.width(),260)
        self.assertEqual(w.sheet.box.geometry().center(),w.rect().center())
        QTest.keyClick(w.sheet.cancel,Qt.Key_Escape)
        self.wait()
        self.assertIsNone(w.sheet)
        self.assertEqual(len(w.members[self.folder["id"]]),1)
        w.remove_folder(self.folder)
        QTest.mouseClick(w.sheet.ok,Qt.LeftButton)
        self.wait()
        self.assertIsNone(w.sheet)
        self.assertNotEqual(w.folder_id,self.folder["id"])
        self.assertFalse(w.index.details(project.source).get("folder"))
        self.assertTrue(project.source.is_file())

    def test_sort_and_multi_item_folder_submenu(self):
        w,v = self.w,self.view
        w.visit("all")
        self.wait()
        QTest.mouseClick(v,Qt.LeftButton,pos=self.point("sort"))
        self.wait()
        m=self.app.activePopupWidget()
        self.assertIsInstance(m,QMenu)
        self.assertTrue(m.testAttribute(Qt.WA_TranslucentBackground))
        self.assertLess(m.grab().toImage().pixelColor(8,15).lightness(),128)
        self.assertEqual([a.text() for a in m.actions()],["排序"])
        options=m.actions()[0].menu().actions()
        self.assertEqual([a.text() for a in options],["最近修改","最近打开","名称"])
        self.assertEqual([not a.icon().isNull() for a in options],[True,False,False])
        popup=m.actions()[0].menu()
        self.assertEqual(popup.sizeHint().toTuple(),(91,82))
        active=options[0].icon().pixmap(15,15,QIcon.Mode.Active).toImage()
        pixels=[active.pixelColor(x,y) for x in range(active.width()) for y in range(active.height())]
        self.assertTrue(any(c.alpha()>128 and c.lightness()>248 for c in pixels))
        options[-1].trigger()
        m.close()
        self.wait()
        self.assertEqual([r.title for r in w.results],["片段 1","片段 2","片段 11"])
        w.selected={r.id for r in w.results}
        QTest.mouseClick(v,Qt.LeftButton,pos=self.point("menu"))
        self.wait()
        menu=self.app.activePopupWidget()
        submenu=menu.findChildren(QMenu)[0]
        self.assertEqual(submenu.actions()[0].text(),"A&&B")
        submenu.actions()[0].trigger()
        menu.close()
        self.wait()
        self.assertEqual(len(w.members[self.folder["id"]]),3)
        self.assertTrue(all(r.source.exists() for r in w.results))
        self.host.index.remember(w.results[0].source)
        w.move_projects(w.selected,None)
        self.assertEqual(len(w.members[self.folder["id"]]),3)

    def test_unreadable_package_keeps_error_help_and_file_picker_scope(self):
        w,v = self.w,self.view
        folder=self.host.recordings/"Broken.dogscproject"
        folder.mkdir()
        (folder/"project.json").write_text("{",encoding="utf8")
        w.visit("all")
        w.reload()
        p=self.point("error")
        _,record=v.at(p)
        self.assertEqual(record.title,"Broken")
        self.app.sendEvent(v,QHelpEvent(QEvent.ToolTip,p,v.mapToGlobal(p)))
        self.assertTrue(w.trace(record).error)
        self.assertEqual(QToolTip.text(),w.trace(record).error)
        QToolTip.hideText()
        with patch("app.QFileDialog.getOpenFileName",return_value=("","")) as pick:
            w.pick.click()
            self.assertEqual(pick.call_args.args[2],str(self.host.recordings))
            self.assertIn("*.silkyproject",pick.call_args.args[3])
            self.assertNotIn("*.mp4",pick.call_args.args[3])
