"""Keyboard, canvas and drag tests use an isolated DogSC window and synthetic media."""
from __future__ import annotations
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy
from test_studio import Host, app, project, until, Qt, QPoint, QTest, QTimer
from PySide6.QtCore import QRectF, QUrl
from PySide6.QtNetwork import QLocalSocket
from studio import storage
from studio.document import uid
from studio.asset_bin import AssetStore, PATH, DURATION, CLASS
from studio.dialogs import RecordingImport
from test_storage import make_video


class Actions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.base=Path(cls.temp.name)
        cls.recording=project(cls.base)
        cls.source=storage.capture_project(cls.recording,[.25,.75],False)
        cls.host=Host(app,cls.base/"prefs",cls.base/"clips")
        cls.host.settings.setValue("recorder/introduced",True)
        cls.host.settings.setValue("recorder/show_guide",False)
        cls.host.settings.setValue("onboarding.tour.editor.completed",True)
        cls.host.settings.setValue("onboarding.editor.exportPreferences.v1.seen",True)
        cls.host.settings.setValue("edit/autosave",False)
        cls.host.settings.setValue("ui/theme","light")
        cls.host.settings.setValue("cache/enabled",False)
        cls.host.start(cls.source)
        cls.editor=cls.host.editor
        cls.editor.monitor.output.setMuted(True)
        cls.editor.resize(1170,765)
        cls.baseline=deepcopy(cls.editor.doc.data)

    @classmethod
    def tearDownClass(cls):
        from concurrent.futures import wait
        from studio import jobs
        cls.host.editor._force=True
        cls.host.quit_app()
        _, pending=wait([job.future for job in list(jobs.done)],timeout=10)
        if pending:
            raise TimeoutError("Editor workers did not release the test media")
        app.processEvents()
        cls.temp.cleanup()

    def setUp(self):
        self.w=self.host.editor
        self.w.monitor.pause()
        d=self.w.doc
        self.doc=d
        d.data=deepcopy(self.baseline)
        d.mark_saved()
        d.undo_stack.clear()
        d.redo_stack.clear()
        d.choose()
        self.w.monitor.seek(0.)
        self.w.switch("media")
        self.w.library.refresh()
        self.w.timeline.fit()
        self.w.changed_selection()
        self.w.monitor.refresh()
        self.w.setFocus()
        QTest.qWait(90)

    def test_01_bin_range_and_favorite(self):
        shelf=self.w.library.shelf
        view=shelf.view
        self.assertEqual(view.count(),1)
        self.assertTrue(until(lambda:view.item(0).data(DURATION)==5.))
        self.assertTrue(until(lambda:not self.w.monitor.canvas.frame.isNull()))
        card=view.item(0)
        self.assertEqual(card.data(CLASS),"recording")
        path=card.data(PATH)
        geometry=QRectF(view.visualItemRect(card))
        r=view.picture(geometry)
        y=round(r.center().y())
        self.assertGreater(r.width(),50)
        # EditorMediaRangeHandles keeps the 2px grab offset. Drag by 20%
        # or -30% of the strip, rather than releasing at an absolute x. A
        # narrow 58px strip needs the native subpixel event for a 1s trim.
        from PySide6.QtCore import QEvent,QPointF
        from PySide6.QtGui import QMouseEvent
        def trim(start,delta):
            target=view.viewport()
            origin=QPoint(round(start),y)
            left=Qt.MouseButton.LeftButton
            QTest.mousePress(target,left,pos=origin)
            end=QPointF(origin)+QPointF(delta*r.width(),0.)
            for kind,button,buttons in (
                (QEvent.Type.MouseMove,Qt.MouseButton.NoButton,left),
                (QEvent.Type.MouseButtonRelease,left,Qt.MouseButton.NoButton)):
                app.sendEvent(target,QMouseEvent(kind,end,target.mapToGlobal(end),button,buttons,
                                                 Qt.KeyboardModifier.NoModifier))
        trim(r.left()+2,.2)
        self.assertAlmostEqual(view.span(path)[0],1.,delta=.04)
        trim(r.right()-2,-.3)
        self.assertAlmostEqual(view.span(path)[1],3.5,delta=.04)
        if os.environ.get("DOGSC_TEST_SHOTS"):
            self.w.grab().save(str(Path(os.environ["DOGSC_TEST_SHOTS"])/"shelf.png"))
        QTest.mouseClick(view.viewport(),Qt.MouseButton.LeftButton,pos=view.plus(geometry).center().toPoint())
        self.assertAlmostEqual(self.doc.duration,7.5,delta=.08)
        self.assertAlmostEqual(self.doc.data["clips"][0]["in"],1,delta=.04)
        self.w.invoke("undo")
        self.assertEqual(self.doc.duration,5.)
        shelf.favorite([path])
        shelf.go(True)
        self.assertEqual(view.count(),1)
        copied=Path(view.item(0).data(PATH))
        self.assertEqual(copied.read_bytes(),Path(path).read_bytes())
        self.assertNotEqual(copied,Path(path))
        with patch("studio.shelf.QInputDialog.getText",return_value=("收藏夹",True)):
            shelf.new_folder([str(copied)])
        self.assertEqual(view.count(),1)
        self.assertEqual(shelf.store.load()["asset_folders"][0]["assets"],[str(copied)])
        shelf.remove([str(copied)])
        self.assertTrue(copied.is_file())
        self.assertEqual(shelf.store.load()["assets"],[])

    def test_02_waveform_seek_and_pause(self):
        self.w.import_paths([str(self.recording.system_audio)],"import_audio")
        view=self.w.library.media
        self.assertTrue(until(lambda:view.item(0).data(DURATION)==5.))
        item=view.item(0)
        view.output.setMuted(True)
        r=view.picture(QRectF(view.visualItemRect(item)))
        QTest.mouseClick(view.viewport(),Qt.MouseButton.LeftButton,pos=r.center().toPoint())
        self.assertTrue(until(lambda:view.player.position()>=2400))
        self.assertTrue(view.output.isMuted())
        view.audition(item)
        held=view.player.position()
        self.assertFalse(view.player.isPlaying())
        self.assertGreaterEqual(held,2400)
        self.assertLess(held,3850)
        view.audition(item)
        self.assertTrue(until(lambda:view.player.position()>held+75))
        view.stop()
        self.assertTrue(view.player.source().isEmpty())
        self.assertEqual(self.doc.position,0.)

    def test_03_shortcuts_and_visibility(self):
        w=self.w
        w.monitor.seek(2.)
        w.invoke("split")
        w.setFocus()
        QTest.keyClick(w,Qt.Key.Key_Right,Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(self.doc.position,2+5/30)
        QTest.keyClick(w,Qt.Key.Key_Up)
        self.assertEqual(self.doc.position,2.)
        QTest.keyClick(w,Qt.Key.Key_Down)
        self.assertEqual(self.doc.position,5.)
        QTest.keyClick(w,Qt.Key.Key_X,Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.doc.duration,2.)
        w.invoke("paste")
        self.assertEqual(self.doc.duration,5.)
        w.invoke("focus_preview")
        self.assertTrue(w.bottom.isHidden() and w.left.isHidden() and w.inspector.isHidden())
        QTest.keyClick(w,Qt.Key.Key_Escape)
        self.assertFalse(w.bottom.isHidden())
        w.invoke("subtitle")
        w.timeline.toggle_track("subtitle","hidden")
        self.assertNotIn("subtitle",dict(w.timeline.rows()))
        self.assertTrue(any(x["type"]=="subtitle" for x in w.render_doc()["effects"]))
        w.timeline.toggle_track("subtitle","hidden")
        self.assertIn("subtitle",dict(w.timeline.rows()))

    def test_03b_windows_undo_redo_back_and_remapped_tooltips(self):
        from studio.dialogs import Keys
        w=self.w
        ctrl,alt=Qt.KeyboardModifier.ControlModifier,Qt.KeyboardModifier.AltModifier
        key=Qt.Key
        w.monitor.seek(2.)
        QTest.keyClick(w,key.Key_S)
        self.assertEqual(len(self.doc.data["clips"]),2)
        for k,mods in ((key.Key_Y,ctrl),(key.Key_Z,ctrl|Qt.KeyboardModifier.ShiftModifier)):
            QTest.keyClick(w,key.Key_Z,ctrl)
            self.assertEqual(len(self.doc.data["clips"]),1)
            QTest.keyClick(w,k,mods)
            self.assertEqual(len(self.doc.data["clips"]),2)
        self.assertIn("Ctrl+Y",w.buttons["redo"].toolTip())
        self.assertIn("Delete",w.buttons["delete"].toolTip())
        w.inspector_visible(True)
        for k,mods in ((key.Key_Left,alt),(key.Key_BracketLeft,ctrl)):
            w.inspector.show_page("keyboard")
            w.setFocus()
            app.processEvents()
            self.assertIn("Alt+Left",w.inspector.back.toolTip())
            QTest.keyClick(w,k,mods)
            self.assertEqual(w.inspector.page,"home")
        self.doc.choose(self.doc.data["clips"][0])
        w.changed_selection()
        w.monitor.seek(.8)
        w.inspector.show_page("clip")
        w.inspector.inputs["clip_actions"].click()
        app.processEvents()
        box=Keys(w,w.settings)
        box.show()
        app.processEvents()
        try:
            ref=box.reference
            for cmd,k in (("split",key.Key_F8),("focus_preview",key.Key_F9),("delete",key.Key_G)):
                ref.controls[cmd].click()
                QTest.keyClick(ref.controls[cmd],k)
            self.assertIn("F8",w.buttons["split"].toolTip())
            self.assertIn("F8",w.inspector.inputs["clip_split"].toolTip())
            self.assertIn("F9",w.monitor.focus_btn.toolTip())
            self.assertIn("G",w.buttons["delete"].toolTip())
            for cmd,k,control in (("play",key.Key_F7,w.monitor.play_button),
                                  ("prev",key.Key_F6,w.monitor.prev_button),
                                  ("next",key.Key_F5,w.monitor.next_button)):
                ref.controls[cmd].click()
                QTest.keyClick(ref.controls[cmd],k)
                self.assertIn(k.name.removeprefix("Key_"),control.toolTip())
            # Full export is a fixed reference row in the original cheatsheet.
            # Earlier Windows installs can still have an override on disk.
            self.assertIn("Ctrl+E",w.header.export.toolTip())
            with patch.object(w,"_shortcuts",{"F10":"export"}):
                w.refresh_shortcut_hints()
                self.assertIn("F10",w.header.export.toolTip())
        finally:
            box.reference.restore.click()
            box.close_button.click()
            box.deleteLater()
        w.setFocus()
        self.doc.choose(self.doc.data["clips"][0])
        QTest.keyClick(w,key.Key_Delete)
        self.assertEqual(len(self.doc.data["clips"]),1)

    def test_library_file_menu_and_primary_copy_help(self):
        w=self.w
        popup=w.file_menu(w.header,w.header.mapToGlobal(QPoint(3,3)))
        try:
            titles=[a.text() for a in popup.actions()]
            self.assertEqual(titles[:3],["新建项目…\tCtrl+N","项目库","打开项目…\tCtrl+O"])
            self.assertIn("导出成片…\tCtrl+E",titles)
            self.assertIn("打开项目文件夹",titles)
            self.assertIn("打开导出文件夹",titles)
        finally:
            popup.close()
        clip=self.doc.data["clips"][0]
        popup=w.context_menu(w.timeline.mapToGlobal(QPoint(12,25)),clip,.5)
        try:
            self.assertTrue(popup.toolTipsVisible())
            copy=next(a for a in popup.actions() if a.text()=="复制到画面叠加")
            self.assertEqual(copy.toolTip(),"保留主轨片段，在相同时间创建静音副本")
        finally:
            popup.close()

    def test_wallpaper_hover_and_disclosure(self):
        from PySide6.QtWidgets import QAbstractButton
        from studio.inspector_cards import WallpaperStrip
        i=self.w.inspector
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"Web"/"Wallpaper"/"Fixture"
            p.mkdir(parents=True)
            image=(self.host.resources/"AppIconMaster.png").read_bytes()
            for idx in range(10):
                (p/f"theme{idx}.png").write_bytes(image)
            with patch.dict(os.environ,{"WINDIR":folder}),patch("studio.inspector_cards.desktop_wallpaper",return_value=p/"theme9.png"):
                i.show_page("canvas")
                i.background_tab="wallpaper"
                i.refresh()
                app.processEvents()
                strip=next(s for s in i.findChildren(WallpaperStrip) if s.isVisible())
                self.assertEqual(len(strip.buttons),8)
                self.assertEqual(strip.buttons[0].toolTip(),"当前桌面")
                strip.hover(strip.buttons[2])
                self.assertTrue(until(lambda:strip.buttons[2].width()>strip.buttons[3].width()*3))
                def toggle():
                    return next(b for b in i.findChildren(QAbstractButton) if b.isVisible() and "全部壁纸" in b.toolTip())
                self.assertEqual(toggle().toolTip(),"收起全部壁纸")
                toggle().click()
                app.processEvents()
                self.assertEqual(toggle().toolTip(),"查看全部壁纸")
                toggle().click()
                self.assertTrue(i.full_wallpapers)
                i.show_page("home")

    def test_03c_paste_respects_focus(self):
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QLineEdit
        w=self.w
        ctrl=Qt.KeyboardModifier.ControlModifier
        w.monitor.seek(.7)
        w.monitor.canvas.setFocus()
        app.processEvents()
        image=QImage(96,64,QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.blue)
        with patch("studio.workspace.QApplication") as gui:
            gui.clipboard.return_value.image.return_value=image
            QTest.keyClick(w.monitor.canvas,Qt.Key.Key_V,ctrl)
            gui.clipboard.return_value.image.assert_called_once()
            self.assertTrue(any(item["type"]=="image" for item in self.doc.data["effects"]))
            w.setFocus()
            self.doc.choose(self.doc.data["clips"][0])
            QTest.keyClick(w,Qt.Key.Key_C,ctrl)
            QTest.keyClick(w,Qt.Key.Key_V,ctrl)
            # Inserting inside the clip splits it around the five-second copy.
            self.assertEqual(len(self.doc.data["clips"]),3)
            self.assertAlmostEqual(self.doc.duration,10.)
            gui.clipboard.return_value.image.assert_called_once()
        if app.platformName()=="offscreen":
            # A private offscreen clipboard, never the desktop clipboard.
            edit=QLineEdit(w)
            edit.show()
            edit.setFocus()
            app.clipboard().setText("Input")
            QTest.keyClick(edit,Qt.Key.Key_V,ctrl)
            self.assertEqual(edit.text(),"Input")
            QTest.keyClick(edit,Qt.Key.Key_A,ctrl)
            QTest.keyClick(edit,Qt.Key.Key_Delete)
            self.assertFalse(edit.text())
            self.assertEqual(len(self.doc.data["clips"]),3)
            edit.close()
            edit.deleteLater()
        w.clipboard=None

    def test_03d_dispatch_every_editor_binding(self):
        from PySide6.QtGui import QKeySequence
        from studio.keymap import ACTIONS
        w=self.w
        self.assertEqual(set(w._shortcuts.values()),set(ACTIONS)-{"marker"})
        with patch.object(w,"invoke") as invoke, patch.object(w.host.shell,"show_settings") as settings:
            for text,cmd in w._shortcuts.items():
                with self.subTest(shortcut=text,cmd=cmd):
                    invoke.reset_mock()
                    settings.reset_mock()
                    sequence=QKeySequence(text)
                    self.assertEqual(sequence.count(),1)
                    QTest.keyClick(w,sequence[0].key(),sequence[0].keyboardModifiers())
                    if cmd=="settings" and settings.called:
                        settings.assert_called_once()
                    else:
                        invoke.assert_called_once_with(cmd)
            for k,cmd in ((Qt.Key.Key_Plus,"zoom_in"),(Qt.Key.Key_Minus,"zoom_out")):
                invoke.reset_mock()
                QTest.keyClick(w,k,Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.KeypadModifier)
                invoke.assert_called_once_with(cmd)

    def test_04_marker_gestures(self):
        widget=self.w.timeline
        pt=lambda t:QPoint(round(widget.x(t)),12)
        QTest.mouseDClick(widget,Qt.MouseButton.LeftButton,pos=pt(1.5))
        self.assertEqual(len(self.doc.data["markers"]),3)
        # EditorTimelineLayout.handleRulerPointer starts a marquee in empty
        # marker space. EditorTimelineMarkerEditing stretches an existing
        # point only when Option (Windows Alt) was held at mouse-down.
        QTest.mousePress(widget,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.AltModifier,pt(4.5))
        QTest.mouseMove(widget,pt(2.5))
        self.assertIsNotNone(widget.select_box)
        QTest.mouseRelease(widget,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.AltModifier,pt(2.5))
        self.assertEqual(len(self.doc.data["markers"]),3)
        QTest.mouseDClick(widget,Qt.MouseButton.LeftButton,pos=pt(4.5))
        widget.repaint()
        QTest.mousePress(widget,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.AltModifier,pt(4.5))
        QTest.mouseMove(widget,pt(2.5))
        QTest.mouseRelease(widget,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.AltModifier,pt(2.5))
        self.assertEqual(len(self.doc.data["markers"]),4)
        m=self.doc.data["markers"][-1]
        self.assertAlmostEqual(m["duration"],2.,delta=.02)
        self.assertAlmostEqual(m["start"],2.5,delta=.02)
        self.w.invoke("clear_markers")
        self.assertEqual(self.doc.data["markers"],[])
        self.w.invoke("undo")
        self.assertEqual(len(self.doc.data["markers"]),4)

    def test_05_external_project_preview_import(self):
        other=self.base/"其他.mp4"
        make_video(other,seconds=2)
        package=self.base/"演示.dogscproject"
        storage.save(storage.load(other)[0],package,create=True)
        self.w.library.shelf.choose_type("image")
        self.w.library.shelf.go(True)
        with patch.object(RecordingImport,"exec",return_value=1):
            self.w.import_recordings([package])
        view=self.w.library.media
        shelf=self.w.library.shelf
        self.assertFalse(shelf.shared)
        self.assertEqual(shelf.type_filter,"recording")
        self.assertEqual(shelf.settings.value("media/filter"),"recording")
        self.assertEqual(view.count(),3)
        self.assertEqual(view.item(2).text(),"导入录屏项目")
        item=view.currentItem()
        self.assertEqual(self.doc.duration,5.)
        target=Path(item.data(PATH))
        self.assertNotEqual(target,self.recording.screen)
        self.assertTrue(target.is_relative_to(self.source.parent))
        self.w.library.shelf.insert_item(item,"screen")
        self.assertEqual(self.doc.duration,7.)
        self.w.invoke("undo")
        self.w.invoke("undo")
        self.assertEqual(self.doc.duration,5.)
        self.assertEqual(view.count(),2)
        self.assertEqual(view.item(1).text(),"导入录屏项目")

    def test_recent_import_keeps_foreign_package_read_only(self):
        from studio.recent_projects import RecentProjects,Tile
        other=self.base/"foreign-fixture.mp4"
        make_video(other,seconds=2)
        package=self.base/"from-recent.dogscproject"
        storage.save(storage.load(other)[0],package,create=True)
        self.host.remember(package/"project.json")
        original=self.source.read_bytes()
        clips=deepcopy(self.doc.data["clips"])
        with patch.object(self.w,"origin",None):
            dialog=RecentProjects(self.w)
            dialog.show()
            try:
                def target():
                    return next((t for t in dialog.findChildren(Tile)
                                 if t.item.source==package/"project.json" and t.preview),None)
                self.assertTrue(until(lambda:target() is not None))
                tile=target()
                self.assertTrue(tile.add.isVisible() and tile.add.isEnabled())
                tile.add.click()
                self.assertTrue(until(lambda:not dialog.busy))
                self.assertEqual(tile.state.text(),"已导入")
                path=Path(self.doc.data["assets"][-1])
                self.assertTrue(path.is_file() and path.is_relative_to(self.host.data/"imports"))
                self.assertEqual(self.doc.data["clips"],clips)
                self.assertEqual(self.source.read_bytes(),original)
            finally:
                dialog.reject()
                dialog.deleteLater()
                self.host.index.forget(package/"project.json")

    def test_06_audio_groups(self):
        for k in ["voiceover","music","effect"]:
            self.doc.add_effect("audio",0,1,path=str(self.recording.system_audio),audio_kind=k)
        self.assertTrue({"voiceover","music","sound"}<=dict(self.w.timeline.rows()).keys())
        with patch("studio.timeline.menu") as menu:
            self.w.timeline.audio_menu("music",QPoint())
            menu.call_args.args[1][0][1]()
        self.assertEqual([x["audio_kind"] for x in self.doc.data["effects"] if x.get("muted")],["music"])
        self.w.invoke("undo")
        self.assertFalse(any(e.get("muted") for e in self.doc.data["effects"]))

    def test_07_instance_request(self):
        if not self.host.server:
            self.assertTrue(self.host.instance())
        received=[]
        with patch.object(self.host,"open_file",side_effect=lambda p:received.append(p)):
            client=QLocalSocket()
            client.connectToServer(self.host.server.serverName())
            self.assertTrue(client.waitForConnected(1000))
            payload=json.dumps({"open":str(self.source)},ensure_ascii=False).encode()+b"\n"
            client.write(payload[:10])
            client.flush()
            QTest.qWait(50)
            self.assertEqual(received,[])
            client.write(payload[10:])
            client.flush()
            client.disconnectFromServer()
            self.assertTrue(until(lambda:received==[self.source]))
            self.assertTrue(until(lambda:not self.host.sockets))

    def test_08_save_folders(self):
        path=str(self.recording.screen)
        shelf=self.w.library.shelf
        with patch("studio.shelf.QInputDialog.getText",return_value=("分组",True)):
            shelf.new_folder([path])
        output=self.base/"分组.dogscproject"
        expected=storage.save(self.doc.data,output,create=True)
        loaded=storage.load(output)[0]
        self.assertEqual(expected,loaded)
        self.assertTrue(Path(loaded["asset_folders"][0]["assets"][0]).is_relative_to(output))
        self.assertEqual(loaded["asset_folders"][0]["assets"],loaded["assets"])

    def test_09_camera_framing_and_canvas(self):
        self.check_camera_drag(False)

    def test_09_camera_framing_mirrored(self):
        self.check_camera_drag(True)

    def check_camera_drag(self, mirror):
        canvas=self.w.monitor.canvas
        self.assertTrue(until(lambda:not canvas.frame.isNull()))
        with self.doc.edit("相机"):
            clip=self.doc.data["clips"][0]
            clip["camera"]=str(self.recording.screen)
            clip["style"].update(camera_scale=1.8,camera_mirror=mirror,camera_x=.8,camera_y=.4)
        rect=canvas.area("camera")
        self.assertGreater(rect.width(),40.)
        start=rect.center().toPoint()
        QTest.mouseClick(canvas,Qt.MouseButton.LeftButton,pos=start)
        self.assertEqual(self.w.inspector.page,"camera")
        QTest.mouseDClick(canvas,Qt.MouseButton.LeftButton,pos=start)
        self.assertEqual(canvas.framing,clip["id"])
        before=canvas.geometry_for_time()
        self.assertEqual(before["camera_mirror"],mirror)
        sw,sh=before["camera_source"]
        ratio=sw/sh
        cover=max(rect.width()/ratio,rect.height())*1.01*1.8
        distance_x=max(cover*ratio-rect.width(),rect.width()*.35)
        distance_y=max(cover-rect.height(),rect.height()*.35)
        QTest.mousePress(canvas,Qt.MouseButton.LeftButton,pos=start)
        QTest.mouseMove(canvas,start+QPoint(12,15))
        QTest.mouseRelease(canvas,Qt.MouseButton.LeftButton,pos=start+QPoint(12,15))
        # EditorCanvasPreview+Manipulation uses opposite stored horizontal
        # coordinates for mirrored video. The corresponding camera source
        # focus in RecorderCore.FrameScene is reflected back at render time.
        self.assertAlmostEqual(clip["style"]["camera_focus_x"],.5+(12 if mirror else -12)/distance_x)
        self.assertAlmostEqual(clip["style"]["camera_focus_y"],.5-15/distance_y)
        result=canvas.geometry_for_time()
        self.assertAlmostEqual(result["camera_focus"][0],clip["style"]["camera_focus_x"])
        self.assertEqual(clip["style"]["camera_x"],.8)
        self.assertEqual(self.w.inspector.page,"camera")
        self.w.invoke("undo")
        self.assertNotIn("camera_focus_x",self.doc.data["clips"][0]["style"])
        QTest.mouseDClick(canvas,Qt.MouseButton.LeftButton,pos=start)
        if canvas.framing:
            QTest.keyClick(self.w,Qt.Key.Key_Escape)
        QTest.mousePress(canvas,Qt.MouseButton.LeftButton,pos=start)
        QTest.mouseMove(canvas,start-QPoint(36,15))
        QTest.mouseRelease(canvas,Qt.MouseButton.LeftButton,pos=start-QPoint(36,15))
        self.assertLess(self.doc.data["clips"][0]["style"]["camera_x"],.79)
        background=canvas.rect_for_frame().topLeft().toPoint()+QPoint(4,4)
        self.assertFalse(canvas.within_screen(background))
        QTest.mouseClick(canvas,Qt.MouseButton.LeftButton,pos=background)
        self.assertEqual(self.w.inspector.page,"canvas")

    def test_10_key_track(self):
        from capture._pointer import PointerLog
        from capture.model import CaptureConfig
        from capture._hints import activity
        from engine.keyboard import key_effects
        self.assertFalse(CaptureConfig(self.base).keyboard)
        with activity(False,None,None,None) as watcher:
            self.assertIsNone(watcher)
        path=self.base/"按键.jsonl"
        with path.open("w",encoding="utf8") as file:
            log=PointerLog(file)
            for t in (.4,.8,.9,3.6):
                log.typing(t)
        rows=[json.loads(line) for line in path.read_text("utf8").splitlines()]
        self.assertTrue(all(set(e)=={"location","kind","time","modifiers","keyboardActivity"}
                            and e["keyboardActivity"]=="typing" for e in rows))
        with self.doc.edit("按键"):
            self.doc.data["clips"][0]["pointer"]=str(path)
            hints=key_effects(self.doc.data)
            self.doc.data["keys_managed"]=True
            self.doc.data["effects"]=hints
        self.assertEqual(len(hints),2)
        self.assertEqual(hints[0]["key_ticks"],[400000,800000,900000])
        page=self.w.inspector
        page.show_page("keyboard")
        self.assertIn("key_scale",page.inputs)
        page.inputs["key_visible"].setChecked(False)
        self.assertFalse(self.doc.data["style"]["key_visible"])
        page.inputs["key_visible"].setChecked(True)
        self.assertTrue(self.doc.data["style"]["key_visible"])
        original=deepcopy(hints)
        self.w.monitor.seek(.7)
        self.doc.choose(hints[0])
        self.w.invoke("split")
        self.assertEqual(len(self.doc.data["effects"]),3)
        self.w.invoke("delete")
        self.assertEqual(len(self.doc.data["effects"]),2)
        self.w.invoke("undo")
        self.w.invoke("undo")
        self.assertEqual(self.doc.data["effects"],original)

    def test_11_preview_parameters(self):
        self.w.monitor.set_quality(True)
        self.assertEqual(self.w.monitor.cache["preview_edge"],1920)
        self.assertEqual(self.w.monitor.cache["preview_fps"],60)
        self.w.monitor.set_quality(False)
        self.assertEqual(self.w.monitor.cache["preview_edge"],960)
        self.assertEqual(self.w.monitor.cache["preview_fps"],30)
        self.w.monitor.set_quality(True)

    def test_12_interaction_samples(self):
        from studio.sound_picker import sample, TITLES
        import numpy as np
        page=self.w.inspector
        page.global_style=True
        page.show_page("audio")
        self.assertEqual(len(page.sound_pickers),3)
        for picker in page.sound_pickers:
            before=deepcopy(self.doc.data)
            for name in TITLES[picker.group][1]:
                pcm,peaks=sample(name)
                self.assertEqual(pcm.shape[0],2)
                self.assertTrue(np.isfinite(pcm).all())
                self.assertEqual(len(peaks),52)
                self.assertGreater(np.max(peaks),.75)
                self.assertTrue(self.w.monitor.output.isMuted())
                picker.play(name)
                self.assertEqual(before,self.doc.data)
            picker.select(name)
            self.assertEqual(self.doc.data["style"][picker.group+"_sound"],name)
            picker.toggle.setChecked(True)
            self.assertTrue(self.doc.data["style"][picker.group+"_sounds"])
        page.show_page("keyboard")
        self.assertFalse(page.sound_pickers)
        self.assertNotIn("key_scale",page.inputs)
        self.assertNotIn("key_visible",page.inputs)
        self.assertIn("record_next",page.inputs)
        from PySide6.QtWidgets import QLabel
        self.assertIsNotNone(page.findChild(QLabel,"editor.cursor.keyboardUnavailable"))

    def test_cursor_disclosures_follow_view_lifetime(self):
        page=self.w.inspector
        page.show_page("cursor")
        QTest.qWait(125)
        picked=page.values["cursor"]
        page.inputs["cursor_advanced"].click()
        QTest.qWait(140)
        self.assertIn("cursor_mass",page.inputs)
        page.refresh(True)
        self.assertIn("cursor_mass",page.inputs)
        page.inputs["cursor_visible"].click()
        QTest.qWait(160)
        self.assertEqual(page.values["cursor"],"none")
        self.assertNotIn("cursor_advanced",page.expanded_sections)
        page.inputs["cursor_visible"].click()
        QTest.qWait(160)
        self.assertEqual(page.values["cursor"],picked)
        self.assertIn("cursor_advanced",page.inputs)
        self.assertNotIn("cursor_mass",page.inputs)
        page.inputs["cursor_advanced"].click()
        QTest.qWait(140)
        self.assertIn("cursor_mass",page.inputs)
        page.home()
        page.show_page("cursor")
        self.assertNotIn("cursor_mass",page.inputs)

    def test_12b_opening_gallery_and_playback(self):
        page=self.w.inspector
        page.expanded_sections.clear()
        page.show_page("home")
        page.home_rows["opening"].click()
        QTest.qWait(70)
        page.inputs["opening_detail"].click()
        self.assertEqual(page.page,"opening")
        self.assertEqual(page.stage.height(),146)
        self.assertNotIn("opening_duration",page.inputs)
        page.inputs["opening"].click()
        QTest.qWait(100)
        self.assertEqual(page.values["opening"],"spotlight")
        self.assertEqual(len(page.opening_cards),3)
        page.inputs["opening_headline"].click()
        QTest.qWait(120)
        text=page.inputs["opening_headline"]
        sample="中文"+"👩🏽‍🚀"*32
        text.setText(sample)
        text.textEdited.emit(sample)
        self.assertEqual(text.text(),"中文"+"👩🏽‍🚀"*30)
        self.assertEqual(self.doc.data["style"]["opening_headline"],text.text())
        text.setText("DogSC 画面")
        text.textEdited.emit(text.text())
        page.inputs["opening_duration"].setValue(8)
        self.assertAlmostEqual(self.doc.data["style"]["opening_duration"],.8)
        self.w.monitor.seek(.6)
        page.inputs["preview_opening"].click()
        self.assertTrue(self.w.monitor.playing)
        self.assertAlmostEqual(self.w.monitor.base,0.,places=3)
        self.assertLess(self.doc.position,.2)
        self.w.monitor.pause()
        page.inputs["opening"].click()
        QTest.qWait(90)
        self.assertEqual(page.values["opening"],"none")
        page.inputs["opening"].click()
        QTest.qWait(100)
        self.assertEqual(page.values["opening"],"headline")
        self.assertEqual(page.inputs["opening_headline"].text(),"DogSC 画面")
        self.w.invoke("undo")
        self.assertEqual(self.doc.data["style"]["opening"],"none")
        self.w.invoke("redo")
        self.assertEqual(self.doc.data["style"]["opening"],"headline")
        page.expanded_sections.clear()

    def test_12c_audio_popover_keeps_selected_voice(self):
        page=self.w.inspector
        page.expanded_sections.clear()
        page.show_page("home")
        page.home_rows["audio"].click()
        QTest.qWait(130)
        self.assertTrue(page.sound_pickers)
        picker=next(p for p in page.sound_pickers if p.group=="motion")
        picker.show()
        QTest.qWait(220)
        self.assertEqual(picker.popup.width(),264)
        self.assertEqual(len(picker.options),len(picker.choices))
        choice=next(name for name in picker.choices if name!=picker.current)
        picker.select(choice)
        QTest.qWait(140)
        self.assertEqual(self.doc.data["style"]["motion_sound"],choice)
        page.refresh()
        self.assertEqual(next(p for p in page.sound_pickers if p.group=="motion").current,choice)
        page.expanded_sections.clear()

    def test_12d_imported_opening_interactions(self):
        page=self.w.inspector
        page.expanded_sections.clear()
        project=self.doc.data
        project["style"].update(opening="light3D",opening_preset="light3D",opening_duration=1.5,
            opening_elements=("屏幕","摄像头","贴图"),opening_order=("屏幕","摄像头","贴图"),
            opening_curve="smooth",opening_stagger=.14)
        for item in project["clips"]:item["camera"]=item["path"]
        self.doc.add_effect("image",0,.5,path=str(Path(__file__).resolve().parents[2]/"dogsc/Resources/AppIconMaster.png"))
        self.doc.choose()
        page.show_page("opening")
        QTest.qWait(240)
        rail=page.inputs["opening_timeline"]
        self.assertEqual([b.text() for b in rail.bars],["0–1.22s","0.14–1.36s","0.28–1.5s"])
        page.inputs["opening_curve"].buttons["gentle"].click()
        self.assertEqual(project["style"]["opening_curve"],"gentle")
        page.inputs["opening_values"].click()
        QTest.qWait(60)
        rail=page.inputs["opening_timeline"]
        page.viewport.ensureWidgetVisible(rail)
        QTest.qWait(80)
        shift=Qt.KeyboardModifier.ShiftModifier
        QTest.keyClick(rail.bars[0],Qt.Key.Key_Right,shift)
        self.assertAlmostEqual(project["style"]["opening_duration"],2.)
        QTest.keyClick(rail.bars[1],Qt.Key.Key_Left)
        self.assertAlmostEqual(project["style"]["opening_stagger"],.09)
        self.assertAlmostEqual(page.inputs["opening_stagger_edit"].value(),.09)
        old=len(self.doc.undo_stack)
        bar=rail.bars[0]
        point=bar.rect().center()
        QTest.mousePress(bar,Qt.MouseButton.LeftButton,pos=point)
        QTest.mouseMove(bar,point+QPoint(15,0),delay=10)
        QTest.mouseMove(bar,point+QPoint(24,0),delay=10)
        QTest.mouseRelease(bar,Qt.MouseButton.LeftButton,pos=point+QPoint(24,0))
        self.assertAlmostEqual(project["style"]["opening_duration"],2.+48./rail.rail_width(),places=5)
        self.assertEqual(len(self.doc.undo_stack),old+1)
        self.assertIsNone(self.doc._gesture)
        page.inputs["opening_order"].click()
        QTest.qWait(60)
        page.inputs["opening_0_down"].click()
        QTest.qWait(75)
        self.assertEqual(tuple(project["style"]["opening_order"]),("摄像头","屏幕","贴图"))
        self.assertFalse(page.inputs["opening_1_up"].isEnabled())
        for n in (1,0,2):
            page.inputs[f"opening_{n}_include"].click()
            QTest.qWait(65)
        self.assertEqual(page.inputs["opening_timeline"].count,0)
        self.assertNotIn("opening_stagger",page.inputs)
        self.w.invoke("undo")
        self.assertEqual(tuple(self.doc.data["style"]["opening_elements"]),("贴图",))
        self.w.invoke("redo")
        self.assertEqual(tuple(self.doc.data["style"]["opening_elements"]),())
        page.expanded_sections.clear()

    def test_12e_monitor_only_comparison_and_effect_ranges(self):
        from studio.lens_edits import without_appearance
        from formats.optics import write_lens, enabled
        doc=self.doc
        page=self.w.inspector
        project=doc.data
        project["style"].update(lens_mode="continuous",motion_blur=.4,lens_scope="whole")
        page.show_page("screenEffects")
        def click(key,choice=None):
            b=page.inputs[key]
            if choice is not None:b=b.buttons[choice]
            b.click()
            QTest.qWait(60)
        click("focus_active")
        click("focus_mode","manual")
        page.inputs["focus_angle"].setValue(35)
        page.inputs["focus"].setValue(0)
        self.assertTrue(enabled(project["style"],"focus"))
        page.inputs["focus"].setValue(72)
        click("focus_mode","automatic")
        click("focus_mode","manual")
        self.assertEqual(page.inputs["focus_angle"].value(),35)
        click("vignette_active")
        click("texture_crt")
        self.assertEqual(project["style"]["texture"],"crt")
        page.inputs["scanline"].setValue(32)
        self.assertAlmostEqual(project["style"]["scanline"],.32)
        snapshot=deepcopy(project)
        undo_count=len(doc.undo_stack)
        page.compare_button.click()
        self.assertTrue(self.w.monitor.compare_effects)
        preview=without_appearance(project)
        self.assertEqual(preview["style"]["texture"],"none")
        self.assertFalse(enabled(preview["style"],"vignette"))
        self.assertFalse(enabled(preview["style"],"focus"))
        self.assertEqual(preview["style"]["lens_mode"],"continuous")
        self.assertEqual(preview["style"]["motion_blur"],.4)
        self.assertEqual(project,snapshot)
        self.assertEqual(len(doc.undo_stack),undo_count)
        click("texture_macro")
        self.assertFalse(self.w.monitor.compare_effects)
        click("effect_scope","shotsOnly")
        click("effect_scope","range")
        item=doc.selected()[0]
        self.assertEqual(item["type"],"screen_effects")
        self.assertEqual(item["start"],0.)
        self.assertAlmostEqual(item["duration"],min(doc.duration,3.))
        self.assertEqual(write_lens(item,region=True)["overrides"],0)
        click("texture_film")
        self.assertEqual(write_lens(item,region=True)["overrides"],16)
        self.assertEqual(project["style"]["texture"],"macro")
        self.assertEqual(item["texture"],"film")
        page.compare_button.click()
        self.assertTrue(self.w.monitor.compare_effects)
        click("range_center")
        self.assertAlmostEqual(doc.position,item["duration"]/2)
        page.home()
        self.assertFalse(self.w.monitor.compare_effects)
        page.show_page("screenEffects")
        click("effect_scope","range")
        self.assertEqual(len(project["screen_effects"]),1)
        self.assertEqual(doc.selected()[0]["id"],item["id"])
        click("delete_range")
        self.assertEqual(project["screen_effects"],[])
        self.assertEqual(page.page,"home")
        self.assertFalse(doc.selected())
        self.w.invoke("undo")
        self.assertEqual(doc.data["screen_effects"][0]["texture"],"film")
        self.w.invoke("redo")
        self.assertEqual(doc.data["screen_effects"],[])

    def test_12f_lens_segments_and_hover(self):
        doc=self.doc
        page=self.w.inspector
        doc.split(doc.duration/2,doc.data["clips"][0])
        right=doc.selected()[0]
        left=doc.data["clips"][0]
        page.show_page("screenEffects")
        QTest.qWait(260)
        self.assertFalse(page.global_style)
        self.assertEqual(page.inputs["effect_scope"].buttons["whole"].text(),"本段")
        before=deepcopy(doc.data)
        playhead=doc.position
        history=len(doc.undo_stack)
        tile=page.inputs["texture_crt"]
        QTest.mouseMove(tile,tile.rect().center())
        QTest.qWait(250)
        self.assertFalse(tile.image is None or tile.image.isNull())
        self.assertEqual(doc.data,before)
        self.assertEqual(doc.position,playhead)
        self.assertEqual(len(doc.undo_stack),history)
        tile.click()
        QTest.qWait(70)
        self.assertEqual(right["style"]["texture"],"crt")
        self.assertNotEqual(left["style"].get("texture"),"crt")
        self.assertNotEqual(doc.data["style"].get("texture"),"crt")
        page.back.click()
        self.assertEqual(page.page,"clip")
        page.home()
        page.show_page("screenEffects")
        page.inputs["vignette_active"].click()
        QTest.qWait(70)
        self.assertGreater(right["style"]["vignette"],0.)
        self.assertEqual(right["style"]["texture"],"crt")
        page.inputs["texture_vhs"].click()
        QTest.qWait(70)
        self.assertEqual(right["style"]["texture"],"vhs")
        self.assertEqual(doc.data["style"]["texture"],"vhs")
        page.inputs["texture_vhs"].click()
        QTest.qWait(70)
        self.assertEqual(doc.data["style"]["texture"],"none")

    def test_13_detach_rejoin_editor(self):
        from engine.audio import AudioMix
        import numpy as np
        def play():
            return np.hstack(list(AudioMix(self.w.render_doc(),0.,self.doc.duration).blocks()))
        self.doc.data["style"].update(system_volume=.75,match_loudness=False)
        self.doc.choose(self.doc.data["clips"][0])
        original=play()
        self.w._execute("split_audio")
        parts=self.doc.selected()
        self.assertGreaterEqual(len(parts),1)
        self.assertTrue(all(e.get("video_origin") for e in parts))
        self.assertEqual(self.doc.data["clips"][0]["audio_parts"],[])
        np.testing.assert_allclose(original,play(),atol=1/32767)
        with self.doc.edit("音量"):
            parts[0]["volume"]*=.5
        edited=play()
        np.testing.assert_allclose(edited,original*.5,atol=1/32767)
        self.w._execute("join_audio")
        self.assertTrue(self.doc.data["clips"][0]["audio_parts"])
        self.assertFalse(any(e.get("video_origin") for e in self.doc.data["effects"]))
        np.testing.assert_allclose(edited,play(),atol=1/32767)
        out=self.base/"回接音轨.dogscproject"
        storage.save(self.doc.data,out,create=True)
        reopened=storage.load(out)[0]
        self.assertTrue(Path(reopened["clips"][0]["audio_parts"][0]["path"]).is_relative_to(out))
        self.w.invoke("undo")
        self.assertTrue(any(e.get("video_origin") for e in self.doc.data["effects"]))
        np.testing.assert_allclose(edited,play(),atol=1/32767)
