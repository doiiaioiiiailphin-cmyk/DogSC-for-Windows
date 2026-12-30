"""Rebuild a macOS/Windows comparison package, or measure a supplied render.

python -B windows/tests/test_engine_parity.py --output .build/visual/engine --encode
python -B windows/tests/test_engine_parity.py --reference .build/visual/engine --compare native.mp4
Both commands are offline. Inputs are deterministic synthetic rasters and events.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import cv2
import numpy as np
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Renderer, export_video
from formats import build_mac, load_mac
from formats.common import uuid_for
from studio.document import new_clip, new_project
from test_engine_benchmark import TestWindow

FPS = 30
SIZE = (1920, 1080)
GRID = (0, 3, 8, 15, 24, 29)
PACKAGE = "DogSC-Parity.dogscproject"


def _save(path, pixels):
    ok, encoded = cv2.imencode(".png", pixels)
    if not ok:
        raise ValueError("PNG encoding failed")
    with path.open("xb") as stream:
        stream.write(encoded)


def _movie(path, size, frames):
    with av.open(str(path), "w") as output:
        stream = output.add_stream("libx264", rate=FPS)
        stream.width, stream.height = size
        stream.pix_fmt = "yuv420p"
        stream.options = {"crf": "14", "preset": "veryfast", "threads": "4", "g": str(FPS)}
        for index, image in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(image, format="bgr24")
            frame.pts = index
            output.mux(stream.encode(frame))
        output.mux(stream.encode())


def _camera(index):
    frame = np.full((360, 640, 3), (47, 88, 41), np.uint8)
    cv2.rectangle(frame, (0, 0), (320, 359), (175, 71, 40), -1)
    cv2.circle(frame, (310 + int(80*math.sin(index / 10)), 160), 85, (20, 187, 249), -1, cv2.LINE_AA)
    cv2.putText(frame, f"L     {index:02d}     R", (70, 310), 0, 1.8, (245, 255, 255), 3, cv2.LINE_AA)
    return frame


def _assets(package):
    folder = package / "media"
    folder.mkdir()
    window = TestWindow()
    _movie(folder / "screen-0001.mp4", SIZE, (window.render(i/FPS, *SIZE) for i in range(90)))
    _movie(folder / "camera.mp4", (640, 360), (_camera(i) for i in range(90)))
    card = np.zeros((256, 512, 4), np.uint8)
    cv2.rectangle(card, (0, 0), (511, 255), (175, 45, 60, 190), -1)
    cv2.circle(card, (118, 128), 90, (22, 190, 250, 255), -1, cv2.LINE_AA)
    cv2.putText(card, "Test", (218, 157), 0, 2.5, (250, 250, 250, 255), 4, cv2.LINE_AA)
    _save(folder / "sticker.png", card)
    (package / "events").mkdir()
    with (package / "events" / "pointer.jsonl").open("x", encoding="utf8") as stream:
        for i in range(360):
            event = dict(time=i/120, kind="leftClick" if i % 120 == 48 else "move", modifiers=[],
                         location=dict(x=.5 + .27*math.cos(i/28.), y=.5+.24*math.sin(i/23.)),
                         cursorAssetID="system.pointing-hand" if i % 120 in range(45, 96) else "system.arrow")
            print(json.dumps(event), file=stream)


def _scenario():
    """One second per independent checkpoint, named in the adjacent index."""
    clips, labels, effects, motion, looks = [], [], [], [], []
    base = dict(camera_visible=False, camera_x=.82, camera_y=.75, camera_w=.18, camera_h=.32,
                camera_shape="circle", cursor="none", background="pattern", pattern="obsidianGrid")

    def shot(label, **settings):
        labels.append(label)
        clip = new_clip("media/screen-0001.mp4", 1., id=uuid_for("shot-" + str(len(labels))),
                        camera="media/camera.mp4", pointer="events/pointer.jsonl",
                        source_duration=3., style=base | settings)
        clips.append(clip)
        return clip

    def fx(kind, **values):
        index = len(labels)-1
        item = dict(id=uuid_for(f"fx-{index}-{len(effects)}"), type=kind, start=index, duration=1.)
        item.update(values)
        effects.append(item)
        return item

    shot("Source and canvas", padding=0., radius=0., shadow=0.)
    shot("Crop, border and scale", border=8., border_color="#E97531", scale=.88,
         padding=12., radius=64.)["crop"] = [.16, .12, .69, .77]
    shot("Window dark", frame="macDark", frame_title="Workspace")
    shot("Browser light", frame="browser", frame_address="example.invalid")
    shot("Tablet frame", frame="tablet", pattern="engineeringWhiteGrid")
    shot("Fluid background", pattern="auroraFluid", padding=20.)
    for click in ("ring", "glow", "pulse", "burst"):
        shot("Pointer " + click, cursor="system", click=click, click_scale=1.5, cursor_size=2.5)
    for animation in ("none", "fade", "rise", "pop", "typewriter"):
        shot("Bilingual " + animation)
        fx("subtitle", text="双语字幕 · 是一行", second="One line per language", font_design="rounded",
           y=.92, size=48., box=.75, animation=animation, anchor="bottom")
    for face in ("bold", "spaced", "chapter", "serif"):
        shot("Title " + face)
        fx("text", face=face, w=.65, text="STUDIO 文字", x=.5, y=.5, color="#FFD17B",
           animation="pop", enter_duration=.3, exit_duration=.22, shadow=.65, shadow_radius=28.,
           hide_screen=True)
    for animation, curve in (("slideLeft", "gentle"), ("slideTopRight", "swift")):
        shot("Sticker " + curve)
        fx("image", path="media/sticker.png", x=.5, y=.5, w=.34, rotation=14.,
           border=4., radius=96., border_color="#F2CC4B", shadow=.6, shadow_radius=36.,
           animation=animation, animation_curve=curve, enter_duration=.3, exit_duration=.25,
           backdrop_blur=16., blur_camera=True)
    for shape in ("circle", "horizontal", "fullscreen", "vertical"):
        shot("Camera " + shape, camera_visible=True)
        motion.append(dict(id=uuid_for("camera-" + shape), start=len(labels)-1, duration=1., shape=shape,
                           x=.15, y=.7, roundness=.5, size=.43, transition=.42,
                           exit_transition=.28 if shape == "vertical" else 0.))
    for mood in ("hold", "push", "pull"):
        shot("Zoom " + mood, cursor="system", camera_visible=True)
        fx("zoom", scale=1.8, x=.68 if mood == "hold" else .3, y=.33,
           pace=mood, transition=.3, exit_transition=0.)
    shot("Tilt and perspective")
    fx("tilt", pitch=-14., yaw=18., roll=-4., perspective=.7, transition=.28, exit_transition=.28)
    shot("Mask source blur")
    fx("blur", space="source", x=.53, y=.43, w=.44, h=.38, radius=32., fade_in=.16, fade_out=.16)
    shot("Spotlight")
    fx("spotlight", space="source", x=.45, y=.37, w=.44, h=.4, opacity=.6, fade_in=.16, fade_out=.16)
    shot("Circular video crop")
    fx("video", path="media/camera.mp4", x=.49, y=.42, w=.32, h=.32*16/9, shape="circle",
       fit="cover", camera_mode="hidden", content_scale=1.15, focus_x=.35, muted=True)
    shot("Optical region")
    looks.append(dict(id=uuid_for("look"), start=len(labels)-1, duration=1., vignette=.72, focus=.68,
                      texture="grain", texture_strength=.42))
    shot("Trim and double speed").update({"in": .45, "speed": 2.})
    shot("Held frame").update({"in": .55, "speed": 0.})
    blank = shot("Black clock")
    blank.update(path="", pointer="", camera="")
    doc = new_project("DogSC parity", clips, *SIZE, FPS, effects=effects, style=base, ratio="16:9",
                      camera_motion=motion, screen_effects=looks)
    return doc, labels


def _quality(a, b):
    """Return mean absolute BGR error and local luminance SSIM."""
    delta = float(cv2.absdiff(a, b).mean())

    def gray(image):
        return cv2.cvtColor(cv2.resize(image, (480, 270), interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2GRAY).astype(np.float64)

    def blur(array):
        return cv2.GaussianBlur(array, (11, 11), 1.5)

    x, y = gray(a), gray(b)
    mx, my = blur(x), blur(y)
    vx, vy, cov = blur(x*x)-mx*mx, blur(y*y)-my*my, blur(x*y)-mx*my
    ssim = ((2*mx*my + 6.5025)*(2*cov + 58.5225)) / ((mx*mx+my*my+6.5025)*(vx+vy+58.5225))
    return round(delta, 5), round(float(ssim.mean()), 6)


def compare(folder, movie):
    manifest = json.loads((folder / "checkpoints.json").read_text(encoding="utf8"))
    checkpoints = {item["frame"]: item for item in manifest["samples"]}
    scores = []
    with av.open(str(movie)) as source:
        stream = source.streams.video[0]
        for index, frame in enumerate(source.decode(stream)):
            if frame.time is None or abs(frame.time - index/FPS) > .5/FPS:
                raise ValueError(f"Expected 30 fps at frame {index}, timestamp {frame.time}")
            if index not in checkpoints:
                continue
            item = checkpoints[index]
            sample = folder / "frames" / f"{index:04d}.png"
            reference = cv2.imdecode(np.fromfile(sample, np.uint8), cv2.IMREAD_COLOR)
            bgr = cv2.resize(frame.to_ndarray(format="bgr24"), (960, 540), interpolation=cv2.INTER_AREA)
            error, ssim = _quality(bgr, reference)
            scores.append(item | dict(mean_abs_error=error, luminance_ssim=ssim))
        if len(scores) != len(checkpoints) or index+1 != manifest["total_frames"]:
            raise ValueError("Unexpected output duration or missing checkpoints")
    metrics = np.array([(r["mean_abs_error"], r["luminance_ssim"]) for r in scores])
    return dict(file=movie.name, sampled=len(scores), frames=index+1,
                mean_abs_error=float(metrics[:, 0].mean()), mean_ssim=float(metrics[:, 1].mean()),
                weakest=min(scores, key=lambda r: r["luminance_ssim"]), samples=scores)


def _write(path, data):
    with path.open("x", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)


def generate(folder, encode=False):
    folder.mkdir(parents=True, exist_ok=True)
    package = folder / PACKAGE
    package.mkdir()
    frames = folder / "frames"
    frames.mkdir()
    _assets(package)
    doc, labels = _scenario()
    graph = build_mac(doc, folder=package)
    _write(package / "project.json", graph)
    # Omit all Windows-only edit metadata. The exact same native projection is
    # the input to both sides of the comparison.
    rebuilt, warnings = load_mac(package, json.loads((package/"project.json").read_text(encoding="utf8")))
    if warnings or abs(rebuilt["duration"] - len(labels)) > 1e-6:
        raise ValueError((warnings, rebuilt["duration"], len(labels)))
    side = 6
    grid = np.zeros((math.ceil(len(labels)/side)*210, side*320, 3), np.uint8)
    samples = []
    with Renderer(rebuilt) as renderer:
        for shot, name in enumerate(labels):
            for tick in GRID:
                frame = shot * FPS + tick
                full = renderer.render(frame/FPS, *SIZE)
                small = cv2.resize(full, (960, 540), interpolation=cv2.INTER_AREA)
                _save(frames / f"{frame:04d}.png", small)
                samples.append(dict(frame=frame, name=name))
                if tick == 15:
                    x, y = shot % side * 320, shot // side * 210
                    grid[y:y+180, x:x+320] = cv2.resize(small, (320, 180), interpolation=cv2.INTER_AREA)
                    cv2.putText(grid, f"{shot:02d}  {name}", (x+7, y+200), 0, .52, (235, 235, 235), 1, cv2.LINE_AA)
    _save(folder / "overview.png", grid)
    _write(folder / "checkpoints.json", dict(total_frames=len(labels)*FPS, fps=FPS, samples=samples))
    print("Native v28 package:", len(labels), "states,", len(samples), "frames", flush=True)
    if encode:
        path = folder / "windows.mp4"
        export_video(rebuilt, path, width=SIZE[0], height=SIZE[1], fps=FPS, codec="av1", quality="high")
        report = compare(folder, path)
        _write(folder / "windows-scores.json", report)
        print({k: v for k, v in report.items() if k != "samples"}, flush=True)


class ComparisonTests(unittest.TestCase):
    def test_scenario_and_metric_are_deterministic(self):
        graph, names = _scenario()
        self.assertGreaterEqual(len(names), 30)
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(graph["duration"], len(names))
        self.assertEqual(len(build_mac(graph)["timeline"]["sourceSequence"]["segments"]), len(names))
        image = _camera(12)
        self.assertEqual(_quality(image, image), (0., 1.))
        self.assertGreater(_quality(image, _camera(25))[0], 1.)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--encode", action="store_true")
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])
    if not QFontDatabase.families():
        for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf", "consola.ttf", "georgia.ttf"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + name)
    if args.output:
        generate(args.output, args.encode)
    elif args.reference and args.compare:
        report = compare(args.reference, args.compare)
        _write(args.reference / (args.compare.stem + "-comparison.json"), report)
        print({k: v for k, v in report.items() if k != "samples"})
    else:
        parser.error("use --output [--encode] or --reference with --compare")

