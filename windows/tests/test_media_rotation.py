"""v0.4.5 rotation in actual Swift snapshots, Qt pixels and persisted projects."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtGui import QImage, QColor
from engine import Renderer
from engine.inspection import frame_geometry
from engine.media_rotation import orient, project
from formats.rotation import evaluate, normalized, apply
from studio.document import Document, new_clip, new_project
from studio.storage import save, load
from studio.timeline_transfer import copy_to_overlay
from test_engine_video import make_video


class Rotation(unittest.TestCase):
    def test_original_quarter_turns_and_exposed_corners(self):
        image=QImage(120,80,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("green"))
        image.setPixelColor(0,0,QColor("red"))
        for step,xy in enumerate([(0,0),(79,0),(119,79),(0,119)]):
            turn=dict(quarterTurns=step)
            matrix=evaluate(turn,1.5)[2:]
            rotated=orient(image,(0,0,1,1),matrix)
            self.assertEqual(rotated.pixelColor(*xy),QColor("red"))
            px,py=project(matrix,.5/120,.5/80)
            self.assertEqual((int(px*rotated.width()),int(py*rotated.height())),xy)
            for degrees in (-45,-8.5,11.2,45):
                adjusted=evaluate(turn|dict(adjustment=degrees),1.5)[2:]
                result=orient(image,(0,0,1,1),adjusted)
                for x in (0,result.width()-1):
                    for y in (0,result.height()-1):
                        self.assertEqual(result.pixelColor(x,y).alpha(),255)
        self.assertEqual(normalized(dict(quarterTurns=-1,adjustment=78)),dict(quarterTurns=3,adjustment=45.))

    def test_clip_roundtrip_transfer_and_undo(self):
        with TemporaryDirectory() as td:
            path=Path(td)/"quadrants.mp4"
            make_video(path)
            doc=Document(new_project("Test",[new_clip(str(path),1.,source_duration=2.),
                      new_clip(str(path),1.,source_duration=2.,**{"in":1.})],320,180,24))
            a,b=doc.data["clips"]
            state=dict(quarterTurns=1,adjustment=-3.2)
            with doc.edit("向右旋转 90°"):
                apply(a,state,16/9)
            self.assertNotIn("media_rotation",b)
            info=frame_geometry(doc.data,.4,640,360)
            self.assertEqual(tuple(info["canvas_frame"][112:116]),evaluate(state,16/9)[2:])
            with Renderer(doc.data) as renderer:
                self.assertGreater(renderer.render(.4,320,180).std(),5)
            payload=doc.copy_selection([a])
            doc.choose(b)
            doc.paste_attributes(payload,["旋转与调平"])
            self.assertEqual(b["media_rotation"],state)
            doc.undo()
            a,b=doc.data["clips"]
            self.assertNotIn("media_rotation",b)
            overlay=copy_to_overlay(doc,a)
            self.assertEqual(overlay["media_rotation"],state)
            dest=Path(td)/"rotation.dogscproject"
            save(doc.data,dest,create=True)
            restored=load(dest)[0]
            self.assertEqual(restored["clips"][0]["media_rotation"],state)
            self.assertNotIn("media_rotation",restored["clips"][1])
            video=next(e for e in restored["effects"] if e["type"]=="video")
            self.assertEqual(video["media_rotation"],state)

    def test_centered_straighten_slider(self):
        from formats.rotation import slider_scale
        scale = slider_scale()
        self.assertEqual(scale(0,0),.5)
        self.assertEqual(scale(0,1),-45)
        self.assertEqual(scale(1,1),45)
        self.assertLess(scale(.6,1),3)
        for degree in (-23.8,-.1,0.,.1,33.4):
            self.assertAlmostEqual(scale(scale(degree,0),1),degree)

    def test_limiting_dimension(self):
        video=dict(type="video",shape="rectangle",video_aspect=9/16,w=1.,h=1.)
        apply(video,dict(quarterTurns=1),16/9)
        self.assertAlmostEqual(video["h"],1.)
        self.assertAlmostEqual(video["w"],(9/16)**2)
        apply(video,{},16/9)
        self.assertAlmostEqual(video["w"],1.)
        self.assertNotIn("media_rotation",video)
