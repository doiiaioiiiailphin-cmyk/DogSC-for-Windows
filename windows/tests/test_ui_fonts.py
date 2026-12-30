"""Exercise the actual Qt glyph runs in the recorder and editor, including fallback."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontInfo, QFontMetricsF, QImage, QPainter, QTextLayout
from PySide6.QtWidgets import QApplication, QLabel

from recorder.paint import font as recorder_font
from studio import theme
from studio.measured_text import _run
from studio.timeline import label_font
from ui_fonts import UI_FONT, register_fonts


def glyph_runs(text, face):
    layout = QTextLayout(text, face)
    layout.beginLayout()
    layout.createLine().setLineWidth(4096)
    layout.endLayout()
    return layout.glyphRuns()


class InterfaceFonts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        resources = ROOT.parent / "dogsc" / "Resources"
        cls.addClassCleanup(theme.configure, resources, theme.ink.language,
                            "dark" if theme.ink.dark else "light")
        theme.configure(resources, "zh", "light")

    def test_bundled_variable_face(self):
        self.assertTrue(UI_FONT.is_file())
        self.assertTrue(UI_FONT.with_name("OFL.txt").is_file())
        self.assertTrue(register_fonts(None))
        self.assertEqual(theme.ink.family, "Noto Sans SC")
        for weight in (400, 500, 600, 700):
            with self.subTest(weight=weight):
                face = recorder_font(14, weight)
                runs = glyph_runs("DogSC 录制片段 60 fps", face)
                self.assertTrue(runs)
                for run in runs:
                    self.assertEqual(run.rawFont().familyName(), "Noto Sans SC")
                    self.assertEqual(run.rawFont().weight(), weight)
                    self.assertNotIn(0, run.glyphIndexes())

    def test_stylesheet_measured_labels_and_timers(self):
        label = QLabel("项目 Project")
        label.setStyleSheet(theme.style_sheet())
        label.ensurePolished()
        image = QImage(100, 80, QImage.Format.Format_ARGB32_Premultiplied)
        with QPainter(image) as painter:
            timeline = label_font(painter, 11.5, digits=True)
        for face in (label.font(), _run("选择模型", 12.5, 400)[0], theme.font(15, mono=True),
                     recorder_font(12, digits=True), timeline):
            self.assertEqual(QFontInfo(face).family(), "Noto Sans SC")
            metrics = QFontMetricsF(face)
            self.assertEqual(len({metrics.horizontalAdvance(d) for d in "0123456789"}), 1)

    def test_assistant_inline_code_keeps_file_links(self):
        from studio.assistant_transcript import _Markdown
        widget = _Markdown("检查 `C:/sample.mp4`", SimpleNamespace(thread="test"))
        self.addCleanup(widget.deleteLater)
        self.assertIn("C:/sample.mp4", widget.files.values())
        fragment = widget.document().begin().begin()
        while not fragment.atEnd():
            fmt = fragment.fragment().charFormat()
            self.assertEqual(fmt.fontFamilies()[0], "Noto Sans SC")
            fragment += 1

    @unittest.skipUnless(sys.platform == "win32", "Requires Windows fallback fonts")
    def test_supplementary_han_symbols_and_emoji(self):
        runs = glyph_runs("录制 𠮷 · 🎬 📄 🙂 Ctrl+←", theme.font(14))
        self.assertTrue(runs)
        for run in runs:
            self.assertNotIn(0, run.glyphIndexes(), run.rawFont().familyName())


if __name__ == "__main__":
    unittest.main()
