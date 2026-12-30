"""Parse declared motion fields without creating a browser or executing a page."""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import json
import math
from pathlib import Path

from .runtime import PLAYER, POLICY_TAG

MAX_HTML_BYTES = 64 << 20
MARKER = "<!--dogsc-motion-v1-->"
META = {"dogsc-params", "dogsc-browser-preview", "dogsc-element-edits", "dogsc-camera-slot"}


def _json(value):
    # JSON in a script *data block* is still parsed by the HTML tokenizer.
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _fields(values: dict) -> dict:
    if not isinstance(values, dict):
        raise ValueError("dogsc-params 必须是 JSON 对象")
    for key, value in values.items():
        if not isinstance(key, str) or not key or not isinstance(value, (str, bool, float, int)):
            raise ValueError("dogsc-params 仅支持文字、颜色、数值和布尔值")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("动效参数必须是有限值")
    return values


def _duration(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("无效的动效时长")
    return seconds


def _camera_slot(raw):
    """RecorderCore.MotionCameraSlot. Retain old files when an optional slot is malformed."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("aboveGraphics"), bool):
            return None
        def number(v):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError()
            return v
        slot = {k: number(data[k]) for k in ("x", "y", "width", "height", "aspect", "radius")}
        slot.update(aboveGraphics=data["aboveGraphics"], source=data.get("source") or "camera")
        if (slot["source"] not in ("camera", "mainTrack") or slot["x"] < 0 or slot["y"] < 0
                or slot["width"] <= 0 or slot["height"] <= 0 or slot["aspect"] <= 0
                or slot["x"] + slot["width"] > 1.000001 or slot["y"] + slot["height"] > 1.000001
                or not 0 <= slot["radius"] <= .5):
            return None
        if data.get("contentPosition") is not None:
            pos = {k: number(data["contentPosition"][k]) for k in ("x", "y")}
            if not all(0 <= v <= 1 for v in pos.values()):
                return None
            slot["contentPosition"] = pos
        if data.get("contentScale") is not None:
            slot["contentScale"] = number(data["contentScale"])
            if not 1 <= slot["contentScale"] <= 4:
                return None
        return slot
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def read_local(path: Path) -> str:
    path = Path(path)
    if path.suffix.lower() not in (".html", ".htm", ".dmhtml"):
        raise ValueError("请选择 HTML 动效文件")
    if str(path).startswith(("\\\\", "//")) or ":" in str(path)[len(path.drive):]:
        raise ValueError("仅支持本地 HTML 文件")
    path = path.resolve(strict=True)
    if str(path).startswith(("\\\\", "//")) or not path.is_file():
        raise ValueError("仅支持本地 HTML 文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_HTML_BYTES + 1)
    if len(data) > MAX_HTML_BYTES:
        raise ValueError("HTML 动效文件超过 64 MB")
    return data.decode("utf-8-sig")


class _Page(HTMLParser):
    """Collect replacement ranges, preserving all authored markup and script bytes."""
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.text = text
        self.current_line, self.line_start = 1, 0
        self.remove = []
        self.blocks = {}
        self.script = None
        self.duration = None
        self.end = None
        self.helper = False
        self.parameter = None
        self.implicit = {}

    def _offset(self):
        row, column = self.getpos()
        while self.current_line < row:
            self.line_start = self.text.index("\n", self.line_start) + 1
            self.current_line += 1
        return self.line_start + column

    def handle_decl(self, decl):
        if decl.lower().startswith("doctype"):
            self.remove.append((self._offset(), self._offset() + len(decl) + 3))

    def handle_starttag(self, tag, attrs):
        values = {key: value or "" for key, value in attrs}
        key = values.get("id", "")
        start = self._offset()
        end = start + len(self.get_starttag_text())
        if tag in ("base", "iframe", "frame", "object", "embed", "applet", "portal"):
            raise ValueError("HTML 动效必须是独立离线页面")
        if tag == "meta":
            if values.get("http-equiv", "").casefold() == "refresh":
                raise ValueError("HTML 动效不支持跳转")
            if values.get("name", "").casefold() == "dogsc-duration":
                self.duration = _duration(values.get("content", 0))
                self.remove.append((start, end))
            elif key == "dogsc-policy" or "charset" in values:
                self.remove.append((start, end))
        if tag == "script":
            if any(k in values for k in ("src", "href", "xlink:href")):
                raise ValueError("动效脚本必须内嵌在 HTML 中")
            if key in META:
                if key in self.blocks:
                    raise ValueError("HTML 动效包含重复的参数声明")
                self.script = (key, start, end)
            if key == "dogsc-motion-v1":
                self.helper = True
        if tag == "link" and values.get("rel", "").lower() not in ("icon", "apple-touch-icon"):
            raise ValueError("动效样式和字体必须内嵌在 HTML 中")
        if tag in ("img", "image"):
            for attr in ("src", "href", "xlink:href"):
                url = values.get(attr, "").strip().lower()
                if url and not url.startswith(("data:image/", "#")):
                    raise ValueError("动效图片必须内嵌在 HTML 中")
        self.parameter = values.get("data-param")

    def handle_data(self, data):
        if self.parameter and self.parameter not in self.implicit:
            self.implicit[self.parameter] = data

    def handle_endtag(self, tag):
        self.parameter = None
        if tag == "script" and self.script:
            key, start, end = self.script
            self.blocks[key] = self.text[end:self._offset()]
            if key != "dogsc-camera-slot":
                self.remove.append((start, self.text.index(">", self._offset()) + 1))
            self.script = None
        if tag == "body":
            self.end = self._offset()
        if tag == "html" and self.end is None:
            self.end = self._offset()

    def cleaned(self):
        if self.script is not None:
            raise ValueError("HTML 动效脚本未闭合")
        point = self.end if self.end is not None else len(self.text)
        pieces = []
        pos = 0
        for start, end in sorted(self.remove):
            pieces.append(self.text[pos:start])
            if start < (self.end if self.end is not None else len(self.text)):
                point -= end - start
            pos = end
        pieces.append(self.text[pos:])
        text = "".join(pieces)
        return text[:point].strip(), text[point:].strip()


@dataclass(frozen=True)
class MotionDocument:
    before: str
    after: str
    duration: float
    fields: dict
    edits: dict = field(default_factory=dict)
    helper: bool = False
    camera_slot: dict | None = None

    @classmethod
    def parse(cls, source: str) -> MotionDocument:
        if not source.strip() or "\x00" in source:
            raise ValueError("HTML 动效内容无效")
        parser = _Page(source.lstrip("\ufeff"))
        parser.feed(parser.text)
        parser.close()
        body, tail = parser.cleaned()
        fields = _fields(json.loads(parser.blocks.get("dogsc-params", "{}")))
        edits = json.loads(parser.blocks.get("dogsc-element-edits", "{}"))
        if not isinstance(edits, dict) or not all(isinstance(v,dict) for v in edits.values()):
            raise ValueError("动效元素属性必须是 JSON 对象")
        return cls(body, tail, parser.duration or 3., fields or parser.implicit, edits, parser.helper,
                   _camera_slot(parser.blocks.get("dogsc-camera-slot")))

    def standalone(self, resources: Path, *, values=None, duration=None, edits=None) -> str:
        fields = _fields(self.fields | (values or {}))
        length = _duration(self.duration if duration is None else duration)
        props = self.edits | (edits or {})
        head = [
            "<!doctype html>", '<meta charset="utf-8">', POLICY_TAG,
            f'<meta name="dogsc-duration" content="{length}">',
            f'<script type="application/json" id="dogsc-params">{_json(fields)}</script>',
        ]
        if props:
            head.append(f'<script type="application/json" id="dogsc-element-edits">{_json(props)}</script>')
        body = self.before
        if MARKER in body:
            if not self.helper:
                js = (Path(resources) / "Agent" / "DogSCMotion.js").read_text("utf-8-sig")
                body = body.replace(MARKER, '<script id="dogsc-motion-v1">\n' + js + '\n</script>', 1)
            body = body.replace(MARKER, "")
        html = "\n".join([*head, body, PLAYER, self.after]).strip()
        if len(html.encode("utf-8")) > MAX_HTML_BYTES:
            raise ValueError("HTML 动效文件超过 64 MB")
        return html


# DogSC's template library is user-owned and ships empty. A new editable
# title uses the same field, split-line and local-time contracts as imports.
_TITLE = r"""
<!doctype html>
<meta name="dogsc-duration" content="3">
<script type="application/json" id="dogsc-params">{"标题":"DogSC","主色":"#1560CF"}</script>
<style>
  html,body { margin:0; width:100%; height:100%; overflow:hidden; background:transparent }
  body { display:grid; place-items:center; font:700 10vmin "Segoe UI","Microsoft YaHei UI",sans-serif }
  #title { color:var(--主色); max-width:88vw; text-align:center; white-space:pre-wrap;
           text-wrap:balance; overflow-wrap:anywhere; line-height:1.24 }
</style>
<body><div id="title" data-name="标题" data-param="标题" data-split="chars"></div>
<!--dogsc-motion-v1-->
<script>
window.dogsc = {
  seek(t) {
    const units = document.querySelectorAll('.dogsc-unit');
    const seconds = Number(document.querySelector('meta[name="dogsc-duration"]').content);
    const local = t * 3 / seconds;
    units.forEach((label,i) => {
      const stagger = i/Math.max(1, units.length-1) * .31;
      const enter = DogSCMotion.move(local,.21+stagger,.47,'detail');
      const leave = DogSCMotion.move(local,2.62+.4*stagger,.47,'detail');
      label.style.opacity = String(enter * (1-leave));
      label.style.transform = 'translateY('+((1-enter)*54-leave*42)+'%)';
    });
  }
};
</script>
</body>
"""


def title_document(title: str, english=False) -> MotionDocument:
    source = _TITLE.replace("标题", "Title").replace("主色", "Color") if english else _TITLE
    doc = MotionDocument.parse(source)
    doc.fields["Title" if english else "标题"] = title
    return doc
