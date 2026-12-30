"""Run SharedFrameRenderer's pixel-radius filter on a premultiplied BGRA plane."""
from __future__ import annotations

import ctypes as c
from functools import lru_cache
from pathlib import Path

from .errors import EngineError
from .media import image_as_array


@lru_cache(maxsize=1)
def _binding():
    module = c.CDLL(str(Path(__file__).with_name("DogSCOptics.dll")))
    blur = module.dogsc_sticker_blur
    blur.argtypes = (c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_double, c.c_int)
    blur.restype = c.c_int
    return blur


def apply(image, radius):
    """Apply fastGaussianBlur in linear sRGB. The radius is in output pixels."""
    if radius <= .01:
        return
    pixels = image_as_array(image)
    done = _binding()(pixels.ctypes.data, image.width(), image.height(), image.bytesPerLine(),
                      radius, int(image.hasAlphaChannel()))
    if done != 1:
        raise EngineError("画面合成失败。")

