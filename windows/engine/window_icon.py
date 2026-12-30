"""Portable, bounded window icons for the desktop mockup."""
from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QImageReader

SIDE = 192
MAX_ENCODED = 224 * 1024
PREMULTIPLIED = QImage.Format.Format_ARGB32_Premultiplied


def import_icon(path):
    # Decode on selection only. No filesystem paths are needed during playback.
    if Path(path).stat().st_size > 32 * 1024 * 1024:
        raise ValueError
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if reader.format().toLower() not in (b"ico", b"png", b"webp", b"jpeg", b"bmp"):
        raise ValueError
    if reader.format().toLower() == b"ico":
        # ICO files often put the 16 px rendition first.
        sizes = []
        for i in range(min(reader.imageCount(), 128)):
            if reader.jumpToImage(i):
                sizes.append((reader.size().width(), i))
        if sizes:
            reader.jumpToImage(max(sizes)[1])
    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > 32_000_000:
        raise ValueError
    image = reader.read()
    if image.isNull():
        raise ValueError
    if max(image.width(), image.height()) > SIDE:
        image = image.scaled(SIDE, SIDE, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    # Copy pixels only, excluding source paths, image metadata and profiles.
    clean = QImage(image.size(), QImage.Format.Format_RGBA8888)
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    clean.bits()[:] = rgba.constBits()
    buf = QBuffer()
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly) or not clean.save(buf, "PNG"):
        raise ValueError
    return base64.b64encode(buf.data()).decode("ascii")


def icon_image(value):
    if not isinstance(value, str) or not value or len(value) > MAX_ENCODED:
        return None
    return _decode(value)


@lru_cache(maxsize=16)
def _decode(value):
    try:
        blob = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    buf = QBuffer()
    buf.setData(blob)
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buf, b"png")
    reader.setAutoDetectImageFormat(False)
    size = reader.size()
    if size.isEmpty() or max(size.width(), size.height()) > SIDE:
        return None
    image = reader.read()
    if not image.isNull():
        return image.convertToFormat(PREMULTIPLIED)


@lru_cache(maxsize=24)
def scaled_icon(value, size):
    image = icon_image(value)
    if image is not None:
        return image.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
