"""Generate the auxiliary files required by the Mac editor.

These are append-only within a package. A file is published only after the encoder
has finished and only files created in this transaction go into the rollback list.
"""
from __future__ import annotations

import hashlib
import json
import re
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from engine.drawing import Backdrop
from engine.output import destination
from engine.render import Renderer
from engine.style import resolved_style
from engine.typography import artwork, original_card

from .common import child, relative, rgb
from .styles import canvas_ratio, even


def _name(prefix, suffix, *key):
    payload = json.dumps(key, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return prefix + hashlib.sha256(payload.encode()).hexdigest() + suffix


def _movie(path, frame, milliseconds=1000):
    """A single sync sample supplies the source clock, with no repeated pixels."""
    with av.open(str(path), "w", format="mov") as out:
        stream = out.add_stream("libx264", rate=Fraction(1000, milliseconds))
        stream.pix_fmt = "yuv420p"
        stream.width, stream.height = frame.shape[1], frame.shape[0]
        stream.options = {"preset": "ultrafast", "crf": "12", "threads": "4"}
        sample = av.VideoFrame.from_ndarray(np.ascontiguousarray(frame), format="bgr24")
        sample.pts = 0
        out.mux(stream.encode(sample))
        out.mux(stream.encode())


def _image(path, image):
    if not image.save(str(path), "PNG"):
        raise OSError(f"无法写入工程图片 {path.name}")


class Resources:
    def __init__(self, doc, folder=None, staged=None, cancel=None, linked=None):
        self.doc = doc
        self.size = even(doc.get("width", 1920)), even(doc.get("height", 1080))
        self.ratio = canvas_ratio(*self.size, doc.get("ratio"))
        self.folder = Path(folder).resolve() if folder is not None else None
        self.staged = staged if staged is not None else []
        self.cancel = cancel
        self._made = set()
        self._linked = {}
        # Host-authorized input paths are supplied at save time, never read
        # from a package. Output files always stay in the package directory.
        for placeholder, trusted in (linked or {}).items():
            name = relative(placeholder)
            path = Path(trusted)
            if not re.fullmatch(r"linked/[a-fA-F0-9]{32}(?:\.[a-zA-Z0-9_-]+)?", name) or not path.is_absolute():
                raise ValueError(f"引用素材的映射无效 {name}")
            self._linked[name] = path

    def source_path(self, value):
        name = relative(value)
        if name in self._linked:
            return self._linked[name]
        return child(self.folder, name)

    def check(self):
        if self.cancel and self.cancel():
            raise InterruptedError("已取消保存。")

    def _create(self, name, write):
        self.check()
        if self.folder is None or name in self._made:
            return name
        path = child(self.folder, name)
        if path.exists():
            if not path.is_file() or not path.stat().st_size:
                raise FileExistsError(f"工程内部素材被其他文件占用 {name}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with destination(path, None) as temporary:
                write(temporary)
                self.check()
            self.staged.append(path)
        self._made.add(name)
        return name

    def background(self, style):
        fields = ("background", "color", "color2", "angle")
        # Uniform swatches cover any target size. Keep gradients at canvas resolution.
        size = self.size if style["background"] == "gradient" else (16, 16)
        name = _name("assets/canvas-", ".png", size, {k: style[k] for k in fields})

        def write(path):
            image = Backdrop().draw(style | {"background_blur": 0.}, None, 0, *size)
            _image(path, image)

        return self._create(name, write)

    def picture(self, data, fmt):
        name = "assets/motion-image-" + hashlib.sha256(data).hexdigest() + "." + fmt
        return self._create(name, lambda path: path.write_bytes(data))

    def ink(self, effect):
        # StickerDesign.artworkPath(width:). Motion timing and the cursor
        # approach do not affect the still shared with earlier readers.
        from engine.ink import thumbnail
        d, width = effect["design"], effect["w"]
        m = d["motion"]
        parts = [width, m["height"], m["stroke"], m["radius"], m["bend"], m["head"]]
        geometry = "|".join(str(float(v)) for v in parts)
        key = "|".join(("ink1", d["symbol"], m["style"], rgb(d["ink"]).upper(),
                        str(d.get("mirrored", False)).lower(), geometry, d.get("text") or ""))
        name = "assets/mark-" + hashlib.sha256(key.encode("utf8")).hexdigest() + ".png"
        return self._create(name, lambda path: _image(path, thumbnail(d, width, 960)))

    def title(self, effect):
        # Keep the same identity as EditorTitleArtwork.path(for:), so edits on
        # macOS can replace the reference without invalidating older documents.
        text = " ".join(str(effect.get("text") or "").splitlines()).strip()[:96]
        face = effect.get("face") if effect.get("face") in ("bold", "spaced", "chapter", "serif") else "bold"
        card = dict(text=text or " ", ink=rgb(effect.get("color")), face=face)
        signature = f"v1|{face}|{card['ink']}|{card['text']}"
        name = "assets/title-" + hashlib.sha256(signature.encode("utf8")).hexdigest() + ".png"

        if original_card(effect):
            return relative(effect["path"]), card

        def write(path):
            _image(path, artwork(card["text"], face, card["ink"]))

        return self._create(name, write), card

    def clock(self, duration):
        # Match prepareHTMLMedia's 100ms tail. Quantize upwards so an exact
        # trim at the page's last frame never reaches beyond the movie.
        from math import ceil
        milliseconds = ceil((max(duration, .2) + .1) * 1000)
        if milliseconds > 2_147_483_647:
            raise ValueError("插入的动效时长超过可用范围。")
        w, h = self.size
        name = _name("Inserted/clock-", ".mov", w, h, milliseconds)
        return self._create(name, lambda p: _movie(p, np.zeros((h, w, 3), np.uint8), milliseconds))

    def still(self, clip, *, black=False):
        w, h = self.size
        if black:
            name = _name("Inserted/black-", ".mov", w, h)
            return self._create(name, lambda p: _movie(p, np.zeros((h, w, 3), np.uint8)))

        # Upstream bakes only the principal composition. Subtitles and stickers
        # remain independent tracks. Avoid counting clip ID/length in this key,
        # so a split or a longer hold of the same frame reuses the file.
        style = resolved_style(self.doc, clip) | {"opening": "none"}
        local = {k: clip[k] for k in ("in", "path", "camera", "pointer", "crop", "offsets", "sync") if k in clip}
        local.update(start=0., duration=1., speed=0.)
        stamp = []
        for fields, key in ((local, "path"), (local, "camera"), (local, "pointer"), (style, "image")):
            if not fields.get(key):
                continue
            name = relative(fields[key])
            if self.folder:
                absolute = self.source_path(name)
                st = absolute.stat()
                stamp.append((name, st.st_size, st.st_mtime_ns))
                fields[key] = str(absolute)
        identity = {k: local.get(k) for k in ("in", "crop", "offsets", "sync")}
        identity["paths"] = [relative(clip.get(k)) for k in ("path", "camera", "pointer")]
        name = _name("Inserted/freeze-", ".mov", 2, w, h, identity, stamp,
                     {k: v for k, v in style.items() if k != "image"})

        def write(path):
            with Renderer(dict(duration=1., clips=[local], style=style, effects=[])) as renderer:
                frame = renderer.render(0., w, h)
            self.check()
            _movie(path, frame)

        return self._create(name, write)
