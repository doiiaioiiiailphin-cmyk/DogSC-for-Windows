"""Exercise the real inspector widgets at measured SwiftUI wash sample times."""

from __future__ import annotations

import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import QAbstractAnimation, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

import ui_motion
from studio.document import Document
from studio.inspector import Inspector
from studio.disclosure_body import DisclosureBody
from studio.captions import CaptionStyle
from test_group_inspector import cases, fixture


class DisclosureMotion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        key = "dogsc.reducedMotion"
        self.addCleanup(self.app.setProperty, key, self.app.property(key))
        self.app.setProperty(key, False)
        self.doc = Document(fixture())
        self.ui = Inspector(self.doc)
        self.ui.resize(322, 645)
        self.ui.show()
        self.addCleanup(self.close)
        self.choose("primary")

    def close(self):
        self.ui.close()
        self.ui.deleteLater()
        self.process()

    def process(self):
        for _ in range(4):
            self.app.processEvents()

    def choose(self, scene):
        items = cases(self.doc)[scene] if isinstance(scene, str) else scene
        self.doc.choose(*items)
        self.ui.selection()
        self.process()

    def control(self, title):
        return next(
            b.disclosure
            for b in self.ui.content.findChildren(QPushButton)
            if b.isVisible() and b.property("accessibilityIdentifier") == "inspector.section." + title
        )

    def seek(self, view, ms):
        if view.motion.state() == QAbstractAnimation.State.Running:
            view.motion.pause()
        view.motion.setCurrentTime(ms)
        self.process()
        self.assertFalse(self.ui.grab().isNull())

    def assert_settled(self, view, expanded):
        self.assertEqual(view.motion.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(view.motion.current, float(expanded))
        self.assertEqual(view.opened, expanded)
        self.assertEqual(view.slot.isVisible(), expanded)
        self.assertEqual(self.ui.disclosures[view.key], expanded)
        self.assertTrue(view.slot.layout().isEnabled())
        self.assertFalse(view.slot.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertIsNone(view.slot.graphicsEffect())

    def test_header_uses_toolbar_wash_while_disclosing(self):
        view = self.control("画面")
        head = view.head
        surface = head._button_surface
        self.assertEqual(surface.style, "toolbarWide")
        self.assertEqual(surface.overlay.geometry(), head.rect())
        self.assertTrue(surface.overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        QTest.mouseMove(head,head.rect().center())
        QTest.qWait(220)
        self.assertGreater(surface.hot.current, .9)
        self.assertTrue(view.opened)
        QTest.mousePress(head,Qt.MouseButton.LeftButton)
        self.assertTrue(head.isDown())
        QTest.mouseRelease(head,Qt.MouseButton.LeftButton)
        self.assertFalse(view.opened)
        QTest.mouseMove(self.ui,self.ui.rect().topLeft())
        QTest.qWait(260)
        self.assertLess(surface.hot.current, .1)

    def test_original_clock_controls_opacity_arrow_and_live_layout(self):
        view = self.control("画面")
        original = view.slot.geometry()
        full = self.ui.content.height()
        position = self.ui.inputs["group_primary_padding"].geometry()
        ms = math.ceil(ui_motion.duration("wash") * 1000)
        QTest.mouseClick(view.head, Qt.MouseButton.LeftButton)
        self.assertEqual(view.motion.duration(), ms)
        self.assertEqual(view.motion.name, "wash")
        for tick in (16, 32, 64, 115):
            self.seek(view, tick)
            p = 1 - ui_motion.value("wash", tick * 0.001)
            self.assertAlmostEqual(view.fade.opacity(), p, places=6)
            self.assertEqual(view.slot.height(), max(0, round(p * (original.height() + 8)) - 8))
            self.assertEqual(view.arrow.size().toTuple(), (12, 12))
            self.assertEqual(self.ui.content.height(), self.ui.page_form.sizeHint().height())
            self.assertEqual(self.ui.inputs["group_primary_padding"].geometry(), position)
        self.seek(view, ms)
        self.assert_settled(view, False)
        self.assertEqual(view.slot.parentWidget().sizeHint().height(), 46)
        self.assertLess(self.ui.content.height(), full)
        view.head.click()
        self.seek(view, 32)
        self.assertAlmostEqual(view.fade.opacity(), ui_motion.value("wash", 0.032), places=6)
        self.assertEqual(self.ui.inputs["group_primary_padding"].geometry(), position)
        self.seek(view, ms)
        self.assert_settled(view, True)
        self.assertEqual(view.slot.geometry(), original)
        self.assertEqual(self.ui.content.height(), full)
        self.assertFalse(self.doc.undo_stack)

    def test_reversing_halfway_starts_from_current_presentation(self):
        view = self.control("画面")
        before = view.slot.geometry()
        view.head.click()
        self.seek(view, 45)
        progress, extent = view.motion.current, view.slot.height()
        self.assertGreater(progress, 0.0)
        self.assertLess(progress, 1.0)
        view.head.click()
        self.assertEqual(view.motion.current, progress)
        self.assertEqual(view.slot.height(), extent)
        self.seek(view, view.motion.duration())
        self.assert_settled(view, True)
        self.assertEqual(view.slot.geometry(), before)
        view.head.click()
        view.head.click()
        self.process()
        self.assert_settled(view, True)

    def test_reduce_motion_immediate_and_interrupt(self):
        view = self.control("画面")
        view.head.click()
        self.seek(view, 44)
        self.app.setProperty("dogsc.reducedMotion", True)
        view.head.click()
        self.assert_settled(view, True)
        view.head.click()
        self.assert_settled(view, False)
        view.head.click()
        self.assert_settled(view, True)

    def test_disclosure_identity_matches_selected_set(self):
        view = self.control("画面")
        view.head.click()
        self.seek(view, 22)
        self.ui.refresh(True)
        self.process()
        self.assert_settled(self.control("画面"), False)
        self.choose(list(reversed(cases(self.doc)["primary"])))
        self.assert_settled(self.control("画面"), False)
        self.choose("sticker")
        self.choose("primary")
        self.assert_settled(self.control("画面"), True)
        self.app.setProperty("dogsc.reducedMotion", True)
        self.control("画面").head.click()
        self.ui.home()
        self.choose("primary")
        self.assert_settled(self.control("画面"), True)

    def test_outset_and_reparented_segment_header(self):
        tilt = next(i for i in self.doc.items() if i.get("type") == "tilt")
        for selection, title in (([tilt], "空间姿态"), (self.doc.data["clips"][:1], "片段信息")):
            self.choose(selection)
            view = self.control(title)
            areas = view.head.geometry(), view.slot.geometry()
            for expanded in (False, True):
                view.head.click()
                self.seek(view, 55)
                self.seek(view, view.motion.duration())
                self.assert_settled(view, expanded)
            self.assertEqual((view.head.geometry(), view.slot.geometry()), areas)

    def test_shelf_content_and_header_share_the_standard_clock(self):
        events = []
        view = DisclosureBody("全部字幕的样式", False, events.append, bottom=0)
        self.addCleanup(view.close)
        style = CaptionStyle(self.doc)
        view.column.addWidget(style)
        view.resize(312, 312)
        view.show()
        self.process()
        self.assertEqual(view.header.height(), 44)
        self.assertFalse(style.isVisible())
        view.header.click()
        self.assertEqual(view.motion.name, "standard")
        self.assertTrue(style.isVisible())
        view.motion.pause()
        view.arrow.rotate.pause()
        for ms in (24, 50, 121):
            view.motion.setCurrentTime(ms)
            view.arrow.rotate.setCurrentTime(ms)
            self.process()
            amount = ui_motion.value("standard", ms * 0.001)
            self.assertAlmostEqual(view.arrow.rotate.current, amount)
            self.assertAlmostEqual(view.fade.opacity(), min(1, amount), places=5)
            self.assertEqual(view.clip.height(), round(view.inner.height() * amount))
            self.assertFalse(view.grab().isNull())
        view.header.click()
        self.assertAlmostEqual(view.motion.begin, amount)
        view.hide()
        self.assertIsNone(view.fade)
        self.assertTrue(view.clip.isHidden())
        self.app.setProperty("dogsc.reducedMotion", True)
        view.show()
        view.header.click()
        self.process()
        self.assertEqual(view.clip.height(), view.inner.height())
        self.assertEqual(style.geometry().topLeft().toTuple(), (10, 4))
        self.assertEqual(view.arrow.rotate.current, 1)
        self.assertEqual(events, [True, False, True])
