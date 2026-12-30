"""No hardware events. Only known activity names in a synthetic pointer file."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import Renderer, frame_geometry, prepare_preview, preview_blocks, preview_spec
from engine.interaction import plan
from engine.keyboard import key_effects
from formats import build_mac, load_mac
from studio.document import Document, new_clip, new_project
from test_engine_video import make_video


class KeyboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="dogsc-key-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.video = make_video(cls.root / "window.mp4", count=96)
        cls.pointer = cls.root / "events.jsonl"
        with cls.pointer.open("w", encoding="utf8") as stream:
            for time, name in ((.2, "typing"), (.39, "typing"), (.8, "notAKey"), (1.91, "typing"),
                               (2.41, "copy"), (2.86, "paste")):
                event = dict(time=time, location={"x": .2, "y": .55}, kind="move", keyboardActivity=name)
                stream.write(json.dumps(event)+"\n")

    def setUp(self):
        source = new_clip(self.video, 4., pointer=str(self.pointer))
        self.doc = new_project("keys", [source], 320, 180, 30, style={"typing_sounds": True},
                               keys_managed=True)
        self.doc["effects"] = key_effects(self.doc)

    def test_continuous_synthetic_source_uses_one_window_across_rate_boundaries(self):
        # ProjectPointerTrack joins adjacent source ranges before constructing KeyboardHintClip.
        from engine.keyboard_native import limits
        doc=Document(self.doc)
        doc.split(1.)
        first,second=self.doc["clips"]
        second.update(speed=2.,duration=1.5)
        doc=Document(self.doc)
        self.doc["effects"]=key_effects(self.doc)
        typing,copy,paste=self.doc["effects"]
        self.assertEqual(typing["key_ticks"],[200000,390000,1910000])
        self.assertAlmostEqual(typing["start"],.2)
        self.assertAlmostEqual(typing["duration"],1.505)
        self.assertAlmostEqual(limits(self.doc,typing)[1],copy["start"])
        doc.trim(typing,2.3,False,dragging=True)
        self.assertAlmostEqual(typing["duration"],1.505)
        doc.trim(typing,.189,False)
        self.assertAlmostEqual(typing["duration"],1.505)
        for clip in (first,second):
            clip.update(pointer=self.pointer.name,path=Path(self.video).name)
        graph=build_mac(self.doc,folder=self.root)
        result,warnings=load_mac(self.root,graph)
        self.assertFalse(warnings)
        self.assertEqual(len(result["effects"]),3)
        self.assertEqual(result["effects"][0]["key_ticks"],[200000,390000,1910000])
        self.assertAlmostEqual(result["effects"][0]["duration"],1.505)
        self.assertEqual(result["effects"][0]["id"],typing["id"])
        for clip in (first,second):
            clip.update(pointer=str(self.pointer),path=self.video)
        second["in"]=1.2
        separated=key_effects(self.doc)
        self.assertEqual(len(separated),4)
        self.assertAlmostEqual(separated[0]["duration"],.8)
        self.assertEqual(separated[1]["key_ticks"],[1910000])

    def test_labels_source_ticks_and_nonuniform_speeds(self):
        from engine.keyboard import activity_label
        self.assertEqual(activity_label("redo"),"Ctrl Y")
        self.assertEqual(activity_label("redo",windows=False),"⇧ ⌘ Z")
        hints = self.doc["effects"]
        self.assertEqual([e["activity"] for e in hints], ["typing", "copy", "paste"])
        self.assertEqual(hints[0]["key_ticks"], [200000,390000,1910000])
        self.assertAlmostEqual(hints[0]["duration"], 2.21)
        self.assertEqual(hints[1]["text"], "Ctrl C")
        self.assertAlmostEqual(hints[1]["duration"], .45)
        self.assertEqual(key_effects(self.doc, windows=False)[1]["text"], "⌘ C")
        self.doc["clips"][0].update(speed=2., offsets={"pointer": .1})
        remapped = key_effects(self.doc)
        self.assertAlmostEqual(remapped[0]["start"], .05)
        self.assertEqual(remapped[0]["key_ticks"], [100000, 290000, 1810000])
        self.doc["clips"][0]["speed"] = 0.
        self.assertFalse(key_effects(self.doc))

    def test_plate_hit_bounds_and_audio_muting(self):
        doc = self.doc
        doc["style"].update(key_scale=1.2, key_opacity=.92, key_background_opacity=.75)
        doc["clips"][0].update(camera=self.video)
        with Renderer(doc) as r:
            displayed = r.render(.76, 640, 360)
            geometry = frame_geometry(doc, .76, 640, 360)
            key = geometry["key"]
            self.assertIsNotNone(key)
            np.testing.assert_allclose(r.geometry["key"], key)
            np.testing.assert_allclose(r.geometry["screen"], geometry["screen"])
            np.testing.assert_allclose(r.geometry["camera"], geometry["camera"])
            self.assertAlmostEqual(key[0]+key[2], 640*.96, delta=1.)
            self.assertAlmostEqual(key[1], 360*.05, delta=1.)
            doc["style"]["key_visible"] = False
            blank = r.render(.76, 640, 360)
            self.assertIsNone(r.geometry["key"])
            self.assertFalse(np.array_equal(blank, displayed))
            np.testing.assert_array_equal(blank[90:], displayed[90:])
        self.assertEqual(len(plan(doc, 0., 4.)), 3)
        doc["effects"][0]["hidden"] = True
        self.assertEqual(len(plan(doc, 0., 4.)), 3)
        doc["effects"][0]["muted"] = True
        self.assertFalse(plan(doc, 0., 4.))
        doc["effects"].clear()
        self.assertFalse(plan(doc, 0., 4.))

    def test_native_keyboard_edits_survive_retime_and_deletion(self):
        doc = self.doc
        hints = doc["effects"]
        hints[0].update(start=.3, duration=.95, muted=True)
        hints[1].update(hidden=True)
        hints.pop()
        doc["style"].update(key_scale=1.4, key_opacity=.8, key_background_opacity=.61)
        clip = doc["clips"][0]
        clip.update(pointer=self.pointer.name, path=Path(self.video).name)
        graph = build_mac(doc, folder=self.root)
        timeline = graph["timeline"]
        self.assertTrue(timeline["showsKeyboardHints"])
        self.assertFalse(timeline["stickerClips"])
        self.assertTrue(timeline["keyboardEdits"]["segments"][clip["id"]]["2860000"]["removed"])
        result, warnings = load_mac(self.root, graph)
        self.assertFalse(warnings)
        self.assertTrue(result["keys_managed"])
        self.assertAlmostEqual(result["style"]["key_scale"], 1.4)
        self.assertEqual(len(result["effects"]), 2)
        typing, copy = result["effects"]
        self.assertAlmostEqual(typing["start"], .3)
        self.assertAlmostEqual(typing["duration"], .95)
        self.assertTrue(typing["muted"])
        self.assertEqual(typing["key_ticks"], [390000])
        self.assertTrue(copy["hidden"])
        self.assertEqual(copy["activity"], "copy")

    def test_preview_profiles_and_fractional_boundaries(self):
        doc = self.doc
        doc["_cache"] = dict(root=str(self.root / "frames"), enabled=True, preview_edge=1920, preview_fps=60)
        doc.update(fps=59.94)
        self.assertEqual(preview_spec(doc), (1920, 1080, 59.94))
        parts = preview_blocks(doc, ranges=[(.1, .48)])
        self.assertEqual(len(parts), 1)
        self.assertAlmostEqual(parts[0][1], 30/59.94)
        fired = []
        prepared = prepare_preview(doc, ranges=[(.1, .48)], width=320, height=180,
                                  block_ready=lambda a,b:fired.append((a,b)), scan=False)
        self.assertEqual(parts, fired)
        self.assertEqual(parts, prepared)


if __name__ == "__main__":
    unittest.main()
