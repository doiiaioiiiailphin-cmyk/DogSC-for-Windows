"""Local-only checks. Pass --render for real sandboxed Qt WebEngine rendering.

Run from windows/ with python tests/test_motion.py --render.
No desktop, camera, microphone, network or user project is used.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import av
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from motion import MotionDocument, edit_motion, preview_motion, render_motion, title_document
from motion.document import read_local

RENDER = "--render" in sys.argv or os.environ.get("DOGSC_TEST_MOTION") == "1"
if "--render" in sys.argv:
    sys.argv.remove("--render")
RESOURCES = ROOT.parent / "dogsc" / "Resources"
PROJECT = dict(width=640, height=360, fps=8, title="DogSC")
BOX = """
<!doctype html>
<meta content='1.0' name='dogsc-duration'>
<script type='application/json' id='dogsc-params'>{"Color":"#FF9900","Enabled":true,"Opacity":0.65}</script>
<style>body{margin:0}#box{width:10vw;height:20vh;background:var(--Color);opacity:var(--Opacity)}</style>
<body><div id="box"></div><script>
window.dogsc = {
    params(p) { if (p.Enabled !== 'true') throw Error(); },
    async seek(t) {
        const x = await Promise.resolve(t*80);
        box.style.transform = 'translateX('+x+'vw)';
    }
};
</script></body>
"""


class DocumentTests(unittest.TestCase):
    def test_preserves_fields_timing_and_reeditable_assets(self):
        doc = MotionDocument.parse(BOX)
        self.assertEqual(doc.duration, 1.)
        self.assertEqual(list(doc.fields), ["Color", "Enabled", "Opacity"])
        self.assertIs(doc.fields["Enabled"], True)
        html = doc.standalone(RESOURCES, values={"Color": "#155FC5"}, duration=1.25,
                               edits={"#box": {"rotation": 15}})
        again = MotionDocument.parse(html)
        self.assertEqual(again.duration, 1.25)
        self.assertEqual(again.fields["Color"], "#155FC5")
        self.assertEqual(again.edits["#box"]["rotation"], 15)
        self.assertEqual(again.standalone(RESOURCES), html)
        self.assertEqual(html.count('id="dogsc-browser-preview"'), 1)

    def test_json_does_not_end_its_script(self):
        title = '录制 </script><script>alert(1)</script> "新标题"'
        html = title_document(title).standalone(RESOURCES)
        self.assertNotIn(title, html)
        self.assertEqual(MotionDocument.parse(html).fields["标题"], title)
        self.assertEqual(html.count('id="dogsc-motion-v1"'), 1)
        self.assertEqual(MotionDocument.parse(html).standalone(RESOURCES), html)
        self.assertIn("Content-Security-Policy", html)

    def test_offline_schema_rejected_before_browser_creation(self):
        for markup in (
            '<img src="file:///nonexistent/image.png">', '<script src="./offline.js"></script>',
            '<iframe src="about:blank"></iframe>', '<base href="file:///"/>',
            '<meta http-equiv="refresh" content="0">', '<link rel=stylesheet href="data:,x">',
            '<meta name=dogsc-duration content=NaN>',
            '<script id="dogsc-params" type="application/json">{"x":{}}</script>',
        ):
            with self.subTest(markup=markup), self.assertRaises(ValueError):
                MotionDocument.parse(markup)
        with self.assertRaises(ValueError):
            read_local(Path("wrong-extension.txt"))

    def test_cancellation_does_not_replace_authored_files(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            src = cache / "未改动.dmhtml"
            src.write_text(BOX, encoding="utf-8")
            original = src.read_bytes()
            with patch("motion.render._invoke", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                render_motion(PROJECT, RESOURCES, cache, src, item={"html_path": str(src)})
            self.assertEqual(src.read_bytes(), original)
            self.assertFalse(list((cache / "motion").iterdir()))

    def test_invalid_preview_time_does_not_launch_process(self):
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ValueError):
            preview_motion(PROJECT, RESOURCES, Path(td), BOX, [.3, -1])


@unittest.skipUnless(RENDER, "Pass --render to exercise the Chromium sandbox")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("These checks require an offscreen QApplication")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.settings = QSettings(str(self.base / "motion.ini"), QSettings.Format.IniFormat)

    def test_render_round_trip_movie_and_editor_decoder(self):
        from engine.media import MediaPool

        progress = []
        effect = render_motion(PROJECT, RESOURCES, self.base, BOX, progress=progress.append)
        self.assertEqual([effect[k] for k in ("type", "x", "y", "w", "h")], ["motion", .5, .5, 1, 1])
        self.assertEqual(progress[-1], 1.)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(MotionDocument.parse(read_local(Path(effect["html_path"]))).duration, 1.)
        with av.open(effect["path"]) as movie:
            self.assertEqual(movie.duration, 1000000)
            self.assertEqual(movie.streams.video[0].codec_context.name, "qtrle")
            for i, frame in enumerate(movie.decode(video=0)):
                rgba = frame.to_ndarray(format="rgba")
                color = rgba[18, 64*i+15]
                self.assertAlmostEqual(frame.time, i/8)
                self.assertEqual(list(color[[0, 2, 3]]), [255, 0, 166])
                # Converting premultiplied pixels back to straight RGBA can
                # differ by one level at 65 percent opacity.
                self.assertLessEqual(abs(int(color[1]) - 153), 1)
                self.assertEqual(rgba[80:, :, 3].max(), 0)
        pool = MediaPool()
        try:
            for index in (0, 3, 7, 1):
                image = pool.frame(effect["path"], index / 8, slot="motion")
                self.assertEqual(image.pixelColor(64*index+32, 30).alpha(), 166)
                self.assertEqual(image.pixelColor(63, 150).alpha(), 0)
        finally:
            pool.close()

    def test_request_order_css_motion_offline_restrictions(self):
        html = """
        <style>
        body{margin:0}
        #box {width:10vw;height:20vh;background:#F09;animation:move 1s linear both}
        @keyframes move {from{transform:translateX(0)} to{transform:translateX(80vw)}}
        </style>
        <div id=box></div>
        <script>
        window.dogsc={async seek(t){
            if(typeof RTCPeerConnection!=='undefined'||typeof WebSocket!=='undefined') throw Error();
            let allowed = false;
            try { await fetch('data:text/plain,offline'); allowed=true; } catch {}
            if (allowed || !window.__dogscTimelineControlled) throw Error();
        }};
        </script>"""
        times = [.125, .75, .25, .125, .875, .25]
        for width, height in ((3840, 2160), (1080, 1920), (320, 180)):
            pngs = preview_motion(dict(PROJECT, width=width, height=height), RESOURCES, self.base,
                                  html, times, max_side=0)
            self.assertEqual(pngs[0], pngs[3])
            self.assertEqual(pngs[2], pngs[5])
            for t, png in zip(times, pngs):
                image = QImage.fromData(png)
                self.assertEqual((image.width(), image.height()), (width, height))
                x, y = int(width * (.8*t+.05)), int(height*.1)
                self.assertEqual(image.pixelColor(x, y).getRgb(), (255, 0, 153, 255))
                self.assertEqual(image.pixelColor(1, 1).alpha(), 0)
        self.assertFalse(list((self.base / "motion").iterdir()))

    def test_existing_progress_job_and_field_edit(self):
        src = self.base / "本地 动效.html"
        src.write_text(title_document("新建").standalone(RESOURCES, duration=.8), encoding="utf-8")
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(time.monotonic()))
        timer.start(15)
        self.addCleanup(timer.stop)
        effect = edit_motion(None, PROJECT, self.settings, RESOURCES, self.base, source=src)
        self.assertGreater(len(ticks), 3)
        effect.update(start=2.5, duration=.5, x=.3)
        with patch("PySide6.QtWidgets.QInputDialog.getItem", return_value=("标题", True)), \
             patch("PySide6.QtWidgets.QInputDialog.getText", return_value=("修改标题", True)):
            revised = edit_motion(None, PROJECT, self.settings, RESOURCES, self.base, item=effect)
        self.assertEqual(revised["properties"]["标题"], "修改标题")
        self.assertEqual((revised["start"], revised["duration"], revised["x"]), (2.5, .5, .3))
        self.assertNotEqual(revised["path"], effect["path"])
        self.assertTrue(Path(effect["path"]).is_file())
        self.assertEqual(MotionDocument.parse(read_local(src)).fields["标题"], "新建")
        self.assertNotIn("PySide6.QtWebEngineWidgets", sys.modules)

    def test_cancel_after_first_frame_and_error_cleanup(self):
        progress = []
        with self.assertRaises(InterruptedError):
            render_motion(PROJECT, RESOURCES, self.base, BOX, duration=8, progress=progress.append,
                          cancel=lambda: bool(progress) and progress[-1] > 0)
        self.assertFalse(list((self.base / "motion").iterdir()))
        with self.assertRaises(RuntimeError):
            render_motion(PROJECT, RESOURCES, self.base, "<script>throw Error('local test')</script>")
        self.assertFalse(list((self.base / "motion").iterdir()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
