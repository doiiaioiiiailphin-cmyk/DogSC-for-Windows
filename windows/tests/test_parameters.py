"""EditorSlider and EditorInspectorParameterReadout interaction contracts."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import QPoint, QPointF, Qt, QEvent
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import ui_motion
from studio.document import Document
from studio.inspector import Inspector, ValueBox
from studio.parameters import parameter_label
from studio.theme import ink
from test_group_inspector import cases, fixture

LEFT = Qt.MouseButton.LeftButton


class InspectorParameters(unittest.TestCase):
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
        self.ui.activateWindow()
        self.addCleanup(self.close)
        self.choose(cases(self.doc)["primary"])

    def close(self):
        self.ui.close()
        self.ui.deleteLater()
        self.process()

    def process(self):
        for _ in range(4):
            self.app.processEvents()

    def choose(self, items):
        self.doc.choose(*items)
        self.ui.selection()
        self.process()

    def readout(self, key):
        bar = self.ui.inputs[key]
        return next(
            w for w in self.ui.content.findChildren(ValueBox) if w.isVisible() and getattr(w, "bar", None) is bar
        )

    def test_widths_follow_native_measurements_without_moving_track(self):
        field = self.readout("group_primary_scale")
        bar = field.bar
        geometry = bar.geometry()
        right = field.geometry().right()
        for amount, width in ((125, 52), (150, 45), (300, 44), (109, 52)):
            bar.setValue(amount)
            self.process()
            self.assertEqual(field.size().toTuple(), (width, 26))
            self.assertEqual(field.geometry().right(), right)
            self.assertEqual(bar.geometry(), geometry)
        self.choose(cases(self.doc)["zoom"])
        field = self.readout("group_zoom_scale")
        self.assertEqual((field.text(), field.width()), ("—", 44))
        field.bar.setValue(211)
        self.process()
        self.assertEqual((field.text(), field.width()), ("2.11×", 52))

    def test_readout_follows_replaced_spacer_during_layout_rebuild(self):
        from shiboken6 import delete

        self.choose(cases(self.doc)["sticker"][:1])
        field = self.readout("opacity")
        row = field.row
        gap = row.indexOf(field) - 1
        self.assertIsNotNone(row.itemAt(gap).spacerItem())
        # The layout can release its items before deleteLater runs on the
        # editor. Both a late readout refresh and a value update must be safe.
        delete(row.takeAt(gap))
        field.readout.refresh()
        field.fit_number("1%")
        row.insertSpacing(gap, 23)
        field.readout.refresh()
        self.assertEqual(row.itemAt(gap).sizeHint().width() + field.width(), 52)
        self.assertFalse(self.doc.dirty)

    def test_hidden_readout_drops_queued_refresh_and_refreshes_when_shown(self):
        self.choose(cases(self.doc)["sticker"][:1])
        field = self.readout("opacity")
        callbacks = []
        refresh = field.readout.refresh

        def record():
            callbacks.append(field.isVisible())
            refresh()

        field.readout.refresh = record
        field.hide()
        field.show()
        field.setFocus()
        field.clearFocus()
        field.hide()
        self.process()
        self.assertEqual(callbacks, [])
        field.show()
        self.process()
        self.assertTrue(callbacks)
        self.assertTrue(all(callbacks))
        self.assertFalse(self.doc.dirty)

    def test_parameter_titles_shrink_chinese_and_english_before_elision(self):
        self.addCleanup(setattr, ink, "language", ink.language)
        ink.language = "zh"
        for text in ("背景不透明度", "整体不透明度"):
            label = parameter_label(text)
            self.assertAlmostEqual(label.point_size, 64 / 6)
            self.assertEqual(label.width(), 64)
            self.assertEqual(label.text(), text)
        self.assertEqual(parameter_label("圆角").point_size, 13.0)
        self.assertEqual(parameter_label("背景及整体不透明度").point_size, 9.75)
        ink.language = "en"
        self.assertEqual(parameter_label("Opacity").point_size, 13.0)
        self.assertEqual(parameter_label("Surround Dimming").point_size, 9.75)
        self.assertLess(parameter_label("Vertical Position").point_size, 13.0)
        self.assertEqual(parameter_label("Background Blur").width(), 88)

    def test_return_and_f2_start_exact_entry_with_a_separate_confirmation(self):
        for key in (Qt.Key.Key_Return, Qt.Key.Key_F2):
            field = self.readout("group_primary_scale")
            field.setFocus()
            QTest.keyClick(field, key)
            self.process()
            self.assertTrue(field.readout.active)
            self.assertTrue(field.readout.draft.hasSelectedText())
            self.assertEqual(field.readout.draft.geometry().getRect(), (7, 6, field.width() - 14, 15))
            QTest.keyClicks(field.readout.draft, "1.35")
            QTest.keyClick(field.readout.draft, Qt.Key.Key_Return)
            self.process()
            self.assertFalse(field.readout.active)
            self.assertEqual(field.text(), "1.35×")
            self.assertIsNone(self.doc._gesture)

    def test_release_supersedes_last_move_and_keeps_initial_grab_offset(self):
        bar = self.ui.inputs["group_primary_padding"]
        travel = bar.width() - 14
        original = bar.fraction(bar._precise)
        point = QPoint(round(7 + original * travel) + 9, 14)
        QTest.mousePress(bar, LEFT, pos=point)
        self.assertFalse(self.doc.dirty)
        QTest.mouseMove(bar, point + QPoint(19, 0))
        QTest.mouseRelease(bar, LEFT, pos=point + QPoint(30, 0))
        expected = bar.from_position(original + 30 / travel)
        self.assertAlmostEqual(bar._precise, expected)
        self.assertAlmostEqual(self.doc.selected()[0]["style"]["padding"], expected / 10.8)
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.assertIsNone(self.doc._gesture)

    def test_second_click_reset_and_unrelated_action_have_distinct_undo_rules(self):
        field = self.readout("group_primary_scale")
        bar = field.bar
        bar.setValue(300)
        point = QPoint(80, 14)
        QTest.mouseClick(bar, LEFT, pos=point)
        QTest.mouseDClick(bar, LEFT, pos=point)
        QTest.mouseRelease(bar, LEFT, pos=point)
        self.assertEqual(field.text(), "1×")
        self.assertEqual(len(self.doc.undo_stack), 2)
        self.doc.undo()
        self.assertEqual(self.doc.selected()[0]["style"]["scale"], 3.0)
        self.choose(cases(self.doc)["primary"])
        bar = self.ui.inputs["group_primary_scale"]
        QTest.mouseClick(bar, LEFT, pos=point)
        first = self.doc.selected()[0]["style"]["scale"]
        with self.doc.edit("title"):
            self.doc.data["title"] = "Another"
        count = len(self.doc.undo_stack)
        QTest.mouseDClick(bar, LEFT, pos=point)
        QTest.mouseRelease(bar, LEFT, pos=point)
        self.assertEqual(len(self.doc.undo_stack), count + 1)
        self.doc.undo()
        self.assertEqual(self.doc.data["title"], "Another")
        self.assertAlmostEqual(self.doc.selected()[0]["style"]["scale"], first)

    def test_second_press_moving_more_than_three_points_is_a_drag(self):
        bar = self.ui.inputs["group_primary_x"]
        point = QPoint(27, 14)
        QTest.mouseClick(bar, LEFT, pos=point)
        QTest.mouseDClick(bar, LEFT, pos=point)
        QTest.mouseMove(bar, point + QPoint(12, 0))
        QTest.mouseRelease(bar, LEFT, pos=point + QPoint(12, 0))
        self.assertAlmostEqual(self.doc.selected()[0]["style"]["x"], (39 - 7) / (bar.width() - 14))
        self.assertNotEqual(bar.value(), bar.default)
        self.assertEqual(len(self.doc.undo_stack), 2)

    def test_arrow_steps_in_physical_travel_and_keyboard_focus(self):
        bar = self.ui.inputs["group_primary_scale"]
        original = bar.fraction(bar._precise)
        QTest.keyClick(bar, Qt.Key.Key_Right)
        self.assertAlmostEqual(bar.fraction(bar._precise), original + 0.01)
        QTest.keyClick(bar, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(bar.fraction(bar._precise), original + 0.11)
        QTest.keyClick(bar, Qt.Key.Key_Left, Qt.KeyboardModifier.ControlModifier)
        self.assertAlmostEqual(bar.fraction(bar._precise), original + 0.11)
        self.assertEqual(len(self.doc.undo_stack), 2)
        self.assertIsNone(self.doc._gesture)

    def test_measured_hover_drag_and_reduced_motion(self):
        field = self.readout("group_primary_scale")
        bar = field.bar
        p = QPointF(2, 4)
        self.app.sendEvent(bar, QEvent(QEvent.Type.Leave))
        bar.engaged.setCurrentTime(bar.engaged.duration())
        self.app.sendEvent(bar, QEnterEvent(p, p, p))
        bar.engaged.setCurrentTime(25)
        self.assertAlmostEqual(bar.engaged.current, ui_motion.value("micro", 0.025))
        QTest.mousePress(bar, LEFT, pos=QPoint(48, 12))
        bar.dragging.setCurrentTime(32)
        field.active.setCurrentTime(32)
        self.assertAlmostEqual(bar.dragging.current, ui_motion.value("micro", 0.032))
        self.assertAlmostEqual(field.active.current, ui_motion.value("snappy", 0.032))
        self.app.setProperty("dogsc.reducedMotion", True)
        QTest.mouseRelease(bar, LEFT, pos=QPoint(48, 12))
        self.assertEqual(bar.dragging.current, 0.0)
        self.assertEqual(field.active.current, 0.0)
        self.app.sendEvent(field, QEnterEvent(p, p, p))
        self.assertEqual(field.hot.current, 1.0)
        self.app.sendEvent(field, QEvent(QEvent.Type.Leave))
        self.assertEqual(field.hot.current, 0.0)

    def test_single_layer_exact_entry_preserves_target_across_rebuild(self):
        self.choose(cases(self.doc)["sticker"][:1])
        for key, target, accept, expected in [
            ("border", "9", False, None),
            ("border", "12", True, 12.0),
            ("opacity", "57.8%", True, 0.578),
            ("opacity", "35", False, 0.578),
        ]:
            field = self.readout(key)
            QTest.mouseClick(field, LEFT)
            self.process()
            draft = field.readout.draft
            draft.selectAll()
            QTest.keyClicks(draft, target)
            self.process()
            self.assertTrue(draft.isVisible())
            self.assertTrue(self.doc._gesture)
            QTest.keyClick(draft, Qt.Key.Key_Return if accept else Qt.Key.Key_Escape)
            self.process()
            self.assertIsNone(self.doc._gesture)
            self.assertIs(self.ui.item, self.doc.selected()[0])
            self.assertEqual(self.ui.item.get(key), expected)
        self.assertEqual(len(self.doc.undo_stack), 2)

    def test_rounded_seconds_never_change_on_teardown_or_exact_entry_cancel(self):
        audio=cases(self.doc)["audio"][0]
        audio.update(fade_in=.125,fade_out=1/6)
        self.choose([audio])
        field=self.readout("fade_in")
        self.assertEqual(field.text(),"0.12s")
        self.choose(cases(self.doc)["primary"])
        self.assertEqual((audio["fade_in"],audio["fade_out"]),(.125,1/6))
        self.assertFalse(self.doc.undo_stack)
        for action,value,expected,edits in (("cancel","0.173",.125,0),
                                            ("enter","0.173",.173,1),
                                            ("blur","0.217",.217,2)):
            self.choose(cases(self.doc)["audio"][:1])
            field=self.readout("fade_in")
            QTest.mouseClick(field,LEFT)
            self.process()
            draft=field.readout.draft
            draft.selectAll()
            QTest.keyClicks(draft,value)
            if action=="blur":
                draft.clearFocus()
            else:
                QTest.keyClick(draft,Qt.Key.Key_Escape if action=="cancel" else Qt.Key.Key_Return)
            self.process()
            self.choose(cases(self.doc)["primary"])
            audio=cases(self.doc)["audio"][0]
            self.assertAlmostEqual(audio["fade_in"],expected)
            self.assertAlmostEqual(audio["fade_out"],1/6)
            self.assertEqual(len(self.doc.undo_stack),edits)

    def test_pending_refresh_waits_for_current_drag_and_never_restores_old_selection(self):
        bar = self.ui.inputs["group_primary_radius"]
        QTest.mousePress(bar, LEFT, pos=QPoint(99, 14))
        self.ui.refresh(True)
        self.assertIs(self.ui.inputs["group_primary_radius"], bar)
        QTest.mouseRelease(bar, LEFT, pos=QPoint(87, 14))
        self.choose(cases(self.doc)["audio"])
        self.assertNotIn("group_primary_radius", self.ui.inputs)
        self.assertIn("group_sound_volume", self.ui.inputs)
        self.assertIsNone(self.doc._gesture)
