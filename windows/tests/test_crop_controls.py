"""v0.4.3 EditorCropAspect and scope behavior on generated media only."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from test_studio import Host, app, project, until
from studio import crop_geometry as geo
from studio.crop_scope import Draft, inherit, spread, target_for_source
from studio.document import Document, new_clip, new_project
from studio.storage import capture_project, load, save


class Geometry(unittest.TestCase):
    size = (1280, 720)

    def test_pixels_and_ratio(self):
        size = self.size
        self.assertEqual(geo.matching(geo.FULL, size), "自由")
        self.assertEqual(geo.pixels(-.5), -1)
        self.assertEqual(geo.pixels(.5), 1)
        for key, pixels in (("9:16", (404, 720)), ("1:1", (720, 720)), ("4:3", (960, 720))):
            box = geo.fitted(geo.ratio_of(key, size), geo.FULL)
            self.assertEqual(geo.matching(box, size), key)
            self.assertEqual(geo.pixel_size(box, size), pixels)
        box = geo.with_margins(geo.FULL, size, 0, 52, 21)
        box = geo.with_margins(box, size, 1, 13, 621)
        self.assertEqual(geo.margins(box, size), (52, 21, 13, 621))
        self.assertEqual(geo.pixel_size(box, size), (1207, 86))
        self.assertEqual(geo.pixel_size(geo.with_margins(box, size, 0, 9000, 21), size), (26, 86))
        self.assertEqual(geo.pixel_size(geo.with_margins(box, size, 1, 13, 9300), size), (1207, 24))

    def test_all_handles_and_source_edges(self):
        box = [.17, .2, .64, .55]
        size = self.size
        self.assertEqual(geo.moved(box, size, -99, -99), [0, 0, .64, .55])
        for delta in (.08, -.08, .6, -.9):
            for lock in (None, .7, 1., 1.7):
                for handle in ("tl", "tr", "br", "bl", "l", "r", "t", "b"):
                    x, y, w, h = geo.resized(box, handle, delta, delta, lock, size)
                    self.assertGreaterEqual(min(x, y), 0.)
                    self.assertLessEqual(max(x + w, y + h), 1.000001)
                    self.assertGreaterEqual(w * size[0], 25.99)
                    self.assertGreaterEqual(h * size[1], 23.99)
                    if lock:
                        self.assertAlmostEqual(w / h, lock)
                    else:
                        self.assertAlmostEqual(w * size[0], round(w * size[0]))
                        self.assertAlmostEqual(h * size[1], round(h * size[1]))
                draw = geo.drawn((.999, .999), (.999 + delta, .999 + delta), lock, size)
                self.assertTrue(all(0. <= v <= 1. for v in draw))
                if lock:
                    self.assertAlmostEqual(draw[2] / draw[3], lock)

    def test_handles_are_generated_from_swift(self):
        from tools.crop_handles import generate
        self.assertEqual(generate(), (Path(__file__).parents[1] / "studio" / "_crop_handles.py").read_text("utf8"))

    def test_recording_canvas_and_undo(self):
        clip = new_clip("a.mp4", 1.)
        c2 = new_clip("a.mp4", 1., crop_override=True)
        c3 = new_clip("a.mp4", 1.)
        doc = Document(new_project("s", [clip, c2, c3], 1280, 720))
        old = deepcopy(doc.data)
        d = Draft(doc.data, clip, self.size)
        self.assertTrue(d.choice and d.follow)
        box = geo.fitted(geo.ratio_of("1:1", self.size), geo.FULL)
        d.apply(doc, box)
        self.assertEqual(doc.data["width"], doc.data["height"])
        self.assertEqual(c2["crop"], list(geo.FULL))
        self.assertEqual(c3["crop"], box)
        self.assertTrue(c2["crop_override"])
        doc.undo()
        self.assertEqual(doc.data, old)
        d = Draft(doc.data, doc.data["clips"][0], self.size)
        d.follow = False
        d.apply(doc, box)
        self.assertEqual(doc.data["ratio"], "16:9")
        self.assertEqual(len(doc.undo_stack), 1)

    def test_widening_scope_and_source_target(self):
        clip = new_clip("b.mp4", 1., source_id="b", crop_override=True)
        c2 = new_clip("b.mp4", 2., source_id="b")
        c3 = new_clip("a.mp4", 3., source_id="a")
        doc = Document(new_project("s", [clip, c2, c3], 1280, 720))
        self.assertIs(target_for_source(doc.data, c3, "b", 4.), c2)
        self.assertIsNone(target_for_source(doc.data, c3, "absent", 0.))
        d = Draft(doc.data, clip, self.size)
        self.assertTrue(d.segment_only and not d.can_follow)
        d.segment_only = False
        box = geo.fitted(.7, geo.FULL)
        d.apply(doc, box)
        self.assertNotIn("crop_override", clip)
        self.assertEqual(c2["crop"], box)
        self.assertEqual(c3["crop"], list(geo.FULL))

    def test_scope_roundtrip_even_when_rectangles_equal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = capture_project(project(folder), [], False)
            doc = Document(load(path)[0])
            doc.split(2.)
            doc.split(4.)
            a, b, c = doc.data["clips"]
            d = Draft(doc.data, a, (640, 360))
            d.segment_only = True
            d.apply(doc, list(geo.FULL))
            save(doc.data, path.parent)
            raw = json.loads(path.read_bytes())
            self.assertIn("crop", next(q for q in _dicts(raw["timeline"])
                                       if q.get("sourceStart") == 0 and "sourceDuration" in q))
            doc = Document(load(path)[0])
            a, b, c = doc.data["clips"]
            self.assertTrue(a["crop_override"])
            self.assertNotIn("crop_override", b)
            d = Draft(doc.data, b, (640, 360))
            box = [.125, 0., .75, 1.]
            d.apply(doc, box)
            self.assertEqual(c["crop"], box)
            self.assertNotEqual(a["crop"], box)
            inherit(doc, a)
            self.assertEqual(a["crop"], box)
            self.assertNotIn("crop_override", a)
            doc.undo()
            a, b, c = doc.data["clips"]
            c["crop_override"] = True
            spread(doc, a)
            for clip in doc.data["clips"]:
                self.assertNotIn("crop_override", clip)
                self.assertEqual(clip["crop"], list(geo.FULL))
            save(doc.data, path.parent)
            reopened = load(path)[0]
            self.assertEqual(reopened["width"], 640)


def _dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for item in obj.values():
            yield from _dicts(item)
    elif isinstance(obj, list):
        for item in obj:
            yield from _dicts(item)


class CropInteraction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.host = Host(app, base / "prefs", base / "takes")
        for key, value in {"recorder/introduced": True, "recorder/show_guide": False,
                           "onboarding.tour.editor.completed": True, "onboarding.editor.exportPreferences.v1.seen": True,
                           "ui/theme": "light", "ui/language": "zh", "edit/autosave": False, "cache/enabled": False}.items():
            cls.host.settings.setValue(key, value)
        cls.host.start(capture_project(project(base), [], False))
        cls.w = cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.doc.split(2.)
        cls.w.monitor.seek(.4)

    @classmethod
    def tearDownClass(cls):
        cls.w._force = True
        cls.host.quit_app()
        QTest.qWait(320)
        cls.tmp.cleanup()

    def setUp(self):
        self.m = self.w.monitor
        self.d = self.w.doc
        self.m.start_crop()
        self.assertTrue(until(lambda: self.m.crop_session is not None))
        self.s = self.m.crop_session

    def tearDown(self):
        self.m.end_crop(False)

    def assert_screen_selection(self):
        shape=self.m.canvas.controls.shape()
        self.assertIsNotNone(shape)
        self.assertEqual(shape.kind,"base")
        self.assertEqual(len(shape.grips),1)
        self.assertIn("layout",self.w.inspector.expanded_sections)

    def test_cancel_returns_to_screen_and_grid_is_preview_only(self):
        self.s.bar.cancel.click()
        self.assert_screen_selection()
        revision=self.d.revision
        canvas=self.m.canvas
        self.assertFalse(canvas.guides)
        off=canvas.grab().toImage()
        self.m.grid_btn.click()
        self.assertTrue(until(lambda:canvas.grid_opacity.current==1.))
        self.assertNotEqual(off,canvas.grab().toImage())
        self.assertTrue(canvas.guides)
        self.m.grid_btn.click()
        self.assertTrue(until(lambda:canvas.grid_opacity.current==0.))
        self.assertEqual(self.d.revision,revision)

    def test_scope_preview_and_undo(self):
        s, w = self.s, self.w
        start = deepcopy(self.d.data)
        self.assertFalse(w.header.export.isEnabled())
        self.assertFalse(w.timeline.isEnabled())
        self.assertTrue(s.panel.follow.toggle.isChecked())
        self.assertTrue(s.bar.scope.buttons[False].isChecked())
        s.panel.aspects.buttons["1:1"].click()
        self.assertEqual(s.bar.pixels.text(), "360 × 360")
        s.panel.scope.buttons[True].click()
        self.assertFalse(s.panel.follow.toggle.isEnabled())
        self.assertTrue(s.bar.scope.buttons[True].isChecked())
        self.assertFalse(s.panel.follow.toggle.isChecked())
        QTest.keyClick(w, Qt.Key.Key_Space)
        self.assertTrue(s.draft.previewing)
        self.assertFalse(s.bar.grid.isEnabled())
        QTest.keyClick(w, Qt.Key.Key_Space)
        self.assertFalse(s.draft.previewing)
        s.bar.options.click()
        self.assertTrue(until(lambda: s.popup and s.popup.isVisible()))
        s.popup.content.aspects.buttons["4:3"].click()
        self.assertTrue(s.panel.aspects.buttons["4:3"].isChecked())
        self.assertFalse(s.popup.content.follow.toggle.isEnabled())
        s.popup.close()
        self.assertEqual(start, self.d.data)
        w.invoke("delete")
        self.assertEqual(start, self.d.data)
        s.bar.confirm.click()
        self.assert_screen_selection()
        self.assertTrue(w.timeline.isEnabled())
        self.assertTrue(w.header.export.isEnabled())
        self.assertIsNone(self.m.crop_session)
        self.assertTrue(self.d.data["clips"][0]["crop_override"])
        self.assertNotEqual(self.d.data["clips"][0]["crop"], self.d.data["clips"][1]["crop"])
        self.assertIn("layout", w.inspector.expanded_sections)
        restore = next(b for b in w.inspector.findChildren(QPushButton) if b.accessibleName() == "恢复跟随整份录制")
        restore.click()
        self.assertEqual(self.d.data, start)
        self.d.undo()
        self.assertTrue(self.d.data["clips"][0]["crop_override"])
        self.d.undo()
        self.assertEqual(self.d.data, start)

    def test_margin_escape_and_drag_cancel(self):
        s, w = self.s, self.w
        canvas = self.m.canvas
        origin = deepcopy(self.d.data)
        s.panel.aspects.buttons["9:16"].click()
        s.panel.inputs[0].setValue(75)
        self.assertEqual(s.draft.aspect, "自由")
        self.assertEqual(s.panel.inputs[0].number.text(), "75")
        previous = list(canvas.crop)
        field = s.panel.inputs[0]
        field.type_value()
        QTest.keyClicks(field.field, "93")
        self.assertEqual(field.number.text(), "93")
        QTest.keyClick(field.field, Qt.Key.Key_Escape)
        self.assertEqual(canvas.crop, previous)
        self.assertEqual(field.number.text(), "75")
        self.assertFalse(field.typing)
        self.assertIsNone(field.previous)
        QTest.keyClick(w, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(geo.margins(canvas.crop, s.draft.size)[0], 85)
        before = list(canvas.crop)
        p = canvas.bounds(None).center().toPoint()
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=p)
        QTest.mouseMove(canvas, p + QPoint(35, 0))
        self.assertNotEqual(canvas.crop, before)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIsNotNone(self.m.crop_session)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=p + QPoint(40, 0))
        self.assertEqual(canvas.crop, before)
        QTest.keyClick(w, Qt.Key.Key_Escape)
        self.assertIsNone(self.m.crop_session)
        self.assertEqual(self.d.data, origin)

    def test_margin_invalid_edit_then_valid_commit_and_escape(self):
        session = self.s
        field = session.panel.inputs[0]
        canvas = self.m.canvas
        field.setValue(45)
        initial = list(canvas.crop)
        field.type_value()
        QTest.keyClicks(field.field, "70")
        self.assertNotEqual(canvas.crop, initial)
        QTest.keyClick(field.field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(field.field, "-")
        QTest.keyClick(field.field, Qt.Key.Key_Return)
        self.assertEqual(canvas.crop, initial)
        self.assertEqual(field.number.text(), "45")
        field.type_value()
        QTest.keyClicks(field.field, "64")
        QTest.keyClick(field.field, Qt.Key.Key_Return)
        committed = list(canvas.crop)
        self.assertEqual(geo.margins(committed, session.draft.size)[0], 64)
        field.type_value()
        QTest.keyClicks(field.field, "10")
        QTest.keyClick(field.field, Qt.Key.Key_Escape)
        self.assertEqual(canvas.crop, committed)
        self.assertEqual(field.number.text(), "64")

