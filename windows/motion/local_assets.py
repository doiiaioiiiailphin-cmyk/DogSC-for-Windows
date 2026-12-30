"""Package explicitly imported HTML assets without exposing the filesystem to Chromium.

Only a chosen entry point may opt into adjacent file resolution. A plain
MotionDocument.parse, project load, or request for template source never
activates this reader. The browser still receives a single memory document.
"""

from __future__ import annotations

import base64
import hashlib
import html
from html.parser import HTMLParser
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from formats.motion_images import EXTENSIONS, MAX_BYTES, normalize, uri
from .document import MAX_HTML_BYTES, MotionDocument, read_local

MAX_FILES = 200  # AssetLibrary.htmlDependencies
FONTS = {
    ".woff": ("font/woff", b"wOFF"),
    ".woff2": ("font/woff2", b"wOF2"),
    ".ttf": ("font/ttf", b"\x00\x01\x00\x00"),
    ".otf": ("font/otf", b"OTTO"),
}
CSS_TOKEN = re.compile(
    r"(?P<comment>/\*.*?\*/)|"
    r"""@import\s+(?:url\(\s*(?P<import_url>[^)]*)\)|(?P<quote>["'])(?P<import>[^'"]+)(?P=quote))"""
    r"(?P<media>[^;{}]*)(?:;|$)|"
    r"""url\(\s*(?P<url>"[^"]*"|'[^']*'|[^)]*)\s*\)""",
    re.I | re.S,
)
BAD_PATH = re.compile(r'[\x00-\x1f\\:*?"<>|]')
TOO_LARGE = "HTML 动效文件超过 64 MB"
LOCAL_ONLY = "HTML 动效必须是独立离线页面"


def _check_cancel(cancel):
    if cancel():
        raise InterruptedError()


class _Resources:
    def __init__(self, source, size, cancel):
        self.root = source.parent
        self.cancel = cancel
        self.raw_bytes = self.output_bytes = size
        self.files = {}
        self.visiting = set()

    def _resolve(self, base, ref, allowed):
        _check_cancel(self.cancel)
        url = urlsplit(ref.strip())
        if url.scheme or url.netloc or len(ref) > 4096:
            raise ValueError(LOCAL_ONLY)
        raw = unquote(url.path, errors="strict")
        if not raw or raw.startswith("/") or BAD_PATH.search(raw):
            raise ValueError(LOCAL_ONLY)
        parts = list(base.relative_to(self.root).parts)
        for part in raw.split("/"):
            if part in (".", ""):
                continue
            if part == "..":
                if not parts:
                    raise ValueError(LOCAL_ONLY)
                parts.pop()
                continue
            if part.startswith(".") or part.rstrip(" .") != part or PureWindowsPath(part).is_reserved():
                raise ValueError(LOCAL_ONLY)
            parts.append(part)
        if not parts or Path(parts[-1]).suffix.lower() not in allowed:
            raise ValueError(LOCAL_ONLY)
        # Inspect each component before following the next one. Do not follow
        # links, mount points or junctions to files outside the selected tree.
        path = self.root
        for i, part in enumerate(parts):
            path = path / part
            info = path.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError(LOCAL_ONLY)
            if i < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise ValueError(LOCAL_ONLY)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve(strict=True) != path:
            raise ValueError(LOCAL_ONLY)
        return path

    def _read(self, path):
        if len(self.files) + len(self.visiting) >= MAX_FILES:
            raise ValueError(LOCAL_ONLY)
        limit = min(MAX_BYTES, MAX_HTML_BYTES - self.raw_bytes)
        if path.stat().st_size > limit:
            raise ValueError(TOO_LARGE)
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(TOO_LARGE)
        self.raw_bytes += len(data)
        return data

    def resource(self, base, ref, allowed):
        path = self._resolve(base, ref, allowed)
        if path in self.visiting:
            raise ValueError(LOCAL_ONLY)
        if path not in self.files:
            data = self._read(path)
            ext = path.suffix.lower()
            if ext in EXTENSIONS:
                image = normalize(data)
                if image is None:
                    raise ValueError(LOCAL_ONLY)
                value = uri(*image)
            elif ext in FONTS:
                mime, magic = FONTS[ext]
                if len(data) < 12 or not data.startswith(magic):
                    raise ValueError(LOCAL_ONLY)
                value = "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")
            elif ext == ".css":
                if len(self.visiting) >= 32:
                    raise ValueError(LOCAL_ONLY)
                self.visiting.add(path)
                prior = self.output_bytes
                value = self.css(path.parent, data.decode("utf-8-sig"))
                self.visiting.remove(path)
                self.output_bytes = prior
                if "</style" in value.lower():
                    raise ValueError(LOCAL_ONLY)
            else:
                value = data.decode("utf-8-sig")
                if "</script" in value.lower() or "\0" in value:
                    raise ValueError(LOCAL_ONLY)
            self.files[path] = value
        value = self.files[path]
        # Repeated references still occupy space in a standalone document.
        # An imported sheet already accounted for its nested assets, so count
        # only the incremental expansion of this occurrence.
        self.output_bytes += len(value.encode("utf-8"))
        if self.output_bytes > MAX_HTML_BYTES:
            raise ValueError(TOO_LARGE)
        return value

    def image(self, ref):
        if not ref or ref.lstrip().lower().startswith(("data:", "#")):
            return ref
        return self.resource(self.root, ref, EXTENSIONS)

    def css(self, base, source):
        def replace(match):
            if match["comment"] is not None:
                return match[0]
            if match["url"] is not None:
                ref = match["url"].strip().strip("'\"")
                if not ref or ref.lower().startswith(("data:", "#")):
                    return match[0]
                value = self.resource(base, ref, (*EXTENSIONS, *FONTS))
                return 'url("' + value + '")'
            ref = (match["import_url"] or match["import"] or "").strip().strip("'\"")
            sheet = self.resource(base, ref, {".css"})
            media = match["media"].strip()
            return "@media " + media + "{" + sheet + "}" if media else sheet

        return CSS_TOKEN.sub(replace, source)


class _Imports(HTMLParser):
    """Rewrite only local resource-bearing tags and CSS, leaving all other text untouched."""

    def __init__(self, source, text, cancel):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.resources = _Resources(source, len(text.encode("utf-8")), cancel)
        self.style = False
        self.skip_script = False
        self.line = 1
        self.start = 0
        self.edits = []

    def _replace(self, original, replacement):
        if original == replacement:
            return
        line, column = self.getpos()
        while self.line < line:
            self.start = self.text.index("\n", self.start) + 1
            self.line += 1
        start = self.start + column
        self.edits.append((start, start + len(original), replacement))

    def handle_starttag(self, tag, attrs):
        if tag in ("base", "iframe", "frame", "object", "embed", "applet", "portal"):
            raise ValueError(LOCAL_ONLY)
        if tag == "style":
            self.style = True
        text = self.get_starttag_text()
        values = dict(attrs)
        if tag == "link" and (values.get("rel") or "").lower() == "stylesheet":
            sheet = self.resources.resource(self.resources.root, values.get("href") or "", {".css"})
            media = values.get("media")
            header = '<style media="' + html.escape(media, quote=True) + '">' if media else "<style>"
            self._replace(text, header + sheet + "</style>")
            return
        changes = False
        attributes = []
        script = ""
        for name, value in attrs:
            if value is None:
                attributes.append(name)
                continue
            if tag == "script" and name == "src":
                if self.skip_script or (values.get("type") or "").strip().lower() not in (
                    "",
                    "text/javascript",
                    "application/javascript",
                    "module",
                ):
                    raise ValueError(LOCAL_ONLY)
                script = self.resources.resource(self.resources.root, value, {".js", ".mjs"})
                changes = self.skip_script = True
                continue
            original = value
            if name == "style":
                value = self.resources.css(self.resources.root, value)
            if tag in ("img", "image") and name in ("src", "href", "xlink:href"):
                value = self.resources.image(value)
            if tag in ("img", "source") and name == "srcset" and "data:" not in value.lower():
                rewritten = []
                for image in value.split(","):
                    parts = image.strip().split(None, 1)
                    if parts:
                        rewritten.append(" ".join([self.resources.image(parts[0]), *parts[1:]]))
                value = ", ".join(rewritten)
            if tag == "video" and name == "poster":
                value = self.resources.image(value)
            changes |= value != original
            attributes.append(name + '="' + html.escape(value, quote=True) + '"')
        if changes:
            changed = "<" + tag + (" " + " ".join(attributes) if attributes else "")
            changed += "/>" if text.endswith("/>") else ">"
            self._replace(text, changed + script)

    def handle_data(self, data):
        if self.style:
            self._replace(data, self.resources.css(self.resources.root, data))
        elif self.skip_script:
            self._replace(data, "")

    def handle_endtag(self, tag):
        if tag == "style":
            self.style = False
        if tag == "script":
            self.skip_script = False

    def result(self):
        self.feed(self.text)
        self.close()
        if not self.edits:
            return self.text
        last = 0
        parts = []
        for start, end, replacement in self.edits:
            parts.extend((self.text[last:start], replacement))
            last = end
        parts.append(self.text[last:])
        return "".join(parts)


def bundle(source, cancel=lambda: False):
    """Return bytes for a portable copy or None for an already standalone source."""
    _check_cancel(cancel)
    source = Path(source)
    text = read_local(source)
    src = source.resolve(strict=True)
    expanded = _Imports(src, text, cancel).result()
    _check_cancel(cancel)
    if len(expanded.encode("utf-8")) > MAX_HTML_BYTES:
        raise ValueError(TOO_LARGE)
    MotionDocument.parse(expanded)
    return expanded.encode("utf-8") if expanded != text else None


def import_path(source, directory, cancel=lambda: False):
    """Materialize imports atomically under a project-owned cache, preserving the entry name."""
    path = Path(source)
    packed = bundle(path, cancel)
    if packed is None:
        return path
    root = (Path(directory) / "motion").resolve()
    folder = root / "imports" / hashlib.sha256(packed).hexdigest()[:32]
    folder.mkdir(exist_ok=True, parents=True)
    if folder.resolve(strict=True) != folder:
        raise ValueError(LOCAL_ONLY)
    target = folder / path.name
    if target.exists():
        if target.resolve(strict=True) != target or target.stat().st_size != len(packed):
            raise FileExistsError(target)
        if target.read_bytes() != packed:
            raise FileExistsError(target)
        return target
    tmp = None
    try:
        with NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(packed)
            stream.flush()
            os.fsync(stream.fileno())
        _check_cancel(cancel)
        try:
            tmp.rename(target)
        except FileExistsError:
            if (
                target.resolve(strict=True) != target
                or target.stat().st_size != len(packed)
                or target.read_bytes() != packed
            ):
                raise
        return target
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
