"""Verify the 40 original SettingsViews illustration assets and copy unchanged."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from io import BytesIO

from PIL import Image

ASSETS = Path(__file__).resolve().parents[1] / "recorder" / "viewfinder"


def plates():
    states = {f"choice-{mode}-{flag}": 52 for mode in ("system","light","dark")
              for flag in ("off","on")}
    states["ring"] = 52
    states.update({f"wash-{event}": 73 for event in ("idle","hover","press")})
    for name, height in states.items():
        for scheme in ("light","dark"):
            for scale in (1,2):
                key = f"{name}-{scheme}-{scale}x.png"
                yield key, dict(file=key, name=name, scheme=scheme, scale=scale, size=[82,height])


def originals(folder: Path):
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    expected = dict(plates())
    if len(manifest)!=len(expected) or {row["file"] for row in manifest}!=expected.keys():
        raise ValueError("Missing, repeated or unexpected SettingsViews assets")
    result = {}
    for item in manifest:
        name = item["file"]
        digest = item.pop("sha256")
        if item!=expected[name]:
            raise ValueError(f"Unexpected metadata for {name}")
        data = (folder / name).read_bytes()
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError(f"Incorrect PNG hash for {name}")
        with Image.open(BytesIO(data)) as image:
            if (image.format!="PNG" or image.mode!="RGBA"
                    or image.size!=tuple(x*item["scale"] for x in item["size"])):
                raise ValueError(f"Incorrect PNG size, type or mode for {name}")
            image.load()
            lo, hi = image.getextrema()[3]
            if lo!=0 or (hi==0)!=(item["name"]=="wash-idle"):
                raise ValueError(f"Incorrect transparency in {name}")
        result["appearance-"+name] = data
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    raw = originals(args.folder)
    for name, data in raw.items():
        path = ASSETS / name
        if not args.check:
            path.write_bytes(data)
        if data!=path.read_bytes():
            raise SystemExit(f"Modified asset {name}")
    print(f"{len(raw)} original AppearanceChoices assets verified")
