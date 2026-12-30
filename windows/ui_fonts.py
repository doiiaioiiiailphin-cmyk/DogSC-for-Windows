"""DogSC's application-local UI typography. Never install system fonts."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QThread
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication


UI_FONT = Path(__file__).resolve().parent / "fonts" / "NotoSansSC-VF.ttf"
CJK_FAMILY = "Noto Sans SC"


def register_fonts(resources: Path | None) -> bool:
    """Load the Google Fonts variable face once per GUI application."""
    app = QGuiApplication.instance()
    if not isinstance(app, QGuiApplication) or QThread.currentThread() != app.thread():
        return False
    if app.platformName() == "offscreen" and not app.property("dogsc.offscreenFonts"):
        # Qt's offscreen backend does not discover Windows fallback fonts.
        folder = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "seguisym.ttf", "seguiemj.ttf",
                     "msyh.ttc", "msyhbd.ttc", "simsunb.ttf", "SimsunExtG.ttf", "consola.ttf",
                     "SegUIVar.ttf", "arial.ttf", "arialbd.ttf", "tahoma.ttf"):
            if (folder / name).is_file():
                QFontDatabase.addApplicationFont(str(folder / name))
        app.setProperty("dogsc.offscreenFonts", True)
    if resources and not app.property("dogsc.projectFonts"):
        # Keep the original faces available to project text and opening titles.
        for path in sorted((Path(resources) / "Fonts").glob("AlibabaPuHuiTi-*.otf")):
            QFontDatabase.addApplicationFont(str(path))
        app.setProperty("dogsc.projectFonts", True)
    if app.property("dogsc.uiFontRegistered"):
        return True
    index = QFontDatabase.addApplicationFont(str(UI_FONT))
    if index < 0:
        return False
    if CJK_FAMILY not in QFontDatabase.applicationFontFamilies(index):
        QFontDatabase.removeApplicationFont(index)
        return False
    app.setProperty("dogsc.uiFontRegistered", True)
    return True


def ui_families() -> list[str]:
    """Use the same face for Han, Latin and digits. Fall back per glyph."""
    return [CJK_FAMILY, "Microsoft YaHei UI", "SimSun-ExtB", "SimSun-ExtG",
            "Segoe UI", "Segoe UI Symbol", "Segoe UI Emoji"]


def ui_font(*, digits=False) -> QFont:
    face = QFont()
    face.setFamilies(ui_families())
    if digits:
        face.setFeature(QFont.Tag.fromString("tnum"), 1)
    return face


def ui_width(face: QFont, text: str) -> int:
    """Preserve full-em CJK layout boxes without stretching Latin glyphs."""
    metrics = QFontMetricsF(face)
    advance = metrics.horizontalAdvance(text)
    if face.pixelSize() > 0 and CJK_FAMILY in face.families():
        count = sum("\u3000" <= ch <= "\u9fff" or "\uff01" <= ch <= "\uff60" for ch in text)
        if count:
            advance += count * max(0., face.pixelSize() - metrics.horizontalAdvance("录"))
    return round(advance)
