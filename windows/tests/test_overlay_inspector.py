"""Original Swift layer timing and live Windows controls on synthetic local media."""
from __future__ import annotations

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, QPoint, QEvent
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolButton

from test_studio import Host, app, project, until
from engine.stickers import authoring_effects, sample
from studio import storage
from studio.overlays import Anchor
from studio.overlay_controls import ColorInput
from studio.theme import tr


class SwiftLayers(unittest.TestCase):
    def test_opening_poster_and_title_share_press_feedback(self):
        from studio.opening_inspector import Choice
        for width in (92, 97):
            with self.subTest(width=width):
                button = Choice(0, True, lambda _: None)
                button.setFixedWidth(width)
                before = button.grab().toImage()
                QTest.mousePress(button, Qt.MouseButton.LeftButton)
                pressed = button.grab().toImage()
                self.assertNotEqual(pressed.copy(6, 6, 60, 38), before.copy(6, 6, 60, 38))
                self.assertNotEqual(pressed.copy(6, 53, width - 12, 16),
                                    before.copy(6, 53, width - 12, 16))
                # Releasing outside cancels the press and keeps the selected style.
                QTest.mouseRelease(button, Qt.MouseButton.LeftButton, pos=QPoint(-3, -3))
                self.assertEqual(button.grab().toImage(), before)

    def test_snapshot_invalidation_and_immutable_concurrent_queries(self):
        item = dict(type="image", start=0., duration=1., x=.5, y=.6, w=.38, animation="slideLeft",
                    enter_duration=.4, exit_duration=.4, animation_curve="smooth", backdrop_blur=20.)
        def query(t):
            images, background = sample([item], t)
            return images[0]["_layer_transform"], images[0]["_transition"], background
        offset, transition, backdrop = query(.2)
        self.assertEqual(transition, ("native", .5, .5))
        self.assertEqual(offset, (-.675, 0., 1.))
        self.assertEqual(backdrop, (0., 0., 10., 0.))
        self.assertAlmostEqual(query(.8)[0][0], .675)
        item.update(animation="slideBottomRight", w=.48, x=.3)
        self.assertAlmostEqual(query(.2)[0][0], .775)
        self.assertAlmostEqual(query(.2)[0][1], .625)
        item.update(exit_animation="none")
        self.assertEqual(query(.85)[0], (0., 0., 1.))
        times = [.15, .51, .95, .03] * 50
        expected = list(map(query, times))
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(expected, list(pool.map(query, times)))
        self.assertNotIn("_layer_transform", item)

    def test_spotlight_and_blur_share_native_frame_geometry(self):
        mask = dict(type="spotlight", start=1., duration=1., fade_in=.5, fade_out=.2,
                    x=.02, y=.03, w=.30, h=.22, space="source", opacity=.9, transition_style="smooth")
        other = mask | dict(type="blur", transition_style="linear", start=.2, duration=2.)
        fx = [mask, other]
        early = sample(fx, .3)[0]
        self.assertEqual(set(early), {1})
        self.assertAlmostEqual(early[1]["_mask_progress"], .2)
        fields = sample(fx, 1.125)[0][0]
        self.assertEqual(fields["_mask_progress"], .103515625)
        self.assertEqual((fields["x"], fields["y"]), (.15, .11))
        self.assertEqual(fields["opacity"], .75)
        self.assertEqual(sample(fx, 1.9)[0][1]["_mask_progress"], 1.)
        self.assertNotIn(0, sample(fx, 2.)[0])
        self.assertNotIn("_mask_progress", mask)

    def test_opening_suppresses_only_initial_entrance(self):
        a = dict(type="image", start=0., duration=1., animation="pop", enter_duration=.4,
                 exit_duration=.4, hide_screen=True, hide_camera=True, animation_curve="smooth")
        self.assertEqual(sample([a], 0., suppress_initial=True)[1][:2], (1., 1.))
        self.assertEqual(sample([a], 0.)[1][:2], (0., 0.))
        for t in (.6, .72, .95):
            self.assertEqual(sample([a], t, suppress_initial=True), sample([a], t))


    def test_paused_snapshot_only_reveals_incoming_unjoined_images(self):
        a = dict(type="image", id="a", start=0., duration=1., animation="pop",
                 enter_duration=.4, exit_duration=.4, hide_screen=True)
        b = a | dict(id="b")
        c = a | dict(id="c", start=1.)
        masks = [dict(type="spotlight", id=name, start=0., duration=2., transition_style="smooth",
                      fade_in=.3, fade_out=.17) for name in ("spot", "other")]
        source = dict(effects=[a, *masks, b, c], fps=60, export_settings=dict(fps=30))
        original = deepcopy(source)
        self.assertIs(authoring_effects(source, 0.), source["effects"])
        paused = source | {"_paused_selection": "spot"}
        initial = authoring_effects(paused, 1./30)
        self.assertEqual([image.get("enter_duration") for image in initial if image["type"] == "image"],
                         [0., 0., .4])
        self.assertEqual((initial[1]["fade_in"], initial[2]["fade_in"]), (0., .3))
        self.assertIs(authoring_effects(paused, .034), source["effects"])
        self.assertIs(authoring_effects(paused, 1.), source["effects"])
        self.assertEqual(source, original)
        self.assertEqual(sample(initial, 0.)[1][0], 1.)
        self.assertEqual(sample(source["effects"], 0.)[1][0], 0.)


class OverlayEditor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.source = storage.capture_project(project(cls.base), [], False)
        cls.host = Host(app, cls.base / "prefs", cls.base / "clips")
        for name, value in {"recorder/introduced": True, "recorder/show_guide": False,
                            "edit/autosave": False, "ui/theme": "light", "ui/language": "zh",
                            "cache/enabled": False}.items():
            cls.host.settings.setValue(name, value)
        cls.host.start(cls.source)
        cls.editor = cls.host.editor
        cls.editor.monitor.output.setMuted(True)
        cls.editor.resize(1400, 900)
        cls.baseline = deepcopy(cls.editor.doc.data)

    @classmethod
    def tearDownClass(cls):
        cls.editor._force = True
        cls.host.quit_app()
        QTest.qWait(240)
        cls.temp.cleanup()

    def setUp(self):
        self.w = self.editor
        self.w.monitor.pause()
        self.w.switch("media")
        self.doc = self.w.doc
        self.doc.commit()
        self.doc.data = deepcopy(self.baseline)
        self.doc.mark_saved()
        self.doc.undo_stack.clear()
        self.doc.redo_stack.clear()
        self.doc.choose()
        self.w.monitor.seek(0.)
        self.w.changed_selection()

        self.w.switch("titles")
        self.w.activateWindow()
        self.ui = self.w.inspector
        app.processEvents()

    def tearDown(self):
        if popup := app.activePopupWidget():
            popup.close()
        app.processEvents()

    def insert(self, kind, **opts):
        values = {"image": dict(path=str(self.host.resources/"AppIconMaster.png"), w=.38, radius=18.,
                                preserve_aspect=True, animation="pop", enter_duration=.45,
                                exit_duration=.3, border=4., backdrop_blur=20.),
                  "text": dict(face="bold", text="STUDIO")}
        item = self.w.add_effect(kind, start=0., duration=1., **(values.get(kind, {}) | opts))
        self.assertTrue(until(lambda: self.ui.item is item and self.ui.inputs["x"].isVisible()))
        return item

    def press(self, group, index):
        self.ui.group_buttons[group].buttons()[index].click()
        QTest.qWait(30)

    def anchor(self, title):
        markers = self.ui.content.findChildren(Anchor)
        next(m for m in markers if m.isVisible() and m.accessibleName() == tr(title)).click()

    def test_monitor_updates_selection_without_polluting_playback(self):
        sticker = self.insert("image")
        mask = self.insert("spotlight")
        monitor = self.w.monitor
        monitor.seek(0.)
        self.assertTrue(until(lambda: sticker["id"] in monitor.canvas.geometry_for_time()["overlays"]))
        with patch.object(monitor.preview, "submit") as submit:
            monitor.request()
            doc, t, *_, cache = submit.call_args.args
            self.assertEqual(t, 0.)
            self.assertEqual(doc["_paused_selection"], mask["id"])
            self.assertIsNone(cache)
            self.doc.choose(sticker)
            self.w.changed_selection()
            self.assertEqual(submit.call_args.args[0]["_paused_selection"], "")
            self.assertNotIn("_paused_selection", monitor.snapshot)
            monitor.playing = True
            try:
                monitor.request()
                self.assertIs(submit.call_args.args[0], monitor.snapshot)
            finally:
                monitor.playing = False
        self.assertEqual(mask["fade_in"], .3)
        self.assertEqual(sticker["enter_duration"], .45)

    def test_mask_clamp_resize_and_mode_changes(self):
        mask = self.insert("blur")
        self.assertEqual(self.ui.title.text(), tr("柔化"))
        self.assertEqual((mask["w"], mask["h"], mask["roundness"], mask["radius"]), (.30, .22, .08, 22.))
        self.ui.inputs["w"].setValue(40)
        self.assertAlmostEqual(mask["x"], .55)
        self.anchor("左上")
        self.assertEqual((mask["x"], mask["y"]), (.20, .11))
        self.assertEqual((self.ui.inputs["x"].value(), self.ui.inputs["y"].value()), (20., 11.))
        self.press(0, 1)
        self.assertEqual(self.ui.title.text(), tr("突出"))
        self.ui.inputs["opacity"].setValue(66)
        self.press(1, 1)
        self.ui.inputs["fade_in"].setValue(17)
        self.press(1, 0)
        self.assertEqual((mask["transition_style"], mask["fade_in"]), ("none", .17))
        self.press(0, 0)
        self.assertNotIn("opacity", mask)
        self.assertAlmostEqual(mask["dim"], .66)
        self.press(0, 1)
        self.assertEqual(mask["opacity"], .66)
        self.press(1, 2)
        self.assertEqual(self.ui.inputs["fade_in"].value(), 17)

    def test_sticker_controls_reveal_without_replacing_the_dragged_slider(self):
        item = self.insert("image")
        border = self.ui.inputs["border"]
        self.assertTrue(self.ui.inputs["border_color"].isVisible())
        border.setValue(0)
        app.processEvents()
        self.assertFalse(self.ui.inputs["border_color"].isVisible())
        border.setValue(7)
        app.processEvents()
        self.assertIs(border, self.ui.inputs["border"])
        self.assertTrue(self.ui.inputs["border_color"].isVisible())
        self.ui.inputs["backdrop_blur"].setValue(0)
        self.assertFalse(self.ui.inputs["blur_camera"].isVisible())
        self.ui.inputs["backdrop_blur"].setValue(18)
        self.ui.inputs["blur_camera"].click()
        self.ui.inputs["hide_screen"].click()
        self.assertTrue(until(lambda: "backdrop_blur" not in self.ui.inputs))
        self.assertTrue(item["blur_camera"])
        self.ui.inputs["hide_screen"].click()
        self.assertTrue(until(lambda: "backdrop_blur" in self.ui.inputs))
        self.assertTrue(self.ui.inputs["blur_camera"].isChecked())

    def test_legacy_diagonal_and_explicit_exit(self):
        item = self.insert("image", animation="slideTopRight", exit_animation="slideLeft")
        self.press(0, 3)
        self.assertEqual(item["animation"], "slideTopRight")
        self.assertEqual(item["exit_animation"], "slideLeft")
        self.press(1, 2)
        self.assertEqual(item["animation"], "slideRight")
        self.press(2, 0)
        self.assertNotIn("exit_animation", item)
        self.anchor("右上")
        self.assertEqual((item["x"], item["y"]), (.85, .15))

    def test_text_commit_cancel_and_single_color_edit(self):
        item = self.insert("text")
        field = self.ui.inputs["text"]
        self.assertEqual(field.height(), 32)
        self.assertEqual(field.geometry(), field.parentWidget().rect())
        QTest.mouseClick(field, Qt.MouseButton.LeftButton)
        self.assertTrue(until(lambda: not field.isReadOnly()))
        # A scroll bar can appear after the inspector's deferred relayout.
        self.assertEqual(field.geometry().getRect(), (5, 9, field.parentWidget().width() - 10, 15))
        field.setText("New TITLE")
        QTest.keyClick(field, Qt.Key.Key_Escape)
        self.assertEqual(item["text"], "STUDIO")
        self.assertEqual(field.geometry(), field.parentWidget().rect())
        QTest.mouseClick(field, Qt.MouseButton.LeftButton)
        self.assertTrue(until(lambda: not field.isReadOnly()))
        field.setText(" New title  ")
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual(item["text"], "New title")
        self.press(0, 2)
        self.assertEqual((item["face"], item["w"]), ("chapter", .43))
        color = self.ui.inputs["color"].parentWidget()
        self.assertIsInstance(color, ColorInput)
        self.assertEqual(color.hex.height(), 16)
        self.assertEqual(color.hex.y(), 7)
        n = len(self.doc.undo_stack)
        color.hex.setFocus()
        color.hex.selectAll()
        QTest.keyClicks(color.hex, "1273bb")
        self.assertEqual(item["color"], "#FFFFFF")
        QTest.keyClick(color.hex, Qt.Key.Key_Return)
        self.assertEqual(item["color"], "#1273BB")
        self.assertEqual(len(self.doc.undo_stack), n + 1)

    def test_layer_rank_orders_stickers_and_titles_together(self):
        below = self.insert("image", layer=2)
        title = self.insert("text", layer=4)
        def move(label):
            def control():
                return next((b for b in self.ui.content.findChildren(QToolButton)
                             if b.isVisible() and b.isEnabled() and b.accessibleName() == tr(label)), None)
            self.assertTrue(until(control))
            control().click()
            app.processEvents()
        move("置底贴图")
        self.assertEqual((below["layer"], title["layer"]), (1, 0))
        move("上移贴图")
        self.assertEqual((below["layer"], title["layer"]), (0, 1))

    def test_coordinate_scrub_is_one_gesture_and_cancel_restores_both(self):
        item = self.insert("image", x=.3, y=.4)
        control = self.ui.inputs["x"]
        n = len(self.doc.undo_stack)
        p = QPoint(6, 9)
        QTest.mousePress(control, Qt.MouseButton.LeftButton, pos=p)
        for step in (12, 24, 42):
            next_point = p + QPoint(step, 0)
            app.sendEvent(control, QMouseEvent(QEvent.Type.MouseMove, next_point.toPointF(),
                          control.mapToGlobal(next_point).toPointF(), Qt.MouseButton.NoButton,
                          Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        QTest.mouseRelease(control, Qt.MouseButton.LeftButton, pos=next_point)
        self.assertAlmostEqual(item["x"], .44)
        self.assertEqual(len(self.doc.undo_stack), n + 1)
        QTest.mouseDClick(control, Qt.MouseButton.LeftButton)
        control.field.selectAll()
        QTest.keyClicks(control.field, "58")
        self.assertAlmostEqual(item["x"], .58)
        QTest.keyClick(control.field, Qt.Key.Key_Escape)
        self.assertTrue(until(lambda: self.ui.item is self.doc.lookup(item["id"])))
        self.assertEqual(len(self.doc.undo_stack), n + 1)
        self.assertAlmostEqual(self.ui.item["x"], .44)

    def test_sticker_placement_remembers_only_inheritable_settings(self):
        from studio.sticker_creation import PREFERENCE, remembered
        self.w.settings.remove(PREFERENCE)
        self.addCleanup(self.w.settings.remove, PREFERENCE)
        icon = self.host.resources / "AppIconMaster.png"
        self.w._add_media(icon, 0., "sticker")
        first = self.doc.selected()[0]
        self.assertEqual((first["layer"], first["x"], first["y"], first["w"]), (0, .5, .5, .38))
        self.assertAlmostEqual(first["duration"], min(self.doc.duration, 3.))
        with self.doc.edit("调整贴图"):
            first.update(enter_duration=.65, exit_duration=.35, animation="fade",
                         hide_camera=True, backdrop_blur=33., border=8., shadow=.31)
        self.assertEqual(remembered(self.w.settings)["animation"], "fade")
        self.w._add_media(icon, 0., "sticker")
        second = self.doc.selected()[0]
        self.assertEqual(second["layer"], 1)
        self.assertEqual(second["w"], .28)
        self.assertGreater(abs(second["x"]-.5), .29)
        self.assertGreater(abs(second["y"]-.5), .27)
        self.assertEqual((second["enter_duration"], second["exit_duration"]), (.65, .35))
        self.assertEqual((second["animation"], second["hide_camera"]), ("fade", True))
        self.assertEqual((second["border"], second["shadow"]), (0., .24))
        self.assertEqual(self.doc.data["assets"].count(first["path"]), 1)
        title = self.insert("text")
        self.assertEqual((title["layer"], title["hide_camera"] if "hide_camera" in title else False), (2, False))
        with self.doc.edit("调整贴图动画"):
            title["animation"] = "slideLeft"
        self.assertEqual(remembered(self.w.settings)["animation"], "fade")

    def test_rail_uses_the_measured_swiftui_clock_and_reduced_motion(self):
        from studio.library import Rail
        from ui_motion import Motion
        old = app.property("dogsc.reducedMotion")
        app.setProperty("dogsc.reducedMotion", True)
        rail = Rail()
        try:
            rail.resize(60, 500)
            rail.show()
            app.processEvents()
            active = rail.buttons["titles"]
            self.assertIsInstance(active.anim, Motion)
            self.assertEqual(active.anim.name, "snappy")
            self.assertEqual(rail.move_tick.name, "panel")
            rail.choose("media")
            rail.choose("titles")
            self.assertEqual((active.amount, active.fade.current), (1., 1.))
            self.assertEqual(rail.position, active.y())
            self.assertEqual(rail.buttons["media"].amount, 0.)
        finally:
            app.setProperty("dogsc.reducedMotion", old)
            rail.close()
            rail.deleteLater()

    def test_durations_snap_both_values_to_one_twentieth_second(self):
        item = self.insert("text")
        box = self.ui.inputs["exit_duration"]
        self.assertEqual(box.value(), .16)
        box.setValue(.276)
        self.assertEqual((item["enter_duration"], item["exit_duration"]), (.20, .30))
        self.assertEqual(self.ui.inputs["enter_duration"].value(), .2)

    def test_scrub_exact_seconds_accepts_local_units_and_cancel(self):
        item = self.insert("text")
        box = self.ui.inputs["exit_duration"]
        QTest.mouseDClick(box, Qt.MouseButton.LeftButton)
        box.field.setText("0，32秒")
        box.preview(box.field.text())
        self.assertAlmostEqual(item["exit_duration"], .3)
        QTest.keyClick(box.field, Qt.Key.Key_Escape)
        self.assertTrue(until(lambda: self.ui.item is self.doc.lookup(item["id"])))
        self.assertAlmostEqual(self.ui.item["exit_duration"], .16)
