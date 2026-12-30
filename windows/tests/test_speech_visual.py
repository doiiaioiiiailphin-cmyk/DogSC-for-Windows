"""Offscreen controls and synthetic level contours, with no audio device access."""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from capture import Device
from speech import paint_voiceover
from speech._voice_ui import VoiceoverSetup, VoiceoverStatus
from studio import theme

STORE = "--screenshots" in sys.argv
OUTPUT = ROOT / ".build" / "visual"


def write(name, image):
    if STORE:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        path = OUTPUT / ("speech-" + name + ".png")
        if not image.save(str(path)):
            raise IOError(path)
        print(path.name, image.width(), image.height())


class VisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.previous = (theme.ink.language, theme.ink.dark, cls.app.styleSheet())

    @classmethod
    def tearDownClass(cls):
        cls.configure(cls.previous[0], "dark" if cls.previous[1] else "light")
        cls.app.setStyleSheet(cls.previous[2])

    @classmethod
    def configure(cls, language, appearance):
        theme.configure(ROOT.parent/"dogsc"/"Resources", language, appearance)
        cls.app.setStyleSheet(theme.style_sheet())

    def test_setup_states(self):
        settings = SimpleNamespace(value=lambda *_:"demo")
        with patch("speech._voice_ui._catalogue"):
            for language,appearance in (("zh","light"),("zh","dark"),("en","light")):
                self.configure(language,appearance)
                for state in ("ready","end","empty","preparing"):
                    inputs = (None if state == "preparing" else [] if state == "empty" else
                              [Device("demo","USB Audio · Microphone 01")])
                    view = VoiceoverSetup(None,12.5,12.6 if state=="end" else 42.,settings)
                    view.inputs = inputs
                    view.select(None)
                    view.show()
                    self.app.processEvents()
                    self.assertEqual(view.width(),300)
                    self.assertEqual(view.start.isEnabled(),state == "ready")
                    self.assertFalse(view.start.geometry().intersects(view.cancel.geometry()))
                    self.assertLessEqual(view.start.geometry().right(),284)
                    self.assertEqual(view.input.height(),30)
                    write("-".join((language,appearance,state)),view.grab())
                    view.reject()
                    view.deleteLater()

    def test_inline_status_and_wave(self):
        for language,appearance in (("zh","light"),("zh","dark"),("en","light")):
            self.configure(language,appearance)
            session = SimpleNamespace(phase="preparing",missing_signal=False,saving=False,
                                      active=True,elapsed=3.45,start=.4,finish=lambda *_:None)
            bar = theme.panel()
            bar.resize(620,48)
            status = VoiceoverStatus(bar,session)
            status.setGeometry(bar.rect())
            bar.show()
            for name,phase,missing,saving in (("loading","preparing",False,False),
                                              ("live","recording",False,False),
                                              ("silent","recording",True,False),
                                              ("save","finishing",False,True),
                                              ("discard","finishing",False,False)):
                session.phase, session.missing_signal, session.saving = phase, missing, saving
                status.refresh()
                self.app.processEvents()
                self.assertEqual(status.stop.isVisible(),phase=="recording")
                self.assertEqual(status.cancel.isVisible(),phase!="finishing")
                self.assertEqual(status.ring.isVisible(),phase!="recording")
                self.assertEqual(status.message.isVisible(),True)
                write("-".join((language,appearance,name)),bar.grab())
            bar.close()
            bar.deleteLater()
            data = [.5*(math.sin(i*.04)**2)*abs(math.sin(i*.37)) for i in range(321)]
            session.phase = "recording"
            session.peaks_between = lambda a,b:data[math.floor(100*a):math.ceil(100*b)]
            timeline = SimpleNamespace(pps=142.,x=lambda t:t*142.)
            image = QImage(620,48,QImage.Format.Format_ARGB32_Premultiplied)
            base = QColor(theme.ink.track)
            image.fill(base)
            p = QPainter(image)
            try:
                paint_voiceover(p,timeline,QRectF(0,4,620,40),session)
            finally:
                p.end()
            self.assertNotEqual(image.pixelColor(140,31),base)
            self.assertEqual(image.pixelColor(580,31),base)
            self.assertEqual(image.pixelColor(0,31),base)
            write("-".join((language,appearance,"wave")),image)


if __name__ == "__main__":
    if STORE:
        sys.argv.remove("--screenshots")
    unittest.main(verbosity=2)

