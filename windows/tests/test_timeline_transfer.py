"""Cross-track gestures and v28 round trips with generated clip clocks only."""
from __future__ import annotations
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE","1")
from PySide6.QtCore import QPoint,Qt
from PySide6.QtTest import QTest

from studio import storage
from studio.document import Document,new_clip,new_project,uid,finish,track
from studio.timeline_transfer import copy_to_overlay,transfer,organize_tracks,overlay_speed,primary_rate,primary_trim,Projection
from studio.sound_library import audio_lane
from test_storage import make_video
import test_timeline as timeline_fixture


def session(path="virtual.mp4",length=6.):
    a=new_clip(path,2.,source_duration=length,has_audio=False)
    b=new_clip(path,length-2.,source_duration=length,has_audio=False,**{"in":2.})
    return Document(new_project("Test",[a,b],640,360,30))


class TransferTests(unittest.TestCase):
    def test_lift_preserves_split_wav_gain_and_clip_mute_after_export_suppression(self):
        from engine.attachments import linked_effects
        for muted in (False,True):
            with self.subTest(muted=muted):
                doc=session()
                doc.data["style"]["system_volume"]=.82
                for clip in doc.data["clips"]:
                    clip.update(system_audio="system.wav",offsets={"system_audio":-.25})
                source=doc.data["clips"][0]
                source["muted"]=muted
                item=transfer(doc,source,.8)
                self.assertEqual(item["volume"],0. if muted else 1.)
                stem,=linked_effects(item)
                self.assertAlmostEqual(stem["start"],1.05)
                self.assertAlmostEqual(stem["duration"],1.75)
                self.assertAlmostEqual(stem["volume"],0. if muted else .82)
                restored=transfer(doc,item,1.)
                from engine.style import resolved_style
                stem,=linked_effects(restored,resolved_style(doc.data,restored))
                self.assertAlmostEqual(stem["volume"],0. if muted else .82)
                self.assertEqual(restored["system_audio"],"system.wav")

    def test_copy_uses_overlap_not_global_max_and_keeps_audio_sources(self):
        doc=session()
        a,b=doc.data["clips"]
        a.update(system_audio="system.wav",microphone="mic.wav",offsets={"microphone":-.25})
        doc.add_effect("image",3.,1.,layer=5,path="image.png")
        lower=doc.add_effect("text",0.,1.,layer=2,text="A")
        start=deepcopy(doc.data)
        item=copy_to_overlay(doc,a)
        self.assertEqual(item["type"],"video")
        self.assertEqual(item["layer"],lower["layer"]+1)
        self.assertEqual(item["volume"],0.)
        self.assertEqual((item["camera_mode"],item["video_aspect"]),("inset",9./16))
        self.assertEqual([x["path"] for x in item["audio_parts"]],["system.wav","mic.wav"])
        self.assertEqual(item["audio_parts"][1]["start"],.25)
        self.assertEqual(doc.data["clips"],start["clips"])
        self.assertEqual(doc.selection,[item["id"]])
        doc.undo()
        self.assertEqual(doc.data,start)
        doc.undo(True)
        self.assertEqual(doc.selected()[0]["id"],item["id"])

    def test_organize_uses_stable_media_priority_and_reuses_empty_spans(self):
        doc=session()
        text=doc.add_effect("text",.5,1.,text="A",layer=8)
        video=doc.add_effect("video",1.,1.,path="b.mp4",layer=8)
        motion=doc.add_effect("motion",.5,1.,path="v.mp4",html_path="m.dmhtml",layer=8)
        image=doc.add_effect("image",2.,2.,path="x.png",layer=9)
        sound=doc.add_effect("audio",1.,1.,path="a.wav",lane=1,audio_kind="effect")
        voice=doc.add_effect("audio",1.,1.,path="b.wav",lane=8,audio_kind="voiceover")
        music=doc.add_effect("audio",1.,1.,path="c.wav",lane=7,audio_kind="music")
        organize_tracks(doc)
        self.assertEqual([i["layer"] for i in (video,text,motion,image)],[0,1,2,0])
        self.assertEqual([i["lane"] for i in (voice,music,sound)],[0,1,2])
        self.assertEqual(audio_lane(doc,1.,1.,1),3)
        self.assertEqual(audio_lane(doc,3.,1.,1),1)
        doc.data["locks"]=["audio:1"]
        self.assertEqual(audio_lane(doc,3.,1.,1,respect_locks=True),0)

    def test_overlay_speed_preserves_exact_frames_or_fails_atomically(self):
        doc=session()
        item=doc.add_effect("video",1.,2.,path="b.mp4",layer=2,source_duration=3.,**{"in":1.})
        before=deepcopy(doc.data)
        with self.assertRaisesRegex(ValueError,"成片剩余时长不足"):
            overlay_speed(doc,item,.25)
        self.assertEqual(doc.data,before)
        for rate in (2.,.5,100.,1.):
            overlay_speed(doc,item,rate)
            self.assertAlmostEqual(item["duration"]*item["speed"],2.)
            self.assertAlmostEqual(item["in"],1.)
            self.assertEqual(doc.selection,[item["id"]])
        self.assertAlmostEqual(item["duration"],2.)

    def test_crossing_insert_cuts_original_title_once(self):
        d=session()
        d.add_effect("text",1.,2.,layer=2,text="Test")
        original=deepcopy(d.data)
        a=d.data["clips"][0]
        layer=transfer(d,a,.5)
        self.assertEqual(d.duration,4.)
        self.assertEqual(layer["id"],a["id"])
        self.assertEqual(layer["volume"],1.)
        restored=transfer(d,layer,.5)
        self.assertEqual(d.duration,6.)
        self.assertEqual([i["in"] for i in d.data["clips"]],[2.,0.,2.5])
        self.assertEqual([(e["text"],e["start"],e["duration"]) for e in d.data["effects"]],
                         [("Test",0.,.5),("Test",2.5,.5)])
        self.assertEqual(restored["id"],a["id"])
        d.undo()
        d.undo()
        self.assertEqual(d.data,original)

    def test_primary_rate_retimes_a_caption_on_original_clock(self):
        d=session()
        d.add_effect("subtitle",1.,2.,text="ABC")
        primary_rate(d,d.data["clips"][0],2.)
        self.assertEqual(d.duration,5.)
        self.assertEqual(d.data["clips"][0]["speed"],2.)
        self.assertEqual([(e["start"],e["duration"]) for e in d.data["effects"]],[(.5,2.)])

    def test_native_ripple_treats_continuous_sound_text_and_cut_video_separately(self):
        source=session()
        source.add_effect("audio",.5,5.,path="tone.wav",speed=1.,lane=0,
                          fade_in=.08,fade_out=.33,**{"in":.1})
        source.add_effect("text",.5,4.5,text="A",face="bold",layer=0)
        source.add_effect("video",.4,3.6,path="video.mp4",speed=1.,layer=1,
                          source_duration=5.,**{"in":.1})
        source.add_effect("marker",1.7,0.,text="A")
        source.add_effect("marker",2.2,0.,text="B")
        for left,at,length,cut,inpoint in ((True,3.,5.,2.,2.7),(False,1.5,5.5,1.5,1.7),
                                           (True,1.5,6.5,2.5,1.7),(False,2.5,6.5,2.5,1.7)):
            with self.subTest(left=left,at=at):
                doc=Document(deepcopy(source.data))
                clip=doc.data["clips"][int(left)]
                primary_trim(doc,clip,at,left)
                self.assertEqual(doc.duration,length)
                video1,title,audio,video2=doc.data["effects"]
                self.assertEqual([e["type"] for e in doc.data["effects"]],["video","text","audio","video"])
                self.assertEqual(title["duration"],length-1.5)
                self.assertEqual(audio["duration"],length-1.)
                self.assertAlmostEqual(video2["start"],cut)
                self.assertAlmostEqual(video2["in"],inpoint)
                self.assertAlmostEqual(finish(video1),min(2.,cut))
                if length>6.:
                    self.assertEqual([m["start"] for m in doc.data["markers"]],[1.7,2.7])
                self.assertEqual(doc.selection,[clip["id"]])
                doc.undo()
                self.assertEqual(doc.data,source.data)

    def test_lock_checks_only_affected_rows_before_any_commit(self):
        for lock,conflict in (("titles:0",True),("audio:2",True),("layer:1",True),
                              ("layer:0",False),("titles:1",False),("audio:1",False),("subtitle",False)):
            with self.subTest(lock=lock):
                doc=session()
                doc.add_effect("text",.5,4.,text="A",face="bold",layer=0)
                doc.add_effect("video",2.,2.,path="b.mp4",layer=1)
                doc.add_effect("audio",1.,3.,path="a.wav",lane=2)
                doc.data["locks"]=[lock]
                before=deepcopy(doc.data)
                count=len(doc.undo_stack)
                if conflict:
                    with self.assertRaisesRegex(ValueError,"已锁定"):
                        primary_trim(doc,doc.data["clips"][0],1.,False)
                    self.assertEqual(before,doc.data)
                    self.assertEqual(count,len(doc.undo_stack))
                else:
                    primary_trim(doc,doc.data["clips"][0],1.,False)
                    self.assertEqual(doc.duration,5.)

    def test_signed_layer_drag_and_compact_or_audio_swap_obey_destination_locks(self):
        from types import SimpleNamespace
        from studio.timeline_drop import Target,commit,lane_number
        from studio.timeline_menu import arrange
        doc=session()
        top=doc.add_effect("video",0.,1.,path="video.mp4",layer=2)
        lower=doc.add_effect("image",.2,1.,path="photo.png",layer=0)
        tone=doc.add_effect("audio",.4,1.,path="tone.wav",lane=2)
        doc.data["locks"]=["layer:0","audio:1"]
        tl=SimpleNamespace(doc=doc)
        commit(tl,Target("newLayerBelow",0.,None,None),top)
        self.assertEqual((top["layer"],lower["layer"]),(-1,0))
        self.assertEqual(lane_number("layer:-1","layer"),-1)
        wire=Projection(doc.data).run("baseline")
        self.assertEqual(wire["videoClips"][0]["layerIndex"],-1)
        before=deepcopy(doc.data)
        with self.assertRaisesRegex(ValueError,"锁定"):
            arrange(doc,tone,-1)
        self.assertEqual(doc.data,before)
        with self.assertRaisesRegex(ValueError,"锁定"):
            arrange(doc,doc.lookup(top["id"]),"back")
        self.assertEqual(doc.data,before)
        doc.data["locks"]=[]
        arrange(doc,doc.lookup(top["id"]),"front")
        self.assertEqual((doc.lookup(top["id"])["layer"],doc.lookup(lower["id"])["layer"]),(1,0))

    def test_short_main_layer_is_rejected_before_any_change(self):
        d=session()
        before=deepcopy(d.data)
        with self.assertRaisesRegex(ValueError,"主轨道剩余时长不足"):
            transfer(d,d.data["clips"][-1],.25)
        self.assertEqual(d.data,before)
        self.assertFalse(d.undo_stack)

    def test_saved_transferred_title_and_recording_reopen_in_both_formats(self):
        with tempfile.TemporaryDirectory(prefix="dogsc-transfer-") as td:
            root=Path(td)
            path=root/"synthetic-base.mp4"
            make_video(path,640,360,6,30)
            d=session(path)
            title=d.add_effect("text",0.,1.,text="Fixture",face="bold",w=.4,x=.37,y=.29,layer=0,rotation=14.)
            primary=transfer(d,title,2.,cache_dir=root)
            self.assertTrue(Path(primary["path"]).is_file())
            self.assertTrue(primary["inserted_image"])
            self.assertEqual(d.duration,7.)
            layer=copy_to_overlay(d,d.data["clips"][0])
            target=root/"transfer.dogscproject"
            storage.save(d.data,target,create=True)
            wire=json.loads((target/"project.json").read_text("utf8"))
            self.assertNotIn(str(root),json.dumps(wire,ensure_ascii=False).replace("\\\\","\\"))
            self.assertEqual(wire["timeline"]["sourceSequence"]["segments"][1]["media"]["overlayOrigin"]
                             ["sticker"]["_0"]["titleCard"]["text"],"Fixture")
            self.assertIn("mainTrackStyle",wire["timeline"]["videoClips"][0])
            self.assertEqual(wire["timeline"]["videoClips"][0]["recordingSourceID"],layer["recording_id"])
            direct,notes=storage.import_mac(wire,target)
            self.assertFalse(notes)
            for data in (storage.load(target)[0],direct):
                with self.subTest(native=data is direct):
                    self.assertEqual(data["clips"][1]["overlay_origin"]["text"],"Fixture")
                    clone=Document(data)
                    title=transfer(clone,clone.data["clips"][1],.1,cache_dir=root)
                    self.assertEqual(title["type"],"text")
                    self.assertEqual(title["text"],"Fixture")
                    self.assertEqual(title["rotation"],14.)
                    self.assertAlmostEqual(title["x"],.37)
                    self.assertAlmostEqual(clone.duration,6.)
                    self.assertTrue(Path(title["path"]).is_relative_to(target))
                    self.assertNotIn("synthetic-base.mp4",json.dumps(Projection(clone.data).timeline))


class TimelineDropTests(unittest.TestCase):
    def setUp(self):
        self.case=timeline_fixture.TimelineTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.d=self.case.doc
        self.t=self.case.t
        self.t.resize(1920,309)
        self.case.refresh()

    def point(self,key,time):
        box=next(rect for row,rect in self.t.track_rects if row==key)
        return QPoint(round(self.t.x(time)),int(box.center().y()))

    def test_real_main_lift_and_return_are_single_undo_steps(self):
        t,d=self.t,self.d
        errors=[]
        t.editError.connect(errors.append)
        initial=deepcopy(d.data)
        count=len(d.undo_stack)
        self.case.drag(self.point("screen",.62),self.point("subtitle",1.2))
        item,=d.selected()
        self.assertEqual(item["type"],"video")
        self.assertAlmostEqual(item["start"],.58,delta=.006)
        self.assertAlmostEqual(d.duration,7.2)
        self.assertEqual(len(d.undo_stack),count+1)
        self.case.drag(self.point("sticker",item["start"]+.62),self.point("screen",.62))
        self.assertEqual(track(d.selected()[0]),"screen")
        self.assertEqual(d.selected()[0]["id"],initial["clips"][0]["id"])
        self.assertAlmostEqual(d.duration,9.)
        self.assertEqual(len(d.undo_stack),count+2)
        self.assertFalse(errors)
        d.undo()
        d.undo()
        self.assertEqual(d.data,initial)

    def test_control_retime_stages_original_clock_and_commits_only_on_release(self):
        t,d=self.t,self.d
        initial=deepcopy(d.data)
        undo=len(d.undo_stack)
        a=self.point("screen",1.79)
        b=self.point("screen",.89)
        t.snapping=False
        left=Qt.MouseButton.LeftButton
        ctrl=Qt.KeyboardModifier.ControlModifier
        QTest.mousePress(t,left,ctrl,a)
        QTest.mouseMove(t,self.point("screen",3.))
        self.assertEqual(t.primary_draft.rate,1.)
        QTest.mouseMove(t,self.point("screen",0.))
        self.assertAlmostEqual(t.primary_draft.rate,100.)
        QTest.mouseMove(t,b)
        self.case.refresh()
        self.assertAlmostEqual(t.primary_draft.rate,2.,delta=.02)
        self.assertEqual(d.data,initial)
        self.assertEqual(len(d.undo_stack),undo)
        second=next(e for _,e in t.slots if e["id"]==initial["clips"][1]["id"])
        self.assertAlmostEqual(second["start"],.9,delta=.006)
        QTest.mouseRelease(t,left,ctrl,b)
        self.assertIsNone(t.primary_draft)
        self.assertEqual(len(d.undo_stack),undo+1)
        self.assertAlmostEqual(d.duration,8.1,delta=.006)
        self.assertAlmostEqual(d.data["clips"][1]["in"],1.8)
        d.undo()
        self.case.refresh()
        self.assertEqual(d.data,initial)
        QTest.mousePress(t,left,ctrl,a)
        QTest.mouseMove(t,b)
        t.cancel_drag()
        QTest.mouseRelease(t,left,ctrl,b)
        self.assertIsNone(t.primary_draft)
        self.assertEqual(d.data,initial)
        self.assertEqual(len(d.undo_stack),undo)

    def test_disjoint_reorder_tracks_audio_and_captions_and_has_one_undo(self):
        from studio.timeline_transfer import remove_selection
        t,d=self.t,self.d
        d.add_effect("audio",5.4,.6,path="tone.wav",lane=0,speed=1.,**{"in":.25})
        d.add_effect("subtitle",7.7,.7,text="end")
        t.snapping=False
        d.choose(d.data["clips"][0],d.data["clips"][2])
        self.case.refresh()
        count=len(d.undo_stack)
        original=deepcopy(d.data)
        chosen=d.selection[:]
        a=self.point("screen",.62)
        b=self.point("screen",2.)
        QTest.mousePress(t,Qt.MouseButton.LeftButton,pos=a)
        QTest.mouseMove(t,b)
        draft=t.primary_draft
        self.assertEqual(draft.index,2)
        self.assertEqual(d.data,original)
        self.assertEqual([c["in"] for c in draft.view.data["clips"]],[1.8,7.2,0.,5.1])
        projected=deepcopy(draft.view.data)
        QTest.mouseMove(t,self.point("screen",2.05))
        self.assertIs(t.primary_draft,draft)
        QTest.mouseRelease(t,Qt.MouseButton.LeftButton,pos=b)
        self.assertEqual(d.data,projected)
        self.assertEqual(d.selection,chosen)
        self.assertEqual(len(d.undo_stack),count+1)
        self.assertAlmostEqual(d.position,5.1)
        first,last,early,sound=d.data["effects"]
        self.assertAlmostEqual(first["start"],.02)
        self.assertAlmostEqual(last["start"],3.8)
        self.assertAlmostEqual(early["start"],5.15)
        self.assertAlmostEqual(sound["start"],7.2)
        self.assertEqual(sound["in"],.25)
        remove_selection(d)
        self.assertEqual([c["in"] for c in d.data["clips"]],[1.8,7.2])
        self.assertEqual([e["text"] for e in d.data["effects"]],["测试范围","end"])
        self.assertEqual(len(d.undo_stack),count+2)
        d.undo()
        self.assertEqual(d.data,projected)
        self.assertEqual(d.selection,chosen)
        d.undo()
        self.assertEqual(d.data,original)
        self.assertEqual(d.selection,chosen)

    def test_group_delete_keeps_last_cut_is_atomic_and_single_delete_selects_neighbor(self):
        from studio.timeline_transfer import remove_selection
        d=self.d
        earlier=d.data["effects"][0]
        d.choose(*d.data["clips"],earlier)
        original=deepcopy(d.data)
        selected=d.selection[:]
        count=len(d.undo_stack)
        with self.assertRaisesRegex(ValueError,"至少保留"):
            remove_selection(d,keep_last=False)
        self.assertEqual(d.selection,selected)
        self.assertEqual(d.data,original)
        self.assertEqual(len(d.undo_stack),count)
        remove_selection(d)
        self.assertEqual([c["id"] for c in d.data["clips"]],[original["clips"][-1]["id"]])
        self.assertFalse(d.selection)
        self.assertEqual(len(d.undo_stack),count+1)
        d.undo()
        self.assertEqual(d.selection,selected)
        self.assertEqual(d.data,original)
        d.position=5.
        remove_selection(d,[d.data["clips"][1]])
        self.assertEqual(d.selection,[original["clips"][2]["id"]])
        self.assertEqual(d.position,5.)

    def test_context_retime_rebinds_to_current_selection_and_refreshes_receiver(self):
        from studio.timeline_menu import context_items
        d=self.d
        d.choose(d.data["clips"][-1])
        signals=[]
        self.t.selected.connect(lambda:signals.append(d.selected()[0]))
        initial=d.data["clips"][0]
        options=next(row[1] for row in context_items(self.case.editor,initial,1.) if row and row[0]=="片段速度")
        next(row[1] for row in options if row and row[0]=="2×")()
        current=d.data["clips"][0]
        self.assertIsNot(current,initial)
        self.assertEqual(current["speed"],2.)
        self.assertEqual(len(signals),1)
        self.assertIs(signals[0],current)

    def test_handle_and_canceled_lift_cannot_transfer(self):
        d,t=self.d,self.t
        state=deepcopy(d.data)
        QTest.mousePress(t,Qt.MouseButton.LeftButton,pos=self.point("screen",.62))
        QTest.mouseMove(t,self.point("subtitle",.62))
        self.assertEqual(t.drop_target.kind,"toOverlay")
        t.cancel_drag()
        QTest.mouseRelease(t,Qt.MouseButton.LeftButton,pos=self.point("subtitle",.62))
        self.assertIsNone(t.drop_target)
        self.assertEqual(d.data,state)
        start=self.point("screen",1.79)
        end=self.point("subtitle",1.3)
        change=(end.x()-start.x())/t.pps
        self.case.drag(start,end)
        self.assertEqual(len(d.data["clips"]),4)
        # EditorTimelinePrimaryEditing.updatePrimaryTrim applies the capture
        # frame grid when the pointer did not acquire an exact magnetic target.
        expected=round((1.8+change)*30)/30
        self.assertAlmostEqual(d.data["clips"][0]["duration"],expected)
        self.assertAlmostEqual(d.position,expected)
        self.assertAlmostEqual(d.data["clips"][1]["in"],1.8)
        self.assertFalse([e for e in d.data["effects"] if e["type"]=="video"])
        d.undo()
        self.case.refresh()
        start=self.point("screen",1.825)
        end=self.point("subtitle",2.3)
        change=(end.x()-start.x())/t.pps
        self.case.drag(start,end)
        expected=round((1.8+change)*30)/30
        self.assertAlmostEqual(d.data["clips"][1]["in"],expected)
        self.assertAlmostEqual(d.data["clips"][1]["duration"],5.1-expected)
        self.assertAlmostEqual(d.data["clips"][1]["start"],1.8)
        self.assertAlmostEqual(d.position,1.8)
        self.assertFalse([e for e in d.data["effects"] if e["type"]=="video"])


if __name__=="__main__":
    unittest.main()

