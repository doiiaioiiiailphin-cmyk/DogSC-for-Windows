"""Validate and pack the original SwiftUI controls rendered by ButtonViews.

Run with the downloaded dogsc-native and small/compat directories. The archive preserves the
original transparent PNG byte streams, with only byte-for-byte duplicates
removed. A requested hover state must be confirmed by an observed event.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "studio" / "button_surfaces.zip"
SOURCE = "f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
CONTROLS = (
    "quiet",
    "quietTile",
    "primary",
    "primaryLarge",
    "ghost",
    "toolbar",
    "toolbarWide",
    "dismiss",
    "destructive",
    "destructiveIcon",
    "slider",
    "sliderStart",
    "sliderEnd",
    "readout",
    "activeReadout",
)


def verify(name, raw):
    scale = int(name[-2])
    with Image.open(BytesIO(raw)) as image:
        if image.format != "PNG" or image.size != (200 * scale, 48 * scale) or image.mode != "RGBA":
            raise ValueError(name)
        image.load()
        if image.getpixel((0, 0))[3] or image.getpixel((image.width - 1, image.height - 1))[3]:
            raise ValueError(f"Expected a transparent panel in {name}")
        return image.tobytes()


def write(z, name, raw):
    info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    z.writestr(info, raw)


def _small_buttons(directory):
    """Only unlabelled, measured 64×18 NSButton controls with active windows."""
    probe = json.loads((directory / "probe.json").read_bytes())
    if (probe.get("name"), probe.get("launcher"), probe.get("mode")) != ("small", "open", "compat"):
        raise ValueError("Expected the foreground small-button sampler")
    records = json.loads((directory / "buttons.json").read_bytes())
    accepted = {}
    for row in records:
        if row.get("family") != "regularSquare":
            continue
        theme, state, scale = row["theme"], row["state"], row["scale"]
        if (theme not in ("light", "dark") or state not in ("idle", "disabled", "press")
                or scale not in (1, 2) or not row["active"] or row["size"] != [70, 25]
                or row["highlighted"] != (state == "press")):
            raise ValueError("Invalid small-button observation")
        filename = f"small-{theme}-regularSquare-{state}-{scale}x.png"
        source = directory / filename
        if row["file"] != filename or source.is_symlink() or not source.is_file():
            raise ValueError(filename)
        key = f"small-{theme}-{state}-{scale}x"
        raw = source.read_bytes()
        verify(key, raw)
        accepted[key] = raw
    if len(accepted) != 12:
        raise ValueError("Incomplete foreground small button imagery")
    return accepted


def pack(base, small):
    if (base / "source.txt").read_text().strip() != SOURCE or (
        base / "verified.txt"
    ).read_text().strip() != "Upstream untouched":
        raise ValueError("Unexpected source revision")
    folder = base / "ButtonViews"
    observations = json.loads((folder / "observations.json").read_bytes())
    measured = {(item["control"], item["enabled"]): item for item in observations}
    if len(measured) != len(CONTROLS) * 4:
        raise ValueError("Incomplete ButtonViews observations")
    files = {}
    seen = set()
    temporary = ARCHIVE.with_suffix(".tmp")
    with ZipFile(temporary, "w") as z:
        for style in CONTROLS:
            for theme in ("light", "dark"):
                name = f"{style}-{theme}"
                enabled = measured[name, True]
                expected = "observedSliderDrag" if style.startswith("slider") else "observedAction"
                if not enabled[expected] or measured[name, False][expected]:
                    raise ValueError(f"Unverified primary action in {name}")
                for ratio in (1, 2):
                    idle = None
                    for source, key in (
                        ("idle", "idle"),
                        ("disabled", "disabled"),
                        ("press-requested", "press"),
                        ("hover-requested", "hover"),
                        ("editing-requested", "editing"),
                    ):
                        if key == "editing" and source not in enabled["timestamps"]:
                            continue
                        path = folder / f"{name}-{source}-{ratio}x.png"
                        if path.is_symlink() or not path.is_file():
                            raise ValueError(path)
                        raw = path.read_bytes()
                        asset = f"{name}-{key}-{ratio}x"
                        rgba = verify(asset, raw)
                        if key == "idle":
                            idle = rgba
                        elif key == "hover" and (not enabled["observedHover"] or idle == rgba):
                            continue
                        elif key == "press" and idle == rgba:
                            raise ValueError(f"No visible press state in {name}")
                        digest = sha256(raw).hexdigest()
                        if digest not in seen:
                            write(z, digest, raw)
                            seen.add(digest)
                        files[asset] = digest
        for key, raw in _small_buttons(small).items():
            digest = sha256(raw).hexdigest()
            if digest not in seen:
                write(z, digest, raw)
                seen.add(digest)
            files[key] = digest
        index = {"source": SOURCE, "run": base.parent.name, "files": files,
                 "small": {"run": small.parents[2].name, "mode": "compat", "family": "regularSquare"}}
        write(z, "index.json", json.dumps(index, sort_keys=True, separators=(",", ":")).encode())
    check(temporary)
    temporary.replace(ARCHIVE)


def check(path):
    with ZipFile(path) as z:
        index = json.loads(z.read("index.json"))
        if index["source"] != SOURCE:
            raise ValueError("Unexpected source revision")
        files = index["files"]
        for style in (*CONTROLS, "small"):
            for theme in ("light", "dark"):
                for key in ("idle", "press", "disabled"):
                    for ratio in (1, 2):
                        if f"{style}-{theme}-{key}-{ratio}x" not in files:
                            raise ValueError(f"Missing {style}-{theme}-{key}-{ratio}x")
        for name, digest in files.items():
            raw = z.read(digest)
            if sha256(raw).hexdigest() != digest:
                raise ValueError(name)
            verify(name, raw)
        print(
            "Run",
            index["run"],
            "states",
            len(files),
            "unique",
            len(z.namelist()) - 1,
            "bytes",
            path.stat().st_size,
        )
        print("Observed hover images", sum("-hover-" in k for k in files))


if __name__ == "__main__":
    if len(sys.argv) == 3:
        pack(Path(sys.argv[1]), Path(sys.argv[2]))
    elif len(sys.argv) == 1 or sys.argv[1:] == ["--check"]:
        check(ARCHIVE)
    else:
        raise SystemExit("Use --check or provide paths to dogsc-native and small/compat")
