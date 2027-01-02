"""Only in-process Qt events and synthetic clips, no native/global drag session."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtCore import QMimeData,QPoint,QPointF,QRectF,Qt,QUrl,QObject,Signal
from PySide6.QtGui import QDragEnterEvent,QDragMoveEvent,QDragLeaveEvent,QDropEvent,QImage
from PySide6.QtWidgets import QApplication,QListWidgetItem

from studio.asset_bin import MediaList,DURATION,PATH
from studio.document import Document,new_clip,new_project
from studio.timeline import Timeline,MOVEMENT_MIME
from studio.timeline_incoming import InsertionGap,Item,wave_samples,clock
from studio.title_library import TitleTile,TITLE_MIME

APP=QApplication.instance() or QApplication([])
KEYS=(Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier)


class Samples(QObject):
    ready=Signal()
    def __init__(self):
        super().__init__()
        self.paths=[]
        self.image=QImage(160,90,QImage.Format.Format_RGB888)
        self.image.fill(0x173669)

    def get(self,path,*a,duration=None):
        self.paths.append(str(path))
        if duration is not None:return np.linspace(.1,.6,80)
        return self.image


class Enter(QDragEnterEvent):
    def source(self):return self.origin


class Move(QDragMoveEvent):
    def source(self):return self.origin


class Drop(QDropEvent):
    def source(self):return self.origin


class ProjectedEdit(unittest.TestCase):
    def test_projection_is_duration_preserving_at_crossing_and_tail(self):
        tl=SimpleNamespace(pps=100.,duration=9.,x=lambda at:120.+100*at)
        for invalid in (0.,-1.,float("nan"),float("inf"),None):
            self.assertIsNone(InsertionGap.make(tl,2.,invalid))
        g=InsertionGap.make(tl,2.,.5)
        r=QRectF(220.,1.,300.,40.)
        self.assertEqual(g.pieces(r,1.,4.),((r.adjusted(0,0,50,0),None),))
        self.assertEqual(g.pieces(r,1.,4.,True),(
            (r,QRectF(220,1,100,40)),(r.translated(50,0),QRectF(370.,1.,200.,40.))))
        recorded=InsertionGap.make(tl,2.,.5,True)
        self.assertEqual(recorded.pieces(r,1.,4.),g.pieces(r,1.,4.,True))
        self.assertEqual(g.pieces(r,2.,4.),((r.translated(50,0),None),))
        self.assertEqual(g.pieces(r,1.,2.),((r,None),))
        tail=InsertionGap.make(tl,9.,5.)
        self.assertAlmostEqual(tail.reserve,126.)
        self.assertEqual(tail.leading,894.)
        self.assertEqual(tail.pieces(r,1.,4.),((r.translated(-126,0),None),))
        self.assertEqual(InsertionGap.make(tl,12.,.1).reserve,10.)
        self.assertEqual(r,QRectF(220,1,300,40))

    def test_marked_envelope_uses_only_visible_samples(self):
        samples=np.linspace(0,1,100,endpoint=False)
        cropped=wave_samples(samples,(2.,6.),10.,800.,400.)
        self.assertEqual(len(cropped),100)
        np.testing.assert_allclose(cropped[[0,-1]],[.2,.39])
        # RecordingSourcePresentation.duration uses truncated, total minutes.
        self.assertEqual(Item("audio","A",2.).label(1.8),"A · 0:01")
        self.assertEqual(clock(3600.75),"60:00")
        self.assertFalse(len(wave_samples(samples,(float("nan"),2.),4.,120.,60.)))

    def test_overlay_camera_flag_is_not_an_audio_source_path(self):
        from studio.monitor import Monitor
        source=dict(type="video",camera=True,system_audio=False,path="screen.mp4",
                    audio_parts=[{"path":"source.wav"}])
        state=SimpleNamespace(snapshot=dict(style={},clips=[],effects=[source]),
                              closed=False,audio_key="unchanged")
        with patch("studio.monitor.fingerprint",return_value="unchanged") as sig, \
                patch("studio.monitor.file_signature",return_value=(5,128,11)):
            Monitor._mix_audio(state)
        self.assertEqual(sig.call_args.args[0][3],{"screen.mp4":(5,128,11),"source.wav":(5,128,11)})


class DragFeedback(unittest.TestCase):
    def setUp(self):
        self.path=str(Path.cwd()/"fixture-drag.mp4")
        self.doc=Document(new_project("Test",[new_clip(self.path,9.,source_duration=9.)],1280,720))
        self.doc.add_effect("subtitle",1.,6.,text="Drag test")
        self.doc.choose()
        self.samples=Samples()
        self.t=Timeline(self.doc,self.samples)
        self.t.resize(1240,360)
        self.t.show()
        self.draw()
        settings=SimpleNamespace(value=lambda key,default=None,**_:default,contains=lambda key:False)
        self.bin=MediaList(self.samples,settings,{})
        self.source=None

    def tearDown(self):
        for obj in [self.t,self.bin]:
            obj.close()
            obj.deleteLater()
        APP.processEvents()

    def draw(self):
        self.t.repaint()
        APP.processEvents()
        return self.t.grab().toImage()

    def point(self,key,at):
        y=next(r.center().y() for k,r in self.t.track_rects if k==key)
        return QPoint(round(self.t.x(at)),round(y))

    def event(self,typ,point):
        e=typ(QPointF(point) if typ==Drop else point,Qt.DropAction.CopyAction,self.mime,*KEYS)
        e.origin=self.source
        {Enter:self.t.dragEnterEvent,Move:self.t.dragMoveEvent,Drop:self.t.dropEvent}[typ](e)
        self.draw()
        return e.isAccepted()

    def enter(self,path=None,duration=None,span=None,*,external=False,mime=None,source=None):
        self.mime=mime if mime is not None else QMimeData()
        self.source=source
        if path:
            self.mime.setUrls([QUrl.fromLocalFile(path)])
            if not external:
                self.source=self.bin
                row=QListWidgetItem("Fixture",self.bin)
                row.setData(PATH,path)
                row.setData(DURATION,duration)
                if span is not None:self.bin.spans[path]=span
        self.assertTrue(self.event(Enter,self.point("screen",3.)))

    def clean(self):
        for obj in (self.t.drag_line,self.t.snap_line,self.t.incoming.gap,
                    self.t.incoming.item,self.t.incoming.target,self.t.incoming.job):
            self.assertIsNone(obj)
        self.assertEqual(self.t.incoming.lift.state().name,"Stopped")

    def test_projection_retargets_and_leaves_without_edit(self):
        before=deepcopy(self.doc.data)
        initial=self.draw()
        self.enter(self.path,9.,(1.,2.75))
        self.assertTrue(self.event(Move,self.point("screen",3.)))
        g=self.t.incoming.gap
        self.assertTrue(g.splits)
        self.assertAlmostEqual(g.advance,1.75*self.t.pps)
        self.assertEqual(self.t.incoming.item.duration,1.75)
        self.assertTrue(self.event(Move,self.point("screen",9.)))
        self.assertGreater(self.t.incoming.gap.reserve,0.)
        self.assertFalse(self.event(Move,self.point("subtitle",2.)))
        self.assertIsNone(self.t.incoming.gap)
        self.assertIsNone(self.t.drag_line)
        self.assertTrue(self.event(Move,self.point("sticker",3.)))
        self.assertEqual(self.t.incoming.target,"layer:0")
        self.assertIsNone(self.t.incoming.gap)
        self.t.dragLeaveEvent(QDragLeaveEvent())
        self.clean()
        self.assertEqual(initial,self.draw())
        self.assertEqual(before,self.doc.data)

    def test_drop_clears_preview_before_exactly_one_signal(self):
        calls=[]
        self.t.dropSpan.connect(lambda *a:calls.append((a,self.t.incoming.item)))
        self.enter(self.path,9.,(1.,2.5))
        pt=self.point("screen",3.)
        self.assertTrue(self.event(Move,pt))
        at=self.t.drag_line
        self.assertTrue(self.event(Drop,pt))
        self.clean()
        self.assertEqual(calls,[((self.path,at,"screen",(1.,2.5)),None)])

    def test_temporary_reveal_never_writes_folded_hidden_or_locks(self):
        self.doc.add_effect("audio",0.,5.,path="generated.wav",lane=0)
        self.t.folded.add("audio")
        self.doc.data["hidden"].append("music")
        self.doc.data["locks"].append("audio:1")
        self.draw()
        original=deepcopy(self.doc.data)
        rows=[(r.key,r.collapsed) for r in self.t._projected]
        self.enter(str(Path.cwd()/"fixture.wav"),5.,(1.,4.))
        self.assertTrue(self.event(Move,self.point("screen",3.)))
        self.assertEqual(self.t.incoming.audio_lane,2)
        self.assertIn(2,[r.audio_lane for r in self.t._projected])
        self.assertTrue(self.event(Move,self.point("screen",9.)))
        self.assertAlmostEqual(self.t.drag_line,8.75)
        self.assertEqual(self.t.incoming.audio_lane,0)
        self.t.dragLeaveEvent(QDragLeaveEvent())
        self.clean()
        self.draw()
        self.assertEqual(rows,[(r.key,r.collapsed) for r in self.t._projected])
        self.assertIn("audio",self.t.folded)
        self.assertEqual(self.doc.data,original)

    def test_title_and_movement_never_open_an_insertion_gap(self):
        title=TitleTile(None,"bold")
        try:
            mime=QMimeData()
            mime.setData(TITLE_MIME,b"bold")
            self.enter(mime=mime,source=title)
            self.assertTrue(self.event(Move,self.point("screen",3.)))
            self.assertIsNone(self.t.incoming.gap)
            self.assertTrue(self.event(Move,self.point("sticker",3.)))
            self.assertEqual(self.t.incoming.item.name,title.text())
            self.t.dragLeaveEvent(QDragLeaveEvent())
            self.clean()
        finally:
            title.deleteLater()
        mime=QMimeData()
        mime.setData(MOVEMENT_MIME,b"hold")
        self.enter(mime=mime)
        self.assertTrue(self.event(Move,self.point("subtitle",2.)))
        self.assertEqual(self.t.incoming.target,"screen")
        self.assertIsNone(self.t.incoming.gap)
        self.t.hide()
        self.clean()

    def test_sticker_drag_preserves_overlay_and_uses_poster(self):
        from studio.ink_library import items
        from studio.ink_shelf import StickerTile
        record=items()["ink.arrow.minimal"]
        shelf=SimpleNamespace(personal=SimpleNamespace(data={"stars":[]}))
        tile=StickerTile(shelf,record,73)
        try:
            mime=QMimeData()
            mime.setData(TITLE_MIME,tile.key.encode("ascii"))
            self.enter(mime=mime,source=tile)
            self.assertEqual(self.t.incoming.item.name,record["title"])
            self.assertFalse(self.t.incoming.item.poster.isNull())
            self.assertIsNone(self.t.incoming.gap)
            self.assertTrue(self.event(Move,self.point("sticker",9.)))
            self.assertAlmostEqual(self.t.drag_line,8.75)
            calls=[]
            self.t.dropTitle.connect(lambda *args:calls.append(args))
            self.assertTrue(self.event(Drop,self.point("sticker",9.)))
            self.assertEqual(calls,[({"stickerID":tile.key,"layer":0},8.75)])
            self.clean()
        finally:
            tile.deleteLater()

    def test_dynamic_title_scene_role_preview_and_drop(self):
        from studio.title_shelf import SceneTile, art
        shelf=SimpleNamespace(ui=None,posters={})
        calls=[]
        self.t.dropTitle.connect(lambda *args:calls.append(args))
        for main in (False,True):
            scene=next(k for k,v in art.SCENES.items() if v["overlay"]!=main)
            tile=SceneTile(shelf,scene=scene)
            try:
                mime=QMimeData()
                mime.setData(TITLE_MIME,tile.face.encode("ascii"))
                self.enter(mime=mime,source=tile)
                self.assertTrue(self.event(Move,self.point("screen",3.)))
                self.assertEqual(self.t.incoming.gap is not None,main)
                if main:
                    self.assertTrue(self.t.incoming.gap.splits)
                self.assertTrue(self.event(Drop,self.point("screen",9.)))
                spec,at=calls[-1]
                self.assertEqual(spec["on_main"],main)
                self.assertAlmostEqual(at,9. if main else max(0.,9.-tile.title_duration))
            finally:
                tile.deleteLater()

    def test_external_hover_never_opens_unknown_file(self):
        path=str(Path.cwd()/"untrusted.mp4")
        with patch("studio.media.probe",side_effect=AssertionError("external hover")):
            self.enter(path,external=True)
            self.assertTrue(self.event(Move,self.point("screen",3.)))
            self.assertIsNone(self.t.incoming.job)
            self.assertEqual(self.t.incoming.item.path,"")
            self.assertIsNone(self.t.incoming.gap)
            self.assertNotIn(path,self.samples.paths)
            self.assertFalse(self.event(Drop,self.point("subtitle",3.)))
            self.clean()

    def test_stale_metadata_ignored_after_leave(self):
        with patch("studio.jobs.Job") as job:
            self.enter(str(Path.cwd()/"other.mp4"))
            self.assertTrue(self.event(Move,self.point("screen",3.)))
            ready=job.call_args.args[1]
            self.t.dragLeaveEvent(QDragLeaveEvent())
            job.return_value.cancel.assert_called_once()
            self.enter(str(Path.cwd()/"new.png"))
            self.assertTrue(self.event(Move,self.point("screen",4.)))
            ready(dict(duration=90.))
            self.assertEqual(self.t.incoming.item.duration,3.)
            self.t.dragLeaveEvent(QDragLeaveEvent())
            self.clean()


if __name__=="__main__":unittest.main()

