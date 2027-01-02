"""Native 0.4.5 stickers, shelf editing, source time and package interop."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_studio import Host, app, project, until
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest

from engine.ink import catalog, edit_handles, paint_preview, thumbnail
from engine.render import Renderer
from formats import load_mac
from studio import storage
from studio.document import Document, project_for_render, slice_item
from studio.ink_library import add_sticker, sticker_spec, sticker_list, tool_sticker, update_sticker
from studio.ink_shelf import InkShelf, PersonalStickers, StickerTile
from ui_fonts import register_fonts


class Ink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        register_fonts(None)
        cls.tmp = TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.source = storage.capture_project(project(cls.base), [], False)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.doc = Document(storage.load(self.source)[0])

    def test_native_strokes_positions_and_handles(self):
        self.assertEqual(len(catalog()), 27)
        handles = 0
        for key, record in catalog().items():
            with self.subTest(key=key):
                e = sticker_spec(self.doc, key, .25)
                self.assertEqual(e["w"], record["width"])
                self.assertEqual(e["rotation"], record["rotationDegrees"])
                poses = [thumbnail(e["design"], e["w"], 180, t) for t in (0., .25, .5, .75, 1.)]
                self.assertNotEqual(poses[0], poses[-1])
                self.assertNotEqual(poses[1], poses[3])
                self.assertTrue(all(not image.isNull() for image in poses))
                args = (e, (1280, 720), QPointF(640., 360.), 1280/1920)
                for i, h in enumerate(edit_handles(*args)):
                    self.assertTrue(h["title"])
                    moved = edit_handles(*args, i, 32., 8.)
                    self.assertTrue(.02 <= moved["width"] <= 1.5)
                    self.assertTrue(0 <= moved["position"]["x"] <= 1)
                    self.assertTrue(0 <= moved["position"]["y"] <= 1)
                    self.assertEqual(moved["design"]["symbol"], e["design"]["symbol"])
                    handles += 1
        self.assertEqual(handles, 102)

    def test_thin_line_survives_folder_preview_downsampling(self):
        record = catalog()["ink.underline.minimal"]
        image = QImage(45, 42, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            paint_preview(p, QRectF(7, 6.5, 31, 29), record["design"], record["width"])
        self.assertGreater(sum(image.pixelColor(22, y).alpha() for y in range(42)), 90)

    def test_render_clock_split_delay_and_repeatability(self):
        import numpy as np
        e = sticker_spec(self.doc, "ink.pointer.gloss", .1)
        e = update_sticker(e, {"motion": {"delay": .2, "duration": .6}})
        e["speed"] = 1.2
        graph = project_for_render(self.doc.data)
        with Renderer(graph) as r:
            baseline = [r.render(t, 640, 360) for t in (.1, .4, 1.)]
        graph["effects"].append(e)
        with Renderer(graph) as r:
            frames = [r.render(t, 640, 360) for t in (.1, .4, 1.)]
            self.assertTrue(np.array_equal(frames[0], baseline[0]))
            self.assertFalse(np.array_equal(frames[1], baseline[1]))
            self.assertFalse(np.array_equal(frames[2], baseline[2]))
            self.assertTrue(np.array_equal(frames[1], r.render(.4, 640, 360)))
        right = slice_item(e, .3, 1.7)
        self.assertAlmostEqual(right["in"], .24)
        graph["effects"][-1] = right
        with Renderer(graph) as r:
            self.assertTrue(np.array_equal(frames[1], r.render(.4, 640, 360)))
        right["design"]["motion"].update(delay=0., duration=0.)
        with Renderer(graph) as r:
            self.assertFalse(np.array_equal(frames[1], r.render(.4, 640, 360)))

    def test_package_native_design_and_poster(self):
        for i, key in enumerate(catalog()):
            e = sticker_spec(self.doc, key, 1.)
            e["in"], e["speed"], e["layer"] = .23, 1.5, i
            self.doc.data["effects"].append(e)
        target = self.base/"Ink.dogscproject"
        storage.save(self.doc.data, target, create=True)
        data = json.loads((target/"project.json").read_bytes())
        native = data["timeline"]["stickerClips"]
        self.assertEqual(len(native), 27)
        for n in native:
            path = target/n["relativePath"]
            self.assertTrue(path.is_file())
            self.assertFalse(QImage(str(path)).isNull())
        windows = storage.load(target)[0]
        mac, _ = load_mac(target/"project.json", data)
        for doc in (windows, mac):
            designs = [e for e in doc["effects"] if "design" in e]
            self.assertEqual(len(designs), 27)
            for e in designs:
                self.assertAlmostEqual(e["in"], .23)
                self.assertAlmostEqual(e["speed"], 1.5)
                self.assertIn(e["design"]["symbol"]+"."+e["design"]["motion"]["style"], catalog())

    def test_ink_clipboard_without_a_file_and_layer_collision(self):
        e = sticker_spec(self.doc, "ink.focus.gloss", 0., end=1., layer=0)
        self.doc.data["effects"].append(e)
        self.doc.choose(e)
        self.assertEqual(sticker_spec(self.doc, "ink.marker.gloss", .5, layer=0)["layer"], 1)
        payload = self.doc.copy_selection()
        self.doc.paste(payload, 1.5)
        copied = self.doc.selected()[0]
        self.assertNotEqual(e["id"], copied["id"])
        self.assertEqual(e["design"], copied["design"])
        self.assertNotIn("path", copied)

    def test_tool_and_personal_stickers(self):
        self.assertEqual(len(sticker_list()), 27)
        self.assertTrue(sticker_list("气泡"))
        e = tool_sticker(self.doc, dict(stickerID="ink.bubble.sketch", text="你好", start=.1, end=1.))
        self.assertEqual(e["design"]["text"], "你好")
        for invalid in ({"motion": {"height": 5}}, {"mirrored": True}, {"ink": "red"}):
            with self.assertRaises(ValueError):
                update_sticker(e, invalid)
        library = PersonalStickers(self.base)
        image = thumbnail(e["design"], e["w"], 160)
        key = library.load(image)
        self.assertEqual(key, library.load(image))
        library.favorite(key)
        reopened = PersonalStickers(self.base)
        self.assertIn(key, reopened.data["stars"])
        self.assertEqual(len(reopened.imports()), 1)
        copy = Path(reopened.publish(key, self.base/"placements"))
        with patch("studio.ink_shelf.QFile") as file:
            file.moveToTrash.return_value = (False, "")
            with self.assertRaises(OSError):
                reopened.remove(key)
            self.assertIn(key, reopened.imports())
            file.moveToTrash.return_value = (True, "")
            reopened.remove(key)
        self.assertTrue(copy.is_file())
        self.assertFalse(PersonalStickers(self.base).imports())


class InkWidgets(unittest.TestCase):
    def test_shelf_editor_and_canvas(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            source = storage.capture_project(project(base), [], False)
            host = Host(app, base/"prefs", base/"clips")
            for k, v in {"recorder/introduced": True, "recorder/show_guide": False, "edit/autosave": False,
                         "onboarding.editor.exportPreferences.v1.seen": True,
                         "ui/language": "zh", "cache/enabled": False}.items():
                host.settings.setValue(k, v)
            host.start(source)
            w = host.editor
            try:
                w.monitor.output.setMuted(True)
                w.resize(1400, 900)
                w.activateWindow()
                w.switch("stickers")
                shelf = w.findChild(InkShelf)
                self.assertTrue(until(lambda: shelf.isVisible()))
                shelf.toggle("arrow")
                self.assertTrue(until(lambda: shelf.amounts["arrow"] == 1.))
                shelf.search.setText("ink.arrow.minimal")
                self.assertTrue(until(lambda: any(b.isVisible() for b in shelf.content.findChildren(StickerTile))))
                tile = next(b for b in shelf.content.findChildren(StickerTile) if b.isVisible())
                self.assertEqual(tile.spec(), {"stickerID": "ink.arrow.minimal"})
                tile.favorite()
                self.assertIn(tile.key, shelf.personal.data["stars"])
                tile.click()
                panel = w.inspector
                self.assertTrue(until(lambda: "ink_duration" in panel.inputs))
                item = panel.item
                c = w.monitor.canvas
                self.assertTrue(until(lambda: c.controls.shape() is not None))
                point = c.controls.shape().ink_handles[2][0]
                moved = point+QPointF(1., 16.)
                self.assertTrue(c.controls.press(point))
                self.assertTrue(c.controls.move(moved))
                self.assertTrue(c.controls.release(moved))
                self.assertNotEqual(item["design"]["motion"]["bend"], 0.)
                panel.group_buttons[0].buttons()[1].click()
                self.assertTrue(until(lambda: item["design"]["motion"]["style"] == "sketch"))
                panel.inputs["ink_delay"].setValue(30)
                self.assertAlmostEqual(item["design"]["motion"]["delay"], .3)
                for key in ("ink.focus.gloss", "ink.bubble.minimal", "ink.steps.sketch", "ink.marker.gloss"):
                    e = add_sticker(w, key)
                    self.assertTrue(until(lambda: panel.item is e and "ink_duration" in panel.inputs))
                    if "text" in e["design"]:
                        field = panel.inputs["ink_text"]
                        field.setText("2 3")
                        field.editingFinished.emit()
                        self.assertEqual(e["design"]["text"], "2 3")
                panel.inputs["ink_mirrored"].click()
                self.assertTrue(e["design"]["mirrored"])
                w.activateWindow()
                app.processEvents()
                w.invoke("find_asset")
                self.assertEqual(w.library.section, "stickers")
                self.assertTrue(until(shelf.search.hasFocus, 1.))
                image = thumbnail(e["design"], e["w"], 160)
                shelf.load([image, image])
                self.assertTrue(shelf.busy)
                self.assertTrue(until(lambda: not shelf.busy))
                self.assertEqual(shelf.expanded, "mine")
                self.assertEqual(len(shelf.personal.imports()), 1)
                key = next(iter(shelf.personal.imports()))
                photo = add_sticker(w, key)
                self.assertTrue(Path(photo["path"]).is_file())
                self.assertIn(photo["path"], w.doc.data["assets"])
                self.assertNotEqual(photo["path"], shelf.personal.imports()[key]["path"])
            finally:
                w._force = True
                host.quit_app()
                QTest.qWait(200)


if __name__ == "__main__":
    unittest.main()
