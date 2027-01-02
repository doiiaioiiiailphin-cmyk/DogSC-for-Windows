"""Compare the title movie transport to Chromium's original PNG readback."""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")
RENDER = "--render" in sys.argv or os.getenv("DOGSC_TEST_MOTION") == "1"
if "--render" in sys.argv:
    sys.argv.remove("--render")


@unittest.skipUnless(RENDER, "pass --render for Chromium")
class TitleCanvas(unittest.TestCase):
    def test_all_frame_bytes_match_png(self):
        import av
        import numpy as np
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication
        from motion.render import preview_motion, render_motion
        from studio import title_design as art, title_scenes as scenes

        app = QApplication.instance() or QApplication([])
        resources = ROOT.parent / "dogsc" / "Resources"
        for name, width, height in (("opening", 320, 180), ("bars", 180, 320)):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                draft = art.template(name)
                source, values, seconds = scenes._source(resources, draft, draft["motions"][0])
                project = dict(width=width, height=height, fps=5)
                times = [i / project["fps"] for i in range(math.ceil(seconds * project["fps"]))]
                args = project, resources, Path(directory), source
                options = dict(values=values, duration=seconds, title_canvas=True)
                reference = preview_motion(*args, times, max_side=0, **options)
                movie = render_motion(*args, **options)
                with av.open(movie["path"]) as video:
                    self.assertEqual(video.streams.video[0].frames, len(times))
                    for frame, png, seconds in zip(video.decode(video=0), reference, times, strict=True):
                        self.assertAlmostEqual(frame.time, seconds)
                        image = QImage.fromData(png, "PNG").convertToFormat(QImage.Format.Format_RGBA8888)
                        expected = np.frombuffer(image.constBits(), np.uint8).reshape(height, width, 4)
                        self.assertTrue(np.array_equal(frame.to_ndarray(format="rgba"), expected), seconds)


if __name__ == "__main__":
    unittest.main()
