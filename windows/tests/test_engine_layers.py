"""Compositor parity, alpha, pointer reconstruction and high-DPI tests."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import DEFAULT_STYLE, Renderer
from engine.geometry import Layout, screen_projection
from engine.pointer import PointerTrack
from test_engine_video import document, make_video


def write_image(path, pixels):
    path.write_bytes(cv2.imencode(".png", pixels)[1].tobytes())
    return str(path)


def pointer_file(path):
    events = []
    for i in range(121):
        events.append({"time": i / 60, "location": {"x": .23 + i * .004, "y": .45},
                       "kind": "leftClick" if i == 50 else "move",
                       "cursorAssetID": "system.arrow" if i < 60 else "system.pointing-hand"})
    path.write_text("\n".join(json.dumps(e) for e in reversed(events)), encoding="utf8")
    return str(path)


def checkerboard():
    yy, xx = np.indices((360, 640))
    return np.repeat((((yy // 12 + xx // 12) % 2) * 230 + 16).astype(np.uint8)[..., None], 3, axis=-1)


class LayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if not QFontDatabase.families():
            for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf"):
                QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + name)
        cls.tmp = tempfile.TemporaryDirectory(prefix="dogsc-layers-")
        cls.addClassCleanup(cls.tmp.cleanup)
        folder = Path(cls.tmp.name)
        cls.video = make_video(folder / "synth.mp4")
        cls.pointer = pointer_file(folder / "events.jsonl")
        cls.static = write_image(folder / "网格.png", checkerboard())
        cls.uniform = write_image(folder / "plate.png", np.full((360, 640, 3), 210, np.uint8))
        image = np.full((60, 60, 4), (255, 0, 0, 0), np.uint8)
        cv2.circle(image, (30, 30), 20, (0, 0, 255, 128), -1)
        cls.sticker = write_image(folder / "alpha.png", image)

    def test_mask_transitions_and_old_fade(self):
        doc = document(self.uniform)
        fx = dict(id="m", type="spotlight", start=0, duration=2,
                  opacity=.6, fade_in=1., fade_out=.5, x=.5, y=.5, w=.4, h=.6)
        doc["effects"].append(fx)
        with Renderer(doc) as renderer:
            for name, level in [(None, .15625), ("smooth", .103515625), ("linear", .25), ("none", 1.)]:
                if name:
                    fx["transition_style"] = name
                for t in (.25, 1.875):
                    frame = renderer.render(t, 640, 360)
                    self.assertAlmostEqual(frame[24, 24, 0], 210 * (1 - .6 * level), delta=1.5)
                    self.assertEqual(frame[180, 320, 0], 210)
        doc["clips"][0]["path"] = self.static
        fx.update(type="blur", opacity=1., radius=40.)
        values = []
        with Renderer(doc) as renderer:
            for name in ("smooth", "linear", "none"):
                fx["transition_style"] = name
                frame = renderer.render(.25, 640, 360)
                values.append(frame[108:252, 228:412, 0].std())
        self.assertGreater(values[0], values[1])
        self.assertGreater(values[1], values[2])

    def test_cursor_and_click(self):
        track = PointerTrack(self.pointer)
        tip = track.position(50 / 60, .7)
        self.assertAlmostEqual(tip[0], .43, places=7)
        self.assertAlmostEqual(tip[1], .45, places=7)
        p = document(self.uniform)
        p["clips"][0]["pointer"] = self.pointer
        with Renderer(p) as renderer:
            for i, effect in enumerate(("ring", "glow", "pulse", "burst", "none")):
                p["style"]["click"] = effect
                p["style"]["cursor"] = ("system", "arrow", "dot", "cross", "system")[i]
                frame = renderer.render(.88, 640, 360)
                self.assertGreater(np.std(frame[135:205, 240:320]), 3.)
            p["style"]["cursor"] = "none"
            clean = renderer.render(.88, 640, 360)
            self.assertEqual(np.std(clean), 0)
            p["style"]["cursor"] = "system"
            other = renderer.render(1.3, 640, 360)
            self.assertGreater(np.std(other), 0)

    def test_animated_layer_and_coverage(self):
        p = document(self.static)
        p["effects"] = [{"type": "blur", "start": 0, "duration": 1, "radius": 30, "w": .4, "h": .4},
                        {"type": "spotlight", "start": 1, "duration": 1, "opacity": .7, "w": .4, "h": .4}]
        with Renderer(p) as renderer:
            a = renderer.render(.5, 640, 360)
            self.assertLess(a[150:200, 280:360].std(), 20)
            self.assertGreater(a[5:80, 5:80].std(), 60)
            b = renderer.render(1.1, 640, 360)
            self.assertGreater(b[150:200, 280:360].mean(), b[:60, :60].mean() * 2.5)

    def test_text_and_alpha(self):
        p = document(self.uniform)
        p["effects"] = [{"type": "image", "path": self.sticker, "start": 0,
                         "duration": 2, "w": .3, "h": .4, "x": .3, "y": .2},
                        {"type": "subtitle", "text": "双语标题", "second": "Two languages",
                         "start": 0, "duration": 2, "size": 56, "font": "Segoe UI",
                         "box": .6, "outline": 2., "y": .8}]
        with Renderer(p) as renderer:
            original = renderer.render(.8, 640, 360)
            self.assertLess(abs(int(original[72, 192, 2]) - 233), 3)
            self.assertLess(abs(int(original[72, 192, 1]) - 105), 3)
            self.assertEqual(int(original[13, 142, 0]), 210)
            self.assertGreater(original[235:340, 240:380].std(), 12)
            p["effects"][1]["second_visible"] = False
            mono = renderer.render(.8, 640, 360)
            self.assertGreater(np.sum(np.abs(mono.astype(float) - original)), 40_000)
            for key in ("fade", "pop", "rise", "typewriter"):
                p["effects"][1]["animation"] = key
                self.assertGreater(np.std(renderer.render(.145, 640, 360)), 0.)

    def test_camera_and_video_overlay(self):
        p = document(self.uniform)
        p["clips"][0]["camera"] = self.video
        p["style"].update(camera_x=.5, camera_y=.5, camera_mirror=False, camera_shape="circle",
                          camera_w=.5, camera_h=.5, camera_beauty=.4)
        p["effects"] = [dict(type="video", path=self.video, x=.1, y=.1, w=.2, h=.15,
                             start=0, duration=2, rotation=12, animation="pop")]
        with Renderer(p) as renderer:
            frame = renderer.render(.9, 640, 360)
            self.assertGreater(np.std(frame[140:220, 260:360]), 30)
            self.assertGreater(np.std(frame[:60, :100]), 30)
            self.assertGreater(frame[18, 615].mean(), 200)

    def test_shapes_and_backgrounds(self):
        p = document(self.video)
        p["style"] = dict(padding=13, shadow=.30, border=3, frame_title="标题", frame_address="DogSC")
        with Renderer(p) as r:
            for name in ("mac", "browser", "macDark", "browserDark", "phone", "tablet"):
                p["style"]["frame"] = name
                self.assertGreater(r.render(.4, 640, 360).std(), 40)
            for field in ("obsidianGrid", "engineeringWhiteGrid", "midnightDots",
                          "architecturalDots", "isometricMesh", "cyberDriftGrid",
                          "starfieldDots", "auroraFluid"):
                p["style"].update(pattern=field)
                frame = r.render(.4, 640, 360)
                self.assertGreater(frame[:38].std(), .5)
            for kind in ("solid", "image", "video", "gradient", "blur"):
                p["style"].update(background=kind, image=self.static if kind == "image" else self.video)
                self.assertGreater(r.render(.4, 640, 360).std(), 10)

    def test_zoom_adjacent_and_tilt(self):
        p = document(self.video)
        fx = [{"type": "zoom", "start": 0, "duration": 1, "x": .05, "y": .4,
               "scale": 2, "transition": .2, "exit_transition": 0},
              {"type": "zoom", "start": 1, "duration": 1, "x": .9, "y": .5,
               "scale": 2.5, "transition": .3}]
        layout = Layout.create(320, 180, p["clips"][0], DEFAULT_STYLE | p["style"], 640, 360)
        np.testing.assert_allclose(layout.zoom(fx, .99999), layout.zoom(fx, 1.0), rtol=1e-9)
        self.assertAlmostEqual(layout.zoom(fx, 1.5)[0], 2.5)
        self.assertAlmostEqual(layout.zoom(fx, 1.99999)[0], 1, places=6)
        p["effects"] = fx
        # Freeze the underlying image so the measurement isolates the camera.
        p["clips"][0]["speed"] = 0
        with Renderer(p) as r:
            a, b = r.render(.99, 640, 360), r.render(1., 640, 360)
            self.assertLess(np.mean(np.abs(a.astype(float) - b)), 1)
            p["effects"] = [{"type": "tilt", "start": 0, "duration": 2, "pitch": 15,
                             "yaw": 16, "roll": -8, "transition": 1}]
            p["style"].update(padding=8, motion_blur=.7, vignette=.4)
            one = r.render(.6, 640, 360)
            r.render(1.3, 320, 180)
            two = r.render(.6, 640, 360)
            np.testing.assert_array_equal(one, two)
            self.assertGreater(one.std(), 30.)
        rect = QRectF(100, 150, 1100, 540)
        projection = screen_projection(rect, 30, 40, 15, 1)
        self.assertLess((projection.map(rect.center()) - rect.center()).manhattanLength(), 1e-5)

    def test_openings(self):
        p = document(self.video)
        p["style"].update(opening_headline="Windows 录制", padding=11)
        with Renderer(p) as r:
            for preset in ("spotlight", "triptych", "headline", "focusIn", "converge",
                           "rise3D", "orbit3D", "sideSlide", "light3D"):
                p["style"]["opening"] = preset
                a, b = r.render(.2, 640, 360), r.render(1.6, 640, 360)
                self.assertGreater(np.mean(np.abs(a.astype(float) - b)), 3.)


if __name__ == "__main__":
    unittest.main()

