"""Opt-in public media imports for the editor's MCP bridge.

No redirects, credentials, proxy environment or local addresses. Name and
metadata supplied by the client never determine a destination path.
"""

from __future__ import annotations
import hashlib
import http.client
import io
import ipaddress
import re
import socket
import ssl
from urllib.parse import urlsplit
from pathlib import Path

from engine.output import destination

IMAGE_LIMIT = 24 * 1024 * 1024
SOUND_LIMIT = 64 * 1024 * 1024


def endpoint(url):
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 33 for c in url) or "\\" in url:
        raise ValueError("无效的素材地址。")
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or target.password is not None
        or target.port not in (None, 443)
        or "%" in target.hostname
    ):
        raise ValueError("素材地址必须是 HTTPS。")
    return target


def read_https(url, limit, cancel):
    target = endpoint(url)
    hostname = target.hostname.encode("idna").decode("ascii")
    ips = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, addr in ips:
        ip = ipaddress.ip_address(addr[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback:
            raise ValueError("仅支持公开素材地址。")
    path = (target.path or "/") + ("?" + target.query if target.query else "")
    result = bytearray()
    context = ssl.create_default_context()
    for family, kind, protocol, _, addr in ips:
        if cancel():
            raise InterruptedError()
        conn = http.client.HTTPSConnection(hostname, 443, timeout=12, context=context)
        try:
            with socket.socket(family, kind, protocol) as raw:
                raw.settimeout(12)
                try:
                    raw.connect(addr)
                except OSError:
                    continue
                conn.sock = context.wrap_socket(raw, server_hostname=hostname)
                conn.request("GET", path, headers={"User-Agent": "DogSC/0.4.3", "Connection": "close"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise ValueError(f"HTTP {response.status}")
                    if response.length and response.length > limit:
                        raise ValueError("素材文件过大。")
                    while part := response.read(65536):
                        if cancel():
                            raise InterruptedError()
                        if len(result) + len(part) > limit:
                            raise ValueError("素材文件过大。")
                        result.extend(part)
                    return bytes(result)
        finally:
            conn.close()
    raise ConnectionError("无法连接到素材来源。")


def _image(data):
    if data.strip().startswith((b"<svg", b"<?xml")):
        from PySide6.QtCore import QByteArray, QIODevice, QBuffer, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer

        # The renderer may only see self-contained drawing commands.
        if re.search(
            rb"<!|(?:href|src)\s*=|url\s*\(|@|<\s*(?:script|image|foreignObject|style|animate|use)\b",
            data,
            re.I,
        ):
            raise ValueError("只接受独立 SVG。")
        svg = QSvgRenderer(QByteArray(data))
        size = svg.defaultSize()
        if (
            not svg.isValid()
            or size.isEmpty()
            or max(size.width(), size.height()) > 8192
            or size.width() * size.height() > 24_000_000
        ):
            raise ValueError("无效的 SVG。")
        image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            svg.render(painter)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise ValueError("SVG 转换失败。")
        return ".png", bytes(buffer.data())
    from PIL import Image

    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > 40_000_000 or image.width > 16384 or image.height > 16384:
            raise ValueError("图片尺寸过大。")
        suffix = {"JPEG": ".jpg", "WEBP": ".webp", "PNG": ".png"}[image.format]
        image.load()
        return suffix, data


def _effect(data):
    import av

    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        suffix, fmt = ".wav", "wav"
    elif data.startswith(b"OggS"):
        suffix, fmt = ".ogg", "ogg"
    elif data.startswith(b"fLaC"):
        suffix, fmt = ".flac", "flac"
    elif data.startswith(b"ID3") or len(data) > 2 and data[0] == 255 and (data[1] & 224) == 224:
        suffix, fmt = ".mp3", "mp3"
    elif data[4:8] == b"ftyp":
        suffix, fmt = ".m4a", "mov"
    else:
        raise ValueError("无法读取音效。")
    with av.open(io.BytesIO(data), format=fmt, options={"protocol_whitelist": "pipe"}) as media:
        if (
            not media.streams.audio
            or media.streams.video
            or not media.duration
            or media.duration > 60 * av.time_base
            or not next(media.decode(audio=0), None)
        ):
            raise ValueError("仅支持 60 秒内的音效。")
    return suffix, data


def import_public_asset(name, params, folder, cancel):
    image = name == "image_download"
    endpoint(params["sourceURL"])
    credit = {k: params[k] for k in ("url", "sourceURL", "name") if k in params}
    if not image:
        license = endpoint(params["licenseURL"])
        if license.hostname not in ("creativecommons.org", "www.creativecommons.org") or not re.fullmatch(
            r"/publicdomain/zero/1\.0(?:/(?:deed(?:\.[A-Za-z_-]+)?|legalcode(?:\.[A-Za-z_-]+)?)?)?/?",
            license.path,
        ):
            raise ValueError("仅支持 CC0 音效。")
        credit["licenseURL"] = params["licenseURL"]
    data = read_https(params["url"], IMAGE_LIMIT if image else SOUND_LIMIT, cancel)
    suffix, content = (_image if image else _effect)(data)
    digest = hashlib.sha256(content).hexdigest()
    path = Path(folder) / (digest + suffix)
    if not path.exists():
        with destination(path, cancel) as tmp:
            tmp.write_bytes(content)
    else:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise OSError("素材校验失败。")
    return path, credit
