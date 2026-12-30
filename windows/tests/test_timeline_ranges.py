"""Native timing, snaps, screen effect and empty-lane behavior with synthetic fixtures."""
from copy import deepcopy
import unittest

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from test_timeline import APP, CLICK, MOD, Samples

from studio.document import Document, finish, new_clip, new_project
from studio.timeline import Timeline, MOVEMENT_MIME, movement_mode
from studio.timeline_ranges import display_name
from studio.timeline_snap import MagneticSnap


class Snap(unittest.TestCase):
    def test_edge_capture_release_and_dense_targets(self):
        magnet = MagneticSnap()
        def run(value, offsets=(0.,), initial=(), bypass=False):
            return magnet.resolve(value, offsets, initial, 100., bypass, lambda: [0., 1., 2., 2.05, 3.])
        self.assertAlmostEqual(run(1.06), 1.)
        self.assertAlmostEqual(run(1.13), 1.)
        self.assertAlmostEqual(run(1.15), 1.15)
        self.assertIsNone(magnet.target)
        self.assertAlmostEqual(run(2.), 2.)
        self.assertAlmostEqual(run(2.026), 2.)
        self.assertAlmostEqual(run(2.04), 2.05)
        self.assertAlmostEqual(run(2.03, bypass=True), 2.03)
        self.assertIsNone(magnet.target)
        self.assertAlmostEqual(run(1.14, (0., .86)), 1.14)
        self.assertEqual(magnet.target, 2.)
        self.assertEqual(magnet.offset, .86)
        magnet.validate([1.13, 1.99])
        self.assertIsNone(magnet.target)
        magnet.reset()
        self.assertAlmostEqual(run(1.03, initial=(1.,)), 1.03)
        self.assertAlmostEqual(run(1.17, initial=(1.,)), 1.17)
        self.assertAlmostEqual(run(1.05, initial=(1.,)), 1.)

    def test_candidate_snapshot_only_once_per_gesture(self):
        magnet = MagneticSnap()
        self.assertEqual(magnet.resolve(3.01, (0.,), (), 90., False, lambda: [3.]), 3.)
        self.assertEqual(magnet.resolve(3.06, (0.,), (), 90., False, lambda: self.fail("rescanned")), 3.)
        magnet.reset()
        self.assertEqual(magnet.resolve(3.06, (0.,), (), 90., False, lambda: [3.08]), 3.08)


class Ranges(unittest.TestCase):
    def setUp(self):
        doc = Document(new_project("ranges", [new_clip("generated.mp4", 12., camera="generated.mp4")], 1280, 720))
        self.clip = doc.add_effect("screen_effects", 2., 3., vignette=.35)
        doc.add_effect("subtitle", 0., 1.5, text="字幕")
        doc.add_effect("subtitle", 9., 2., text="字幕")
        doc.choose()
        self.d = doc
        self.t = Timeline(doc, Samples())
        self.t.resize(1500, 600)
        self.t.extra.update(("camera", "tilt", "blur"))
        self.t.snapping = False
        self.t.show()
        self.refresh()

    def tearDown(self):
        self.t.close()
        self.t.deleteLater()
        APP.processEvents()

    def refresh(self):
        self.t.repaint()
        APP.processEvents()

    def point(self, key, at):
        y = next(r.center().y() for k, r in self.t.track_rects if k == key)
        return QPoint(round(self.t.x(at)), round(y))

    def drag(self, key, a, b, alt=False):
        origin, end = self.point(key, a), self.point(key, b)
        mod = MOD.AltModifier if alt else MOD.NoModifier
        QTest.mousePress(self.t, CLICK, mod, origin)
        QTest.mouseMove(self.t, end)
        QTest.mouseRelease(self.t, CLICK, mod, end)
        self.refresh()

    def test_select_drag_trim_delete_undo(self):
        d = self.d
        old = deepcopy(d.data)
        self.assertEqual(display_name(self.clip), "暗角")
        self.drag("screen_effects", 3.4, 5.4)
        dragged = d.selected()[0]
        self.assertEqual(dragged["id"], self.clip["id"])
        self.assertAlmostEqual(dragged["start"], 4., delta=.01)
        self.assertEqual(dragged["duration"], 3.)
        self.assertEqual(dragged["vignette"], .35)
        moved = deepcopy(d.data)
        self.drag("screen_effects", 4.02, 4.82)
        self.assertAlmostEqual(d.selected()[0]["start"], 4.8, delta=.02)
        trimmed = deepcopy(d.data)
        self.drag("screen_effects", 6.98, 4.36)
        self.assertAlmostEqual(d.selected()[0]["duration"], .08)
        short = deepcopy(d.data)
        d.delete()
        self.assertFalse(d.data["screen_effects"])
        self.assertEqual(len(d.data["clips"]), 1)
        for expected in (short, trimmed, moved, old):
            d.undo()
            self.assertEqual(d.data, expected)
        d.undo(True)
        self.assertEqual(d.data, moved)

    def test_split_trim_limits_and_lock(self):
        d, c = self.d, self.clip
        old = deepcopy(d.data)
        d.choose(c)
        self.assertIsNone(d.split_target(2.01))
        self.assertIsNone(d.split_target(5.2))
        d.trim(c, 1., True)
        self.assertEqual(d.data, old)
        d.split(2.4)
        self.assertEqual(len(d.data["screen_effects"]), 2)
        self.assertEqual(d.selected()[0]["vignette"], .35)
        d.undo()
        self.assertEqual(d.data, old)
        d.data["locks"].append("screen_effects")
        self.drag("screen_effects", 3., 5.)
        self.drag("screen_effects", 7., 11.)
        d.delete()
        self.assertEqual(d.data["screen_effects"], old["screen_effects"])

    def test_empty_selection_ranges_and_cancel(self):
        self.drag("screen_effects", 9., 7.)
        e = self.d.selected()[0]
        self.assertAlmostEqual(e["start"], 7., delta=.01)
        self.assertAlmostEqual(e["duration"], 2., delta=.01)
        self.assertEqual(display_name(e), "画面效果")
        before = deepcopy(self.d.data)
        QTest.mouseClick(self.t, CLICK, pos=self.point("screen_effects", 6.))
        self.assertEqual(self.d.selection, [])
        self.assertEqual(self.d.data, before)
        self.drag("screen_effects", 11., 11.)
        self.assertAlmostEqual(self.d.selected()[0]["start"], 9.)
        self.assertAlmostEqual(self.d.selected()[0]["duration"], 3.)
        self.d.undo()
        QTest.mousePress(self.t, CLICK, pos=self.point("screen_effects", 6.))
        QTest.mouseMove(self.t, self.point("screen_effects", 6.7))
        self.assertIsNotNone(self.t.creation)
        self.t.cancel_drag()
        QTest.mouseRelease(self.t, CLICK, pos=self.point("screen_effects", 7.))
        self.assertIsNone(self.t.creation)
        self.assertEqual(self.d.data, before)

    def test_nonoverlapping_subtitle_and_independent_blur(self):
        self.drag("subtitle", 6., 10.)
        cue = self.d.selected()[0]
        self.assertEqual(cue["type"], "subtitle")
        self.assertAlmostEqual(finish(cue), 9.)
        self.drag("subtitle", 2., 2.)
        self.assertAlmostEqual(self.d.selected()[0]["duration"], 2.)
        self.drag("blur", 1., 2.2)
        self.assertEqual(self.d.selected()[0]["type"], "blur")
        self.assertAlmostEqual(self.d.selected()[0]["duration"], 1.2, delta=.01)
        self.assertEqual(len(self.d.data["screen_effects"]), 1)

    def test_movement_mime_drop_time_and_manual_creation(self):
        t = self.t
        results = []
        t.dropMovement.connect(lambda mode, at: results.append((mode, at)))
        t.createMovement.connect(lambda mode, at, end: results.append((mode, at, end)))
        t.set_zoom(2., 5.)
        t.scroll = 2.3
        self.refresh()
        point = self.point("zoom", 5.7)
        mime = QMimeData()
        mime.setData(MOVEMENT_MIME, b"\xff")
        self.assertIsNone(movement_mode(mime))
        for key in ("push", "pull", "hold"):
            mime.setData(MOVEMENT_MIME, key.encode())
            entry = QDragEnterEvent(point, Qt.DropAction.CopyAction, mime, CLICK, MOD.NoModifier)
            t.dragEnterEvent(entry)
            self.assertTrue(entry.isAccepted())
            drop = QDropEvent(QPointF(point), Qt.DropAction.CopyAction, mime, CLICK, MOD.NoModifier)
            t.dropEvent(drop)
            self.assertEqual(results[-1][0], key)
            self.assertAlmostEqual(results[-1][1], 5.7, delta=.01)
        self.drag("zoom", 3., 4.)
        self.assertEqual(results[-1][0], "hold")
        self.assertAlmostEqual(results[-1][1], 3., delta=.01)
        self.assertAlmostEqual(results[-1][2], 4., delta=.01)
        self.drag("tilt", 6., 5.)
        self.assertEqual(results[-1][0], "tilt")
        self.assertAlmostEqual(results[-1][1], 5., delta=.01)
        self.assertAlmostEqual(results[-1][2], 6., delta=.01)
        self.drag("camera", 4., 6.)
        camera = self.d.selected()[0]
        self.assertEqual(camera["type"], "camera_motion")
        self.assertAlmostEqual(camera["duration"] - camera["exit_transition"], 2., delta=.01)
        self.d.undo()
        self.assertFalse(self.d.data.get("camera_motion"))

    def test_alt_empty_draws_marquee_and_does_not_create(self):
        self.drag("screen_effects", 7., 4., True)
        self.assertEqual(len(self.d.data["screen_effects"]), 1)
        self.assertEqual(self.d.selection, [self.clip["id"]])

