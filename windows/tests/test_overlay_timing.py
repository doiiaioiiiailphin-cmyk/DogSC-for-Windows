"""Synthetic fixtures for v0.4.5 EditorTimelineOverlayTracks and SelectionReveal."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from engine.native_timeline import OverlayDrag, reveal
from studio import storage
from studio.timeline_selection import drag_overlay,finish_overlay
from test_clip_placement import session
from test_storage import make_video


class OverlayTimingTests(unittest.TestCase):
    def sample(self,doc,item,edge=None,delta=0.):
        operation=OverlayDrag(doc,item,edge)
        try:
            return operation.values(delta)
        finally:
            operation.close()

    def test_single_gap_limits_and_nearest_interval(self):
        doc=session()
        doc.add_effect("subtitle",0,.8,text="Before")
        cue=doc.add_effect("subtitle",1.,1.,text="Moving")
        doc.add_effect("subtitle",2.4,.8,text="After")
        doc.choose(cue)
        def moved(delta,edge=None):
            return self.sample(doc,cue,edge,delta)[cue["id"]]
        self.assertAlmostEqual(moved(-.8,"left")[0],.8)
        start,length=moved(.95,"right")
        self.assertAlmostEqual(start+length,2.4)
        self.assertAlmostEqual(moved(1.,"left")[1],.08)
        self.assertAlmostEqual(moved(.9)[0],1.4)
        self.assertAlmostEqual(moved(1.7)[0],3.2)
        self.assertEqual(moved(12.),(5.,1.))
        self.assertEqual(moved(-12.),(.8,1.))

    def test_mixed_group_includes_only_overlay_followers(self):
        doc=session()
        cue=doc.add_effect("subtitle",1.,1.,text="Moving")
        block=doc.add_effect("subtitle",2.4,.8,text="Other")
        layer=doc.add_effect("text",.8,.8,text="Title")
        later=doc.add_effect("subtitle",4.,.75,text="Moving 2")
        zoom=doc.add_effect("zoom",2.,1.,scale=1.5)
        doc.choose(cue,layer,later,zoom,doc.data["clips"][0])
        turn=OverlayDrag(doc,cue,None)
        self.addCleanup(turn.close)
        shifted=turn.values(.7)
        self.assertEqual(set(shifted),{cue["id"],layer["id"],later["id"]})
        # EditorSubtitleDragConstraints.forGroup uses a 0.5ms collision tolerance.
        for item in (cue,layer,later):
            self.assertAlmostEqual(shifted[item["id"]][0],item["start"]+.4005)
        self.assertAlmostEqual(turn.values(-4.)[layer["id"]][0],0.)
        self.assertNotIn(block["id"],shifted)
        self.assertEqual(turn.values(.7),shifted)
        turn.close()
        with self.assertRaises(ValueError):
            turn.values(0.)

    def test_source_bounds_and_freeze_headroom(self):
        doc=session()
        clip=doc.add_effect("video",1.5,1.,path="Generated.mp4",speed=2.,source_duration=3.,**{"in":.5})
        self.assertEqual(self.sample(doc,clip,"left",-1.)[clip["id"]],(1.25,1.25))
        self.assertEqual(self.sample(doc,clip,"right",1.)[clip["id"]],(1.5,1.25))
        clip.pop("source_duration")
        self.assertEqual(self.sample(doc,clip,"right",2.)[clip["id"]],(1.5,1.))
        clip["is_freeze"]=True
        self.assertEqual(self.sample(doc,clip,"right",7.)[clip["id"]],(1.5,8.))
        title=doc.add_effect("text",1.,1.,text="Generated",**{"in":.25})
        self.assertEqual(self.sample(doc,title,"left",-1.)[title["id"]],(0.,2.))

    def test_repeating_gif_preserves_prior_frames_on_leading_trim(self):
        from PIL import Image
        from engine.gif_frames import GifReader
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            path = Path(td)/"cycle.gif"
            a,b,c = [Image.new("RGB",(24,20),color) for color in ("red","green","blue")]
            a.save(path,save_all=True,append_images=[b,c],duration=[10,90,200],loop=0)
            reader = GifReader(path)
            stack.callback(reader.close)
            self.assertAlmostEqual(reader.duration,.30)
            self.assertEqual(reader.at(.005).pixelColor(0,0).red(),255)
            self.assertEqual(reader.at(.325).pixelColor(0,0).green(),128)
            d=session()
            item=d.add_effect("image",1.5,1.,path=str(path),speed=2.,**{"in":.12})
            d.choose(item)
            view=SimpleNamespace(doc=d,_overlay_drag=None)
            drag_overlay(view,item,"left",-.25)
            self.assertAlmostEqual(item["in"],.22)
            self.assertEqual(reader.at(item["in"]+.5),reader.at(.12))
            finish_overlay(view)

    def test_direct_reveal_and_active_coverage(self):
        doc=session()
        for kind,preferred in (("blur",1.5),("spotlight",1.5),("screen_effects",1.7),
                               ("image",1.5),("text",1.5),("subtitle",None),("audio",None)):
            item=doc.add_effect(kind,1.5,1.25)
            self.assertEqual(reveal(doc.data,item,.1),preferred)
            self.assertIsNone(reveal(doc.data,item,1.75))
            self.assertEqual(reveal(doc.data,item,2.75),preferred)
        short=doc.add_effect("screen_effects",3.,.12)
        self.assertAlmostEqual(reveal(doc.data,short,0.),3.06)

    def test_group_drag_undo_redo_and_both_project_readers(self):
        with tempfile.TemporaryDirectory(prefix="dogsc-timing-") as temp:
            folder=Path(temp)
            base=folder/"generated.mp4"
            make_video(base,640,360,6,30)
            doc=session(base)
            cue=doc.add_effect("subtitle",1.,1.,text="Moving")
            doc.add_effect("subtitle",2.4,.8,text="Other")
            title=doc.add_effect("text",.8,.8,text="Linked",layer=1)
            doc.choose(cue,title)
            before=doc._snapshot()
            timeline=SimpleNamespace(doc=doc,_overlay_drag=None)
            doc.begin("Fixture")
            try:
                for delta in (.1,.35,.7):
                    doc.rewind_gesture()
                    drag_overlay(timeline,doc.lookup(cue["id"]),None,delta)
            finally:
                finish_overlay(timeline)
            doc.commit()
            moved=doc._snapshot()
            doc.undo()
            self.assertEqual(doc._snapshot(),before)
            doc.undo(True)
            self.assertEqual(doc._snapshot(),moved)
            destination=folder/"Drag.dogscproject"
            storage.save(doc.data,destination,create=True)
            raw=json.loads((destination/"project.json").read_text("utf8"))
            self.assertEqual(raw["version"],28)
            for key in ("dogscWindows","edit","upstream"):
                raw.pop(key,None)
            official,notes=storage.import_mac(raw,destination)
            self.assertFalse(notes)
            for data in (storage.load(destination)[0],official):
                times={e["text"]:e["start"] for e in data["effects"]}
                self.assertAlmostEqual(times["Other"],2.4)
                self.assertAlmostEqual(times["Moving"],1.4005)
                self.assertAlmostEqual(times["Linked"],1.2005)


if __name__=="__main__":
    unittest.main()

