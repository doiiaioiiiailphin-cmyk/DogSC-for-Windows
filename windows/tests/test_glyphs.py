"""Resource and pixel checks against the original offscreen Mac render passes.

    python -B -X utf8 tests/test_glyphs.py
    python -B -X utf8 tests/test_glyphs.py --measure
"""
import base64
from collections import Counter
import json
import math
import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from recorder import paint
from studio import drawing, theme

BUNDLE = theme._BUNDLE
RUNS = ROOT / ".build/audit/runs"
EVIDENCE = {key: RUNS / meta["run"] / "dogsc-native" / key for key, meta in BUNDLE["source"].items()}
EVIDENCE["takeDisabled"] = EVIDENCE["takeDisabled"].with_name("take-disabled")


def render(width, height, factor, draw):
    out = QImage(width * factor, height * factor, QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(factor)
    out.fill(Qt.GlobalColor.transparent)
    with QPainter(out) as painter:
        draw(painter)
    return out


def pixels(image):
    data = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    return np.frombuffer(bytes(data.constBits()), np.uint8).reshape(data.height(), data.width(), 4).astype(np.int16)


def monochrome(name, width, height, scale, vector=False):
    family = theme.VECTORS[name]["family"]
    rect = QRectF(0, 0, width, height)

    def draw(p):
        if vector:
            theme.vector_glyph(p, name, rect, "black")
        elif family == "RecorderGlyph":
            paint.glyph(p, name.split(".")[1], width/2, height/2, width, "black", name.endswith(".muted"))
        elif family == "SkyDaylight":
            drawing.daylight(p, rect, int(name.split(".")[-1])/100, "black")
        elif family == "EditorShelfSymbol":
            _, page, phase = name.split(".")
            drawing.shelf_symbol(p, page, rect, int(phase)/100, "black")
        else:
            theme.glyph(p, name, rect, "black")
    return render(width, height, scale, draw)


def artwork(name, w, h, scale):
    parts = name.split(".")
    dark = parts[-1] == "dark"

    def draw(p):
        if name.startswith("dogMark."):
            drawing.dog_mark(p, QRectF(0, 0, w, h), dark)
        elif name.startswith("dogPortrait."):
            paint.welcome_portrait(p, 0, 0, w, dark)
        elif name.startswith("dogShadow."):
            paint.portrait(p, w/2, h/2, 320, shadow=.30 if dark else .13, shine=(0, 0, parts[1] == "true"))
        elif name == "dogIntro":
            paint.portrait(p, w/2, h/2, w, eye=0)
        elif name.startswith("take."):
            paint.take_key(p, w/2, h/2, parts[1] == "stop", parts[1] == "preview", parts[2] == "true", dark,
                           disabled=parts[1]=="disabled")
        elif name.startswith("radio."):
            paint.glyph(p, "radio-on" if parts[1] == "true" else "radio", w/2, h/2, w, "#F4F6F9" if dark else "#181C24")
        else:
            raise ValueError(name)
    return render(w, h, scale, draw)


def measure():
    """Count exact premultiplied RGBA matches by family, size and scale."""
    metrics, failures = {}, {}

    def score(category, name, scale, ref, out):
        if ref.isNull() or out.isNull() or ref.size() != out.size():
            raise AssertionError(f"Wrong image dimensions for {name}")
        delta = np.abs(pixels(ref) - pixels(out))
        m = metrics.setdefault(f"{category}.{scale}x", Counter())
        changed = int(np.any(delta > 0, axis=-1).sum())
        m["different"] += int(changed > 0)
        m["identical"] += int(not changed)
        m["pixels"] += delta.shape[0] * delta.shape[1]
        m["changedPixels"] += changed
        m["maximumChannelDelta"] = max(m["maximumChannelDelta"], int(delta.max()))
        if changed and category != "vector":
            key = f"{name}/{ref.width()//scale}/{scale}"
            failures[key] = dict(category=category, changedPixels=changed, maximumAlphaDelta=int(delta[:, :, 3].max()))

    for group, main in (("glyphs", "paths"), ("controls", "controls"), ("takeDisabled", "controls")):
        folder = EVIDENCE[group]
        for row in json.loads((folder/(main+".json")).read_bytes())["references"]:
            name, factor = row["name"], row["scale"]
            w, h = row["width"]//factor, row["height"]//factor
            ref = QImage(str(folder/row["file"]))
            if name.startswith(("dog", "radio.", "take.")):
                result = artwork(name, w, h, factor)
                score("color", name, factor, ref, result)
                if factor == 1 and name.startswith(("take.ready.", "take.disabled.")):
                    # RecorderViews.swift:501–502. Compare the 1x archive in
                    # its own right and compare the displayed key with the
                    # concentric 2x reference. Keep the actual 1x delta above.
                    score("takeArchive", name, factor, ref, theme.original_image(name,w,1))
                    high = QImage(str(folder / "2x" / Path(row["file"]).name))
                    self_rect = QRectF(0,0,w,h)
                    def reduce(p):
                        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                        p.drawImage(self_rect,high)
                    score("takeCentred", name, factor, render(w,h,1,reduce), result)
            else:
                for mode in ("vector", "mask"):
                    score(mode, name, factor, ref, monochrome(name, w, h, factor, mode == "vector"))
    for key, encoded in json.loads((EVIDENCE["controls"]/"native.json").read_bytes()).items():
        name, side, factor = key.split("/")
        side, factor = int(side), int(factor)
        ref = QImage.fromData(base64.b64decode(encoded))
        h = side * (2 if name.startswith("recorder.arrows") else 1)
        score("templates", name, factor, ref, monochrome(name, side, h, factor))
    for factor in (1, 2):
        folder = EVIDENCE["indicators"]
        for name in sorted(folder.glob(f"*.{factor}x.png")):
            stem = name.name.rsplit(".",2)[0]
            fields = stem.split(".")
            dark = "dark" in fields
            ref = QImage(str(name))
            w,h = ref.width()//factor, ref.height()//factor
            def control(p):
                if fields[0]=="dial":
                    paint.countdown_dial(p,w/2,h/2,int(fields[2]),dark,True,initial=int(fields[1]))
                elif fields[0] in ("count","pulse"):
                    group,index = stem.rsplit(".",1)
                    time = BUNDLE["source"]["indicators"]["frames"][group][int(index)]
                    if fields[0]=="count":
                        n = int(fields[1])
                        paint.countdown_dial(p,w/2,h/2,max(1,n-int(time)),dark,False,time,n)
                    elif time<=.42:
                        paint.take_indicator(p,w/2,h/2,"live",dark,False,time)
                    else:
                        theme.color_artwork(p,stem,QRectF(0,0,w,h),w)
                elif fields[0]=="indicator" and fields[1] in ("live","paused"):
                    paint.take_indicator(p,w/2,h/2,fields[1],dark,True)
                else:
                    theme.color_artwork(p,stem,QRectF(0,0,w,h),w)
            score("indicators",stem,factor,ref,render(w,h,factor,control))
        for provider in ("codex", "claude", "gemini"):
            for scheme in ("light", "dark"):
                name = f"provider.{provider}.{scheme}"
                ref = QImage(str(EVIDENCE["providers"] / f"{name}.{factor}x.png"))
                out = render(28, 28, factor, lambda p: theme.provider_logo(
                    p, provider, QRectF(0, 0, 28, 28), scheme == "dark"))
                score("providers", name, factor, ref, out)
        for size in (25, 48):
            ref = QImage(str(EVIDENCE["signature"] / f"DogSignature-{size}-{factor}x.png"))
            score("signature", str(size), factor, ref, paint.signature_image(size, "black", factor))
    return {"format": "RGBA8888_Premultiplied", "counts": metrics, "differences": failures}


class GlyphTests(unittest.TestCase):
    def test_source_catalog(self):
        self.assertEqual(BUNDLE["source"]["glyphs"]["revision"], "f57b46968b81fbf4bed287fe6e5ee68eb65639bc")
        self.assertEqual(len(theme.SYMBOLS), 202)
        self.assertEqual(len(theme.GLYPHS), 182)
        self.assertEqual(len(BUNDLE["alpha"]), 6710)
        self.assertTrue(all(theme.symbol_kind(key) == name for key, name in theme.SYMBOLS.items()))
        self.assertTrue(all(key not in theme.SYMBOLS for key in ("lock", "unlock", "hand")))
        self.assertEqual(sum(g["family"] == "RecorderGlyph" for g in theme.VECTORS.values()), 24)
        self.assertEqual(sum(g["family"] == "SkyDaylight" for g in theme.VECTORS.values()), 101)
        for key, record in theme.VECTORS.items():
            self.assertTrue(any(not p.isEmpty() for p in theme.native_paths(key)), key)
            for layer in record["layers"]:
                self.assertTrue(all(math.isfinite(n) for n in layer["transform"]))
                for cmd in layer["commands"]:
                    self.assertIn(cmd[0], "MLQCZ")
                    self.assertTrue(all(math.isfinite(n) for n in cmd[1:]))

    def test_exact_corner_and_mute(self):
        self.assertFalse(theme.GLYPHS["settings"][1])
        face = theme.GLYPHS["window"][0]
        self.assertIn(["L", 13.942670106887817, 4], face)
        self.assertEqual(sum(v[0] == "C" for v in face), 12)
        changed = {name.split(".")[1] for name in theme.VECTORS if name.endswith(".muted")
                   and theme.VECTORS[name]["layers"] != theme.VECTORS[name[:-6]]["layers"]}
        self.assertEqual(changed, {"camera", "mic", "speaker"})
        self.assertEqual(theme.VECTORS["recorder.arrows"]["height"], 40)

    def test_fractional_scale_fallback(self):
        for name in list(theme.GLYPHS) + ["recorder.arrows", "shelf.subtitles.43", "daylight.47"]:
            height = 26 if name == "recorder.arrows" else 13
            actual = monochrome(name, 13, height, 3)
            self.assertTrue(np.any(pixels(actual)[:, :, 3]), name)
            self.assertEqual(actual, monochrome(name, 13, height, 3, True))
        out = render(31, 31, 1, lambda p: theme.glyph(p, "settings", QRectF(1, 1, 12.5, 12.5), "#0088aa"))
        self.assertTrue(np.any(pixels(out)[:, :, 3]))

    @unittest.skipUnless(all(d.is_dir() for d in EVIDENCE.values()), "Original macOS audit output unavailable")
    def test_native_images(self):
        result = measure()
        for scale in (1, 2):
            for mode, count in (("mask", 219), ("color", 53), ("signature", 2), ("providers", 6),
                                ("indicators",540)):
                m = result["counts"][f"{mode}.{scale}x"]
                resampled = 6 if mode=="color" and scale==1 else 0
                self.assertEqual((m["identical"], m["different"]), (count-resampled, resampled))
        for mode in ("takeArchive", "takeCentred"):
            m = result["counts"][f"{mode}.1x"]
            self.assertEqual((m["identical"], m["different"]), (6,0))
        # The second group contains duplicate, separately rendered control
        # samples. Only differences already present between Mac runs are valid.
        expected = BUNDLE["source"]["controls"]["repeatDifferences"]
        centred = {f"take.{state}.{tone}/38/1" for state in ("ready.false","ready.true","disabled")
                   for tone in ("light","dark")}
        self.assertEqual(set(result["differences"]), set(expected)|centred)
        for key, observed in result["differences"].items():
            if key in centred:
                self.assertEqual(observed["category"], "color")
                continue
            self.assertEqual(observed["category"], "templates")
            for field in ("changedPixels", "maximumAlphaDelta"):
                self.assertEqual(observed[field], expected[key][field])


if __name__ == "__main__":
    if "--measure" in sys.argv:
        print(json.dumps(measure(), indent=2, sort_keys=True))
    else:
        unittest.main()

