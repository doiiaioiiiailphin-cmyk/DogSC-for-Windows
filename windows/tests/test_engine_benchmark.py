"""Opt-in 1080p60 synthetic stress test.

Run directly with python -B windows/tests/test_engine_benchmark.py.
No screen recording, input monitoring, external downloads or permanent fixtures.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import cv2
import numpy as np
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Renderer, cache_usage, export_video, prepare_preview
from engine.export import _streams, _encode_frame
from test_engine_audio import tone
from test_engine_layers import write_image
from test_engine_video import make_video


def report(stage, **fields):
    print(json.dumps(dict(stage=stage, **fields), ensure_ascii=False, default=str), flush=True)


class TestWindow:
    """Scrollable dashboard, moving chart, changing readouts and transient modal."""
    __test__ = False

    def __init__(self):
        rng = np.random.default_rng(5894)
        self.panel = np.full((2560, 1190, 3), (248, 252, 253), np.uint8)
        for y in range(0, 2560, 64):
            for i in range(9):
                color = tuple(int(v) for v in rng.integers(24, 165, 3))
                cv2.rectangle(self.panel, (34+i*127, y+8), (145+i*127, y+53), color, -1)
                value = f"{rng.integers(10000, 99999)}"
                cv2.putText(self.panel, value, (52+i*127, y+39), 0, .7, (255, 255, 249), 1, cv2.LINE_AA)
        self.strip = np.ascontiguousarray(np.tile(self.panel, (2, 1, 1)))
        self.x = np.arange(1280, 1890, 2, dtype=np.float32)
        self.base = np.full((1080, 1920, 3), (50, 39, 35), np.uint8)
        cv2.rectangle(self.base, (0, 0), (1920, 72), (38, 30, 23), -1)
        cv2.putText(self.base, "Synthetic workspace     /     Highlights", (41, 48), 0, 1., (224, 235, 235), 2)
        cv2.putText(self.base, "Event stream", (1280, 155), 0, 1.2, (240, 235, 218), 2)

    def render(self, t, width, height):
        frame = self.base.copy()
        row = int(360*t + 500*math.sin(t * .75)) % 2560
        frame[100:1040, 35:1225] = self.strip[row:row+940]
        points = np.empty((len(self.x), 2), np.int32)
        points[:, 0] = self.x
        for i, ink in enumerate(((250, 184, 33), (113, 240, 165), (164, 62, 235))):
            points[:, 1] = 305 + i*245 + 74*np.sin(self.x*.024 + t*(4+i)) + 25*np.cos(self.x*.145 - t*24)
            cv2.polylines(frame, [points], False, ink, 3, cv2.LINE_AA)
        cnt = round(t * 60)
        cv2.putText(frame, f"{cnt:05d}  / {t:06.2f} s", (1500, 46), 0, .9, (238, 240, 233), 2)
        cv2.rectangle(frame, (1270, 980), (1270+cnt % 620, 1020), (201, 156, 102), -1)
        if 2 < t % 7 < 4:
            x = int(310 + 165*math.sin(2*t))
            cv2.rectangle(frame, (x, 260), (x+712, 720), (24, 30, 48), -1)
            cv2.putText(frame, "Export options", (x+45, 343), 0, 1.6, (245, 245, 250), 2, cv2.LINE_AA)
            for i, text in enumerate(("Width 1920", "Height 1080", "Frame rate 60")):
                cv2.putText(frame, text, (x+45, 440+i*70), 0, 1.1, (170, 187, 215), 2)
        return frame


def source(folder, duration, fps):
    path = folder / "window.mp4"
    clock = Fraction(fps)
    container, video, _ = _streams(path, "h264", "high", 1920, 1080, clock, False, True)
    window = TestWindow()
    start = time.perf_counter()
    with container:
        encoder = video.codec_context.name
        converter = av.video.reformatter.VideoReformatter()
        for i in range(duration * fps):
            _encode_frame(container, video, window, converter, i/fps, 1920, 1080, i, clock)
        container.mux(video.encode())
    report("fixture", seconds=round(time.perf_counter()-start, 3), encoder=encoder, bytes=path.stat().st_size)
    return str(path)


def project(folder, duration, fps):
    path = source(folder, duration, fps)
    camera = make_video(folder / "camera.mp4", w=320, h=180, count=duration*30, fps=30)
    audio = tone(folder / "mono-test.wav", 433, seconds=duration, amplitude=.16)
    pointer = folder / "pointer.jsonl"
    with pointer.open("w", encoding="utf8") as stream:
        for i in range(duration * fps):
            event = dict(time=i/fps, kind="leftClick" if i % (fps * 2) == 0 else "move",
                         location={"x": .5 + .35*math.sin(i/fps), "y": .5+.31*math.cos(i/fps*.67)})
            print(json.dumps(event), file=stream)
    mark = np.zeros((96, 240, 4), np.uint8)
    cv2.rectangle(mark, (2, 5), (238, 94), (89, 37, 35, 195), -1)
    cv2.putText(mark, "PREVIEW", (26, 63), 0, 1.2, (255, 255, 248, 255), 2)
    logo = write_image(folder / "tag.png", mark)
    d = duration / 3
    clips = []
    for i, (speed, begin) in enumerate(((.75, 0.), (1.25, .75*d), (1., 2*d))):
        clip = dict(id=f"c-{i}", start=i*d, duration=d, path=path, speed=speed,
                    camera=camera, pointer=str(pointer), system_audio=audio)
        clip["in"] = begin
        clips.append(clip)
    fx = [dict(type="subtitle", id=f"s-{i}", text=f"字幕演示 {i+1}", second=f"Chapter {i+1}", start=2*i,
               duration=2., animation="rise", size=40., y=.90, box=.75) for i in range(duration//2)]
    fx.append(dict(type="image", id="watermark", path=logo, start=0., duration=duration, x=.12, y=.1, w=.12, h=.10))
    for i in range(0, duration-3, 10):
        fx.append(dict(type="zoom", id=f"z-{i}", start=i+1., duration=2.7, x=.42, y=.35, scale=1.85, transition=.6))
        fx.append(dict(type="tilt", id=f"t-{i}", start=i+5., duration=2.1, yaw=14, pitch=-8, transition=.7))
        fx.append(dict(type="spotlight", id=f"l-{i}", start=i+8., duration=1., x=.55, y=.4, w=.39, h=.36,
                       shape="rounded", fade_in=.2, fade_out=.2, opacity=.55))
    return dict(id="bench", duration=duration, fps=fps, width=1920, height=1080, clips=clips, effects=fx,
                style=dict(click_sounds=True, motion_sounds=True, camera_w=.21, camera_h=.21),
                camera_motion=[dict(start=duration*.48, duration=3., transition=.5, exit_transition=.6,
                                    shape="horizontal", x=.16, y=.52, size=.42)],
                _cache={"root": str(folder / "frames"), "enabled": True, "limit_gb": 2})


def preview(doc, cached):
    hz = 60 if doc["_cache"].get("timeline_preview") else 30
    with Renderer(doc) as renderer:
        render = renderer.preview if cached else renderer.render
        timings = []
        for i in range(hz * doc["duration"]):
            started = time.perf_counter()
            render(i/hz, 960, 540)
            timings.append((time.perf_counter() - started)*1000)
        report("preview" if cached else "live", fps=round(1000 / np.mean(timings), 2),
               ms_p50_p95_p99=np.round(np.percentile(timings, (50, 95, 99)), 2).tolist())


def verify(path, duration, fps, codec, *, decode):
    with av.open(str(path)) as movie:
        assert movie.streams.audio[0].rate == 48000
        stream = movie.streams.video[0]
        assert stream.frames == duration * fps, (stream.frames, duration * fps)
        assert stream.width == 1920 and stream.height == 1080
        assert stream.codec_context.codec.canonical_name == codec
        assert abs(float(stream.duration * stream.time_base) - duration) < .001
        digest = hashlib.sha256()
        for packet in movie.demux(stream):
            digest.update(bytes(packet))
    if decode:
        start = time.perf_counter()
        with av.open(str(path)) as movie:
            count = 0
            distance = []
            prior = None
            for frame in movie.decode(video=0):
                assert abs(frame.time - count/fps) < .00003, (frame.time, count/fps)
                if count % fps == fps//2:
                    view = frame.reformat(160, 90, format="gray").to_ndarray()
                    if prior is not None:
                        distance.append(float(cv2.absdiff(view, prior).mean()))
                    prior = view
                count += 1
            assert count == duration * fps
        with av.open(str(path)) as movie:
            samples = sum(frame.samples for frame in movie.decode(audio=0))
            assert abs(samples - duration * 48000) <= 1024
        report("decoded", frames=count, samples=samples, mean_change=round(float(np.mean(distance)), 3),
               seconds=round(time.perf_counter()-start, 3))
    return digest.hexdigest()


def benchmark(duration=60, fps=60, codec="av1", timeline_preview=False):
    app = QApplication.instance() or QApplication([])
    if not QFontDatabase.families():
        for family in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + family)
    with tempfile.TemporaryDirectory(prefix="dogsc-1080p-") as td:
        folder = Path(td)
        doc = project(folder, duration, fps)
        if timeline_preview:
            doc["_cache"]["timeline_preview"] = True
        preview(doc, False)
        start = time.perf_counter()
        ranges = prepare_preview(doc)
        assert ranges == [(0., float(duration))], ranges
        report("preview-build", seconds=round(time.perf_counter()-start, 3), usage=cache_usage(doc))
        preview(doc, True)
        baseline = None
        for step in ("cold", "volume", "subtitle"):
            if step == "volume":
                doc["style"]["system_volume"] = .36
            if step == "subtitle":
                doc["effects"][0]["text"] = "一次局部修改"
            hits = []
            path = folder / f"{step}.mp4"
            start = time.perf_counter()
            export_video(doc, path, width=1920, height=1080, fps=fps, codec=codec,
                         quality="high", cache_progress=hits.append)
            elapsed = time.perf_counter()-start
            report(step, seconds=round(elapsed, 3), size=path.stat().st_size, fps=round(duration*fps/elapsed, 2),
                   reuse=hits[-1] if hits else None, usage=cache_usage(doc))
            digest = verify(path, duration, fps, codec, decode=step == "cold")
            if step == "cold":
                baseline = digest
                assert hits[-1] == 0.
            elif step == "volume":
                assert hits[-1] == 1. and baseline == digest
            else:
                assert abs(hits[-1] - (1 - 2/duration)) < .001 and baseline != digest
        report("passed", codec=codec, duration=duration, fps=fps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--codec", choices=("av1", "h264", "hevc"), default="av1")
    parser.add_argument("--timeline-preview", action="store_true",
                        help="Use editor 60 Hz timeline cache at its native resolution")
    benchmark(**vars(parser.parse_args()))
