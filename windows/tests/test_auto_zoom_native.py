"""Native DogSC pointer finalization with generated coordinates only."""
from pathlib import Path
import tempfile
import json
import unittest

from studio.document import new_clip,new_project,finish
from studio.zoom import plan,automatic_zoom
from studio.timeline_movement import end


class AutomaticZoomTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory(prefix="dogsc-zoom-")
        self.root=Path(td.name)
        self.addCleanup(td.cleanup)

    def track(self,name,events):
        path=self.root/name
        rows=[dict(time=t,location=dict(x=x,y=.5),kind=kind,**other)
              for t,x,kind,other in events]
        path.write_text("\n".join(json.dumps(x) for x in rows),encoding="utf8")
        return str(path)

    def test_outside_stop_inside_stop_and_filtered_toolbar(self):
        path=self.track("inside.jsonl",[(1.,.3,"leftClick",{}),(5.,.9,"leftClick",{})])
        clip=new_clip("take.mp4",6.,pointer=path)
        project=new_project("A",[clip],640,360,30)
        a=automatic_zoom(project,capture=True)
        self.assertEqual(len(a),1)
        self.assertAlmostEqual(a[0]["start"],.65)
        self.assertAlmostEqual(a[0]["x"],.3)
        self.assertAlmostEqual(end(a[0]),1.9)
        self.assertTrue(a[0]["automatic"])
        self.assertEqual(a[0]["easing"],"spring")
        only=self.track("one.jsonl",[(1.,.3,"leftClick",{})])
        clip["pointer"]=only
        self.assertFalse(automatic_zoom(project,capture=True))
        self.assertEqual(len(automatic_zoom(project,capture=True,stop_filtered=True)),1)
        clip["pointer"]=self.track("outside.jsonl",[(1.,.3,"leftClick",{}),(4.,.1,"rightClick",{"outsideCaptureClick":True})])
        self.assertEqual(len(automatic_zoom(project,capture=True)),1)

    def test_activity_hold_alignment_and_early_tail(self):
        events=[(.5,.33,"leftClick",{}),(1.,.4,"move",{}),(2.,.6,"move",{}),
                (3.,.7,"move",{}),(4.,.4,"move",{"keyboardActivity":"typing"})]
        path=self.track("active.jsonl",events)
        clip=new_clip("take.mp4",6.,pointer=path,offsets={"pointer":-.25})
        project=new_project("A",[clip],640,360,30,
                            style={"default_zoom_transition":.4,"default_zoom_easing":"quadratic"})
        a,=automatic_zoom(project,capture=True,stop_filtered=True)
        self.assertAlmostEqual(a["start"],.55)
        self.assertAlmostEqual(end(a),3.8)
        self.assertAlmostEqual(a["transition"],.4)
        self.assertEqual(a["easing"],"quadratic")
        a,=plan([(1.8,.5,.5)],2.)
        self.assertAlmostEqual(end(a),2.)
        self.assertAlmostEqual(a["exit_transition"],0.)
        self.assertAlmostEqual(a["preferred_exit"],.7)

    def test_idle_gap_preserves_separate_shots(self):
        path=self.track("idle.jsonl",[(1.,.3,"leftClick",{}),(4.,.7,"rightClick",{})])
        project=new_project("A",[new_clip("take.mp4",6.,pointer=path)],640,360,30)
        first,second=automatic_zoom(project,capture=True,stop_filtered=True)
        self.assertAlmostEqual(first["start"],.65)
        self.assertAlmostEqual(end(first),1.9)
        self.assertLess(finish(first),second["start"])
        self.assertAlmostEqual(second["start"],3.65)
        self.assertAlmostEqual(end(second),4.9)
        self.assertEqual([first["x"],second["x"]],[.3,.7])

    def test_each_retained_occurrence_has_its_own_clock(self):
        a=self.track("one.jsonl",[(.4,.3,"leftClick",{}),(1.9,.7,"rightClick",{})])
        b=self.track("two.jsonl",[(1.,.8,"leftClick",{}),(2.,.4,"rightClick",{})])
        clips=[new_clip("a.mp4",1.,speed=2.,pointer=a),
               new_clip("b.mp4",2.5,pointer=b),
               new_clip("a.mp4",2.,pointer=a)]
        data=new_project("A",clips,640,360,30)
        shots=automatic_zoom(data)
        self.assertEqual([round(s["x"],3) for s in shots],[.3,.8,.3])
        for clip,s in zip(clips,shots):
            self.assertGreaterEqual(s["start"],clip["start"])
            self.assertLessEqual(finish(s),finish(clip)+1e-8)
        self.assertAlmostEqual(shots[0]["start"],.4/2-.7*.18)
        self.assertAlmostEqual(shots[1]["start"],1.+1.-.7*.18)
        self.assertAlmostEqual(shots[2]["start"],3.5+.4-.7*.18)


if __name__=="__main__":
    unittest.main()
