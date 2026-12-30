"""RecorderCore numerical reference cases and decoded title silhouettes."""
import os
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Renderer, frame_geometry
from engine.drawing import painting, surface
from engine.inspection import scene
from engine.media import image_as_array
from engine.stickers import element_progress, joined_indices, sample
from engine.titles import draw_title
from engine.typography import artwork, card_fields, cue_phase
from test_engine_layers import write_image
from test_engine_video import document


class TypographyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if not QFontDatabase.families():
            for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf", "consola.ttf", "georgia.ttf"):
                QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + name)
        cls.tmp = tempfile.TemporaryDirectory(prefix="dogsc-type-")
        cls.addClassCleanup(cls.tmp.cleanup)

    def test_two_lines_shrink_independently_keep_placement_and_margin(self):
        cue = dict(type="subtitle", text="甲乙", second="Short", start=0., duration=4.,
                   size=40., anchor="bottom", y=.9, animation="typewriter")
        cache = OrderedDict()

        def paint(t):
            canvas = surface(1920, 1080, False)
            with painting(canvas) as p:
                result = draw_title(p, cue, t, cache)
            return result, image_as_array(canvas).copy()

        a, initial = paint(0.)
        b, settled = paint(.2)
        self.assertEqual(a, b)
        self.assertAlmostEqual(a.bottom(), 972.)
        self.assertEqual(a.height(), 113.)  # ceil(40 * (1.25 + .72*1.30 + .12 + .45*1.1))
        self.assertEqual(initial[923:970, :, 0].sum(), settled[923:970, :, 0].sum())
        self.assertGreater(initial[923:970, :, 0].sum(), 2000)
        self.assertGreater(settled[..., 0].sum(), initial[..., 0].sum())
        cue.update(text="超长字幕 " * 100)
        c, _ = paint(.4)
        self.assertLess(c.height(), a.height())
        self.assertLessEqual(c.width(), 1920 * .9 + 2 * .45 * 40 + 1)
        cue.update(second_visible=False)
        d, _ = paint(.4)
        self.assertLess(d.height(), c.height())

    def test_entrance_equations_and_grapheme_boundaries(self):
        self.assertEqual(cue_phase("A", .14, .8, "rise"), (None, .875, 1., .125 * .35))
        self.assertAlmostEqual(cue_phase("A", .4, .14, "pop")[2], .86 + .14 * .875)
        self.assertEqual(cue_phase("é😀", .046, .14, "typewriter"), (2, .5, 1., 0.))
        self.assertEqual(cue_phase("👩‍💻家", .046, 3., "typewriter")[0], 3)
        self.assertEqual(cue_phase("abcd", .0, 1., "typewriter")[0], 0)
        self.assertEqual(cue_phase("a" * 80, 1.21, 3., "typewriter")[0], 80)

    def test_apple_artwork_used_until_text_changes(self):
        tiny = artwork("A", "bold", "#00FFFF")
        self.assertEqual(tiny.width(), 768)
        self.assertGreaterEqual(tiny.height(), 284)
        widths = {}
        for face in ("bold", "spaced", "chapter", "serif"):
            image = artwork("STUDIO 影片", face, "#FFFFFF")
            pixels = image_as_array(image)
            widths[face] = image.width()
            self.assertGreater(np.count_nonzero(pixels[..., 3]), 6000)
            self.assertLessEqual(image.width(), 2880)
            self.assertLessEqual(image.height(), 1024)
            self.assertEqual(int(pixels[0, 0, 3]), 0)
        self.assertGreater(widths["spaced"], widths["bold"])
        artwork_path = write_image(Path(self.tmp.name) / "original.png",
                                   np.full((100, 320, 4), (0, 20, 240, 255), np.uint8))
        title = dict(type="text", path=artwork_path, text="A", face="bold", color="#FFFFFF",
                     start=0., duration=2., w=.5, x=.5, y=.5, shadow=.6, shadow_radius=20.)
        title["card_original"] = list(card_fields(title))
        p = document("")
        p["effects"].append(title)
        with Renderer(p) as renderer:
            original = renderer.render(.5, 640, 360)
            title["text"] = "B"
            edited = renderer.render(.5, 640, 360)
            title["text"] = "A"
            np.testing.assert_array_equal(original, renderer.render(.5, 640, 360))
        self.assertGreater(original[180, 320, 2], 200)
        self.assertLess(original[..., 0].max(), 12)
        self.assertGreater(edited[..., 0].max(), 200)

    def test_join_and_overlapping_backdrop_never_reveal_screen(self):
        a = dict(type="image", duration=1., start=0., animation="pop", enter_duration=.4,
                 exit_duration=.4, hide_screen=True, hide_camera=True, animation_curve="smooth")
        b = a | dict(start=1.)
        fx = [a, b]
        self.assertEqual(joined_indices(fx, .8, .9), {0, 1})
        self.assertEqual(joined_indices(fx, 1.5, 1.6), set())
        for t in (.61, .9, 1., 1.11, 1.39):
            items, treatment = sample(fx, t)
            self.assertEqual(set(items), {0, 1})
            self.assertEqual(treatment[:2], (1., 1.))
        self.assertAlmostEqual(sample(fx, 1.)[0][0]["_transition"][2], .5)
        b.update(start=.92)
        p = document("")
        p["effects"] = fx
        for t in np.linspace(.5, 1.45, 24):
            _, _, style, _, screen, _ = scene(p, t)
            self.assertEqual(screen, 0.)
            self.assertFalse(style["camera_visible"])
        b.update(start=1.01)
        self.assertEqual(sample(fx, 1.005), ({}, (0., 0., 0., 0.)))
        self.assertEqual(element_progress(.5, "gentle"), .875)
        self.assertEqual(element_progress(.5, "swift"), .9375)
        self.assertEqual(element_progress(.5, "smooth"), .5)

    def test_hit_boxes_match_live_render_and_animation(self):
        path = write_image(Path(self.tmp.name) / "fixture.png",
                           np.full((180, 320, 3), (91, 54, 225), np.uint8))
        p = document(path)
        p["clips"][0]["crop"] = [.1, .15, .8, .7]
        p["style"].update(rotation=90, mirror=True, padding=8.)

        def add(kind, **values):
            p["effects"].append(dict(start=0., duration=2., id=str(len(p["effects"])), type=kind, **values))

        add("subtitle", text="两行", second="Caption", animation="pop", anchor="bottom", y=.96)
        add("text", text="Text", rotation=34., animation="rise", size=38., x=.2, y=.6)
        add("text", text="Title", rotation=-15., animation="pop", w=.34, face="chapter")
        add("image", path=path, rotation=90., w=.35, x=.3, y=.41, preserve_aspect=True)
        add("video", path=path, w=.34, h=.45, x=.65, y=.42, mirror=True, shape="circle")
        add("motion", path=path, w=.3, h=.28, x=.51, y=.23, animation="slideRight")
        add("blur", x=.54, y=.61, w=.42, h=.24, space="source")
        add("spotlight", x=.41, y=.32, w=.21, h=.19)
        add("key", activity="copy", text="Ctrl C")
        add("tilt", pitch=9., yaw=12., roll=7., perspective=.8)
        add("zoom", target="video", transition=.3, exit_transition=.25, x=.62, y=.5, scale=1.3)
        with Renderer(p) as renderer:
            for instant in (.06, .21, .72, 1.92):
                renderer.render(instant, 960, 540)
                geometry = frame_geometry(p, instant, 960, 540)
                self.assertEqual(set(geometry["overlays"]), {str(i) for i in range(9)})
                self.assertEqual(set(renderer.geometry["overlays"]), set(geometry["overlays"]))
                for key, box in geometry["overlays"].items():
                    np.testing.assert_allclose(renderer.geometry["overlays"][key], box, atol=.05)
                    self.assertGreater(min(box[2:]), 1)
                np.testing.assert_allclose(geometry["source_transform"], renderer.geometry["source_transform"])
                _, _, width, height = geometry["overlays"]["3"]
                self.assertAlmostEqual(width, 960*.35*9/16)
                self.assertAlmostEqual(height, 960*.35)
            p["effects"][3]["path"] = str(Path(self.tmp.name)/"missing.png")
            boxes = frame_geometry(p, .5, 960, 540)["overlays"]
            self.assertNotIn("3", boxes)
            self.assertIn("2", boxes)


if __name__ == "__main__":
    unittest.main()

