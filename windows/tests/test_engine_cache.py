"""Exercise packet reuse, corrupt inputs, scoped eviction and cancellation."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import (Renderer, export_video, prepare_preview, preview_ranges, preview_spec,
                    clear_cache, cache_usage, EngineError, ExportCancelled)
from test_engine_audio import tone
from test_engine_video import make_video, document


def read_frames(path):
    with av.open(str(path)) as movie:
        tracks = len(movie.streams.audio)
        frames = [(frame.time, frame.to_ndarray(format="bgr24")) for frame in movie.decode(video=0)]
        return frames, tracks


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dogsc-cache-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        video = make_video(self.root / "v.mp4", count=105)
        sound = tone(self.root / "a.wav", seconds=5)
        self.project = document(video, sound)
        self.project["duration"] = self.project["clips"][0]["duration"] = 4.125
        self.project["_cache"] = {"root": str(self.root / "frames"), "limit_gb": .01,
                                  "project_id": "current", "enabled": True}
        self.params = dict(width=320, height=180, fps=24)
        self.opts = self.params | dict(codec="h264", quality="high")

    def test_preview_scoped(self):
        project = self.project
        self.assertEqual(preview_spec(project), (960, 540, 24))
        self.assertEqual(preview_spec(dict(width=1080, height=1920, fps=60)), (540, 960, 30))
        self.assertEqual(preview_ranges(project), [])
        ranges = prepare_preview(project, [(0, .35), (1, 2)], **self.params)
        self.assertEqual(ranges, [(0., .5), (1., 2.)])
        self.assertEqual(preview_ranges(project), [])
        with Renderer(project) as r:
            a, b = r.preview(.1, 320, 180), r.render(2/24, 320, 180)
            self.assertIsNotNone(r._playback.reader)
            self.assertLess(np.abs(a.astype(float) - b).mean(), 6.)
            project["clips"][0]["volume"] = .2
            project["effects"].append(dict(type="audio", start=1, duration=.5, volume=.1))
            self.assertEqual(preview_ranges(project, **self.params), ranges)
            project["effects"].append(dict(type="text", text="New", start=1.1, duration=.22))
            self.assertEqual(preview_ranges(project, **self.params), [(0., .5), (1.5, 2.)])
            p = r.preview(.75, 320, 180)
            np.testing.assert_array_equal(p, r.render(.75, 320, 180))
            self.assertGreater(clear_cache(project, "preview", ranges=[(.1, .2)]), 0)
            self.assertEqual(preview_ranges(project, **self.params), [(1.5, 2.)])
            project["style"]["padding"] = 12
            self.assertEqual(preview_ranges(project, **self.params), [])

    def test_scoped_clear_other_projects(self):
        project = self.project
        prepare_preview(project, [(0, .5)], **self.params)
        root = Path(project["_cache"]["root"])
        user_path = root / "important.mp4"
        user_path.write_bytes(b"user file")
        project["_cache"]["project_id"] = "other"
        prepare_preview(project, [(1, 1.5)], **self.params)
        usage = cache_usage(project)
        self.assertGreater(usage["others"], 0)
        self.assertEqual(usage["total"], usage["others"] + usage["preview"])
        self.assertEqual(clear_cache(project, "others"), usage["others"])
        self.assertEqual(preview_ranges(project, **self.params), [(1., 1.5)])
        clear_cache(project, "all")
        self.assertEqual(cache_usage(project)["total"], 0)
        self.assertEqual(user_path.read_bytes(), b"user file")

    def test_cancelled_preview_retains_decodable_blocks(self):
        progress = []
        with self.assertRaises(ExportCancelled):
            prepare_preview(self.project, None, **self.params, progress=progress.append,
                            cancel=lambda: bool(progress) and progress[-1] > .18)
        self.assertEqual(preview_ranges(self.project, **self.params), [(0., .5)])
        self.assertFalse(list(self.root.rglob("*.part.mp4")))

    def test_reuse_export_and_audio(self):
        for codec in ("h264", "hevc", "av1"):
            with self.subTest(codec=codec):
                self.project["clips"][0]["muted"] = False
                hits = []
                opts = self.opts | dict(codec=codec, cache_progress=hits.append)
                a, b = self.root / f"a-{codec}.mp4", self.root / f"b-{codec}.mp4"
                export_video(self.project, a, **opts)
                self.assertEqual(hits[-1], 0)
                first, tracks = read_frames(a)
                self.assertEqual(tracks, 1)
                self.assertEqual(len(first), 99)
                self.assertLess(max(abs(stamp - i/24) for i, (stamp, _) in enumerate(first)), 1e-5)
                self.project["clips"][0]["muted"] = True
                export_video(self.project, b, **opts)
                self.assertEqual(hits[-1], 1.)
                if codec in ("h264", "hevc"):
                    for path in (a, b):
                        with av.open(str(path)) as movie:
                            self.assertEqual(movie.streams.video[0].codec_context.profile,
                                             "High" if codec == "h264" else "Main")
                second, tracks = read_frames(b)
                self.assertEqual(tracks, 0)
                self.assertEqual(len(first), len(second))
                for i in (0, 1, 47, 48, 49, 95, 96, 98):
                    np.testing.assert_array_equal(first[i][1], second[i][1])

    def test_changed_blocks_and_corruption(self):
        a = self.root / "first.mp4"
        export_video(self.project, a, **self.opts)
        self.project["effects"].append(dict(type="blur", x=.4, y=.4, start=2., duration=1.))
        hits = []
        export_video(self.project, self.root / "second.mp4", **self.opts, cache_progress=hits.append)
        self.assertAlmostEqual(hits[-1], 51 / 99)
        first_part = next((self.root / "frames").rglob("0-2000000-*.mp4"))
        first_part.write_bytes(b"interrupted")
        export_video(self.project, self.root / "third.mp4", **self.opts, cache_progress=hits.append)
        self.assertAlmostEqual(hits[-1], 51 / 99)
        self.assertGreater(first_part.stat().st_size, 256)
        export_video(self.project, self.root / "fourth.mp4", **self.opts, cache_progress=hits.append)
        self.assertEqual(hits[-1], 1)

    def test_cancelled_export(self):
        progress, hits = [], []
        dest = self.root / "cancelled.mp4"
        with self.assertRaises(ExportCancelled):
            export_video(self.project, dest, **self.opts, progress=progress.append,
                         cancel=lambda: bool(progress) and progress[-1] > .56)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.rglob("*.part.mp4")))
        self.assertGreater(cache_usage(self.project)["export"], 0)
        export_video(self.project, dest, **self.opts, cache_progress=hits.append)
        self.assertAlmostEqual(hits[-1], 48 / 99)

    def test_signature_detects_replaced_source(self):
        project = self.project
        img = self.root / "test.bmp"
        img.write_bytes(cv2.imencode(".bmp", np.full((32, 32, 3), 60, np.uint8))[1].tobytes())
        project["clips"][0]["path"] = str(img)
        prepare_preview(project, [(0., .5)], **self.params)
        old = img.stat()
        img.write_bytes(cv2.imencode(".bmp", np.full((32, 32, 3), 240, np.uint8))[1].tobytes())
        os.utime(img, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(old.st_size, img.stat().st_size)
        self.assertFalse(preview_ranges(project, **self.params))


if __name__ == "__main__":
    unittest.main()

