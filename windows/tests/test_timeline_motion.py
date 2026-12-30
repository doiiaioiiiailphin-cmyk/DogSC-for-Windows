"""Isolated replay checks for EditorPopover + AppSegmentedChoice.
No desktop capture, input, account, devices or project files.
"""
import os
from pathlib import Path
import sys
import unittest
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt, QRectF, QCoreApplication, QEvent
from PySide6.QtGui import QImage,QPainter
from PySide6.QtWidgets import QApplication,QWidget

import ui_motion
from ui_segment import thumb,track
from studio.popover import EditorPopover, reveal_popover

class NativeMotion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        if cls.app.platformName()!="offscreen":
            raise unittest.SkipTest("Requires isolated Qt offscreen plugin")

    def setUp(self):
        key="dogsc.reducedMotion"
        before=self.app.property(key)
        self.addCleanup(self.app.setProperty,key,before)
        self.app.setProperty(key,False)

    def test_reveal_source_matches_alpha_and_displacement(self):
        for edge,direction in (("top",-1),("leading",1)):
            dialog=QWidget(None,Qt.WindowType.FramelessWindowHint | Qt.WindowType.Popup)
            dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            dialog.setFixedSize(180,220)
            sample=QWidget(dialog)
            sample.setGeometry(30,35,120,160)
            sample.setStyleSheet("background:white;border:none")
            reveal_popover(dialog,edge)
            dialog.show()
            effect=dialog.graphicsEffect()
            effect.reveal.pause()
            self.app.processEvents()
            frame=dialog.geometry()
            try:
                for ms in (0,30,61,100,120,160,193):
                    effect.reveal.setCurrentTime(ms)
                    dialog.repaint()
                    self.app.processEvents()
                    # QWidget.grab bypasses top-level graphics effects. This
                    # reads the disposable test backing store only.
                    raster=dialog.screen().grabWindow(dialog.winId()).toImage()
                    self.assertEqual(dialog.geometry(),frame)
                    alpha=ui_motion.value("popoverFade",ms/1000.)*255
                    self.assertAlmostEqual(raster.pixelColor(90,120).alpha(),alpha,delta=1.5)
                    if ms>0:
                        value=ui_motion.value("popoverReveal",ms/1000.)
                        edge_y=next(y for y in range(220) if raster.pixelColor(90,y).alpha())
                        expected=35+(direction*5+2)*(1.-value)
                        self.assertAlmostEqual(edge_y,expected,delta=1.2)
                self.assertFalse(effect.isEnabled())
            finally:
                dialog.close()
                dialog.deleteLater()
                self.app.processEvents()

    def test_reduced_motion_omits_reveal(self):
        self.app.setProperty("dogsc.reducedMotion",True)
        w=QWidget()
        reveal_popover(w,"top")
        self.assertIsNone(w.graphicsEffect())

    def test_popup_surface_survives_scrollarea_polish(self):
        host=QWidget()
        host.setStyleSheet("QWidget {color: #181C24; font-size: 12px;}")
        host.resize(340,56)
        host.show()
        self.addCleanup(host.close)
        for color in ("#222222","#ffffff"):
            content=QWidget()
            content.setFixedSize(264,76)
            popup=EditorPopover(host,content,edge="bottom",fill=color).popup()
            self.app.processEvents()
            image=popup.grab().toImage()
            self.assertEqual(image.pixelColor(180,40).name(),color)
            self.assertEqual(image.pixelColor(0,0).alpha(),0)
            popup.close()
            QCoreApplication.sendPostedEvents(popup,QEvent.Type.DeferredDelete)

    def test_owner_teardown_then_immediate_open_without_event_loop(self):
        # Two short-lived popup owners previously hit an access violation in
        # processEvents when a fresh animated popup processed queued events.
        from shiboken6 import isValid
        def transient(animated):
            host=QWidget()
            host.resize(290,56)
            host.show()
            body=QWidget()
            body.setFixedSize(235,78)
            pop=EditorPopover(host,body,edge="bottom",animates_entrance=animated).popup()
            self.app.processEvents()
            events=[]
            pop.dismissed.connect(lambda:events.append("closed"))
            pop.close()
            host.close()
            self.assertEqual(events,["closed"])
            self.assertIsNone(pop.anchor)
            self.assertIsNone(pop._owner)
            self.assertFalse(pop._schedule.isActive())
            if animated:
                animation=pop.graphicsEffect().reveal
                self.assertEqual(animation.state(),animation.State.Stopped)
            return pop
        retired=[]
        for i in range(32):
            retired.append(transient(bool(i%2)))
        self.app.processEvents()
        for pop in retired:
            if isValid(pop):
                QCoreApplication.sendPostedEvents(pop,QEvent.Type.DeferredDelete)
            self.assertFalse(isValid(pop))

    def test_unscaled_native_surfaces(self):
        for dark in (False,True):
            for scale in (1,2):
                for painter,key,rect in [(thumb,"thumb-86",QRectF(6,6,86,26)),
                                         (track,"track-262",QRectF(0,0,262,30))]:
                    src=ui_motion.plate(key,dark,scale)
                    fmt=QImage.Format.Format_ARGB32_Premultiplied
                    dest=QImage(src.size(),fmt)
                    dest.setDevicePixelRatio(scale)
                    dest.fill(Qt.GlobalColor.transparent)
                    with QPainter(dest) as p:
                        painter(p,rect,dark)
                    expected=src.convertToFormat(fmt)
                    self.assertEqual(bytes(dest.constBits()),bytes(expected.constBits()))

