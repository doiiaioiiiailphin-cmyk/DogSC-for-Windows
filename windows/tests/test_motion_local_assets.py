"""Bounded file-picker imports only, using a fresh generated local fixture."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from PySide6.QtGui import QImage
from motion import MotionDocument, preview_motion
from motion.document import read_local
from motion.local_assets import bundle, import_path
from studio.asset_bin import AssetStore
from studio.library_removal import remove
from studio import media

RENDER = "--render" in sys.argv or os.getenv("DOGSC_TEST_MOTION")=="1"
if "--render" in sys.argv:
    sys.argv.remove("--render")
RESOURCES = ROOT.parent / "dogsc" / "Resources"


class LocalAssets(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="DogSC-Motion-Test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "source"
        self.page = self.folder / "动态 示例.dmhtml"
        self.icon = self.folder / "images" / "👍 mark.png"
        style = self.folder / "css"
        self.icon.parent.mkdir(parents=True)
        style.mkdir()
        img = QImage(16, 16, QImage.Format.Format_ARGB32)
        img.fill(0xFF3687FA)
        self.assertTrue(img.save(str(self.icon), "PNG"))
        (style / "size.css").write_text("body{margin:0} #tile{width:16px;height:16px}", "utf-8")
        (style / "color.css").write_text(
            """@import "size.css";#tile {background-image:url('../images/👍%20mark.png?x=1')}""", "utf-8"
        )
        (self.folder / "timing.js").write_text(
            """window.dogsc={seek(t){document.getElementById("tile").style.transform="translateX("+t*60+"px)"}};""",
            "utf-8",
        )
        self.page.write_text(
            """<!doctype html>
<meta name="dogsc-duration" content="1">
<link rel="stylesheet" href="./css/color.css">
<div id="tile"></div><script src="timing.js"></script>
<img alt="&amp;" style="display:none" src="images/👍 mark.png">
""",
            "utf-8",
        )
        self.store = AssetStore(self.base / "favorites")
        self.project = dict(width=160, height=90, fps=8, clips=[], effects=[], assets=[], style={})

    def test_portable_favorite_and_project_copy_after_moving_original(self):
        original = self.page.read_bytes()
        with self.assertRaises(ValueError):
            MotionDocument.parse(read_local(self.page))
        portable = import_path(self.page, self.base / "imports")
        self.assertEqual(portable.name, self.page.name)
        self.assertEqual(portable, import_path(self.page, self.base / "imports"))
        favorite = Path(self.store.add([self.page])[0])
        self.assertEqual(original, self.page.read_bytes())
        self.assertEqual(favorite.read_bytes(), portable.read_bytes())
        self.assertEqual([str(favorite)], self.store.add([self.page]))
        self.assertEqual(
            self.store.favorites(self.store.load(), [str(self.page)]), {str(self.page): str(favorite)}
        )
        self.folder.rename(self.base / "relocated")
        text = read_local(portable)
        self.assertIn("window.dogsc", text)
        self.assertIn("width:16px", text)
        self.assertIn('alt="&amp;"', text)
        self.assertEqual(text.count("data:image/png;base64,"), 2)
        self.assertNotIn("mark.png", text)
        self.assertNotIn("timing.js", text)
        self.assertNotIn(str(self.base), text)
        self.assertEqual(media.probe(favorite)["duration"], 1.0)
        self.assertIsNone(bundle(favorite))
        self.assertEqual(MotionDocument.parse(text).duration, 1.0)
        with patch("studio.library_recycle.recycle", return_value=None):
            operation = remove(self.store, [favorite], self.project)
        operation.undo(self.store)
        self.assertEqual(favorite.read_bytes(), portable.read_bytes())
        self.assertEqual(self.store.load()["assets"], [str(favorite)])

    def test_inline_assets_remain_byte_identical_and_queries_do_not_load_files(self):
        before = b"\xef\xbb\xbf<body>inline<style>div{fill:url(#local)}</style></body>\r\n"
        self.page.write_bytes(before)
        self.assertIsNone(bundle(self.page))
        self.assertEqual(import_path(self.page, self.base / "imports"), self.page)
        favorite = Path(self.store.add([self.page])[0])
        self.assertEqual(favorite.read_bytes(), before)
        self.assertEqual(self.page.read_bytes(), before)

    def test_escaping_and_external_references_fail_before_any_dependency_read(self):
        outside = self.base / "outside.png"
        outside.write_bytes(self.icon.read_bytes())
        for ref in (
            "../outside.png",
            "%2e%2e/outside.png",
            "/outside.png",
            "https://invalid.example/x.png",
            "//invalid.example/x.png",
            "file:///outside.png",
            "C:/outside.png",
            r"\\host\outside.png",
            "abc.png:stream.png",
            "CON.png",
            "outside.txt",
            "%00.png",
        ):
            self.page.write_text(f'<img src="{ref}">', encoding="utf8")
            with (
                self.subTest(ref=ref),
                patch(
                    "motion.local_assets._Resources._read",
                    side_effect=AssertionError("Read outside the selection"),
                ),
            ):
                with self.assertRaises(ValueError):
                    bundle(self.page)
        os.link(outside, self.folder / "copy.png")
        self.page.write_text('<img src="copy.png">', encoding="utf8")
        with self.assertRaises(ValueError):
            bundle(self.page)
        self.assertEqual(outside.read_bytes(), self.icon.read_bytes())

    def test_rejects_active_svg_malformed_images_style_cycles_and_script_termination(self):
        for extension, body, markup in [
            ("svg", "<svg><script>alert(1)</script></svg>", '<img src="file.svg">'),
            ("png", "not an image", '<img src="file.png">'),
            ("css", '@import url("file.css");', '<link href="file.css" rel="stylesheet">'),
            ("js", "</script>", '<script src="file.js"></script>'),
            ("woff", "invalid", "<style>@font-face{src:url(file.woff)}</style>"),
        ]:
            (self.folder / ("file." + extension)).write_text(body, "utf-8")
            self.page.write_text(markup, "utf-8")
            with self.subTest(extension=extension), self.assertRaises(ValueError):
                bundle(self.page)

    def test_count_size_and_cancel_do_not_publish_partial_documents(self):
        cache = self.base / "imports"
        with patch("motion.local_assets.MAX_FILES", 2), self.assertRaises(ValueError):
            self.store.add([self.page])
        self.assertFalse(self.store.load()["assets"])
        with patch("motion.local_assets.MAX_BYTES", 9), self.assertRaises(ValueError):
            import_path(self.page, cache)
        with patch("motion.local_assets.MAX_HTML_BYTES", 300), self.assertRaises(ValueError):
            import_path(self.page, cache)
        with self.assertRaises(InterruptedError):
            import_path(self.page, cache, lambda: True)
        with self.assertRaises(InterruptedError):
            import_path(self.page, cache, lambda: any(cache.rglob("*.part")))
        self.assertFalse(list(cache.rglob("*.part")))
        self.assertFalse(list(cache.rglob("*.dmhtml")))

    def test_subresources_in_style_srcset_and_svg_image(self):
        self.page.write_text(
            """<style>i{background:url(images/👍%20mark.png)}</style>
        <img srcset="images/👍%20mark.png 1x, images/👍%20mark.png 2x">
        <svg><image href="images/👍%20mark.png" /></svg>
        <i style="background:url(images/👍%20mark.png)"></i>""",
            "utf-8",
        )
        packed = bundle(self.page).decode("utf-8")
        self.assertEqual(packed.count("data:image/png;base64,"), 5)
        self.assertNotIn("mark.png", packed)

    @unittest.skipUnless(RENDER, "Use --render for isolated Qt WebEngine verification")
    def test_sandboxed_preview_uses_only_the_packaged_dependency_bytes(self):
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication(["DogSC-Test", "-platform", "offscreen"])
        self.assertEqual(app.platformName(), "offscreen")
        favorite = Path(self.store.add([self.page])[0])
        self.folder.rename(self.base / "relocated")
        samples = [0.0, 0.5, 0.0]
        # The player works in 1080 CSS pixels on the shorter side. At 1x
        # these coordinates can be checked without downsampling.
        images = preview_motion(
            dict(self.project, width=1920, height=1080),
            RESOURCES,
            self.base / "cache",
            favorite,
            samples,
            max_side=0,
        )
        self.assertEqual(images[0], images[2])
        for t, encoded in zip(samples, images):
            image = QImage.fromData(encoded)
            self.assertEqual(image.size().toTuple(), (1920, 1080))
            self.assertEqual(image.pixelColor(round(60 * t) + 8, 8).getRgb(), (54, 135, 250, 255))
            self.assertEqual(image.pixelColor(96, 8).alpha(), 0)


if __name__ == "__main__":
    unittest.main()
