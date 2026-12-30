"""FirstUseTour + screening, synthetic local project and isolated Qt only."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path[:0]=[str(Path(__file__).resolve().parents[i]) for i in (0,1)]
from PySide6.QtCore import Qt,QRect,QSize
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from studio.editor_tour import DONE,SEEN,STEPS,card_frame,anchor,local
from studio.editor_lesson import assets,times
from studio.storage import capture_project
from test_studio import Host,app,project,until


class TourAssets(unittest.TestCase):
    def test_source_archive_and_samples(self):
        bundle,manifest=assets("lessons")
        self.assertEqual(manifest["size"],[284,68])
        self.assertEqual((manifest["delay"],manifest["duration"],manifest["reduced"]),(.25,3.3,.7))
        self.assertEqual(len(manifest["values"]),199)
        self.assertEqual(len(manifest["images"]),24)
        names=set()
        for frames in manifest["images"].values():
            self.assertEqual(len(frames),200)
            self.assertGreater(len(set(frames)),10)
            names.update(frames)
        for name in names:
            self.assertEqual(hashlib.sha256(bundle.read(name+".png")).hexdigest(),name)
        _,proof=assets("tour")
        self.assertEqual(len(proof["paths"]),8)
        self.assertEqual(len(proof["images"]),20)
        clock=times()
        self.assertEqual(clock["hz"],480)
        for key,n in (("tourGlide",174),("tourEntrance",145),("tourStep",71)):
            values=clock["values"][key]
            self.assertEqual(len(values),n)
            self.assertEqual((values[0],values[-1]),(0.,1.))

    def test_first_use_placement(self):
        # Original AXWindow: panel absolute origin minus editor [0,31].
        targets=[(0,53,377,645),(378,646,1219,42),(1598,53,322,645),(0,699,1920,272),
                 (129,704,196,32),(1721,10,106,32),(1832,9,76,34)]
        expected=[(390,270),(830,701),(1269,270),(802,475),(69,480),(1592,55),(1592,56)]
        for (_,side,*_),r,pos in zip(STEPS,targets,expected,strict=True):
            result=card_frame(QRect(*r),QSize(316,211),QRect(12,12,1896,947),side)
            self.assertEqual(result.getRect(),(*pos,316,211))


class EditorInteractions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("Requires offscreen Qt")
        cls.tmp=tempfile.TemporaryDirectory()
        root=Path(cls.tmp.name)
        cls.host=Host(app,root/"data",root/"captures")
        cls.settings=cls.host.settings
        for key,val in (("recorder/introduced",True), ("recorder/show_guide",False),
                        ("ui/theme","light"),("ui/language","zh"),("ui/follow_language",False),
                        ("cache/enabled",False),("edit/autosave",False)):
            cls.settings.setValue(key,val)
        cls.host.start(capture_project(project(root),[],False))
        cls.w=cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1560,971)
        cls.w.reflow()
        cls.tour=cls.w.tour
        assert until(lambda: cls.tour.panel is not None and cls.tour.panel.isVisible())

    @classmethod
    def tearDownClass(cls):
        cls.w._force=True
        cls.host.quit_app()
        cls.w.monitor.preview.thread.join(timeout=10)
        QTest.qWait(350)
        cls.tmp.cleanup()

    def tearDown(self):
        self.w.monitor.pause()
        if self.w._focus_view:
            self.w.focus_preview()
        if self.w._wide_view:
            self.w.wide_preview()
        if self.tour.panel:
            self.tour.finish()
        self.w.setFocus()
        app.processEvents()

    def test_01_original_steps_replay_and_shortcuts(self):
        t,w=self.tour,self.w
        saved=deepcopy(w.doc.data)
        old=w.doc.position
        self.assertFalse(t.done())
        p=t.panel
        self.assertEqual(p.content.width(),316)
        self.assertTrue(p.content.previous.isHidden())
        QTest.keyClick(w,Qt.Key.Key_Right)
        self.assertEqual(t.index,1)
        QTest.keyClick(w,Qt.Key.Key_Left)
        self.assertEqual(t.index,0)
        # FirstUseTour.swift:173–181 reserves these even over the scrubber.
        QTest.keyClick(w.monitor.slider,Qt.Key.Key_Right)
        self.assertEqual(t.index,1)
        QTest.keyClick(w.monitor.slider,Qt.Key.Key_Left)
        self.assertEqual(t.index,0)
        for i,(_,_,demo,_,_) in enumerate(STEPS):
            self.assertEqual(t.index,i)
            self.assertEqual(p.lesson.step,demo)
            self.assertEqual(p.lesson.geometry().getRect(),(16,46,284,68))
            self.assertEqual(p.content.counter.text(),f"{i+1} / 7")
            if i==1:
                self.assertIn("Enter",p.content.main.text())
            if i==3:
                self.assertIn("Space",p.content.main.text())
            if i==4:
                self.assertIn("Delete",p.content.main.text())
                self.assertIn("Ctrl+Z",p.content.main.text())
                prior=w._shortcuts
                try:
                    w._shortcuts={"F7":"split","G":"delete","Q":"trim_left","W":"trim_right","Ctrl+Z":"undo"}
                    p.set_step(i)
                    self.assertIn("F7 在播放头切开，G 删除",p.content.main.text())
                finally:
                    w._shortcuts=prior
                    p.set_step(i)
            self.assertEqual(p.content.previous.isHidden(),i==0)
            p.lesson.clock.setCurrentTime(3300)
            self.assertGreater(p.lesson.index,0)
            p.lesson.click()
            self.assertEqual(p.lesson.index,0)
            self.assertTrue(t.shade.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            p.content.next.click()
        self.assertIsNone(t.panel)
        self.assertTrue(t.done())
        self.assertTrue(self.settings.value(SEEN,type=bool))
        self.assertEqual(w.doc.data,saved)
        self.assertEqual(w.doc.position,old)

    def test_02_replay_modals_and_reduced_motion(self):
        before=app.property("dogsc.reducedMotion")
        self.addCleanup(app.setProperty,"dogsc.reducedMotion",before)
        app.setProperty("dogsc.reducedMotion",True)
        t,w=self.tour,self.w
        self.assertTrue(self.host.replay_editor_tour())
        self.assertTrue(until(lambda:t.panel is not None))
        self.assertEqual(t.panel.lesson.index,-1)
        self.assertEqual(t.shade.alpha,1.)
        t.panel.content.next.click()
        w.wide_preview()
        self.assertTrue(until(lambda:t.panel is None))
        self.assertFalse(t.done())
        w.wide_preview()
        self.assertTrue(until(lambda:t.panel is not None))
        self.assertEqual(t.index,1)
        QTest.keyClick(w,Qt.Key.Key_Return)
        self.assertEqual(t.index,2)
        w.inspector_visible(False)
        app.processEvents()
        self.assertEqual(anchor(w,"inspector")[0],"toggle")
        w.inspector_visible(True)
        QTest.keyClick(w,Qt.Key.Key_Escape)
        self.assertTrue(t.done())
        self.assertIsNone(t.panel)
        self.assertIsNone(t.shade)

    def test_03_export_reminder_once(self):
        t,w=self.tour,self.w
        self.settings.setValue(DONE,True)
        self.settings.setValue(SEEN,False)
        w.monitor.slider.setSliderDown(True)
        t.request()
        QTest.qWait(1050)
        self.assertFalse(self.settings.value(SEEN,type=bool))
        self.assertFalse(t.timer.isActive())
        w.monitor.slider.setSliderDown(False)
        self.assertTrue(until(lambda:t.tip and t.tip.isVisible(),4))
        self.assertTrue(self.settings.value(SEEN,type=bool))
        tip=t.tip
        ref=local(w,w.header.options)
        self.assertEqual(tip.geometry().getRect(),(ref.right()+13-263,ref.top()+42,263,76))
        self.assertEqual(tip.content.geometry().getRect(),(14,12,211,52))
        self.assertEqual(tip.close_button.geometry().getRect(),(234,12,20,20))
        tip.motion.setCurrentTime(tip.motion.duration())
        self.assertFalse(w.root.grab(tip.geometry()).isNull())
        with patch.object(w,"invoke") as action:
            t.tip.content.click()
            action.assert_called_once_with("preferences")
        self.assertTrue(until(lambda:not t.tip.isVisible()))
        t.request()
        app.processEvents()
        self.assertFalse(t.timer.isActive())

    def test_04_focused_wide_back_and_clock(self):
        w=self.w
        initial=(w.split.sizes(),w.stack.sizes())
        w.wide_preview()
        self.assertTrue(w.monitor._expanded)
        w.focus_preview()
        self.assertTrue(w.header.isHidden())
        self.assertTrue(w.monitor_mode.title.isVisible())
        self.assertTrue(w.monitor.restore_btn.isVisible())
        self.assertTrue(w.monitor.slider.property("screening"))
        self.assertTrue(w.monitor.aspect.isHidden())
        self.assertTrue(until(lambda:w.monitor.width()==w.root.width(),2))
        self.assertEqual(w.monitor.slider.geometry().getRect(),(14,855,1532,14))
        initial_graph=deepcopy(w.doc.data)
        QTest.keyClick(w,Qt.Key.Key_S)
        self.assertEqual(initial_graph,w.doc.data)
        with patch.object(w.monitor,"toggle") as toggle:
            QTest.mouseClick(w.monitor.canvas,Qt.MouseButton.LeftButton)
            self.assertTrue(until(lambda:toggle.called,1.5))
            toggle.assert_called_once_with()
        QTest.mouseDClick(w.monitor.canvas,Qt.MouseButton.LeftButton)
        self.assertFalse(w.monitor._focused)
        self.assertTrue(w.monitor._expanded)
        QTest.keyClick(w,Qt.Key.Key_Escape)
        self.assertFalse(w.monitor._expanded)
        self.assertFalse(w.monitor.slider.property("screening"))
        app.processEvents()
        self.assertEqual((w.split.sizes(),w.stack.sizes()),initial)

    def test_04b_focused_monitor_restores_its_page_and_volume(self):
        from studio import button_surfaces
        from studio.theme import ink
        if self.tour.panel:
            self.tour.finish()
        w=self.w
        def background():
            app.processEvents()
            return w.monitor.grab().toImage().pixelColor(1,1).name()
        initial=background()
        self.assertEqual(initial,ink.page.lower())
        for _ in range(2):
            w.focus_preview()
            self.assertEqual(background(),"#0a0a0a")
            with patch.object(button_surfaces,"rail",wraps=button_surfaces.rail) as draw:
                w.monitor.volume.grab()
                self.assertEqual(draw.call_args.args[0],"dark")
            w.focus_preview()
            self.assertEqual(background(),initial)
            with patch.object(button_surfaces,"rail",wraps=button_surfaces.rail) as draw:
                w.monitor.volume.grab()
                self.assertEqual(draw.call_args.args[0],"dark" if ink.dark else "light")

    def test_05_focused_cut_navigation(self):
        w=self.w
        w.doc.split(1.75)
        w.focus_preview()
        w.monitor.seek(1.75-1/100000)
        w.invoke("next_cut")
        self.assertEqual(w.doc.position,w.doc.duration)
        w.invoke("prev_cut")
        self.assertEqual(w.doc.position,1.75)
        w.invoke("prev_cut")
        self.assertEqual(w.doc.position,0.)
        w.monitor.restore_btn.click()
        self.assertFalse(w.monitor._focused)
        w.doc.undo()

    def test_06_crop_scrubs_current_cut_and_discards_stale_frames(self):
        from studio.crop_transport import read_frame,scrub_time,timestamp
        w=self.w
        m=w.monitor
        w.doc.split(1.)
        w.doc.split(3.)
        m.seek(1.15)
        m.start_crop()
        self.assertTrue(until(lambda:m.canvas.crop is not None))
        self.assertEqual(m.duration_label.text(),"/ 00:02.00")
        self.assertEqual(m.slider.toolTip(),"在当前片段内定位")
        crop=m.canvas.crop=[.1,.2,.7,.7]
        m.slider.setValue(0)
        self.assertEqual(w.doc.position,1.)
        for k in range(80):
            m.slider.setValue(1000+k*1211)
        m.slider.setValue(m.slider.maximum())
        self.assertAlmostEqual(w.doc.position,3.-1/600.)
        self.assertAlmostEqual(scrub_time(.001,2.,.001),2.0005)
        self.assertEqual(m.time_label.text(),"00:01.99")
        self.assertEqual(timestamp(3661.999),"61:01.99")
        self.assertTrue(until(lambda:m.crop_transport.active is None))
        self.assertEqual(m.canvas.crop,crop)
        self.assertEqual(m.canvas.crop_source,read_frame(w.doc.data["clips"][1]["path"],3.-1/600.))
        m.slider.setValue(1000)
        m.end_crop(False)
        self.assertTrue(until(lambda:m.crop_transport.active is None))
        self.assertIsNone(m.canvas.crop_source)
        self.assertEqual(w.doc.data["clips"][1]["crop"],[0.,0.,1.,1.])
        self.assertEqual(m.slider.toolTip(),"拖动定位")
        m.start_crop()
        m.seek(4.)
        self.assertTrue(until(lambda:m.crop_transport.active is None))
        self.assertIsNone(m.canvas.crop)
        w.doc.undo()
        w.doc.undo()

