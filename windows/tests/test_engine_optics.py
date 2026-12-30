"""Synthetic footage for camera, lens, mask and video zoom regression tests."""
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import Renderer
from engine.cache_store import Cache, Profile
from engine.camera import State, sample
from engine.geometry import Layout
from engine.movement import eased
from engine.optics import TEXTURES, resolve
from engine.style import DEFAULT_STYLE
from test_engine_video import document
from test_engine_layers import write_image


def average_difference(a, b):
    return float(cv2.absdiff(a, b).mean())


class OpticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="dogsc-optics-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = root = Path(cls.tmp.name)
        y, x = np.mgrid[:180, :320]
        pattern = np.stack((x % 256, 20 + y, 35 + 185 * ((x // 7 + y // 6) % 2)), axis=2)
        cls.screen = write_image(root / "screen.png", pattern.astype(np.uint8))
        cls.green = write_image(root / "camera.png", np.full((180, 320, 3), [40, 245, 40], np.uint8))
        cls.blue = write_image(root / "card.png", np.full((180, 320, 3), [240, 40, 30], np.uint8))

    def setUp(self):
        self.doc = document(self.screen)
        self.doc["style"].update(background="solid", color="#FF3300", padding=13,
                                 camera_shadow=0., camera_border=0.)
        self.doc["_cache"] = {"root": str(self.root / "frames"), "enabled": True}

    def test_textures_are_seekable_and_off_the_wallpaper(self):
        doc = self.doc
        look = dict(start=.25, duration=1., focus=.8, focus_angle=-18., vignette=.7)
        with Renderer(doc) as r:
            baseline = r.render(.75, 480, 270)
            doc["screen_effects"] = [look]
            for texture in TEXTURES:
                with self.subTest(texture=texture):
                    look.update(texture=texture, texture_strength=.75)
                    first = r.render(.75, 480, 270)
                    self.assertGreater(average_difference(baseline, first), 1.)
                    np.testing.assert_array_equal(first[0, 0], baseline[0, 0])
                    np.testing.assert_array_equal(r.render(1.75, 480, 270), baseline)
                    np.testing.assert_array_equal(r.render(.75, 480, 270), first)

    def test_explicit_lens_groups_and_fades(self):
        style = DEFAULT_STYLE | dict(lens_scope="shotsOnly", focus=.45, vignette=.2)
        self.assertFalse(resolve(style.copy(), [], [], .5, 2.))
        zoom = dict(type="zoom", lens={"vignette": .6})
        expression = dict(start=.25, duration=.75, texture="film")
        partial = style.copy()
        self.assertTrue(resolve(partial, [expression], [zoom], .31, 2.))
        self.assertEqual(partial["focus"], .45)
        self.assertAlmostEqual(partial["vignette"], .6)
        self.assertEqual(partial["texture"], "film")
        self.assertTrue(0. < partial["texture_strength"] < style["texture_strength"])
        self.assertFalse(resolve(style.copy(), [], [zoom | dict(target="video")], .5, 2.))

    def test_camera_transition_keeps_source_independent(self):
        doc = self.doc
        doc["clips"][0].update(camera=self.green, speed=0.)
        shot = dict(start=.3, duration=1., transition=.2, exit_transition=.2, shape="fullscreen")
        doc["camera_motion"] = [shot]
        with Renderer(doc) as r:
            base = r.render(.15, 480, 270)
            middle = r.render(.8, 480, 270)
            np.testing.assert_array_equal(middle[1, 1], [40, 245, 40])
            np.testing.assert_array_equal(r.render(1.35, 480, 270), base)
            shot.update(exit_transition=0.)
            np.testing.assert_array_equal(r.render(1.8, 480, 270), middle)
            shot.update(hidden=True)
            np.testing.assert_array_equal(r.render(1.8, 480, 270), base)

    def test_latched_camera_handoff_and_partial_progress(self):
        base = State(.9, .2, .3, 1., .3, 0., 1.)
        first = dict(start=0., duration=.5, shape="fullscreen", transition=0.)
        second = dict(start=1., duration=.8, shape="square", transition=.5, easing="linear",
                      enter_progress=.4, exit_transition=.2, exit_progress=.25, x=.1, y=.5)
        shots = [second, first]
        self.assertEqual(sample(shots, .9, base, 1., 2.).fullscreen, 1.)
        self.assertAlmostEqual(sample(shots, 1., base, 1., 2.).fullscreen, .6)
        self.assertAlmostEqual(sample(shots, 1.6, base, 1., 2.).x, .3)
        self.assertEqual(sample(shots, 1.9, base, 1., 2.), base)

    def test_zoom_targets_topmost_overlay(self):
        doc = self.doc
        left = dict(type="video", path=self.green, id="a", layer=1, start=0., duration=2.,
                    x=.25, y=.5, w=.2, h=.2, shape="rounded")
        right = left | dict(path=self.blue, id="b", x=.75, layer=3)
        move = dict(type="zoom", target="video", scale=2., start=.5, duration=1.,
                    transition=0., x=.5, y=.5)
        doc["effects"] = [right, move, left]
        with Renderer(doc) as r:
            baseline = r.render(.15, 640, 360)
            zoomed = r.render(.75, 640, 360)
            np.testing.assert_array_equal(zoomed[:, :320], baseline[:, :320])
            self.assertGreater(average_difference(zoomed, baseline), 2.)
            np.testing.assert_array_equal(zoomed[180, 385], [240, 40, 30])
            self.assertFalse(np.array_equal(baseline[180, 385], zoomed[180, 385]))
            doc["effects"] = [move]
            no_target = r.render(.75, 640, 360)
            doc["effects"] = []
            np.testing.assert_array_equal(r.render(.75, 640, 360), no_target)

    def test_motion_insets_and_masked_camera_handoff(self):
        doc = self.doc
        doc["clips"][0].update(camera=self.green)
        slot = dict(x=.1, y=.2, width=.4, height=.5, radius=.05, aboveGraphics=True,
                    aspect=16/9, source="camera")
        motion = dict(type="motion", path=self.blue, start=.2, duration=1.5, cameraSlot=slot)
        doc["effects"] = [motion]
        with Renderer(doc) as r:
            settled = r.render(1., 640, 360)
            np.testing.assert_array_equal(settled[160, 180], [40, 245, 40])
            np.testing.assert_array_equal(settled[160, 410], [240, 40, 30])
            slot.update(aboveGraphics=False)
            behind = r.render(1., 640, 360)
            np.testing.assert_array_equal(behind[160, 180], [240, 40, 30])
            # The camera travels outside its authored aperture for a few frames.
            moving = r.render(.25, 640, 360)
            self.assertGreater(average_difference(moving, behind), .5)
            slot.update(source="mainTrack", aboveGraphics=True)
            inset = r.render(1., 640, 360)
            self.assertGreater(average_difference(inset, settled), 3.)
            self.assertGreater(inset[90:225, 90:290, 2].std(), 25.)
            np.testing.assert_array_equal(inset[160, 410], [240, 40, 30])
            doc["style"]["screen_visible"] = False
            hidden = r.render(1., 640, 360)
            np.testing.assert_array_equal(hidden[160, 180], [240, 40, 30])

    def test_motion_curves_and_held_tilt_are_continuous(self):
        curve = dict(x1=.25, y1=.75, x2=.75, y2=1.)
        self.assertAlmostEqual(eased(.5, "custom", curve), .78125)
        self.assertEqual(eased(1., "spring"), 1.)
        self.assertGreater(eased(.5, "spring", style={"screen_spring_stiffness": 320}),
                           eased(.5, "spring", style={"screen_spring_stiffness": 165}))
        style = DEFAULT_STYLE | dict(padding=10., border=0.)
        layout = Layout.create(640, 360, self.doc["clips"][0], style, 640, 360)
        first = dict(type="tilt", start=.1, duration=.45, transition=.25, exit_transition=0.,
                     x=.18, y=.3, yaw=26, pitch=18, scale=1.4)
        second = dict(type="tilt", start=.9, duration=.75, transition=.4, exit_transition=.2,
                      x=.65, y=.74, yaw=-30, pitch=8, scale=1.7)
        effects = [first, second]
        held = layout.pose(effects, style, .45)
        self.assertEqual(held.rect, layout.pose(effects, style, .83).rect)
        self.assertEqual(held.projection, layout.pose(effects, style, .9).projection)
        pivot = held.project(.18, .3)
        self.assertAlmostEqual(pivot.x(), held.rect.x() + held.rect.width() * .18)
        self.assertAlmostEqual(pivot.y(), held.rect.y() + held.rect.height() * .3)
        self.assertTrue(layout.pose(effects, style, 1.7).projection.isIdentity())
        self.doc["effects"] = [first]
        profile = Profile("preview", 320, 180, Fraction(24), "h264", "medium", False, 0., 2.)
        cache = Cache(self.doc)
        tail = list(profile.blocks())[-1]
        key = cache.path(self.doc, profile, tail)
        first["pitch"] = 24
        self.assertNotEqual(key, cache.path(self.doc, profile, tail))

    def test_spotlight_once_across_wallpaper_and_lens(self):
        doc = self.doc
        doc["style"].update(texture="film")
        doc["effects"] = [dict(type="spotlight", start=0., duration=2., space="source",
                               x=.5, y=.5, w=.3, h=.2, opacity=.5)]
        with Renderer(doc) as r:
            dark = r.render(.75, 640, 360)
            doc["effects"][0]["space"] = "canvas"
            legacy = r.render(.75, 640, 360)
            doc["effects"] = []
            light = r.render(.75, 640, 360)
            # SharedFrameRenderer composites black over the whole canvas in
            # linear light. Old canvas-space edits used display RGB directly.
            rgb = light[0, 0].astype(np.float64) / 255
            half = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4) * .5
            encoded = np.where(half <= .0031308, 12.92 * half, 1.055 * half ** (1 / 2.4) - .055)
            np.testing.assert_allclose(dark[0, 0], encoded * 255, atol=1)
            np.testing.assert_allclose(legacy[0, 0], light[0, 0] / 2, atol=1)
            np.testing.assert_allclose(dark[180, 320], light[180, 320], atol=1)
            np.testing.assert_allclose(legacy[180, 320], light[180, 320], atol=1)

    def test_cache_keys_for_source_time_camera_latch_and_look_extent(self):
        doc = self.doc
        doc["clips"][0].update(camera=self.green)
        profile = Profile("preview", 320, 180, Fraction(24), "h264", "medium", False, 0., 2.)
        cache = Cache(doc)

        def keys():
            return [cache.path(doc, profile, part) for part in profile.blocks()]

        baseline = keys()
        doc["screen_effects"] = [dict(start=.5, duration=.5, texture="film")]
        changed = keys()
        self.assertEqual([0, 2, 3], [i for i in range(4) if changed[i] == baseline[i]])
        shot = dict(start=.5, duration=.5, shape="circle", exit_transition=0.)
        doc["camera_motion"] = [shot]
        held = keys()
        self.assertEqual([0], [i for i in range(4) if changed[i] == held[i]])
        shot.update(exit_transition=.1)
        self.assertEqual(keys()[2:], changed[2:])
        doc["camera_motion"].clear()
        doc["clips"][0].update(sync={"microphone": {"sourceTimeScale": .98}})
        self.assertEqual(keys(), changed)
        doc["clips"][0]["sync"].update(camera={"sourceTimeScale": .98})
        self.assertTrue(all(a != b for a, b in zip(keys(), changed)))


if __name__ == "__main__":
    unittest.main()
