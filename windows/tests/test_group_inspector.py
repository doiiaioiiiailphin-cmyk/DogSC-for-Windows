"""Synthetic multiselections matching the GroupViews macOS fixture."""

from __future__ import annotations

from copy import deepcopy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from studio.document import Document, new_clip, new_project, uid
from studio.inspector import Inspector
from studio.group_inspector import selection_title


def fixture():
    def item(kind, **kwargs):
        return dict(id=uid(), type=kind, start=0.0, duration=2.0) | kwargs

    clips = [new_clip("fixture.mp4", 3), new_clip("fixture.mp4", 3)]

    def later(kind, **kwargs):
        return item(kind, start=3.0, **kwargs)

    effects = [
        item("image", w=0.38, x=0.5, y=0.5, rotation=0.0, shadow=0.24, radius=18),
        later("image", w=0.48, x=0.5, y=0.5, rotation=30.0, shadow=0.24, radius=18, border=4.0),
        later("video", w=1.0, video_aspect=9 / 16, h=1.0),
        item("spotlight", transition_style="none", radius=22.0, opacity=0.22),
        later("spotlight", radius=32.0, transition_style="linear", opacity=0.22),
        item("audio", volume=0.6, fade_in=0.5, fade_out=1.0, muted=False, duck=True),
        later("audio", volume=0.35, fade_in=0.5, fade_out=1.0, muted=True, duck=True),
        item("subtitle", text="First"),
        later("subtitle", text="Second"),
        item("zoom", scale=1.6, easing="smooth", automatic=False),
        later("zoom", scale=1.8, easing="smooth", automatic=True),
        item("tilt", yaw=0, pitch=0, roll=0, scale=1.0, perspective=0.65, easing="smooth"),
    ]
    return new_project(
        "DogSC Fixture",
        clips,
        1920,
        1080,
        effects=effects,
        camera_motion=[item("camera_motion", size=0.35, opacity=1.0, roundness=0.5, easing="smooth")],
        screen_effects=[later("screen_effects")],
    )


def cases(doc):
    clips = doc.data["clips"]

    def of(*kinds):
        return [i for i in doc.items(auxiliary=True) if i.get("type") in kinds]

    return {
        "primary": clips,
        "sticker": of("image"),
        "mixed": [of("image")[0], of("video")[0], of("spotlight")[0], of("audio")[-1]],
        "spotlight": of("spotlight"),
        "camera": of("tilt", "camera_motion", "screen_effects"),
        "zoom": of("zoom"),
        "audio": of("audio"),
        "subtitle": of("subtitle"),
    }


class GroupInspector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.doc = Document(fixture())
        self.ui = Inspector(self.doc)
        self.ui.resize(322, 645)
        self.ui.show()
        self.addCleanup(self.release)
        self.process()

    def release(self):
        self.ui.close()
        self.ui.deleteLater()
        self.process()

    def process(self):
        for _ in range(3):
            self.app.processEvents()

    def choose(self, items):
        items = cases(self.doc)[items] if isinstance(items, str) else items
        self.doc.choose(*items)
        self.ui.selection()
        self.process()
        self.assertEqual(self.ui.page, "group")
        self.assertTrue(self.ui.group_subtitle.isVisible())
        self.assertEqual(self.ui.title.text(), selection_title(items))
        return self.ui.inputs

    def test_borderless_choice_keeps_accent_with_and_without_hover(self):
        from studio.theme import ink
        inputs = self.choose("primary")
        control = next(w for w in inputs.values()
                       if isinstance(w, QPushButton) and w.accessibleName() == "背景")
        QTest.mouseMove(self.ui, QPoint(1, 1))
        self.process()
        self.assertEqual(control.property("tint"), ink.action)
        pixels = control.grab().toImage()
        self.assertTrue(any(pixels.pixelColor(x, y).name() == ink.action.lower()
                            for y in range(pixels.height()) for x in range(pixels.width() // 2)))
        QTest.mouseMove(control, control.rect().center())
        self.process()
        self.assertEqual(control.grab().toImage(), pixels)
        QTest.mouseMove(self.ui, QPoint(1, 1))
        self.process()
        self.assertEqual(control.grab().toImage(), pixels)

    def test_sections_and_count_by_scope(self):
        sections = {
            "primary": ["画面", "光标", "主轨声音"],
            "sticker": ["画面叠加", "贴图"],
            "mixed": ["画面叠加", "视频", "贴图", "柔化与突出", "音频"],
            "spotlight": ["柔化与突出"],
            "camera": ["屏幕 3D", "摄像头运动", "画面效果"],
            "zoom": ["缩放"],
            "audio": ["音频"],
            "subtitle": ["字幕样式"],
        }
        for case, titles in sections.items():
            with self.subTest(case=case):
                self.choose(case)
                visible = [
                    w.property("accessibilityIdentifier")
                    for w in self.ui.content.findChildren(QPushButton)
                    if w.isVisible()
                    and str(w.property("accessibilityIdentifier")).startswith("inspector.section.")
                ]
                self.assertEqual(visible, ["inspector.section." + s for s in titles])
                self.assertTrue(self.ui.inputs["group_delete"].isEnabled())
        self.ui.back.click()
        self.process()
        self.assertFalse(self.doc.selection)
        self.assertTrue(self.ui.group_subtitle.isHidden())

    def test_adjust_two_primary_segments_without_replacing_styles(self):
        left, right = self.doc.data["clips"]
        left["style"].update(frame="mac", frame_inner=12.0, radius=18.0, x=0.3)
        right.update(inserted_id=uid(), uses_frame_style=False)
        right["style"].update(frame="none", radius=3.0, x=0.8)
        controls = self.choose("primary")
        self.assertEqual(controls["group_primary_radius_field"].text(), "—")
        controls["group_primary_radius"].setValue(37)
        self.assertEqual((left["style"]["frame_inner"], left["style"]["radius"]), (37.0, 18.0))
        self.assertEqual(right["style"]["radius"], 37)
        self.assertTrue(right["uses_frame_style"])
        controls["group_primary_padding"].setValue(215)
        for clip in (left, right):
            self.assertAlmostEqual(clip["style"]["padding"], 215 / 10.8)
        self.assertEqual((left["style"]["x"], right["style"]["x"]), (0.3, 0.8))
        controls["group_recording_cursor_size"].setValue(203)
        self.assertEqual(left["style"]["cursor_size"], 2.03)
        self.assertNotIn("cursor_size", right["style"])
        controls["group_primary_system_volume"].setValue(40)
        self.assertEqual([row["style"]["system_volume"] for row in (left, right)], [0.4, 0.4])
        self.assertEqual(self.doc.data["style"], {})

    def test_multiple_attachments_keep_their_own_geometry(self):
        controls = self.choose("mixed")
        selected = {item["type"]: item for item in self.doc.selected()}
        untouched = deepcopy([item for item in self.doc.items() if item["id"] not in self.doc.selection])
        self.assertEqual(controls["group_visual_w"].minimum(), 10)
        controls["group_visual_w"].setValue(74)
        controls["group_visual_opacity"].setValue(52)
        for key in ("image", "video"):
            self.assertEqual(selected[key]["w"], 0.74)
            self.assertEqual(selected[key]["opacity"], 0.52)
        self.assertAlmostEqual(selected["video"]["h"], 0.74)
        self.assertEqual(selected["spotlight"]["opacity"], 0.22)
        controls["group_video_mask_radius"].setValue(27)
        self.assertEqual(selected["video"]["mask_radius"], 0.27)
        controls["group_sound_volume"].setValue(50)
        self.assertEqual(selected["audio"]["volume"], 0.5)
        self.assertNotIn("volume", selected["video"])
        self.assertEqual(untouched, [item for item in self.doc.items() if item["id"] not in self.doc.selection])

    def test_subtitle_mixed_readout_survives_show_and_old_popup(self):
        from studio.inspector import ValueBox

        one, two = cases(self.doc)["subtitle"]
        one.update(size=42, box=0.33, y=0.74)
        two.update(size=56, box=0.48, y=0.83)
        controls = self.choose("subtitle")
        style = controls["font"].parentWidget()
        fields = style.findChildren(ValueBox)
        self.assertEqual([field.text() for field in fields], ["—"] * 3)
        controls["box"].setValue(75000)
        self.assertEqual((one["box"], two["box"]), (0.75, 0.75))
        self.assertEqual(fields[1].text(), "75%")
        self.doc.choose(*cases(self.doc)["audio"])
        style._write("size", 35)
        style.reset()
        self.assertEqual((one["size"], two["size"]), (42, 56))

    def test_mixed_same_as_first_exact_entry_and_reset(self):
        controls = self.choose("sticker")
        field = controls["group_visual_w_field"]
        self.assertEqual(field.text(), "—")
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, "38")
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.process()
        self.assertEqual([e["w"] for e in self.doc.selected()], [0.38, 0.38])
        self.assertEqual(field.text(), "38%")
        self.assertEqual(len(self.doc.undo_stack), 1)
        QTest.mouseDClick(controls["group_sticker_border"], Qt.MouseButton.LeftButton)
        self.assertEqual([e["border"] for e in self.doc.selected()], [0.0, 0.0])
        self.assertEqual(len(self.doc.undo_stack), 2)
        self.doc.undo()
        self.assertEqual([e.get("border", 0) for e in self.doc.selected()], [0, 4])

    def test_drag_is_one_undo_entry_for_both(self):
        controls = self.choose("sticker")
        slider = controls["group_visual_opacity"]
        before = deepcopy(self.doc.data)
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(31, 14))
        for x in (33, 35, 39, 52, 74):
            QTest.mouseMove(slider, QPoint(x, 14))
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(74, 14))
        self.assertIsNone(self.doc._gesture)
        self.assertEqual(len(self.doc.undo_stack), 1)
        values = [e["opacity"] for e in self.doc.selected()]
        self.assertEqual(values[0], values[1])
        self.doc.undo()
        self.assertEqual(self.doc.data, before)

    def test_audio_duration_mixed_fades_and_toggle(self):
        one, two = cases(self.doc)["audio"]
        one.update(duration=0.48)
        two.update(duration=1.25)
        controls = self.choose("audio")
        controls["group_sound_fade_in"].setValue(235)
        self.assertEqual([e["fade_in"] for e in self.doc.selected()], [0.48, 1.25])
        self.assertEqual(controls["group_sound_fade_in_field"].text(), "—")
        toggle = controls["group_sound_muted"]
        self.assertTrue(toggle.property("mixed"))
        toggle.click()
        self.process()
        self.assertTrue(all(e["muted"] for e in self.doc.selected()))
        self.assertFalse(self.ui.inputs["group_sound_muted"].property("mixed"))

    def test_zoom_preserves_tracking_except_when_editing_focus(self):
        controls = self.choose("zoom")
        controls["group_zoom_scale"].setValue(251)
        self.assertEqual([e["scale"] for e in self.doc.selected()], [2.51, 2.51])
        self.assertEqual([e["automatic"] for e in self.doc.selected()], [False, True])
        controls["group_zoom_x"].setValue(73)
        self.assertTrue(all(not e["automatic"] and e["x"] == 0.73 for e in self.doc.selected()))
        self.doc.selected()[0]["target"] = "video"
        self.assertNotIn("group_zoom_automatic", self.choose("zoom"))

    def test_mask_subtypes_and_transition_menu(self):
        controls = self.choose("spotlight")
        self.assertIn("group_mask_opacity", controls)
        self.assertEqual(controls["group_mask_transition_style"].text(), "—")
        with patch("studio.group_inspector.menu") as menu:
            controls["group_mask_transition_style"].click()
            menu.call_args.args[1][2][1]()
        self.assertTrue(all(e["transition_style"] == "smooth" for e in self.doc.selected()))
        self.process()
        self.doc.selected()[0]["type"] = "blur"
        controls = self.choose(cases(self.doc)["spotlight"] + [self.doc.selected()[0]])
        self.assertNotIn("group_mask_opacity", controls)
        controls["group_mask_intensity"].setValue(72)
        self.assertTrue(all(abs(e["radius"] - 28.8) < 1e-6 for e in self.doc.selected()))

    def test_shot_and_range_components_are_independent(self):
        controls = self.choose("camera")
        items = {e["type"]: e for e in self.doc.selected()}
        controls["group_camera_size"].setValue(71)
        controls["group_tilt_roll"].setValue(-122)
        controls["group_lens_vignette"].setValue(79)
        effect = items["screen_effects"]
        self.assertEqual(items["camera_motion"]["size"], 0.71)
        self.assertEqual(items["tilt"]["roll"], -122)
        self.assertNotIn("size", items["tilt"])
        self.assertEqual(effect["vignette_strength"], 0.79)
        self.assertEqual(effect["vignette"], 0)
        controls["group_lens_vignette_active"].click()
        self.assertEqual(effect["vignette"], 0.79)
        self.assertNotIn("vignette", items["tilt"])

    def test_stale_menu_locked_and_changed_targets_do_nothing(self):
        controls = self.choose("zoom")
        before = deepcopy(self.doc.data)
        with patch("studio.group_inspector.menu") as menu:
            controls["group_zoom_automatic"].click()
            callback = menu.call_args.args[1][0][1]
            self.choose("audio")
            callback()
        self.assertEqual(self.doc.data, before)
        self.doc.data["locks"] = ["zoom"]
        controls = self.choose("zoom")
        self.assertFalse(controls["group_delete"].isEnabled())
        controls["group_zoom_scale"].setValue(187)
        self.assertFalse(self.doc.undo_stack)

    def test_delete_keeps_final_primary_and_undo_restores_selection(self):
        items = self.doc.data["clips"] + cases(self.doc)["audio"]
        before = deepcopy(self.doc.data)
        controls = self.choose(items)
        original = list(self.doc.selection)
        controls["group_delete"].click()
        self.process()
        self.assertEqual([c["id"] for c in self.doc.data["clips"]], [before["clips"][-1]["id"]])
        self.assertFalse(any(e["type"] == "audio" for e in self.doc.data["effects"]))
        self.assertFalse(self.doc.selection)
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertEqual(self.doc.data, before)
        self.assertEqual(self.doc.selection, original)

    def draft(self, field):
        self.ui.activateWindow()
        self.process()
        QTest.mouseClick(field, Qt.MouseButton.LeftButton)
        self.process()
        self.assertTrue(field.readout.active)
        draft = field.readout.draft
        self.assertTrue(draft.isVisible())
        draft.selectAll()
        return draft

    def test_exact_draft_live_preview_commit_and_cancel(self):
        from studio.mixed_readout import parse_number

        self.assertEqual(parse_number(" 1，7 倍 "), 1.7)
        self.assertEqual(parse_number("2.5秒"), 2.5)
        self.assertEqual(parse_number("-15°"), -15)
        self.assertIsNone(parse_number("NaN"))
        self.assertIsNone(parse_number("1e9999"))
        field = self.choose("sticker")["group_visual_w_field"]
        draft = self.draft(field)
        self.assertEqual(draft.text(), "38")
        QTest.keyClick(draft, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(draft, "62,75%")
        self.assertEqual([i["w"] for i in self.doc.selected()], [0.6275, 0.6275])
        self.assertTrue(self.doc._gesture)
        self.assertFalse(self.doc.undo_stack)
        QTest.keyClick(draft, Qt.Key.Key_Return)
        self.assertIsNone(self.doc._gesture)
        self.assertEqual(field.text(), "63%")
        self.assertEqual(len(self.doc.undo_stack), 1)
        draft = self.draft(field)
        QTest.keyClicks(draft, "42")
        self.assertEqual([i["w"] for i in self.doc.selected()], [0.42, 0.42])
        QTest.keyClick(draft, Qt.Key.Key_Escape)
        self.assertEqual([i["w"] for i in self.doc.selected()], [0.6275, 0.6275])
        self.assertEqual(len(self.doc.undo_stack), 1)

    def test_invalid_input_focus_loss_and_external_selection(self):
        controls = self.choose("sticker")
        field = controls["group_visual_w_field"]
        draft = self.draft(field)
        QTest.keyClicks(draft, "54a")
        QTest.keyClick(draft, Qt.Key.Key_Return)
        self.assertTrue(draft.isVisible())
        self.assertTrue(field.readout.invalid)
        controls["group_sticker_rotation_field"].setFocus()
        self.process()
        self.assertEqual(field.text(), "—")
        self.assertFalse(self.doc.undo_stack)
        self.assertEqual([i["w"] for i in self.doc.selected()], [0.38, 0.48])
        QTest.keyClicks(self.draft(field), "68")
        self.doc.position = 1.7
        self.choose("audio")
        self.assertEqual([i["type"] for i in self.doc.selected()], ["audio", "audio"])
        self.assertEqual([i["w"] for i in cases(self.doc)["sticker"]], [0.38, 0.48])
        self.assertEqual(self.doc.position, 1.7)
        self.assertIsNone(self.doc._gesture)
        self.assertFalse(self.doc.undo_stack)

    def test_zoom_transaction_and_caption_rollback(self):
        from studio.inspector import ValueBox

        controls = self.choose("zoom")
        label = controls["group_zoom_automatic"]
        draft = self.draft(controls["group_zoom_x_field"])
        QTest.keyClicks(draft, "60")
        self.assertFalse(label.property("mixed"))
        QTest.keyClick(draft, Qt.Key.Key_Escape)
        self.assertTrue(label.property("mixed"))
        self.assertEqual(label.text(), "—")
        one, two = cases(self.doc)["subtitle"]
        one["box"], two["box"] = 0.3331, 0.4961
        controls = self.choose("subtitle")
        style = controls["font"].parentWidget()
        field = style.findChildren(ValueBox)[1]
        draft = self.draft(field)
        QTest.keyClicks(draft, "57")
        self.assertEqual([e["box"] for e in self.doc.selected()], [0.57, 0.57])
        QTest.keyClick(draft, Qt.Key.Key_Escape)
        self.assertEqual([e["box"] for e in self.doc.selected()], [0.3331, 0.4961])
        self.assertEqual(style.values["box"], 0.3331)
        self.assertEqual(field.text(), "—")
        QTest.keyClicks(self.draft(field), "65")
        controls["font"].setFocus()
        self.process()
        self.assertEqual([e["box"] for e in self.doc.selected()], [0.65, 0.65])
        self.assertEqual(len(self.doc.undo_stack), 1)

    def test_cursor_theme_hidden_styles_and_scroll_restoration(self):
        from studio.cursor_inspector import Tile, Swatch, DARK, WHITE

        gutter = self.ui.viewport.verticalScrollBar()
        normal = gutter.styleSheet()
        self.choose("primary")
        self.assertTrue(gutter.isVisible())
        self.assertEqual(gutter.width(), 17)
        gutter.setValue(gutter.maximum())
        self.assertGreater(gutter.value(), 0)
        tiles = self.ui.content.findChildren(Tile)
        next(t for t in tiles if t.key == DARK and t.isVisible()).click()
        self.process()
        swatches = [s for s in self.ui.content.findChildren(Swatch) if s.isVisible()]
        swatches[1].click()
        self.process()
        self.assertEqual([c["style"]["cursor"] for c in self.doc.selected()], [WHITE, WHITE])
        self.doc.selected()[0]["style"]["cursor"] = DARK
        self.ui.inputs["group_recording_cursor_visible"].click()
        self.process()
        self.assertTrue(all(c["style"]["cursor"] == "none" for c in self.doc.selected()))
        self.ui.inputs["group_recording_cursor_visible"].click()
        self.process()
        self.assertEqual([c["style"]["cursor"] for c in self.doc.selected()], [DARK, WHITE])
        self.ui.home()
        self.ui.show_page("cursor")
        self.process()
        self.assertEqual(gutter.styleSheet(), normal)
        self.assertEqual(gutter.width(), 15)

    def test_motion_title_and_video_scale_keep_unique_geometry(self):
        text = dict(id=uid(), type="text", text="Title", duration=2.0, start=0.0, w=0.7)
        motion = dict(id=uid(), type="motion", duration=2.0, start=0.0, w=0.8, h=0.45)
        self.doc.data["effects"].extend([text, motion])
        video = next(e for e in self.doc.items() if e.get("type") == "video")
        controls = self.choose([motion, text, video])
        controls["group_visual_w"].setValue(63)
        self.assertAlmostEqual(motion["h"], 0.45 * 0.63 / 0.8)
        self.assertEqual(video["h"], 0.63)
        self.assertTrue(text["preserve_aspect"])
        controls["group_sticker_rotation"].setValue(48)
        self.assertEqual(text["rotation"], 48.0)
        self.assertNotIn("rotation", motion)
        self.assertNotIn("rotation", video)
        controls = self.choose([text, motion])
        self.assertEqual(controls["group_visual_w"].minimum(), 2)

    def test_batched_values_in_windows_and_native_packages(self):
        import tempfile, json
        from pathlib import Path
        from test_engine_layers import write_image
        from test_engine_audio import tone
        from test_engine_video import make_video
        from studio.storage import save, load
        from formats import load_mac
        import numpy as np

        with tempfile.TemporaryDirectory(prefix="dogsc-group-") as tmp:
            folder = Path(tmp)
            movie = make_video(folder / "screen.mp4", fps=12, count=72)
            voice = folder / "voice.wav"
            sticker = folder / "test.png"
            write_image(sticker, np.full((40, 80, 3), 127, np.uint8))
            tone(voice, 480, seconds=6)
            for clip in self.doc.data["clips"]:
                clip.update(path=movie, source_duration=6.0, camera=movie, system_audio=str(voice))
            self.doc.data["clips"][-1]["in"] = 3.0
            for fx in self.doc.data["effects"]:
                path = {"audio": voice, "image": sticker, "video": movie}.get(fx["type"])
                if path:
                    fx["path"] = str(path)
            for scene, changes in [
                (
                    "primary",
                    {
                        "primary_border": 18,
                        "primary_radius": 39,
                        "primary_padding": 118,
                        "recording_cursor_size": 203,
                        "primary_system_volume": 61,
                    },
                ),
                ("sticker", {"visual_w": 57, "sticker_rotation": 68, "sticker_radius": 25}),
                ("mixed", {"visual_opacity": 68, "video_mask_radius": 21}),
                ("spotlight", {"mask_intensity": 72, "mask_opacity": 58, "mask_roundness": 19}),
                ("zoom", {"zoom_x": 33, "zoom_scale": 237}),
                ("camera", {"tilt_pitch": 22, "camera_size": 61, "lens_vignette": 79}),
                ("audio", {"sound_volume": 47, "sound_fade_in": 62}),
            ]:
                controls = self.choose(scene)
                for key, value in changes.items():
                    controls["group_" + key].setValue(value)
                self.process()
            self.choose("subtitle")["box"].setValue(68000)
            target = folder / "Sample.dogsc"
            save(self.doc.data, target, create=True)
            actual, _, warnings = load(target)
            native = json.loads((target / "project.json").read_text(encoding="utf-8"))
            native.pop("edit")
            native.pop("dogscWindows")
            mirror, notes = load_mac(target / "project.json", native)
            self.assertEqual(warnings, [])
            self.assertEqual(notes, [])
            for project in actual, mirror:
                restored = Document(project)
                for item in self.doc.items(auxiliary=True):
                    kind = item.get("type", "primary")
                    reopened = restored.lookup(item["id"])
                    self.assertIsNotNone(reopened, kind)
                    keys = {
                        "primary": ["border", "radius", "padding", "cursor_size", "system_volume"],
                        "image": ["w", "radius", "rotation"],
                        "video": ["mask_radius", "opacity"],
                        "spotlight": ["radius", "opacity", "roundness"],
                        "zoom": ["x", "scale", "automatic"],
                        "tilt": ["pitch"],
                        "camera_motion": ["size"],
                        "screen_effects": ["vignette_strength", "vignette"],
                        "audio": ["volume", "fade_in", "muted"],
                        "subtitle": ["box", "text"],
                    }[kind]
                    if kind == "primary":
                        item, reopened = item["style"], reopened["style"]
                    for key in keys:
                        self.assertEqual(item[key], reopened[key], (kind, key))
