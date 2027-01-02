"""State and input ownership across all six editor library pages."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QWheelEvent
from PySide6.QtTest import QTest

import ui_motion
from test_studio import Host, app, project, until
from studio import assistant, assistant_setup, preference_clients, storage
from studio.library_pages import KEY, TITLES


class LibraryPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName() != "offscreen":
            raise unittest.SkipTest("Offscreen test only")
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.base = Path(cls.temp.name)
        cls.external = Mock(side_effect=AssertionError("Unexpected client access"))
        for owner, name in (
            (preference_clients, "executable"),
            (preference_clients, "_run"),
            (preference_clients, "install"),
            (preference_clients, "sign_in"),
            (assistant, "run_request"),
            (assistant, "cli_reply"),
            (assistant_setup, "review_cli"),
        ):
            cls.enterClassContext(patch.object(owner, name, cls.external))
        cls.scan = cls.enterClassContext(patch.object(assistant_setup.Providers, "scan"))
        cls.host = Host(app, cls.base / "settings", cls.base / "captures")
        for k, v in {
            KEY: "AI",
            "recorder/introduced": True,
            "recorder/show_guide": False,
            "onboarding.tour.editor.completed": True,
            "onboarding.editor.exportPreferences.v1.seen": True,
            "ui/theme": "light",
            "ui/language": "zh",
            "ui/follow_language": False,
            "edit/autosave": False,
            "cache/enabled": False,
        }.items():
            cls.host.settings.setValue(k, v)
        cls.host.start(storage.capture_project(project(cls.base), [0.1], False))
        cls.editor = cls.host.editor
        cls.editor.monitor.output.setMuted(True)
        cls.editor.resize(1400, 905)
        app.processEvents()
        ui = cls.editor.library
        cls.launch = (ui.section, ui.pages.current.key, ui.assistant_page is not None, cls.scan.call_count)
        cls.launched_pages = tuple(ui.pages.pages)
        cls.baseline = deepcopy(cls.editor.doc.data)

    @classmethod
    def tearDownClass(cls):
        cls.editor._force = True
        cls.host.quit_app()
        QTest.qWait(260)
        cls.external.assert_not_called()

    def setUp(self):
        self.w = self.editor
        self.w.monitor.pause()
        self.w.resize(1400, 905)
        self.w.activateWindow()
        self.lib = self.w.library
        self.doc = self.w.doc
        self.doc.commit()
        self.doc.data = deepcopy(self.baseline)
        self.doc.choose()
        self.doc.undo_stack.clear()
        self.doc.redo_stack.clear()
        self.doc.mark_saved()
        self.w.changed_selection()
        self.addCleanup(app.setProperty, "dogsc.reducedMotion", app.property("dogsc.reducedMotion"))
        app.setProperty("dogsc.reducedMotion", True)
        self.w.switch("media")
        self.w.setFocus()
        self.lib.shelf.toggle_search(False)
        app.processEvents()
        self.scan.reset_mock()

    def tearDown(self):
        self.external.assert_not_called()
        app.processEvents()

    def test_restores_last_page_including_legacy_keys_without_starting_a_provider(self):
        self.assertEqual(self.launch, ("assistant", "assistant", True, 0))
        self.assertEqual(self.launched_pages, ("assistant",))
        for raw, key in [(name, page) for page, name in TITLES.items()] + [
            ("文本", "captions"),
            ("图层", "titles"),
            ("unrecognized", "media"),
            (False, "media"),
        ]:
            self.w.settings.setValue(KEY, raw)
            self.lib.restore_page()
            self.assertEqual(self.lib.section, key)
            self.assertEqual(self.lib.pages.current.key, key)
        self.scan.assert_not_called()
        self.w.switch("music")
        self.assertEqual(self.w.settings.value(KEY), "声音")
        self.w.switch("assistant")
        self.assertEqual(self.w.settings.value(KEY), "AI")
        self.scan.assert_called_once()

    def test_application_shortcut_focus_and_cancel_after_reverse(self):
        shelf = self.lib.shelf
        self.w.setFocus()
        QTest.keyClick(self.w, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(until(shelf.search.hasFocus))
        QTest.keyClicks(shelf.search, "test")
        app.setProperty("dogsc.reducedMotion", False)
        self.w.switch("titles")
        self.assertFalse(shelf.search.hasFocus())
        self.assertIsNone(self.lib.shelf)
        self.assertTrue(
            self.lib.pages.pages["media"].testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        )
        self.w.setFocus()
        QTest.keyClick(self.w, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(until(shelf.search.hasFocus))
        self.assertIs(shelf, self.lib.shelf)
        self.assertEqual(shelf.search.text(), "test")
        QTest.keyClick(shelf.search, Qt.Key.Key_Escape)
        self.assertFalse(shelf.search.text())
        QTest.keyClick(shelf.search, Qt.Key.Key_Escape)
        self.assertFalse(shelf.search.isVisible())

    def test_original_easing_and_interrupted_return_do_not_move_outgoing_page(self):
        app.setProperty("dogsc.reducedMotion", False)
        media = self.lib.pages.current
        self.w.switch("titles")
        titles = self.lib.pages.current
        media.leave.pause()
        titles.enter.pause()
        titles.enter.setCurrentTime(44)
        media.leave.setCurrentTime(44)
        self.assertEqual(media.y(), 0)
        self.assertEqual(titles.y(), 4)
        self.assertAlmostEqual(media.opacity, 1 - ui_motion.value("monoOut", 0.044))
        self.assertAlmostEqual(titles.opacity, ui_motion.value("libraryEnter", 0.044))
        titles.enter.setCurrentTime(105)
        self.assertAlmostEqual(titles.opacity, ui_motion.value("libraryEnter", 0.105))
        a, b = media.opacity, titles.opacity
        self.w.switch("media")
        self.assertAlmostEqual(media.opacity, a)
        self.assertAlmostEqual(titles.opacity, b)
        self.assertTrue(until(lambda: media.effect is None and titles.effect is None))
        self.assertTrue(media.isVisible())
        self.assertFalse(titles.isVisible())
        self.assertEqual((media.y(), titles.y()), (0, 4))
        self.assertEqual(media.size(), self.lib.pages.size())

    def test_toolbar_fade_cancels_without_reviving_hidden_buttons(self):
        header = self.lib.header_actions
        heading = self.lib.title
        self.assertTrue(header.isVisible())
        self.assertEqual(heading.text(), "素材")
        self.assertEqual(self.lib.import_button.size().toTuple(), (57, 28))
        self.assertEqual(self.lib.find_button.size().toTuple(), (26, 26))
        app.setProperty("dogsc.reducedMotion", False)
        self.w.switch("music")
        for fade in (header.fade, heading.fade):
            fade.pause()
            fade.setCurrentTime(44)
        self.assertTrue(header.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        title_weights = heading._weights()
        self.assertAlmostEqual(title_weights["配乐与音效"], ui_motion.value("fade", 0.044))
        self.assertAlmostEqual(title_weights["素材"], header.opacity.opacity())
        self.w.switch("media")
        self.assertAlmostEqual(heading._weights()["素材"], title_weights["素材"])
        self.assertFalse(header.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.w.switch("titles")
        self.assertTrue(until(header.isHidden))
        self.assertFalse(self.lib.find_button.isVisible())
        self.assertFalse(self.lib.import_button.isVisible())
        self.assertEqual(heading.text(), "标题")

    def test_search_reversal_moves_focus_and_uses_separate_layout_and_transition_curves(self):
        shelf = self.lib.shelf
        search = shelf.search_bar
        app.setProperty("dogsc.reducedMotion", False)
        try:
            shelf.toggle_search(True)
            for animation in (search.enter, search.reflow):
                animation.pause()
                animation.setCurrentTime(57)
            alpha = ui_motion.value("standard", 0.057)
            self.assertAlmostEqual(search.fade.opacity(), alpha)
            self.assertEqual(search.surface.y(), round(-6 * (1 - alpha)))
            self.assertEqual(search.height(), round(37 * ui_motion.value("wash", 0.057)))
            self.assertTrue(shelf.search.hasFocus())
            shelf.search.setText("unmatched")
            shelf.toggle_search(False)
            self.assertFalse(shelf.search.isVisible())
            self.assertFalse(shelf.search.hasFocus())
            self.assertFalse(shelf.search.text())
            search.reflow.pause()
            search.reflow.setCurrentTime(31)
            origin = search.height()
            shelf.toggle_search(True)
            self.assertEqual(search.height(), origin)
            self.assertTrue(until(lambda: search.fade is None and search.height() == 37))
            self.assertEqual(search.surface.geometry().getRect(), (12, 0, shelf.width() - 24, 28))
            self.assertTrue(shelf.search.hasFocus())
            self.assertEqual(search.clear.property("glyph"), "clear")
        finally:
            app.setProperty("dogsc.reducedMotion", True)
            shelf.toggle_search(False)

    def test_media_filters_and_scope_preserve_active_folders_and_reverse_smoothly(self):
        shelf = self.lib.shelf
        s = shelf.switch
        f = shelf.chips
        shelf.go(False)
        shelf.choose_type("")
        self.assertEqual([b.size().toTuple() for b in s.buttons.values()], [(126, 24)] * 2)
        self.assertEqual(
            [b.geometry().getRect() for b in f.buttons.values()], [(i * 49, 0, 47, 26) for i in range(6)]
        )
        with patch.object(shelf, "populate") as populate:
            s.buttons[False].click()
            f.buttons[""].click()
            populate.assert_not_called()
        app.setProperty("dogsc.reducedMotion", False)
        try:
            b = f.buttons["recording"]
            pt = QPointF(3, 4)
            app.sendEvent(b, QEnterEvent(pt, pt, pt))
            b.hover.pause()
            b.hover.setCurrentTime(37)
            self.assertAlmostEqual(b.hover.current, ui_motion.value("micro", 0.037))
            b.click()
            f.motion.pause()
            f.motion.setCurrentTime(62)
            self.assertAlmostEqual(f.presented().x(), b.x() * ui_motion.value("wash", 0.062))
            s.buttons[True].click()
            self.assertTrue(shelf.shared)
            self.assertFalse(shelf.type_filter)
            self.assertFalse(b.isEnabled())
            s.slide.pause()
            s.slide.setCurrentTime(37)
            self.assertAlmostEqual(s.presented().x(), 2 + 128 * ui_motion.value("snappy", 0.037))
            f.scope.pause()
            f.scope.setCurrentTime(61)
            self.assertAlmostEqual(b.visibility, 1 - ui_motion.value("page", 0.061))
            x = s.presented().x()
            alpha = b.visibility
            s.buttons[False].click()
            self.assertAlmostEqual(s.presented().x(), x)
            self.assertAlmostEqual(b.visibility, alpha)
            self.assertTrue(until(lambda: b.visibility == 1.0 and s.presented().x() == 2))
            self.assertTrue(b.isEnabled())
            self.assertTrue(b.isVisible())
        finally:
            app.setProperty("dogsc.reducedMotion", True)
            shelf.go(False)
            shelf.choose_type("")

    def test_thumbnail_slider_keeps_fractional_width_and_original_keyboard_step(self):
        shelf = self.lib.shelf
        shelf.layout_mode(True)
        shelf.resize_items(-1.0)
        slider = shelf.size
        default = 302.0 / 3 - 14
        self.assertAlmostEqual(slider.default, default)
        self.assertEqual(slider.accessibleDescription(), "87 pt · 每行 3 项")
        try:
            shelf.grow.click()
            self.assertAlmostEqual(shelf.view.zoom, default + 12)
            self.assertEqual(slider.accessibleDescription(), "99 pt · 每行 2 项")
            shelf.shrink.click()
            self.assertEqual(shelf.view.zoom, -1)
            slider.setFocus()
            QTest.keyClick(slider, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
            self.assertAlmostEqual(shelf.view.zoom, default + 2)
            QTest.mouseDClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(60, 14))
            self.assertEqual(shelf.view.zoom, -1)
            slider.setValue(88.125)
            self.assertEqual(shelf.settings.value("media/tile_width", type=float), 88.125)
            app.setProperty("dogsc.reducedMotion", False)
            shelf.layout_buttons[False].click()
            self.assertFalse(slider.isVisible())
            switch = shelf.layout_choice
            switch.slide.pause()
            switch.slide.setCurrentTime(46)
            self.assertAlmostEqual(switch.presented().x(), 26 * ui_motion.value("snappy", 0.046))
            shelf.layout_buttons[True].click()
            self.assertTrue(slider.isVisible())
            self.assertEqual(slider._precise, 88.125)
        finally:
            app.setProperty("dogsc.reducedMotion", True)
            shelf.layout_mode(True)
            shelf.resize_items(-1.0)

    def test_thumbnail_grid_wraps_at_the_unrounded_swift_column_boundary(self):
        from studio.asset_bin import CLASS
        from PySide6.QtWidgets import QListWidgetItem

        shelf = self.lib.shelf
        shelf.layout_mode(True)
        view = shelf.view
        view.clear()
        for index in range(7):
            item = QListWidgetItem(str(index))
            item.setData(CLASS, "import_recording")
            view.addItem(item)
        try:
            for preferred, widths in (
                (-1.0, [101, 100, 101]),
                (86.67, [101, 100]),
                (88.0, [102, 102]),
                (288.0, [302]),
            ):
                view.zoom = preferred
                view.resize_cards()
                view.doItemsLayout()
                rects = [view.visualItemRect(view.item(i)) for i in range(view.count())]
                self.assertEqual([r.width() for r in rects if r.y() == rects[0].y()], widths)
                self.assertTrue(all(r.y() >= 0 for r in rects))
        finally:
            shelf.resize_items(-1.0)
            shelf.populate()

    def test_rail_heights_visibility_and_footer_separation(self):
        from studio.library import Rail

        rail = Rail()
        self.addCleanup(rail.close)
        rail.show()
        rail.choose("assistant")
        for height, cell in (
            (645, 55),
            (460, 53),
            (459, 55),
            (324, 34),
            (289, 30),
            (284, 30),
            (264, 30),
            (249, 30),
        ):
            rail.resize(60, height)
            app.processEvents()
            buttons = list(rail.buttons.values())
            self.assertEqual(rail.strip.height(), height - 80)
            self.assertEqual(list(rail.buttons), ["media","titles","captions","stickers","music","assistant"])
            self.assertEqual([b.height() for b in buttons], [cell] * 6)
            self.assertEqual(buttons[0].compact, height < 460)
            self.assertEqual(buttons[1].y() - buttons[0].y(), cell + (4 if height < 460 else 8))
            self.assertEqual(rail.record_btn.y(), rail.strip.height())
            self.assertEqual(rail.project_btn.y(), height - 42)
            self.assertEqual(rail.indicator, buttons[-1])
            self.assertEqual(rail.position, buttons[-1].y())
        self.assertEqual(rail.overflow, 49)
        pt = QPointF(12, 100)
        app.sendEvent(
            rail,
            QWheelEvent(
                pt,
                pt,
                QPoint(),
                QPoint(0, -120),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            ),
        )
        self.assertEqual(rail.scroll_offset, 49)
        self.assertEqual(rail.indicator.y() + 30, rail.strip.height() - 9)
        self.assertEqual(rail.position, rail.indicator.y())
        rail.resize(60, 645)
        self.assertEqual(rail.scroll_offset, 0)
        self.assertEqual(rail.buttons["media"].y(), 9)

    def test_record_action_tracks_setup_selection_and_review_without_launching_capture(self):
        b = self.w.rail.record_btn
        self.assertIs(b.shell, self.host.shell)
        with (
            patch.object(self.host, "toggle_record") as action,
            patch.object(self.host.shell, "editor_open", True),
        ):
            for phase, label in (
                ("setup", "隐藏录制条"),
                ("recording", "显示录制控件"),
                ("review", "回看录制"),
                ("selecting", "正在选择录制范围"),
                ("idle", "显示录制条"),
            ):
                self.host.shell.phase_changed.emit(phase)
                self.assertEqual(b.isEnabled(), phase != "selecting")
                self.assertEqual(b.toolTip(), label)
                self.assertEqual(b.active, phase != "idle")
                b.click()
            self.assertEqual(action.call_count, 4)
        b.update_action(self.host.shell.phase)

    def test_editor_import_packs_local_html_before_both_project_readers_and_favorites(self):
        import json
        from PySide6.QtGui import QImage
        from studio.dialogs import Progress
        from formats import load_mac
        from motion.document import read_local

        root = self.base / "page-import"
        root.mkdir()
        entry = root / "entry.html"
        picture = root / "image.png"
        image = QImage(5, 5, QImage.Format.Format_RGB32)
        image.fill(0xFF3687FA)
        self.assertTrue(image.save(str(picture), "PNG"))
        source = '<img src="image.png">'
        entry.write_text(source, "utf-8")
        settings = self.host.settings
        previous = settings.value("library/folder")
        settings.setValue("library/folder", str(root / "favorites"))
        try:
            with patch.object(Progress, "run", lambda parent, title, work: work(lambda _: None, lambda: False)):
                self.w._import_files([str(entry)], "import_asset")
                prepared = Path(self.doc.data["assets"][-1])
                self.assertNotEqual(prepared, entry)
                self.lib.shelf.go(True)
                self.w._import_files([str(entry)], "import_asset")
            self.assertFalse(self.lib.shelf.shared)
            self.assertEqual(self.lib.shelf.store.load()["assets"], [])
            self.lib.shelf.favorite([str(entry)])
            favorite = Path(self.lib.shelf.store.load()["assets"][0])
            self.assertEqual(favorite.read_bytes(), prepared.read_bytes())
            self.assertEqual(read_local(entry), source)
            picture.rename(root / "moved.png")
            target = root / "offline.dogscproject"
            storage.save(self.doc.data, target, create=True)
            native = target / "project.json"
            doc, _, warnings = storage.load(target)
            mac, notes = load_mac(native, json.loads(native.read_text("utf8")))
            self.assertFalse(warnings or notes)
            for data in (doc, mac):
                local = next(Path(p) for p in data["assets"] if p.endswith("entry.html"))
                self.assertTrue(local.is_relative_to(target))
                self.assertEqual(read_local(local).count("data:image/png;base64,"), 1)
        finally:
            if previous is None:
                settings.remove("library/folder")
            else:
                settings.setValue("library/folder", previous)
            self.lib.shelf.go(False)

    def test_first_visit_starts_notice_timer_for_a_removal_from_another_page(self):
        from studio.library_notice import Removals

        manager = Removals(self.lib)
        shelf = self.lib.shelf
        file = Path(self.doc.data["clips"][0]["path"])
        copy = Path(shelf.store.add([file])[0])
        with patch("studio.library_recycle.recycle", side_effect=AssertionError("Video")):
            manager.remove(shelf.store, [copy])
            self.assertIsNotNone(manager.pending)
            self.assertFalse(manager.timer.isActive())
            manager.attach(shelf)
            self.assertTrue(manager.notice.isVisible())
            self.assertTrue(manager.timer.isActive())
            manager.forget()
        self.assertTrue(copy.exists())

    def test_library_video_removal_notice_restores_favorite_without_timeline_undo(self):
        shelf = self.lib.shelf
        store = shelf.store
        original = Path(self.doc.data["clips"][0]["path"])
        copy = Path(store.add([original])[0])
        before = len(self.doc.undo_stack)
        shelf.go(True)
        try:
            with patch(
                "studio.library_recycle.recycle", side_effect=AssertionError("Never move favorite videos")
            ):
                shelf.remove([str(copy)])
            model = self.lib.removals
            self.assertTrue(model.timer.isActive())
            self.assertEqual(model.timer.interval(), 8000)
            self.assertNotIn(str(copy), store.load()["assets"])
            self.assertEqual(copy.read_bytes(), original.read_bytes())
            box = model.notice
            self.assertTrue(box.isVisible())
            self.assertEqual(box.text, "已从素材库移除 1 项")
            self.assertEqual(box.undo.text(), "撤销")
            self.assertGreaterEqual(box.x(), 12)
            self.assertLessEqual(box.x() + box.width(), shelf.width() - 12)
            self.assertEqual(box.y() + box.height(), shelf.view.y() + shelf.view.height() - 10)
            self.assertFalse(box.grab().isNull())
            box.undo.click()
            self.assertIn(str(copy), store.load()["assets"])
            self.assertEqual(shelf.view.count(), 1)
            self.assertIsNone(model.pending)
            self.assertFalse(model.timer.isActive())
            shelf.toggle_favorite(str(copy))
            self.assertIsNotNone(model.notice)
            model.timer.timeout.emit()
            self.assertIsNone(model.pending)
            self.assertIsNone(model.notice)
            self.assertNotIn(str(copy), store.load()["assets"])
            self.assertEqual(len(self.doc.undo_stack), before)
        finally:
            self.lib.removals.forget()
            shelf.go(False)

    def test_real_caption_scroll_and_assistant_draft_survive_page_switches(self):
        with self.doc.edit("导入字幕"):
            self.doc.data["clips"][0]["duration"] = 200.0
            self.doc.data["effects"] = [
                dict(id=f"caption-{i}", type="subtitle", start=float(i), duration=0.8, text=str(i))
                for i in range(150)
            ]
        self.w.switch("captions")
        captions = self.lib.cues
        scroll = self.lib.caption_scroll.verticalScrollBar()
        self.assertTrue(until(lambda: scroll.maximum() > 3000))
        scroll.setValue(1540)
        self.assertTrue(until(lambda: "caption-40" in captions.rows))
        self.w.switch("assistant")
        self.lib.chat.local = True
        self.lib.chat.changed.emit("providers")
        prompt = self.lib.ask
        prompt.setFocus()
        prompt.setPlainText("local draft")
        self.w.switch("titles")
        self.assertFalse(prompt.hasFocus())
        self.assertFalse(prompt.isVisible())
        self.w.switch("captions")
        self.assertIs(captions, self.lib.cues)
        self.assertEqual(scroll.value(), 1540)
        self.w.switch("assistant")
        self.assertIs(prompt, self.lib.ask)
        self.assertEqual(prompt.toPlainText(), "local draft")
        self.assertFalse(self.lib.chat.running)
        prompt.clear()

    def test_reduced_motion_hover_and_hidden_header_reentry(self):
        point = QPointF(3, 3)
        self.w.switch("titles")
        root = self.lib.pages.current
        self.assertEqual((root.y(), root.opacity), (0, 1.0))
        self.assertIsNone(root.effect)
        from studio.title_library import TitleTile

        tile = root.findChild(TitleTile)
        app.sendEvent(tile, QEnterEvent(point, point, point))
        self.assertEqual(tile._button_surface.hot.current, 1.0)
        app.sendEvent(tile, QEvent(QEvent.Type.Leave))
        self.assertEqual(tile._button_surface.hot.current, 0.0)
        app.setProperty("dogsc.reducedMotion", False)
        self.w.switch("music")
        self.w.collapse_library()
        self.assertTrue(all(page.effect is None for page in self.lib.pages.pages.values()))
        self.w.switch("titles")
        self.assertTrue(self.lib.isVisible())
        self.assertIs(root, self.lib.pages.current)
        self.assertTrue(until(lambda: root.effect is None))
