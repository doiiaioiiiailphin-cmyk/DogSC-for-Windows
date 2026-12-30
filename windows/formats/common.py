"""Values shared by the v23–28 reader and writer. No network media or absolute references."""
from __future__ import annotations

import math
import re
import uuid
from pathlib import Path, PureWindowsPath

from studio.media import probe

PRIMARY = "00000000-0000-0000-0000-000000000001"
FULL_SEGMENT = "00000000-0000-4000-8000-000000000001"
NAMESPACE = uuid.UUID("c15b1df9-7813-4d64-9013-be67b9db93cc")
FULL = (0., 0., 1., 1.)


def number(value, default=0., lo=-math.inf, hi=math.inf):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        n = default
    return min(hi, max(lo, n if math.isfinite(n) else default))


def unit(value, default=0.):
    return number(value, default, 0., 1.)


def rgb(value, default="#FFFFFF"):
    text = str(value or "").strip().lstrip("#")
    return "#" + text.upper() if re.fullmatch("[0-9a-fA-F]{6}", text) else default


def uuid_for(key):
    """Windows documents may contain non-UUID IDs. Keep their mapping stable."""
    try:
        value = uuid.UUID(str(key))
    except (AttributeError, TypeError, ValueError):
        value = uuid.uuid5(NAMESPACE, str(key))
    return str(value).upper()


def position(data, prefix="", x=.5, y=.5):
    return {"x": unit(data.get(prefix + "x"), x), "y": unit(data.get(prefix + "y"), y)}


def crop(value):
    if isinstance(value, dict):
        value = [value.get(k) for k in ("x", "y", "width", "height")]
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return list(FULL)
    x, y, w, h = (unit(k, default) for k, default in zip(value, FULL))
    x, y = min(.98, x), min(.98, y)
    return [x, y, min(1 - x, max(.02, w)), min(1 - y, max(.02, h))]


def native_crop(value):
    return dict(zip(("x", "y", "width", "height"), crop(value)))


def relative(value):
    """Validate archive paths on both Windows and POSIX before any access."""
    if not value:
        return ""
    text = str(value).replace("\\", "/")
    p = PureWindowsPath(text)
    if (not p.parts or p.anchor or ":" in text or "\0" in text or
            any(part in (".", "..") or part.endswith((" ", ".")) or
                PureWindowsPath(part).is_reserved() for part in p.parts)):
        raise ValueError(f"工程素材路径无效或指向包外文件 {text}")
    return p.as_posix()


def child(folder: Path, value) -> Path:
    root = Path(folder).resolve()
    path = (root / relative(value)).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError(f"工程素材路径超出了项目文件夹 {value}")
    return path


class Package:
    """Read-only package. Share metadata across repeated uses of one source."""

    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.warnings = []
        self._info = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def asset(self, name, *, required=False):
        if name:
            path = child(self.folder, name)
            if path.is_file():
                return str(path)
        if required:
            raise FileNotFoundError(f"找不到工程中的主画面素材 {name or '（路径为空）'}")
        if name:
            self.warn(f"缺少素材 {name}")
        return ""

    def info(self, path):
        if path not in self._info:
            self._info[path] = probe(path)
        return self._info[path]
