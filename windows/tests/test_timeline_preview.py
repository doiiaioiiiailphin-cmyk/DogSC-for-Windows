"""v0.4.3 TimelinePreviewRange, TimelinePreviewStrip & manual request lifecycle."""

from __future__ import annotations
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE","1")

import av
from engine import (Renderer, export_video, prepare_preview, preview_ranges, preview_spec,
                    clear_cache, cache_usage, ExportCancelled)
from engine.cache import PreviewPlayback, preview_blocks
from engine.cache_store import Cache
from engine.timeline_preview import frames, subtract
from test_engine_video import document, make_video


class TimelinePreview(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="dogsc-timeline-")
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.p=document(make_video(self.root/"synthetic.mp4",count=112))
        self.p["_cache"]=dict(root=str(self.root/"cache"),limit_gb=.1,
                              project_id="range-test",enabled=True,timeline_preview=True)

    def test_monitor_rate_and_format_are_independent_of_delivery(self):
        for ratio,size,expected in (
            ("16:9",(3840,2160),(1920,1080)),
            ("自适应",(1920,1440),(1920,1440)),
            ("4:3",(1920,1440),(1440,1080)),
            ("3:4",(1440,1920),(1080,1440)),
            ("1:1",(2048,2048),(1080,1080)),
            ("9:16",(360,640),(360,640)),
            ("16:9",(320,180),(320,180))
        ):
            with self.subTest(ratio=ratio,size=size):
                self.p.update(width=size[0],height=size[1],ratio=ratio,fps=24,
                              export_settings=dict(side=3840,fps=30))
                self.assertEqual(preview_spec(self.p),(*expected,60))

    def test_frame_grid_and_clip_boundaries(self):
        self.assertEqual(frames([(-.1,.05),(.05,.1),(.105,.106),(.35,.4)]),
                         [(0,6),(7,8),(21,24)])
        self.assertEqual(subtract([(0,25),(30,62)],[(1,5),(12,54)]),[(0,1),(5,12),(54,62)])
        self.p["duration"]=6.
        self.p["clips"]=[dict(start=0,duration=1),dict(start=1,duration=5)]
        self.assertEqual(preview_blocks(self.p),[(0,1),(1,4),(4,6)])
        self.p["effects"]=[dict(start=1.1,duration=.6,type="motion")]
        self.assertEqual(preview_blocks(self.p),[(0,1),(1,1.5),(1.5,2),(2,5),(5,6)])

    def test_partial_clear_saves_unaffected_frames_and_only_repairs_hole(self):
        p=self.p
        obtained=prepare_preview(p,[(.1,1.7)],width=640,height=360,fps=24)
        self.assertEqual(obtained,[(.1,1.7)])
        folder=Cache(p).folder("preview")
        piece,=folder.glob("*.mp4")
        raw=piece.read_bytes()
        with av.open(str(piece)) as movie:
            track=movie.streams.video[0]
            self.assertEqual((track.width,track.height,track.frames,track.average_rate),
                             (320,180,96,60))
        playback=PreviewPlayback(p)
        self.addCleanup(playback.close)
        self.assertEqual(playback.frame(p,.15,160,90,30).shape,(90,160,3))
        self.assertIsNotNone(playback.frame(p,1.28,320,180,60))
        self.assertEqual(clear_cache(p,"preview",ranges=[(1.2,1.4)]),0)
        self.assertEqual(preview_ranges(p),[(.1,1.2),(1.4,1.7)])
        self.assertIsNone(playback.frame(p,1.28,320,180,60))
        self.assertIsNotNone(playback.frame(p,1.4,320,180,60))
        self.assertEqual(piece.read_bytes(),raw)
        events=[]
        self.assertEqual(prepare_preview(p,[(.1,1.7)],block_started=lambda a,b:events.append((a,b))),
                         [(.1,1.7)])
        self.assertEqual(events,[(1.2,1.4)])
        self.assertIsNotNone(playback.frame(p,1.28,320,180,60))
        with Renderer(p) as renderer:
            renderer.preview(1.51,160,90)
            self.assertIsNotNone(renderer._playback.reader)
        # Audio-only edits must not invalidate visual pieces.
        p["clips"][0]["volume"]=.3
        self.assertEqual(preview_ranges(p),[(.1,1.7)])
        p["effects"].append(dict(start=1.3,duration=.02,type="text",text="Demo"))
        # TimelinePreviewCache.run checks the full exact span of each
        # composite, including hidden frames of a partially cleared file.
        self.assertEqual(preview_ranges(p),[])
        self.assertIsNone(playback.frame(p,1.28,320,180,60))
        p["effects"][-1]["start"]=1.55
        self.assertEqual(preview_ranges(p),[(1.2,1.4)])
        p["effects"].clear()
        self.assertEqual(preview_ranges(p),[(.1,1.7)])

    def test_corruption_is_ignored_and_remaining_ranges_are_revalidated(self):
        p=self.p
        prepare_preview(p,[(0,.4)])
        clear_cache(p,"preview",ranges=[(.2,.3)])
        folder=Cache(p).folder("preview")
        piece,=folder.glob("*.mp4")
        side=piece.with_suffix(".ranges.json")
        self.assertEqual(preview_ranges(p),[(0,.2),(.3,.4)])
        side.write_text("[[0,4000]]","ascii")
        self.assertEqual(preview_ranges(p),[])
        self.assertEqual(prepare_preview(p,[(0,.4)]),[(0,.4)])
        self.assertFalse(side.exists())
        piece.write_bytes(b"invalid")
        self.assertEqual(preview_ranges(p),[])

    def test_preview_cancel_and_export_scopes(self):
        p=self.p
        options=dict(start=0,end=.4,width=320,height=180,fps=60,codec="h264",quality="high")
        export_video(p,self.root/"delivery.mp4",**options)
        initial=cache_usage(p)["export"]
        self.assertGreater(initial,0)
        done=[]
        with self.assertRaises(ExportCancelled):
            prepare_preview(p,[(0,.2),(.4,.6)],block_ready=lambda a,b:done.append((a,b)),
                            cancel=lambda:bool(done))
        self.assertEqual(preview_ranges(p),[(0,.2)])
        self.assertEqual(cache_usage(p)["export"],initial)
        self.assertGreater(clear_cache(p,"preview",ranges=[(0,.4)]),0)
        self.assertEqual(preview_ranges(p),[])
        hits=[]
        export_video(p,self.root/"second.mp4",**options,cache_progress=hits.append)
        self.assertEqual(hits[-1],1.)
        self.assertEqual(cache_usage(p)["export"],initial)

    def test_context_actions_match_selected_frame_intervals(self):
        from studio.timeline_menu import _preview
        status=SimpleNamespace(cache_ranges=[(.1,.2)])
        editor=SimpleNamespace(timeline=status,host=SimpleNamespace(shell=None))
        target=dict(start=.099,duration=.1)
        def names(items,marker=False):
            return [v[0] for v in _preview(editor,items,marker)]
        self.assertEqual(names([target]),["清除预渲染"])
        self.assertEqual(names([target,dict(start=.2,duration=.15)]),["预渲染所选范围","清除预渲染"])
        self.assertEqual(names([dict(start=.2,duration=.15)],True),["预渲染标记范围"])
        editor._preparing=object()
        self.assertEqual(names([target]),["取消预渲染"])
        editor._preparing=None
        editor._export_dialog=SimpleNamespace(task=object())
        self.assertEqual(names([target]),[])
        editor._export_dialog=None
        editor.host.shell=SimpleNamespace(is_busy=lambda:True)
        self.assertEqual(names([target]),[])


if __name__=="__main__":
    unittest.main()

