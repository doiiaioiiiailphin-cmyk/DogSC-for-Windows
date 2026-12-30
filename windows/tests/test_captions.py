"""RecorderCore and the real subtitle shelf, tested against local synthetic data."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest

from test_studio import Host, app, project, until
from speech import analysis
from studio import storage, subtitles
from studio.captions import (
    CaptionStyle, caption_actions, clean_text, clock, split_at, split_secondary, split_time
)
from studio.color_palette import HISTORY, parse_hex
from studio.document import Document, finish, new_clip, new_project
from studio.editor_tools import EditorActionMenu
from studio.inspector import CAPTION_STYLE


def fixture():
    return Document(new_project("字幕", [new_clip("", 10.)], 1920, 1080, 60))


class SubtitleSemantics(unittest.TestCase):
    def test_original_core_multiline_cues_and_separate_srt(self):
        native = "1\n00:00:01,235 --> 00:00:03,504\n第一行\nsecond line\n"
        other = "1\n00:00:01,235 --> 00:00:03,504\nEnglish\n"
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.srt"
            path.write_text(native, encoding="utf-8-sig")
            cues = subtitles.read_srt(path, 5., multiline=True)
            self.assertEqual(cues[0]["text"], "第一行\nsecond line")
            self.assertEqual(cues[0]["second"], "")
            cues[0]["second"] = "English"
            expected, second = subtitles.native_tracks(cues)
            self.assertEqual(expected, native)
            self.assertEqual(second, other)
            extra = path.with_suffix(".secondary.srt")
            subtitles.write_tracks([(path, expected), (extra, second)])
            self.assertEqual(path.read_bytes(), native.encode("utf8"))
            self.assertEqual(extra.read_bytes(), other.encode("utf8"))
            with self.assertRaises(OSError):
                subtitles.write_tracks([(path, "unpublished"), (Path(root) / "absent" / "missing", other)])
            self.assertEqual(path.read_bytes(), native.encode("utf8"))

    def test_original_cleanup_and_clock(self):
        self.assertEqual(clean_text("呃 价格，1,234.50！"), "价格 1,234.50")
        self.assertEqual(clean_text("嗯"), "")
        self.assertEqual(clock(59.999), "00:59.99")
        self.assertEqual(clock(3601.125), "60:01.12")
        self.assertEqual(clock(-1), "00:00.00")
        self.assertEqual(split_secondary("hello good world", .55), ("hello good", "world"))
        self.assertEqual(split_secondary("甲，乙丙", .5), ("甲，", "乙丙"))
        self.assertEqual(split_secondary("👩‍💻", .5), ("👩‍💻", ""))

    def test_split_word_fraction_silence_and_limits(self):
        cue = {"text": "AB CDEF", "start": .1, "duration": 2.}
        words = [{"text": "AB", "start": .1, "end": .4},
                 {"text": "CDEF", "start": .6, "end": 1.6}]
        self.assertAlmostEqual(split_time(cue, cue["text"], 1, words), .25)
        self.assertAlmostEqual(split_time(cue, cue["text"], 3, words), .52)
        self.assertAlmostEqual(split_time(cue, cue["text"], 5, words), 1.1)
        self.assertAlmostEqual(split_time(cue, cue["text"], 3, []), .1 + 6 / 7)
        self.assertAlmostEqual(split_time(cue, "x"*90, 1, []), .25)
        self.assertAlmostEqual(split_time(cue, "x"*90, 89, []), 1.95)

    def test_grapheme_split_and_undo(self):
        doc = fixture()
        cue = doc.add_effect("subtitle", 1., 4., text="甲👩‍💻é好", second="hello world", **CAPTION_STYLE)
        second = split_at(doc, cue, 2)
        self.assertEqual((cue["text"], second["text"]), ("甲👩‍💻", "é好"))
        self.assertEqual((cue["second"], second["second"]), ("hello", "world"))
        self.assertEqual(finish(cue), second["start"])
        self.assertEqual(finish(second), 5.)
        self.assertEqual(second["start"], 3.)
        self.assertEqual(doc.selection, [second["id"]])
        doc.undo()
        self.assertEqual(len(doc.data["effects"]), 1)
        doc.data["locks"] = ["subtitle"]
        self.assertIsNone(split_at(doc, doc.data["effects"][0], 1))

    def test_only_matching_speech_cache_is_read(self):
        doc = fixture()
        with tempfile.TemporaryDirectory() as folder:
            key = str(Path(folder).absolute()), doc.data["id"]
            source = SimpleNamespace(words=[dict(s=1., e=1.8, t="word"), dict(s=4., e=4.5, t="next")],
                                     starts=[1., 4.], source="narration")
            identity = analysis._audio_key(doc.data, source.source)
            with patch.dict(analysis._analysis_cache, {key: ((identity, "en"), source)}):
                self.assertEqual(analysis.cached_words(doc.data, folder, 0., 2.),
                                 [dict(start=1., end=1.8, text="word")])
                with analysis._analysis_lock:
                    self.assertFalse(analysis.cached_words(doc.data, folder, 0., 2.))
                doc.data["clips"][0]["speed"] = 2.
                self.assertFalse(analysis.cached_words(doc.data, folder, 0., 2.))

    def test_hex_and_long_menu(self):
        self.assertEqual(parse_hex(" ab09cd "), "#AB09CD")
        for text in ("#123", "12345678", "red", "zzzzzz", "#1234af0"):
            self.assertIsNone(parse_hex(text))
        menu = EditorActionMenu("字幕", [(str(i), lambda: None) for i in range(21)])
        self.assertEqual(menu.height(), 408)
        menu.show()
        app.processEvents()
        self.assertGreater(menu.view.verticalScrollBar().maximum(), 0)
        menu.deleteLater()


class CaptionWidgets(unittest.TestCase):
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
        self.w.settings.setValue("editor.subtitles.styleExpanded", False)
        self.w.settings.remove(HISTORY)
        self.w.switch("captions")
        self.w.activateWindow()
        self.ui = self.w.library
        app.processEvents()

    def tearDown(self):
        if popup := app.activePopupWidget():
            popup.close()
        app.processEvents()

    def insert(self, start=.2, duration=1.5, **opts):
        item = self.w.add_effect("subtitle", start=start, duration=duration,
                                 **(dict(text="Hello 👩‍💻字幕", second="第二 语言") | opts))
        self.assertTrue(until(lambda: self.w.inspector.inputs["font"].isVisible()))
        return item

    def test_empty_actions_and_disclosure(self):
        self.assertEqual(self.ui.cues.count(), 0)
        self.assertTrue(self.ui.empty.isVisible())
        card = caption_actions(self.ui)
        self.assertEqual([row.isEnabled() for row in card.rows], [True, False, False, True, False])
        self.assertEqual([row.height() for row in card.rows], [28, 40, 40, 28, 28])
        self.assertEqual(card.width(), 225)
        self.assertEqual(card.height(), 181)
        self.ui.style_header.click()
        self.assertTrue(self.ui.style_control.isVisible())
        self.w.switch("titles")
        self.w.switch("captions")
        self.assertTrue(until(self.ui.style_control.isVisible))
        self.insert()
        populated = caption_actions(self.ui)
        self.assertTrue(all(row.isEnabled() for row in populated.rows))

    def test_insertion_and_selection_clocks(self):
        first = self.insert()
        self.insert(2.8)
        self.w.monitor.seek(.9)
        self.ui.caption_add.click()
        new = self.doc.selected()[0]
        self.assertAlmostEqual(new["start"], finish(first))
        self.assertAlmostEqual(finish(new), 2.8)
        self.assertAlmostEqual(self.doc.position, .9)
        line = self.ui.cues.rows[first["id"]]
        line.select()
        self.assertAlmostEqual(self.doc.position, .9)
        self.w.monitor.seek(4.2)
        line.select()
        self.assertAlmostEqual(self.doc.position, .21)
        self.assertTrue(line.selected)

    def test_edit_preview_split_undo_and_modified_return(self):
        first = self.insert(duration=2., text="abcd", second="before after")
        app.processEvents()
        line = self.ui.cues.rows[first["id"]]
        field = line.field
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, "abcdef")
        self.assertEqual(first["text"], "abcdef")
        self.assertEqual(self.w.inspector.inputs["text"].text(), "abcdef")
        cursor = field.textCursor()
        cursor.setPosition(3)
        field.setTextCursor(cursor)
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual(self.ui.cues.count(), 2)
        self.assertEqual([item["text"] for item in self.doc.data["effects"]], ["abc", "def"])
        self.assertEqual([item["second"] for item in self.doc.data["effects"]], ["before", "after"])
        self.doc.undo()
        self.assertEqual([item["text"] for item in self.doc.data["effects"]], ["abcd"])
        field = self.ui.cues.rows[first["id"]].field
        for modifier in (Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.AltModifier):
            field.setFocus()
            cursor = field.textCursor()
            cursor.setPosition(2)
            field.setTextCursor(cursor)
            QTest.keyClick(field, Qt.Key.Key_Return, modifier)
            self.assertEqual(self.ui.cues.count(), 1)
            self.assertEqual(field.toPlainText(), "abcd")

    def test_lock_and_explicit_empty_selection(self):
        first = self.insert()
        style = CaptionStyle(self.doc, [])
        style._write("bold", False)
        self.assertTrue(first["bold"])
        self.doc.data["locks"] = ["subtitle"]
        self.ui.sync_cues()
        self.assertTrue(self.ui.cues.rows[first["id"]].field.isReadOnly())
        self.assertFalse(self.ui.style_control.isEnabled())
        self.ui.style_control._write("bold", False)
        self.assertTrue(first["bold"])

    def test_inspector_drafts_submit_cancel_focus_loss_and_undo(self):
        cue=self.insert()
        before=len(self.doc.undo_stack)
        original=cue["text"]
        field=self.w.inspector.inputs["text"]
        field.setFocus()
        app.processEvents()
        self.assertEqual(field.height(),28)
        self.assertEqual(self.w.inspector.inputs["second"].height(),28)
        field.selectAll()
        QTest.keyClicks(field,"discard me")
        self.assertEqual(cue["text"],original)
        self.assertEqual(self.ui.cues.rows[cue["id"]].field.toPlainText(),original)
        QTest.keyClick(field,Qt.Key.Key_Escape)
        self.assertEqual(field.text(),original)
        self.assertEqual(len(self.doc.undo_stack),before)
        self.assertEqual(self.doc.selection,[cue["id"]])
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field,"one command")
        QTest.keyClick(field,Qt.Key.Key_Return)
        self.assertEqual(cue["text"],"one command")
        self.assertEqual(len(self.doc.undo_stack),before+1)
        translation=self.w.inspector.inputs["second"]
        translation.setFocus()
        translation.selectAll()
        QTest.keyClicks(translation,"second draft")
        self.assertNotEqual(cue["second"],"second draft")
        field.setFocus()
        self.assertEqual(cue["second"],"second draft")
        self.assertEqual(len(self.doc.undo_stack),before+2)
        self.doc.undo()
        self.assertEqual(self.doc.lookup(cue["id"])["second"],"第二 语言")
        self.doc.undo()
        self.assertEqual(self.doc.lookup(cue["id"])["text"],original)

    def test_switching_or_hiding_inspector_commits_the_original_cue_only(self):
        first=self.insert()
        second=self.insert(3.,text="next")
        self.doc.choose(first)
        self.w.changed_selection()
        field=self.w.inspector.inputs["text"]
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field,"new first")
        before=len(self.doc.undo_stack)
        self.doc.choose(second)
        self.w.changed_selection()
        app.processEvents()
        self.assertEqual((first["text"],second["text"]),("new first","next"))
        self.assertEqual(self.w.inspector.inputs["text"].text(),"next")
        self.assertEqual(len(self.doc.undo_stack),before+1)
        field=self.w.inspector.inputs["text"]
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field,"new second")
        self.w.inspector.home()
        self.assertEqual(second["text"],"new second")
        self.assertEqual(len(self.doc.undo_stack),before+2)
        self.doc.undo()
        self.assertEqual(self.doc.lookup(second["id"])["text"],"next")
        self.doc.undo()
        self.assertNotEqual(self.doc.lookup(first["id"])["text"],"new first")

    def test_long_project_uses_a_window_of_fields_and_scrolls(self):
        with self.doc.edit("导入字幕"):
            self.doc.data["clips"][0]["duration"] = 600.
            self.doc.data["effects"] = [
                {"id": f"line-{i}", "type": "subtitle", "start": i * .5, "duration": .4,
                 "text": f"Caption {i}", "second": ""} for i in range(1000)
            ]
        cues = self.ui.cues
        self.assertEqual(cues.count(), 1000)
        scroll = self.ui.caption_scroll.verticalScrollBar()
        self.assertTrue(until(lambda: scroll.maximum() > 35000))
        self.assertLess(len(cues.rows), 70)
        scroll.setValue(scroll.maximum())
        self.assertTrue(until(lambda: "line-999" in cues.rows))
        self.assertLess(len(cues.rows), 70)
        self.assertEqual(cues.rows["line-999"].field.toPlainText(), "Caption 999")
        cues.focus_cue("line-20")
        self.assertTrue(until(lambda: "line-20" in cues.rows))
        self.assertEqual(cues.rows["line-20"].field.toPlainText(), "Caption 20")

    def test_local_and_global_resets_and_mixed_values(self):
        a, b = self.insert(), self.insert(2., bold=False, size=50., animation="pop", second_visible=False)
        self.doc.choose(a, b)
        self.w.changed_selection()
        style = self.w.inspector.inputs["font"].parentWidget()
        self.assertTrue({"size", "bold", "second_visible", "animation"} <= style.mixed)
        style.inputs["bold"].click()
        self.assertTrue(a["bold"] and b["bold"])
        self.ui.style_control._write("color", "#E5484D")
        self.assertEqual((a["color"], b["color"]), ("#E5484D", "#E5484D"))
        self.assertEqual(b["size"], 50.)
        style = self.w.inspector.inputs["font"].parentWidget()
        style.reset_button.click()
        app.processEvents()
        self.assertTrue(b["second_visible"])
        self.assertEqual(b["size"], CAPTION_STYLE["size"])
        self.assertEqual(b["color"], "#E5484D")
        self.doc.undo()
        self.assertFalse(self.doc.lookup(b["id"])["second_visible"])
        self.doc.undo()
        self.assertEqual(self.ui.style_control.values["color"], "#FFFFFF")

    def test_color_palette_groups_preview_and_keeps_gray_hue(self):
        cue = self.insert()
        before = len(self.doc.undo_stack)
        style = self.w.inspector.inputs["font"].parentWidget()
        style.swatch.click()
        control = style.palette.content
        self.assertEqual((style.palette.width(), style.palette.height()), (274, 299))
        field=control.edit
        self.assertEqual((*field.mapTo(control, QPoint()).toTuple(),field.width(),field.height()),
                         (40, 210, 168, 15))
        self.assertEqual([(x.x(), x.width()) for x in control.chips[-8:]],
                         [(12,25),(43,25),(74,24),(104,25),(135,25),(166,25),(197,24),(227,25)])
        control.rebase(QColor("#0091FF"))
        hue = control.hue
        control.rebase(QColor("#707070"))
        self.assertAlmostEqual(control.hue, hue)
        QTest.mouseClick(control.plane, Qt.MouseButton.LeftButton, pos=QPoint(120, 75))
        self.assertAlmostEqual(control.sat, .5)
        self.assertAlmostEqual(control.bri, .5)
        control.edit.selectAll()
        QTest.keyClicks(control.edit, "#12ab56")
        self.assertEqual(cue["color"], "#12AB56")
        style.palette.close()
        app.processEvents()
        self.assertEqual(len(self.doc.undo_stack), before + 1)
        self.assertEqual(self.w.settings.value(HISTORY)[0], "#12AB56")
        self.doc.undo()
        self.assertEqual(self.doc.lookup(cue["id"])["color"], "#FFFFFF")

    def test_font_family_filter_always_offers_system_default(self):
        cue = self.insert()
        style = self.w.inspector.inputs["font"].parentWidget()
        style.family.click()
        picker = style.chooser
        self.assertTrue(until(lambda: picker.families.count() > 1))
        self.assertEqual((picker.popup.width(), picker.popup.height()), (270, 360))
        picker.search.setText("not-installed-family")
        self.assertFalse(picker.families.item(0).isHidden())
        self.assertTrue(picker.families.item(1).isHidden())
        family = picker.families.item(1).text()
        picker.search.setText(family.upper())
        self.assertFalse(picker.families.item(1).isHidden())
        picker.pick_result()
        self.assertEqual(cue["font"], family)
        self.assertTrue(style.reset_button.isVisible())

    def test_family_menu_reopens_and_uses_the_native_overflow_geometry(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent
        cue = self.insert()
        style = self.w.inspector.inputs["font"].parentWidget()
        families = tuple(f"Fixture family {i:02}" for i in range(40))
        with patch("studio.captions._families", return_value=families):
            for _ in range(3):
                style.family.click()
                picker = style.chooser
                view = picker.families
                self.assertTrue(until(lambda: view.count() == 41 and view.verticalScrollBar().isVisible()))
                self.assertEqual(picker.search.geometry().getRect(), (26, 10, 224, 15))
                self.assertEqual(view.geometry().getRect(), (0, 36, 260, 324))
                self.assertEqual(view.verticalScrollBar().width(), 15)
                first = view.visualItemRect(view.item(0))
                self.assertEqual((first.width(), first.height()), (237, 28))
                self.assertEqual(view.viewport().mapTo(picker, first.topLeft()), QPoint(4, 40))
                point = view.visualItemRect(view.item(2)).center()
                app.sendEvent(view.viewport(), QMouseEvent(QEvent.Type.MouseMove, point.toPointF(),
                              view.viewport().mapToGlobal(point).toPointF(), Qt.MouseButton.NoButton,
                              Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
                self.assertEqual(view.hot.active, 2)
                QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(view.press_row, 2)
                QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(-4, -4))
                self.assertIsNone(view.press_row)
                view.scrollToBottom()
                self.assertGreater(view.verticalScrollBar().value(), 0)
                picker.search.setText("family 29")
                self.assertTrue(until(lambda: not view.verticalScrollBar().isVisible()))
                self.assertEqual(view.verticalScrollBar().value(), 0)
                picker.popup.close()
                app.processEvents()
                self.assertFalse(cue.get("font"))

    def test_cue_actions_export_and_tidy(self):
        primary = self.insert(text="呃 这里，开始。", second="Start.")
        self.insert(2., text="嗯", second="leftover")
        self.w.process_captions("subtitle_tidy")
        self.assertEqual(self.ui.cues.count(), 1)
        self.assertEqual(self.doc.lookup(primary["id"])["text"], "这里 开始")
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "片.srt"
            with patch("studio.operations.QFileDialog.getSaveFileName", return_value=(str(output), "")):
                self.w.srt("srt_out")
            self.assertIn("\n这里 开始\n", output.read_text(encoding="utf8"))
            self.assertIn("\nStart\n", output.with_suffix(".secondary.srt").read_text(encoding="utf8"))

