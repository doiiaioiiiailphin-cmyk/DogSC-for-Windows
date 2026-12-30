"""CATextLayer coverage for DogSC's live timeline activity labels."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from zipfile import ZipFile

import numpy as np
from PySide6.QtGui import QImage

SOURCE = Path(__file__).with_name("agent_readouts.zip")
DIGIT = re.compile("[0-9]")


@lru_cache(maxsize=1)
def _templates():
    with ZipFile(SOURCE) as z:
        data = json.loads(z.read("index.json"))
    return {(key, w, h): (offset, cuts) for key, w, h, cuts, offset in data}


@lru_cache(maxsize=2)
def _columns(scale):
    with ZipFile(SOURCE) as z:
        bank = np.frombuffer(z.read(f"bank.{scale}"), np.uint8).reshape(-1, 10, 14*scale)
        indices = np.frombuffer(z.read(f"map.{scale}"), "<u2")
    return bank, indices


@lru_cache(maxsize=32)
def _samples(index, scale, w):
    bank, indices = _columns(scale)
    alpha = bank[indices[index*scale:(index+w)*scale]].transpose(1, 2, 0).copy()
    alpha[1:] ^= alpha[0]
    alpha.flags.writeable = False
    return alpha


@lru_cache(maxsize=128)
def readout(text, width, height, scale, color, fx=0, fy=0):
    """Use the original monospaced digit advances for clocks and counters."""
    key = DIGIT.sub("#", text)
    entry = _templates().get((key, width, height))
    if entry is None:
        return None
    index, cuts = entry
    w, h = int(width), int(height)
    samples = _samples(index, scale, w)
    mask = samples[0].copy()
    for digit, (a, b) in zip(DIGIT.findall(text), cuts, strict=True):
        left = max(0, round(a*scale))
        right = min(w*scale, round(b*scale))
        if left < right:
            mask[:, left:right] = samples[int(digit), :, left:right]
    # QPainter rounds translated bitmap origins to device pixels. Interpolate
    # the backing coverage explicitly at the fractional CALayer origin.
    if fx or fy:
        source = mask.astype(np.float32)
        if fx:
            source = (np.pad(source, ((0, 0), (0, 1)))*(1-fx) +
                      np.pad(source, ((0, 0), (1, 0)))*fx)
        if fy:
            source = (np.pad(source, ((0, 1), (0, 0)))*(1-fy) +
                      np.pad(source, ((1, 0), (0, 0)))*fy)
        mask = np.rint(source).astype(np.uint8)
    image = QImage(mask.shape[1], mask.shape[0], QImage.Format.Format_RGBA8888)
    pixels = np.frombuffer(image.bits(), np.uint8).reshape(*mask.shape, 4)
    pixels[:, :, :3] = color[:3]
    pixels[:, :, 3] = mask if color[3] == 1 else np.rint(mask*color[3])
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    return image
