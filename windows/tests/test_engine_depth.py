"""Projected focal bands and sparse manual shot defaults, with synthetic media only."""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE","1")
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
import av
import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from engine import Renderer, export_video, prepare_preview, preview_ranges
from engine.native_motion import shot
from engine.native_scene import _cached,_key
from formats import load_mac
from formats.optics import level
from studio.document import Document,new_clip,new_project,project_for_render
from studio.lens_edits import Target,inherit_lens,new_shot_lens
from studio.storage import save

app=QApplication.instance() or QApplication([])


def frame(p,t):
    return _cached(_key(p),None).frame(t,640,360,16/9)


FOCUS=level("focus",True,.55)|dict(focus_angle=None,focus_angle_saved=-18.)
VIGNETTE=level("vignette",True,.3)


class Creation(unittest.TestCase):
    def project(self):
        return new_project("depth",[new_clip("",8.)],640,360)

    def test_conflicts_legacy_false_and_explicit_reset(self):
        p=self.project()
        first=dict(type="tilt",id="a",start=0.,duration=1.,lens=FOCUS|VIGNETTE|dict(texture="film"))
        second=dict(type="zoom",id="b",start=2.,duration=1.,lens=FOCUS|level("vignette",False,.3))
        third=dict(type="zoom",id="c",start=3.,duration=1.,lens=level("focus",False,.8),target="video")
        old=dict(type="tilt",id="d",start=4.,duration=1.,lens=level("focus",False,.2),legacy_lens=True)
        p["effects"]=[first,second,third,old]
        doc=Document(p)
        self.assertEqual(new_shot_lens(doc),FOCUS)
        p["effects"].remove(second)
        self.assertEqual(new_shot_lens(doc),FOCUS)
        p["shot_creation_lens"]=level("vignette",False,.3)
        item={"type":"zoom"}
        inherit_lens(doc,item)
        self.assertEqual(item["lens"],level("vignette",False,.3))
        self.assertNotIn("shot_creation_lens",project_for_render(p))
        p["shot_creation_lens"]={}
        self.assertFalse(new_shot_lens(Document(p)))

    def test_programme_reset_retains_authored_overrides(self):
        p=self.project()
        p["effects"]=[dict(type="tilt",id="a",start=0.,duration=1.,lens=FOCUS|VIGNETTE)]
        doc=Document(p)
        ui=SimpleNamespace(doc=doc,window=lambda:None,scope_button=None)
        Target(ui,"programme").set("focus",level("focus",True,.8))
        self.assertEqual(new_shot_lens(doc),VIGNETTE)
        self.assertEqual(doc.data["effects"][0]["lens"],FOCUS|VIGNETTE)
        doc.undo()
        self.assertEqual(new_shot_lens(doc),FOCUS|VIGNETTE)


class DepthPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp=tempfile.TemporaryDirectory(prefix="dogsc-depth-")
        cls.addClassCleanup(temp.cleanup)
        cls.root=Path(temp.name)
        cls.video=cls.root/"stripes.mp4"
        grid=np.indices((360,640))[1]//3%2
        image=cv2.cvtColor((grid*200+28).astype(np.uint8),cv2.COLOR_GRAY2BGR)
        with av.open(str(cls.video),"w") as dst:
            stream=dst.add_stream("libx264",rate=24)
            stream.width,stream.height,stream.pix_fmt=640,360,"yuv420p"
            for i in range(24):
                for packet in stream.encode(av.VideoFrame.from_ndarray(image,format="bgr24")):dst.mux(packet)
            for packet in stream.encode():dst.mux(packet)

    def project(self):
        p=new_project("depth",[new_clip(self.video,1.)],640,360,24,hardware_encoding=False)
        item=shot(p,"tilt",0.,end=.8)
        item.update(duration=1.,transition=0.,exit_transition=0.,fade_in=0.,fade_out=0.,scale=1.,
                    lens=FOCUS|VIGNETTE)
        p["effects"]=[item]
        return p

    def test_native_round_trip_empty_and_disabled(self):
        p=self.project()
        for i,saved in enumerate(({},level("vignette",False,.3)|FOCUS)):
            p["shot_creation_lens"]=saved
            path=self.root/f"sample-{i}.dogscproject"
            save(p,path,create=True)
            native=json.loads((path/"project.json").read_bytes())
            self.assertEqual(native["timeline"]["shotCreationLens"]["overrides"],12 if i else 0)
            restored,notes=load_mac(path,native)
            self.assertEqual(notes,[])
            self.assertEqual(new_shot_lens(Document(restored)),saved)

    def test_angle_strength_tracking_and_blur(self):
        p=self.project()
        item=p["effects"][0]
        focus=frame(p,.5)
        self.assertAlmostEqual(focus[37],2.75)
        self.assertAlmostEqual(focus[36],.3)
        self.assertAlmostEqual(focus[44],320.)
        self.assertAlmostEqual(focus[45],180.)
        item.update(pitch=17.,yaw=0.,roll=0.)
        self.assertGreater(frame(p,.5)[38],focus[38]+.1)
        item["lens"].update(focus_angle=25.,focus_angle_saved=25.)
        self.assertAlmostEqual(math.degrees(frame(p,.5)[38]),25.)
        path=self.root/"pointer.jsonl"
        path.write_text("\n".join(json.dumps(dict(time=t,kind="move",location=dict(x=x,y=.5),
                            modifiers=[],cursorAssetID="system.arrow")) for t,x in ((0.,.23),(.62,.77))),encoding="utf8")
        p["clips"][0]["pointer"]=str(path)
        self.assertGreater(frame(p,.92)[44]-frame(p,.12)[44],120.)

    def test_tilt_pad_corners_match_recorder_core_for_combined_rotations(self):
        from PySide6.QtCore import QPointF
        from studio.tilt_inspector import _card_transform
        p=self.project()
        for pitch,yaw,roll in ((0,0,0),(25,0,0),(0,-40,0),(-75,75,0),
                               (75,-75,0),(75,75,0),(-75,-75,0),(17,-31,35)):
            with self.subTest(pitch=pitch,yaw=yaw,roll=roll):
                p["effects"][0].update(pitch=pitch,yaw=yaw,roll=roll,perspective=1.2)
                scene=frame(p,.5)
                x,y,w,h=scene[4:8]
                pad=_card_transform(pitch,yaw,roll,w,x+w/2,y+h/2,h)
                for i,(a,b) in enumerate(((-1,-1),(1,-1),(1,1),(-1,1))):
                    point=pad.map(QPointF(a*w/2,b*h/2))
                    self.assertAlmostEqual(point.x(),scene[8+2*i],places=6)
                    self.assertAlmostEqual(point.y(),scene[9+2*i],places=6)

    @staticmethod
    def sharpness(image):
        edge=np.abs(np.diff(image[:,:,1].astype(np.float32),axis=1))
        return edge[160:200,275:365].mean(),edge[60:98,120:200].mean()

    def test_uncached_manual_playback_and_cached_export(self):
        p=self.project()
        p["_cache"]=dict(root=str(self.root/"cache"),limit_gb=.1,project_id="depth",enabled=True,
                         timeline_preview=True)
        item=p["effects"][0]
        with Renderer(p) as r:
            live=r.render(.5,640,360)
        with Renderer(dict(p,effects=[dict(item,lens={})])) as r:
            raw=r.render(.5,640,360)
        center,edge=self.sharpness(raw)
        def check(image):
            c,e=self.sharpness(image)
            self.assertGreater(c,center*.76)
            self.assertLess(e,edge*.42)
        check(live)
        prepare_preview(p,[(.45,.6)],width=640,height=360,fps=60)
        with Renderer(p) as r,patch.object(r,"render",side_effect=AssertionError("not a cache hit")):
            check(r.preview(.5,640,360,60))
        opts=dict(width=640,height=360,fps=24,codec="h264",quality="high")
        decoded=[]
        for idx in (0,1):
            movie=self.root/f"out{idx}.mp4"
            hits=[]
            export_video(p,movie,cache_progress=hits.append,**opts)
            self.assertEqual(hits[-1],float(idx))
            with av.open(str(movie)) as f:
                images=[im.to_ndarray(format="bgr24") for im in f.decode(video=0)]
            self.assertEqual(len(images),24)
            check(images[12])
            decoded.append(images[12])
        np.testing.assert_array_equal(*decoded)
        item["lens"]=dict(FOCUS,focus_angle=82.)
        self.assertEqual(preview_ranges(p,width=640,height=360,fps=60),[])


if __name__=="__main__":
    unittest.main()

