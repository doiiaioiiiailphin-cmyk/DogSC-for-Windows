"""Passive native motion metadata conversion. This module never runs HTML."""
from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path

from .common import number, position
from .motion_images import MAX_BYTES as _MAX_IMAGE_BYTES, normalize, uri

_IMAGE_URI = re.compile(r"data:image/(?:png|jpeg|jpg|webp|gif|svg\+xml|tiff|heic);base64,([A-Za-z0-9+/=]+)", re.I)


def _embedded_data(value):
    if isinstance(value, str) and len(value) < 4*_MAX_IMAGE_BYTES//3+128:
        match = _IMAGE_URI.fullmatch(value)
        if match:
            try:
                return base64.b64decode(match[1], validate=True)
            except (ValueError, binascii.Error):
                pass
    return None


def _image(value, pkg=None, resources=None):
    if not isinstance(value, str):
        return None
    data = _embedded_data(value)
    if data is None and pkg and not value.startswith("data:"):
        try:
            source = pkg.asset(value)
            if source:
                with Path(source).open("rb") as stream:
                    data = stream.read(_MAX_IMAGE_BYTES+1)
        except (ValueError, OSError):
            data = None
    decoded = normalize(data)
    if not decoded:
        if pkg:
            pkg.warn("动效图片不在工程内或格式无效。")
        return None
    fmt,data = decoded
    if resources:
        return resources.picture(data, fmt)
    return uri(fmt,data)


def element_edits(items, *, pkg=None, resources=None):
    output = {}
    numeric = {"dx", "dy", "scale", "radius", "strokeWidth", "rotation", "opacity"}
    strings = {"text", "color", "fontFamily", "fill", "strokeColor"}
    for key, changes in (items or {}).items():
        if not isinstance(changes, dict):
            continue
        entry = {name: number(value) for name, value in changes.items() if name in numeric}
        entry.update({name: value for name, value in changes.items() if name in strings and isinstance(value, str)})
        if "hidden" in changes:
            entry["hidden"] = bool(changes["hidden"])
        if "fontWeight" in changes:
            entry["fontWeight"] = int(number(changes["fontWeight"], 400, 1, 1000))
        if image := _image(changes.get("image"), pkg, resources):
            entry["image"] = image
        if entry:
            output[str(key)] = entry
    return output


def slot(value):
    if not isinstance(value, dict) or value.get("source", "camera") not in ("mainTrack", "camera"):
        return None
    x, y, w, h, aspect, radius = (number(value.get(k), -1)
                                  for k in ("x", "y", "width", "height", "aspect", "radius"))
    if (min(x, y, radius) < 0 or radius > .5 or min(w, h, aspect) <= 0 or
            x+w > 1.000001 or y+h > 1.000001 or not isinstance(value.get("aboveGraphics"), bool)):
        return None
    out = dict(x=x, y=y, width=w, height=h, aspect=aspect, radius=radius,
               aboveGraphics=value["aboveGraphics"])
    if value.get("source"):
        out["source"] = value["source"]
    if isinstance(value.get("contentPosition"), dict):
        out["contentPosition"] = position(value["contentPosition"])
    if value.get("contentScale") is not None:
        out["contentScale"] = number(value["contentScale"], 1., 1., 4.)
    return out


def read_motion(pkg, item, effect, filename):
    """Attach the source even if the legacy project has no rendered movie."""
    if isinstance(item.get("titleSceneID"), str):
        effect["title_scene_id"] = item["titleSceneID"]
    suffix = Path(str(filename)).suffix.lower()
    retired = suffix in (".riv", ".dmotion")
    source = pkg.asset(filename)
    preview = pkg.asset(item.get("windowsPreviewPath"))
    if not (source or preview):
        return False
    if source and not retired:
        effect["html_path"] = source
    elif source:
        effect.update(source_html=source, motion_kind=suffix[1:])
    if retired and not preview:
        pkg.warn(f"原版已停用 {suffix} 动效，保留源文件。")
    if item.get("cameraSlot") and (placement := slot(item["cameraSlot"])):
        effect["cameraSlot"] = placement
    for key in ("artboard", "stateMachine"):
        if isinstance(item.get(key), str):
            effect[key] = item[key]
    effect["properties"] = {}
    for name, raw in (item.get("properties") or {}).items():
        if isinstance(raw, dict):
            raw = next((v["_0"] for v in raw.values() if isinstance(v, dict) and "_0" in v), None)
        if isinstance(raw, (str, float, int, bool)):
            effect["properties"][name] = raw
    effect["elementEdits"] = element_edits(item.get("elementEdits"), pkg=pkg)
    # AnimationClip's output surface has the same aspect ratio as the canvas.
    effect.update(path=preview, h=effect["w"])
    return True
