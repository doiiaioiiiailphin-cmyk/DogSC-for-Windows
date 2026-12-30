"""Pixel envelopes from CanvasStyle, EditorRecordingCanvasGeometry and ExportSettings."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import av
from engine import export_video, preview_spec
from engine.canvas_size import output_size
from formats.common import PRIMARY
from studio.background import _options
from studio.canvas_ratio import set_ratio
from studio.document import Document, new_clip, new_project, project_for_render
from studio.export_choices import options
from studio.jobs import fingerprint
from studio.media import probe
from test_engine_video import make_video


class Settings:
    def value(self, key, default, type):
        return default


def project(width=640, height=360, ratio="适应"):
    main = new_clip("synthetic.mp4", 12, source_width=width, source_height=height)
    return new_project("sizing", [main], 1080, 1080, 24, ratio=ratio, custom_ratio=[7,11],
                       export_settings=dict(side=1920, codec="h264", quality="high", fps=24))


def dims(values):
    return values["width"], values["height"]


class ExportDimensions(unittest.TestCase):
    @patch("studio.media.probe", side_effect=AssertionError("Unneeded probe"))
    def test_delivery_grids_and_background_include_both_orientations(self, _):
        for side, short, cinema, custom in ((1280,720,536,814), (1920,1080,804,1222),
                                             (2560,1440,1072,1630), (3840,2160,1606,2444)):
            standard = short*4//3
            for ratio, target in (
                ("16:9",(side,short)), ("9:16",(short,side)), ("1:1",(short,short)),
                ("4:3",(standard,short)), ("3:4",(short,standard)), ("适应",(side,short)),
                ("2.39:1",(side,cinema)), ("1:2.39",(cinema,side)), ("自定义",(custom,side))
            ):
                with self.subTest(side=side,ratio=ratio):
                    p = project(ratio=ratio)
                    values = p["export_settings"]
                    values["side"] = side
                    draft = options(project_for_render(p), values, (.25,.5))
                    self.assertEqual(dims(draft), target)
                    self.assertEqual((draft["start"],draft["end"]), (.25,.5))
                    self.assertEqual(dims(_options(Settings(),p,probe=False)),target)
                    self.assertEqual(dims(_options(Settings(),project_for_render(p))),target)

    def test_switch_back_to_cropped_native_size_ignores_segment_overrides(self):
        for ratio, expected in (("4:3",(480,360)),("3:4",(270,360)),("1:1",(360,360)),
                                ("9:16",(202,360)),("自定义",(230,360)),("适应",(640,360))):
            with self.subTest(ratio=ratio):
                p = project(ratio=ratio)
                p["clips"][0].update(crop_override=True, crop=[0,0,.25,.25])
                self.assertEqual(output_size(p,0),expected)
                p["_cache"] = dict(timeline_preview=True)
                self.assertEqual(preview_spec(p),(*expected,60))
        p = project(3840,2160)
        p["clips"][0].update(source_crop=[.1,0,.5,.75],crop_override=True,crop=[.1,0,.1,.5])
        self.assertEqual(output_size(p,0),(1920,1620))
        p["clips"][0]["source_crop"] = [0,0,.75,1.]
        self.assertEqual(output_size(p,1920),(1920,1440))
        self.assertEqual(output_size(p | {"ratio":"4:3"},1920),(1440,1080))

    @patch("studio.media.probe", side_effect=AssertionError("Unneeded probe"))
    def test_primary_anchors_density_only_used_recordings_count(self, _):
        p = project()
        main = dict(id=PRIMARY,path="main.mp4",width=1280,height=720)
        other = dict(id="second",path="second.mp4",width=2160,height=3840,crop=[0,0,.5,.5])
        p["recordings"] = [main, other]
        p["clips"] = [new_clip(other["path"],6,source_id=other["id"],crop_override=True,crop=[0,0,1,1]),
                      new_clip(main["path"],6,source_id=PRIMARY)]
        p["_cache"] = dict(timeline_preview=True)
        doc = Document(p)
        p["export_settings"]["side"] = 0
        set_ratio(doc,"适应")
        self.assertEqual(dims(p),(1920,1080))
        first = project_for_render(p)
        p["recordings"].append(dict(id="unused",path="unused.mp4",width=8192,height=8192))
        after = project_for_render(p)
        self.assertNotIn("unused", json.dumps(after))
        self.assertEqual(set(after), set(p) - {"recordings","assets"})
        self.assertEqual(fingerprint(first),fingerprint(after))
        self.assertEqual(first.canvas_sources,after.canvas_sources)
        for data in (p,deepcopy(after),project_for_render(after)):
            self.assertEqual(output_size(data,0),(1920,1080))
            self.assertEqual(preview_spec(data),(1920,1080,60))
        p["clips"].pop()
        p["clips"].append(new_clip("poster.png",6,inserted_id="new",source_width=8000,source_height=8000))
        self.assertEqual(output_size(project_for_render(p),0),(1920,1080))
        main["crop"]=[0,0,.5,1.]
        self.assertEqual(output_size(project_for_render(p),0),(1706,1920))
        self.assertEqual(output_size(after,0),(1920,1080))

    def test_codec_limits_device_density_and_preview_grid(self):
        p = project(1320,2868,"16:9")
        p["clips"][0]["source_kind"] = "device"
        self.assertEqual(output_size(p,0,"hevc"),(5102,2870))
        self.assertEqual(output_size(p,0,"h264"),(4096,2304))
        p = project(7680,4320)
        for codec in ("hevc","av1"):
            self.assertEqual(output_size(p,0,codec),(7680,4320))
        self.assertEqual(output_size(p,0,"h264"),(4096,2304))
        self.assertEqual(output_size(project(9216,16384),0,"hevc"),(4608,8192))
        p.update(_cache=dict(timeline_preview=True),ratio="1:1")
        self.assertEqual(preview_spec(p),(1080,1080,60))
        self.assertEqual((p["width"],p["height"]),(1080,1080))

    def test_actual_video_uses_original_grid_after_switching_resolution(self):
        with tempfile.TemporaryDirectory() as folder:
            src=make_video(Path(folder)/"input.mp4", w=640, h=360, count=4)
            p=new_project("test",[new_clip(src,4/24)],640,360,24,hardware_encoding=False,
                          export_settings=dict(side=1920,codec="h264",quality="high",fps=24))
            probe(src)
            with patch("studio.media.probe", side_effect=AssertionError("Unneeded probe")):
                set_ratio(Document(p),"1:1")
                snapshot = project_for_render(p)
                self.assertEqual(dims(p),(1080,1080))
                settings = options(snapshot,p["export_settings"])
                self.assertEqual(settings,_options(Settings(),p,probe=False))
                self.assertEqual(dims(settings),(1080,1080))
                self.assertEqual(output_size(snapshot,0),(360,360))
            dest=Path(folder)/"render.mp4"
            export_video(snapshot,dest,**settings)
            with av.open(str(dest)) as media:
                self.assertEqual([(f.width,f.height) for f in media.decode(video=0)],[(1080,1080)]*4)


if __name__ == "__main__":
    unittest.main()
