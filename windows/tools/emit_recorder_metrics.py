"""Emit fixed settings, first-use and prompter label advances measured by DogSC v0.4.3.

Run with the existing local AX snapshots in .build/audit/runs. No live
UI or process access. A label must be a literal in both stock DogSC and
the Windows port. Never export window origins, settings, names of devices,
paths, credentials or the contents of editable fields.
"""
from __future__ import annotations

import argparse
import ast
import json
from math import ceil
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "recorder/label_metrics.py"
RUNS = ROOT / ".build/audit/runs"
PAGES = (
    *(f"52556404987/dogsc-native/settings/settings-{page}.txt"
      for page in ("general", "recording", "editor", "shortcuts", "about",
                   "permissions", "support")),
    "52558161115/dogsc-native/settings-more/settings-overview-light.txt",
    "52559626747/dogsc-native/settings-ai/settings-ai.txt",
)
LABEL = re.compile(r"(AXStaticText|AXHeading) \| ([^|\r\n]+) \[-?\d+, -?\d+, (\d+), (\d+)\]")
WINDOW = "AXWindow | cn.laogou.dogsc.settings-window | DogSC 设置 "
PORT = ("recorder/settings.py", "recorder/support.py", "studio/shortcut_sheet.py", "studio/preferences.py",
        "studio/preference_clients.py")


def literal_labels(port=PORT):
    windows = {
        node.value for path in port
        for node in ast.walk(ast.parse((ROOT / path).read_text("utf-8-sig")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    stock = ROOT.parent / "dogsc"
    literals = set()
    for source in [*stock.joinpath("Sources/DogSCApp").rglob("*.swift"),
                   stock / "Resources/en.lproj/Localizable.strings"]:
        literals.update(re.findall(r'"([^"\r\n]+)"', source.read_text("utf-8-sig")))
    if "关于 %@" in literals and "DogSC" in literals:
        literals.add("关于 DogSC")
    return windows.intersection(literals) - {"未安装", "未登录", "已连接", "未连接"}


def static_sizes(document, approved):
    inside = False
    for raw in document.splitlines():
        row = raw.lstrip()
        if row.startswith("AXWindow "):
            if inside:
                break
            inside = row.startswith(WINDOW)
        if not inside or not (match := LABEL.fullmatch(row)):
            continue
        role, text, width, height = match.groups()
        width, height = int(width), int(height)
        if (text not in approved or not 1 <= width <= 444
                or height not in (14, 15, 16, 17, 20, 23, 28)):
            continue
        # Section headings include a separate icon in the native AX box.
        if role == "AXHeading" and height not in (20,23):
            continue
        yield (text, height), width


def group_sizes(document, approved):
    """Combine only the fixed optical inset and width, never an origin."""
    origin = None
    for raw in document.splitlines():
        row = raw.lstrip()
        if row.startswith("AXWindow "):
            if origin is not None:
                break
            if row.startswith(WINDOW) and (x := re.search(r"\[(-?\d+), ", row)):
                origin = int(x[1])
        if origin is None or not (label := LABEL.fullmatch(row)):
            continue
        role, text, width, height = label.groups()
        if role != "AXHeading" or text not in approved or int(height) != 17:
            continue
        inset = int(re.search(r"\[(-?\d+), ", row)[1]) - origin - 23
        if 0 <= inset <= 6 and 24 < int(width) <= 444:
            yield text, (inset,int(width))


def _normalized(text):
    # PDF's Unicode map uses radical code points for some PingFang glyphs.
    return unicodedata.normalize("NFKC", text).translate(str.maketrans("⻨⻛", "麦风"))


def _line_metrics(line, english, top):
    if line["truncated"] or not line["region"]["same"]:
        raise ValueError("Tour text must match its unmodified native rendering")
    raw = "".join(span["label"] for span in line["spans"])
    chunks = line["words"] if english else line["spans"]
    origin = line["box"][0]
    advances = []
    pos = 0
    last = 0.
    for index, part in enumerate(chunks):
        left = part["box"][0] - origin
        if english and index:
            if raw[pos] != " " or left <= last:
                raise ValueError("Unexpected word boundary")
            advances.append((1, round(left-last, 4)))
            pos += 1
        if not raw.startswith(part["label"], pos):
            raise ValueError("Mismatched tour text range")
        # For CJK the Swift typographic bounds include the side bearings
        # absent from PDF's ink boxes. A fallback run may change the advance.
        if english:
            end = left + part["box"][2]
        elif index + 1 < len(chunks):
            end = chunks[index+1]["box"][0] - origin
        else:
            end = line["box"][2]
        if not (0 <= left < end <= 270) or not part["label"]:
            raise ValueError("Invalid advance on the stock 270 pt measure")
        advances.append((len(part["label"]), round(end-left, 4)))
        pos += len(part["label"])
        last = end
    if raw[pos:] not in ("", " "):
        raise ValueError("Unmeasured text at end of line")
    return len(raw), line["baseline"][1]-top, tuple(advances)


def tour_measurements(runs):
    approved = {_normalized(text): text for text in literal_labels(("recorder/bar.py",))}
    for run, english in (("52683795696", True), ("52683801127", False)):
        folder = runs / run / "dogsc-native/RecorderPickers/recorder-pickers"
        for step in range(1, 4):
            stem = f"tour-recorder-{step}"
            data = json.loads((folder / (stem+".json")).read_text("utf-8-sig"))
            inventory = data["textInventory"]
            if data["name"] != stem or not inventory["observedSamePNG"] or data["contentSize"][0] != 302:
                raise ValueError(f"Invalid native tour sample {stem}")
            rows = inventory["lines"]
            for copy, top, baseline in ((rows[:1], 13, 17), (rows[1:-2], 46, 12)):
                raw = "".join(span["label"] for row in copy for span in row["spans"])
                text = approved.get(_normalized(raw))
                if not text or len(text) != len(raw):
                    raise ValueError(f"Unrecognized native tour copy {stem}")
                geometry = tuple(_line_metrics(row, english, top) for row in copy)
                if any(y != baseline+i*18 for i, (_, y, _) in enumerate(geometry)):
                    raise ValueError(f"Unexpected tour baseline {stem}")
                yield text, geometry


def prompter_measurements(runs):
    # Only the empty editor's five immutable captions. No manuscript layout
    # or speech data, including the public fixture's sample script, is shipped.
    approved = {_normalized(text): text for text in literal_labels(("recorder/prompter.py",))}
    for run in ("52686893255", "52686898257"):
        folder = runs / run / "dogsc-native/RecorderCardViews/recorder-pickers"
        data = json.loads((folder / "prompter-empty.json").read_text("utf-8-sig"))
        inventory = data["textInventory"]
        if (data["name"] != "prompter-empty" or not inventory["observedSamePNG"]
                or data["config"]["source"] != "synthetic picker fixtures"):
            raise ValueError("Invalid native prompter sample")
        rows = inventory["lines"]
        if len(rows) != 8:
            raise ValueError("Unexpected prompter fields")
        for i in (0, 1, 2, 6, 7):
            line = rows[i]
            raw = "".join(span["label"] for span in line["spans"])
            text = approved.get(_normalized(raw))
            _, _, width, height = line["box"]
            if (not text or line["truncated"] or not line["region"]["same"]
                    or height != (20 if i < 2 else 15) or not 1 <= width <= 320):
                raise ValueError("Unrecognized native prompter label")
            yield (text, height), ceil(width)


def generate(runs=RUNS):
    approved = literal_labels()
    rows = {}
    groups = {}
    for name in PAGES:
        document = (runs / name).read_text("utf-8-sig")
        if WINDOW not in document:
            raise ValueError(f"Missing stock preferences window in {name}")
        for key, width in static_sizes(document, approved):
            if rows.setdefault(key, width) != width:
                raise ValueError(f"Inconsistent fixed label size for {key!r}")
        for text, geometry in group_sizes(document, approved):
            if groups.setdefault(text, geometry) != geometry:
                raise ValueError(f"Inconsistent fixed heading size for {text!r}")
    if len(rows) < 100:
        raise ValueError("Incomplete stock settings samples")
    for key, width in prompter_measurements(runs):
        if rows.setdefault(key, width) != width:
            raise ValueError(f"Inconsistent fixed label size for {key!r}")
    lines = ['"""DogSC v0.4.3 label widths from tools/emit_recorder_metrics.py."""',
             "", "# (fixed caption, one-line height) -> width in logical points",
             "WIDTHS = {"]
    for (title, height), width in sorted(rows.items(), key=lambda item: item[0][::-1]):
        lines.append(f"    ({title!r}, {height}): {width},")
    lines.extend(["}", "", "# 17 pt group heading -> (icon inset, combined width)",
                  "HEADINGS = {"])
    for title, geometry in sorted(groups.items()):
        lines.append(f"    {title!r}: {geometry!r},")
    lines.extend(["}", "", "# Caption -> lines of (length, baseline, (range length, advance) pairs)",
                  "TOUR_COPY = {"])
    for title, geometry in tour_measurements(runs):
        lines.append(f"    {title!r}: (")
        for count, baseline, segments in geometry:
            lines.append(f"        ({count}, {baseline}, (")
            for start in range(0, len(segments), 5):
                row = ", ".join(map(repr, segments[start:start+5]))
                lines.append(f"            {row},")
            lines.append("        )),")
        lines.append("    ),")
    lines.extend(["}", ""])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=RUNS)
    parser.add_argument("--check", action="store_true")
    cli = parser.parse_args()
    content = generate(cli.runs)
    if cli.check:
        if content != OUTPUT.read_text("utf-8-sig"):
            raise SystemExit("Regenerate recorder/label_metrics.py")
    else:
        OUTPUT.write_text(content, encoding="utf-8", newline="\n")
    entries = sum(row.startswith("    ") and not row.startswith("     ") and ":" in row
                  for row in content.splitlines())
    print(f"{entries} fixed text entries")
