"""Decode a local HEIC primary image, including phone photos split into HEVC tiles.

PyAV exposes individual HEIF item streams with item IDs but not FFmpeg's tile
group. The HEIF primary item, ordered 'dimg' references and associated 'ispe'
define the crop and placement. Ignore thumbnails, depth maps and gain maps.
"""
from __future__ import annotations

import io
from pathlib import Path

import av
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QTransform

from .media import as_qimage

MAX_BYTES = 64 << 20
MAX_PIXELS = 50_000_000
_MAX_TILES = 512


class _Fields:
    def __init__(self, data):
        self.data = memoryview(data)

    def take(self, length):
        if length < 0 or length > len(self.data):
            raise ValueError("invalid HEIF field")
        result, self.data = self.data[:length], self.data[length:]
        return result

    def number(self, length):
        return int.from_bytes(self.take(length), "big")


def _boxes(data):
    fields = _Fields(data)
    for _ in range(8192):
        if not fields.data:
            return
        span = fields.number(4)
        name = bytes(fields.take(4))
        if span == 1:
            size = fields.number(8) - 16
        else:
            size = span - 8 if span else len(fields.data)
        yield name, fields.take(size)
    raise ValueError("too many HEIF boxes")


def _references(data, primary):
    if not data:
        return [primary]
    n = 2 if data[0] == 0 else 4
    for kind, payload in _boxes(data[4:]):
        if kind != b"dimg":
            continue
        fields = _Fields(payload)
        if fields.number(n) == primary:
            count = fields.number(2)
            if not 1 <= count <= _MAX_TILES:
                raise ValueError("invalid HEIF tile count")
            return [fields.number(n) for _ in range(count)]
    return [primary]


def _properties(data, primary):
    iprp = dict(_boxes(data))
    props = list(_boxes(iprp[b"ipco"]))
    assoc = _Fields(iprp[b"ipma"])
    id_bytes = 2 if assoc.number(1) == 0 else 4
    index_bytes = 2 if assoc.number(3) & 1 else 1
    count = assoc.number(4)
    if count > 8192:
        raise ValueError("too many HEIF items")
    for _ in range(count):
        current = assoc.number(id_bytes)
        length = assoc.number(1)
        if current != primary:
            assoc.take(index_bytes * length)
            continue
        mask = 0x7fff if index_bytes == 2 else 0x7f
        for _ in range(length):
            index = assoc.number(index_bytes) & mask
            if index:
                yield props[index - 1]
        return


def _layout(data, max_pixels):
    if not 0 < len(data) <= MAX_BYTES or data[4:8] != b"ftyp":
        raise ValueError("invalid HEIF file")
    meta = next(payload for name, payload in _boxes(data) if name == b"meta")
    items = dict(_boxes(meta[4:]))
    fields = _Fields(items[b"pitm"])
    primary = fields.number(2 if fields.number(4) >> 24 == 0 else 4)
    references = _references(items.get(b"iref"), primary)
    width = height = 0
    operations = []
    for name, payload in _properties(items[b"iprp"], primary):
        if name == b"ispe":
            fields = _Fields(payload[4:])
            width, height = fields.number(4), fields.number(4)
        elif name in (b"irot", b"imir"):
            operations.append((name, payload[0]))
    if not 0 < width * height <= max_pixels or max(width, height) > 65535:
        raise ValueError("invalid HEIF dimensions")
    return references, width, height, operations


def _paint(data, ids, width, height, max_pixels):
    # Do not allow external media references. Decode only the primary image's
    # item streams. Their packet order is independent of the tile coordinates.
    with av.open(io.BytesIO(data), format="mov", options={
            "protocol_whitelist": "none", "enable_drefs": "0",
            "use_absolute_path": "0", "max_streams": "1024"}) as file:
        streams = {s.id: s for s in file.streams.video}
        positions = {}
        for index, item in enumerate(ids):
            positions.setdefault(item, []).append(index)
        targets = [streams[i] for i in positions]
        tw, th = targets[0].width, targets[0].height
        if not 0 < tw * th <= max_pixels:
            raise ValueError("invalid HEIF tile dimensions")
        columns = (width + tw - 1) // tw
        rows = (height + th - 1) // th
        if columns * rows != len(ids) or len(ids) * tw * th > 4 * max_pixels:
            raise ValueError("invalid HEIF tile layout")
        for stream in targets:
            if (stream.codec_context.name != "hevc" or
                    (stream.width, stream.height) != (tw, th)):
                raise ValueError("invalid HEVC image item")
            stream.thread_count = 1
            stream.codec_context.options = {"max_pixels": str(max_pixels)}
        dest = QImage(width, height, QImage.Format.Format_RGB32)
        if dest.isNull():
            raise ValueError("failed to allocate HEIF image")
        with QPainter(dest) as painter:
            for packet in file.demux(*targets):
                item = packet.stream.id
                if item not in positions:
                    continue
                for frame in packet.decode():
                    if (frame.width, frame.height) != (tw, th):
                        raise ValueError("inconsistent HEIF tile dimensions")
                    image = as_qimage(frame.to_ndarray(format="bgra"), opaque=True)
                    for index in positions.pop(item):
                        painter.drawImage(index % columns * tw, index // columns * th, image)
                    break
                if not positions:
                    break
        if positions:
            raise ValueError("missing HEIF image tiles")
        return dest


def decode_heic(data, *, max_pixels=MAX_PIXELS):
    """Return a detached QImage or a null image for invalid/unsupported input."""
    try:
        ids, width, height, operations = _layout(data, max_pixels)
        image = _paint(data, ids, width, height, max_pixels)
        for name, value in operations:
            if name == b"irot":
                image = image.transformed(QTransform().rotate(-90 * (value & 3)))
            else:
                axis = Qt.Orientation.Vertical if value & 1 else Qt.Orientation.Horizontal
                image = image.flipped(axis)
        return image
    except (av.error.FFmpegError, IndexError, ValueError, KeyError, OSError,
            OverflowError, StopIteration):
        return QImage()


def read_heic(path, *, max_pixels=MAX_PIXELS):
    with Path(path).open("rb") as file:
        image = decode_heic(file.read(MAX_BYTES + 1), max_pixels=max_pixels)
    if image.isNull():
        raise ValueError(f"无法解码图片 {path}")
    return image
