"""End-to-end synthetic rendering, native encoders and audio mux checks."""
import gc
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import (Renderer, EngineError, ExportCancelled, export_video,
                    video_bitrate)
from engine.media import VideoReader
from test_engine_audio import tone, pitch


def make_video(path, *, w=320, h=180, fps=24, count=48, timestamps=None, linear=True):
    with av.open(str(path), mode="w") as out:
        stream = out.add_stream("libx264", rate=fps)
        stream.width, stream.height = w, h
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, fps)
        stream.options = {"crf": "12", "preset": "veryfast", "threads": "2"}
        for i in range(count):
            pixels = np.full((h, w, 3), 0, np.uint8)
            if linear:
                pixels[:] = (50 + (i % 64) * 3, 50, 225 - (i % 64) * 3)
                pixels[:, w // 2:] = (220, 205, 30)
                pixels[h // 2:, :w // 2] = (40, 215, 80)
            else:
                pixels.fill(16 + (i % 59) * 4)
            frame = av.VideoFrame.from_ndarray(pixels, format="bgr24")
            frame.pts = i if timestamps is None else timestamps[i]
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return str(path)


def document(video, sound=""):
    return {"duration": 2, "width": 320, "height": 180, "fps": 24,
            "clips": [{"id": "c1", "path": video, "start": 0, "duration": 2,
                       "system_audio": sound, "in": 0}],
            "effects": [], "style": {"padding": 0, "radius": 0, "shadow": 0}}


class VideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="dogsc-video-")
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.root = Path(cls.scratch.name)
        cls.video = make_video(cls.root / "主画面.mp4")
        cls.sound = tone(cls.root / "声音.wav", frequency=880, rate=44100)

    def setUp(self):
        self.project = document(self.video, self.sound)
        self.opts = {"width": 320, "height": 180, "fps": 30, "codec": "h264",
                     "quality": "high", "start": .25, "end": .75}

    def test_policy(self):
        self.assertEqual(video_bitrate(1920, 1080, 30), 8_000_000)
        self.assertEqual(video_bitrate(2160, 3840, 60, "hevc", "max"), 61_875_000)

    def test_reader(self):
        with Renderer(self.project) as r:
            for i in (0, 7, 27, 41, 0, 18, 3, 11, 47, 23, 21, 0):
                frame = r.render(i / 24, 320, 180)
                self.assertEqual(frame.shape, (180, 320, 3))
                self.assertLess(abs(int(frame[40, 80, 0]) - (50 + i * 3)), 6)
            retained = r.render(.2, 320, 180)
            retained[:] = 0
            gc.collect()
            self.assertGreater(r.render(.2, 320, 180).mean(), 80)
            self.assertEqual(r.render(2, 160, 90).shape, (90, 160, 3))

    def test_scrub_cache_is_exact_bounded_and_released(self):
        from unittest.mock import patch
        with Renderer(self.project) as live, Renderer(self.project) as reference:
            live.media.set_scrubbing(True)
            cache = live.media.scrub_cache
            cache.budget = 2 << 20
            live.render(0, 320, 180)
            live.render(17/24, 320, 180)
            reader = next(iter(live.media._readers.values()))
            with patch.object(reader, "_seek", wraps=reader._seek) as seek:
                for i in range(16, 8, -1):
                    np.testing.assert_array_equal(live.render(i/24, 320, 180),
                                                  reference.render(i/24, 320, 180))
                seek.assert_not_called()
            self.assertGreater(cache.used, 0)
            self.assertLessEqual(cache.used, cache.budget)
            live.media.set_scrubbing(False)
            self.assertIsNone(reader.scrub_cache)
            self.assertIsNone(live.media.scrub_cache)
            np.testing.assert_array_equal(live.render(5/24, 320, 180),
                                          reference.render(5/24, 320, 180))

    def test_vfr(self):
        path = make_video(self.root / "variable.mp4", fps=30, count=5,
                          timestamps=[0, 2, 4, 11, 18], linear=False)
        with Renderer(document(path)) as r:
            for tick, idx in ((0, 0), (1, 0), (3, 1), (10, 2), (11, 3),
                              (15, 3), (18, 4), (0, 0), (10, 2)):
                frame = r.render(tick / 30, 320, 180)
                self.assertLess(abs(float(np.mean(frame)) - (16 + idx * 4)), 4)

    def test_clip_and_style(self):
        clip = self.project["clips"][0]
        clip.update({"crop": [0., 0., .5, .5], "speed": 0, "in": .4})
        with Renderer(self.project) as r:
            a, b = r.render(.1, 192, 108), r.render(1.9, 192, 108)
            self.assertLess(float(a[:, :, 1].mean()), 60)
            np.testing.assert_array_equal(a, b)
            clip["style"] = {"padding": 10, "radius": 38, "shadow": .5,
                             "background": "solid", "color": "#2266FF"}
            c = r.render(.1, 192, 108)
            self.assertLess(np.max(np.abs(c[0, 0].astype(int) - (255, 102, 34))), 3)
            self.assertGreater(float(c[50, 100, 2]), 160)
            clip["crop"] = [0., 0., 1, 1]
            clip["style"] = {"mirror": True}
            d = r.render(.1, 192, 108)
            self.assertGreater(int(d[15, 40, 0]), 200)
            clip["style"] = {"rotation": 180}
            e = r.render(.1, 192, 108)
            self.assertGreater(int(e[15, 140, 1]), 200)
            clip["style"] = {"screen_visible": False, "background": "solid", "color": "#456789"}
            f = r.render(.1, 192, 108)
            self.assertEqual(tuple(f[15, 140]), (137, 103, 69))

    def test_aac(self):
        output = self.root / "selection.m4a"
        export_video(self.project, output, **(self.opts | {"codec": "aac"}))
        with av.open(str(output)) as container:
            self.assertFalse(container.streams.video)
            self.assertEqual(len(container.streams.audio), 1)
            self.assertAlmostEqual(container.duration / 1e6, .5, delta=.025)
            samples = np.concatenate([f.to_ndarray() for f in container.decode(audio=0)], axis=1)
            self.assertLess(abs(pitch(samples.T) - 880), 5)

    def test_h264_hevc_av1(self):
        samples = {}
        for codec in ("h264", "hevc", "av1"):
            with self.subTest(codec=codec):
                dest = self.root / (codec + ".mp4")
                changes = []
                export_video(self.project, dest, **(self.opts | {"codec": codec}), progress=changes.append)
                self.assertEqual(changes, sorted(changes))
                self.assertEqual((changes[0], changes[-1]), (0., 1.))
                with av.open(str(dest)) as container:
                    self.assertEqual(len(container.streams.audio), 1)
                    video = container.streams.video[0]
                    self.assertTrue(video.codec_context.name in (codec, "libdav1d"))
                    if codec in ("h264", "hevc"):
                        self.assertEqual(video.codec_context.profile, "High" if codec == "h264" else "Main")
                    frames = [f.to_ndarray(format="bgr24") for f in container.decode(video)]
                    self.assertEqual(len(frames), 15)
                    self.assertEqual(frames[0].shape, (180, 320, 3))
                    samples[codec] = tuple(frames[0][45, 80])
                    with Renderer(self.project) as r:
                        expected = r.render(.25, 320, 180)
                    delta = np.abs(expected.astype(float) - frames[0])
                    self.assertLess(np.mean(delta), 6)
                    self.assertAlmostEqual(container.duration / 1e6, .5, delta=.025)

    def test_cpu_only_no_sound(self):
        project = document(self.video)
        project["hardware_encoding"] = False
        dest = self.root / "cpu.mp4"
        export_video(project, dest, **self.opts)
        with av.open(str(dest)) as container:
            self.assertFalse(container.streams.audio)
            self.assertEqual(container.streams.video[0].frames, 15)
            self.assertEqual(container.streams.video[0].codec_context.profile, "High")
        with self.assertRaises(EngineError):
            export_video(project, dest, **self.opts)

    def test_cancel_and_missing(self):
        dest = self.root / "absent.mp4"
        state = []
        with self.assertRaises(ExportCancelled):
            export_video(self.project, dest, **self.opts, progress=state.append,
                         cancel=lambda: len(state) > 3)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".dogsc-*")))
        with self.assertRaises(EngineError):
            export_video(document(str(self.root / "missing.mp4")), dest, **self.opts)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".dogsc-*")))


if __name__ == "__main__":
    unittest.main()

