"""Synthetic, offline checks for camera layouts, sync and SwiftUI inspector interactions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import Qt,QPoint,QSize,QSettings
from PySide6.QtTest import QTest

from test_studio import Host,app,project,until
from studio.camera_layout import (adjust_sync,body_end,fit,insert_layout,motion_limits,
                                  presets,retime,save_layout,sync_state)
from studio.document import Document,new_clip,new_project
from studio.mask_framing import mask_layout,panned
from studio.storage import capture_project,load,save
from formats.styles import camera_style,native_camera
from formats.optics import SHAPES,read_tracks,write_tracks


def sample(root):
    recording=project(root)
    recording.camera=recording.screen.with_name("camera-0001.mp4")
    recording.camera_mirror=True
    shutil.copyfile(recording.screen,recording.camera)
    return capture_project(recording,[],False)


class CameraLayouts(unittest.TestCase):
    def setUp(self):
        self.doc=Document(new_project("Test",[new_clip("fake.mp4",9)],1280,720,30))
        self.doc.data["style"].update(camera_style({},1280,720))

    def test_all_native_shapes_preserve_fractional_size_and_dock(self):
        for shape in SHAPES.values():
            for source_ratio in (1.,1.5,16/9):
                for size in (.05,.29,.8):
                    with self.subTest(shape=shape,size=size,ratio=source_ratio):
                        base=dict(shape=shape,size=size,position=dict(x=.96,y=.47),
                                  contentPosition=dict(x=.06,y=.66),contentScale=1.23,
                                  roundness=.56,beauty=dict(smoothing=.2,whitening=.3))
                        style=camera_style(base,1280,720,source_ratio)
                        restored=native_camera(style,1280,720)
                        self.assertEqual(base,{k:restored[k] for k in base})
                        style["camera_x"]=.41
                        moved=native_camera(style,1280,720)
                        self.assertEqual(moved["shape"],shape)
                        self.assertNotEqual(moved["position"]["x"],.96)
                        self.assertEqual(moved["position"]["y"],.47)
                        self.assertEqual(moved["size"],size)

    def test_nonoverlap_and_retime(self):
        d=self.doc
        first=insert_layout(d,"fullscreen")
        self.assertAlmostEqual(body_end(first),1.2)
        self.assertAlmostEqual(first["duration"],1.9)
        self.assertIs(insert_layout(d,"current"),first)
        d.position=1.45
        second=insert_layout(d,"inset")
        self.assertAlmostEqual(second["start"],1.2)
        self.assertAlmostEqual(first["duration"],1.2)
        self.assertEqual(first["exit_transition"],0)
        i,maximum=motion_limits(first,d.data["camera_motion"])
        self.assertEqual(i,1)
        self.assertAlmostEqual(maximum,1.2)
        retime(d,first,"duration",.4)
        self.assertAlmostEqual(first["transition"],.4)
        retime(d,first,"transition",.22)
        self.assertAlmostEqual(first["transition"],.22)
        d.undo()
        self.assertAlmostEqual(d.data["camera_motion"][0]["transition"],.4)
        saved=write_tracks(d.data)
        self.assertEqual(saved["cameraMotionClips"][0]["target"]["layout"]["kind"],"fullscreen")
        self.assertAlmostEqual(saved["cameraMotionClips"][1]["timing"]["duration"],1.2)
        self.assertAlmostEqual(saved["cameraMotionClips"][1]["timing"]["returnDuration"],.7)
        self.assertAlmostEqual(read_tracks(saved)["camera_motion"][1]["duration"],1.9)
        with self.assertRaises(ValueError):
            fit(0,[],.15)
        d.data["locks"].append("camera")
        with self.assertRaises(ValueError):
            insert_layout(d,"fullscreen")

    def test_paired_presets_and_undo(self):
        d=self.doc
        with tempfile.TemporaryDirectory() as folder:
            cfg=QSettings(str(Path(folder)/"test.ini"),QSettings.Format.IniFormat)
            save_layout(cfg,"机位 A",d.data["style"],d.data)
            item=presets(cfg)[0]
            item["cameraPosition"]["shape"]="bad"
            camera=insert_layout(d,preset=item)
            self.assertEqual(camera["shape"],"square")
            screen=d.data["effects"][0]
            self.assertEqual((screen["type"],screen["group_id"]),("tilt",camera["group_id"]))
            d.undo()
            self.assertFalse(d.data.get("camera_motion"))
            self.assertFalse(d.data["effects"])
            save_layout(cfg,"机位 A",None,d.data)
            self.assertEqual(presets(cfg),[])
            item["screenScale"]="oops"
            cfg.setValue("layout-presets",json.dumps([item]))
            self.assertEqual(presets(cfg),[])

    def test_mask_drag_and_snap(self):
        mask,image=mask_layout(QSize(275,160),16/9,1,(.25,.75),1.2)
        self.assertEqual((mask.width(),mask.height()),(128,128))
        self.assertAlmostEqual(mask.left()-image.left(),(image.width()-mask.width())*.25)
        self.assertAlmostEqual(mask.top()-image.top(),(image.height()-mask.height())*.75)
        self.assertLess(panned(.5,15,230,128),.5)
        self.assertGreater(panned(.5,15,230,128,True),.5)
        self.assertEqual(panned(.5,1,230,128),.5)
        self.assertEqual(panned(.9,80,230,128,True),1.)

    def test_sync_points_apply_to_source_and_survive_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path=sample(folder)
            d=Document(load(path)[0])
            d.split(2.)
            d.position=2.3
            self.assertAlmostEqual(sync_state(d)["clock"],2.3)
            adjust_sync(d,"nudge",.03)
            adjust_sync(d,"anchor",.01)
            adjust_sync(d,"anchor",-.04)
            for clip in d.data["clips"]:
                cam=clip["sync"]["camera"]
                self.assertAlmostEqual(cam["sourceStartTime"],.03)
                self.assertEqual(len(cam["syncAnchors"]),1)
                self.assertAlmostEqual(cam["syncAnchors"][0]["offset"],-.03)
                self.assertAlmostEqual(cam["syncAnchors"][0]["sourceTime"],2.3)
            save(d.data,path.parent)
            d=Document(load(path)[0])
            d.position=2.3
            self.assertAlmostEqual(sync_state(d)["point"]["offset"],-.03)
            self.assertAlmostEqual(sync_state(d)["delta"],.03)
            adjust_sync(d,"remove")
            adjust_sync(d,"reset")
            self.assertFalse(sync_state(d)["anchors"])
            self.assertAlmostEqual(sync_state(d)["delta"],0.)

    def test_single_camera_clock_and_render_uses_one_plane(self):
        from engine import Renderer,frame_geometry
        with tempfile.TemporaryDirectory() as folder:
            recording=project(folder)
            recording.source_kind="camera"
            recording.pointer=None
            recording.camera_mirror=True
            recording.camera_beauty=.18
            path=capture_project(recording,[],False)
            data=json.loads(path.read_text(encoding="utf8"))
            self.assertEqual(data["capture"]["source"],"仅摄像头")
            self.assertEqual(data["media"]["screen"]["relativePath"],data["media"]["camera"]["relativePath"])
            doc=load(path)[0]
            self.assertTrue(doc["clips"][0]["camera_only"])
            self.assertTrue(doc["style"]["camera_fullscreen"])
            self.assertTrue(doc["style"]["camera_mirror"])
            self.assertAlmostEqual(doc["style"]["camera_beauty"],.18)
            with Renderer(doc) as renderer:
                frame=renderer.render(1.,640,360)
                self.assertEqual(frame.shape,(360,640,3))
                self.assertIsNone(renderer.geometry["screen"])
                self.assertEqual(renderer.geometry["camera"],[0.,0.,640.,360.])
            geo=frame_geometry(doc,1.,640,360)
            self.assertIsNone(geo["screen"])
            self.assertEqual(geo["camera"],[0.,0.,640.,360.])
            doc["style"]["camera_fullscreen"]=False
            doc["style"]["camera_mirror"]=False
            save(doc,path.parent)
            saved=load(path)[0]
            self.assertTrue(saved["clips"][0]["camera_only"])
            geo=frame_geometry(saved,1.,640,360)
            self.assertIsNone(geo["screen"])
            self.assertLess(geo["camera"][2],320)
            self.assertFalse(geo["camera_mirror"])

    def test_video_projection_uses_logical_names_and_native_inset(self):
        from engine import frame_geometry
        from engine.native_scene import _key,_payload
        from formats.common import uuid_for
        from studio.video_inspector import placement
        with tempfile.TemporaryDirectory() as folder:
            recorded=project(folder)
            recorded.source_kind="camera"
            recorded.pointer=None
            d=Document(load(capture_project(recorded,[],False))[0])
            info=dict(width=640,height=360)
            start,length,values=placement(d,None,0.,4.,info)
            visible=dict(type="video",id="fixture-visible",path="no-read/overlay.mp4",
                         start=start,duration=length,**values)
            unknown=dict(visible,id="fixture-unresolved",path="")
            d.data["effects"]=[visible,unknown]
            key=_key(d.data)[0]
            self.assertNotIn("no-read",key)
            packet,_=_payload(d.data)
            shots=packet["project"]["timeline"]["videoClips"]
            self.assertEqual(len(shots),1)
            self.assertEqual(shots[0]["id"],uuid_for(visible["id"]))
            self.assertEqual(shots[0]["sourcePath"],"assets/video-"+shots[0]["id"]+".mp4")
            self.assertEqual(shots[0]["cameraMode"],"pictureInPicture")
            d.data["effects"]=[visible]
            visible["path"]=str(recorded.screen)
            inset=frame_geometry(d.data,1.,640,360)
            self.assertLess(inset["camera"][2],320)
            visible["camera_mode"]="behind"
            self.assertNotEqual(key,_key(d.data)[0])
            self.assertEqual(frame_geometry(d.data,1.,640,360)["camera"],[0.,0.,640.,360.])
            visible["camera_mode"]="hidden"
            self.assertIsNone(frame_geometry(d.data,1.,640,360)["camera"])

    def test_automatic_coverage_and_order(self):
        from engine.slots import camera_host
        from engine.video_layout import legacy_threshold,mode
        fx=dict(type="video",shape="rectangle",x=.5,y=.5,w=1.,h=1.,camera_mode="automatic",
                video_aspect=9/16,start=0.,duration=5.,layer=2)
        fx["legacy_minimum_aspect"]=legacy_threshold(fx,16/9)
        self.assertIsNone(camera_host([fx],.1))
        self.assertEqual(mode(fx,True),"inset")
        self.assertEqual(mode(fx,True,1.),"original")
        fx.update(x=.8,w=.3,shape="circle")
        self.assertEqual(mode(fx,True),"inset")
        self.assertIsNone(legacy_threshold(fx,16/9))
        self.assertIsNone(camera_host([fx],7.,camera_only_full=True))
        low=dict(fx,layer=1,camera_mode="hidden")
        high=dict(fx,layer=3,camera_mode="behind")
        self.assertEqual(camera_host([fx,low,high],1.,camera_only_full=True)["camera_mode"],"inset")
        self.assertIs(camera_host([fx,low,high],1.),low)
        self.assertIs(camera_host([high],1.),high)

    def test_mask_aspect_zero_corner_and_legacy_threshold_roundtrip(self):
        from engine.video_layout import geometry,framing_axes
        with tempfile.TemporaryDirectory() as folder:
            path=sample(folder)
            d=Document(load(path)[0])
            item=dict(video_aspect=9/16,focus_x=.25,focus_y=.72,content_scale=1.,w=.32)
            item.update(geometry(item,16/9,shape="circle",radius=0.))
            self.assertEqual(framing_axes(item,16/9),(True,False))
            self.assertEqual(framing_axes(item|{"content_scale":1.1},16/9),(True,True))
            self.assertAlmostEqual(item["h"],.32*16/9)
            d.add_effect("video",0,3.,path=d.data["clips"][0]["path"],camera_mode="automatic",
                         legacy_minimum_aspect=1.6,**item)
            save(d.data,path.parent)
            native=json.loads(path.read_text(encoding="utf8"))
            video=native["timeline"]["videoClips"][0]
            self.assertEqual(video["maskShape"],"圆形")
            self.assertEqual(video["aspect"],9/16)
            self.assertEqual(video["maskCornerRadius"],0.)
            self.assertEqual(video["legacyAutoCoverage"]["minimumCanvasAspect"],1.6)
            # Exercise the Mac-only path as well, excluding the Windows payload.
            from formats.project import load_mac
            decoded,_=load_mac(path,native)
            reloaded=next(item for item in decoded["effects"] if item["type"]=="video")
            self.assertEqual(reloaded["legacy_minimum_aspect"],1.6)
            restored=geometry(reloaded,16/9,shape="rounded")
            self.assertAlmostEqual(restored["h"],.32)
            self.assertEqual(restored["radius"],0.)


class CameraControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("Requires offscreen Qt")
        cls.tmp=tempfile.TemporaryDirectory()
        root=Path(cls.tmp.name)
        cls.host=Host(app,root/"data",root/"captures")
        for k,v in (("recorder/introduced",True),("recorder/show_guide",False),
                    ("onboarding.tour.editor.completed",True),("editor.exportPreferences.v1.seen",True),
                    ("ui/theme","light"),("ui/language","zh"),("ui/follow_language",False),
                    ("cache/enabled",False),("edit/autosave",False)):
            cls.host.settings.setValue(k,v)
        cls.host.start(sample(root))
        cls.w=cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1560,971)
        cls.w.reflow()
        cls.ui=cls.w.inspector
        assert until(lambda:cls.w.isVisible())

    @classmethod
    def tearDownClass(cls):
        cls.w._force=True
        cls.host.quit_app()
        cls.w.monitor.preview.thread.join(timeout=10)
        QTest.qWait(250)
        cls.tmp.cleanup()

    def setUp(self):
        self.ui.doc.choose()
        self.ui.expanded_sections.clear()
        self.ui.show_page("camera")
        self.w.reflow()
        QTest.qWait(50)

    def test_01_visibility_shape_and_scale(self):
        ui=self.ui
        self.assertNotIn("camera",self.w.timeline.available())
        self.assertTrue(ui.inputs["camera_mirror"].isChecked())
        border=ui.inputs["camera_border"]
        self.assertAlmostEqual(border.fraction(3),0.38562,places=4)
        self.assertAlmostEqual(border.from_position(border.fraction(3)),3)
        ui.inputs["camera_shape"].buttons["circle"].click()
        self.assertTrue(until(lambda:"camera_roundness" not in ui.inputs))
        self.assertEqual(ui.values["camera_shape"],"circle")
        ui.inputs["camera_shape"].buttons["original"].click()
        self.assertTrue(until(lambda:"camera_roundness" in ui.inputs))
        ui.inputs["camera_size"].setValue(5)
        self.assertEqual(ui.values["camera_layout"]["size"],.05)
        ui.inputs["camera_fullscreen"].click()
        self.assertTrue(until(lambda:"camera_shape" not in ui.inputs))
        ui.inputs["camera_fullscreen"].click()
        self.assertTrue(until(lambda:"camera_shape" in ui.inputs))
        ui.inputs["camera_visible"].click()
        self.assertTrue(until(lambda:"camera_fullscreen" not in ui.inputs))
        ui.inputs["camera_visible"].click()
        self.assertTrue(until(lambda:"camera_shape" in ui.inputs))

    def test_01_position_label_scrub_and_cancel(self):
        from studio.measured_text import TextBlock
        from studio.overlays import Anchor
        ui=self.ui
        x,y=(ui.inputs["camera_position_"+key] for key in "xy")
        self.assertEqual((x.height(),y.height()),(30,30))
        self.assertEqual(x.accessibleName(),"摄像头位置 X 坐标")
        title=next(t for t in ui.findChildren(TextBlock) if t.isVisible() and t.text()=="摄像头位置")
        pad=next(o for o in ui.findChildren(Anchor) if o.isVisible())
        self.assertEqual(title.height(),32)
        self.assertEqual(pad.mapTo(ui,QPoint()).x()-title.mapTo(ui,QPoint()).x(),78)
        self.assertEqual(x.mapTo(ui,QPoint()).x()-title.mapTo(ui,QPoint()).x(),140)
        before=x.value()
        start=x.rect().center()
        delta=-30 if before>50 else 30
        QTest.mousePress(x,Qt.LeftButton,pos=start)
        QTest.mouseMove(x,start+QPoint(delta,0),delay=10)
        QTest.mouseRelease(x,Qt.LeftButton,pos=start+QPoint(delta,0))
        target=before+delta/3
        self.assertAlmostEqual(x.value(),target)
        self.assertAlmostEqual(ui.values["camera_layout"]["position"]["x"],target/100)
        QTest.mouseDClick(x,Qt.LeftButton,pos=start)
        QTest.keyClicks(x.field,"34.5")
        self.assertAlmostEqual(x.value(),34.5)
        QTest.keyClick(x.field,Qt.Key_Escape)
        self.assertTrue(until(lambda:ui.inputs["camera_position_x"] is not x))
        self.assertAlmostEqual(ui.inputs["camera_position_x"].value(),target)
        ui.doc.undo()
        self.assertTrue(until(lambda:abs(ui.inputs["camera_position_x"].value()-before)<.001))
        ui.doc.undo(redo=True)
        self.assertTrue(until(lambda:abs(ui.inputs["camera_position_x"].value()-target)<.001))
        ui.doc.undo()

    def test_02_mask_real_drag(self):
        ui=self.ui
        ui.inputs["camera_framing"].click()
        self.assertTrue(until(lambda:"camera_framing_pad" in ui.inputs))
        pad=ui.inputs["camera_framing_pad"]
        ui.viewport.ensureWidgetVisible(pad)
        QTest.qWait(30)
        self.assertEqual(ui.inputs["camera_focus_x"].parentWidget().height(),30)
        self.assertEqual(ui.inputs["camera_focus_y"].parentWidget().height(),30)
        pad.grab()
        edge=pad._edge_shadow
        self.assertFalse(edge.isNull())
        ui.inputs["camera_scale"].setValue(165)
        self.assertAlmostEqual(ui.values["camera_scale"],1.65)
        pad.grab()
        self.assertIs(pad._edge_shadow,edge)
        center=pad.rect().center()
        QTest.mousePress(pad,Qt.MouseButton.LeftButton,pos=center)
        QTest.mouseMove(pad,center+QPoint(35,23),delay=5)
        QTest.mouseRelease(pad,Qt.MouseButton.LeftButton,pos=center+QPoint(35,23))
        self.assertGreater(ui.values["camera_focus_x"],.5)
        self.assertLess(ui.values["camera_focus_y"],.5)
        QTest.mouseDClick(pad,Qt.MouseButton.LeftButton,pos=center)
        self.assertEqual((ui.values["camera_focus_x"],ui.values["camera_focus_y"],
                          ui.values["camera_scale"]),(.5,.5,1.))

    def test_03_sync_lane_visibility(self):
        ui=self.ui
        lane=self.w.timeline.sync_lane
        height=self.w.timeline.natural_tracks_height()
        ui.inputs["camera_sync"].click()
        self.assertTrue(until(lambda:"camera_sync_point" in ui.inputs))
        self.assertTrue(lane.active())
        self.assertAlmostEqual(self.w.timeline.natural_tracks_height(),height+62.)
        with patch.object(lane,"audition") as play:
            ui.inputs["camera_sync_point"].click()
            self.assertTrue(until(lambda:"camera_anchor_advance" in ui.inputs))
            self.assertTrue(play.called)
        ui.inputs["camera_sync"].click()
        self.assertTrue(until(lambda:not lane.active()))
        self.assertAlmostEqual(self.w.timeline.natural_tracks_height(),height)

    def test_04_motion_shape_timing_and_return(self):
        ui=self.ui
        height=self.w.timeline.natural_tracks_height()
        ui.inputs["camera_add_fullscreen"].click()
        self.assertTrue(until(lambda:"camera_motion_layout" in ui.inputs))
        pitch=38-3*self.w.timeline.compression
        self.assertAlmostEqual(self.w.timeline.natural_tracks_height(),height+pitch)
        self.assertEqual(ui.item["shape"],"fullscreen")
        ui.inputs["duration"].setValue(56)
        self.assertAlmostEqual(body_end(ui.item)-ui.item["start"],.56)
        self.assertEqual(ui.inputs["transition"].maximum(),56)
        ui.inputs["camera_motion_layout"].buttons["shape"].click()
        self.assertTrue(until(lambda:"camera_motion_shape" in ui.inputs))
        ui.inputs["camera_motion_shape"].buttons["circle"].click()
        self.assertTrue(until(lambda:"roundness" not in ui.inputs))
        ui.inputs["camera_visible"].click()
        self.assertTrue(until(lambda:"camera_motion_layout" not in ui.inputs))
        self.assertEqual(ui.item["opacity"],0)
        ui.inputs["opacity"].setValue(63)
        self.assertTrue(until(lambda:"camera_motion_layout" in ui.inputs))
        self.assertAlmostEqual(ui.item["opacity"],.63)
        ui.inputs["camera_base"].click()
        self.assertTrue(until(lambda:"camera_shape" in ui.inputs))
        self.assertTrue(ui.camera_crumb.isHidden())

    def test_05_video_mask_order_framing_and_detached_mix(self):
        from studio.video_inspector import ORDER_KEY
        ui=self.ui
        path=Path(self.tmp.name)/"fixture-video.mp4"
        shutil.copyfile(ui.doc.data["clips"][0]["path"],path)
        self.w._add_media(path,.5,"sticker",(.2,2.7))
        self.assertTrue(until(lambda:"video_shrink" in ui.inputs))
        self.assertEqual(ui.title.text(),"叠加视频")
        self.assertEqual(ui.video_filename.text(), "fixture-video.mp4")
        self.assertEqual(ui.video_filename.toolTip(), path.name)
        from studio.storage import PRIMARY
        from studio.video_inspector import _filename
        _filename(ui, {**ui.item,"recording_id":PRIMARY})
        self.assertEqual(ui.video_filename.text(),"本项目录制")
        _filename(ui,ui.item)
        self.assertEqual(ui.item["camera_mode"],"inset")
        self.assertAlmostEqual(ui.item["w"],1.)
        self.assertAlmostEqual(ui.item["duration"],2.5)
        ui.inputs["video_shrink"].click()
        self.assertTrue(until(lambda:ui.inputs["w"].value()==32))
        self.assertAlmostEqual(ui.item["x"],.78)
        self.assertAlmostEqual(ui.item["y"],.76)
        ui.inputs["shape"].buttons["rounded"].click()
        self.assertTrue(until(lambda:"mask_radius" in ui.inputs))
        ui.inputs["mask_radius"].setValue(0)
        self.assertEqual(ui.item["mask_radius"],0)
        ui.inputs["shape"].buttons["circle"].click()
        self.assertTrue(until(lambda:"focus_x" in ui.inputs))
        self.assertNotIn("focus_y",ui.inputs)
        ui.inputs["content_scale"].setValue(135)
        self.assertTrue(until(lambda:"video_framing_pad" in ui.inputs))
        self.assertAlmostEqual(ui.item["content_scale"],1.35)
        self.assertEqual(ui.inputs["focus_y"].parentWidget().height(),30)
        self.assertEqual(ui.inputs["video_framing_reset"].height(),30)
        self.assertFalse(ui.inputs["video_framing_pad"].grab().isNull())
        ui.inputs["video_framing_reset"].click()
        self.assertTrue(until(lambda:"video_framing_pad" not in ui.inputs))
        self.assertEqual(ui.item["content_scale"],1.)
        ui.inputs["camera_mode"].buttons["behind"].click()
        self.assertFalse(ui.settings.value(ORDER_KEY,True,type=bool))
        self.assertEqual(ui.item["camera_mode"],"behind")
        ui.inputs["video_fill"].click()
        self.assertTrue(until(lambda:ui.inputs["w"].value()==100))
        self.assertEqual(ui.item["shape"],"rectangle")
        self.assertEqual(ui.item["mask_radius"],0.)
        self.assertEqual(ui.item["x"],.5)
        self.assertEqual(ui.item["y"],.5)
        ui.item["audio_group"]="synthetic"
        ui.refresh()
        self.assertNotIn("volume",ui.inputs)
        self.w._add_media(path,3.5,"sticker",(.2,1.2))
        self.assertEqual(ui.item["camera_mode"],"behind")
        ui.home()
        self.assertTrue(ui.video_filename.isHidden())
        self.assertEqual(ui.title.parentWidget().height(),49)

