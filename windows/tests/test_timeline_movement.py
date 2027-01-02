"""Stock RecorderCore timing, TimelineZoomDiagram and synthetic Qt drag tests."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from PySide6.QtCore import Qt

from test_timeline import APP, CLICK, MOD, Samples, QPoint, QTest, Timeline
from test_storage import make_video
from engine.native_motion import shot
from engine.native_timeline import zoom_mark
from formats import load_mac
from formats.common import uuid_for
from studio.document import Document, new_project, new_clip
from studio.storage import load, save
from studio.timeline_movement import camera_title, edit, end, length


def fixture(path="synthetic.mp4",kind="zoom"):
    data=new_project("Fixture",[new_clip(path,9.,source_width=640,source_height=360)],640,360,30)
    for t in (.5,5.):
        data["effects"].append(shot(data,"tilt" if kind=="tilt" else "hold",t,end=t+1.5))
    return Document(data)


class TimelineMovementTests(unittest.TestCase):
    def test_split_zoom_boundaries_and_dormant_return(self):
        # RecorderCore.EditorTimelineMath.split rejects pieces shorter than .16.
        doc=fixture()
        before,other=doc.data["effects"]
        doc.choose(before)
        for time in (.52,.65,1.85,2.01,2.5,4.):
            self.assertIsNone(doc.split_target(time))
            doc.split(time)
        self.assertEqual(len(doc.data["clips"]),1)
        self.assertEqual(doc.data["effects"],[before,other])
        doc.split(.8)
        left,right,unchanged=doc.data["effects"]
        self.assertIs(unchanged,other)
        self.assertEqual(left["id"],before["id"])
        self.assertEqual(doc.selection,[right["id"]])
        self.assertAlmostEqual(left["transition"],.7)
        self.assertAlmostEqual(end(left),.8)
        self.assertAlmostEqual(left["exit_transition"],0.)
        self.assertAlmostEqual(left["preferred_exit"],.7)
        self.assertAlmostEqual(end(right),2.)
        doc.delete()
        self.assertAlmostEqual(end(left),.8)
        self.assertAlmostEqual(left["exit_transition"],.7)
        doc.undo()
        self.assertEqual(doc.data["effects"][0]["exit_transition"],0.)
        self.assertEqual(doc.selection,[right["id"]])
        doc.undo()
        self.assertEqual(doc.data["effects"],[before,other])

    def test_split_non_hold_shares_movement_group(self):
        for mode in ("push","pull"):
            doc=fixture()
            motion=shot(doc.data,mode,2.9)
            doc.data["effects"]=[motion]
            t=motion["start"]+length(motion)*.5
            doc.split(t,motion)
            left,right=doc.data["effects"]
            self.assertEqual(left["group_id"],right["group_id"])
            self.assertEqual(left["pace"],mode)
            self.assertAlmostEqual(end(left),right["start"])
            self.assertAlmostEqual(end(right),end(motion))

    def test_split_3d_and_camera_sample_the_pose_at_the_playhead(self):
        # EditorTimelineMotionEditing.splitMotionClip samples the original track.
        doc=fixture(kind="tilt")
        shot3d=doc.data["effects"][0]
        shot3d["screen_entrance"]="左侧"
        doc.choose(shot3d)
        self.assertIsNone(doc.split_target(.5498))
        self.assertIsNotNone(doc.split_target(.55))
        doc.split(.8)
        left,right,other=doc.data["effects"]
        self.assertEqual(left["screen_entrance"],"左侧")
        self.assertNotIn("screen_entrance",right)
        self.assertAlmostEqual(left["transition"],.3)
        self.assertAlmostEqual(right["transition"],.4)
        self.assertNotEqual(left["yaw"],shot3d["yaw"])
        self.assertEqual(right["yaw"],shot3d["yaw"])
        doc.delete()
        self.assertAlmostEqual(left["exit_transition"],.7)
        cam=dict(type="camera_motion",id=uuid_for("camera"),start=.5,duration=2.1,transition=.6,
                 shape="fullscreen",exit_transition=.6,group_id=uuid_for("linked"))
        doc.data["camera_motion"]=[cam]
        doc.choose(cam)
        doc.split(.72)
        a,b=doc.data["camera_motion"]
        self.assertNotIn(cam["id"],{a["id"],b["id"]})
        self.assertEqual(a["group_id"],b["group_id"])
        self.assertNotAlmostEqual(a["size"],b["size"])
        self.assertAlmostEqual(a["transition"],.22)
        self.assertAlmostEqual(b["transition"],.38)
        self.assertAlmostEqual(end(a),b["start"])
        self.assertEqual(a["exit_transition"],0.)
        doc.delete()
        self.assertAlmostEqual(a["exit_transition"],.6)
        self.assertAlmostEqual(end(a),.72)

    def test_profile_is_native_cubic(self):
        # EditorTimelineMotionMarks.TimelineZoomDiagram and TimelineZoomProfile.
        for pace in ("hold","push","pull"):
            show,icon,inset,room,path=zoom_mark(500,26,1.5,.7,.7,pace,False,True)
            self.assertTrue(show and icon)
            self.assertEqual((inset,room),(11,57))
            self.assertAlmostEqual(path.elementAt(0).x,76.)
            self.assertAlmostEqual(path.elementAt(0).y,26*(.31 if pace=="pull" else .69))
            self.assertAlmostEqual(path.currentPosition().x(),392.)
            self.assertAlmostEqual(path.currentPosition().y(),26*.69)
            self.assertTrue(path.elementAt(1).isCurveTo())
        self.assertTrue(zoom_mark(7,26,1.,.7,.7,"hold",False,False)[-1].isEmpty())
        self.assertFalse(zoom_mark(8,26,1.,.7,.7,"hold",False,False)[-1].isEmpty())
        self.assertEqual(zoom_mark(43,26,1.,.7,.7,"hold",False,False)[:2],(True,False))

    def test_touch_retain_intent_and_separate_in_both_lanes(self):
        for lane in ("zoom","tilt"):
            doc=fixture(kind=lane)
            first,second=doc.data["effects"]
            edit(doc,second,None,-3.)
            self.assertAlmostEqual(end(first),second["start"])
            self.assertEqual(first["exit_transition"],0.)
            self.assertAlmostEqual(first["preferred_exit"],.7)
            self.assertAlmostEqual(length(first),1.5)
            edit(doc,second,None,1.5)
            self.assertAlmostEqual(first["exit_transition"],.7)
            self.assertAlmostEqual(length(first),1.5)
            doc.undo()
            self.assertEqual(doc.data["effects"][0]["exit_transition"],0.)
            doc.undo(redo=True)
            self.assertAlmostEqual(doc.data["effects"][0]["exit_transition"],.7)

    def test_last_edge_does_not_shorten_authored_end(self):
        doc=fixture()
        last=doc.data["effects"][-1]
        edit(doc,last,None,9.)
        self.assertAlmostEqual(end(last),9.)
        self.assertAlmostEqual(length(last),1.5)
        self.assertAlmostEqual(last["exit_transition"],0.)
        self.assertAlmostEqual(last["preferred_exit"],.7)
        edit(doc,last,None,-1.)
        self.assertAlmostEqual(end(last),8.)
        self.assertAlmostEqual(last["exit_transition"],.7)
        doc.trim(last,7.5,False)
        self.assertAlmostEqual(end(last),7.5)
        self.assertAlmostEqual(last["start"],6.5)
        doc.trim(last,7.2,True)
        self.assertAlmostEqual(last["start"],7.2)
        self.assertAlmostEqual(length(last),.3)
        self.assertAlmostEqual(end(last),7.5)

    def test_grouped_3d_and_camera_use_same_press_origin(self):
        doc=fixture(kind="tilt")
        first=doc.data["effects"][0]
        first["group_id"]=uuid_for("linked")
        camera=dict(type="camera_motion",id=uuid_for("camera"),start=.5,duration=2.1,transition=.53,
                    shape="fullscreen",exit_transition=.6,group_id=first["group_id"])
        doc.data["camera_motion"]=[camera]
        self.assertIn("镜头",camera_title(camera))
        doc.begin("test")
        for delta in (.3,1.,1.8):
            doc.rewind_gesture()
            first=doc.data["effects"][0]
            edit(doc,first,None,delta)
        doc.commit()
        camera=doc.data["camera_motion"][0]
        self.assertAlmostEqual(camera["start"],2.3)
        self.assertAlmostEqual(first["start"],camera["start"])
        self.assertAlmostEqual(end(first),end(camera))
        edit(doc,first,"right",.3)
        self.assertAlmostEqual(end(first),4.1)
        self.assertAlmostEqual(end(first),end(camera))
        doc.undo()
        doc.undo()
        self.assertAlmostEqual(doc.data["camera_motion"][0]["start"],.5)
        self.assertAlmostEqual(doc.data["effects"][0]["start"],.5)

    def test_early_split_keeps_authored_entrance_through_v28(self):
        # ZoomTransitionResolution.swift fits only the playback copy.
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            file=root/"take.mp4"
            make_video(file,640,360,9,30)
            doc=fixture(file)
            doc.choose(doc.data["effects"][0])
            doc.split(.8)
            dst=root/"cut.dogscproject"
            save(doc.data,dst,create=True)
            manifest=dst/"project.json"
            graph=json.loads(manifest.read_bytes())
            first=graph["timeline"]["zoomClips"][0]
            self.assertAlmostEqual(first["enterDuration"],.7)
            self.assertAlmostEqual(first["endTime"]-first["startTime"],.3)
            for restored in (load(dst)[0],load_mac(manifest,graph)[0]):
                left,right,_=restored["effects"]
                self.assertAlmostEqual(left["transition"],.7)
                self.assertAlmostEqual(left["exit_transition"],0.)
                self.assertAlmostEqual(left["preferred_exit"],.7)
                self.assertAlmostEqual(end(left),right["start"])
            from engine.native_motion import binding
            for version in (1,0,None):
                if version is None:
                    first.pop("transitionIntentVersion",None)
                else:
                    first["transitionIntentVersion"]=version
                native=load_mac(manifest,graph)[0]
                shot=native["effects"][0]
                self.assertEqual(shot["intent_version"],version or 0)
                edited=binding(native,shot,.61,"scale",1.73)
                self.assertEqual(edited["intent_version"],version or 0)
                self.assertAlmostEqual(edited["scale"],1.73)
                self.assertAlmostEqual(edited["transition"],.7)

    def test_real_v28_and_windows_roundtrip_after_touch_and_tail(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            p=root/"test.mp4"
            make_video(p,640,360,9,30)
            for mode in ("touch","tail"):
                doc=fixture(p)
                first,second=doc.data["effects"]
                edit(doc,second,None,-3. if mode=="touch" else 5.)
                dst=root/(mode+".dogscproject")
                save(doc.data,dst,create=True)
                manifest=dst/"project.json"
                graph=json.loads(manifest.read_bytes())
                self.assertEqual(graph["version"],28)
                for data in (load(dst)[0],load_mac(manifest,graph)[0]):
                    restored=Document(data)
                    left,right=restored.data["effects"]
                    self.assertAlmostEqual(length(left),1.5)
                    self.assertAlmostEqual(length(right),1.5)
                    if mode=="touch":
                        self.assertAlmostEqual(end(left),right["start"])
                        self.assertAlmostEqual(left["exit_transition"],0.)
                        edit(restored,right,None,1.)
                        self.assertAlmostEqual(left["exit_transition"],.7)
                    else:
                        self.assertAlmostEqual(end(right),9.)
                        self.assertAlmostEqual(right["preferred_exit"],.7)
                        edit(restored,right,None,-1.)
                        self.assertAlmostEqual(right["exit_transition"],.7)

    def test_qt_press_resize_and_move_rewind(self):
        doc=fixture()
        doc.choose(doc.data["effects"][0])
        t=Timeline(doc,Samples())
        t.resize(1920,240)
        t.snapping=False
        t.show()
        try:
            APP.processEvents()
            def box():
                t.repaint()
                APP.processEvents()
                return next(r for r,e in t.slots if e["id"]==doc.selection[0])
            self.assertAlmostEqual(box().width(),t.pps*1.5)
            center=box().center().toPoint()
            def drag(point,delta):
                QTest.mousePress(t,CLICK,MOD.NoModifier,point)
                QTest.mouseMove(t,point+QPoint(round(t.pps*.2),0))
                dest=point+QPoint(round(t.pps*delta),0)
                QTest.mouseMove(t,dest)
                QTest.mouseRelease(t,CLICK,MOD.NoModifier,dest)
                APP.processEvents()
            drag(center,1.)
            self.assertAlmostEqual(doc.selected()[0]["start"],1.5,delta=.005)
            self.assertAlmostEqual(length(doc.selected()[0]),1.5,delta=.005)
            drag(QPoint(round(box().right()-3),center.y()),.3)
            self.assertAlmostEqual(length(doc.selected()[0]),1.8,delta=.005)
            doc.undo()
            self.assertAlmostEqual(length(doc.selected()[0]),1.5)
            doc.undo()
            self.assertAlmostEqual(doc.selected()[0]["start"],.5)
        finally:
            t.close()
            t.deleteLater()
            APP.processEvents()


class TimelineCommandTests(unittest.TestCase):
    """Deliver keys to an isolated, muted synthetic editor, never a global keyboard hook."""
    @classmethod
    def setUpClass(cls):
        from test_studio import Host,app,project
        from studio.storage import capture_project
        cls.temp=tempfile.TemporaryDirectory()
        base=Path(cls.temp.name)
        result=project(base)
        cls.host=Host(app,base/"prefs",base/"clips")
        for k,v in {"recorder/introduced":True,"recorder/show_guide":False,
                    "onboarding.tour.editor.completed":True,
                    "onboarding.editor.exportPreferences.v1.seen":True,
                    "edit/autosave":False,"ui/theme":"light","ui/language":"zh","cache/enabled":False}.items():
            cls.host.settings.setValue(k,v)
        cls.host.start(capture_project(result,[],False))
        cls.w=cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1200,760)
        cls.base=deepcopy(cls.w.doc.data)

    @classmethod
    def tearDownClass(cls):
        from concurrent.futures import wait
        from studio import jobs
        cls.w._force=True
        cls.host.quit_app()
        _, pending=wait([job.future for job in list(jobs.done)],timeout=10)
        if pending:
            raise TimeoutError("Timeline workers did not release the test media")
        APP.processEvents()
        cls.temp.cleanup()

    def setUp(self):
        w=self.w
        doc=self.doc=w.doc
        w.monitor.pause()
        w.timeline.sync_lane.select(None)
        doc.data=deepcopy(self.base)
        doc.data["effects"]=[]
        doc.data["camera_motion"]=[]
        doc.data["screen_effects"]=[]
        doc.undo_stack.clear()
        doc.redo_stack.clear()
        doc.choose()
        w.monitor.seek(0.)
        w.changed_selection()
        w.timeline.fit()
        w.setFocus()
        QTest.qWait(80)

    def key(self,key,modifier=MOD.NoModifier):
        self.w.setFocus()
        QTest.keyClick(self.w,key,modifier)
        APP.processEvents()

    def test_undo_redo_feedback_on_canvas(self):
        # EditorView.swift's didUndo/didRedo read the name from the *opposite*
        # stack. EditorUndoToastView is noninteractive and lives for 1400 ms.
        doc,w=self.doc,self.w
        with doc.edit("复制到画面叠加"):
            doc.data["title"]="Changed"
        w.invoke("undo")
        canvas=w.monitor.canvas
        chip=canvas.undo_notice
        self.assertTrue(chip.isVisible())
        self.assertTrue(chip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(chip.accessibleName(),"撤销、复制到画面叠加")
        self.assertEqual((chip.y(),chip.height()),(12,28))
        self.assertAlmostEqual(chip.geometry().center().x(),canvas.rect().center().x(),delta=1)
        self.assertEqual(chip.timer.interval(),1400)
        self.assertEqual(chip.fade.name,"fade")
        QTest.qWait(520)
        w.invoke("redo")
        self.assertIs(canvas.undo_notice,chip)
        self.assertEqual(chip.accessibleName(),"重做、复制到画面叠加")
        QTest.qWait(1100)
        self.assertTrue(chip.isVisible())
        QTest.qWait(800)
        self.assertTrue(chip.isHidden())
        self.assertEqual(doc.data["title"],"Changed")

    def test_screen_effect_selection_reveals_editable_lane_once(self):
        # EditorTimelineView.swift:1294-1306. Stock 52677524288, range/zoom.
        from studio.lens_edits import select_range
        w,doc=self.w,self.doc
        tl=w.timeline
        folded=tl.folded.copy()
        initial=w._timeline_height
        try:
            tl.folded.update(("lens","effects","audio"))
            doc.track_visibility(("screen_effects","blur","subtitle"),hidden=True)
            select_range(w.inspector)
            QTest.qWait(130)
            tl.repaint()
            item=doc.selected()[0]
            self.assertEqual(item["type"],"screen_effects")
            self.assertFalse(tl.folded.intersection(("effects","lens")))
            self.assertIn("audio",tl.folded)
            self.assertIn("subtitle",doc.data["hidden"])
            self.assertFalse(set(doc.data["hidden"]).intersection(("screen_effects","blur")))
            self.assertEqual(len(doc.undo_stack),1)
            self.assertTrue(any(e["id"]==item["id"] for _,e in tl.slots))
            self.assertNotIn("effects",str(w.settings.value("editor.timeline.collapsedGroups","")))
            tl._toggle_folded("effects")
            w.sync()
            self.assertIn("effects",tl.folded)
            doc.choose()
            w.sync()
            doc.choose(item)
            w.sync()
            self.assertNotIn("effects",tl.folded)
            self.assertEqual(len(doc.undo_stack),1)
            w.invoke("undo")
            self.assertFalse(doc.data["screen_effects"])
            w.invoke("redo")
            self.assertEqual(doc.data["screen_effects"][0]["id"],item["id"])
        finally:
            w._timeline_height=initial
            tl.folded=folded
            doc.track_visibility()
            tl._rows_changed()

    def test_lower_audio_selection_scrolls_an_overflowing_stack(self):
        from studio.document import uid
        w,doc=self.w,self.doc
        tl=w.timeline
        folded=tl.folded.copy()
        try:
            tl.folded.discard("audio")
            tracks=[dict(id=uid(),type="audio",kind="music",lane=i,start=0.,duration=1.,
                         path=doc.data["clips"][0]["path"]) for i in range(14)]
            doc.data["effects"].extend(tracks)
            w.reflow()
            QTest.qWait(40)
            tl.scroll_y=0.
            doc.choose(tracks[-1])
            w.sync()
            tl.repaint()
            bounds=next(rect for rect,item in tl.slots if item["id"]==tracks[-1]["id"])
            self.assertGreater(tl.scroll_y,0)
            self.assertLessEqual(bounds.bottom(),tl.height()-tl.overview_height+1)
            self.assertFalse(doc.undo_stack)
            tl.scroll_y=0.
            w.sync()
            tl.repaint()
            self.assertEqual(tl.scroll_y,0.)
        finally:
            doc.data["effects"].clear()
            tl.folded=folded
            doc.choose()
            tl._rows_changed()

    def test_synthetic_hint_track_and_shared_actions(self):
        from engine.keyboard import key_effects,audible_keys
        from studio.timeline_menu import context_items
        doc,w=self.doc,self.w
        path=Path(self.temp.name)/"synthetic-activity.jsonl"
        path.write_text("".join(json.dumps({"time":ts,"keyboardActivity":name})+"\n"
              for ts,name in ((.5,"typing"),(.75,"typing"),(.9,"typing"),(2.5,"copy"),(4.1,"typing"))),encoding="utf8")
        originals=path.read_bytes()
        doc.data["clips"][0]["pointer"]=str(path)
        doc.data["effects"]=key_effects(doc.data)
        doc.data["keys_managed"]=True
        hints=doc.data["effects"]
        tl=w.timeline
        try:
            tl.set_keys_expanded(False)
            self.assertNotIn("key",dict(tl.rows()))
            tl.set_keys_expanded(True)
            tl.fit()
            QTest.qWait(60)
            tl.repaint()
            self.assertEqual(tl.rows()[0][0],"key")
            def box():
                tl.repaint()
                return next(r for r,e in tl.slots if e["id"]==hints[0]["id"])
            self.assertEqual(box().y(),tl.ruler_height+3)
            QTest.mouseClick(tl,CLICK,MOD.NoModifier,box().center().toPoint())
            QTest.qWait(50)
            self.assertEqual(doc.selection,[hints[0]["id"]])
            self.assertIn("key_actions",w.inspector.inputs)
            self.assertTrue(w.inspector.inputs["key_track"].isChecked())
            self.assertEqual(w.buttons["delete"].accessibleName(),"移除此处按键")
            self.assertFalse(w.buttons["duplicate"].isEnabled())
            self.assertEqual(context_items(w,hints[0],.75)[0][0],"管理按键")
            copied=w.clipboard
            w.invoke("copy")
            self.assertIs(w.clipboard,copied)
            self.assertAlmostEqual(doc.position,.89,delta=.017)
            QTest.mouseDClick(tl,CLICK,MOD.NoModifier,box().center().toPoint())
            QTest.qWait(90)
            panel=tl._key_popover
            self.assertTrue(panel and panel.isVisible())
            buttons=panel.content.buttons
            self.assertFalse(buttons["previous"].isEnabled())
            buttons["next"].click()
            self.assertEqual(doc.selection,[hints[1]["id"]])
            self.assertTrue(buttons["mute"].isHidden())
            buttons["previous"].click()
            self.assertEqual(doc.selection,[hints[0]["id"]])
            buttons["visibility"].click()
            self.assertTrue(hints[0]["hidden"])
            self.assertTrue(buttons["mute"].isVisible())
            self.assertEqual(buttons["visibility"].property("glyph"),"timeline.eyeOff")
            self.assertEqual(audible_keys(doc.data)[0][0],.5)
            buttons["mute"].click()
            self.assertTrue(hints[0]["muted"])
            self.assertEqual(buttons["mute"].property("glyph"),"timeline.mute")
            self.assertAlmostEqual(audible_keys(doc.data)[0][0],4.1)
            panel.close()
            QTest.qWait(50)
            self.assertIsNone(tl._key_popover)
            tl.set_keys_expanded(False)
            self.assertFalse(doc.selection)
            self.assertFalse(w.inspector.inputs["key_track"].isChecked())
            self.assertNotIn("key",dict(tl.rows()))
            w.inspector.inputs["key_track"].click()
            self.assertTrue(tl.keys_expanded)
            self.assertEqual(path.read_bytes(),originals)
        finally:
            if tl._key_popover:tl._key_popover.close()
            tl.set_keys_expanded(False)

    def test_synthetic_keyboard_edges_split_and_native_reopen(self):
        from engine.keyboard import key_effects
        from studio.document import finish
        doc,w=self.doc,self.w
        path=Path(self.temp.name)/"edge-activity.jsonl"
        path.write_text("".join(json.dumps({"time":t,"keyboardActivity":a})+"\n"
              for t,a in ((.5,"typing"),(.75,"typing"),(.9,"typing"),(2.5,"copy"))),encoding="utf8")
        doc.data.update(fps=60,keys_managed=True)
        doc.data["clips"][0].update(pointer=str(path),capture_fps=30)
        doc.data["effects"]=key_effects(doc.data)
        first,second=doc.data["effects"]
        tl=w.timeline
        previous=tl.snapping
        tl.snapping=False
        tl.set_keys_expanded(True)
        tl.fit()
        try:
            doc.choose(first)
            w.changed_selection()
            QTest.qWait(60)
            def drag(leading,delta):
                tl.repaint()
                rect=next(r for r,e in tl.slots if e["id"]==first["id"])
                at=QPoint(round(rect.left()+3 if leading else rect.right()-3),round(rect.center().y()))
                QTest.mousePress(tl,CLICK,MOD.NoModifier,at)
                for amount in (.2,.5,1.):
                    endpoint=at+QPoint(round(tl.pps*delta*amount),0)
                    QTest.mouseMove(tl,endpoint)
                QTest.mouseRelease(tl,CLICK,MOD.NoModifier,endpoint)
                QTest.qWait(40)
            drag(True,.19)
            self.assertAlmostEqual(doc.lookup(first["id"])["start"],.7)
            self.assertEqual(len(doc.undo_stack),1)
            drag(False,1.25)
            self.assertAlmostEqual(finish(doc.lookup(first["id"])),second["start"])
            self.assertEqual(len(doc.undo_stack),2)
            self.key(Qt.Key.Key_Z,MOD.ControlModifier)
            self.assertLess(finish(doc.lookup(first["id"])),second["start"])
            w.monitor.seek(.89)
            self.key(Qt.Key.Key_S)
            cues=sorted(doc.data["effects"],key=lambda e:e["start"])
            self.assertEqual([round(e["start"],5) for e in cues],[.7,.9,2.5])
            self.assertAlmostEqual(finish(cues[0]),.9)
            package=Path(self.temp.name)/"edges.dogscproject"
            save(doc.data,package,create=True)
            manifest=package/"project.json"
            native,warnings=load_mac(manifest,json.loads(manifest.read_bytes()))
            self.assertEqual(warnings,[])
            restored=sorted((e for e in native["effects"] if e["type"]=="key"),key=lambda e:e["start"])
            self.assertEqual([round(e["start"],5) for e in restored],[.7,.9,2.5])
            self.assertEqual([e["key_ticks"] for e in restored],[[750000],[900000],[2500000]])
        finally:
            tl.snapping=previous
            tl.set_keys_expanded(False)

    def test_context_click_preserves_selection_and_targets_the_pressed_clip(self):
        # EditorEffectTransfer.timelineCopyTargets(clicked:) and editor-timeline-context.
        from PySide6.QtWidgets import QMenu
        w,doc=self.w,self.doc
        tl=w.timeline
        doc.split(1.5)
        first,second=doc.data["clips"]
        doc.choose(first)
        w.changed_selection()
        w.monitor.seek(.75)
        tl.fit()
        QTest.qWait(100)
        def press(title):
            tl.repaint()
            point=next(box.center().toPoint() for box,item in tl.slots if item["id"]==second["id"])
            QTest.mouseClick(tl,Qt.MouseButton.RightButton,MOD.NoModifier,point)
            QTest.qWait(80)
            menu=APP.activePopupWidget()
            self.assertIsInstance(menu,QMenu)
            try:
                actions={a.text():a for a in menu.actions()}
                self.assertEqual(doc.selection,[first["id"]])
                self.assertAlmostEqual(doc.position,.75)
                self.assertFalse(actions["在播放头处分割"].isEnabled())
                self.assertFalse(actions["波纹删除播放头之前"].isEnabled())
                self.assertFalse(actions["波纹删除播放头之后"].isEnabled())
                self.assertEqual(actions["复制片段"].property("shortcutLabel"),"Ctrl+C")
                # Match the visible shortcut column to the actual Windows chord.
                from PySide6.QtWidgets import QLabel
                shown={hint.text() for hint in menu.findChildren(QLabel)}
                self.assertIn("Ctrl+C",shown)
                self.assertIn("Ctrl+Alt+V",shown)
                self.assertGreaterEqual(menu.width(),260 if title=="复制片段" else 208)
                for item in actions.values():
                    if item.property("shortcutLabel"):
                        label = next(label for label in menu.findChildren(QLabel)
                                     if label.text()==item.property("shortcutLabel"))
                        self.assertGreaterEqual(label.x(),16+menu.fontMetrics().horizontalAdvance(item.text()))
                self.assertTrue(actions[title].isEnabled())
                actions[title].trigger()
            finally:
                menu.close()
                QTest.qWait(35)
        press("复制片段")
        self.assertEqual([c["id"] for c in w.clipboard["clips"]],[second["id"]])
        self.assertEqual(doc.selection,[first["id"]])
        self.assertAlmostEqual(doc.position,.75)
        press("制作副本")
        self.assertEqual([e["duration"] for e in doc.data["clips"]],[1.5,3.5,3.5])
        self.assertAlmostEqual(doc.data["clips"][2]["in"],1.5)
        self.key(Qt.Key.Key_Z,MOD.ControlModifier)
        self.assertEqual(doc.selection,[first["id"]])
        w.clipboard=None

    def test_copy_paste_attributes_modal_and_live_single_group_menu(self):
        from PySide6.QtCore import QTimer
        from studio.attribute_sheet import AttributeDialog
        from studio.timeline_menu import context_items
        doc,w=self.doc,self.w
        doc.split(1.5)
        first,second=doc.data["clips"]
        first["style"].update(cursor="dot",radius=15.)
        second["style"].update(cursor="cross",radius=3.)
        doc.choose(first)
        w.changed_selection()
        self.key(Qt.Key.Key_C,MOD.ControlModifier)
        doc.choose(second)
        w.changed_selection()
        before=doc._snapshot()
        selected=[]
        def accept_cursor():
            sheet=APP.activeModalWidget()
            if not isinstance(sheet,AttributeDialog):
                if sheet:sheet.reject()
                return
            sheet.select_all.click()
            next(field for field, keys in sheet.fields if "光标样式与运动" in keys).click()
            selected.extend(sheet.selected())
            QTest.keyClick(sheet,Qt.Key.Key_Return)
        try:
            QTimer.singleShot(70,accept_cursor)
            self.key(Qt.Key.Key_V,MOD.ControlModifier|MOD.AltModifier)
            self.assertEqual(selected,["光标样式与运动"])
            self.assertEqual(second["style"]["cursor"],"dot")
            self.assertEqual(second["style"]["radius"],3.)
            self.key(Qt.Key.Key_Z,MOD.ControlModifier)
            self.assertEqual(doc._snapshot(),before)
            second=doc.selected()[0]
            commands={item[0]:item[1] for item in context_items(w,second,1.7) if item}
            menu=dict(commands["仅粘贴"])
            self.assertEqual(list(menu),w.clipboard["groups"])
            menu["背景、布局与样机"]()
            self.assertEqual(second["style"]["radius"],15.)
            self.assertEqual(second["style"]["cursor"],"cross")
            with self.assertRaisesRegex(ValueError,"已改变"):
                menu["光标样式与运动"]()
            self.key(Qt.Key.Key_Z,MOD.ControlModifier)
            self.assertEqual(doc._snapshot(),before)
        finally:
            w.clipboard=None

    def test_source_grid_step_split_trim_and_undo(self):
        doc,w=self.doc,self.w
        doc.data["fps"]=60
        doc.data["clips"][0]["capture_fps"]=30
        w.monitor.seek(.89)
        w.monitor.step(1)
        self.assertAlmostEqual(doc.position,28/30)
        w.monitor.step(-1)
        self.assertAlmostEqual(doc.position,.9)
        for key in (Qt.Key.Key_S,Qt.Key.Key_Q,Qt.Key.Key_W):
            w.monitor.seek(.89)
            self.key(key)
            if key==Qt.Key.Key_S:
                self.assertEqual(len(doc.data["clips"]),2)
                self.assertAlmostEqual(doc.data["clips"][1]["start"],.9)
                self.assertAlmostEqual(doc.position,.9)
            elif key==Qt.Key.Key_Q:
                self.assertAlmostEqual(doc.data["clips"][0]["in"],.9)
                self.assertAlmostEqual(doc.position,0.)
            else:
                self.assertAlmostEqual(doc.duration,.9)
                self.assertAlmostEqual(doc.position,.9)
            self.key(Qt.Key.Key_Z,MOD.ControlModifier)
            self.assertEqual(len(doc.data["clips"]),1)
            self.assertAlmostEqual(doc.duration,5.)
            self.assertEqual(doc.data["clips"][0]["capture_fps"],30)

    def test_q_w_s_d_address_only_the_selected_shot(self):
        doc,w=self.doc,self.w
        move=shot(doc.data,"hold",.5,end=2.)
        doc.data["effects"].append(move)
        doc.choose(move)
        w.changed_selection()
        self.assertEqual(w.buttons["delete"].accessibleName(),"删除选中的缩放动画")
        self.assertEqual(w.buttons["delete"].property("accessibilityIdentifier"),"editor.timeline.primary.delete")
        self.assertEqual(w.buttons["split"].accessibleName(),"分割选中的缩放动画")
        w.monitor.seek(3.5)
        self.assertFalse(w.buttons["split"].isEnabled())
        for key in (Qt.Key.Key_Q,Qt.Key.Key_W,Qt.Key.Key_S):
            self.key(key)
            self.assertAlmostEqual(doc.duration,5.)
            self.assertEqual(len(doc.data["clips"]),1)
            self.assertEqual(doc.data["effects"],[move])
        w.monitor.seek(.9)
        self.key(Qt.Key.Key_Q)
        self.assertAlmostEqual(move["start"],.9)
        w.monitor.seek(1.8)
        self.key(Qt.Key.Key_W)
        self.assertAlmostEqual(end(move),1.8)
        w.monitor.seek(1.3)
        self.key(Qt.Key.Key_S)
        self.assertEqual(len(doc.data["effects"]),2)
        self.assertAlmostEqual(end(doc.data["effects"][0]),1.3)
        self.key(Qt.Key.Key_D)
        self.assertEqual(len(doc.data["effects"]),1)
        self.assertAlmostEqual(doc.data["effects"][0]["exit_transition"],.7)
        self.key(Qt.Key.Key_Z,MOD.ControlModifier)
        self.assertEqual(len(doc.data["effects"]),2)

    def test_blade_and_hand_shortcuts_persist_and_escape_without_losing_selection(self):
        w,doc=self.w,self.doc
        self.key(Qt.Key.Key_H)
        self.assertEqual(w.timeline.mode,"hand")
        self.key(Qt.Key.Key_H)
        self.assertEqual(w.timeline.mode,"select")
        self.key(Qt.Key.Key_B)
        self.assertEqual(w.timeline.mode,"cut")
        self.assertEqual(w.buttons["cut"].property("accessibilityIdentifier"),"editor.timeline.tool.cut")
        self.assertIn("Esc",w.buttons["hand"].toolTip())
        self.assertFalse(doc.split_target(.02))
        self.assertIsNotNone(doc.split_target(1./30))
        w.timeline.snapping=False
        for t in (1.173,2.913):
            w.timeline.repaint()
            box=next(r for r,e in w.timeline.slots if not e.get("type") and e["start"]<=t<e["start"]+e["duration"])
            point=QPoint(round(w.timeline.x(t)),round(box.center().y()))
            expected=w.timeline._frame_time(w.timeline.at(point.x()))
            QTest.mouseClick(w.timeline,CLICK,MOD.NoModifier,point)
            self.assertAlmostEqual(doc.selected()[0]["start"],expected)
            self.assertAlmostEqual(doc.position,expected)
            self.assertEqual(w.timeline.mode,"cut")
        self.assertEqual(len(doc.data["clips"]),3)
        selected=doc.selection[:]
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(w.timeline.mode,"select")
        self.assertEqual(doc.selection,selected)
        self.key(Qt.Key.Key_N)
        self.assertTrue(w.timeline.snapping)
        self.assertIn("Alt",w.buttons["snap"].toolTip())
        self.assertIn("Ctrl",w.buttons["snap"].toolTip())
        self.key(Qt.Key.Key_N)

    def test_delete_camera_anchor_does_not_remove_selected_shot(self):
        from studio.camera_layout import adjust_sync,sync_state
        doc,w=self.doc,self.w
        clip=doc.data["clips"][0]
        clip["camera"]=clip["path"]
        current=shot(doc.data,"hold",.5,end=2.)
        doc.data["effects"].append(current)
        w.monitor.seek(1.25)
        doc.choose(current)
        w.changed_selection()
        w.inspector.expanded_sections.add("camera_sync")
        try:
            adjust_sync(doc,"anchor",.03)
            anchor=sync_state(doc)["point"]
            w.timeline.sync_lane.select(anchor["id"])
            self.assertEqual(w.buttons["delete"].accessibleName(),"删除选中的摄像头同步点")
            self.assertFalse(w.buttons["duplicate"].isEnabled())
            self.key(Qt.Key.Key_Delete)
            self.assertEqual(sync_state(doc)["anchors"],[])
            self.assertEqual(doc.data["effects"],[current])
            self.key(Qt.Key.Key_Z,MOD.ControlModifier)
            self.assertEqual(sync_state(doc)["point"]["id"],anchor["id"])
        finally:w.inspector.expanded_sections.discard("camera_sync")

    def test_d_hides_only_the_current_element(self):
        owner=self.w.motion_editor
        clip=self.doc.data["clips"][0]
        self.doc.choose(clip)
        with patch.object(owner,"item",return_value=clip),patch.object(owner,"revise") as revise, \
                patch.object(owner,"selected",{"line-1"}):
            self.w.update_timeline_buttons()
            self.assertEqual(self.w.buttons["delete"].accessibleName(),"隐藏动效元素")
            self.assertFalse(self.w.buttons["duplicate"].isEnabled())
            # The stand-in item is a video clip. Dispatch keys synchronously,
            # then let the renderer paint only after the real item is restored.
            for key in (Qt.Key.Key_Delete,Qt.Key.Key_D,Qt.Key.Key_Backspace):
                revise.reset_mock()
                QTest.keyClick(self.w,key)
                revise.assert_called_once_with("隐藏动效元素",changes={"line-1":{"hidden":True}})
                self.assertEqual(self.doc.data["clips"],[clip])
        APP.processEvents()

