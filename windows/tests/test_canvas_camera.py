"""Offline editor camera overlays, checked with the stock Swift geometry DLL."""
from __future__ import annotations

from copy import deepcopy
from math import exp
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QImage, QWheelEvent
from PySide6.QtWidgets import QMenu
from test_studio import app, QTest
from engine.native_canvas import geometry
from engine.style import resolved_style
from formats.styles import camera_style, native_camera
from studio.document import Document, new_clip, new_project
from studio.monitor import Canvas
from studio.theme import configure, ink

LEFT, NONE = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier


class CameraGestures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("requires offscreen Qt")
        cls.original = ink.language, "dark" if ink.dark else "light"
        cls.resources = Path(__file__).resolve().parents[2]/"dogsc"/"Resources"
        configure(cls.resources,"zh","light")
        cls.files = TemporaryDirectory()
        cls.screen = str(Path(cls.files.name)/"screen.png")
        cls.feed = str(Path(cls.files.name)/"camera.png")
        for path,width,height,color in ((cls.screen,320,180,0xffafc6df),(cls.feed,320,240,0xff16604b)):
            image = QImage(width,height,QImage.Format.Format_RGB32)
            image.fill(color)
            if not image.save(path):
                raise RuntimeError("sample frame")

    @classmethod
    def tearDownClass(cls):
        configure(cls.resources,*cls.original)
        cls.files.cleanup()

    def setUp(self):
        style = camera_style(dict(shape="圆形",position={"x":.5,"y":.5},size=.3,
                                  isMirrored=False,borderWidth=6.),1280,720,4/3)
        clip = new_clip(self.screen,5.,camera=self.feed,style=style)
        self.doc = Document(new_project("camera",[clip],1280,720))
        self.doc.position = .75
        c = self.canvas = Canvas(self.doc)
        c.frame = QImage(self.screen)
        c.resize(960,540)
        self.doc.changed = lambda *_:c.update()
        self.pages = []
        c.panelRequested.connect(self.pages.append)
        c.show()
        QTest.qWait(12)
        self.tools = c.camera_tools

    def tearDown(self):
        self.canvas.close()
        self.canvas.deleteLater()
        app.processEvents()

    @property
    def clip(self):
        return self.doc.data["clips"][0]

    def layout(self):
        return native_camera(resolved_style(self.doc.data,self.clip),1280,720)

    def local(self):
        return self.canvas.area("camera").center().toPoint()

    def select(self):
        QTest.mouseClick(self.canvas,LEFT,NONE,self.local())
        self.assertEqual(self.canvas.camera_selection,self.clip["id"])
        self.assertIn(self.clip["id"],self.doc.selection)
        self.assertEqual(self.pages[-1],"camera")

    def frame(self):
        QTest.mouseDClick(self.canvas,LEFT,NONE,self.local())
        self.assertEqual(self.canvas.framing,self.clip["id"])
        self.assertTrue(self.tools.badge.isVisible())

    def test_selection_hover_circle_border_and_resize_hitbox(self):
        c = self.canvas
        target = self.tools.target()
        self.assertGreater(target.data["camera_border"],0)
        self.assertFalse(c.within_camera(target.rect.topLeft()+QPointF(5,5)))
        self.assertTrue(c.within_camera(target.outer.topLeft()+QPointF(target.outer.width()/2,.1)))
        self.assertFalse(c.within_camera(target.handle))
        # QTest shares the offscreen pointer between cases. Repeating its
        # previous position emits no mouse move on a newly opened canvas.
        QTest.mouseMove(c,QPoint(17,17))
        self.assertFalse(self.tools.hovered)
        QTest.mouseMove(c,self.local())
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.PointingHandCursor)
        self.select()
        grip = self.tools.target().handle
        self.assertTrue(c.within_camera(grip+QPointF(12,12)))
        self.assertFalse(c.within_camera(grip+QPointF(14,14)))
        QTest.mouseMove(c,grip.toPoint())
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.CrossCursor)
        self.assertFalse(c.grab().isNull())
        self.assertFalse(self.doc.undo_stack)
        c.camera_hover(None)
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.ArrowCursor)

    def test_movement_threshold_docking_undo_and_cancel(self):
        c = self.canvas
        pt = self.local()
        before = deepcopy(self.clip["style"])
        QTest.mousePress(c,LEFT,NONE,pt)
        QTest.mouseMove(c,pt+QPoint(2,2))
        self.assertFalse(self.tools.drag.editing)
        QTest.mouseRelease(c,LEFT,NONE,pt+QPoint(2,2))
        self.assertEqual(self.clip["style"],before)
        self.assertEqual(len(self.doc.undo_stack),0)
        QTest.mousePress(c,LEFT,NONE,pt)
        QTest.mouseMove(c,pt+QPoint(80,5))
        self.assertGreater(self.layout()["position"]["x"],.5)
        self.assertEqual(self.tools.drag.guides,(-1.,.5))
        self.assertFalse(c.grab().isNull())
        QTest.keyClick(c,Qt.Key.Key_Escape)
        self.assertIsNone(c.drag)
        self.assertIsNone(self.doc._gesture)
        self.assertEqual(self.clip["style"],before)
        QTest.mouseRelease(c,LEFT,NONE,pt)
        QTest.mousePress(c,LEFT,NONE,pt)
        QTest.mouseMove(c,QPoint(13,12))
        self.assertEqual(self.tools.drag.guides,(0,0))
        QTest.mouseRelease(c,LEFT,NONE,QPoint(13,12))
        self.assertEqual(self.layout()["position"],dict(x=0.,y=0.))
        self.assertAlmostEqual(c.area("camera").x(),540*.035+3)
        self.assertEqual(len(self.doc.undo_stack),1)
        self.doc.undo()
        self.assertEqual(self.clip["style"],before)
        self.doc.undo(redo=True)
        self.assertAlmostEqual(c.area("camera").x(),540*.035+3)

    def test_handle_scales_against_stable_origin_and_preserves_aspect(self):
        c = self.canvas
        with self.doc.edit("横向"):
            self.clip["style"].update(camera_style(dict(shape="原始比例",size=.3,
                position=dict(x=.2,y=.8)),1280,720,4/3))
        self.select()
        start = self.tools.target().handle.toPoint()
        before = len(self.doc.undo_stack)
        QTest.mousePress(c,LEFT,NONE,start)
        QTest.mouseMove(c,start+QPoint(15,15))
        QTest.mouseMove(c,start+QPoint(30,15))
        self.assertEqual(self.tools.drag.action,"resize")
        self.assertAlmostEqual(self.layout()["size"],.4)
        self.assertEqual(self.layout()["shape"],"原始比例")
        self.assertEqual(self.layout()["position"],dict(x=.2,y=.8))
        self.assertFalse(c.grab().isNull())
        QTest.mouseRelease(c,LEFT,NONE,start+QPoint(30,15))
        self.assertEqual(len(self.doc.undo_stack),before+1)
        self.assertAlmostEqual(self.clip["style"]["camera_w"]*1280/(self.clip["style"]["camera_h"]*720),4/3)
        self.doc.undo()
        self.assertAlmostEqual(self.layout()["size"],.3)
        self.assertEqual(geometry(13,960,540,600,600,.3,0)[0],.8)
        self.assertEqual(geometry(13,960,540,-600,-600,.3,0)[0],.05)

    def test_mask_drag_reset_done_and_wheel(self):
        c = self.canvas
        self.frame()
        start = self.local()
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.OpenHandCursor)
        QTest.mousePress(c,LEFT,NONE,start)
        QTest.mouseMove(c,start+QPoint(19,13))
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.ClosedHandCursor)
        self.assertFalse(c.grab().isNull())
        QTest.mouseRelease(c,LEFT,NONE,start+QPoint(19,13))
        self.assertLess(self.clip["style"]["camera_focus_x"],.5)
        self.assertLess(self.clip["style"]["camera_focus_y"],.5)
        self.assertEqual(c.cursor().shape(),Qt.CursorShape.OpenHandCursor)
        wheel = QWheelEvent(QPointF(start),QPointF(c.mapToGlobal(start)),QPoint(),QPoint(0,120),
                            Qt.MouseButton.NoButton,NONE,Qt.ScrollPhase.ScrollUpdate,False)
        app.sendEvent(c,wheel)
        self.assertAlmostEqual(self.clip["style"]["camera_scale"],1.12)
        badge = self.tools.badge
        self.assertLess(badge.geometry().bottom(),c.area("camera").top())
        QTest.mouseClick(badge.reset,LEFT)
        values = self.clip["style"]
        self.assertEqual((values["camera_focus_x"],values["camera_focus_y"],values["camera_scale"]),(.5,.5,1))
        QTest.mouseClick(badge.done,LEFT)
        self.assertIsNone(c.framing)
        self.assertFalse(badge.isVisible())
        self.assertTrue(self.tools.target().selected)

    def test_magnification_accumulates_on_canvas_as_one_edit(self):
        self.frame()
        start = deepcopy(self.clip["style"])
        def event(kind, amount=0):
            return SimpleNamespace(gestureType=lambda:kind, value=lambda:amount,position=lambda:QPointF(30,30))
        g = Qt.NativeGestureType
        for _ in range(2):
            self.assertTrue(self.tools.magnify(event(g.BeginNativeGesture)))
            self.assertTrue(self.tools.magnify(event(g.ZoomNativeGesture,.25)))
            self.assertTrue(self.tools.magnify(event(g.ZoomNativeGesture,.15)))
            self.assertAlmostEqual(self.clip["style"]["camera_scale"],exp(.4))
            if _==0:
                self.tools.cancel()
                self.assertEqual(self.clip["style"],start)
            else:
                self.assertTrue(self.tools.magnify(event(g.EndNativeGesture)))
        self.assertEqual(len(self.doc.undo_stack),1)
        self.doc.undo()
        self.assertEqual(self.clip["style"],start)

    def test_context_commands_and_unavailable_guards(self):
        c = self.canvas
        def menu():
            pt = self.local()
            event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse,pt,c.mapToGlobal(pt))
            app.sendEvent(c,event)
            return next(m for m in c.findChildren(QMenu) if m.isVisible())
        popup = menu()
        self.assertEqual([a.text() for a in popup.actions()],["调整蒙版内取景","镜像摄像头"])
        self.assertTrue(all(not a.icon().isNull() for a in popup.actions()))
        popup.actions()[0].trigger()
        popup.close()
        self.assertEqual(c.framing,self.clip["id"])
        popup = menu()
        self.assertEqual(popup.actions()[0].text(),"完成蒙版取景")
        popup.actions()[1].trigger()
        popup.close()
        self.assertTrue(self.clip["style"]["camera_mirror"])
        self.tools.finish()
        at = QPointF(self.local())
        for key in ("playing","skimming"):
            setattr(c,key,True)
            self.assertFalse(c.within_camera(at))
            setattr(c,key,False)
        self.doc.data["locks"]=["camera"]
        self.assertFalse(c.within_camera(at))
        self.doc.data["locks"]=[]
        self.doc.data["hidden"]=["camera"]
        self.assertTrue(c.within_camera(at))
        with self.doc.edit("隐藏画面"):
            self.clip["style"]["camera_visible"] = False
        self.assertFalse(c.within_camera(at))

    def test_selected_motion_writes_target_not_base_and_undo(self):
        c,d = self.canvas,self.doc
        before = deepcopy(self.clip["style"])
        shot = d.add_effect("camera_motion",0,4,x=.5,y=.5,size=.35,opacity=1.,
                            shape="circle",roundness=.6,transition=.1)
        grip = self.tools.target().handle.toPoint()
        QTest.mousePress(c,LEFT,NONE,grip)
        QTest.mouseMove(c,grip+QPoint(190,145))
        QTest.mouseRelease(c,LEFT,NONE,grip+QPoint(190,145))
        self.assertEqual(shot["size"],1.)
        self.assertEqual(self.pages[-1],"effect")
        self.assertEqual(self.clip["style"],before)
        d.undo()
        shot = d.lookup(shot["id"])
        self.assertEqual(shot["size"],.35)
        p = self.local()
        QTest.mousePress(c,LEFT,NONE,p)
        QTest.mouseMove(c,p-QPoint(55,0))
        QTest.mouseRelease(c,LEFT,NONE,p-QPoint(55,0))
        self.assertLess(shot["x"],.5)
        self.assertEqual(shot["y"],.5)
        self.assertEqual(self.clip["style"],before)
        self.assertEqual(d.selection,[shot["id"]])

    def test_video_inset_behind_and_higher_layers(self):
        c,d = self.canvas,self.doc
        p = self.local()
        item = d.add_effect("image",0,4,path=self.screen,x=.5,y=.5,w=.35,h=.3,layer=7)
        video = d.add_effect("video",0,4,path=self.screen,x=.5,y=.5,w=.40,h=.4,
                             video_aspect=9/16,layer=3,shape="rectangle",camera_mode="inset")
        self.assertEqual(c.geometry_for_time()["camera_hit_layer"],12.5)
        self.assertFalse(c.within_camera(QPointF(p)))
        QTest.mouseClick(c,LEFT,NONE,p)
        self.assertEqual(d.selection,[item["id"]])
        with d.edit("隐藏贴图"):
            item["hidden"] = True
        self.assertTrue(c.within_camera(QPointF(p)))
        self.select()
        with d.edit("放到视频后面"):
            video["camera_mode"] = "behind"
        self.assertEqual(c.geometry_for_time()["camera_hit_layer"],11.5)
        self.assertFalse(c.within_camera(QPointF(p)))
        QTest.mouseClick(c,LEFT,NONE,p)
        self.assertEqual(d.selection,[video["id"]])
        with d.edit("隐藏"):
            video["camera_mode"] = "hidden"
        self.assertFalse(c.within_camera(QPointF(p)))
        self.assertIsNone(self.tools.target())

    def test_motion_transparent_aperture_and_rounded_corners(self):
        c,d = self.canvas,self.doc
        slot = dict(x=.4,y=.35,width=.2,height=.3,radius=.5,
                    source="camera",aspect=16/9,aboveGraphics=False)
        motion = d.add_effect("motion",0,4,path=self.screen,x=.5,y=.5,w=1.,h=1.,cameraSlot=slot,layer=3)
        t = self.tools.target()
        self.assertEqual(t.data["camera_hit_layer"],14.25)
        self.assertEqual(t.data["camera_host"],motion["id"])
        self.assertTrue(c.within_camera(t.rect.center()))
        corner = t.rect.topLeft()+QPointF(6,6)
        self.assertFalse(c.within_camera(corner))
        self.select()
        QTest.mouseClick(c,LEFT,NONE,corner.toPoint())
        self.assertEqual(d.selection,[motion["id"]])
        item = d.add_effect("image",0,4,path=self.screen,x=.5,y=.5,w=.25,h=.35,layer=5)
        self.assertFalse(c.within_camera(t.rect.center()))
        d.choose()
        with d.edit("移到下层"):
            item["layer"] = 1
        self.assertTrue(c.within_camera(t.rect.center()))
        with d.edit("移到上层"):
            slot["aboveGraphics"] = True
        self.assertTrue(c.within_camera(t.rect.center()))

    def test_caption_and_hotkey_receive_hits_even_above_front_camera(self):
        c,d = self.canvas,self.doc
        p = self.local()
        item = d.add_effect("subtitle",0,4,x=.5,y=.5,size=44,text="字幕",anchor="center")
        self.assertTrue(c.hit_overlay(item,QPointF(p)))
        self.assertFalse(c.within_camera(QPointF(p)))
        QTest.mouseClick(c,LEFT,NONE,p)
        self.assertEqual(d.selection,[item["id"]])
        with d.edit("隐藏字幕"):
            item["hidden"] = True
        self.assertTrue(c.within_camera(QPointF(p)))
        key = d.add_effect("key",0,4,x=.5,y=.5,size=32,text="A")
        self.assertFalse(c.within_camera(QPointF(p)))
        QTest.mouseClick(c,LEFT,NONE,p)
        self.assertEqual(d.selection,[key["id"]])

    def test_screening_and_crop_suspend_controls(self):
        c = self.canvas
        self.frame()
        point = QPointF(self.local())
        c.setProperty("screening",True)
        self.assertFalse(c.within_camera(point))
        self.assertFalse(self.tools.badge.isVisible())
        c.setProperty("screening",False)
        c.crop = [0.,0.,1.,1.]
        self.assertFalse(c.within_camera(point))
        c.crop = None
        self.assertTrue(c.within_camera(point))
        c.playing = True
        c.repaint()
        self.assertIsNone(c.framing)
        self.assertFalse(self.tools.badge.isVisible())

    def test_only_camera_full_screen_and_badge_at_bottom(self):
        c,d = self.canvas,self.doc
        with d.edit("全屏"):
            self.clip.update(camera_only=True)
            self.clip["style"].update(camera_fullscreen=True)
        self.assertEqual(c.area("camera"),c.rect_for_frame())
        self.frame()
        badge = self.tools.badge
        self.assertTrue(c.rect().contains(badge.geometry()))
        self.assertGreater(badge.y(),c.height()/2)
        QTest.mouseDClick(c,LEFT,NONE,self.local())
        self.assertIsNone(c.framing)
        self.assertFalse(badge.isVisible())

    def test_inspector_selection_matches_native_camera_layout(self):
        # 52591892352 editor-camera-layout/framing, 1001x563pt canvas.
        # The native editor window starts at y=31 and the canvas at (487,63).
        c = self.canvas
        with self.doc.edit("原版画幅"):
            self.clip["style"] = camera_style(dict(shape="方形",position=dict(x=.96,y=.47),size=.29,
                                                   borderWidth=3,roundness=.5),1280,720)
        c.resize(1001,563)
        c.inspector = SimpleNamespace(page="camera")
        c.repaint()
        t = self.tools.target()
        self.assertTrue(t.selected)
        box = t.outer.translated(487,94)
        self.assertEqual(tuple(round(value) for value in box.getRect()),(1270,282,166,166))
        self.assertEqual(t.handle-t.outer.bottomRight(),QPointF(2,2))
        c.inspector.page = "home"
        self.assertFalse(self.tools.target().selected)

    def test_synthetic_paired_media_drag_save_reload_and_delivery(self):
        import av
        import numpy as np
        from engine import Renderer, export_video
        from studio.storage import load, save
        from test_engine_video import make_video
        root = Path(self.files.name)
        main = root/"合成录屏.mp4"
        camera = root/"合成人像.mp4"
        make_video(main,w=320,h=180,count=48)
        make_video(camera,w=320,h=240,count=48)
        d,c = self.doc,self.canvas
        style = deepcopy(self.clip["style"])
        d.data = load(main)[0]
        d.position = .6
        self.clip.update(camera=str(camera),camera_duration=2.,style=style)
        d._signal("画布")
        self.select()
        grip = self.tools.target().handle.toPoint()
        QTest.mousePress(c,LEFT,NONE,grip)
        QTest.mouseMove(c,grip+QPoint(13,16))
        QTest.mouseRelease(c,LEFT,NONE,grip+QPoint(13,16))
        self.assertGreater(self.layout()["size"],.3)
        p = self.local()
        QTest.mousePress(c,LEFT,NONE,p)
        QTest.mouseRelease(c,LEFT,NONE,p-QPoint(77,25))
        self.assertLess(self.layout()["position"]["x"],.5)
        self.frame()
        p = self.local()
        QTest.mousePress(c,LEFT,NONE,p)
        QTest.mouseMove(c,p+QPoint(18,10))
        QTest.mouseRelease(c,LEFT,NONE,p+QPoint(18,10))
        self.assertLess(self.clip["style"]["camera_focus_x"],.5)
        self.tools.finish()
        d.choose()
        path = root/"双轨合成.dogscproject"
        save(d.data,path,create=True)
        reopened,_,warnings = load(path)
        self.assertFalse(warnings)
        actual = native_camera(resolved_style(reopened,reopened["clips"][0]),
                               reopened["width"],reopened["height"])
        expected = self.layout()
        self.assertEqual(actual["shape"],expected["shape"])
        self.assertAlmostEqual(actual["size"],expected["size"])
        for point in ("position","contentPosition"):
            for axis in ("x","y"):
                self.assertAlmostEqual(actual[point][axis],expected[point][axis])
        with Renderer(d.data) as before, Renderer(reopened) as after:
            reference = before.render(.6,320,180)
            self.assertTrue(np.array_equal(reference,after.render(.6,320,180)))
            self.assertIsNotNone(after.geometry["camera"])
        dest = root/"双轨画面.mp4"
        export_video(reopened,dest,width=320,height=180,fps=30,start=.5,end=.9,codec="av1",quality="high")
        with av.open(str(dest)) as movie:
            frames = [frame.to_ndarray(format="bgr24") for frame in movie.decode(video=0)]
        self.assertEqual(len(frames),12)
        error = np.abs(frames[3].astype(np.float32)-reference)
        self.assertLess(error.mean(),6.)
