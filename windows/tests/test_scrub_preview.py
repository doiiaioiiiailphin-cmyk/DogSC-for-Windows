"""Scrub the actual offscreen controls against a slow, time-varying H.264 source."""
from __future__ import annotations

from concurrent.futures import wait
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE","1")
sys.path[:0]=[str(Path(__file__).resolve().parents[i]) for i in (0,1)]
from PySide6.QtCore import Qt, QPoint, QEvent, QEventLoop, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from engine import Renderer
from studio import jobs
from test_studio import Host, app, make_video, until


def slow(fn,delay=.075):
    def invoke(*args,**kwargs):
        time.sleep(delay)
        return fn(*args,**kwargs)
    return invoke


def process(ms=16):
    # Use the application's own Qt loop so the Python decoder gets time
    # between pointer events, as it does in QApplication.exec().
    loop=QEventLoop()
    QTimer.singleShot(ms,loop.quit)
    loop.exec()


def red(image):
    return image.pixelColor(image.width()//2,image.height()//2).red()


class ScrubPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("requires isolated offscreen Qt")
        cls.tmp=tempfile.TemporaryDirectory()
        cls.base=root=Path(cls.tmp.name)
        cls.movie=root/"变化的色块.mp4"
        # Uniform red ramp under the centre sample. Moving white mark at top.
        make_video(cls.movie,640,360,5,30)
        cls.host=Host(app,root/"prefs",root/"recordings")
        for key,value in {"recorder/introduced":True,"recorder/show_guide":False,
                          "onboarding.tour.editor.completed":True,
                          "onboarding.editor.exportPreferences.v1.seen":True,
                          "edit/autosave":False,"updates/auto":False,"cache/enabled":False,
                          "ui/theme":"light","ui/language":"zh"}.items():
            cls.host.settings.setValue(key,value)
        assert cls.host.open_file(cls.movie)
        cls.host.editor.monitor.output.setMuted(True)
        cls.host.editor.resize(1280,780)
        QTest.qWait(200)

    @classmethod
    def tearDownClass(cls):
        cls.host.editor._force=True
        cls.host.quit_app()
        _,pending=wait([job.future for job in list(jobs.done)],timeout=10)
        if pending:
            raise TimeoutError("unreleased preview jobs")
        app.processEvents()
        cls.tmp.cleanup()

    def setUp(self):
        self.w=w=self.host.editor
        self.m=m=w.monitor
        self.t=t=w.timeline
        m.pause()
        t.fit()
        t.snapping=False
        t.hover_enabled=False
        old=m.canvas.frame
        m.seek(.4)
        self.assertTrue(until(lambda: m.canvas.frame is not None and m.canvas.frame is not old))

    def test_first_frame_and_late_replay_after_seek(self):
        m=self.m
        with patch.object(m.preview,"submit"):
            m.seek(m.doc.duration)
            m.play()
            old=m.epoch
            self.assertEqual(m.starting_epoch,old)
            self.assertFalse(m.clock.isActive())
            m.seek(.35)
            m._show_frame(m.canvas.frame,0.,m.render_rev,old)
            self.assertFalse(m.playing)
            self.assertAlmostEqual(m.doc.position,.35)
            m.play()
            m._show_frame(m.canvas.frame,0.,m.render_rev,old)
            self.assertFalse(m.clock.isActive())
            m._show_frame(m.canvas.frame,.35,m.render_rev,m.epoch)
            self.assertIsNone(m.starting_epoch)
            self.assertTrue(m.clock.isActive())
            m.pause()

    def test_timeline_thumb_reverses_from_presented_position(self):
        saved=app.property("dogsc.reducedMotion")
        app.setProperty("dogsc.reducedMotion",False)
        self.addCleanup(app.setProperty,"dogsc.reducedMotion",saved)
        bar=self.w.mode_thumb
        buttons=self.w.buttons
        buttons["select"].click()
        bar.slide.setCurrentTime(bar.slide.duration())
        buttons["hand"].click()
        bar.slide.setCurrentTime(70)
        x=bar.presented().x()
        self.assertLess(buttons["select"].x(),x)
        self.assertLess(x,buttons["hand"].x())
        buttons["cut"].click()
        self.assertAlmostEqual(bar.presented().x(),x)
        app.setProperty("dogsc.reducedMotion",True)
        buttons["select"].click()
        self.assertEqual(bar.presented().x(),buttons["select"].x())

    def scrub(self,mode,*,playing=False):
        m,t=self.m,self.t
        target=m.slider if mode=="progress" else t
        def point(f):
            if mode=="progress":
                return QPoint(round(f*target.width()),target.height()//2)
            if mode=="overviewSeek":
                return QPoint(round(t.left+f*t.span),t.height()-8)
            return QPoint(round(t.x(f*m.doc.duration)),31)
        if playing:
            m.play()
            self.assertTrue(m.playing)
        start=m.doc.position/m.doc.duration if mode=="head" else .18
        rendered=[]
        def frame(image,when,seq,epoch):
            if epoch==m.epoch and seq==m.render_rev:
                rendered.append((when,red(image)))
        m.preview.frame.connect(frame)
        try:
            with patch.object(Renderer,"render",slow(Renderer.render)):
                QTest.mousePress(target,Qt.LeftButton,pos=point(start))
                try:
                    readings=[]
                    for i in range(32):
                        f=.23+i*.019
                        QTest.mouseMove(target,point(f))
                        process()
                        readings.append(red(m.canvas.frame))
                    down=m.doc.position
                    active=m.playing
                finally:
                    QTest.mouseRelease(target,Qt.LeftButton,pos=point(.63))
                final=m.doc.position
                self.assertTrue(until(lambda: rendered and abs(rendered[-1][0]-final)<.00001))
                self.assertAlmostEqual(down,5*(.23+31*.019),delta=.05)
                self.assertAlmostEqual(final,5*.63,delta=.05)
                self.assertAlmostEqual(m.doc.position,final,places=6)
                self.assertEqual(red(m.canvas.frame),rendered[-1][1])
                self.assertGreater(red(m.canvas.frame),120)
                if os.getenv("DOGSC_SCRUB_TRACE"):
                    print(mode,"down",round(down,3),"release",round(final,3),"red",readings,
                          "frames",[(round(t,3),r) for t,r in rendered])
                self.assertGreaterEqual(len(set(readings)),3,(mode,readings))
                self.assertFalse(active)
                self.assertFalse(m.playing)
        finally:
            m.preview.frame.disconnect(frame)
            m.pause()

    def test_programme_progress(self):
        self.scrub("progress")

    def test_ruler_while_playing(self):
        self.scrub("ruler",playing=True)

    def test_head_while_playing(self):
        self.scrub("head",playing=True)

    def test_bottom_overview(self):
        self.scrub("overviewSeek")

    def test_while_playing_programme_drag_ends_paused(self):
        self.scrub("progress",playing=True)

    def test_commit_only_an_acquired_drag_including_return_to_origin(self):
        # EditorTimelineLayout.handleRulerPointer keeps a tap on the existing
        # playhead inert, then honors every coordinate once a drag is acquired.
        t,m=self.t,self.m
        p=QPoint(round(t.x(m.doc.position)),31)
        m.play()
        QTest.mouseClick(t,Qt.LeftButton,pos=p)
        self.assertTrue(m.playing)
        QTest.mousePress(t,Qt.LeftButton,pos=p)
        try:
            QTest.mouseMove(t,QPoint(round(t.x(3.)),31))
            self.assertTrue(m.scrubbing)
            self.assertAlmostEqual(m.doc.position,3.,delta=.025)
        finally:
            QTest.mouseRelease(t,Qt.LeftButton,pos=p)
        self.assertFalse(m.playing)
        self.assertAlmostEqual(m.doc.position,.4,delta=.025)
        m._tick()
        self.assertAlmostEqual(m.doc.position,.4,delta=.025)

    def test_drag_outside_clamps_and_follows_until_release(self):
        m=self.m
        rail=m.slider
        QTest.mousePress(rail,Qt.LeftButton,pos=rail.rect().center())
        try:
            app.sendEvent(rail,QEvent(QEvent.Type.Leave))
            outside=QPoint(rail.width()+80,rail.height()+12)
            app.sendEvent(rail,QMouseEvent(QEvent.Type.MouseMove,outside,outside,
                                           Qt.NoButton,Qt.LeftButton,Qt.NoModifier))
            self.assertTrue(m.scrubbing)
            self.assertEqual(m.doc.position,m.doc.duration)
            self.assertTrue(until(lambda:red(m.canvas.frame)>190))
        finally:
            left=QPoint(-60,6)
            app.sendEvent(rail,QMouseEvent(QEvent.Type.MouseButtonRelease,left,left,
                                           Qt.LeftButton,Qt.NoButton,Qt.NoModifier))
        self.assertFalse(m.scrubbing)
        self.assertFalse(rail.isSliderDown())
        self.assertEqual(m.doc.position,0.)
        self.assertTrue(until(lambda:red(m.canvas.frame)<64))

    def test_lost_capture_finalizes_both_controls(self):
        m,t=self.m,self.t
        for control in (m.slider,t):
            for kind in (QEvent.Type.UngrabMouse,QEvent.Type.WindowDeactivate,QEvent.Type.Hide):
                with self.subTest(control=type(control).__name__,kind=kind):
                    a=(control.rect().center() if control==m.slider
                       else QPoint(round(t.x(m.doc.position)),31))
                    b=QPoint(round(t.x(3.4 if m.doc.position<3. else 1.7)),31)
                    QTest.mousePress(control,Qt.LeftButton,pos=a)
                    try:
                        QTest.mouseMove(control,b if control==t else QPoint(control.width()*3//4,7))
                        self.assertTrue(m.scrubbing)
                        mid=m.epoch
                        position=m.doc.position
                        app.sendEvent(control,QEvent(kind))
                        self.assertFalse(m.scrubbing)
                        self.assertGreater(m.epoch,mid)
                        self.assertFalse(m.slider.isSliderDown())
                        self.assertIsNone(t.drag)
                    finally:
                        QTest.mouseRelease(control,Qt.LeftButton,pos=a)
                    self.assertEqual(m.doc.position,position)

    def test_stale_failed_or_successful_decodes_do_not_replace_final(self):
        m=self.m
        bad=m.canvas.frame
        started,release=threading.Event(),threading.Event()
        actual=Renderer.render
        def lose_intermediate(renderer,t,*args,**kwargs):
            if 1.8<t<2.2 and not started.is_set():
                started.set()
                if not release.wait(3):
                    raise TimeoutError("test did not release decoder")
                raise RuntimeError("discarded intermediate frame")
            return actual(renderer,t,*args,**kwargs)
        rail=m.slider
        with patch.object(Renderer,"render",lose_intermediate):
            QTest.mousePress(rail,Qt.LeftButton,pos=QPoint(rail.width()*2//5,7))
            try:
                self.assertTrue(until(started.is_set))
                mid=m.epoch
            finally:
                QTest.mouseRelease(rail,Qt.LeftButton,pos=QPoint(rail.width()*4//5,7))
                release.set()
            self.assertTrue(until(lambda:red(m.canvas.frame)>160))
            self.assertEqual(m.canvas.message,"")
            final=m.canvas.frame
            m.preview.frame.emit(bad,2.,m.render_rev,mid)
            m.preview.failed.emit("expired",m.render_rev,mid)
            app.processEvents()
            self.assertIs(m.canvas.frame,final)
            self.assertEqual(m.canvas.message,"")
            self.assertAlmostEqual(m.doc.position,4.,delta=.02)

    def test_crop_updates_during_drag_and_holds_exact_last_frame(self):
        from studio import crop_transport
        m=self.m
        m.start_crop()
        self.assertTrue(until(lambda:m.canvas.crop is not None))
        self.addCleanup(m.end_crop,False)
        rail=m.slider
        with patch.object(crop_transport,"read_frame",slow(crop_transport.read_frame)):
            QTest.mousePress(rail,Qt.LeftButton,pos=QPoint(rail.width()//8,7))
            readings=[]
            try:
                for i in range(28):
                    QTest.mouseMove(rail,QPoint(round(rail.width()*(.2+i*.023)),7))
                    process()
                    readings.append(red(m.canvas.crop_source))
            finally:
                QTest.mouseRelease(rail,Qt.LeftButton,pos=QPoint(rail.width(),7))
            self.assertTrue(until(lambda:m.crop_transport.active is None))
        self.assertGreaterEqual(len(set(readings)),3,readings)
        self.assertAlmostEqual(m.doc.position,5.-1./600)
        self.assertEqual(m.canvas.crop_source,crop_transport.read_frame(str(self.movie),m.doc.position))

    def test_hover_is_continuous_without_moving_playhead(self):
        m=self.m
        old=red(m.canvas.frame)
        readings=[]
        with patch.object(Renderer,"render",slow(Renderer.render)):
            for i in range(28):
                m.skim(1.+i*.1)
                process()
                readings.append(red(m.canvas.frame))
            m.skim(-1.)
            self.assertTrue(until(lambda:red(m.canvas.frame)==old))
        self.assertGreaterEqual(len(set(readings)),3,readings)
        self.assertEqual(m.doc.position,.4)

    def test_trim_preview_is_live_and_cancel_restores_unchanged_clock(self):
        m,t=self.m,self.t
        d=m.doc
        key=d.data["clips"][0]["id"]
        initial=len(d.undo_stack)
        t.repaint()
        span=next(rect for rect,item in t.slots if item["id"]==key)
        point=QPoint(round(span.right()-3),round(span.center().y()))
        first=red(m.canvas.frame)
        with patch.object(Renderer,"render",slow(Renderer.render)):
            QTest.mousePress(t,Qt.LeftButton,pos=point)
            readings=[]
            try:
                for i in range(28):
                    QTest.mouseMove(t,QPoint(round(t.x(4.7-.1*i)),point.y()))
                    process()
                    readings.append(red(m.canvas.frame))
                self.assertTrue(m.scrubbing)
                self.assertTrue(m.canvas.skimming)
                self.assertLess(t.primary_draft.preview,2.1)
            finally:
                t.cancel_drag()
                QTest.mouseRelease(t,Qt.LeftButton,pos=point)
            self.assertTrue(until(lambda:red(m.canvas.frame)==first))
        self.assertGreaterEqual(len(set(readings)),3,readings)
        self.assertFalse(m.scrubbing)
        self.assertFalse(m.canvas.skimming)
        self.assertEqual(d.position,.4)
        self.assertEqual(d.duration,5.)
        self.assertEqual(len(d.undo_stack),initial)

    def test_source_video_has_its_own_scrub_clock_and_resumes(self):
        from studio.asset_bin import DURATION
        w=self.w
        w.switch("media")
        w.library.refresh()
        shelf=w.library.shelf
        shelf.layout_mode(True)
        view=shelf.view
        view.output.setMuted(True)
        self.assertTrue(until(lambda:view.count() and view.item(0).data(DURATION)))
        self.addCleanup(view.stop)
        point=view.visualItemRect(view.item(0)).center()
        QTest.mouseClick(view.viewport(),Qt.LeftButton,pos=point)
        self.assertTrue(until(lambda:view.session is not None))
        session=view.session
        self.assertTrue(until(lambda:session.delivered==session.epoch))
        rail=session.preview_view.progress
        session.audition()
        with patch.object(Renderer,"render",slow(Renderer.render)):
            QTest.mousePress(rail,Qt.LeftButton,pos=QPoint(rail.width()//7,7))
            readings=[]
            try:
                for i in range(28):
                    QTest.mouseMove(rail,QPoint(round(rail.width()*(.2+i*.023)),7))
                    process()
                    readings.append(red(session.preview_view.wave.pixmap().toImage()))
            finally:
                QTest.mouseRelease(rail,Qt.LeftButton,pos=QPoint(rail.width()//2,7))
            self.assertTrue(session.playing)
            self.assertAlmostEqual(session.position,2.5,delta=.02)
            self.assertTrue(until(lambda:session.delivered==session.epoch and session.position>2.55))
            session.pause()
        self.assertGreaterEqual(len(set(readings)),3,readings)
        self.assertEqual(w.doc.position,.4)
        self.assertFalse(session.scrubbing)

    def test_switch_during_decode_releases_old_monitor(self):
        other=self.base/"另一个项目.mp4"
        make_video(other,640,360,3,30)
        m=self.m
        rail=m.slider
        worker=m.preview.thread
        with patch.object(Renderer,"render",slow(Renderer.render,.18)):
            QTest.mousePress(rail,Qt.LeftButton,pos=QPoint(rail.width()*4//5,7))
            process()
            self.assertTrue(m.scrubbing)
            self.assertTrue(self.host.open_file(other))
            self.addCleanup(self.host.open_file,self.movie)
            fresh=self.host.editor.monitor
            fresh.output.setMuted(True)
            self.assertTrue(m.closed)
            self.assertFalse(m.scrubbing)
            self.assertFalse(worker.is_alive())
            self.assertTrue(until(lambda:fresh.canvas.frame is not None))
            self.assertLess(red(fresh.canvas.frame),64)
            self.assertEqual(fresh.doc.position,0.)
            self.assertEqual(fresh.canvas.message,"")


if __name__=="__main__":
    unittest.main()

