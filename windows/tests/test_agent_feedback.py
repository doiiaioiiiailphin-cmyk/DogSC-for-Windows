"""Offline, deterministic validation of the Swift feedback bridge."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import subprocess
import sys
from pathlib import Path
import unittest
from uuid import uuid4

from engine.errors import EngineError
from engine.native_agent import AgentTimeline
from studio.assistant_feedback import metrics


def cue(method, spans, **args):
    return dict(turn=str(uuid4()),call=str(uuid4()),duration=10,revision=1,
                phase="resolved",spans=spans,method=method) | args


def all_labels(frame):
    if "text" in frame:
        yield frame
    for layer in frame.get("layers",frame.get("children",())):
        yield from all_labels(layer)


class AgentInk(unittest.TestCase):
    def setUp(self):
        self.a=AgentTimeline()
        self.addCleanup(self.a.close)
        self.view=dict(revision=1,duration=10,width=600,height=200,documentWidth=600,offset=0,
                       ruler=22,primaryTop=32,primaryHeight=56,waveformOnly=False,tracks=[],
                       segments=[[0,10]],dark=False,reduced=False,scale=1)
        self.a.step(100,view=self.view,sizes=metrics()["sizes"])

    def test_previews_do_not_claim_the_swift_main_queue(self):
        script = ("import engine;from concurrent.futures import ThreadPoolExecutor;"
                  "from engine.native_core import library;"
                  "worker=ThreadPoolExecutor(1);assert worker.submit(library).result().dogsc_core_version()==40301;"
                  "from engine.native_agent import AgentTimeline;a=AgentTimeline();a.close();worker.shutdown()")
        result=subprocess.run([sys.executable,"-B","-c",script],cwd=Path(__file__).resolve().parents[1],
                              capture_output=True,timeout=20,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)

    def test_owner_and_lifetime(self):
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaises(RuntimeError):
                pool.submit(self.a.step,102).result()
            with self.assertRaises(RuntimeError):
                pool.submit(AgentTimeline).result()
        self.a.close()
        self.a.close()
        with self.assertRaises(RuntimeError):
            self.a.step(105)

    def test_capture_time_not_playhead_and_stable_geometry(self):
        event=cue("canvas.snapshot",[[3.25,3.25]])
        f=self.a.step(100,work=event)
        self.assertEqual((f["phase"],f["pointer"][0]),("inspect",195))
        self.assertEqual(f["history"],"0:03.25")
        moving=self.a.step(100.07,view=self.view)
        self.assertGreater(moving["layers"][0]["children"][-1]["origin"][0],195)
        station=self.a.step(100.22)
        self.assertEqual(station["layers"][0]["children"][-1]["origin"][0],195)
        label=next(all_labels(station))
        self.assertEqual(label["text"],"AI · 查看画面  0:03")
        self.assertGreater(label["textSize"][0],90)
        done=self.a.step(101,work=event|dict(phase="succeeded"))
        self.assertEqual(done["marks"],[[194,0,3,6,1.5,1]])
        self.assertEqual(done["next"],103.4)
        self.assertTrue(self.a.step(103.4)["layers"])
        self.assertFalse(self.a.step(103.6)["layers"])

    def test_active_receipt_drag_and_real_join_positions(self):
        event=cue("timeline.cut",[[2.005,3.998],[7.004,8]],processedCuts=0)
        self.assertEqual(len(self.a.step(100,work=event)["rects"]),1)
        self.assertEqual(len(self.a.step(100.15,work=event|dict(processedCuts=2))["rects"]),2)
        self.assertIn("2/2",next(all_labels(self.a.step(100.3)))["text"])
        next_view=self.view|dict(duration=7,revision=2,segments=[[0,2],[2,5],[5,7]])
        event.update(phase="succeeded",removed=[[2,4],[7,8]])
        f=self.a.step(100.4,view=next_view,work=event)
        self.assertEqual(f["phase"],"join")
        self.assertEqual([round(row[0]*7/600) for row in f["rects"]],[2,5])
        self.assertEqual(f["history"],"剪辑前 2 处 · 0:02.01–0:08")
        self.assertNotIn("seek",f)
        self.assertNotIn("overview",f)

    def test_cut_receipt_order_overrules_old_read(self):
        read=cue("canvas.snapshot",[[2,2]])
        self.a.step(100,work=read)
        applied=cue("subtitles.set",[[2,6]],phase="succeeded",commit=[[2,6]])
        changed=self.view|dict(revision=2,subtitleHeight=32,primaryTop=72,
                               tracks=[dict(kind="subtitles",top=35,height=32,rows=[])])
        self.a.step(100.01,view=changed,work=applied)
        f=self.a.step(100.15,work=read|dict(phase="succeeded"))
        self.assertEqual(f["phase"],"captions")
        self.assertGreater(f["rects"][0][1],35)
        self.assertLess(f["rects"][0][1],72)
        self.assertNotIn("overview",f)

    def test_multiple_clips_and_row_ownership(self):
        event=cue("timeline.inspect",[[.5,2],[3,4]],targets=[["sticker","x"],["audioClip","y"]])
        tracks=[dict(kind="post",top=2,height=30,rows=[[["audioClip","y"]],[["sticker","x"]]])]
        f=self.a.step(100,view=self.view|dict(tracks=tracks),work=event)
        first,second=f["rects"]
        self.assertAlmostEqual(first[1]-second[1],30)
        f=self.a.step(100.25,view=self.view)
        self.assertTrue(all(r[1:4:2]==[19,3] for r in f["rects"]))

    def test_suspension_and_cancellation(self):
        event=cue("audio.transcribe",[[2,5]])
        self.a.step(100,work=event)
        self.assertFalse(self.a.step(100.2,suspended=True)["layers"])
        self.assertEqual(self.a.step(100.3,suspended=False)["phase"],"listen")
        self.a.step(100.4,work=event|dict(phase="cancelled"))
        self.assertFalse(self.a.step(100.7)["layers"])
        self.assertFalse(self.a.step(100.8,suspended=True)["layers"])
        self.assertFalse(self.a.step(100.9,suspended=False)["layers"])
        self.assertFalse(self.a.step(101,clear=True)["layers"])

    def test_tight_inspection_burst_and_clear(self):
        for i in range(7):
            event=cue("canvas.snapshot",[[i,i]])
            self.a.step(100+i*.02,work=event)
            self.a.step(100+i*.02+.01,work=event|dict(phase="succeeded"))
        f=self.a.step(100.43)
        self.assertEqual(f["visits"][0],60)
        self.assertEqual(f["visits"][-1],360)
        self.assertLessEqual(len(f["visits"]),3)
        self.assertEqual(len(f["marks"]),7)
        self.assertNotIn("overview",self.a.step(100.55,clear=True))

    def test_native_source_digit_metrics_generalize(self):
        d=metrics()["sizes"]
        numeric=d["@numeric"]
        self.assertEqual(len(metrics()["tools"]),47)
        for span,offset,expected in ((3723,3708,"1:02:03"),(36128,36102,"10:02:08")):
            n=self.view|dict(duration=99999,documentWidth=99999*16,offset=offset*16,segments=[],reduced=True)
            r=self.a.step(110,view=n,clear=True,work=cue("canvas.snapshot",[[span,span]],duration=99999))
            ink=next(all_labels(r))
            self.assertTrue(ink["text"].endswith(expected))
            self.assertEqual(ink["textSize"][1],13)
        self.assertAlmostEqual(numeric[0],6.9820414781570435)
        view=self.view|dict(reduced=True,segments=[])
        wide=cue("subtitles.set",[[0,.07] for i in range(123)],phase="succeeded",commit=[[.001*i,.001*i+.06] for i in range(123)])
        big=self.a.step(111,view=view,work=wide,clear=True)
        label=next(all_labels(big))
        self.assertIn("123",label["text"])
        self.assertAlmostEqual(label["textSize"][0]-d["AI · 写入 1 条字幕"][0],2*numeric[0])
        self.assertEqual(big["until"],0)

    def test_work_cues_and_export_status(self):
        from studio.assistant_feedback import _metadata
        actions = (("pointer.events", {}, "pointer", "查看鼠标轨迹"),
                   ("marker.add", dict(phase="succeeded", commit=[[2,2]]), "marker", "已添加标记"),
                   ("audio.export", {}, "prepare", "准备音频"),
                   ("html.preview", {}, "motionPreview", "预览动效"))
        for index, (method, args, phase, title) in enumerate(actions):
            frame = self.a.step(101 + index, view=self.view | dict(reduced=True), clear=True,
                                work=cue(method, [[1,3]], **args))
            self.assertEqual(frame["phase"], phase)
            self.assertEqual(next(all_labels(frame))["text"], "AI · " + title)
        for state, title in (("completed", "已导出视频"), ("exporting", None), ("failed", "导出失败"),
                             ("unavailable", "导出文件已移除或更改"), ("cancelled", "已取消视频导出")):
            info = _metadata("video.exportStatus", {}, dict(state=state, path="private"))
            self.assertNotIn("private", info[1])
            self.assertEqual(self.a.step(106, metadata=info).get("title"), title)

    def test_validation_with_malformed_or_large_requests(self):
        with self.assertRaises(EngineError):
            self.a.step(100,work=cue("canvas.snapshot",[[1.]]))
        with self.assertRaises(ValueError):
            self.a.step(100,work=cue("canvas.snapshot",[[math.nan,0]]))
        event=cue("audio.previewCuts",[[.002*i,.002*i+.001] for i in range(2000)])
        large=self.a.step(100,view=self.view|dict(reduced=True,segments=[]),work=event)
        self.assertGreater(len(json.dumps(large)),32768)
        self.assertEqual(large["call"].lower(),event["call"])
        self.assertEqual(len(large["rects"]),2000)
