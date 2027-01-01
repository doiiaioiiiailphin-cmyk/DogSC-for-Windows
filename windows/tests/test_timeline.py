"""Isolated timeline checks. Widgets run offscreen, using only synthetic media."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSettings, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from studio.document import Document, new_clip, new_project
from studio.timeline import Timeline
from studio.timeline_hints import help_at
from studio.timeline_metrics import MAX_ZOOM, Overview, film_tiles, ruler_label, ruler_layers, ticks
from studio.timeline_menu import context_items
from studio.timeline_waveform import analyze_audio, envelope
from studio.timeline_frames import display_sdr,display_rgb_array
from studio.jobs import image_bgr

CLICK = Qt.MouseButton.LeftButton
MOD = Qt.KeyboardModifier
APP = QApplication.instance() or QApplication([])


class Samples(QObject):
    ready = Signal()

    def __init__(self):
        super().__init__()
        self.n = 0
        self.frame = QImage(160,90,QImage.Format.Format_RGB888)
        self.frame.fill(0x6998BC)

    def get(self,path,*args,duration=None):
        if duration is not None:
            return np.ones(90,dtype=np.float32)*.2
        self.n += 1
        return self.frame


class TimeMath(unittest.TestCase):
    def test_monitor_transfer(self):
        pixels=np.random.default_rng(42).integers(0,256,(2,256,3),dtype=np.uint8)
        src=image_bgr(pixels)
        display=display_sdr(src,color_trc=2,color_primaries=2)
        self.assertFalse(src.colorSpace().isValid())
        self.assertTrue(display.colorSpace().isValid())
        self.assertIs(display_sdr(display,color_trc=1,color_primaries=1),display)
        self.assertIs(display_sdr(src,color_trc=16,color_primaries=9),src)
        self.assertIs(display_rgb_array(pixels,13,1),pixels)
        mapped=display_rgb_array(pixels,2,2)
        for y in range(2):
            for x in range(256):
                self.assertEqual(tuple(mapped[y,x,::-1]),display.pixelColor(x,y).getRgb()[:3])

    def test_ticks_and_tiles(self):
        self.assertEqual(ruler_label(59.9999),"01:00")
        self.assertEqual(ruler_label(60.5),"01:00.50")
        self.assertEqual([x[0] for x in ruler_layers(9,1790)],[1.,.5])
        self.assertLess(len(list(ticks(.1,1e7,1,2))),28)
        tiles = list(film_tiles(356.,45.,16/9,0,1.8,0,356))
        self.assertEqual([w for _,w,_ in tiles],[80.,80.,80.,80.,36.])
        self.assertTrue(all(0<=t<1.8 for _,_,t in tiles))
        self.assertLess(len(list(film_tiles(5e8,45,16/9,0,90,2e8,2e8+1900))),27)

    def test_overview(self):
        full=Overview.layout(118,202,1790,26,1,0)
        self.assertEqual(full.thumb.getRect(),(118.,207.,1790.,15.))
        self.assertEqual(full.part(125),"leading")
        self.assertEqual(full.part(1903),"trailing")
        self.assertEqual(full.resized("trailing",-895),(0.,.5))
        high=Overview.layout(118,202,1790,26,MAX_ZOOM,.5)
        self.assertEqual(high.thumb.width(),26)
        self.assertAlmostEqual(high.pan(1e9),1.-1/MAX_ZOOM)
        self.assertAlmostEqual(high.pan(-1e9),0.)

    def test_independent_channels(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio=Path(tmp)/"test.wav"
            pcm=np.zeros((48000,2),dtype="<i2")
            pcm[:24000]=[12000,-12000]
            with wave.open(str(audio),"wb") as f:
                f.setnchannels(2)
                f.setframerate(48000)
                f.setsampwidth(2)
                f.writeframes(pcm.tobytes())
            peaks=analyze_audio(audio,1)
            self.assertEqual(len(peaks.samples),1024)
            self.assertGreater(peaks.samples[32],.85)
            self.assertEqual(peaks.samples[800],0)
            self.assertIsNone(analyze_audio(audio,1,cancel=lambda:True))
            overlay=analyze_audio(audio,1,narration=True,overlay=True)
            self.assertEqual(len(overlay.samples),1200)


class TimelineTests(unittest.TestCase):
    def setUp(self):
        segments=[new_clip("generated.mp4",b-a,source_duration=9.,has_audio=True,
                           **{"in":a}) for a,b in ((0.,1.8),(1.8,5.1),(5.1,7.2),(7.2,9.))]
        self.doc=Document(new_project("Fixture",segments,1280,720))
        self.doc.add_effect("subtitle",.05,1.67,text="测试字幕")
        self.doc.add_effect("subtitle",1.82,2.5,text="测试范围")
        self.doc.choose()
        self.samples=Samples()
        self.t=Timeline(self.doc,self.samples)
        self.t.compression=.88
        self.t.resize(1920,228)
        self.t.seek.connect(lambda time:setattr(self.doc,"position",time))
        self.t.addMarker.connect(lambda time,size:self.doc.add_effect("marker",time,size,text="标记"))
        self.t.show()
        self.refresh()
        self.editor=SimpleNamespace(doc=self.doc,timeline=self.t,clipboard=None)

    def tearDown(self):
        self.t.close()
        self.t.deleteLater()
        APP.processEvents()

    def refresh(self):
        self.t.repaint()
        APP.processEvents()

    def at(self,time,y=9):
        return QPoint(round(self.t.x(time)),y)

    def test_native_film_crossfade_and_wave_reversal(self):
        import ui_motion
        before=APP.property("dogsc.reducedMotion")
        self.addCleanup(APP.setProperty,"dogsc.reducedMotion",before)
        APP.setProperty("dogsc.reducedMotion",False)
        self.t.show_wave=True
        film, wave=self.t._film_fade,self.t._wave_expansion
        film.pause()
        wave.pause()
        for ms in (0,16,60,100):
            for motion,name in ((film,"crossfade"),(wave,"fade")):
                motion.setCurrentTime(ms)
                self.assertAlmostEqual(motion.current,ui_motion.value(name,ms*.001))
            self.refresh()
        current=film.current
        self.t.show_wave=False
        self.assertAlmostEqual(film.begin,current)
        self.assertEqual(film.end,0.)
        APP.setProperty("dogsc.reducedMotion",True)
        self.t.show_wave=True
        self.assertEqual((wave.current,film.current),(1.,1.))

    def drag(self,a,b,modifier=MOD.NoModifier):
        QTest.mousePress(self.t,CLICK,modifier,a)
        QTest.mouseMove(self.t,b)
        QTest.mouseRelease(self.t,CLICK,modifier,b)
        self.refresh()

    def pick(self,item,mod=MOD.NoModifier):
        self.refresh()
        pt=next(r.center().toPoint() for r,e in self.t.slots if e["id"]==item["id"])
        QTest.mouseClick(self.t,CLICK,mod,pt)
        self.refresh()

    def test_primary_shift_anchor_and_additive_click(self):
        # EditorTimelinePrimaryEditing.selectPrimarySegment(extendingWith:)
        a,b,c,d=self.doc.data["clips"]
        self.pick(c)
        self.pick(a,MOD.ShiftModifier)
        self.assertEqual(self.doc.selected(),[a,b,c])
        self.pick(d,MOD.ShiftModifier)
        self.assertEqual(self.doc.selected(),[c,d])
        self.pick(b,MOD.ControlModifier|MOD.ShiftModifier)
        self.assertEqual(set(self.doc.selection),{e["id"] for e in [b,c,d]})
        self.pick(c,MOD.ControlModifier)
        self.assertEqual(set(self.doc.selection),{b["id"],d["id"]})
        self.pick(b)
        self.assertEqual(self.doc.selected(),[b])

    def test_shift_selects_a_single_packed_row_even_with_an_interleaved_layer(self):
        # EditorTimelineMultiSelection.rowSpan compares rect.minY, not type.
        self.t.resize(1400,640)
        main=[self.doc.add_effect("text",at,1.,layer=0,text=str(at)) for at in (.25,3.,6.)]
        side=self.doc.add_effect("text",2.,1.,layer=1,text="layer")
        overlap=self.doc.add_effect("text",3.1,1.,layer=0,text="overlap")
        self.pick(main[0])
        self.pick(main[-1],MOD.ShiftModifier)
        self.assertEqual(self.doc.selected(),main)
        self.pick(main[1],MOD.ShiftModifier)
        self.assertEqual(self.doc.selected(),main[:2])
        self.pick(side,MOD.ShiftModifier)
        self.assertEqual(self.doc.selected(),main[:2]+[side])
        self.pick(overlap,MOD.ControlModifier)
        self.assertIn(overlap,self.doc.selected())
        self.pick(main[0],MOD.ControlModifier)
        self.pick(main[0],MOD.ControlModifier)
        self.pick(main[2],MOD.ControlModifier|MOD.ShiftModifier)
        self.assertEqual(set(self.doc.selection),{e["id"] for e in main+[side,overlap]})
        self.pick(side)
        self.assertEqual(self.doc.selected(),[side])

    def test_marquee_cancel_restores_original_unless_a_structural_edit_intervened(self):
        a,b,c,d=self.doc.data["clips"]
        self.doc.choose(b,d)
        self.refresh()
        def sweep():
            QTest.mousePress(self.t,CLICK,MOD.NoModifier,self.at(.4))
            QTest.mouseMove(self.t,self.at(1.3,79))
            self.assertEqual(self.doc.selected()[0]["text"],"测试字幕")
        sweep()
        self.t.cancel_drag()
        self.assertEqual(self.doc.selected(),[b,d])
        QTest.mouseRelease(self.t,CLICK,MOD.NoModifier,self.at(1.3,79))
        sweep()
        with self.doc.edit("Test revision"):
            self.doc.data["clips"].remove(b)
            self.doc.choose(c)
        self.t.cancel_drag()
        QTest.mouseRelease(self.t,CLICK,MOD.NoModifier,self.at(1.3,79))
        self.assertEqual(self.doc.selected(),[c])

    def test_direct_overlay_selection_reveals_only_outside_interval(self):
        self.t.resize(1450,620)
        item=self.doc.add_effect("blur",3.,1.2)
        self.doc.choose()
        self.doc.position=1.
        self.pick(item)
        self.assertAlmostEqual(self.doc.position,3.)
        self.doc.position=3.25
        self.pick(item)
        self.assertAlmostEqual(self.doc.position,3.25)
        self.doc.position=1.25
        self.pick(item,MOD.ControlModifier)
        self.assertAlmostEqual(self.doc.position,1.25)

    def test_qt_subtitle_drag_uses_the_first_available_gap_and_releases_capture(self):
        self.t.snapping=False
        first,second=self.doc.data["effects"]
        self.doc.choose(first)
        self.refresh()
        def face():
            return next(r for r,e in self.t.slots if e["id"]==first["id"])
        def read():
            return self.doc.lookup(first["id"])
        a=face().center().toPoint()
        before=self.doc._snapshot()
        QTest.mousePress(self.t,CLICK,MOD.NoModifier,a)
        QTest.mouseMove(self.t,a+QPoint(60,0))
        active=self.t._overlay_drag
        self.assertTrue(active.close.alive)
        QTest.mouseMove(self.t,a+QPoint(148,0))
        self.assertIs(self.t._overlay_drag,active)
        QTest.mouseRelease(self.t,CLICK,MOD.NoModifier,a+QPoint(148,0))
        self.assertIsNone(self.t._overlay_drag)
        self.assertFalse(active.close.alive)
        self.assertAlmostEqual(read()["start"]+read()["duration"],second["start"])
        self.doc.undo()
        self.assertEqual(self.doc._snapshot(),before)
        self.refresh()
        grip=QPoint(round(face().right())-3,round(face().center().y()))
        self.drag(grip,grip+QPoint(180,0))
        self.assertAlmostEqual(read()["start"],first["start"])
        self.assertAlmostEqual(read()["start"]+read()["duration"],second["start"])
        self.doc.undo()
        self.assertEqual(self.doc._snapshot(),before)
        self.refresh()
        QTest.mousePress(self.t,CLICK,MOD.NoModifier,a)
        QTest.mouseMove(self.t,a+QPoint(130,0))
        self.t.cancel_drag()
        QTest.mouseRelease(self.t,CLICK,MOD.NoModifier,a+QPoint(130,0))
        self.assertEqual(self.doc._snapshot(),before)
        self.assertIsNone(self.t._overlay_drag)

    def test_1920_layout_and_zoom(self):
        self.assertEqual(self.t.gutter,106)
        self.assertEqual(self.t.ruler_height,46)
        self.assertEqual(self.t.overview_height,26)
        self.assertAlmostEqual(self.t.natural_tracks_height(),153.36)
        self.assertEqual([k for k,h in self.t.rows()],["subtitle","screen","zoom"])
        self.assertEqual(len(self.t.slots),6)
        for index,target in [(0,(127.9444,51.,332.1444,32.)),(2,(118.,93.,358.,66.)),
                             (4,(1132.3333,93.,417.6667,66.))]:
            np.testing.assert_allclose(self.t.slots[index][0].getRect(),target,atol=.0001)
        self.doc.position=2.1
        anchor=self.t.x(2.1)
        self.samples.n=0
        self.t.set_zoom(1e6)
        self.refresh()
        self.assertEqual(self.t.zoom,MAX_ZOOM)
        self.assertAlmostEqual(self.t.x(2.1),anchor,places=6)
        self.assertLess(self.samples.n,50)
        self.t.fit()
        self.assertEqual(self.t.scroll,0.)
        self.drag(QPoint(1905,215),QPoint(1010,215))
        self.assertAlmostEqual(self.t.zoom,2.)
        self.drag(QPoint(150,215),QPoint(1045,215))
        self.assertAlmostEqual(self.t.scroll,4.5)

    def test_four_title_panel_rounds_only_after_resolving_the_available_height(self):
        # EditorWorkspaceLayout.timelineHeight and EditorTimelineTransportUtilities
        # at 1920×971, fixture editor-fold-group (52703361565).
        from studio.workspace import metrics,panel_extent,preferred_height
        t=self.t
        t.compression=metrics(1920,971,1920,971)
        for i in range(4):
            self.doc.add_effect("text",.29*i,3.,text=str(i),layer=i)
        t._all_layers=True
        def fit():
            n=preferred_height(t.natural_tracks_height(),t.compression)
            t.panel_extent=panel_extent(n,971-53,t.compression)
            height=round(t.panel_extent-(48-6*t.compression)-1)
            t.resize(1920,height)
            self.refresh()
            return 971-height
        top=fit()
        self.assertEqual(top,583)
        self.assertAlmostEqual(t.panel_extent,431.2416)
        self.assertAlmostEqual(next(r.size for r in t._projected if r.key=="screen"),75.39909422175947)
        self.assertEqual([(top+r.y(),r.height()) for r,e in t.slots if e.get("type")=="text"],
                         [(634,31),(675,31),(716,30),(756,31)])
        t._toggle_folded("layers")
        self.assertEqual(fit(),715)
        t._toggle_folded("layers")
        self.assertEqual(fit(),592)
        self.assertEqual(next(row.more for row in t._projected if row.more),1)

    def test_overlay_blank_stays_put_and_ruler_sweeps_across_visible_rows(self):
        # EditorTimelineOverlayTracks.overlayClipRow and EditorTimelineMultiSelection.
        # These are main-window points from editor-select-range (52704265779).
        t=self.t
        for i in range(4):
            self.doc.add_effect("text",.29*i,3.,text=str(i),layer=i)
        t._all_layers=True
        t.panel_extent=431.2416
        t.resize(1920,388)
        self.doc.position=1.16
        self.refresh()
        def pt(x,y):
            return QPoint(x,y-583)
        for point,start,end in [
                ((251,651),(234,643),(547,783)),((1040,651),(1108,648),(511,781)),
                ((386,670),(333,670),(530,781))]:
            QTest.mouseClick(t,CLICK,MOD.NoModifier,pt(*point))
            self.assertFalse(self.doc.selected())
            self.drag(pt(*start),pt(*end))
            self.assertFalse(self.doc.selected())
            self.assertAlmostEqual(self.doc.position,1.16)
        self.drag(pt(411,618),pt(477,783))
        self.assertEqual([x["type"] for x in self.doc.selected()],["text"]*4)
        self.drag(pt(646,615),pt(691,808),MOD.ControlModifier)
        self.assertCountEqual([x["type"] for x in self.doc.selected()],["text"]*4+["subtitle"])
        self.drag(pt(315,616),pt(575,899))
        selected=self.doc.selected()
        self.assertEqual(len(selected),8)
        self.assertEqual(sum(x.get("type")=="text" for x in selected),4)
        self.assertEqual(sum(x.get("type")=="subtitle" for x in selected),2)
        self.assertEqual(sum(x in self.doc.data["clips"] for x in selected),2)

    def test_multi_split_uses_focused_clip_not_first_overlapping_selection(self):
        # EditorTimelineMultiSelection.toggleInMultiSelection sets
        # EditorStore.selection independently of selection membership.
        self.t.resize(1920,380)
        first=self.doc.add_effect("text",0.,4.,text="a",layer=0)
        second=self.doc.add_effect("text",1.,2.,text="b",layer=1)
        self.pick(first)
        self.pick(second,MOD.ControlModifier)
        self.assertEqual(self.doc.selected(),[first,second])
        self.assertIs(self.doc.selection_focus(),second)
        self.assertIsNone(self.doc.split_target(.5))
        self.assertIs(self.doc.split_target(1.5),second)
        self.doc.split(1.5)
        self.assertAlmostEqual(first["duration"],4.)
        self.assertEqual(sorted(round(e["duration"],3) for e in self.doc.data["effects"]
                                if e.get("type")=="text" and e.get("layer")==1),[.5,1.5])

    def test_manager_and_background_show_all_have_distinct_fold_semantics(self):
        self.t.folded.update(("audio","lens"))
        self.t.set_group_hidden("subtitle",True)
        self.t.show_all_tracks(manager=False)
        self.assertEqual(self.t.folded,{"audio","lens"})
        self.assertEqual(self.doc.data["hidden"],[])
        self.t.show_all_tracks()
        self.assertEqual(self.t.folded,set())

    def test_overview_zoom_round_trip_option_scrub_and_window_loss(self):
        t=self.t
        levels=[]
        t.zoomLevel.connect(levels.append)
        t.slider_zoom(31.73291)
        self.assertAlmostEqual(levels[-1],31.73291,places=8)
        t.fit()
        self.drag(QPoint(1904,215),QPoint(1009,215))
        self.assertAlmostEqual(t.zoom,2.)
        self.drag(QPoint(321,215),QPoint(680,215))
        self.assertAlmostEqual(t.scroll,359*9/t.span)
        self.drag(QPoint(523,215),QPoint(1170,215),MOD.AltModifier)
        self.assertAlmostEqual(self.doc.position,(1170-t.left)*9/t.span)
        self.assertAlmostEqual(t.scroll,self.doc.position-t.visible/2)
        at=t.overview().thumb.center().toPoint()
        QTest.mousePress(t,CLICK,MOD.NoModifier,at)
        self.assertEqual(t.drag[0],"overview")
        APP.sendEvent(t,QEvent(QEvent.Type.WindowDeactivate))
        self.assertIsNone(t.drag)
        old=t.scroll
        QTest.mouseRelease(t,CLICK,MOD.NoModifier,at+QPoint(170,0))
        self.assertEqual(t.scroll,old)

    def test_overview_includes_hidden_rows_and_committed_markers_during_edit(self):
        t=self.t
        rail=t.overview().rail
        t.set_group_hidden("subtitle",True)
        old=t._overview_paths(rail)["subtitle"].boundingRect()
        self.assertAlmostEqual(old.left(),rail.left()+rail.width()*.05/9.)
        self.doc.begin("移动")
        cue=self.doc.data["effects"][0]
        cue["start"]=.14
        self.assertEqual(t._overview_paths(rail)["subtitle"].boundingRect(),old)
        self.doc.commit()
        new=t._overview_paths(rail)["subtitle"].boundingRect()
        self.assertAlmostEqual(new.left(),rail.left()+rail.width()*.14/9.)

    def test_folded_sweep_selects_other_rows_and_a_tap_expands(self):
        t=self.t
        t.resize(1920,330)
        self.doc.add_effect("text",.8,1.3,text="A",layer=0)
        t._toggle_folded("layers")
        self.refresh()
        top=t.track_rects[0][1].center().toPoint()
        top.setX(135)
        target=t.track_rects[1][1].center().toPoint()
        target.setX(320)
        self.drag(top,target)
        self.assertIn("layers",t.folded)
        self.assertEqual([e["type"] for e in self.doc.selected()],["subtitle"])
        QTest.mousePress(t,CLICK,pos=top)
        self.assertIn("layers",t.folded)
        QTest.mouseRelease(t,CLICK,pos=top)
        self.assertNotIn("layers",t.folded)
        self.assertEqual([e["type"] for e in self.doc.selected()],["subtitle"])

    def test_hover_grips_and_lane_washes_are_local_to_the_pointer(self):
        t=self.t
        def move(x,y):
            QTest.mouseMove(t,QPoint(x,y))
            for animation in (*t._lane_hot.values(), *t._clip_hot.values()):
                animation.setCurrentTime(animation.duration())
            return t.grab().toImage()
        idle=move(110,67)
        lock=move(71,67)
        eye=move(91,67)
        self.assertNotEqual(idle.pixel(63,67),lock.pixel(63,67))
        self.assertEqual(idle.pixel(63,67),eye.pixel(63,67))
        self.assertNotEqual(lock.pixel(83,67),eye.pixel(83,67))
        self.assertEqual(t._lane_button[0],"eye")
        for y in (67,126):
            frame,item=t.hit(QPointF(240,y))
            self.assertIsNotNone(item)
            image=move(240,y)
            self.assertIsNone(t._lane_button)
            self.assertEqual(t.hover_item,item["id"])
            for x in (frame.left()+2,frame.right()-2):
                pixel=image.pixelColor(round(x),round(frame.center().y()-8))
                self.assertGreater(pixel.blue()-pixel.red(),45)
        self.assertFalse(self.doc.selection)
        move(110,67)
        self.assertIsNone(t.hover_item)

    def test_short_keyboard_hover_can_reach_the_outside_grips(self):
        t=self.t
        item=dict(id="hint",type="key",activity="typing",start=.8,duration=.12)
        self.doc.data["effects"].append(item)
        self.doc.data["keys_managed"]=True
        t.set_keys_expanded(True)
        self.refresh()
        box=next(r for r,e in t.slots if e["id"]==item["id"])
        self.assertLess(box.width(),36)
        for x in (box.left()-4,box.right()+4):
            point=QPoint(round(x),round(box.center().y()))
            QTest.mouseMove(t,box.center().toPoint())
            QTest.mouseMove(t,point)
            self.assertFalse(self.doc.selection)
            self.assertEqual(t.hover_item,item["id"])
            self.assertEqual(t.cursor().shape(),Qt.CursorShape.SizeHorCursor)
        QTest.mousePress(t,CLICK,pos=point)
        self.assertEqual(t.drag[1],item["id"])
        self.assertEqual(t.drag[3],"right")
        QTest.mouseRelease(t,CLICK,pos=point)

    def test_group_arrow_and_lock_hover_belong_to_one_lane_label(self):
        t=self.t
        for lane in (0,1):
            self.doc.add_effect("audio",0.,1.,path="test.wav",audio_kind="music",lane=lane)
        t.resize(1200,440)
        self.refresh()
        first,second=[round(r.label_y) for r in t._projected if r.key=="music"]
        def capture(x,y):
            QTest.mouseMove(t,QPoint(x,y))
            return t.grab().toImage()
        idle=capture(t.gutter+10,first)
        top=capture(35,first)
        bottom=capture(35,second)
        def arrow(image):
            return image.copy(2,first-5,10,10)
        def lock(image,y):
            return image.copy(t.gutter-42,y-7,14,14)
        self.assertNotEqual(arrow(top),arrow(idle))
        self.assertEqual(arrow(bottom),arrow(idle))
        self.assertNotEqual(lock(top,first),lock(idle,first))
        self.assertEqual(lock(top,second),lock(idle,second))
        self.assertEqual(lock(bottom,first),lock(idle,first))
        self.assertNotEqual(lock(bottom,second),lock(idle,second))

    def test_lane_controls_match_mac_hit_areas_and_original_help(self):
        # 52700086539 editor-overview/base.controls.json, origin (0,774).
        t=self.t
        def hint(x,y):
            return help_at(t,QPoint(x,y))
        self.assertEqual(hint(9,32),"显示轨道")
        self.assertEqual(hint(68,32),"")
        self.assertEqual(hint(89,32),"收起轨道名称")
        self.assertEqual(hint(71,67),"锁定“字幕”")
        self.assertEqual(hint(91,67),"隐藏“字幕”轨道；效果仍然生效")
        self.assertEqual(hint(91,126),"隐藏画面缩略图，仅显示波形")
        self.assertEqual(hint(230,68),"拖动中部移动；拖动两端调整时长")
        self.assertEqual(hint(200,120),"主片段 1 · 0:01.80 · Shift 连选 · Ctrl 增减选择 · Alt 单击切分")
        self.assertEqual(hint(111,215),"")
        self.assertEqual(hint(812,215),"拖动中间平移，拖动两端缩放，双击全览，按住 Alt 拖动定位播放头")
        for x,y in ((91,53),(103,67),(71,53),(71,82),(68,32)):
            QTest.mouseClick(t,CLICK,pos=QPoint(x,y))
        self.assertIsNone(t._track_popover)
        self.assertTrue(t.show_tracks)
        self.assertEqual(self.doc.data["hidden"],[])
        self.assertEqual(self.doc.data["locks"],[])
        QTest.mouseClick(t,CLICK,pos=QPoint(71,67))
        self.assertEqual(hint(71,67),"解锁“字幕”")
        QTest.mouseClick(t,CLICK,pos=QPoint(89,32))
        self.refresh()
        self.assertEqual(hint(27,32),"展开轨道名称")
        self.assertEqual(hint(27,67),"字幕")

    def test_editor_track_preferences_roundtrip_and_legacy_visibility_key(self):
        from copy import deepcopy
        with tempfile.TemporaryDirectory() as root:
            path=str(Path(root)/"fixture.ini")
            def settings():
                return QSettings(path,QSettings.Format.IniFormat)
            prefs=settings()
            prefs.setValue("editor.timeline.hiddenPostLanes","layers")
            baseline=deepcopy(self.doc.data)
            d=Document(deepcopy(baseline))
            d.mark_saved()
            t=Timeline(d,self.samples,settings=prefs)
            try:
                self.assertEqual(t.folded,{"effects"})
                self.assertEqual(set(d.data["hidden"]),{"text","motion","sticker"})
                t.set_group_hidden("text",False)
                t.set_group_hidden("subtitle",True)
                t.set_group_hidden("tilt",True)
                t._toggle_folded("layers")
                t._toggle_folded("lens")
                t.set_group_hidden("zoom",False)
                d.data["locks"].append("screen")
                QTest.mouseClick(t,CLICK,pos=QPoint(t.gutter-17,32))
                self.assertFalse(t.show_tracks)
                self.assertFalse(d.dirty)
                prefs.sync()
            finally:
                t.deleteLater()
            again=settings()
            self.assertEqual(again.value("editor.timeline.hiddenPostLanes"),"pictures,subtitles")
            self.assertEqual(again.value("editor.timeline.collapsedGroups"),"effects,layers")
            d=Document(baseline)
            t=Timeline(d,self.samples,settings=again)
            try:
                self.assertFalse(t.show_tracks)
                self.assertEqual(set(d.data["hidden"]),{"subtitle","motion","sticker"})
                self.assertEqual(d.data["locks"],[])
                self.assertEqual(t.folded,{"effects","layers"})
                t.show_all_tracks()
                self.assertEqual(t.folded,set())
                self.assertEqual(again.value("editor.timeline.hiddenPostLanes"),"pictures")
                self.assertEqual(again.value("editor.timeline.collapsedGroups"),"")
            finally:
                t.deleteLater()

    def test_scrub_and_marquee(self):
        QTest.mouseClick(self.t,CLICK,pos=self.at(2.1))
        self.assertAlmostEqual(self.doc.position,2.1)
        self.drag(self.at(.4),self.at(1.3,79))
        self.assertEqual(self.doc.selected()[0]["text"],"测试字幕")
        self.assertEqual(len(self.doc.selected()),1)
        self.assertAlmostEqual(self.doc.position,2.1)
        self.drag(self.at(2.1,29)+QPoint(8,0),self.at(4.4,32)+QPoint(8,0))
        self.assertAlmostEqual(self.doc.position,4.4)

    def test_markers(self):
        QTest.mouseDClick(self.t,CLICK,pos=self.at(8.5))
        self.refresh()
        mark=self.doc.data["markers"][0]
        self.assertAlmostEqual(mark["start"],8.5)
        QTest.mouseClick(self.t,CLICK,MOD.AltModifier,self.at(8.5))
        self.refresh()
        self.assertAlmostEqual(mark["start"],6.5)
        self.assertAlmostEqual(mark["duration"],2.)
        old=len(self.doc.undo_stack)
        self.drag(self.at(6.5),self.at(6.))
        self.assertAlmostEqual(mark["duration"],2.5)
        self.assertEqual(len(self.doc.undo_stack),old+1)
        self.doc.undo()
        self.refresh()
        mark=self.doc.lookup(mark["id"])
        self.assertAlmostEqual(mark["duration"],2.)
        self.drag(self.at(7.),self.at(3.))
        self.assertAlmostEqual(mark["start"],2.5)
        self.assertEqual(mark["duration"],2.)
        QTest.mouseDClick(self.t,CLICK,pos=self.at(3.))
        field=self.t._marker_field
        self.assertIsNotNone(field)
        field.setText("合成测试")
        QTest.keyClick(field,Qt.Key.Key_Escape)
        self.assertEqual(mark["text"],"标记")
        self.t.rename_marker(mark)
        field=self.t._marker_field
        field.setText("新名称")
        QTest.keyClick(field,Qt.Key.Key_Return)
        self.assertEqual(mark["text"],"新名称")

    def test_marker_overlap_and_cancel(self):
        point=self.doc.add_effect("marker",2.,0.)
        self.doc.add_effect("marker",1.,3.)
        self.refresh()
        self.assertEqual(self.t.hit(QPointF(self.at(2.)))[1]["id"],point["id"])
        QTest.mousePress(self.t,CLICK,MOD.AltModifier,self.at(2.))
        QTest.mouseMove(self.t,self.at(4.5))
        self.assertAlmostEqual(self.t._marker_draft["duration"],2.5,delta=.01)
        self.t.cancel_drag()
        QTest.mouseRelease(self.t,CLICK,MOD.AltModifier,self.at(4.5))
        self.assertEqual(point["duration"],0.)
        self.assertIsNone(self.t._marker_draft)

    def test_retime(self):
        clips=self.doc.data["clips"]
        self.drag(self.at(1.79,120),self.at(.89,120),MOD.ControlModifier)
        first=self.doc.data["clips"][0]
        self.assertAlmostEqual(first["speed"]*first["duration"],1.8)
        self.assertAlmostEqual(first["speed"],2.,delta=.02)
        self.doc.undo()
        self.assertAlmostEqual(self.doc.duration,9.)

    def test_context(self):
        d=self.doc
        item=d.data["clips"][0]
        d.choose(item)
        def items(what=item):
            return {k[0]:k[1] for k in context_items(self.editor,what,2.1) if k}
        first=items()
        self.assertEqual(list(first),["复制片段","制作副本","粘贴片段","粘贴属性（请先复制一个片段）","预渲染此片段",
                                      "复制到画面叠加","分离音频","在播放头处分割","片段速度","波纹删除播放头之前",
                                      "波纹删除播放头之后","合并与后一片段","删除主片段"])
        self.assertIsNone(first["粘贴片段"])
        self.assertIsNone(first["在播放头处分割"])
        d.position=.8
        self.assertIsNotNone(items()["在播放头处分割"])
        d.data["locks"].append("screen")
        self.assertIsNone(items()["删除主片段"])
        self.assertIsNone(items()["在播放头处分割"])
        d.data["locks"].clear()
        self.t.cache_ranges=[(0,2)]
        self.assertIn("清除预渲染",items())
        self.assertNotIn("预渲染此片段",items())
        self.editor._preparing=True
        self.assertIn("取消预渲染",items())
        self.editor._preparing=False
        self.t.cache_ranges=[]
        cue=d.data["effects"][0]
        d.choose(cue)
        self.assertEqual(list(items(cue)),["在播放头分割","删除","整理轨道","复制片段","制作副本","粘贴片段",
                                           "粘贴属性（请先复制一个片段）","预渲染此片段"])
        self.assertIn("显示全部轨道",items(None))
        marker=d.add_effect("marker",4.,2.)
        self.assertIn("预渲染标记范围",items(marker))
        self.assertIn("重命名标记",items(marker))

    def test_track_lock_allows_selection_without_seek_or_edit(self):
        # editor-track-states/locked-click, 52695522976 and 52695530638.
        d=self.doc
        d.mark_saved()
        undo=len(d.undo_stack)
        cue=d.data["effects"][0]
        self.t.cache_ranges=[(1.8,5.1)]
        QTest.mouseClick(self.t,CLICK,MOD.NoModifier,QPoint(71,67))
        self.assertTrue(d.locked(cue))
        QTest.mouseClick(self.t,CLICK,MOD.NoModifier,QPoint(312,67))
        self.assertEqual(d.selection,[cue["id"]])
        self.assertEqual(d.position,0.)
        self.assertFalse(d.dirty)
        self.assertEqual(len(d.undo_stack),undo)
        self.assertEqual(self.t.cache_ranges,[(1.8,5.1)])
        original=cue.copy()
        for x in (131,312,458):
            QTest.mousePress(self.t,CLICK,MOD.NoModifier,QPoint(x,67))
            QTest.mouseMove(self.t,QPoint(x+52,67))
            QTest.mouseRelease(self.t,CLICK,MOD.NoModifier,QPoint(x+52,67))
            self.assertEqual(d.lookup(cue["id"]),original)
        with self.assertRaisesRegex(ValueError,"锁定|locked"):
            d.delete()
        self.assertEqual(len(d.data["effects"]),2)
        self.assertEqual(len(d.undo_stack),undo)
        QTest.mouseClick(self.t,CLICK,MOD.NoModifier,QPoint(71,67))
        self.assertFalse(d.locked(cue))
        self.assertEqual(d.selection,[cue["id"]])
        self.assertEqual(len(d.undo_stack),undo)

    def test_track_switches_stay_with_editor_through_undo_redo(self):
        d=self.doc
        d.mark_saved()
        self.t.set_group_hidden("subtitle",True)
        self.assertFalse(d.dirty)
        d.undo()
        self.assertIn("subtitle",d.data["hidden"])
        row=next(r for r in self.t._projected if r.key=="screen")
        self.t._toggle_row_lock(row)
        d.undo(redo=True)
        self.assertTrue(d.locked(d.data["clips"][0]))
        self.assertIn("subtitle",d.data["hidden"])
        self.assertFalse(d.dirty)
        self.t.show_all_tracks()
        self.assertEqual(d.data["hidden"],[])
        self.assertTrue(d.locked(d.data["clips"][0]))

    def test_locks_reject_displaced_rows_as_one_edit(self):
        from copy import deepcopy
        from studio.timeline_transfer import remove_selection
        d=self.doc
        audio=d.add_effect("audio",4.,1.,path="test.wav",audio_kind="effect",lane=1)
        audio_id=audio["id"]
        d.data["locks"]=["audio:0","subtitle"]
        d.choose(audio,d.data["effects"][0])
        before=deepcopy(d.data)
        with self.assertRaisesRegex(ValueError,"锁定|locked"):
            remove_selection(d)
        self.assertEqual(d.data,before)
        with self.assertRaisesRegex(ValueError,"音频|Audio"):
            with d.edit("移动音频"):
                d.lookup(audio_id)["lane"]=0
        self.assertEqual(d.data,before)
        with self.assertRaisesRegex(ValueError,"字幕|Subtitle"):
            with d.edit("字幕样式"):
                d.data["caption_style"]={"size":30}
        self.assertEqual(d.data,before)
        with self.assertRaisesRegex(ValueError,"字幕|Subtitle"):
            with d.edit("修剪"):
                d.data["clips"][0]["duration"]-=.2
                d.data["effects"][1]["start"]-=.2
        self.assertEqual(d.data,before)
        notices=[]
        d.lock_notice=notices.append
        d.begin("移动音频")
        d.lookup(audio_id)["lane"]=0
        d.commit()
        self.assertEqual(d.data,before)
        self.assertEqual(len(notices),1)
        with d.edit("未使用的素材"):
            d.data["assets"].append({"name":"Synthetic"})
        self.assertEqual(d.data["assets"][-1]["name"],"Synthetic")

    def test_packed_lane_controls_follow_the_single_centered_label(self):
        # EditorTimelineTrackVisibility.postLaneLabel uses laneHeight, while
        # EditorTimelineLaneLabel places the lock and menu in 20 x 22 targets.
        from studio.timeline_hints import label_control
        t=self.t
        sounds=[self.doc.add_effect("audio",at,3.,path="test.wav",audio_kind="music",lane=0)
                for at in (0.,.5)]
        t.resize(1200,470)
        self.refresh()
        rows=[(r,b) for r,(_,b) in zip(t._projected,t.track_rects) if r.key=="music"]
        self.assertEqual([r.packed for r,b in rows],[0,1])
        (first,upper),(_,lower)=rows
        self.assertAlmostEqual(first.label_y,upper.bottom(),delta=1)
        lock=t.gutter-35
        for box in (upper,lower):
            self.assertIsNone(label_control(t,QPointF(lock,box.center().y()))[0])
        pos=QPoint(lock,round(first.label_y+3))
        self.assertEqual(label_control(t,pos),("lock",first))
        self.assertEqual(label_control(t,QPoint(6,pos.y())),("fold",first))
        QTest.mouseClick(t,CLICK,MOD.NoModifier,pos)
        self.assertTrue(all(self.doc.locked(x) for x in sounds))
        QTest.mouseClick(t,CLICK,MOD.NoModifier,pos)
        self.assertFalse(any(self.doc.locked(x) for x in sounds))
        menu=QPoint(t.gutter-15,pos.y())
        self.assertEqual(label_control(t,menu)[0],"eye")
        anchor=t.mapFromGlobal(t._lane_anchor(t.mapToGlobal(menu)))
        self.assertAlmostEqual(anchor.y(),first.label_y,delta=.5)

    def test_track_groups(self):
        d=self.doc
        rows=[]
        for k,lane in [("music",0),("voiceover",0),("music",1),("effect",2)]:
            rows.append(d.add_effect("audio",len(rows),.8,path="test.wav",audio_kind=k,lane=lane))
        self.t.resize(1200,520)
        self.refresh()
        audio=[r for r in self.t._projected if r.key in ("music","sound","voiceover")]
        self.assertEqual(len(audio),3)
        self.assertEqual(audio[0].label(None)[0],"音频")
        self.assertEqual(audio[2].size,41)
        self.assertEqual(audio[0].group,"audio")
        self.t._toggle_row_lock(audio[0])
        self.assertTrue(d.locked(rows[0]) and d.locked(rows[1]))
        self.assertFalse(d.locked(rows[2]))
        with patch("studio.timeline.menu") as popup:
            self.t.audio_menu(audio[0].key,QPoint(),audio[0].entries)
            self.assertIsNone(popup.call_args.args[1][0][1])
            self.t._toggle_row_lock(audio[0])
            self.t.audio_menu(audio[0].key,QPoint(),audio[0].entries)
            entries=popup.call_args.args[1]
            entries[0][1]()
            self.assertEqual([bool(e.get("muted")) for e in rows],[True,True,False,False])
            entries[-1][1]()
            self.assertFalse(any(k in ("music","voiceover","sound") for k,_ in self.t.rows()))
            self.assertEqual([bool(e.get("muted")) for e in rows],[True,True,False,False])
            menu_items=[entry for entry in self.t.visibility_items() if entry]
            self.assertEqual([item[0].split("\t")[0] for item in menu_items],
                ["显示轨道","运镜","屏幕 3D","镜头","画面效果","标题","叠加","字幕","音频","全部显示"])
            self.assertEqual(menu_items[8][0],"音频\t4")
            self.assertFalse(menu_items[8][-1])
            menu_items[8][1]()
            self.assertIn("music",dict(self.t.rows()))
        self.t.folded.add("audio")
        self.refresh()
        self.assertTrue(self.t._projected[-1].collapsed)
        self.assertEqual(self.t._projected[-1].size,28)
        self.assertEqual(len(self.t._projected[-1].entries),4)

    def test_layers_and_deletion(self):
        d=self.doc
        visuals=[d.add_effect("image",i,1.,path="test.png",layer=i) for i in range(4)]
        title=d.add_effect("text",0.,1.,text="Title",layer=3)
        self.t.resize(1200,600)
        self.refresh()
        lanes=self.t._projected
        self.assertEqual([r.layer for r in lanes[:4]],[3,3,2,1])
        self.assertEqual(lanes[0].key,"text")
        self.assertEqual(lanes[4].more,1)
        self.t._toggle_row_lock(lanes[1])
        self.assertTrue(d.locked(visuals[3]))
        self.assertFalse(d.locked(visuals[2]))
        self.assertFalse(d.locked(title))
        self.t._toggle_row_lock(lanes[1])
        q=self.t.track_rects[4][1].center()
        QTest.mouseClick(self.t,CLICK,pos=q.toPoint())
        self.refresh()
        self.assertEqual(self.t._projected[4].layer,0)
        with patch("studio.timeline.menu") as popup:
            self.t._layer_menu(lanes[1],QPoint())
            actions={x[0]:x[1] for x in popup.call_args.args[1] if x}
            self.assertIsNone(actions["移到上一层（显示在前面）"])
            actions["移到下一层（显示在后面）"]()
            self.assertEqual(title["layer"],2)
            self.assertEqual(visuals[3]["layer"],2)
            self.assertEqual(visuals[2]["layer"],3)
            self.refresh()
            lane=next(r for r in self.t._projected if r.key=="subtitle")
            old=len(d.undo_stack)
            self.t._clear_lane_menu(lane,QPoint())
            popup.call_args.args[1][0][1]()
            self.assertNotIn("subtitle",dict(self.t.rows()))
            self.assertEqual(len(d.undo_stack),old+1)
            d.undo()
            self.assertIn("subtitle",dict(self.t.rows()))
        self.t.folded.add("layers")
        self.refresh()
        self.assertTrue(self.t._projected[0].collapsed)
        self.assertEqual(len(self.t._projected[0].items),5)

    def test_detached_waveform(self):
        d=self.doc
        c=d.data["clips"][0]
        d.data["style"].update(system_volume=1.,mic_volume=1.)
        def peaks():
            return envelope(d.data,c,self.samples,0,1,40)
        c.update(audio_parts=[],audio_group="test")
        self.assertIsNone(peaks())
        c["audio_parts"]=[dict(start=.25,duration=.5,path="sample.wav")]
        data=peaks()
        self.assertEqual(data[0],0.)
        self.assertAlmostEqual(data[20],.2)
        self.assertEqual(data[-1],0.)
        c.pop("audio_parts")
        c.pop("audio_group")
        c.update(sync={"path":dict(startOffset=.5,sourceStartTime=.25)})
        data=peaks()
        self.assertEqual(data[18],0.)
        self.assertAlmostEqual(data[21],.2)

    def test_track_popover(self):
        from studio.popover import placement, outline
        from PySide6.QtCore import QRectF, QSizeF
        frame,edge,center=placement(QRectF(9,764,48,22),QRectF(0,0,1920,971),QSizeF(240,315),"leading")
        self.assertEqual(frame.getRect(),(61,617,250,315))
        self.assertEqual(edge,"leading")
        self.assertAlmostEqual(center,157.5)
        above=placement(QRectF(50,700,22,22),QRectF(0,0,1024,768),QSizeF(300,200),"top")
        self.assertEqual(above[1],"bottom")
        flipped=placement(QRectF(968,400,48,22),QRectF(0,0,1024,768),QSizeF(300,200),"leading")
        self.assertEqual(flipped[1],"trailing")
        for arrow in ("leading","trailing","top","bottom"):
            shape=outline(250,315,arrow,center)
            self.assertTrue(shape.contains(QPointF(125,155)))
            self.assertFalse(shape.contains(QPointF(0,0)))
        panel=self.t.track_menu()
        self.refresh()
        self.assertEqual(panel.size().toTuple(),(250,315))
        self.assertEqual([r.isEnabled() for r in panel.content.rows],[True,True,False,False,False,False,True,False,True])
        self.assertEqual([r.isChecked() for r in panel.content.rows],[True,False,False,False,False,False,True,False,False])
        panel.content.rows[1].click()
        self.refresh()
        self.assertIn("tilt",dict(self.t.rows()))
        self.assertTrue(panel.content.rows[1].isChecked())
        panel.content.rows[6].click()
        self.refresh()
        self.assertNotIn("subtitle",dict(self.t.rows()))
        panel.content.rows[-1].click()
        self.refresh()
        self.assertIn("subtitle",dict(self.t.rows()))
        QTest.keyClick(panel,Qt.Key.Key_Escape)
        APP.processEvents()
        self.assertIsNone(self.t._track_popover)

    def test_merge_and_restore(self):
        from studio.timeline_menu import junction
        d=self.doc
        QTest.mouseClick(self.t,CLICK,pos=self.at(1.8,123))
        self.assertEqual(len(d.data["clips"]),3)
        self.assertAlmostEqual(d.data["clips"][0]["duration"],5.1)
        d.undo()
        first,second=d.data["clips"][:2]
        d.trim(first,1.25,False)
        d.set_speed(first,2.)
        first["style"]={"system_volume":.6}
        gap,restore=junction(d,first,second)
        self.assertAlmostEqual(gap,.55)
        before=len(d.undo_stack)
        restore()
        self.assertEqual(len(d.data["clips"]),5)
        self.assertEqual(len(d.undo_stack),before+1)
        restored=d.data["clips"][1]
        self.assertAlmostEqual(restored["duration"],.55)
        self.assertEqual(restored["in"],1.25)
        self.assertEqual(restored["speed"],1.)
        self.assertEqual(restored["style"],first["style"])
        self.assertEqual(first["speed"],2.)
        d.undo()
        self.assertEqual(len(d.data["clips"]),4)

    def test_wheel_axes(self):
        from PySide6.QtGui import QWheelEvent
        self.t.set_zoom(2.,4.5)
        original=self.t.scroll
        def wheel(px,py,x,y,modifier=MOD.NoModifier):
            position=QPointF(self.at(4.5,90))
            event=QWheelEvent(position,position,QPoint(px,py),QPoint(x,y),
                              Qt.MouseButton.NoButton,modifier,Qt.ScrollPhase.NoScrollPhase,False)
            APP.sendEvent(self.t,event)
        wheel(90,2,0,0)
        self.assertAlmostEqual(self.t.zoom,2.)
        self.assertAlmostEqual(self.t.scroll,original-90/self.t.pps)
        anchor=self.t.x(4.5)
        wheel(0,0,1,120)
        self.assertAlmostEqual(self.t.zoom,2.48)
        self.assertAlmostEqual(self.t.x(4.5),anchor,delta=.5)
        self.t.resize(900,135)
        self.refresh()
        wheel(0,-16,0,0)
        self.assertAlmostEqual(self.t.zoom,2.48)
        self.assertGreater(self.t.scroll_y,0)

    def test_projected_filmstrip_nearest_keeps_current_source_and_segment(self):
        # TimelineScalePictures.nearest never leaks across source/clip cuts.
        from studio.timeline_frames import filmstrip_neighbors
        def image():
            return QImage(2,2,QImage.Format.Format_RGB32)
        a,b=image(),image()
        cache={("timeline.image","a",k,False):v for k,v in
               [(0,image()),(610,a),(650,b),(720,image())]}
        cache.update({("timeline.image","b",630,False):image(),
                      ("timeline.image","a",630,True):image()})
        sample=filmstrip_neighbors(SimpleNamespace(cache=cache),"a",1.,.2,False)
        self.assertIs(sample(630/600),a)
        self.assertIs(sample(631/600),b)
        self.assertIs(sample(719/600),b)
        self.assertIsNone(filmstrip_neighbors(SimpleNamespace(cache=cache),"a",.25,.2,False)(.3))

    def test_overlay_sound_uses_source_contour_through_mute_and_partial_tail(self):
        # TimelineAudioClipWaveform.sampleWindow, contour and path in
        # EditorTimelineOverlayTracks.swift. The post lane is not a mix meter.
        from PySide6.QtCore import QRectF
        from studio.timeline_waveform import audio_clip_path
        pcm=SimpleNamespace(get=lambda *args,**kwargs: np.array([.1,.2,.3,.6,0.,0.]))
        clip={"type":"audio","duration":4.,"path":"synthetic.wav","in":1.,
              "source_duration":3.,"speed":1.,"muted":True,"volume":0.}
        box=QRectF(10,0,160,20)
        source=audio_clip_path(pcm,clip,box,box)
        self.assertAlmostEqual(source.boundingRect().width(),80)
        self.assertAlmostEqual(source.boundingRect().height(),20*.46*.6*2)
        clip.update(muted=False,volume=1.)
        self.assertEqual(source,audio_clip_path(pcm,clip,box,box))
        clip["in"]=2.
        silent=audio_clip_path(pcm,clip,box,box).boundingRect()
        self.assertAlmostEqual(silent.height(),.64)
        self.assertAlmostEqual(silent.width(),40.)
        clip["in"]=0.
        huge=QRectF(-280000,0,500000,20)
        visible=audio_clip_path(pcm,clip,huge,box).boundingRect()
        self.assertEqual((visible.left(),visible.right()),(box.left(),box.right()))
        clip["in"]=3.
        self.assertTrue(audio_clip_path(pcm,clip,box,box).isEmpty())

    def test_audio_tracks(self):
        d=self.doc
        clip=d.data["clips"][0]
        d.data["style"].update(system_volume=1.,mic_volume=1.)
        def peaks():
            return envelope(d.data,clip,self.samples,0,1,40)
        self.assertAlmostEqual(peaks()[0],.2)
        clip["style"]={"system_muted":True}
        self.assertEqual(peaks()[0],0.)
        clip["microphone"]="voice.wav"
        self.assertAlmostEqual(peaks()[0],.2)
        clip["style"]["mic_volume"]=.5
        self.assertAlmostEqual(peaks()[0],.1)
        clip["muted"]=True
        self.assertEqual(peaks()[0],0.)


if __name__=="__main__":
    unittest.main()
