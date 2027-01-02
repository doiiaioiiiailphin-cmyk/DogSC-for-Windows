"""Clip details and editing, driven only by generated local media and offscreen Qt."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import av
import numpy as np
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from test_studio import Host, app, project, until

from studio.document import Document, finish, new_clip, new_project
from studio.segment_inspector import associated, marks, scene_command, stamp, supports, visual_style
from studio.storage import capture_project, load, save
from studio.timeline import MOVEMENT_MIME


class TestSegmentStyle(unittest.TestCase):
    def setUp(self):
        clips = [new_clip("generated.mp4", 3., source_id=str(i)) for i in (1,1,2)]
        clips.append(new_clip("generated.mp4", 2., inserted_id="insert", uses_frame_style=False))
        self.doc = Document(new_project("test", clips, 640, 360, 30))
        self.a,self.b,self.c,self.insert = self.doc.data["clips"]
        self.a["style"] = dict(cursor="system", radius=18., x=.35, system_volume=.42, mic_muted=True)
        self.a.update(crop=[.1,.2,.6,.7], crop_override=True)
        self.b["style"] = dict(cursor="hidden", radius=28., x=.65, system_volume=.2, mic_muted=False)
        self.c["style"] = dict(padding=12., camera_crop=[.1,.1,.8,.8])
        self.insert["style"] = dict(scale=1.2, shadow=.5)
        self.before = deepcopy(self.doc.data)

    def test_programme_appearance_excludes_audio_crop_and_inserts(self):
        self.assertTrue(scene_command(self.doc,self.a,"programme"))
        self.assertEqual(self.doc.data["style"],dict(cursor="system",radius=18.,x=.35))
        self.assertEqual(self.a["style"],dict(system_volume=.42,mic_muted=True))
        self.assertEqual(self.b["style"],dict(system_volume=.2,mic_muted=False))
        self.assertEqual(self.c["style"],dict(camera_crop=[.1,.1,.8,.8]))
        self.assertEqual(self.insert,self.before["clips"][-1])
        self.assertEqual(self.a["crop"],[.1,.2,.6,.7])
        self.assertEqual(self.b["crop"],[0.,0.,1.,1.])
        self.doc.undo()
        self.assertEqual(self.doc.data,self.before)

    def test_same_recording_and_inherit(self):
        self.assertTrue(scene_command(self.doc,self.a,"recording"))
        self.assertEqual(visual_style(self.a),visual_style(self.b))
        self.assertEqual(self.b["style"]["system_volume"],.2)
        self.assertFalse(self.b["style"]["mic_muted"])
        self.assertEqual(self.c,self.before["clips"][2])
        self.assertTrue(scene_command(self.doc,self.a,"inherit"))
        self.assertEqual(visual_style(self.a),{})
        self.assertEqual(self.a["style"],dict(system_volume=.42,mic_muted=True))
        self.assertTrue(scene_command(self.doc,self.a,"recording"))
        self.assertEqual(visual_style(self.b),{})
        self.assertFalse(scene_command(self.doc,self.insert,"programme"))
        self.doc.data["locks"].append("screen")
        self.assertFalse(scene_command(self.doc,self.b,"inherit"))

    def test_capabilities_times_and_coalesced_map(self):
        self.assertEqual(stamp(124.379),"2:04.37")
        self.assertEqual(stamp(-3.),"0:00.00")
        self.assertFalse(supports(self.insert,"canvas"))
        self.assertFalse(supports(self.insert,"cursor"))
        self.assertTrue(supports(self.insert,"screenEffects"))
        self.insert["uses_frame_style"]=True
        self.assertTrue(supports(self.insert,"canvas"))
        spans,selected=marks([dict(start=0,duration=.1),dict(start=.1,duration=.1),dict(start=.2,duration=9.8)],0,10.,100)
        self.assertEqual([(s.x(),s.width()) for s in spans],[(0.,2.),(3.,96.)])
        self.assertEqual((selected.x(),selected.width()),(0.,4.))

    def test_associated_clip_bounds(self):
        # ProjectTimeline.associatedEffectAudioClips excludes <=20ms, long beds,
        # and video-attached clips; a long effect is intentionally still listed.
        a = dict(type="audio",start=self.insert["start"],duration=1.)
        self.doc.data["effects"] = [a, a|{"duration":25.}, a|{"duration":.015},
                                    a|{"duration":25.,"audio_kind":"effect"}, a|{"video_origin":{"group":"A"}}]
        self.assertEqual([e["duration"] for e in associated(self.doc.data,self.insert)],[1.,25.])

    def test_overlay_freeze_splits_at_source_time_preserving_other_lanes(self):
        d = Document(new_project("test",[new_clip("a.mp4",5.)],640,360,30))
        overlay = d.add_effect("video",.5,3.,path="b.mp4",speed=2.,layer=2,volume=.7,**{"in":.4})
        original = deepcopy(d.data["clips"][0])
        neighbor = d.add_effect("image",4.,.4,path="b.png",layer=2)
        other = d.add_effect("text",4.,.4,text="title",layer=3)
        audio = d.add_effect("audio",4.,.4,path="c.wav",layer=2)
        d.choose(overlay)
        before=deepcopy(d.data)
        hold=d.freeze(1.5)
        self.assertEqual(d.selected(),[hold])
        self.assertTrue(hold["muted"])
        self.assertEqual(hold["speed"],0.)
        self.assertAlmostEqual(hold["in"],2.4)
        self.assertEqual((hold["start"],hold["duration"]),(1.5,2.))
        self.assertEqual(d.data["clips"][0],original)
        self.assertAlmostEqual(d.duration,6.4)
        self.assertTrue(d.data["clips"][-1]["overlay_tail"])
        self.assertEqual((neighbor["start"],other["start"],audio["start"]),(6.,4.,4.))
        right=next(e for e in d.data["effects"] if e["type"]=="video" and e["start"]>1.5)
        self.assertEqual(right["in"],2.4)
        self.assertEqual(right["speed"],2.)
        self.assertEqual(right["volume"],.7)
        self.assertEqual(right["start"],3.5)
        d.trim(hold,2.,False,dragging=True)
        self.assertEqual(neighbor["start"],4.5)
        self.assertEqual(right["start"],2.)
        self.assertEqual(len(d.data["clips"]),1)
        self.assertAlmostEqual(d.duration,5.)
        d.undo()
        self.assertAlmostEqual(d.duration,6.4)
        d.undo()
        self.assertEqual(before,d.data)

    def test_overlay_freeze_respects_tolerance_and_lock(self):
        for at,expected in ((.499, .5),(.501,.5),(3.499,3.5),(3.501,3.5)):
            doc=Document(new_project("test",[new_clip("a.mp4",5.)],640,360,30))
            video=doc.add_effect("video",.5,3.,path="b.mp4",speed=1.,layer=2)
            doc.choose(video)
            doc.data["locks"].append("layer:2")
            self.assertIsNone(doc.freeze(at))
            doc.data["locks"].clear()
            self.assertAlmostEqual(doc.freeze(at)["start"],expected)
            self.assertEqual(len(doc.data["effects"]),2)


class TestSegmentPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("Requires offscreen Qt")
        cls.tmp=tempfile.TemporaryDirectory()
        root=Path(cls.tmp.name)
        cls.host=Host(app,root/"prefs",root/"takes")
        for k,v in (("recorder/introduced",True),("recorder/show_guide",False),
                    ("onboarding.tour.editor.completed",True),("onboarding.editor.exportPreferences.v1.seen",True),
                    ("ui/theme","light"),("ui/language","zh"),("ui/follow_language",False),
                    ("cache/enabled",False),("edit/autosave",False)):
            cls.host.settings.setValue(k,v)
        cls.recording=project(root)
        cls.path=capture_project(cls.recording,[],False)
        cls.host.start(cls.path)
        cls.w=cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1560,971)
        cls.w.reflow()
        assert until(lambda:cls.w.isVisible())
        cls.ui=cls.w.inspector
        cls.d=cls.w.doc
        cls.d.split(2.)
        cls.d.split(3.5)
        cls.base=deepcopy(cls.d.data)

    @classmethod
    def tearDownClass(cls):
        cls.w._force=True
        cls.host.quit_app()
        cls.w.monitor.preview.thread.join(timeout=10)
        QTest.qWait(200)
        cls.tmp.cleanup()

    def setUp(self):
        self.w.monitor.pause()
        self.w.monitor.seek(0.)
        self.ui.home()
        self.ui.expanded_sections.clear()
        self.d.data=deepcopy(self.base)
        self.clips=self.d.data["clips"]
        self.select(0)

    def select(self,i):
        self.d.choose(self.clips[i])
        self.w.changed_selection()
        QTest.qWait(10)

    def click(self,k):
        self.ui.inputs[k].click()
        QTest.qWait(15)

    def test_prepared_title_sections_leave_with_the_clip_tab(self):
        from PySide6.QtWidgets import QPushButton
        from studio import title_design, title_scenes
        from studio.committing_text import CommittingTextField
        from studio.ink_library import add_sticker

        ui = self.ui
        ui.prepare_title_sections()
        self.assertTrue(until(lambda: len(ui._title_sections) == 4))
        scene = title_design.template("flipTime")
        parts = title_scenes.prepare(
            self.d.data, self.w.resources, self.w.cache_dir, scene, 2.,
            personal=False, draft=True,
            proxy=title_scenes._bundled_preview(scene, self.w.resources),
        )
        # The bundled preview is sufficient for testing the view hierarchy.
        parts[0][0].pop("_title_pending")
        title = title_scenes.commit(self.d, parts, 2., personal=False)[0]
        self.w.changed_selection()

        def check(count):
            QTest.qWait(20)
            fields = [f for f in ui.findChildren(CommittingTextField) if f.isVisible()]
            buttons = [b for b in ui.findChildren(QPushButton)
                       if b.isVisible() and b.text() in ("编辑样式", "存为模板")]
            self.assertEqual(len(fields), 2 * count)
            self.assertEqual(len(buttons), 2 * count)
            if count:
                self.assertIn(ui.inputs["title_style"], buttons)
                self.assertTrue(ui.inputs["title_sound"].isVisible())
                self.assertEqual(ui.inputs["title_style"].mapTo(ui.content, QPoint()).x(), 16)

        check(1)
        ui.inputs["clip_panes"].buttons[True].click()
        check(0)
        ui.inputs["clip_panes"].buttons[False].click()
        check(1)
        self.select(0)
        check(0)
        arrow = add_sticker(self.w, "ink.arrow.sketch")
        self.assertIsNotNone(arrow)
        check(0)
        for item in (title, arrow, title, arrow):
            self.d.choose(item)
            self.w.changed_selection()
            check(int(item is title))

    def test_windows_mockup_label_appearance_and_text(self):
        from studio.inspector_cards import frame_choice,frame_defaults
        ui=self.ui
        ui.show_page("mockup")
        def choose(index):
            ui.frame_grid.buttons[index].click()
            QTest.qWait(25)
        self.assertEqual([b.text() for b in ui.frame_grid.buttons],
                         ["无边框","Windows 窗口","Windows 浏览器","iPhone","iPad"])
        for legacy,new in (("windowLight","mac"),("windowDark","macDark"),
                           ("browserLight","browser"),("browserDark","browserDark")):
            self.assertEqual(frame_choice(legacy),new)
        choose(1)
        self.assertEqual((ui.values["toolbar_scale"],ui.values["frame_outer"]),(.96,22.))
        ui.inputs["frame_title"].textEdited.emit("Project")
        self.assertEqual(ui.values["frame_title"],"Project")
        ui._set_scene(frame_defaults("macDark"),"样机")
        choose(2)
        self.assertEqual(ui.values["frame"],"browserDark")
        ui.inputs["frame_address"].textEdited.emit("example.com")
        self.assertNotIn("frame_icon",ui.inputs)
        self.assertEqual((ui.values["toolbar_scale"],ui.values["frame_outer"]),(1.08,22.))
        choose(1)
        self.assertEqual(ui.values["frame"],"macDark")
        self.assertEqual(ui.inputs["frame_title"].text(),"Project")
        choose(2)
        self.assertEqual(ui.inputs["frame_address"].text(),"example.com")
        ui._set_scene(frame_defaults("browser"),"样机")
        choose(0)
        self.assertEqual(ui.values["frame"],"none")

    def test_frame_metadata_preview_cancel_commit_and_undo(self):
        from studio.inspector_cards import frame_defaults
        ui=self.ui
        ui.show_page("mockup")
        for style,key,help_text in (("browser","frame_address","修改浏览器地址"),
                                    ("mac","frame_title","修改窗口标题")):
            ui._set_scene(frame_defaults(style),"样机")
            QTest.qWait(60)
            original=ui.values[key]
            count=len(ui.doc.undo_stack)
            field=ui.inputs[key]
            self.assertEqual(field.toolTip(),help_text)
            self.assertEqual(field.height(),30)
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field,"test.example")
            self.assertEqual(ui.values[key],"test.example")
            self.assertEqual(len(ui.doc.undo_stack),count)
            QTest.keyClick(field,Qt.Key_Escape)
            QTest.qWait(60)
            self.assertEqual(ui.inputs[key].text(),original)
            self.assertEqual(ui.values[key],original)
            self.assertEqual(len(ui.doc.undo_stack),count)
            field=ui.inputs[key]
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field,"  DogSC Test  ")
            QTest.keyClick(field,Qt.Key_Return)
            self.assertFalse(field.hasFocus())
            self.assertEqual(ui.values[key],"DogSC Test")
            self.assertEqual(len(ui.doc.undo_stack),count+1)
            ui.doc.undo()
            QTest.qWait(80)
            self.assertEqual(ui.values[key],original)

    def test_window_icon_selection_remove_and_portable_save(self):
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QToolButton
        from engine.window_icon import icon_image
        from engine.style import resolved_style
        from studio.inspector_cards import frame_defaults
        ui=self.ui
        ui.show_page("mockup")
        ui._set_scene(frame_defaults("mac"),"样机")
        self.assertFalse(ui.values.get("frame_icon"))
        with tempfile.TemporaryDirectory() as tmp:
            image=QImage(256,256,QImage.Format.Format_ARGB32)
            image.fill(0xff3399ee)
            name=str(Path(tmp)/"图标.png")
            self.assertTrue(image.save(name))
            with patch("studio.inspector.QFileDialog.getOpenFileName",return_value=(name,"")):
                self.click("frame_icon")
            value=ui.values["frame_icon"]
            folder=Path(tmp)/"custom.dogscproject"
            save(self.d.data,folder,create=True)
            Path(name).unlink()
            doc,_,notice=load(folder)
            self.assertFalse(notice)
            saved=resolved_style(doc,doc["clips"][0])["frame_icon"]
            self.assertEqual(value,saved)
            self.assertEqual(icon_image(saved).pixelColor(20,20).name(),"#3399ee")
        ui._set_scene(frame_defaults("browser"),"样机")
        self.assertNotIn("frame_icon",ui.inputs)
        ui._set_scene(frame_defaults("macDark"),"样机")
        self.assertEqual(ui.values["frame_icon"],value)
        with patch("studio.inspector.QFileDialog.getOpenFileName",return_value=("","")):
            self.click("frame_icon")
        self.assertEqual(ui.values["frame_icon"],value)
        ui.findChild(QToolButton,"clearWindowIcon").click()
        QTest.qWait(20)
        self.assertEqual(ui.values["frame_icon"],"")
        self.d.undo()
        self.assertEqual(resolved_style(self.d.data,self.d.data["clips"][0])["frame_icon"],value)

    def test_clip_slide_paints_from_current_position_even_on_reversal(self):
        from studio import segmented
        ui = self.ui
        tabs = ui.inputs["clip_panes"]
        start, end = (tabs.buttons[key].x() for key in (False,True))
        self.assertLess(start,end)
        row = ui.home_rows["canvas"]
        original = segmented.thumb
        painted = []

        def record(painter,rect,dark):
            if painter.device() is tabs:
                painted.append(rect.x())
            original(painter,rect,dark)

        with patch("ui_motion.reduced",return_value=False), patch.object(segmented,"thumb",record):
            for key in (True,False):
                before = tabs.presented(tabs.selected).x()
                QTest.mousePress(tabs.buttons[key],Qt.MouseButton.LeftButton)
                painted.clear()
                QTest.mouseRelease(tabs.buttons[key],Qt.MouseButton.LeftButton)
                tabs.slide.pause()
                tabs.repaint()
                self.assertAlmostEqual(painted[0],before)
                self.assertAlmostEqual(painted[-1],before)
                self.assertIs(ui.home_rows["canvas"],row)
                self.assertEqual("clip_source" in ui.inputs,not key)
                tabs.slide.setCurrentTime(tabs.slide.duration()//3)
                tabs.repaint()
                self.assertGreater(painted[-1],start)
                self.assertLess(painted[-1],end if key else before)
            tabs.slide.setCurrentTime(tabs.slide.duration())
            tabs.repaint()
            self.assertAlmostEqual(painted[-1],start)

        with patch("ui_motion.reduced",return_value=True):
            QTest.keyClick(tabs.buttons[True],Qt.Key.Key_Space)
            self.assertTrue(ui.clip_canvas)
            self.assertEqual(tabs.presented(True).x(),end)

    def test_source_crop_and_delete_undo(self):
        self.click("clip_source")
        shelf=self.w.library.shelf
        self.assertEqual(self.w.library.section,"media")
        self.assertFalse(shelf.shared)
        self.assertEqual(shelf.type_filter,"recording")
        self.assertEqual(shelf.targets(),[self.clips[0]["path"]])
        with patch.object(self.w.monitor,"start_crop") as called:
            self.click("clip_crop")
            called.assert_called_once()
        self.click("clip_delete")
        self.assertEqual(len(self.d.data["clips"]),2)
        self.d.undo()
        self.assertEqual(self.d.data,self.base)

    def test_scene_scope_header_and_restore(self):
        ui = self.ui
        self.clips[0]["style"].update(frame="browserDark", frame_inner=7, radius=24)
        ui.back.click()
        QTest.qWait(30)
        self.assertEqual(ui.page, "home")
        self.assertEqual(ui.home_rows["mockup"].accessibleDescription(), "浏览器")
        self.assertIn("圆角 7", ui.home_rows["layout"].accessibleDescription())
        scope = ui.scope_button
        self.assertEqual(scope.text(), "独立外观")
        self.assertEqual(scope.accessibleName(), "片段外观")
        self.assertEqual(scope.toolTip(), "已覆盖此段的画面外观 · 调整仅作用于这一段")
        self.assertEqual(scope.parentWidget().toolTip(), scope.toolTip())
        self.assertEqual(scope.size().toTuple(), (73, 26))
        QTest.keyClick(scope, Qt.Key_Return)
        popup = app.activePopupWidget()
        self.assertIsNotNone(popup)
        self.assertEqual(popup.content.size().toTuple(), (246, 169))
        self.assertEqual([r.text() for r in popup.content.rows], ["恢复继承", "全片 · 3 段"])
        QTest.mouseClick(popup.content.rows[0], Qt.LeftButton)
        QTest.qWait(30)
        self.assertFalse(visual_style(self.clips[0]))
        self.assertEqual(ui.scope_button.text(), "继承全片")
        self.assertEqual(ui.scope_button.toolTip(), "继承全片画面外观 · 调整仅作用于这一段")
        QTest.keyClick(ui.scope_button, Qt.Key_Down)
        popup = app.activePopupWidget()
        self.assertIsNotNone(popup)
        self.assertEqual(popup.content.size().toTuple(), (246, 141))
        self.assertEqual([r.text() for r in popup.content.rows], ["全片 · 3 段"])
        popup.close()

    def test_appearance_return_and_switch_clip(self):
        ui=self.ui
        self.assertEqual(ui.page,"clip")
        self.assertTrue({"clip_info","clip_source","clip_delete","clip_crop","clip_actions"}<=ui.inputs.keys())
        self.click("clip_info")
        self.assertIn("clip_info",ui.expanded_sections)
        ui.inputs["clip_panes"].buttons[True].click()
        self.assertNotIn("clip_info",ui.inputs)
        self.assertIs(ui.item,self.clips[0])
        ui.home_rows["screenEffects"].click()
        self.assertEqual(ui.page,"screenEffects")
        self.assertFalse(ui.global_style)
        self.assertEqual(ui.back.property("accessibilityIdentifier"),"editor.segment.back")
        self.select(1)
        self.assertEqual(ui.page,"screenEffects")
        self.assertIs(ui.item,self.clips[1])
        ui.back.click()
        self.assertEqual(ui.page,"clip")
        self.assertTrue(ui.clip_canvas)
        self.assertEqual(ui.back.property("accessibilityIdentifier"),"editor.settings.back")
        ui.inputs["clip_panes"].buttons[False].click()
        self.assertNotIn("clip_info",ui.expanded_sections)
        for page in ("canvas","mockup","cursor"):
            ui.home_rows[page].click()
            self.assertEqual(ui.page,page)
            self.assertFalse(ui.global_style)
            ui.back.click()
            self.assertEqual(ui.page,"clip")
        ui.back.click()
        self.assertEqual(ui.page,"home")
        self.assertEqual(self.d.selection,[])
        self.assertFalse(ui.segment_tabs.isVisible())

    def test_motion_returns_to_the_scrolled_clip_before_first_frame(self):
        ui = self.ui
        self.addCleanup(app.setProperty, "dogsc.reducedMotion", app.property("dogsc.reducedMotion"))
        app.setProperty("dogsc.reducedMotion", False)
        self.addCleanup(ui.viewport.setMaximumHeight, ui.viewport.maximumHeight())
        ui.viewport.setMaximumHeight(330)
        QTest.qWait(50)
        bar = ui.viewport.verticalScrollBar()
        row = ui.home_rows["motion"]
        bar.setValue(row.mapTo(ui.content, QPoint()).y() - 125)
        offset = bar.value()
        self.assertGreater(offset, 0)
        origin = row.mapTo(ui, QPoint(34, row.height() // 2))
        row.click()
        layer = ui.navigation
        self.assertEqual(layer.origin, origin)
        layer.animation.setCurrentTime(layer.animation.duration())
        self.assertEqual(ui.back.property("accessibilityIdentifier"), "editor.segment.back")
        ui.back.click()
        self.assertEqual(ui.page, "clip")
        self.assertIs(ui.item, self.clips[0])
        self.assertEqual(bar.value(), offset)
        self.assertEqual(layer.origin, origin)
        layer.animation.setCurrentTime(layer.animation.duration())
        QTest.qWait(30)
        self.assertEqual(bar.value(), offset)
        row = ui.home_rows["motion"]
        self.assertEqual(row.mapTo(ui, QPoint(34, row.height() // 2)), origin)

    def test_audio_is_local_and_saves(self):
        ui=self.ui
        self.clips[0]["microphone"]=str(self.recording.system_audio)
        ui.refresh()
        self.assertIn("system_volume",ui.inputs)
        self.assertIn("mic_volume",ui.inputs)
        ui.inputs["system_volume"].setValue(46)
        ui.inputs["mic_volume"].setValue(37)
        self.click("mic_muted")
        self.assertEqual(self.clips[0]["style"]["system_volume"],.46)
        self.assertEqual(self.clips[0]["style"]["mic_volume"],.37)
        self.assertTrue(self.clips[0]["style"]["mic_muted"])
        self.assertFalse(ui.inputs["mic_volume"].isEnabled())
        self.assertNotIn("mic_muted", self.clips[1]["style"])
        self.assertEqual(self.d.data["style"],self.base["style"])
        self.assertFalse(visual_style(self.clips[0]))
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp)/"edited.dogscproject"
            save(self.d.data,dest,create=True)
            loaded=load(dest)[0]["clips"]
            self.assertAlmostEqual(loaded[0]["style"]["system_volume"],.46)
            self.assertTrue(loaded[0]["style"]["mic_muted"])
            self.assertFalse(loaded[1]["style"].get("mic_muted",False))

    def test_split_merge_boundary_and_gap(self):
        self.click("clip_actions")
        self.assertFalse(self.ui.inputs["clip_split"].isEnabled())
        self.w.monitor.seek(.01)
        self.assertFalse(self.ui.inputs["clip_split"].isEnabled())
        self.w.monitor.seek(.5)
        self.assertTrue(self.ui.inputs["clip_split"].isEnabled())
        self.click("clip_split")
        self.assertEqual(len(self.d.data["clips"]),4)
        self.assertAlmostEqual(self.d.selected()[0]["start"],.5)
        self.clips=self.d.data["clips"]
        self.select(0)
        self.click("clip_merge")
        self.assertEqual(len(self.d.data["clips"]),3)
        self.clips=self.d.data["clips"]
        self.d.trim(self.clips[0],1.5,False)
        self.select(0)
        self.click("clip_restore_after")
        self.assertEqual(len(self.d.data["clips"]),4)
        self.assertAlmostEqual(self.d.duration,5.)
        self.d.undo()
        self.assertAlmostEqual(self.d.duration,4.5)

    def test_freeze_and_flat_insert(self):
        self.d.freeze()
        QTest.qWait(10)
        ui=self.ui
        self.assertEqual(ui.item["speed"],0)
        self.assertTrue(ui.segment_subtitle.isVisible())
        self.assertEqual(ui.header_bar.height(),71)
        self.assertFalse({"clip_source","system_volume","clip_crop"}&ui.inputs.keys())
        self.assertEqual(set(ui.home_rows),{"layout","motion","screenEffects"})
        ui.inputs["clip_panes"].buttons[True].click()
        self.assertIn("clip_framing",ui.inputs)
        ui.inputs["clip_framing"].buttons[True].click()
        self.assertIn("canvas",ui.home_rows)
        self.assertTrue(ui.item["uses_frame_style"])
        self.d.undo()
        self.assertNotIn("canvas",ui.home_rows)

    def test_actual_motion_drop_and_native_range(self):
        t = self.w.timeline
        t.extra.update(("zoom","tilt"))
        self.w.reflow()
        QTest.qWait(40)
        y=next(r.center().y() for k,r in t.track_rects if k=="zoom")
        point=QPoint(round(t.x(1.)),round(y))
        for name in ("push","pull","hold"):
            mime=QMimeData()
            mime.setData(MOVEMENT_MIME,name.encode())
            args=(Qt.DropAction.CopyAction,mime,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier)
            enter=QDragEnterEvent(point,*args)
            t.dragEnterEvent(enter)
            self.assertTrue(enter.isAccepted())
            drop=QDropEvent(QPointF(point),*args)
            t.dropEvent(drop)
            self.assertTrue(drop.isAccepted())
            e=self.d.selected()[0]
            self.assertEqual((e["type"],e["pace"]),("zoom",name))
            self.assertAlmostEqual(e["start"],1.,delta=.02)
            self.d.undo()
        for name in ("hold","tilt"):
            t.createMovement.emit(name,1.,3.)
            e=self.d.selected()[0]
            self.assertEqual(e["type"],"tilt" if name=="tilt" else "zoom")
            self.assertAlmostEqual(e["start"],1.,delta=.01)
            self.assertAlmostEqual(finish(e)-e["exit_transition"],3.,delta=.01)
            self.d.undo()

    def test_fullscreen_retains_adjusted_frame_until_return_or_reset(self):
        card=self.w.invoke("black")
        ui=self.ui
        self.assertIn("system_volume",ui.inputs)
        ui.inputs["clip_panes"].buttons[True].click()
        self.assertIsNone(ui.scope_button)
        ui.inputs["clip_framing"].buttons[True].click()
        self.assertFalse(visual_style(card))
        ui.home_rows["layout"].click()
        ui.inputs["radius"].setValue(71)
        self.assertEqual(card["style"]["radius"],71)
        ui.inputs["clip_framing"].buttons[False].click()
        self.assertEqual(card["style"]["radius"],0)
        self.assertEqual(visual_style(card)["radius"],71)
        with tempfile.TemporaryDirectory() as td:
            dst=Path(td)/"framed.dogscproject"
            save(self.d.data,dst,create=True)
            graph=json.loads((dst/"project.json").read_bytes())
            segment=graph["timeline"]["sourceSequence"]["segments"][0]
            self.assertFalse(segment["media"]["usesFrameStyle"])
            self.assertEqual(segment["sceneStyle"]["canvas"]["cornerRadius"],71)
            self.assertEqual(visual_style(load(dst)[0]["clips"][0])["radius"],71)
        ui.inputs["clip_framing"].buttons[True].click()
        self.assertEqual(card["style"]["radius"],71)
        self.assertTrue(scene_command(self.d,card,"inherit"))
        self.assertFalse(visual_style(card))

    def test_editable_black_card_is_not_an_overlay_tail(self):
        # StillVideoMaker.makeSolid and insertBlackOnMainTrack retain an
        # editable source independent of the overlay-only extension clock.
        self.w.monitor.seek(1.25)
        self.d.add_effect("subtitle",1.5,.5,text="Later")
        self.d.data["locks"].append("screen")
        self.assertIsNone(self.w.invoke("black"))
        self.d.data["locks"].remove("screen")
        card=self.w.invoke("black")
        self.assertEqual(self.d.selected(),[card])
        self.assertEqual(card["source_duration"],60.)
        self.assertEqual((card["start"],card["duration"]),(1.25,2.))
        self.assertEqual(self.d.data["effects"][-1]["start"],3.5)
        self.assertFalse(card["has_audio"])
        with av.open(card["path"]) as movie:
            stream=movie.streams.video[0]
            self.assertEqual((stream.width,stream.height,stream.average_rate),(64,64,1))
            self.assertEqual(stream.codec_context.name,"h264")
            self.assertEqual(len(movie.streams.audio),0)
            frames=list(movie.decode(stream))
            self.assertEqual(len(frames),61)
            self.assertFalse(frames[0].to_ndarray(format="bgr24").any())
        with tempfile.TemporaryDirectory() as td:
            dst=Path(td)/"black.dogscproject"
            save(self.d.data,dst,create=True)
            graph=json.loads((dst/"project.json").read_bytes())
            media=graph["timeline"]["sourceSequence"]["segments"][1]["media"]
            self.assertNotIn("stillRole",media)
            self.assertEqual(media["fileDuration"],60.)
            self.assertEqual(media["name"],"黑场")
            self.assertFalse(load(dst)[0]["clips"][1].get("overlay_tail"))
        self.d.undo()
        self.assertAlmostEqual(self.d.duration,5.)
        self.assertAlmostEqual(self.d.data["effects"][-1]["start"],1.5)

    def test_rendered_primary_freeze_keeps_subtitles_independent_and_roundtrips(self):
        from engine.render import Renderer
        t=1.4
        self.w.monitor.seek(t)
        # Freeze only the main card. The title should stay on its own lane.
        data=deepcopy(self.d.data)
        with Renderer(data) as renderer:
            expected=renderer.render(t,640,360)
        self.d.add_effect("subtitle",.5,2.,text="Independent title")
        hold=self.w.invoke("freeze")
        self.assertTrue(hold["freeze_baked"])
        self.assertEqual(self.d.selected(),[hold])
        self.assertEqual(self.d.duration,7.)
        with av.open(hold["path"]) as movie:
            stream=movie.streams.video[0]
            self.assertEqual(stream.codec_context.profile,"4444")
            self.assertEqual(len(movie.streams.audio),0)
            frames=list(movie.decode(stream))
            self.assertEqual(len(frames),1)
            got=frames[0].to_ndarray(format="bgr24")
        self.assertLess(np.abs(got.astype(float)-expected).mean(),2.)
        self.ui.inputs["clip_panes"].buttons[True].click()
        self.ui.inputs["clip_framing"].buttons[True].click()
        self.assertTrue(hold["uses_frame_style"])
        with tempfile.TemporaryDirectory() as td:
            dst=Path(td)/"clock.dogscproject"
            save(self.d.data,dst,create=True)
            graph=json.loads((dst/"project.json").read_bytes())
            inserted=next(e["media"] for e in graph["timeline"]["sourceSequence"]["segments"] if "media" in e)
            self.assertTrue(inserted["usesFrameStyle"])
            self.assertEqual(inserted["stillRole"],"freeze")
            self.assertEqual(Path(hold["path"]).read_bytes(),(dst/inserted["path"]).read_bytes())
            self.assertTrue(load(dst)[0]["clips"][1]["uses_frame_style"])

    def test_overlay_freeze_decodes_raw_frame_at_real_placement(self):
        from engine.media import MediaPool,image_as_array
        source=Path(self.tmp.name)/"overlay-video.mp4"
        shutil.copyfile(self.recording.screen,source)
        self.w._add_media(source,.5,"sticker",(.2,2.7))
        self.w.monitor.seek(1.25)
        held=self.w.invoke("freeze")
        self.assertEqual(held["type"],"video")
        self.assertTrue(held["is_freeze"])
        pool=MediaPool()
        try:
            a=pool.frame(source,.95)
            b=pool.frame(held["path"],.0)
            self.assertLess(np.abs(image_as_array(a).astype(float)-image_as_array(b)).mean(),2.)
        finally:
            pool.close()
        with tempfile.TemporaryDirectory() as td:
            dst=Path(td)/"held.dogscproject"
            save(self.d.data,dst,create=True)
            graph=json.loads((dst/"project.json").read_bytes())
            videos=graph["timeline"]["videoClips"]
            self.assertEqual(len(videos),3)
            freeze=next(e for e in videos if e["isFreezeFrame"])
            self.assertEqual(freeze["sourceStart"],0.)
            self.assertEqual(freeze["playbackRate"],1.)
            self.assertEqual(freeze["volume"],0.)
            self.assertEqual(freeze["sourceFileEnd"],1.)

    def test_imported_video_and_image_roles_render_and_save(self):
        from engine.render import Renderer
        from PySide6.QtGui import QImage,QColor
        root=Path(self.tmp.name)
        video=root/"imported.mp4"
        shutil.copyfile(self.recording.screen,video)
        self.w._add_media(video,.5,"screen",(.3,2.))
        clip=self.d.selected()[0]
        self.assertIn("inserted_id",clip)
        self.assertFalse(clip["uses_frame_style"])
        self.assertNotIn("clip_source",self.ui.inputs)
        self.assertNotIn("clip_crop",self.ui.inputs)
        self.ui.inputs["clip_panes"].buttons[True].click()
        self.ui.inputs["clip_framing"].buttons[True].click()
        self.assertTrue(clip["uses_frame_style"])
        image=root/"asset.png"
        picture=QImage(320,180,QImage.Format.Format_RGB32)
        picture.fill(QColor("#78bcef"))
        self.assertTrue(picture.save(str(image)))
        self.w._add_media(image,self.d.duration,"screen",(.1,1.))
        still=self.d.selected()[0]
        self.assertTrue(still["inserted_image"])
        self.assertEqual(still["in"],0.)
        self.assertEqual(still["duration"],3.)
        self.assertEqual(still["source_duration"],60.)
        self.assertNotIn("clip_framing",self.ui.inputs)
        with Renderer(self.d.data) as renderer:
            sample=renderer.render(still["start"]+.2,640,360)
            self.assertGreater(sample.mean(),20.)
        with tempfile.TemporaryDirectory() as td:
            dst=Path(td)/"roles.dogscproject"
            save(self.d.data,dst,create=True)
            graph=json.loads((dst/"project.json").read_bytes())
            media=[e["media"] for e in graph["timeline"]["sourceSequence"]["segments"] if "media" in e]
            self.assertEqual(len(media),2)
            self.assertTrue(media[0]["usesFrameStyle"])
            self.assertAlmostEqual(media[0]["sourceAspectRatio"],640/360)
            self.assertTrue(media[1]["imagePath"].endswith(".png"))
            self.assertNotIn("stillRole",media[1])
            self.assertEqual(media[1]["fileDuration"],60.)
            reopened=load(dst)[0]
            still=next(c for c in reopened["clips"] if c.get("inserted_image"))
            self.assertEqual((still["duration"],still["source_duration"]),(3.,60.))

