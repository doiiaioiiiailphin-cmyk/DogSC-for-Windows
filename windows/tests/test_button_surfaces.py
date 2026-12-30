"""Original ButtonViews plates and the live Qt interaction contract."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from studio.button_surfaces import (
    DIMENSIONS,
    _blend,
    _hover_plate,
    _thumb_border,
    available,
    install,
    plate,
    rail,
    source,
)
from studio.theme import button
import ui_motion


class ButtonSurfaces(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        key = "dogsc.reducedMotion"
        self.addCleanup(self.app.setProperty, key, self.app.property(key))
        self.app.setProperty(key, False)

    def test_slider_positions_match_their_original_entire_component(self):
        for theme in ("dark", "light"):
            for r in (1, 2):
                for state in ("idle", "disabled", "press", "hover"):
                    if state == "hover" and not available("slider", theme, state, r):
                        continue
                    for x, kind in ((7, "sliderStart"), (90, "slider"), (173, "sliderEnd")):
                        with self.subTest(theme=theme, r=r, state=state, x=x):
                            image = rail(theme, state, r, 180, x * r)
                            native = source(kind, theme, state, r).copy(10 * r, 10 * r, 180 * r, 28 * r)
                            self.assertEqual(image, native)

    def test_thumb_preserves_shape_and_both_caps_over_a_range_of_track_widths(self):
        for width in (31, 45, 113, 137, 154, 307):
            for x in (7, 8, 12, 15, width // 2, width - 13, width - 9, width - 7):
                r = 2
                with self.subTest(width=width, center=x):
                    frame = rail("light", "idle", r, width, x * r)
                    self.assertEqual(frame.size().toTuple(), (width * r, 28 * r))
                    self.assertEqual(frame.pixelColor(x * r, 14 * r).name(), "#ffffff")
                    if x >= 14 and x <= width - 14:
                        sample = source("slider", "light", "idle", r)
                        self.assertEqual(
                            frame.copy((x - 12) * r, 0, 24 * r, 28 * r),
                            sample.copy(88 * r, 10 * r, 24 * r, 28 * r),
                        )
                    self.assertEqual(frame.pixelColor(0, 0).alpha(), 0)
                    self.assertEqual(frame.pixelColor(width * r - 1, 0).alpha(), 0)

    def test_resize_unlabelled_readout_keeps_caps_unchanged(self):
        for theme in ("dark", "light"):
            for r in (1, 2):
                raw = source("readout", theme, "idle", r)
                for width in (44, 45, 52):
                    face = plate("readout", theme, "idle", r, width, 26)
                    self.assertEqual(face.copy(0, 0, 10 * r, 26 * r), raw.copy(78 * r, 11 * r, 10 * r, 26 * r))
                    self.assertEqual(
                        face.copy((width - 10) * r, 0, 10 * r, 26 * r), raw.copy(112 * r, 11 * r, 10 * r, 26 * r)
                    )

    def test_toolbar_overlay_keeps_clicks_focus_and_resize_in_the_native_button(self):
        called = []
        b = button("按钮", lambda: called.append(1))
        self.addCleanup(b.close)
        b.resize(145, 28)
        self.assertIs(install(b, "toolbarWide"), b)
        b.show()
        b.resize(165, 36)
        self.app.processEvents()
        surface = b._button_surface
        layer = surface.overlay
        self.assertEqual(layer.geometry(), b.rect())
        self.assertEqual(layer.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertTrue(layer.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.app.sendEvent(b, QEvent(QEvent.Type.Leave))
        surface.hot.setCurrentTime(surface.hot.duration())
        point = QPointF(15, 9)
        self.app.sendEvent(b, QEnterEvent(point, point, point))
        surface.hot.setCurrentTime(44)
        self.assertAlmostEqual(surface.hot.current, ui_motion.value("micro", 0.044))
        surface.hot.setCurrentTime(surface.hot.duration())
        self.assertEqual(layer.grab().toImage().pixelColor(18, 12).alpha(), 18)
        QTest.mousePress(b, Qt.MouseButton.LeftButton, pos=QPoint(32, 14))
        self.assertTrue(b.isDown())
        self.assertEqual(layer.grab().toImage().pixelColor(18, 12).alpha(), 31)
        QTest.mouseRelease(b, Qt.MouseButton.LeftButton, pos=QPoint(32, 14))
        self.assertEqual(called, [1])
        b.setEnabled(False)
        self.assertEqual(layer.grab().toImage().pixelColor(18, 12).alpha(), 0)
        QTest.mouseClick(b, Qt.MouseButton.LeftButton)
        self.assertEqual(called, [1])

    def test_small_button_keeps_the_native_shadow_outside_its_hit_area(self):
        from studio.theme import ink

        host = QWidget()
        self.addCleanup(host.close)
        host.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        host.resize(200, 48)
        calls = []
        control = button("", lambda: calls.append(True))
        control.setParent(host)
        control.setGeometry(68, 15, 64, 18)
        install(control, "small")
        host.show()
        self.app.processEvents()
        theme = "dark" if ink.dark else "light"

        def check(state):
            view = host.grab().toImage()
            ratio = round(view.devicePixelRatioF())
            sample = source("small", theme, state, ratio)
            for x, y in ((100, 24), (93, 14), (92, 33), (68, 20), (66, 23)):
                original = sample.pixelColor(x * ratio, y * ratio)
                actual = view.pixelColor(x * ratio, y * ratio)
                self.assertEqual(original.alpha(), actual.alpha(), (state, x, y))
            self.assertEqual(control.geometry().getRect(), (68, 15, 64, 18))

        check("idle")
        QTest.mousePress(control, Qt.MouseButton.LeftButton)
        check("press")
        QTest.mouseRelease(control, Qt.MouseButton.LeftButton)
        self.assertEqual(calls, [True])
        control.setEnabled(False)
        check("disabled")
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        self.assertEqual(calls, [True])

    def test_hover_uses_original_state_washes_in_both_appearances(self):
        expected = {
            "toolbar": 0.07,
            "toolbarWide": 0.07,
            "ghost": 0.055,
            "quiet": 0.07,
            "destructive": 0.10,
            "destructiveIcon": 0.10,
            "dismiss": 0.10,
        }
        for theme in ("dark", "light"):
            for r in (1, 2):
                for key, opacity in expected.items():
                    w, h = DIMENSIONS[key]
                    image = _hover_plate(key, theme, r, w, h)
                    with self.subTest(theme=theme, r=r, key=key):
                        self.assertAlmostEqual(
                            image.pixelColor(w * r // 2, h * r // 2).alpha(), 255 * opacity, delta=0.6
                        )
                        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
                for key in ("primary", "primaryLarge", "quietTile"):
                    w, h = DIMENSIONS[key]
                    idle = plate(key, theme, "idle", r, w, h)
                    hover = _hover_plate(key, theme, r, w, h)
                    self.assertNotEqual(hover, idle)
                    for amount in (0.032, 0.25, 0.5, 0.666, 1.0):
                        mixed = _blend(idle, hover, amount)
                        self.assertEqual(mixed.pixelColor(w * r // 2, h * r // 2).alpha(), 255)

    def test_slider_hover_has_a_centered_half_point_inset_while_the_cap_stays_white(self):
        for theme in ("dark", "light"):
            for r in (1, 2):
                ring = _thumb_border(theme, r)
                self.assertEqual(ring.size().toTuple(), (14 * r, 14 * r))
                self.assertEqual(ring, ring.mirrored(True, True))
                self.assertEqual(ring.pixelColor(7 * r, 7 * r).alpha(), 0)
                self.assertEqual(ring.pixelColor(0, 0).alpha(), 0)
                self.assertAlmostEqual(ring.pixelColor(7 * r, 0).alpha(), 23 * r, delta=3)

    def test_toolbar_radius_seven_and_no_stale_hover_after_hide(self):
        b = button("层级")
        self.addCleanup(b.close)
        b.resize(59, 26)
        install(b, "toolbarWide", radius=7)
        b.show()
        self.app.setProperty("dogsc.reducedMotion", True)
        point = QPointF(10, 10)
        self.app.sendEvent(b, QEnterEvent(point, point, point))
        surface = b._button_surface
        pixel = surface.overlay.grab().toImage()
        self.assertEqual(pixel.pixelColor(12, 12).alpha(), 18)
        self.assertEqual(pixel.pixelColor(0, 0).alpha(), 0)
        b.hide()
        self.assertEqual(surface.hot.current, 0.0)

    def test_toolbar_attaches_to_composite_rows_without_consuming_events(self):
        row = QWidget()
        self.addCleanup(row.close)
        row.resize(200, 51)
        install(row, "toolbarWide")
        row.show()
        self.app.processEvents()
        QTest.mousePress(row, Qt.MouseButton.LeftButton, pos=QPoint(3, 4))
        self.assertTrue(row._button_surface.down)
        QTest.mouseRelease(row, Qt.MouseButton.LeftButton, pos=QPoint(3, 4))
        self.assertFalse(row._button_surface.down)

    def test_standalone_buttons_reduced_motion_localization_and_accessibility(self):
        self.app.setProperty("dogsc.reducedMotion", True)
        for kind in ("destructive", "destructiveIcon", "primary", "quiet", "quietTile", "ghost", "dismiss"):
            fired = []
            b = button("原版", lambda: fired.append(1), "trash", "danger", 15)
            self.addCleanup(b.close)
            b.resize(98, 30)
            install(b, kind)
            b.show()
            self.assertEqual(b.accessibleName(), "原版")
            p = QPointF(1, 1)
            self.app.sendEvent(b, QEnterEvent(p, p, p))
            self.assertEqual(b._button_surface.hot.current, 1)
            old = b.grab().toImage()
            b.setText("Changed")
            self.assertNotEqual(b.grab().toImage(), old)
            QTest.mouseClick(b, Qt.MouseButton.LeftButton)
            self.assertEqual(fired, [1])
            self.app.sendEvent(b, QEvent(QEvent.Type.Leave))
            self.assertEqual(b._button_surface.hot.current, 0)
            b.close()
