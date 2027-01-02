"""Inspector transitions with real Qt controls and isolated synthetic media."""
from types import SimpleNamespace
import unittest

import test_editor_actions as fixture
from test_studio import app, QTest
from PySide6.QtCore import QAbstractAnimation, QPoint, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget
from studio.inspector import Switch
from studio.segmented import Segments


class ControlHandoff(unittest.TestCase):
    def setUp(self):
        self.panel = QWidget()
        self.panel.resize(340, 120)
        self.panel.show()
        self.addCleanup(self.panel.close)
        self.addCleanup(app.setProperty, "dogsc.reducedMotion", app.property("dogsc.reducedMotion"))
        app.setProperty("dogsc.reducedMotion", False)

    def test_switch_rebuild_and_reverse_keep_the_same_sample(self):
        registry = {}

        def mount(state):
            control = Switch(state, registry, "test")
            control.setParent(self.panel)
            control.show()
            return control

        first = mount(False)
        first.click()
        first.film.setCurrentTime(43)
        sample = first.film.frame(False)
        first.hide()
        second = mount(True)
        self.assertEqual(second.film.currentTime(), 43)
        self.assertEqual(second.film.frame(False), sample)
        second.click()
        self.assertEqual(second.film.frame(False), sample)
        second.hide()
        third = mount(False)
        self.assertEqual(third.film.direction(), QAbstractAnimation.Direction.Backward)
        self.assertEqual(third.film.frame(False), sample)
        third.film.setCurrentTime(0)
        self.assertFalse(registry)

    def test_reversed_thumb_survives_rebuild_without_leaking_to_another_row_or_clip(self):
        owner = SimpleNamespace(doc=SimpleNamespace(selection=["one"]), page="clip", inputs={})

        def mount(value, key="choice"):
            control = Segments([(1, "A", ""), (2, "B", "")], value, lambda _: None, owner)
            control.setParent(self.panel)
            control.setGeometry(0, 0, 210, 30)
            owner.inputs[key] = control
            control.show()
            return control

        original = mount(1)
        original.buttons[2].click()
        original.slide.setCurrentTime(43)
        original.buttons[1].click()
        original.slide.setCurrentTime(20)
        position = original.presented(1)
        original.hide()
        self.assertIsNone(mount(1, "other").origin)
        rebuilt = mount(1)
        self.assertEqual(rebuilt.slide.currentTime(), 20)
        self.assertEqual(rebuilt.presented(1), position)
        rebuilt.hide()
        owner.doc.selection = ["two"]
        self.assertIsNone(mount(1).origin)


class TabPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.Actions.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.Actions.tearDownClass.__func__(cls)

    def setUp(self):
        fixture.Actions.setUp(self)
        self.ui = self.w.inspector
        self.addCleanup(app.setProperty, "dogsc.reducedMotion", app.property("dogsc.reducedMotion"))
        app.setProperty("dogsc.reducedMotion", False)

    def test_overview_rise_and_reverse_have_no_empty_form(self):
        ui = self.ui
        ui.home()
        QTest.qWait(30)
        ui.home_rows["mockup"].click()
        layer = ui.navigation
        self.assertTrue(layer.isVisible())
        self.assertIsNotNone(layer.origin)
        self.assertTrue(ui.stage.isVisible())
        self.assertGreaterEqual(layer.animation.duration(), 335)
        layer.animation.setCurrentTime(65)
        fraction = layer.fraction
        self.assertTrue(0 < fraction < 1)
        ui.back.click()
        self.assertAlmostEqual(layer.fraction, fraction)
        self.assertTrue(ui.home_rows["mockup"].isVisible())
        layer.animation.setCurrentTime(layer.animation.duration())
        self.assertFalse(layer.isVisible())
        app.setProperty("dogsc.reducedMotion", True)
        ui.home_rows["mockup"].click()
        self.assertFalse(layer.isVisible())
        self.assertTrue(ui.stage.isVisible())

    def test_return_preserves_moving_header_until_the_sheet_leaves(self):
        ui = self.ui
        if len(self.doc.data["clips"]) == 1:
            self.doc.split(1.8)
        ui.home()
        QTest.qWait(30)
        ui.home_rows["mockup"].click()
        layer = ui.navigation
        layer.animation.setCurrentTime(layer.animation.duration())
        self.assertTrue(ui.badge.isVisible())
        badge = QRect(ui.badge.mapTo(ui, QPoint()), ui.badge.size())
        line = QRect(0, ui.viewport.y() - 1, ui.width(), 1)
        def pixels(widget, rect):
            return widget.grab(rect).toImage().convertToFormat(QImage.Format.Format_RGB32)
        expected = [pixels(ui, rect) for rect in (badge, line)]
        ui.back.click()
        self.assertIsNotNone(layer.origin)
        layer.animation.pause()
        try:
            for progress in (.5, .06):
                layer.present(progress)
                shift = round((1 - progress) * (layer.origin.y() - 25))
                for rect, image in zip((badge, line), expected):
                    self.assertEqual(pixels(layer, rect.translated(0, shift)), image)
        finally:
            layer.clear()

    def test_background_keeps_header_and_reverses_in_place(self):
        ui = self.ui
        ui.show_page("canvas")
        QTest.qWait(30)
        tabs, stage = ui.tabs, ui.stage
        tabs.buttons["pattern"].click()
        tabs.buttons["dynamic"].click()
        swap = ui.viewport._tab_swap
        self.assertEqual(swap.shift, 12)
        self.assertEqual(swap.animation.duration(), 175)
        swap.animation.pause()
        QTest.qWait(25)
        swap.animation.setCurrentTime(105)
        self.assertFalse(swap.arriving.isNull())
        self.assertTrue(0 < swap.progress < 1)
        self.assertIs(ui.tabs, tabs)
        self.assertIs(ui.stage, stage)
        tabs.buttons["pattern"].click()
        self.assertEqual(ui.viewport._tab_swap.shift, -12)
        self.assertFalse(swap.isVisible())
        app.setProperty("dogsc.reducedMotion", True)
        tabs.buttons["custom"].click()
        self.assertIsNone(ui.viewport._tab_swap)
        self.assertNotIn("pattern_scale", ui.inputs)

    def test_clip_and_camera_move_tabs_keep_their_controls(self):
        ui = self.ui
        self.doc.choose(self.doc.data["clips"][0])
        self.w.changed_selection()
        QTest.qWait(25)
        tabs = ui.inputs["clip_panes"]
        tabs.buttons[True].click()
        self.assertIs(ui.inputs["clip_panes"], tabs)
        self.assertEqual(ui.viewport._tab_swap.animation.name, "snappy")
        ui.home()
        self.assertIsNone(ui.viewport._tab_swap)
        ui.motion_mode = "zoom"
        ui.show_page("motion")
        QTest.qWait(25)
        selector = ui.inputs["motion_type"]
        selector.buttons["tilt"].click()
        self.assertIs(ui.inputs["motion_type"], selector)
        self.assertIs(ui.stage, ui.inputs["screen_stage"])
        QTest.qWait(25)
        ui.inputs["add_tilt"].click()
        QTest.qWait(100)
        pages = ui.inputs["motion_pages"]
        for key in ("timing", "effects", "framing"):
            pages.buttons[key].click()
            self.assertIs(ui.inputs["motion_pages"], pages)
            self.assertEqual(ui.shot_page, key)
            self.assertEqual(ui.compare_button.isVisible(), key == "effects")
            self.assertEqual(ui.viewport._tab_swap.animation.name, "snappy")
        ui.home()
        self.assertIsNone(ui.viewport._tab_swap)
