"""Interactions on real offscreen canvas widgets, with synthetic local media."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from PySide6.QtCore import Qt, QPoint, QPointF, QRectF
from PySide6.QtGui import QImage

from test_studio import app, QTest, until
from studio.canvas_quick import placement
from studio.document import Document, new_clip, new_project
from studio.monitor import Canvas
from studio.theme import configure, ink
from studio.tilt_inspector import POSES, _pose, _preset


class CanvasToolbar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName() != "offscreen":
            raise unittest.SkipTest("requires an offscreen test window")
        cls.resources = Path(__file__).resolve().parents[2] / "dogsc" / "Resources"
        cls.original = ink.language, "dark" if ink.dark else "light"
        configure(cls.resources, "zh", "light")
        cls.files = TemporaryDirectory()
        cls.path = str(Path(cls.files.name) / "synthetic.png")
        img = QImage(160, 90, QImage.Format.Format_RGB32)
        img.fill(0xFFCDDCE2)
        if not img.save(cls.path):
            raise RuntimeError("Could not save synthetic fixture")

    @classmethod
    def tearDownClass(cls):
        configure(cls.resources, *cls.original)
        cls.files.cleanup()

    def setUp(self):
        self.doc = doc = Document(new_project("Fixture", [new_clip(self.path, 5)], 1280, 720))
        doc.position = .6
        self.canvas = c = Canvas(doc)
        c.resize(940, 460)
        c.frame = QImage(self.path)
        self.quick = c.quick
        doc.changed = lambda *_: c.update()
        c.show()
        app.processEvents()

    def tearDown(self):
        self.canvas.close()
        self.canvas.deleteLater()
        app.processEvents()

    def sync(self):
        app.processEvents()
        self.quick.sync(self.canvas.rect_for_frame())
        app.processEvents()
        return self.quick.bar

    def click(self, key):
        bar = self.sync()
        self.assertIsNotNone(bar)
        QTest.mouseClick(bar.buttons[key], Qt.MouseButton.LeftButton)
        return self.sync()

    def test_native_placement_portrait_and_overflow(self):
        canvas = QRectF(0, 0, 600, 550)
        frame = QRectF(140, 10, 320, 530)
        cases = (
            (QRectF(145, 100, 150, 75), QRectF(145, 58, 200, 34)),
            (QRectF(10, 0, 200, 40), QRectF(140, 48, 200, 34)),
            (QRectF(435, -32, 200, 560), QRectF(392, 18, 200, 34)),
            (QRectF(-200, 510, 100, 40), QRectF(8, 468, 200, 34)),
        )
        for bounds, expected in cases:
            self.assertEqual(placement(bounds, frame, canvas, 200), expected)
        self.assertEqual(placement(frame, frame, canvas, 700).width(), 584)

    def test_paint_drives_switch_without_stale_click_or_undo_loss(self):
        doc, canvas = self.doc, self.canvas
        first = doc.add_effect("blur", 0., 2., x=.3, y=.4, w=.30, h=.22, radius=10.)
        self.assertTrue(until(lambda: self.quick.bar is not None, 1))
        old = self.quick.bar
        self.assertEqual(old.slider.value(), 25)
        second = doc.add_effect("blur", 0., 2., x=.7, y=.5, w=.30, h=.22, radius=30.)
        old.buttons["delete"].click()
        self.assertEqual(doc.selected(), [second])
        self.assertTrue(until(lambda: self.quick.bar and self.quick.bar.slider.value() == 75, 1))
        self.assertEqual(self.quick.bar.identity, (second["id"], "mosaic"))
        doc.undo()
        self.assertTrue(until(lambda: self.quick.bar and self.quick.bar.identity[0] == first["id"], 1))
        doc.undo(redo=True)
        self.assertTrue(until(lambda: self.quick.bar and self.quick.bar.identity[0] == second["id"], 1))
        canvas.playing = True
        canvas.update()
        self.assertTrue(until(lambda: self.quick.bar is None, 1))
        canvas.playing = False
        canvas.update()
        self.assertTrue(until(lambda: self.quick.bar and self.quick.bar.isVisible(), 1))
        self.assertEqual(len(doc.data["effects"]), 2)

    def test_splitter_grab_and_release_even_without_movement(self):
        from PySide6.QtWidgets import QSplitter, QWidget
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(QWidget())
        splitter.addWidget(self.canvas)
        splitter.resize(900, 420)
        splitter.show()
        try:
            self.doc.add_effect("blur", 0., 2., x=.5, y=.6, w=.25, h=.2)
            self.assertTrue(until(lambda: self.quick.bar is not None, 1))
            handle = splitter.handle(1)
            QTest.mousePress(handle, Qt.MouseButton.LeftButton)
            self.assertTrue(until(lambda: self.quick.bar is None, 1))
            QTest.mouseRelease(handle, Qt.MouseButton.LeftButton)
            self.assertTrue(until(lambda: self.quick.bar is not None, 1))
            self.assertFalse(self.quick.resizing)
        finally:
            self.canvas.setParent(None)
            splitter.close()
            splitter.deleteLater()

    def test_mask_controls_drag_commit_copy_delete_undo(self):
        doc = self.doc
        item = doc.add_effect("blur", 0, 2, x=.5, y=.4, w=.30, h=.22, radius=10., dim=.27)
        bar = self.sync()
        self.assertTrue(bar.isVisible())
        self.assertEqual((bar.width(), bar.height()), (317, 34))
        self.assertEqual((bar.slider.width(), bar.slider.height()), (72, 28))
        self.assertEqual(bar.slider.value(), 25)
        self.assertTrue(bar.buttons["blur"].isChecked())
        before = len(doc.undo_stack)
        click = Qt.MouseButton.LeftButton
        QTest.mousePress(bar.slider, click, pos=QPoint(21, 13))
        for x in (28, 35, 47, 57, 65):
            QTest.mouseMove(bar.slider, QPoint(x, 13))
        QTest.mouseRelease(bar.slider, click, pos=QPoint(65, 13))
        self.assertAlmostEqual(item["radius"], 40.)
        self.assertEqual(len(doc.undo_stack), before + 1)
        doc.undo()
        self.sync()
        self.assertEqual(bar.slider.value(), 25)
        bar = self.click("spotlight")
        self.assertEqual((bar.slider.value(), bar.slider.maximum()), (27, 75))
        self.assertTrue(bar.buttons["spotlight"].isChecked())
        QTest.mouseDClick(bar.slider, click, pos=QPoint(50, 14))
        self.assertAlmostEqual(doc.selected()[0]["opacity"], .22)
        self.click("blur")
        self.click("spotlight")
        self.assertAlmostEqual(doc.selected()[0]["opacity"], .22)
        self.click("duplicate")
        clone = doc.selected()[0]
        self.assertNotEqual(clone["id"], item["id"])
        self.assertAlmostEqual(clone["x"], .53)
        self.assertAlmostEqual(clone["y"], .43)
        self.assertEqual(len(doc.data["effects"]), 2)
        self.assertIsNone(self.click("delete"))
        self.assertEqual(len(doc.data["effects"]), 1)
        doc.undo()
        self.assertEqual(doc.selected()[0]["id"], clone["id"])

    def test_tilt_matches_native_presets_and_reverts_to_screen(self):
        item = self.doc.add_effect("tilt", 0., 2., pitch=1., yaw=2., roll=4., perspective=.72)
        bar = self.sync()
        self.assertEqual((bar.width(), bar.height()), (204, 34))
        self.assertEqual([bar.buttons[k].width() for k in POSES], [39, 39, 39, 39])
        for title in POSES:
            self.click(title)
            self.assertEqual(_preset(_pose(item)), title)
            self.assertEqual([x for x in POSES if bar.buttons[x].isChecked()], [title])
            self.assertEqual((item["roll"], item["perspective"]), (4., .72))
        self.doc.position = 4.
        self.assertIsNotNone(self.sync())
        with patch.object(self.canvas, "select_screen", create=True) as screen:
            self.assertIsNone(self.click("delete"))
            screen.assert_called_once_with()
        self.doc.undo()
        self.assertEqual(self.doc.selected()[0]["type"], "tilt")

    def test_image_and_title_animation_menu_keep_legacy_slide(self):
        from studio.editor_tools import EditorActionMenu
        for kind, extra in (("image", dict(path=self.path)), ("text", dict(text="标题", face="headline"))):
            with self.subTest(kind=kind):
                item = self.doc.add_effect(kind, 0, 3, x=.5, y=.5, w=.3, h=.19,
                                           animation="slideTopLeft", exit_animation="fade", **extra)
                bar = self.sync()
                self.assertEqual((bar.width(), bar.height()), (159, 34))
                self.assertEqual(bar.buttons["entrance"].text(), "滑入")
                for index, expected in ((3, "slideTopLeft"), (1, "fade"), (0, "none"), (2, "pop"), (3, "slideLeft")):
                    self.click("entrance")
                    menu = app.activePopupWidget().findChild(EditorActionMenu)
                    self.assertEqual([r.text() for r in menu.rows], ["无", "淡入", "弹出", "滑入"])
                    QTest.mouseClick(menu.rows[index], Qt.MouseButton.LeftButton)
                    self.assertEqual(item["animation"], expected)
                    self.assertEqual(item["exit_animation"], "fade")
                    self.sync()
                self.click("backdrop")
                self.assertTrue(item["hide_screen"])
                self.assertTrue(bar.buttons["backdrop"].isChecked())
                self.click("backdrop")
                self.assertFalse(item["hide_screen"])
                self.assertIsNone(self.click("delete"))

    def test_visibility_during_drag_playback_crop_and_multiple_selection(self):
        other = self.doc.add_effect("blur", 0., 2., x=.5, y=.6, w=.4, h=.3)
        item = self.doc.add_effect("image", 0., 2., path=self.path, x=.5, y=.3, w=.2, h=.1)
        bar = self.sync()
        bounds = self.canvas.bounds(item)
        self.assertLessEqual(bar.geometry().bottom(), bounds.top()-8)
        handle = QPointF(bounds.center().x(), bounds.top()-20)
        with patch.object(self.canvas, "sticker_handle", return_value=handle, create=True):
            self.assertLessEqual(self.sync().geometry().bottom(), handle.y()-17)
        for field, value in (("playing", True), ("skimming", True), ("crop", [0,0,1,1]),
                             ("drag", ("test",))):
            original = getattr(self.canvas, field)
            setattr(self.canvas, field, value)
            self.quick.sync(self.canvas.rect_for_frame())
            self.assertIsNone(self.quick.bar)
            setattr(self.canvas, field, original)
            self.assertIsNotNone(self.sync())
        self.doc.position = 2.
        self.assertIsNone(self.sync())
        self.doc.position = .5
        self.doc.choose(item, other)
        self.assertIsNone(self.sync())
        self.doc.choose(other)
        self.doc.data["locks"].append("blur")
        self.assertIsNone(self.sync())

    def _motion_editor(self):
        from types import SimpleNamespace
        from studio.motion_editor import MotionEditor
        canvas = self.canvas
        canvas.monitor = SimpleNamespace(canvas=canvas, position=canvas.resized)
        canvas.inspector = SimpleNamespace(page="test")
        canvas.is_closed = False
        owner = MotionEditor(canvas)
        self.addCleanup(owner.close)
        page = Path(self.files.name) / "sample.dmhtml"
        page.write_text("<p>Example</p>", encoding="utf-8")
        item = self.doc.add_effect("motion", 0., 3., path=self.path, html_path=str(page),
                                   html_size=[320, 180], html_duration=3., w=.8, h=.8)
        owner.sync()
        owner.timer.stop()
        owner.elements = [
            dict(key="bg", name="背景", kind="background", x=0, y=0, w=320, h=180, fill="#000000"),
            dict(key="pic", name="Picture", kind="image", x=15, y=70, w=50, h=40),
            dict(key="tx", name="Title", kind="text", x=90, y=65, w=100, h=24,
                 text="Example", color="#101010", fontWeight=400),
        ]
        return owner, item

    def test_motion_background_swatch_image_and_parameter_visibility(self):
        from PySide6.QtWidgets import QToolButton
        owner, item = self._motion_editor()
        owner.select({"bg"})
        self.assertTrue(owner.toolbar.isVisible())
        self.assertEqual(owner.toolbar.width(), 65)
        self.assertEqual(owner.toolbar.swatch.toolTip(), "填充颜色")
        QTest.mouseClick(owner.toolbar.swatch, Qt.MouseButton.LeftButton)
        self.assertTrue(owner.toolbar.swatch.popup.isVisible())
        owner.toolbar.swatch.popup.close()
        owner.select({"bg", "pic"})
        self.assertIsNone(owner.toolbar)
        owner.select({"pic"})
        self.assertEqual(owner.toolbar.width(), 36)
        owner.preview({"pic": {"scale": 1.75}})
        self.assertTrue(owner.toolbar.isHidden())
        self.assertTrue(owner.overlay.isHidden())
        owner.end_preview()
        self.assertTrue(owner.toolbar.isVisible())
        self.assertTrue(owner.overlay.isVisible())
        with patch.object(owner, "change", return_value=True) as change:
            button = owner.toolbar.findChild(QToolButton)
            self.assertEqual(button.property("glyph"), "eye")
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            change.assert_called_once_with("pic", "hidden", True, "隐藏动效元素")
        self.assertFalse(owner.selected)
        self.assertIsNone(owner.toolbar)

    def test_motion_contact_multi_selection_and_text_double_click(self):
        owner, item = self._motion_editor()
        canvas = self.canvas
        click, shift = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier
        place = owner.placement()
        pic = place.rect(owner.element("pic"))
        text = place.rect(owner.element("tx")).center().toPoint()
        edge = QPointF(pic.left()-2.5, pic.center().y())
        self.assertEqual(place.pick(owner.elements, edge, {}), "pic")
        self.assertIsNone(place.pick(owner.elements, edge-QPointF(1,0), {}))
        QTest.mouseMove(canvas, pic.center().toPoint())
        self.assertTrue(until(lambda: ("pic", False) in owner.overlay.contacts, 1))
        self.assertEqual(owner.overlay.contacts["pic", False].name, "contact")
        QTest.mouseClick(canvas, click, pos=pic.center().toPoint())
        QTest.mouseClick(canvas, click, shift, pos=pic.center().toPoint())
        self.assertEqual(owner.selected, {"pic"})
        QTest.mouseClick(canvas, click, shift, pos=text)
        self.assertEqual(owner.selected, {"pic","tx"})
        self.assertIsNone(owner.toolbar)
        with patch.object(owner, "preview"), patch.object(owner, "_move") as move:
            QTest.mousePress(canvas, click, shift, pos=text)
            QTest.mouseMove(canvas, text+QPoint(2,0))
            self.assertEqual(owner.selected, {"pic","tx"})
            self.assertFalse(owner.offset.isNull())
            QTest.keyClick(canvas, Qt.Key.Key_Escape)
            QTest.mouseRelease(canvas, click, shift, pos=text+QPoint(2,0))
            self.assertIsNone(owner.press)
            self.assertTrue(owner.offset.isNull())
            move.assert_not_called()
        QTest.mouseClick(canvas, click, shift, pos=pic.center().toPoint())
        self.assertEqual(owner.selected, {"tx"})
        self.assertEqual(owner._move_updates(QPointF(-1.5, 2.5)), {"tx":{"dx":-2, "dy":3}})
        owner.select({"pic","tx"})
        QTest.mouseDClick(canvas, click, pos=text)
        self.assertEqual(owner.selected, {"tx"})
        self.assertEqual(owner.inline.text(), "Example")
        QTest.keyClick(owner.inline, Qt.Key.Key_Escape)
        app.processEvents()
        self.assertIsNone(owner.inline)

    def test_main_track_marquee_overlay_space_and_camera_slot_priority(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent
        owner, item = self._motion_editor()
        canvas = self.canvas
        click = Qt.MouseButton.LeftButton
        item.update(w=1.,h=1.,cameraSlot=dict(source="camera",x=0.,y=0.,width=1.,
                                                 height=1.,radius=0.,aspect=16/9))
        place = owner.placement()
        blank = place.map.map(QPointF(240, 104))
        text = place.rect(owner.element("tx")).center()

        def press(position):
            return owner.eventFilter(canvas, QMouseEvent(QEvent.Type.MouseButtonPress,
                position, canvas.mapToGlobal(position), click, click, Qt.KeyboardModifier.NoModifier))

        with patch.object(canvas,"within_camera",return_value=True):
            self.assertFalse(press(blank))
            self.assertTrue(press(text))
            self.assertEqual(owner.selected, {"tx"})
            owner._cancel_drag()
        self.assertFalse(press(blank))
        self.assertIsNone(owner.press)
        self.assertFalse(owner.selected)
        # The parent clamps an oversized motion's resize grips to the canvas.
        # A layer underneath a clamped grip must not steal its press.
        item.update(w=1.4, h=1.4)
        shape = canvas.controls.shape(item)
        grip = shape.grips[0]
        self.assertTrue(shape.hit(grip).startswith("corner"))
        with patch("motion.placement.Placement.pick", return_value="pic") as pick:
            self.assertFalse(press(grip))
            pick.assert_not_called()
        clip = self.doc.data["clips"][0]
        clip.update(html_path=item["html_path"], html_size=item["html_size"])
        self.doc.choose(clip)
        rows = owner.elements
        owner.sync()
        owner.timer.stop()
        owner.elements = rows
        place = owner.placement()
        text = place.rect(owner.element("tx")).center()
        with patch.object(canvas,"within_camera",return_value=True):
            self.assertFalse(press(text))
            self.assertIsNone(owner.press)
        QTest.mousePress(canvas, click, pos=place.map.map(QPointF(5,50)).toPoint())
        QTest.mouseRelease(canvas, click, pos=place.map.map(QPointF(240,130)).toPoint())
        self.assertEqual(owner.selected, {"tx","pic"})
        QTest.mouseClick(canvas, click, pos=place.map.map(QPointF(240,130)).toPoint())
        self.assertFalse(owner.selected)

    def test_motion_text_toolbar_cancel_submit_typography_and_no_stale_target(self):
        from PySide6.QtWidgets import QAbstractButton
        owner, item = self._motion_editor()
        owner.select({"tx"})
        bar = owner.toolbar
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.swatch.toolTip(), "文字颜色")
        with patch.object(owner, "change", return_value=True) as change:
            QTest.mouseClick(bar.edit, Qt.MouseButton.LeftButton)
            self.assertTrue(owner.inline.isVisible())
            self.assertEqual(owner.inline.width(), 240)
            QTest.keyClicks(owner.inline, "discard")
            QTest.keyClick(owner.inline, Qt.Key.Key_Escape)
            app.processEvents()
            self.assertIsNone(owner.inline)
            change.assert_not_called()
            QTest.mouseClick(bar.edit, Qt.MouseButton.LeftButton)
            QTest.keyClicks(owner.inline, "save")
            QTest.keyClick(owner.inline, Qt.Key.Key_Return)
            self.assertTrue(until(lambda: change.called))
            change.assert_called_once_with("tx", "text", "save", "修改动效文字")
            change.reset_mock()
            owner.start_text()
            QTest.keyClicks(owner.inline, "dismissed")
            owner.inline.window().close()
            self.assertTrue(until(lambda: change.called))
            change.assert_called_once_with("tx", "text", "dismissed", "修改动效文字")
            change.reset_mock()
            QTest.mouseClick(bar.findChild(QAbstractButton, "motionBold"), Qt.MouseButton.LeftButton)
            change.assert_called_once_with("tx", "fontWeight", 700, "切换动效粗体")
            choice = bar.findChild(QAbstractButton, "motionFont")
            QTest.mouseClick(choice, Qt.MouseButton.LeftButton)
            self.assertTrue(choice.isChecked())
            app.activePopupWidget().close()
            self.assertFalse(choice.isChecked())
            change.reset_mock()
            owner.start_text()
            QTest.keyClicks(owner.inline, "do not apply")
            QTest.keyClick(owner.inline, Qt.Key.Key_Return)
            owner.select({"pic"})
            app.processEvents()
            change.assert_not_called()

