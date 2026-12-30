"""Build the individual attribute checkboxes from the unmodified v0.4.3 fixture."""
from __future__ import annotations

from base64 import b64decode, b64encode
import hashlib
from io import BytesIO
import json
from pathlib import Path

from PIL import Image, ImageChops


ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / ".build" / "audit" / "runs"
TARGET = ROOT / "studio" / "attribute_surfaces.json"
PROBE = RUNS / "52692916659" / "dogsc-native" / "checkbox" / "compat"
PROBE_HASH = "01221fe5969fd72d11fb0ba6f3068cf9c55bc482f41627a5bae6be0d05a5b48e"
CHECKS = {
    ("light", "on"): ("52689383118", "primary-42.png", "3ba335a9d56c6946846f18e67c99765e7a7a8a1b0ac72f6de82dd3838e2a17dc"),
    ("light", "off"): ("52689383118", "none-42.png", "150d3eda7603c1920af1ba1e8c855e83b8d72f0477e0859512deae11133d2346"),
    ("dark", "on"): ("52689390026", "primary-41.png", "8734503270e21c63b4789ceb33aa8799040e81e4b206795da4cc503feddf900a"),
    ("dark", "off"): ("52689390026", "none-41.png", "260291c6a1320d757e9bed0cc3e2e7eae4a4d060982a1d014256b4f34fc0dcee"),
}


def region(source, digest, x, y, dimension):
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"Source digest mismatch for {source.name}")
    with Image.open(BytesIO(raw)) as image:
        if x < 0 or y < 0 or x + dimension > image.width or y + dimension > image.height:
            raise ValueError("Invalid checkbox bounds")
        pix = image.crop((x, y, x+dimension, y+dimension)).convert("RGB")
    buf = BytesIO()
    pix.save(buf, "PNG")
    return dict(source=source.relative_to(RUNS).as_posix(), sha256=digest,
                rect=[x, y, dimension, dimension],
                rgb_sha256=hashlib.sha256(pix.tobytes()).hexdigest(),
                png=b64encode(buf.getvalue()).decode("ascii"))


def build():
    # Top-left is the first checkbox centre minus nine points. The label starts
    # at x=839 and the official sheet itself starts at (788, 331).
    samples = {}
    for (scheme, state), (run, name, digest) in CHECKS.items():
        path = RUNS / run / "dogsc-native" / "editor-attributes" / name
        samples[f"{scheme}.{state}.up.1"] = region(path, digest, 818, 419, 18)
    # Verify the public SDK NSButton in a key window against each unmodified
    # editor state. The current SDK's standard appearance did not match.
    entries = sorted((entry for entry in json.loads((PROBE/"checkbox.json").read_text("utf8"))
                      if entry["family"]=="appkit-tint"),key=lambda entry:entry["png"])
    digest = hashlib.sha256()
    calibration = {}
    for entry in entries:
        if not entry["active"] or entry["highlighted"] != entry["pressed"]:
            raise ValueError("Inactive or unconfirmed native checkbox state")
        source=PROBE / entry["png"]
        raw=source.read_bytes()
        digest.update(raw)
        scale=entry["scale"]
        sample=region(source, hashlib.sha256(raw).hexdigest(), 3*scale, 7*scale, 18*scale)
        key=".".join(("dark" if entry["dark"] else "light", "on" if entry["checked"] else "off",
                      "down" if entry["pressed"] else "up", str(scale)))
        if key in samples:
            official=Image.open(BytesIO(b64decode(samples[key]["png"])))
            sdk=Image.open(BytesIO(b64decode(sample["png"])))
            error=ImageChops.difference(official,sdk)
            maximum=max(high for _,high in error.getextrema())
            if maximum>2:
                raise ValueError("SDK checkbox shape or colour does not match the original")
            calibration[key]=dict(sdk_source=sample["source"],max_rgb_error=maximum)
        else:
            samples[key]=sample
    if digest.hexdigest()!=PROBE_HASH or len(calibration)!=4 or len(samples)!=16:
        raise ValueError("Incomplete or unexpected native calibration set")
    return dict(version="0.4.3", samples=samples, calibration=calibration,
                origins={"up.1":"DogSC editor-attributes original sheet",
                         "down.1,up.2,down.2":"SDK NSButton, compatibility probe, key window"})


if __name__ == "__main__":
    TARGET.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf8")

