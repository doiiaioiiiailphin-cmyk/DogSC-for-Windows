"""Plain-text subtitle interchange; times always refer to the edited timeline."""

from __future__ import annotations
import re
from pathlib import Path
from .document import uid

TC = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
CUE = re.compile(r"^\s*" + TC + r"\s*-->\s*" + TC + r"(?:\s.*)?$")


def parse_time(parts):
    h, m, s, ms = parts
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text, duration=float("inf")):
    s = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    subtitles = []
    for group in re.split(r"\n[ \t]*\n+", s.strip()):
        lines = group.strip().splitlines()
        for i, line in enumerate(lines):
            cue = CUE.match(line)
            if not cue:
                continue
            start, end = parse_time(cue.groups()[:4]), parse_time(cue.groups()[4:])
            end = min(duration, end)
            body = [
                re.sub(r"</?(?:[biu]|font\b[^>]*|c(?:\.[^>]+)?)>", "", x.strip(), flags=re.IGNORECASE)
                for x in lines[i + 1 :]
                if x.strip()
            ]
            if body and end > start:
                subtitles.append(
                    dict(
                        id=uid(),
                        type="subtitle",
                        start=start,
                        duration=end - start,
                        text=body[0],
                        second="\n".join(body[1:]),
                    )
                )
            break
    if not subtitles:
        raise ValueError("未找到时间范围内的有效字幕。请检查 SRT / WebVTT 时间码。")
    return sorted(subtitles, key=lambda e: e["start"])


def native_srt(text, duration):
    """The editor keeps line breaks in the primary cue. Speech tools may
    explicitly request the legacy bilingual or WebVTT reader instead."""
    from engine.native_core import subtitle_decode
    result = []
    for row in subtitle_decode(text):
        start = max(0., row["start"])
        end = min(duration, row["start"] + row["duration"])
        if start < end:
            result.append(dict(type="subtitle", id=uid(), start=start, duration=end - start,
                               text=row["text"], second=row.get("second") or ""))
    if not result:
        raise ValueError("未在 SRT 文件中解析出有效字幕。")
    return sorted(result, key=lambda row: row["start"])


def read_srt(path, duration, *, multiline=False):
    raw = Path(path).read_bytes()
    parse = native_srt if multiline and Path(path).suffix.lower() != ".vtt" else parse_srt
    for enc in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "gb18030"):
        try:
            return parse(raw.decode(enc), duration)
        except UnicodeError:
            pass
    raise ValueError("无法识别字幕文件编码，请另存为 UTF-8。")


def native_tracks(effects):
    from engine.native_core import subtitle_encode
    cues = [row for row in effects if row["type"] == "subtitle"]
    return (subtitle_encode(cues),
            subtitle_encode(cues, secondary=True) if any(row.get("second") for row in cues) else "")


def write_tracks(files):
    """Stage UTF-8 tracks before publishing either output. No partial files."""
    from PySide6.QtCore import QIODevice, QSaveFile
    staged = []
    try:
        for path, text in files:
            output = QSaveFile(str(path))
            if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(output.errorString())
            staged.append(output)
            data = text.encode("utf-8")
            if output.write(data) != len(data):
                raise OSError(output.errorString())
        for output in staged:
            if not output.commit():
                raise OSError(output.errorString())
    finally:
        for output in staged:
            if output.isOpen():
                output.cancelWriting()


def format_srt(effects, second=True):
    def tc(t):
        s, ms = divmod(round(t * 1000), 1000)
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"

    lines = []
    for cue in sorted(effects, key=lambda x: x["start"]):
        if cue["type"] != "subtitle":
            continue
        t = cue["start"]
        text = cue.get("text", "").strip()
        if second and cue.get("second", "").strip():
            text += "\n" + cue["second"].strip()
        if text.strip():
            lines.append(f"{len(lines) + 1}\n{tc(t)} --> {tc(t + cue['duration'])}\n{text.strip()}\n")
    return "\n".join(lines)
