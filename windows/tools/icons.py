"""Package DogSC's own v0.4.3 SwiftUI drawings from the verified Mac audits.

The audit harness calls the unmodified Swift Path methods. This importer does
not infer any curves, resolve system glyphs or rasterize a drawing. Transparent
black templates are reduced losslessly to their alpha plane. Colour records
retain their original PNG bytes. Run with --check for read-only verification.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import zlib

from PySide6.QtGui import QImage

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / ".build/audit/runs"
TARGET = ROOT / "studio/glyphs.json"
REVISION = "f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
GLYPH_RUN = "52558767573"
CONTROL_RUN = "52560612764"
SIGNATURE_RUN = "52561839633"
PROVIDER_RUN = "52562280585"
INDICATOR_RUN = "52565052527"
DISABLED_RUN = "52576739295"
POINTS = {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0}


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_manifest(folder, files):
    manifest = (folder / "manifest.json").read_bytes()
    meta = json.loads(manifest)
    check(meta["revision"] == REVISION, "Wrong DogSC source revision")
    check(files <= meta["sha256"].keys(), f"Missing outputs in {folder}")
    for name, digest in meta["sha256"].items():
        path = (folder / name).resolve()
        check(path.is_relative_to(folder.resolve()), "Unexpected evidence path")
        check(sha(path.read_bytes()) == digest, f"Corrupt source evidence {name}")
    source = ROOT.parent / "dogsc/Sources/DogSCApp"
    if source.is_dir():
        for name, digest in meta["files"].items():
            path = (source / name).resolve()
            check(path.is_relative_to(source.resolve()), "Unexpected Swift path")
            check(sha(path.read_bytes().replace(b"\r\n", b"\n")) == digest, f"Changed source {name}")
    return dict(run=folder.parent.parent.name, revision=REVISION, manifestSHA256=sha(manifest),
                files=meta["files"], spans=meta["spans"],
                outputs={key: meta["sha256"][key] for key in sorted(files)})


def geometry(record):
    # Keep all commands including coincident controls. An empty SwiftUI layer
    # stays empty. CGRect.null artifacts live only in the audit diagnostics.
    for layer in record["layers"]:
        layer.pop("bridgeForEmptySource", None)
        empty = layer.get("beforeTransformIsEmpty", layer["sourceIsEmpty"])
        check(empty == (not layer["commands"]), "Unexpected empty path")
        check(len(layer["transform"]) == 6 and all(map(math.isfinite, layer["transform"])), "Invalid transform")
        check(0 <= layer["opacity"] <= 1, "Invalid opacity")
        for verb, *values in layer["commands"]:
            check(POINTS[verb] == len(values) and all(map(math.isfinite, values)), record["name"])
    return record


def load_images(data, folder, art, samples):
    for row in data["references"]:
        raw = (folder / row["file"]).read_bytes()
        factor = row["scale"]
        size = row["width"] // factor
        name = row["name"]
        key = f"{name}/{size}/{factor}"
        check(factor in (1, 2) and row["width"] == size * factor, key)
        if name.startswith(("dog", "radio.", "take.")):
            image = QImage.fromData(raw)
            check(not image.isNull() and image.width() == row["width"] and image.height() == row["height"], key)
            art[key] = base64.b64encode(raw).decode("ascii")
        else:
            template(key, raw, samples)


def template(key, raw, samples, repeats=None):
    name, side, factor = key.split("/")
    w = int(side) * int(factor)
    h = w * (2 if name.startswith("recorder.arrows") else 1)
    image = QImage.fromData(raw).convertToFormat(QImage.Format.Format_RGBA8888)
    check(image.width() == w and image.height() == h and image.bytesPerLine() == 4 * w, key)
    rgba = bytes(image.constBits())
    check(not any(rgba[0::4]) and not any(rgba[1::4]) and not any(rgba[2::4]), f"Coloured template {key}")
    alpha = rgba[3::4]
    check(any(alpha), f"Empty template {key}")
    if key in samples:
        if samples[key] != alpha:
            check(repeats is not None, f"Conflicting standalone original references {key}")
            # Preserve the primary, standalone reference. A second original
            # renderer pass may have a slightly different antialiasing edge.
            delta = [abs(a-b) for a, b in zip(samples[key], alpha) if a != b]
            repeats[key] = dict(changedPixels=len(delta), maximumAlphaDelta=max(delta),
                                selected="standalone", alternative="native.json")
        return
    samples[key] = alpha


def indicator_assets(folder, art):
    assets = {"playhead":(14,19), "arc":(20,20)}
    assets.update({f"indicator.{phase}":(24,24) for phase in ("live","paused","preparing","finishing")})
    assets.update({f"dial.{n}.{s}":(36,36) for n in (3,5) for s in range(1,n+1)})
    files = {f"{name}.{scheme}.{factor}x.png" for name in assets
             for scheme in ("light","dark") for factor in (1,2)}
    origin = verify_manifest(folder, files | {"indicators.json"})
    commands = json.loads((folder / "indicators.json").read_bytes())
    check(set(commands)=={"arc","playhead"}, "Unexpected indicator path set")
    for name, paths in commands.items():
        for verb, *points in paths:
            check(POINTS[verb] == len(points) and all(map(math.isfinite,points)), name)
    origin["paths"] = commands
    animations = {}
    for scheme in ("light","dark"):
        for name, (w,h) in assets.items():
            for factor in (1,2):
                raw = (folder/f"{name}.{scheme}.{factor}x.png").read_bytes()
                image = QImage.fromData(raw)
                check((image.width(),image.height()) == (w*factor,h*factor), name)
                art[f"{name}.{scheme}/{w}/{factor}"] = base64.b64encode(raw).decode("ascii")
        for name, side, limit in (("pulse",26,16),("count.3",36,90),("count.5",36,150)):
            key = f"{name}.{scheme}"
            times = json.loads((folder/f"{key}.timestamps.json").read_bytes())
            check(len(times)==limit and times==sorted(times) and all(map(math.isfinite,times)),key)
            frames, distinct = {}, {}
            for i in range(limit):
                for factor in (1,2):
                    raw = (folder/f"{key}.{i}.{factor}x.png").read_bytes()
                    image = QImage.fromData(raw)
                    check(image.width()==image.height()==side*factor, key)
                    distinct.setdefault(factor,set()).add(sha(bytes(image.constBits())))
                    frames[f"{key}.{i}/{side}/{factor}"] = base64.b64encode(raw).decode("ascii")
            # Reduced Motion recordings are stills. Do not represent them
            # as live animation frames.
            if all(len(items) > (1 if side==26 else limit//30) for items in distinct.values()):
                animations[key] = times
                art.update(frames)
    origin["frames"] = animations
    return origin


def assemble(glyphs, controls, signature, providers, indicators,
             take_disabled=RUNS / DISABLED_RUN / "dogsc-native/take-disabled"):
    primary = verify_manifest(glyphs, {"paths.json", "checks.tsv"})
    secondary = verify_manifest(controls, {"controls.json", "native.json"})
    vectors, samples, art = {}, {}, {}
    clocks = indicator_assets(indicators, art)
    names = {"codex", "claude", "gemini"}
    files = {f"provider.{name}.{scheme}.{scale}x.png"
             for name in names for scheme in ("light", "dark") for scale in (1, 2)}
    logos = verify_manifest(providers, files | {"providers.json"})
    logos["paths"] = json.loads((providers / "providers.json").read_bytes())
    check(logos["paths"].keys() == names, "Provider set")
    for name, path in logos["paths"].items():
        check(bool(path), name)
        for verb, *points in path:
            check(POINTS[verb] == len(points) and all(map(math.isfinite, points)), name)
    for file in sorted(files):
        name, suffix, _ = file.rsplit(".", 2)
        factor = int(suffix[0])
        raw = (providers / file).read_bytes()
        image = QImage.fromData(raw)
        check(image.width() == image.height() == 28 * factor, file)
        art[f"{name}/28/{factor}"] = base64.b64encode(raw).decode("ascii")
    signs = verify_manifest(signature, {f"DogSignature-{n}-{k}x.png" for n in (25, 48) for k in (1, 2)})
    for size, w, h in [(25, 76, 29), (48, 144, 56)]:
        for scale in (1, 2):
            raw = (signature / f"DogSignature-{size}-{scale}x.png").read_bytes()
            image = QImage.fromData(raw)
            check((image.width(), image.height()) == (w * scale, h * scale), "Brand image dimensions")
            art[f"dogSignature/{size}/{scale}"] = base64.b64encode(raw).decode("ascii")
    data = json.loads((glyphs / "paths.json").read_bytes())
    extra = json.loads((controls / "controls.json").read_bytes())
    disabled = verify_manifest(take_disabled, {"controls.json"} | {
        f"{factor}x/take.disabled.{scheme}.png" for factor in (1,2) for scheme in ("dark","light")})
    camera = json.loads((take_disabled / "controls.json").read_bytes())
    check(len(camera["references"]) == 4 and all(
        r["width"] == r["height"] == 38 * r["scale"] for r in camera["references"]), "Disabled take key")
    for group, folder in [(data, glyphs), (extra, controls), (camera, take_disabled)]:
        for row in group["glyphs"]:
            key = row["name"]
            row = geometry(row)
            check(key not in vectors or vectors[key] == row, f"Conflicting original paths for {key}")
            vectors[key] = row
        load_images(group, folder, art, samples)
    families = Counter(v["family"] for v in vectors.values())
    check(families == {"AppLineIcon": 142, "TimelineGlyph": 40, "RecorderGlyph": 24,
                       "DogArtwork": 1, "SkyDaylight": 101, "EditorShelfSymbol": 404,
                       "WindowMark": 3, "RecorderTakePlate": 2}, f"Missing families: {families}")
    check(len(data["aliases"]) == 202 and set(data["aliases"].values()) <= vectors.keys(), "Alias set")
    templates = json.loads((controls / "native.json").read_bytes())
    check(len(templates) == 6704, "Incomplete original template set")
    repeats = {}
    for key, content in templates.items():
        check(key.split("/")[0] in vectors, key)
        template(key, base64.b64decode(content, validate=True), samples, repeats)
    secondary["repeatDifferences"] = repeats
    masks = {key: base64.b64encode(zlib.compress(raw, level=9)).decode("ascii") for key, raw in samples.items()}
    return {"version": 2, "source": {"glyphs": primary, "controls": secondary, "signature": signs,
                                     "providers": logos, "indicators": clocks, "takeDisabled": disabled},
            "symbols": data["aliases"], "vectors": vectors, "alpha": masks, "png": art}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--glyphs", type=Path, default=RUNS / GLYPH_RUN / "dogsc-native/glyphs")
    parser.add_argument("--controls", type=Path, default=RUNS / CONTROL_RUN / "dogsc-native/controls")
    parser.add_argument("--signature", type=Path, default=RUNS / SIGNATURE_RUN / "dogsc-native/signature")
    parser.add_argument("--providers", type=Path, default=RUNS / PROVIDER_RUN / "dogsc-native/providers")
    parser.add_argument("--indicators", type=Path, default=RUNS / INDICATOR_RUN / "dogsc-native/indicators")
    parser.add_argument("--take-disabled", type=Path, default=RUNS / DISABLED_RUN / "dogsc-native/take-disabled")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    payload = assemble(args.glyphs, args.controls, args.signature, args.providers, args.indicators, args.take_disabled)
    if args.check:
        actual = json.loads(TARGET.read_bytes())
        for section in ("version", "source", "symbols", "vectors", "png"):
            check(actual[section] == payload[section], f"Changed section {section}")
        check(actual["alpha"].keys() == payload["alpha"].keys(), "Changed template inventory")
        for name, raw in payload["alpha"].items():
            check(zlib.decompress(base64.b64decode(raw)) ==
                  zlib.decompress(base64.b64decode(actual["alpha"][name])), name)
    else:
        content = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        TARGET.write_bytes((content + "\n").encode("utf-8"))
    print("Verified", len(payload["vectors"]), "paths and states,", len(payload["alpha"]),
          "alpha masks,", len(payload["png"]), "colour references,", len(payload["symbols"]), "aliases")


if __name__ == "__main__":
    main()
