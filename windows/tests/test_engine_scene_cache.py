"""Exercise the same Swift projection as preview, hit testing and export."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import gc
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import weakref

import av
import numpy as np

from test_engine_video import document, make_video
from engine import native_scene as scene, Renderer, export_video


class SceneCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="dogsc-scene-")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.video = make_video(cls.root / "screen.mp4")

    def setUp(self):
        scene._cached.cache_clear()
        self.addCleanup(scene._cached.cache_clear)
        self.doc = document(self.video)
        self.doc.update(id="project-A", hardware_encoding=False)
        self.doc["style"].update(padding=10, radius=8, shadow=.3)
        self.tilt = dict(id="pose", type="tilt", start=.1, duration=1.6,
                         x=.42, y=.46, scale=1.25, pitch=22, yaw=-28, roll=6, perspective=.62)
        self.zoom = dict(id="zoom", type="zoom", start=.12, duration=1.2, x=.43, y=.5,
                         scale=1.1, follow=True, exit_transition=.3)
        self.doc["effects"] = [self.tilt, self.zoom]

    def packet(self, project):
        raw = json.loads(scene._key(project)[0])
        actual = scene._payload(raw, reuse=True)
        self.assertEqual(actual, scene._payload(raw))
        return actual[0]

    def test_track_edits_reuse_only_static_data(self):
        initial = self.packet(self.doc)
        initial["project"]["timeline"]["sourceSequence"]["segments"].clear()
        self.tilt.update(yaw=11, pitch=50, x=.88, dynamic_tilt=True)
        self.zoom.update(scale=2., preferred_enter=.5, pace="push")
        self.packet(self.doc)
        self.zoom["hidden"] = True
        self.tilt["enabled"] = False
        self.packet(self.doc)
        self.doc["effects"] = [self.tilt]
        self.tilt["enabled"] = True
        self.packet(self.doc)
        stats = scene._motion_base.cache_info()
        self.assertEqual((stats.hits, stats.misses), (3, 1))

    def test_project_crop_style_and_timing_are_scoped(self):
        self.packet(self.doc)
        for obj, key, value in ((self.doc, "id", "project-B"),
                                (self.doc["style"], "padding", 18),
                                (self.doc["clips"][0], "crop", [.2, .1, .7, .8]),
                                (self.doc["clips"][0], "duration", 1.5),
                                (self.doc, "fps", 60)):
            previous = scene._key(self.doc)
            obj[key] = value
            self.assertNotEqual(previous, scene._key(self.doc))
            self.packet(self.doc)
        stats = scene._motion_base.cache_info()
        self.assertEqual((stats.hits, stats.misses, stats.currsize), (0, 6, 2))

    def test_media_metadata_and_pointer_identity_are_live(self):
        pointer = self.root / "pointer.jsonl"
        pointer.write_text("", encoding="utf8")
        clip = self.doc["clips"][0]
        clip.update(pointer=str(pointer), source_width=320, source_height=180, camera=self.video)
        first = self.packet(self.doc)
        key = scene._key(self.doc)
        pointer.write_text('{"time":0,"location":{"x":0.1,"y":0.1},"kind":"move"}\n', encoding="utf8")
        self.assertNotEqual(key, scene._key(self.doc))
        clip.update(source_width=180, source_height=320, camera_duration=2.8)
        second = self.packet(self.doc)
        self.assertNotEqual(first["sources"], second["sources"])
        self.assertAlmostEqual(second["sources"][0]["aspect"], 180/320)
        self.assertAlmostEqual(second["sources"][0]["cameraDuration"], 2.8)

    def test_exclusions_keep_full_project_writer(self):
        def many(doc):
            doc["clips"] = [dict(doc["clips"][0], id=str(n), start=.1*n, duration=.1)
                            for n in range(129)]
        for name, change in (
            ("no identity", lambda d: d.pop("id")),
            ("no pose", lambda d: d["effects"].pop(0)),
            ("oversize", lambda d: d["style"].update(unused="X" * (256 * 1024))),
            ("many", many),
            ("video", lambda d: d["effects"].append(dict(type="video", id="overlay", path=self.video,
                                                         start=.1, duration=.3))),
            ("freeze", lambda d: d["clips"][0].update(speed=0)),
            ("legacy rate", lambda d: d["clips"][0].update(speed="1")),
            ("insert", lambda d: d["clips"][0].update(inserted_id="local")),
            ("black", lambda d: d["clips"][0].update(path=""))):
            with self.subTest(case=name):
                project = deepcopy(self.doc)
                change(project)
                self.packet(project)
                self.assertEqual(scene._motion_base.cache_info().misses, 0)

    def test_simultaneous_requests_build_once_and_share_read_only_snapshot(self):
        key = scene._key(self.doc)
        make = scene.snapshot
        barrier = threading.Barrier(6)
        def slow(*a, **kw):
            time.sleep(.03)  # Release the GIL while each other caller reaches this revision.
            return make(*a, **kw)
        def sample(i):
            barrier.wait(timeout=5)
            snapshot = scene._cached(key, None)
            return snapshot, snapshot.frame(.3 + .1*i, 320, 180, 16/9)
        with patch.object(scene, "snapshot", side_effect=slow) as create:
            with ThreadPoolExecutor(max_workers=6) as workers:
                results = list(workers.map(sample, range(6)))
        self.assertEqual(create.call_count, 1)
        reference = make(self.doc)
        for i, (obj, frame) in enumerate(results):
            self.assertIs(obj, results[0][0])
            self.assertEqual(frame, reference.frame(.3 + .1*i, 320, 180, 16/9))

    def test_error_is_not_cached_and_old_graphs_are_released(self):
        key = scene._key(self.doc)
        with patch.object(scene, "snapshot", side_effect=RuntimeError("fixture")):
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                scene._cached(key, None)
        first = weakref.ref(scene._cached(key, None))
        self.assertIsNotNone(first())
        for i in range(15):
            self.tilt["roll"] = i + 30
            scene._cached(scene._key(self.doc), None)
        gc.collect()
        self.assertIsNone(first())
        self.assertEqual(scene._cached.cache_info().currsize, 10)
        scene._cached.cache_clear()
        self.assertEqual(scene._cached.cache_info().currsize, 0)
        self.assertEqual(scene._motion_base.cache_info().currsize, 0)

    def test_preview_and_export_match_direct_graph(self):
        from formats.project import build_mac
        def collect(label):
            scene._cached.cache_clear()
            with Renderer(self.doc) as r:
                preview = [r.render(t, 320, 180) for t in (.7, .3, 1.55)]
            out = self.root / (label + ".mp4")
            export_video(self.doc, out, width=320, height=180, fps=24, codec="h264",
                         quality="high", start=.25, end=.5)
            with av.open(str(out), "r") as movie:
                frames = [frame.to_ndarray(format="bgr24") for frame in movie.decode(video=0)]
            self.assertEqual(len(frames), 6)
            return preview + frames
        with patch.object(scene, "_motion_graph", side_effect=lambda d, _: build_mac(d)):
            direct = collect("direct")
        optimized = collect("reuse")
        self.assertGreater(scene._motion_base.cache_info().misses, 0)
        for a, b in zip(direct, optimized, strict=True):
            np.testing.assert_array_equal(a, b)


if __name__ == "__main__":
    unittest.main()

