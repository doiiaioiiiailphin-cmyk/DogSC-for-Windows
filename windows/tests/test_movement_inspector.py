"""Real Qt gestures and project edits on an isolated synthetic five-second clip."""
from __future__ import annotations
from copy import deepcopy
import unittest
import test_editor_actions as fixture
from test_studio import Qt, QPoint, QTest, until
from engine.native_motion import geometry, binding
from studio import movement_edits as ops, storage

LEFT=Qt.MouseButton.LeftButton
NONE=Qt.KeyboardModifier.NoModifier


class MovementInspector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.Actions.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.Actions.tearDownClass.__func__(cls)

    def setUp(self):
        fixture.Actions.setUp(self)
        self.ui=self.w.inspector
        self.ui.expanded_sections.clear()
        self.ui.disclosures.clear()
        self.ui.motion_mode="zoom"
        self.ui.show_page("motion")
        QTest.qWait(80)

    def click(self,name,option=...):
        obj=self.ui.inputs[name]
        if option is not ...:obj=obj.buttons[option]
        self.assertTrue(obj.isEnabled(),name)
        QTest.mouseClick(obj,LEFT)
        QTest.qWait(85)

    def add(self,key="tilt"):
        if key=="tilt":
            self.click("motion_type","tilt")
            self.assertIn("screen_stage",self.ui.inputs)
            self.click("add_tilt")
        else:self.click("movement_"+key)
        self.assertIn("motion_pages",self.ui.inputs)
        self.assertEqual(self.ui.page,"effect")
        self.assertEqual(self.ui.item["type"],"tilt" if key=="tilt" else "zoom")
        return self.ui.item

    def drag(self,obj,a,b):
        size=len(self.doc.undo_stack)
        QTest.mousePress(obj,LEFT,NONE,a)
        QTest.mouseMove(obj,b,8)
        QTest.mouseRelease(obj,LEFT,NONE,b,8)
        QTest.qWait(60)
        self.assertIsNone(self.doc._gesture)
        self.assertEqual(len(self.doc.undo_stack),size+1)

    def enter(self,key,text,accept=True):
        area=self.ui.inputs[key]
        QTest.mouseDClick(area,LEFT,NONE,area.rect().center())
        self.assertTrue(area.box.isVisible())
        QTest.keyClicks(area.box,text)
        QTest.keyClick(area.box,Qt.Key.Key_Return if accept else Qt.Key.Key_Escape)
        QTest.qWait(90)
        self.assertIsNone(self.doc._gesture)

    def test_movement_press_covers_preview_and_card(self):
        from PySide6.QtGui import QColor
        from studio.theme import ink

        button=self.ui.inputs["movement_push"]
        self.assertTrue(until(lambda:button.shelf.frame is not None))
        QTest.mouseMove(self.w,QPoint(4,4))
        QTest.qWait(380)
        def samples():
            image=button.grab().toImage()
            scale=image.devicePixelRatio()
            return [image.pixelColor(round(x*scale),round(15*scale)).getRgb()[:3]
                    for x in (18,button.width()-45)]
        before=samples()
        button.setDown(True)
        try:
            pressed=samples()
        finally:
            button.setDown(False)
        for base,actual in zip(before,pressed):
            for a,b,c in zip(base,actual,QColor(ink.title).getRgb()):
                self.assertAlmostEqual(b,.88*a+.12*c,delta=2)
        self.assertEqual(samples(),before)

    def test_01_live_stage_insertion_and_drag(self):
        shot=self.add()
        self.assertTrue(until(lambda:self.ui.inputs["focus_map"].frame is not None))
        pad=self.ui.inputs["tilt_map"]
        self.assertEqual(pad.property("accessibilityIdentifier"),"screen-motion.tilt-pad")
        self.assertFalse(pad.grab().isNull())
        aa,bb=shot["pitch"],shot["yaw"]
        point=pad.rect().center()
        self.drag(pad,point,point+QPoint(21,-30))
        expected=geometry(aa,bb,21,-30,tilt=True)
        self.assertEqual((shot["pitch"],shot["yaw"]),expected[:2])
        self.doc.undo()
        self.assertEqual((self.ui.item["pitch"],self.ui.item["yaw"]),(aa,bb))
        self.doc.undo(True)
        self.assertEqual((self.ui.item["pitch"],self.ui.item["yaw"]),expected[:2])

    def test_drag_delivers_in_order_and_rejects_previous_edit_on_release_and_seek(self):
        from PySide6.QtGui import QImage, QColor
        monitor=self.w.monitor
        self.add()
        def frame(name):
            image=QImage(8,8,QImage.Format.Format_RGB32)
            image.fill(QColor(name))
            return image
        def send(pair,name):
            monitor._show_frame(frame(name),self.doc.position,*pair)
        def shown():
            return monitor.canvas.frame.pixelColor(1,1).name()
        def edit(amount):
            with self.doc.edit("调整"):
                self.doc.lookup(self.ui.item["id"])["yaw"]=amount
            return monitor.render_rev,monitor.epoch
        self.doc.begin("调整")
        try:
            one=edit(2.7)
            two=edit(7.5)
            three=edit(15.25)
            send(one,"#102030")
            self.assertEqual(shown(),"#102030")
            send(two,"#405060")
            send(one,"#654321")
            self.assertEqual(shown(),"#405060")
            monitor.seek(.4)
            send(three,"#123123")
            self.assertEqual(shown(),"#405060")
            four=edit(21.5)
            five=edit(23.)
            send(four,"#aabbcc")
            self.assertEqual(shown(),"#aabbcc")
        finally:
            self.doc.commit()
        send(five,"#7a8b9c")
        self.assertEqual(shown(),"#aabbcc")
        saved=monitor.render_rev,monitor.epoch
        self.doc.undo()
        send(saved,"#9a8b7c")
        self.assertEqual(shown(),"#aabbcc")
        send((monitor.render_rev,monitor.epoch),"#abcdef")
        self.assertEqual(shown(),"#abcdef")
        monitor.request()

    def test_padding_readout_tracks_pointer_and_leaves_with_rail(self):
        self.ui.global_style=True
        self.ui.show_page("layout")
        QTest.qWait(80)
        rail=self.ui.inputs["padding"]
        feedback=self.w.monitor.canvas.feedback
        self.assertIsNone(feedback.owner)
        QTest.mousePress(rail,LEFT,NONE,QPoint(26,14))
        self.assertIs(feedback.owner,rail)
        before=feedback.value
        QTest.mouseMove(rail,QPoint(87,14),5)
        self.assertIs(feedback.owner,rail)
        self.assertEqual(feedback.value[0],"画布边距")
        self.assertNotEqual(before,feedback.value)
        QTest.mouseRelease(rail,LEFT,NONE,QPoint(87,14))
        self.assertIsNone(feedback.owner)
        self.assertIsNone(self.doc._gesture)
        self.doc.undo()

    def test_monitor_volume_preserves_last_audible_without_creating_edits(self):
        m=self.w.monitor
        before=self.doc.revision,len(self.doc.undo_stack)
        m.volume.setValue(33.125)
        m.mute.click()
        self.assertEqual(m.output.volume(),0.)
        self.assertEqual(m.volume.value(),0)
        self.assertEqual(m.mute.property("glyph"),"speakerOff")
        m.mute.click()
        self.assertAlmostEqual(m.output.volume(),.33125,places=6)
        self.assertEqual(m.mute.property("glyph"),"speaker")
        m.volume.setValue(0)
        m.mute.click()
        self.assertAlmostEqual(m.output.volume(),.33125,places=6)
        QTest.mouseDClick(m.volume,LEFT,NONE,m.volume.rect().center())
        self.assertEqual(m.output.volume(),1.)
        self.assertEqual(before,(self.doc.revision,len(self.doc.undo_stack)))

    def test_selecting_playing_hint_pauses_and_opens_corresponding_track(self):
        m=self.w.monitor
        c=m.canvas
        effect=self.doc.add_effect("key",0.,3.,activity="copy",text="Ctrl+C")
        self.doc.choose()
        self.w.timeline.set_keys_expanded(False)
        m.seek(.85)
        self.assertTrue(until(lambda:c.controls.shape(effect) is not None))
        here=c.controls.shape(effect).path.boundingRect().center().toPoint()
        mark=self.doc.revision
        m.play()
        self.assertTrue(c.playing)
        QTest.mouseClick(c,LEFT,NONE,here)
        self.assertFalse(m.playing)
        self.assertEqual(self.doc.selection,[effect["id"]])
        self.assertTrue(self.w.timeline.keys_expanded)
        self.assertIn("key_actions",self.ui.inputs)
        self.assertEqual(self.doc.revision,mark)
        self.assertIsNone(c.drag)
        self.w.timeline.set_keys_expanded(False)

    def test_preview_front_edges_follow_original_poses(self):
        from studio.tilt_inspector import _card_transform
        from PySide6.QtCore import QPointF
        # The reference cards in 52671800274 and 52671806182 show the
        # left, right and lower edges respectively nearest to the viewer.
        poses=geometry(0,0,0,0,tilt=True)
        def edges(i):
            pitch,yaw=poses[6+2*i:8+2*i]
            matrix=_card_transform(pitch,yaw,2.2,136.,137.,55.5)
            a,b,c,d=[matrix.map(QPointF(x,y)) for x,y in
                     ((-68.,-38.),(68.,-38.),(68.,38.),(-68.,38.))]
            return tuple((q-p).manhattanLength() for p,q in ((a,d),(b,c),(a,b),(d,c)))
        left,right,top,bottom=edges(0)
        self.assertGreater(left,right)
        left,right,top,bottom=edges(1)
        self.assertGreater(right,left)
        left,right,top,bottom=edges(2)
        self.assertGreater(bottom,top)
        left,right,top,bottom=edges(3)
        self.assertAlmostEqual(left,right)
        self.assertAlmostEqual(top,bottom)

    def test_motion_scope_keyboard_and_quiet_button_state(self):
        self.click("motion_type","tilt")
        add=self.ui.inputs["add_tilt"]
        self.assertEqual(add.property("glyph"),"plus.circle.fill")
        self.assertEqual(add._button_surface.style,"quiet")
        self.assertEqual(add.property("sourceSize"),11)
        add.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.qWait(40)
        self.assertTrue(add.hasFocus())
        QTest.keyClick(add,Qt.Key.Key_Return,Qt.KeyboardModifier.ShiftModifier)
        self.assertIn("add_tilt",self.ui.inputs)
        QTest.keyClick(add,Qt.Key.Key_Return)
        self.assertTrue(until(lambda: "tilt_map" in self.ui.inputs))
        self.assertEqual(self.ui.item["type"],"tilt")

    def test_02_pose_presets_exact_entry_and_cancel(self):
        shot=self.add()
        poses=geometry(0,0,0,0,tilt=True)
        for i,key in enumerate(("左倾","右倾","俯视","正面")):
            self.click("tilt_presets",key)
            self.assertEqual((shot["pitch"],shot["yaw"]),poses[6+i*2:8+i*2])
        self.enter("axis_pitch","12.5")
        self.assertEqual(self.ui.item["pitch"],12.5)
        self.assertFalse(any(b.isChecked() for b in self.ui.inputs["tilt_presets"].buttons.values()))
        before=deepcopy(self.doc.data)
        size=len(self.doc.undo_stack)
        self.enter("axis_yaw","-22.5",False)
        self.assertEqual(self.doc.data,before)
        self.assertEqual(len(self.doc.undo_stack),size)
        self.enter("axis_roll","512")
        self.assertEqual(self.ui.item["roll"],poses[4])
        self.enter("axis_yaw","-91")
        self.assertEqual(self.ui.item["yaw"],-poses[3])

    def test_exact_entry_units_invalid_commit_and_signed_rounding(self):
        self.add()
        self.enter("axis_yaw","-12,5")
        field=self.ui.inputs["axis_yaw"]
        self.assertEqual(self.ui.item["yaw"],-12.5)
        self.assertEqual(field.accessibleDescription(),"-13°")
        before=deepcopy(self.doc.data)
        count=len(self.doc.undo_stack)
        QTest.mouseDClick(field,LEFT,NONE,field.rect().center())
        self.assertEqual(field.box.selectedText(),"-13")
        QTest.keyClicks(field.box,"14!")
        self.assertFalse(field.valid)
        QTest.keyClick(field.box,Qt.Key.Key_Return)
        QTest.qWait(90)
        self.assertEqual(self.doc.data,before)
        self.assertEqual(len(self.doc.undo_stack),count)
        self.assertIsNone(self.doc._gesture)
        field=self.ui.inputs["axis_yaw"]
        QTest.mouseDClick(field,LEFT,NONE,field.rect().center())
        field.box.setText("-10，5度")
        field.box.textEdited.emit(field.box.text())
        QTest.keyClick(field.box,Qt.Key.Key_Return)
        QTest.qWait(90)
        self.assertEqual(self.ui.item["yaw"],-10.5)

    def test_03_tilt_follows_and_expands(self):
        shot=self.add()
        self.click("pointer_follow")
        self.assertTrue(shot["automatic"])
        self.click("tilt_details")
        self.assertIn("dynamic_tilt",self.ui.inputs)
        self.click("dynamic_tilt")
        self.assertTrue(shot.get("dynamic_tilt"))
        for field,value in (("perspective",1.18),("scale",2.02),("roll",-75.4)):
            self.ui.inputs[field].setValue(round(value*(10 if field=="roll" else 100)))
            self.assertAlmostEqual(shot[field],value)
        summary=self.ui.inputs["tilt_details"].accessibleDescription()
        self.assertIn("1.18",summary)
        self.assertIn("75.4",summary)
        self.enter("axis_roll","12.7")
        self.assertEqual(self.ui.inputs["roll"].value(),127)
        self.assertIn("12.7",self.ui.inputs["tilt_details"].accessibleDescription())
        self.click("pointer_follow")
        self.assertFalse(self.ui.item["automatic"])
        self.assertNotIn("dynamic_tilt",self.ui.inputs)

    def test_04_screen_duration_and_entrance(self):
        self.add()
        self.click("motion_pages","timing")
        for name,value in (("duration",2.1),("transition",.55),("exit_transition",.68)):
            self.ui.inputs[name].setValue(round(value*100))
            QTest.qWait(10)
        shot=self.ui.item
        self.assertAlmostEqual(ops.body(shot),2.1)
        self.assertAlmostEqual(shot["preferred_enter"],.55)
        self.assertAlmostEqual(shot["preferred_exit"],.68)
        self.assertEqual((shot["fade_in"],shot["fade_out"]),(.55,.68))
        self.click("pace","push")
        self.assertNotIn("transition",self.ui.inputs)
        self.click("pace","hold")
        self.assertIn("transition",self.ui.inputs)
        for edge in ("下方","左侧","右侧","上方",None):
            self.click("screen_entrance",edge)
            self.assertEqual(self.ui.item.get("screen_entrance"),edge)
        self.click("screen_back")
        self.assertEqual(self.ui.page,"motion")
        self.assertEqual(self.doc.selected(),[])
        self.assertTrue(any(e["type"]=="tilt" for e in self.doc.data["effects"]))

    def test_05_focus_map_drag_and_center(self):
        shot=self.add("push")
        self.assertTrue(shot["automatic"])
        field=self.ui.inputs["focus_map"]
        start=field.rect().center()
        self.drag(field,start,start+QPoint(28,-10))
        self.assertFalse(shot["automatic"])
        self.assertGreater(shot["x"],.5)
        self.assertLess(shot["y"],.5)
        self.click("focus_center")
        self.assertEqual((shot["x"],shot["y"]),(.5,.5))
        self.enter("focus_X","22.7%")
        self.assertAlmostEqual(shot["x"],.227)

    def test_06_drag_graph_control_points(self):
        shot=self.add("hold")
        self.click("motion_pages","timing")
        apply=self.ui.inputs["apply_scale"]
        self.assertEqual(apply._button_surface.style,"quiet")
        self.assertFalse(apply.isEnabled())
        self.assertFalse(apply.grab().isNull())
        for i in (0,1,2):
            view=self.ui.inputs["envelope"]
            points={node:QPoint(round(x),round(y)) for node,x,y in view.sample()["points"]}
            start=points[i]
            end=start+QPoint(-18 if i==2 else 0,0 if i==2 else -8)
            start_values=(shot["scale"],shot["exit_transition"])
            self.drag(view,start,end)
            self.assertNotEqual(start_values,(shot["scale"],shot["exit_transition"]))
            self.assertGreaterEqual(shot["exit_transition"],0)
        self.click("shot_timing")
        start=ops.body(shot)
        self.click("plus_duration")
        self.assertAlmostEqual(ops.body(shot),start+.1)
        self.click("minus_duration")
        self.assertAlmostEqual(ops.body(shot),start)

    def test_07_tilt_without_pointer_and_safe_delete(self):
        self.doc.data["clips"][0].pop("pointer",None)
        self.add()
        self.assertFalse(self.ui.inputs["pointer_follow"].isEnabled())
        self.click("delete_movement")
        self.assertFalse(any(s["type"]=="tilt" for s in self.doc.data["effects"]))
        self.doc.undo()
        self.assertEqual(self.ui.item["type"],"tilt")

    def test_08_roundtrip_saved_movement(self):
        self.add()
        self.click("tilt_presets","左倾")
        self.enter("axis_roll","32.5")
        self.click("motion_pages","timing")
        self.click("screen_entrance","下方")
        self.click("motion_pages","effects")
        self.click("texture_macro")
        source=deepcopy(self.ui.item)
        path=self.base/"运动和透视.dogscproject"
        storage.save(self.doc.data,path,create=True)
        loaded=storage.load(path)
        if isinstance(loaded,tuple):loaded=loaded[0]
        effects=loaded["effects"]
        restored=next(v for v in effects if v["type"]=="tilt")
        for key in ("pitch","yaw","roll","perspective","scale","screen_entrance","lens"):
            self.assertEqual(restored.get(key),source.get(key))
        self.assertEqual(binding(loaded,restored,0.),binding(self.doc.data,self.ui.item,0.))
        # A Windows save also carries a stock v28 manifest. Exercise its
        # native fields independently of the Windows editor snapshot.
        import json
        from formats import load_mac
        data=json.loads((path/"project.json").read_bytes())
        data.pop("edit")
        data.pop("dogscWindows")
        native,_=load_mac(path,data)
        reopened=next(v for v in native["effects"] if v["type"]=="tilt")
        for key in ("pitch","yaw","roll","perspective","scale","screen_entrance","lens"):
            self.assertEqual(reopened.get(key),source.get(key),key)
        self.assertEqual(binding(native,reopened,0.),binding(loaded,restored,0.))

    def test_new_zoom_inherits_manual_3d_depth_and_reset_is_undoable(self):
        self.add()
        self.click("motion_pages","effects")
        self.click("focus_active")
        self.click("focus_mode","manual")
        self.ui.inputs["focus_angle"].setValue(32)
        QTest.qWait(60)
        self.click("vignette_active")
        self.click("texture_macro")
        first=self.ui.item
        patch=deepcopy(self.doc.data["shot_creation_lens"])
        self.assertAlmostEqual(patch["focus"],.55)
        self.assertAlmostEqual(patch["focus_angle"],32.)
        self.assertAlmostEqual(patch["vignette"],.3)
        self.assertNotIn("texture",patch)
        second=ops.place(self.ui,"hold",3.1,end=4.2)
        self.assertEqual(second["lens"],patch)
        self.assertIsNot(first["lens"],second["lens"])
        QTest.qWait(65)
        self.click("motion_pages","effects")
        self.click("reset_effects")
        self.assertEqual(self.doc.data["shot_creation_lens"],{})
        self.assertNotIn("lens",second)
        self.assertEqual(first["lens"]["focus_angle"],32.)
        self.doc.undo()
        self.assertEqual(self.doc.data["shot_creation_lens"],patch)
