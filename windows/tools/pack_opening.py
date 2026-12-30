"""Losslessly repack approved Mac CARenderer frames and isolated native layers.

Usage: python tools/pack_opening.py INPUT.json --output recorder/opening
The existing destination may contain only an earlier theme; never overwrite a
take. Requires NumPy and an installed BSD-licensed x64 Zstandard library.
"""
from __future__ import annotations

import argparse
import ctypes
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import shutil
import zlib

import numpy as np


COMMIT = "f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
WIDTH, HEIGHT, FPS, COUNT = 1920, 1080, 60, 215
PINNED_DLL = "b13d4f30b93c96823473d742dda0075f7334cba03a40c33d8a7dc282e37b1500"
PINNED_LICENSE = "7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8"


def check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest(path: Path) -> str:
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Encoder:
    """Verify every compressed block before writing it."""

    def __init__(self, prefix: Path, folder: Path, destination):
        for origin, target, expected in (
            (prefix / "bin/libzstd.dll", folder / "libzstd.dll", PINNED_DLL),
            (prefix / "share/licenses/zstd/LICENSE", folder / "Zstandard-LICENSE.txt", PINNED_LICENSE),
        ):
            check(digest(origin) == expected, f"Unexpected distribution file: {origin.name}")
            if not target.exists():
                with origin.open("rb") as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
            check(digest(target) == expected, target.name)
        library = ctypes.CDLL(str((folder / "libzstd.dll").resolve()))
        self.compress = library.ZSTD_compress
        self.decompress = library.ZSTD_decompress
        pointer, size = ctypes.c_void_p, ctypes.c_size_t
        self.compress.argtypes = [pointer, size, pointer, size, ctypes.c_int]
        self.compress.restype = size
        self.decompress.argtypes = [pointer, size, pointer, size]
        self.decompress.restype = size
        self.data = np.empty(WIDTH * HEIGHT * 4 + 128 * 1024, np.uint8)
        self.probe = np.empty(WIDTH * HEIGHT * 4, np.uint8)
        self.destination = destination
        self.total = {}

    def put(self, key: str, raw: np.ndarray, level: int) -> list[int]:
        check(raw.dtype == np.uint8 and raw.flags.c_contiguous, "Byte layout changed")
        length = raw.nbytes
        size = self.compress(self.data.ctypes.data, self.data.size, raw.ctypes.data, length, level)
        check(0 < size <= self.data.size, "Compression failed")
        result = self.decompress(self.probe.ctypes.data, self.probe.size, self.data.ctypes.data, size)
        check(result == length and np.array_equal(self.probe[:length], raw.reshape(-1)), "Lossless check failed")
        offset = self.destination.tell()
        self.destination.write(memoryview(self.data)[:size])
        self.total[key] = self.total.get(key, 0) + size
        return [offset, size]


def source_frames(source: Path, doc: dict):
    payload = source.with_suffix(".frames")
    check(doc["payload"] == payload.name and doc["bytes"] == payload.stat().st_size, "Unexpected frame stream")
    previous = None
    with payload.open("rb") as stream:
        for i, entry in enumerate(doc["frames"]):
            check((entry["pts"], entry["timescale"], entry["width"], entry["height"]) == (i, FPS, WIDTH, HEIGHT),
                  f"Bad timestamp or size at {i}")
            stream.seek(entry["offset"])
            block = stream.read(entry["length"])
            encoding = entry["encoding"]
            check(encoding in ("deflate", "xor-deflate"), "Unexpected CARenderer encoding")
            pixels = np.frombuffer(zlib.decompress(block, -15), np.uint8).reshape(HEIGHT, WIDTH, 4)
            if encoding == "xor-deflate":
                check(previous is not None, "Missing initial frame")
                pixels = np.bitwise_xor(previous, pixels)
            check(sha256(pixels).hexdigest() == entry["sha256"], f"Wrong frame digest: {i}")
            previous = pixels
            yield pixels


def source_layer(stream, entry: dict, index: int):
    check(entry["pts"] == index and entry["timescale"] == FPS, "Layer timing mismatch")
    x, y, w, h = entry["box"]
    check(0 <= x <= x + w <= WIDTH and 0 <= y <= y + h <= HEIGHT, "Invalid layer box")
    if not (w and h):
        check(entry["length"] == 0, "Unexpected hidden layer data")
        return None
    stream.seek(entry["offset"])
    raw = zlib.decompress(stream.read(entry["length"]))
    check(sha256(raw).hexdigest() == entry["sha256"], f"Wrong layer digest: {index}")
    return np.frombuffer(raw, np.uint8).reshape(h, w, 4)


def calibration(layers: dict, index: int, first: int) -> list[float]:
    """Measure layout response directly from two native destination fixtures.

    The two displaced eye samples measure the X and Y window response. The
    native opaque silhouette measures the size response. No easing curves,
    paths or extra times are introduced on Windows.
    """
    normal = layers["eye"]
    shifted = layers["shiftedEye"]
    here = normal["frames"][index]["alphaMoments"]
    other = shifted["frames"][index]["alphaMoments"]
    goal = normal["goal"]
    shift = shifted["goal"]
    weights = [np.clip((other[k] - here[k]) / (shift[k] - goal[k]), 0, 1) for k in (0, 1)]
    if max(weights) < 1.e-6:
        return [0, 0, 0, 0, 0]
    if min(weights) > 1 - 1.e-6:
        return [1, 1, 1, *goal]
    area = layers["assembly"]["frames"]
    # The original artwork and its shadow scale together after the shine
    # ends. Summing their actual alpha coverage preserves subpixel movement.
    start = sqrt(area[first]["alphaMoments"][2])
    end = sqrt(area[-1]["alphaMoments"][2])
    now = sqrt(area[index]["alphaMoments"][2])
    ratio = max(end, min(start, now)) / end
    weight = float(np.clip((start - now) / (start - end) / ratio, 0, 1))
    final_eye = normal["frames"][-1]["alphaMoments"]
    pivot = [here[k] - ratio * (final_eye[k] - goal[k]) for k in (0, 1)]
    return [round(float(v), 8) for v in (*weights, weight, *pivot)]


def reference_pose(layers: dict) -> int:
    normal, shifted = (layers[name]["frames"] for name in ("eye", "shiftedEye"))
    first = next(i for i, (a, b) in enumerate(zip(normal, shifted))
                 if abs(a["alphaMoments"][0] - b["alphaMoments"][0]) > .01)
    check(first > 1 and first < COUNT - 1, "Invalid destination timing")
    return first - 1


def package_full(encoder: Encoder, source: Path, doc: dict, level: int):
    check(doc["renderer"] == "CARenderer-Metal" and doc["origin"] == "source-slice-offscreen", "Wrong source")
    check(doc["frameCount"] == COUNT and len(doc["frames"]) == COUNT and doc["seconds"] == 3.58, "Bad timing")
    frames = []
    previous = None
    for i, pixels in enumerate(source_frames(source, doc)):
        # Four adjacent samples of one channel form a little-endian word.
        # Modulo-2**32 differences permit one vectorized addition at playback.
        samples = pixels.transpose(2, 0, 1).copy()
        key = i % 30 == 0
        if not key and doc["frames"][i]["sha256"] == doc["frames"][i - 1]["sha256"]:
            entry = []
        else:
            block = samples if key else (samples.view("<u4") - previous.view("<u4")).view(np.uint8)
            entry = encoder.put("full", block, level)
        previous = samples
        frames.append(entry)
    return {"frames": frames, "width": WIDTH, "height": HEIGHT, "keyInterval": 30, "fps": FPS,
            "delta": "le32",
            "durationNs": round(doc["seconds"] * 10**9), "goal": doc["goal"], "card": doc["welcome"],
            "side": doc["landingSide"], "renderer": doc["renderer"]}


def package_layers(encoder: Encoder, source: Path, doc: dict, level: int):
    payload = source.with_suffix(".layers")
    check(doc["payload"] == payload.name and doc["bytes"] == payload.stat().st_size, "Unexpected layers stream")
    layers = doc["layers"]
    first = reference_pose(layers)
    frames, cache = [], {}
    with payload.open("rb") as stream:
        for i in range(COUNT):
            row = {"calibration": calibration(layers, i, first)}
            for key in ("base", "assembly", "wordmark"):
                entry = layers[key]["frames"][i]
                array = source_layer(stream, entry, i)
                if array is not None:
                    identity = (key, entry["sha256"])
                    if identity not in cache:
                        # Repeated static poses need only a single compressed copy.
                        if key == "base":
                            array = array.transpose(2, 0, 1).copy()
                        cache[identity] = encoder.put(key, array, level)
                    row[key] = entry["box"] + cache[identity]
            frames.append(row)
    return {"frames": frames, "goal": layers["assembly"]["goal"], "firstDisplacement": first + 1}


def package(source: Path, folder: Path, prefix: Path, level: int):
    doc = json.loads(source.read_text(encoding="utf8"))
    theme = doc["theme"]
    check(theme in ("light", "dark") and doc["provenance"]["commit"] == COMMIT, "Unapproved source")
    check(doc["format"] == "BGRA8-premultiplied-sRGB" and doc["rowOrder"] == "top-first", "Wrong pixel format")
    folder.mkdir(exist_ok=True, parents=True)
    layers = "layers" in doc
    stem = theme + ("-layers" if layers else "")
    binary = folder / (stem + ".zst")
    index = folder / (stem + ".json")
    check(not binary.exists() and not index.exists(), f"Refusing to replace {stem}")
    with binary.open("xb") as stream:
        try:
            encoder = Encoder(prefix, folder, stream)
            build = package_layers if layers else package_full
            contents = build(encoder, source, doc, level)
            contents.update(version=1, theme=theme, bytes=stream.tell(), format=doc["format"],
                            upstream=COMMIT, manifestSHA256=digest(source), source=doc["provenance"],
                            run=next((part for part in reversed(source.parts) if part.isdigit()), None))
        except BaseException:
            stream.close()
            binary.unlink(missing_ok=True)
            raise
    contents["sha256"] = digest(binary)
    with index.open("x", encoding="utf8") as output:
        json.dump(contents, output, sort_keys=True, separators=(",", ":"))
    print(json.dumps({"file": binary.name, "sizes": encoder.total, "bytes": contents["bytes"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prefix", type=Path, default=Path("C:/msys64/mingw64"))
    parser.add_argument("--level", type=int, default=15)
    args = parser.parse_args()
    for source in args.sources:
        package(source, args.output, args.prefix, args.level)


if __name__ == "__main__":
    main()
