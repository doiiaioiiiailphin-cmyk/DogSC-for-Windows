"""Exercise direct-manipulation hit areas in real Qt events with synthetic media."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage
from test_studio import app, QTest, until
from engine.native_canvas import geometry, chrome
from engine.native_motion import geometry as angles
from studio.document import Document, new_clip, new_project
from studio.monitor import Canvas
from studio.theme import configure, ink

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier


class Geometry(unittest.TestCase):
    def test_stock_chrome_and_rotation_snap(self):
        self.assertEqual(chrome(2),(.018,.88,1.5,.3,2.))
        self.assertEqual(chrome(0)[:3],(0.,0.,0.))
        self.assertEqual(geometry(1,800,600,99,101,300,200,300,100,0)[0],90.)
        self.assertEqual(geometry(1,800,600,99,101,300,200,300,100,90)[0],-180.)
        self.assertEqual(geometry(4,800,600,-900,0,1.,0.,500,1,1,0)[0],.7)
        self.assertEqual(geometry(4,800,600,2000,0,1.,0.,500,1,0,0)[0],4.)
        self.assertEqual(geometry(6,800,600,-100,0,200,200,300,200,.4)[0],.03)
        with self.assertRaises(ValueError):
            geometry(1,0,0)
        with self.assertRaises(ValueError):
            geometry(1,800,600,float("nan"))
        with self.assertRaises(ValueError):
            geometry(11,800,600,0,0,.5,.4,.1,.1,0,0,1.,8)

    def test_alignment_with_multiple_peers_and_alt(self):
        peers = (.11,.4,.15,.2, .54,.4,.15,.2, .22,.9,.1,.1, .5,.85,.1,.1,
                 .3,.07,.05,.05, .18,.08,.07,.09)
        def result(enabled):
            return geometry(11,1000,600,3,0,.4,.5,.1,.1,0,0,enabled,6,*peers)
        self.assertAlmostEqual(result(1)[0],.4)
        self.assertAlmostEqual(result(1)[6],.26)
        self.assertAlmostEqual(result(1)[9],.54)
        self.assertAlmostEqual(result(0)[0],.403)
        self.assertLess(result(0)[6],0)


class CanvasGestures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName() != "offscreen":
            raise unittest.SkipTest("requires offscreen Qt")
        cls.original = ink.language, "dark" if ink.dark else "light"
        cls.resources = Path(__file__).resolve().parents[2]/"dogsc"/"Resources"
        configure(cls.resources,"zh","light")
        cls.files = TemporaryDirectory()
        cls.path = str(Path(cls.files.name)/"sample.png")
        image = QImage(320,180,QImage.Format.Format_RGB32)
        image.fill(0xffccdef1)
        if not image.save(cls.path):
            raise RuntimeError("sample frame")

    @classmethod
    def tearDownClass(cls):
        configure(cls.resources,*cls.original)
        cls.files.cleanup()

    def setUp(self):
        d = self.doc = Document(new_project("motion",[new_clip(self.path,5.)],1280,720))
        d.position = .75
        c = self.canvas = Canvas(d)
        c.frame = QImage(self.path)
        c.resize(960,540)
        d.changed = lambda *_:c.update()
        c.show()
        QTest.qWait(10)
        self.controls = c.controls

    def tearDown(self):
        self.canvas.close()
        self.canvas.deleteLater()
        app.processEvents()

    def add(self,kind="tilt",**overrides):
        values = dict(x=.5,y=.5,transition=.15,exit_transition=.1)
        if kind=="tilt":
            values.update(pitch=2.,yaw=3.,roll=0.,scale=1.,perspective=.65)
        elif kind=="zoom":
            values.update(scale=1.5)
        item = self.doc.add_effect(kind,0.,3.,**(values|overrides))
        QTest.qWait(25)
        return item

    def drag(self,p,dx,dy,*,kind=None):
        c = self.canvas
        a = p.toPoint()
        b = a+QPoint(dx,dy)
        QTest.mouseMove(c,a)
        before = len(self.doc.undo_stack)
        old_time = self.doc.position
        QTest.mousePress(c,LEFT,NONE,a)
        self.assertIsNotNone(self.controls.gesture())
        if kind:
            self.assertEqual(self.controls.gesture().action,kind)
        QTest.mouseMove(c,a+QPoint(dx//2,dy//2),2)
        QTest.mouseMove(c,b,2)
        QTest.qWait(12)
        self.assertIsNotNone(self.doc._gesture)
        self.assertIsNone(self.canvas.quick.bar)
        self.assertEqual(self.doc.position,old_time)
        QTest.mouseRelease(c,LEFT,NONE,b,2)
        QTest.qWait(15)
        self.assertIsNone(c.drag)
        self.assertIsNone(self.doc._gesture)
        self.assertEqual(len(self.doc.undo_stack),before+1)
        self.assertEqual(self.controls.interaction_time(),old_time)
        self.assertFalse(c.snap)
        self.assertEqual(self.doc.position,old_time)

    def test_body_tilt_undo_redo_cancel(self):
        item = self.add()
        s = self.controls.shape()
        self.assertEqual(len(s.grips),4)
        # Canvas synchronizes the floating actions on a zero timer after paint.
        until(lambda: self.canvas.quick.bar is not None, timeout=2)
        self.assertIsNotNone(self.canvas.quick.bar)
        p = s.puck+QPointF(78,52)
        orig = deepcopy(item)
        self.drag(p,38,-24,kind="body")
        expected = angles(2.,3.,38,-24,tilt=True)
        self.assertAlmostEqual(item["pitch"],expected[0])
        self.assertAlmostEqual(item["yaw"],expected[1])
        until(lambda: self.canvas.quick.bar is not None, timeout=2)
        self.assertIsNotNone(self.canvas.quick.bar)
        self.doc.undo()
        self.assertEqual(self.doc.selected()[0],orig)
        self.doc.undo(True)
        self.assertEqual(self.doc.selected()[0],item)
        saved = deepcopy(self.doc.data)
        self.assertTrue(self.controls.press(p))
        self.controls.move(p-QPointF(41,28))
        self.assertNotEqual(saved,self.doc.data)
        self.assertTrue(self.controls.cancel())
        self.assertEqual(saved,self.doc.data)
        self.assertIsNone(self.doc._gesture)

    def test_all_four_screen_corners(self):
        self.add(pitch=-6,yaw=7,roll=9)
        for i in range(4):
            with self.subTest(index=i):
                s = self.controls.shape()
                ax,ay = s.axes[i]
                self.drag(s.grips[i],round(-48*ax),round(-48*ay),kind="corner"+str(i))
                self.assertLess(self.doc.selected()[0]["scale"],1.)
                self.doc.undo()

    def test_hover_before_selecting_an_overlay_and_screen_is_not_a_drag(self):
        c = self.canvas
        sticker = self.add("image",path=self.path,w=.24,h=.14,preserve_aspect=True)
        self.doc.choose()
        before = deepcopy(self.doc.data)
        idle = c.grab().toImage()
        middle = self.controls.shape(sticker).pivot
        self.assertTrue(self.controls.hover(middle))
        self.assertEqual(self.controls.hovered,(sticker["id"],"over"))
        QTest.qWait(240)
        self.assertNotEqual(c.grab().toImage(),idle)
        self.assertTrue(self.controls.hover(middle+QPointF(193,0)))
        self.assertEqual(self.controls.hovered,(self.doc.data["clips"][0]["id"],"over"))
        self.assertEqual(self.controls.rollover[0].kind,"base")
        self.controls.hover(None)
        self.assertEqual(self.controls.hovered,(None,""))
        self.assertIsNone(self.controls.gesture())
        self.assertFalse(self.doc.selection)
        self.assertEqual(before,self.doc.data)

    def test_key_hint_cut_uses_right_piece_and_rounded_hit_surface(self):
        from test_studio import until
        c = self.canvas
        left = self.doc.add_effect("key",0.,1.,activity="typing",group_id="shared")
        right = self.doc.add_effect("key",1.,1.,activity="typing",group_id="shared")
        self.doc.choose()
        self.doc.position=.89
        self.assertTrue(until(lambda:self.controls.shape(left) is not None))
        box = self.controls.shape(left).path.boundingRect()
        self.assertEqual(self.controls.keyboard_hint(box.center()),left)
        self.assertIsNone(self.controls.keyboard_hint(box.topLeft()+QPointF(.5,.5)))
        self.doc.position=1.
        self.assertEqual(self.controls.keyboard_hint(box.center()),right)
        self.assertTrue(self.controls.hover(box.center()))
        self.assertEqual(self.controls.hovered,(right["id"],"over"))
        QTest.mouseClick(c,LEFT,NONE,box.center().toPoint())
        self.assertEqual(self.doc.selection,[right["id"]])
        self.assertEqual(self.controls.shape().kind,"key")
        self.assertFalse(c.grab().isNull())
        self.assertIsNone(c.drag)
        with self.doc.edit("隐藏"):
            self.doc.data["style"]["key_visible"]=False
        self.assertIsNone(self.controls.keyboard_hint(box.center()))
        self.assertIsNone(c.active())

    def test_anchor_retains_auto_and_rotation_double_click(self):
        item = self.add(automatic=True)
        self.drag(self.controls.shape().puck,73,-35,kind="puck")
        self.assertTrue(item["automatic"])
        self.assertGreater(item["x"],.5)
        self.assertLess(item["y"],.5)
        QTest.mouseDClick(self.canvas,LEFT,NONE,self.controls.shape().puck.toPoint())
        self.assertEqual((item["x"],item["y"]),(.5,.5))
        self.drag(self.controls.shape().handle,60,45,kind="rotate")
        self.assertGreater(item["roll"],5.)
        QTest.mouseDClick(self.canvas,LEFT,NONE,self.controls.shape().handle.toPoint())
        self.assertEqual(item["roll"],0.)

    def test_automatic_zoom_manual_reset_and_controls_guard(self):
        item = self.add("zoom",automatic=True)
        self.drag(self.controls.shape().puck,55,38,kind="puck")
        self.assertFalse(item["automatic"])
        self.assertNotIn("follow_reference",item)
        self.assertGreater(item["x"],.5)
        self.assertGreater(item["y"],.5)
        QTest.mouseDClick(self.canvas,LEFT,NONE,self.controls.shape().puck.toPoint())
        self.assertEqual((item["x"],item["y"]),(.5,.5))
        self.doc.data["locks"].append("zoom")
        self.assertFalse(self.controls.press(self.controls.shape().puck))
        self.doc.data["locks"].clear()
        for name in ("playing","skimming"):
            setattr(self.canvas,name,True)
            self.assertIsNone(self.controls.shape())
            setattr(self.canvas,name,False)
        item["target"] = "video"
        self.assertIsNone(self.controls.shape())

    def test_trackpad_magnification_uses_a_frozen_start_scale(self):
        from types import SimpleNamespace
        from math import exp
        g = Qt.NativeGestureType
        def event(kind,n=0.):
            return SimpleNamespace(gestureType=lambda:kind,value=lambda:n,position=lambda:QPointF(40,40))
        def zoom(delta):
            self.assertTrue(self.controls.magnify(event(g.ZoomNativeGesture,delta)))
        start,end = event(g.BeginNativeGesture),event(g.EndNativeGesture)
        self.assertTrue(self.controls.magnify(start))
        zoom(.1)
        zoom(.15)
        self.assertTrue(self.controls.magnify(end))
        self.assertAlmostEqual(self.doc.data["style"]["scale"],exp(.25))
        self.assertEqual(len(self.doc.undo_stack),1)
        self.doc.undo()
        item = self.add("tilt")
        self.assertTrue(self.controls.magnify(start))
        zoom(.2)
        zoom(.3)
        self.assertAlmostEqual(item["scale"],exp(.5))
        self.assertTrue(self.controls.cancel())
        self.assertAlmostEqual(self.doc.selected()[0]["scale"],1.)
        item = self.add("zoom",scale=2.)
        zoom(3.)
        self.assertTrue(self.controls.magnify(end))
        self.assertEqual(item["scale"],6.)
        zoom(-2.)
        self.assertTrue(self.controls.magnify(end))
        self.assertEqual(item["scale"],1.)
        self.canvas.framing="camera"
        self.assertFalse(self.controls.magnify(start))

    def test_preview_time_only_changes_during_interaction(self):
        self.doc.position = 0.
        self.add(transition=.5)
        s = self.controls.shape()
        self.controls.press(s.puck)
        self.assertEqual(self.controls.interaction_time(),0.)
        self.controls.move(s.puck+QPointF(-20,32))
        self.assertGreater(self.controls.interaction_time(),.1)
        self.assertEqual(self.doc.position,0.)
        self.controls.release(s.puck+QPointF(-20,32))
        self.assertEqual(self.controls.interaction_time(),0.)

    def _check_inspector_focus(self, kind):
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from engine import frame_geometry
        from engine.native_canvas import interaction_time
        from studio.movement_views import focus_map

        doc, canvas = self.doc, self.canvas
        doc.position = 0.
        item = self.add(kind, scale=1.6, transition=.7, automatic=False)
        ui = canvas.inspector = QWidget()
        self.addCleanup(ui.close)
        ui.doc, ui.item, ui.inputs = doc, item, {}
        ui.form = QVBoxLayout(ui)
        ui.refresh = lambda *_: None
        view = focus_map(ui)
        ui.resize(314,240)
        ui.show()
        app.processEvents()
        size = canvas.rect_for_frame().size().toSize()
        for control, delta in ((view, QPoint(-31,38)), (ui.inputs["focus_X"], QPoint(19,0)),
                               (ui.inputs["focus_Y"], QPoint(-17,0))):
            start = control.rect().center()
            before = item["x"],item["y"]
            QTest.mousePress(control,LEFT,NONE,start)
            QTest.mouseMove(control,start+delta,2)
            self.assertNotEqual((item["x"],item["y"]),before)
            expected = interaction_time(doc.data,item,doc.position)
            self.assertAlmostEqual(expected,.7)
            self.assertEqual(self.controls.interaction_time(),expected)
            frame = frame_geometry(doc.data,expected,size.width(),size.height())["canvas_frame"]
            self.assertEqual(canvas.geometry_for_time()["canvas_frame"],frame)
            self.assertEqual(doc.position,0.)
            for state in ("skimming","playing"):
                setattr(canvas,state,True)
                self.assertEqual(self.controls.interaction_time(),0.)
                setattr(canvas,state,False)
            QTest.mouseRelease(control,LEFT,NONE,start+delta)
            app.processEvents()
            self.assertEqual(self.controls.interaction_time(),0.)
            self.assertEqual(doc.position,0.)
            self.assertNotEqual(canvas.geometry_for_time()["canvas_frame"],frame)
        doc.begin("other")
        self.assertEqual(self.controls.interaction_time(),0.)
        doc.commit()

    def test_tilt_focus_map_and_axes_preview_settled_pose_on_entry(self):
        self._check_inspector_focus("tilt")

    def test_zoom_focus_map_and_axes_preview_settled_pose_on_entry(self):
        self._check_inspector_focus("zoom")

    def test_group_outlines_and_focus_handles(self):
        left=self.add("image",path=self.path,w=.22,x=.24,preserve_aspect=True)
        right=self.add("image",path=self.path,w=.22,x=.72,preserve_aspect=True)
        self.doc.choose(left,right,focus=right["id"])
        self.assertEqual(self.controls.shape().id,right["id"])
        secondary,=self.controls.group_shapes(self.controls.shape())
        self.assertEqual(secondary.id,left["id"])
        self.controls.hover(secondary.pivot)
        self.assertEqual(self.controls.hovered,(left["id"],"over"))
        self.assertFalse(self.controls._hit(secondary.pivot)[1])
        self.doc.choose(left,right,focus=left["id"])
        self.assertEqual(self.controls.shape().id,left["id"])
        self.canvas.playing=True
        self.assertFalse(list(self.controls.group_shapes(None)))
        self.canvas.playing=False
        right["hidden"]=True
        self.assertFalse(list(self.controls.group_shapes(self.controls.shape())))
        self.doc.choose()
        self.assertIsNone(self.controls.shape())

    def test_sticker_rotation_radial_resize_and_move(self):
        item = self.add("image",path=self.path,w=.32,preserve_aspect=True,rotation=-19.)
        s = self.controls.shape()
        self.assertEqual(s.handle,self.canvas.sticker_handle(item))
        self.assertFalse(self.canvas.hit_overlay(item,self.canvas.bounds(item).topLeft()+QPointF(2,2)))
        self.drag(s.handle,49,35,kind="rotate")
        self.assertNotEqual(item["rotation"],-19.)
        s = self.controls.shape()
        grip = s.grips[2]
        delta = grip-s.pivot
        self.drag(grip,round(delta.x()*.3),round(delta.y()*.3),kind="corner2")
        self.assertAlmostEqual(item["w"],.32*1.3,delta=.003)
        self.assertEqual((item["x"],item["y"]),(.5,.5))
        self.drag(self.controls.shape().pivot,-54,34,kind="body")
        self.assertAlmostEqual(item["x"],.5-54/960)
        self.assertAlmostEqual(item["y"],.5+34/540)

    def test_screen_versus_timeline_selection(self):
        clip = self.doc.data["clips"][0]
        self.doc.choose(clip)
        self.assertIsNone(self.controls.shape())
        QTest.mouseClick(self.canvas,LEFT,NONE,self.canvas.rect().center())
        s = self.controls.shape()
        self.assertEqual(len(s.grips),1)
        self.drag(s.grips[0],-44,-21,kind="corner0")
        self.assertLess(self.doc.data["style"]["scale"],1.)
        self.drag(self.canvas.rect_for_frame().center(),21,-13,kind="body")
        self.assertGreater(self.doc.data["style"]["x"],.5)
        self.assertLess(self.doc.data["style"]["y"],.5)

    def test_rotated_zoom_and_source_mask_follow_display_axes(self):
        source=self.doc.data["clips"][0]
        source["media_rotation"]=dict(quarterTurns=1,adjustment=0.)
        zoom=self.add("zoom",automatic=False)
        self.drag(self.controls.shape().puck,24,0,kind="puck")
        self.assertAlmostEqual(zoom["x"],.5,places=5)
        self.assertLess(zoom["y"],.5)
        mask=self.add("blur",space="source",w=.22,h=.18,radius=20.)
        s=self.controls.shape()
        self.drag(s.path.boundingRect().center(),22,0,kind="body")
        self.assertLess(mask["y"],.5)
        self.assertAlmostEqual(mask["x"],.5,delta=.002)

    def test_projected_mask_resize_and_move(self):
        self.add(pitch=8.,yaw=-14.,roll=17.)
        item = self.add("blur",space="source",w=.28,h=.18,radius=20.)
        s = self.controls.shape()
        self.assertEqual(len(s.grips),4)
        self.assertGreater(abs(s.grips[0].y()-s.grips[1].y()),10.)
        self.drag(s.grips[2],45,23,kind="corner2")
        self.assertGreater(item["w"],.28)
        self.assertGreaterEqual(item["h"],.02)
        self.drag(self.controls.shape().path.boundingRect().center(),43,30,kind="body")
        self.assertGreater(item["x"],.5)
        self.assertLessEqual(item["x"]+item["w"]/2,1.)

    def test_video_hit_radius_and_stable_center(self):
        item = self.add("video",path=self.path,w=.28,h=.28,shape="circle",video_aspect=9/16.,fit="cover")
        s = self.controls.shape()
        self.assertEqual(s.kind,"video")
        self.assertEqual(s.hit(s.grips[2]),"corner2")
        self.assertFalse(self.canvas.hit_overlay(item,s.grips[2]-QPointF(16,16)))
        self.drag(s.grips[2],-32,-32,kind="corner2")
        self.assertEqual((item["x"],item["y"]),(.5,.5))
        self.assertLess(item["w"],.28)
        self.assertAlmostEqual(item["h"],item["w"]*16/9.)
        self.drag(self.controls.shape().pivot,55,1)
        self.assertAlmostEqual(item["y"],.5)
        self.assertGreater(item["x"],.5)

    def test_motion_clamps_handles_and_scales_about_stable_origin(self):
        item = self.add("motion",path=self.path,w=1.,h=1.)
        s = self.controls.shape()
        self.assertEqual(s.grips[0],QPointF(7,7))
        self.assertEqual(s.grips[-1],QPointF(7,533))
        self.drag(s.grips[1],-70,61,kind="corner1")
        self.assertEqual(item["w"],item["h"])
        self.assertLess(item["w"],1.)
        self.assertEqual((item["x"],item["y"]),(.5,.5))
        self.assertAlmostEqual(self.canvas.bounds(item).width(),960*item["w"])

    def test_subtitle_moves_group_vertically_and_ignores_sideways(self):
        item = self.add("subtitle",text="字幕",anchor="bottom",y=.9,size=43)
        next_item = self.doc.add_effect("subtitle",3.,1.,text="下一句",y=.9,x=.5,size=43,anchor="bottom")
        self.doc.choose(item,next_item)
        s = self.controls.shape()
        self.assertEqual(s.kind,"subtitle")
        self.drag(s.pivot,-76,-54)
        for e in (item,next_item):
            self.assertAlmostEqual(e["x"],.5)
            self.assertAlmostEqual(e["y"],.8)
        self.doc.undo()
        self.assertEqual([e["y"] for e in self.doc.selected()],[.9,.9])

    def test_same_position_resolves_visual_layers(self):
        d,c = self.doc,self.canvas
        higher = self.add("image",path=self.path,w=.27,rotation=-12.,layer=5)
        lower = self.add("image",path=self.path,w=.18,layer=2)
        p = self.controls.shape().pivot
        self.assertEqual(self.controls.top_item(p),lower)
        d.choose()
        self.assertEqual(self.controls.top_item(p),higher)
        video = self.add("video",path=self.path,w=.31,h=.31,layer=4,shape="rectangle",video_aspect=9/16)
        self.assertEqual(self.controls.top_item(p),higher)
        QTest.mouseClick(c,LEFT,NONE,p.toPoint())
        self.assertEqual(d.selected(),[higher])
        d.data["hidden"].append("sticker")
        self.assertEqual(self.controls.top_item(p),higher)
        higher["hidden"] = True
        self.assertEqual(self.controls.top_item(p),video)

    def test_edited_scene_survives_project_reload_and_video_delivery(self):
        import av
        import numpy as np
        from engine import Renderer, export_video
        from studio.storage import load, save
        from test_engine_video import make_video
        root = Path(self.files.name)
        src = root / "画布合成.mp4"
        make_video(src, count=60)
        doc = self.doc
        doc.data = load(src)[0]
        doc.position = .6
        doc._signal("打开")
        doc.split(1.2)
        doc.data["clips"][1]["media_rotation"]=dict(quarterTurns=1,adjustment=7.5)
        movement = self.add(pitch=-6.,yaw=3.,roll=7.)
        self.drag(self.controls.shape().puck,-37,31)
        self.drag(self.controls.shape().handle,29,12)
        a = movement["pitch"], movement["yaw"], movement["roll"]
        self.assertNotEqual(a[2],7.)
        mask = self.add("blur",space="source",w=.19,h=.18,radius=25.)
        self.drag(self.controls.shape().grips[3],-20,25)
        sticker = self.add("image",path=self.path,w=.19,x=.63,y=.28,layer=0,preserve_aspect=True)
        self.drag(self.controls.shape().handle,-19,19)
        self.drag(self.controls.shape().pivot,20,44)
        self.assertNotEqual(sticker["rotation"],0.)
        doc.position = 1.6
        self.assertTrue(self.controls.shape().path.contains(self.controls.shape().pivot))
        self.drag(self.controls.shape().grips[2],9,11)
        doc.choose()
        target = root/"含 空格的画布项目.dogscproject"
        save(doc.data,target,create=True)
        loaded,_,warnings = load(target)
        self.assertFalse(warnings)
        self.assertEqual(len(loaded["clips"]),2)
        effects = {e["type"]:e for e in loaded["effects"]}
        for item,fields in ((movement,("x","y","pitch","yaw","roll")),
                            (sticker,("x","y","rotation","w")),(mask,("x","y","w","h"))):
            for key in fields:
                self.assertAlmostEqual(item[key],effects[item["type"]][key])
        with Renderer(doc.data) as before, Renderer(loaded) as after:
            for t in (.6,1.6):
                self.assertTrue(np.array_equal(before.render(t,320,180),after.render(t,320,180)))
            reference = after.render(1.6,320,180)
        dest = root/"跨片段画布.mp4"
        export_video(loaded,dest,width=320,height=180,fps=30,start=1.,end=2.,codec="av1",quality="high")
        with av.open(str(dest)) as movie:
            self.assertEqual(movie.streams.video[0].codec_context.codec.id,av.Codec("av1","r").id)
            frames = [f.to_ndarray(format="bgr24") for f in movie.decode(video=0)]
        self.assertEqual(len(frames),30)
        error = np.abs(frames[18].astype(np.float32)-reference)
        self.assertLess(error.mean(),6.)
