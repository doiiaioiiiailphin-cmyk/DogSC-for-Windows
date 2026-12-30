"""Project-local, size-bounded replacements for MotionElementImages.keep.

WebEngine can display PNG/JPEG/WebP/GIF/SVG as supplied. Convert TIFF and
HEIC through a local decoder to a lossless PNG for the isolated HTML page.
"""
from __future__ import annotations

import base64
import re
from xml.etree import ElementTree as ET

from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageReader

EXTENSIONS = (".png",".jpg",".jpeg",".heic",".gif",".webp",".tiff",".svg")
MAX_BYTES = 16<<20
MAX_PIXELS = 20_000_000
MIME = {"svg":"svg+xml"}

# Static vector artwork only. Reject active or outward references before handing
# untrusted SVG to a decoder or allowing it into the isolated browser.
_SVG_ELEMENTS = frozenset((
    "svg g title desc defs symbol use path rect circle ellipse line polyline polygon "
    "lineargradient radialgradient stop clippath mask pattern marker text textpath tspan "
    "filter feblend fecolormatrix fecomponenttransfer fecomposite feconvolvematrix "
    "fediffuselighting fedisplacementmap fedistantlight fedropshadow feflood fefunca "
    "fefuncb fefuncg fefuncr fegaussianblur femerge femergenode femorphology feoffset "
    "fepointlight fespecularlighting fespotlight fetile feturbulence style"
).split())
_LOCAL_URL = re.compile(r"""url\(\s*(['"]?)#[\w.:-]+\1\s*\)""",re.I)


def _safe_style(value):
    value = _LOCAL_URL.sub("",value).casefold()
    return not any(part in value for part in ("url(","@","\\","/*","javascript:","data:","//"))


def _svg(data):
    if len(data)>MAX_BYTES or b"\0" in data:
        return False
    try:
        text = data.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)|<\?(?!xml\s)",text,re.I):
            return False
        root = ET.fromstring(text)
        if root.tag.rsplit("}",1)[-1]!="svg":
            return False
        for i,node in enumerate(root.iter()):
            kind = node.tag.rsplit("}",1)[-1].lower()
            if i>50000 or kind not in _SVG_ELEMENTS:
                return False
            if kind=="style" and not _safe_style(node.text or ""):
                return False
            for name,value in node.attrib.items():
                key = name.rsplit("}",1)[-1].lower()
                if key.startswith("on") or key in ("src","base","srcset"):
                    return False
                if key=="href" and not re.fullmatch(r"#[\w.:-]+",value):
                    return False
                if not _safe_style(value):
                    return False
        return True
    except (ET.ParseError,ValueError,LookupError,RecursionError):
        return False


def _format(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a",b"GIF89a")):
        return "gif"
    if len(data)>=8 and data.startswith((b"II*\0",b"MM\0*")):
        return "tiff"
    if data[:4]==b"RIFF" and data[8:12]==b"WEBP":
        return "webp"
    if data[4:8]==b"ftyp" and data[8:12] in (b"heic",b"heix",b"mif1"):
        return "heic"
    if data[:512].lstrip(b"\xef\xbb\xbf \n\r\t").startswith(b"<") and _svg(data):
        return "svg"
    return None


def _decode(data, fmt):
    if fmt=="heic":
        from engine.heif import decode_heic
        return decode_heic(data,max_pixels=MAX_PIXELS)
    buf = QBuffer()
    buf.setData(QByteArray(data))
    if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
        return QImage()
    reader = QImageReader(buf,fmt.encode("ascii"))
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isEmpty() or not 0<size.width()*size.height()<=MAX_PIXELS:
        return QImage()
    return reader.read()


def normalize(data):
    if not data or len(data)>MAX_BYTES:
        return None
    fmt = _format(data)
    if not fmt:
        return None
    image = _decode(data,fmt)
    if image.isNull():
        return None
    if fmt in ("heic","tiff"):
        result = QBuffer()
        if not result.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(result,"PNG"):
            return None
        data,fmt = bytes(result.data()),"png"
        if len(data)>MAX_BYTES:
            return None
    return fmt,data


def uri(fmt, data):
    return "data:image/"+MIME.get(fmt,fmt)+";base64,"+base64.b64encode(data).decode("ascii")
