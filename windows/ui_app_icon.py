"""Windows shell viewport for DogSC's unmodified AppIconMaster artwork."""
from PySide6.QtCore import QRect, QSize
from PySide6.QtGui import QImageReader


def taskbar_image(resources):
    reader = QImageReader(str(resources / "AppIconMaster.png"))
    # The pinned 1024 px master has a 98 px macOS inset on every side.
    # Use the rounded tile's 50% alpha bounds, not the faint outer shadow.
    # Keep the corners' own alpha and every pixel within the tile intact.
    if reader.size() == QSize(1024, 1024):
        reader.setClipRect(QRect(98, 98, 828, 828))
    return reader.read()
