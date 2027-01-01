"""Offscreen parity checks for the original bin, range marks and source monitor."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from test_studio import Host, app, project, until, Qt, QTest
from test_storage import make_video
from studio import storage
from studio.asset_bin import CLASS, DURATION, MISSING, PATH
from studio.media_motion import poster_detail
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage


class SourcePreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName() != "offscreen":
            raise unittest.SkipTest("requires the offscreen editor")
        cls.temp = TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.host = Host(app, cls.base/"prefs", cls.base/"clips")
        for key,value in {"recorder/introduced":True,"recorder/show_guide":False,
                          "onboarding.tour.editor.completed":True,
                          "onboarding.editor.exportPreferences.v1.seen":True,
                          "edit/autosave":False,"cache/enabled":False,"ui/theme":"light"}.items():
            cls.host.settings.setValue(key,value)
        cls.host.start(storage.capture_project(project(cls.base), [.5], False))
        cls.w = cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1420,865)
        cls.baseline = deepcopy(cls.w.doc.data)

    @classmethod
    def tearDownClass(cls):
        from concurrent.futures import wait
        from studio import jobs
        cls.w._force=True
        cls.host.quit_app()
        # Closing a window requests cancellation. The waveform and audition
        # workers release their source handles as their next block finishes.
        _, unfinished = wait([job.future for job in list(jobs.done)], timeout=10)
        if unfinished:
            raise TimeoutError("Source workers did not stop")
        app.processEvents()
        cls.temp.cleanup()

    def setUp(self):
        self.doc = d = self.w.doc
        self.w.monitor.pause()
        d.data = deepcopy(self.baseline)
        d.undo_stack.clear()
        d.redo_stack.clear()
        d.choose()
        d.mark_saved()
        self.host.settings.setValue("media/filter","")
        self.host.settings.setValue("media/shared",False)
        self.w.switch("media")
        self.w.library.bin_state = None
        self.w.library.spans.clear()
        self.w.library.refresh()
        self.w.monitor.seek(.25)
        self.w.monitor.refresh()
        self.shelf = self.w.library.shelf
        self.shelf.layout_mode(True)
        self.view = self.shelf.view
        self.view.output.setMuted(True)
        self.assertTrue(until(lambda: self.view.count() and self.view.item(0).data(DURATION)))

    def tearDown(self):
        self.view.stop()
        app.processEvents()

    def open_item(self, row=0):
        item = self.view.item(row)
        rect = QRectF(self.view.visualItemRect(item))
        hit = self.view.picture(rect).center() if self.view.grid else rect.center()
        QTest.mouseClick(self.view.viewport(),Qt.MouseButton.LeftButton,pos=hit.toPoint())
        self.assertTrue(until(lambda: self.view.session is not None))
        preview = self.view.session
        self.assertTrue(until(lambda: preview.delivered==preview.epoch))
        return preview

    def test_card_hover_reverses_and_reduced_motion_preserves_static_geometry(self):
        import ui_motion
        self.addCleanup(app.setProperty,"dogsc.reducedMotion",app.property("dogsc.reducedMotion"))
        app.setProperty("dogsc.reducedMotion",False)
        view=self.view
        path=view.item(0).data(PATH)
        view._hover(path)
        entry=view.states.hover.tracks[path]
        entry.pause()
        entry.setCurrentTime(54)
        start=view.states.lift(path)
        self.assertAlmostEqual(start,ui_motion.value("snappy",.054))
        view._hover(None)
        self.assertAlmostEqual(view.states.lift(path),start)
        entry.pause()
        entry.setCurrentTime(32)
        reverse=view.states.lift(path)
        self.assertAlmostEqual(reverse,start*(1-ui_motion.value("snappy",.032)))
        view._hover(path)
        self.assertAlmostEqual(view.states.lift(path),reverse)
        view._hover(None)
        self.assertTrue(until(lambda:not view.states.hover.tracks))
        app.setProperty("dogsc.reducedMotion",True)
        view._hover(path)
        self.assertEqual(view.states.lift(path),0.)
        self.assertEqual(view.states.accent.value(path),1.)
        self.assertFalse(view.viewport().grab().isNull())
        view._hover(None)
        self.assertFalse(view.states.hover.tracks)

    def test_press_then_leave_insert_button_does_not_add_a_clip(self):
        view=self.view
        item=view.item(0)
        rect=QRectF(view.visualItemRect(item))
        button=view.plus(rect).center().toPoint()
        outside=view.picture(rect).center().toPoint()
        before=deepcopy(self.doc.data)
        QTest.mousePress(view.viewport(),Qt.MouseButton.LeftButton,pos=button)
        self.assertEqual(view.states.press.active,(item.data(PATH),"plus"))
        self.assertEqual(before,self.doc.data)
        QTest.qWait(44)
        self.assertFalse(view.viewport().grab().isNull())
        QTest.mouseMove(view.viewport(),outside)
        self.assertIsNone(view.states.press.active)
        QTest.mouseRelease(view.viewport(),Qt.MouseButton.LeftButton,pos=outside)
        self.assertIsNone(view.pending_action)
        self.assertEqual(before,self.doc.data)
        self.assertIsNone(view.session)

    def test_missing_project_tile_relink_is_not_an_insert_or_a_shared_file_edit(self):
        view=self.view
        item=view.item(0)
        path=item.data(PATH)
        item.setData(MISSING,True)
        for grid in (True,False):
            self.shelf.layout_mode(grid)
            app.processEvents()
            item=view.item(0)
            item.setData(MISSING,True)
            rect=QRectF(view.visualItemRect(item))
            center=view.relink_box(rect).center()
            self.assertEqual(view._action_at(item,center),(path,"relink"))
            with patch.object(self.shelf,"relink") as relink:
                QTest.mouseClick(view.viewport(),Qt.MouseButton.LeftButton,pos=center.toPoint())
                relink.assert_called_once_with(path)
            view.shared=True
            self.assertIsNone(view._action_at(item,center))
            view.shared=False

    def test_marks_reopen_and_commit_keep_programme_clock(self):
        session=self.open_item()
        tile=session.preview_view
        position=self.doc.position
        self.assertEqual(session.kind,"recording")
        self.assertFalse(tile.wave.pixmap().isNull())
        for t,key in [(1.125,Qt.Key.Key_I),(2.625,Qt.Key.Key_O)]:
            session.seek(t)
            QTest.keyClick(tile,key)
        self.assertEqual(session.bounds,(1.125,2.625))
        self.assertEqual(position,self.doc.position)
        self.assertFalse(self.doc.undo_stack)
        QTest.keyClick(tile,Qt.Key.Key_Escape)
        self.assertIsNone(self.view.session)
        self.assertTrue(session.closed)
        self.shelf.layout_mode(False)
        QTest.qWait(100)
        rect=self.view.visualItemRect(self.view.item(0))
        self.assertEqual(rect.top(),0)
        self.assertIs(self.view.itemAt(rect.center()), self.view.item(0))
        session=self.open_item()
        self.assertEqual(session.position,1.125)
        self.shelf.insert_item(self.view.item(0))
        self.assertAlmostEqual(self.doc.duration,6.5)
        self.assertIs(self.view.session,session)
        self.assertEqual(session.bounds,(1.125,2.625))
        self.assertEqual(session.position,1.125)
        self.assertEqual(len(self.doc.undo_stack),1)

    def test_loop_trim_and_clear_without_touching_output_volume(self):
        session=self.open_item()
        session.select((.5,1.5))
        tile=session.preview_view
        tile.loop.setChecked(True)
        session.audition()
        session.origin=monotonic()-1.6
        session.tick()
        self.assertTrue(session.playing)
        self.assertAlmostEqual(session.position,.5,places=2)
        session.pause()
        tile.mark(None)
        self.assertEqual(session.bounds,(0.,5.))
        self.assertTrue(self.w.monitor.output.isMuted())
        self.w.switch("titles")
        self.assertTrue(session.closed)

    def test_live_marks_keep_the_source_clock_and_normal_end_behavior(self):
        session = self.open_item()
        bar = session.preview_view
        original = self.doc.position
        session.seek(1.25)
        session.audition()
        origin = session.origin
        bar.mark(True)
        self.assertTrue(session.playing)
        self.assertEqual((session.position, session.origin), (1.25, origin))
        self.assertEqual(session.bounds, (1.25, 5.))
        self.assertEqual(bar.endpoints, (1.25, None))
        session.seek(2.5)
        bar.mark(False)
        session.tick()
        self.assertFalse(session.playing)
        self.assertEqual(session.position, 2.5)
        self.assertEqual(session.bounds, (1.25, 2.5))
        bar.loop.setChecked(True)
        session.audition()
        self.assertEqual(session.position, 1.25)
        session.seek(2.)
        bar.mark(False)
        session.tick()
        self.assertTrue(session.playing)
        self.assertEqual(session.position, 1.25)
        bar.mark(None)
        self.assertTrue(session.playing)
        self.assertEqual(session.position, 1.25)
        self.assertEqual(self.doc.position, original)
        self.assertFalse(self.doc.undo_stack)

    def test_monitor_ticks_and_bin_range_have_different_lifetimes(self):
        session = self.open_item()
        bar = session.preview_view
        bar.mark(True)
        self.assertEqual(bar.endpoints, (0., None))
        self.assertTrue(bar.clear.isVisible())
        self.assertIsNone(session.span(session.path))
        session.seek(1.)
        bar.mark(True)
        session.seek(1.04)
        bar.mark(False)
        self.assertEqual(bar.endpoints, (1., 1.04))
        self.assertFalse(bar.clear.isVisible())
        self.assertIsNone(session.span(session.path))
        session.seek(1.05)
        bar.mark(False)
        self.assertEqual(session.bounds, (1., 1.05))
        session.seek(.9)
        bar.mark(False)
        self.assertEqual(bar.endpoints, (None, .9))
        self.assertEqual(session.bounds, (0., .9))
        session.seek(2.)
        bar.mark(True)
        self.assertEqual(bar.endpoints, (2., None))
        session.select((.75, 1.75))
        self.assertEqual(bar.endpoints, (.75, 1.75))
        self.assertEqual(session.position, .75)

    def test_search_escape_and_unmarked_image(self):
        self.shelf.toggle_search(True)
        self.shelf.search.setText("no such entry")
        self.assertFalse(self.view.count())
        QTest.keyClick(self.shelf.search,Qt.Key.Key_Escape)
        self.assertFalse(self.shelf.search.text())
        self.assertTrue(self.shelf.search.isVisible())
        QTest.keyClick(self.shelf.search,Qt.Key.Key_Escape)
        self.assertFalse(self.shelf.search.isVisible())
        image=Path(self.w.resources)/"AppIconMaster.png"
        self.assertTrue(image.is_file())
        self.add(image,"image")
        session=self.open_item()
        self.assertFalse(session.preview_view.transport)
        self.assertFalse(session.preview_view.play.isVisible())
        session.seek(1.)
        self.assertEqual(session.position,0.)

    def add(self,path,kind):
        with self.doc.edit("fixture"):
            self.doc.data["assets"].append(str(path))
        self.shelf.choose_type(kind)
        self.assertTrue(until(lambda: self.view.count()==1
                        and self.view.item(0).data(CLASS)==kind and self.view.item(0).data(DURATION)))

    def test_double_click_preserves_marked_recording_and_snaps_once(self):
        session = self.open_item()
        self.w.monitor.seek(.012)
        session.seek(4.95)
        session.preview_view.mark(True)
        self.assertAlmostEqual(session.bounds[0], 4.95)
        hit = self.view.picture(QRectF(self.view.visualItemRect(self.view.item(0)))).center().toPoint()
        before = len(self.doc.undo_stack)
        with patch("studio.operations.alerts", side_effect=lambda *args: self.fail(str(args[-1]))):
            QTest.mouseDClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=hit)
            QTest.mouseRelease(self.view.viewport(), Qt.MouseButton.LeftButton, pos=hit)
        self.assertEqual(len(self.doc.undo_stack), before + 1)
        clip = self.doc.selected()[0]
        self.assertEqual(clip["start"], 0.)
        self.assertAlmostEqual(clip["in"], 4.9)
        self.assertAlmostEqual(clip["duration"], .1)
        self.assertIs(self.view.session, session)
        self.assertEqual(session.position, 4.95)
        self.doc.undo()
        self.assertEqual(self.doc.duration, 5.)

    def test_unmarked_double_click_returns_to_programme(self):
        session = self.open_item()
        hit = self.view.picture(QRectF(self.view.visualItemRect(self.view.item(0)))).center().toPoint()
        QTest.mouseDClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=hit)
        QTest.mouseRelease(self.view.viewport(), Qt.MouseButton.LeftButton, pos=hit)
        self.assertTrue(session.closed)
        self.assertIsNone(self.view.session)
        self.assertAlmostEqual(self.doc.duration, 10.)
        self.assertEqual(len(self.doc.undo_stack), 1)

    def test_modified_double_click_does_not_place_a_source(self):
        self.open_item()
        item = self.view.item(0)
        hit = self.view.picture(QRectF(self.view.visualItemRect(item))).center().toPoint()
        for modifier in (Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier):
            QTest.mouseDClick(self.view.viewport(), Qt.MouseButton.LeftButton, modifier, hit)
            QTest.mouseRelease(self.view.viewport(), Qt.MouseButton.LeftButton, modifier, hit)
            self.assertFalse(self.doc.undo_stack)
            self.assertEqual(self.doc.duration, 5.)

    def test_remapped_transport_and_bin_return_control_the_preview(self):
        with patch.object(self.w, "_shortcuts", {"Ctrl+P": "play"}):
            session = self.open_item()
            bar = session.preview_view
            self.assertTrue(self.view.hasFocus())
            self.assertIn("P", bar.play.toolTip())
            QTest.keyClick(self.view, Qt.Key.Key_Space)
            self.assertFalse(session.playing)
            QTest.keyClick(self.view, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
            self.assertTrue(session.playing)
            self.assertFalse(self.w.monitor.playing)
            QTest.keyClick(bar, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
            self.assertFalse(session.playing)
            self.view.setFocus()
            for t, key in ((.3, Qt.Key.Key_I), (.8, Qt.Key.Key_O)):
                session.seek(t)
                QTest.keyClick(self.view, key)
            QTest.keyClick(self.view, Qt.Key.Key_Return)
            self.assertIs(self.view.session, session)
            self.assertEqual(session.bounds, (.3, .8))
            self.assertAlmostEqual(self.doc.duration, 5.5)

    def test_two_rapid_taps_on_different_points_in_one_tile_place_once(self):
        rect = self.view.picture(QRectF(self.view.visualItemRect(self.view.item(0))))
        left, right = rect.center().toPoint(), rect.center().toPoint()
        left.setX(left.x() - 12)
        right.setX(right.x() + 12)
        with patch("studio.asset_bin.monotonic", side_effect=[1., 1.05]):
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=left)
            self.assertIsNotNone(self.view.session)
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=right)
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.assertIsNone(self.view.session)
        self.assertEqual(self.doc.duration, 10.)

    def test_picture_double_click_does_not_add_or_close_a_source(self):
        self.doc.data.update(width=1080, height=1920)
        session = self.open_item()
        bar = session.preview_view
        self.assertAlmostEqual(bar.black.width() / bar.black.height(), 9 / 16, delta=.005)
        picture = bar.wave
        for click in (QTest.mouseClick, QTest.mouseDClick):
            click(picture, Qt.MouseButton.LeftButton, pos=picture.rect().center())
            self.assertIs(self.view.session, session)
        self.assertFalse(self.doc.undo_stack)
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.black.pos() / 2)
        self.assertIsNone(self.view.session)

    def _drag_selection(self, at, lane="screen"):
        """Run the actual bin-to-timeline MIME handlers without a desktop drag."""
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        tl = self.w.timeline
        tl.fit()
        old = tl.snapping
        tl.snapping = False
        self.addCleanup(setattr, tl, "snapping", old)
        self.assertTrue(until(lambda: any(k == lane for k, _ in tl.track_rects)))
        row = next(r for k, r in tl.track_rects if k == lane)
        # Drag-enter can reveal an overlay lane above the main track. Keep
        # the same physical cursor location while the timeline changes size.
        pointer = tl.mapTo(self.w, QPointF(tl.x(at), row.center().y()))
        view = self.view

        class Drag:
            def __init__(self, sender):
                if sender is not view:
                    raise AssertionError("Wrong media bin")

            def setPixmap(self, pixmap):
                self.image = pixmap

            def setMimeData(self, mime):
                self.mime = mime

            def exec(drag, action):
                self.assertFalse(drag.image.isNull())
                self.assertEqual(drag.mime.urls()[0].toLocalFile(), view.session.path.replace("\\", "/"))
                for base, handler in ((QDragEnterEvent, tl.dragEnterEvent), (QDragMoveEvent, tl.dragMoveEvent),
                                      (QDropEvent, tl.dropEvent)):
                    class Event(base):
                        def source(self):
                            return view

                    point = tl.mapFrom(self.w, pointer)
                    event = Event(point if base is QDropEvent else point.toPoint(), action, drag.mime,
                                  Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    handler(event)
                    self.assertTrue(event.isAccepted())
                return action

        before = len(self.doc.undo_stack)
        with patch("studio.asset_bin.QDrag", Drag), patch(
                "studio.operations.alerts", side_effect=lambda *args: self.fail(str(args[-1]))):
            view.startDrag(Qt.DropAction.CopyAction)
        self.assertEqual(len(self.doc.undo_stack), before + 1)
        return self.doc.selected()[0]

    def test_drag_recording_uses_marked_audio_camera_and_event_range(self):
        from engine.sync import intervals
        source = self.doc.data["recordings"][0]
        source.update(microphone=source["system_audio"], camera=source["path"],
                      offsets=dict(system_audio=.125, microphone=-.2, camera=.1, pointer=.25))
        session = self.open_item()
        for t, key in ((.4, Qt.Key.Key_I), (1.4, Qt.Key.Key_O)):
            session.seek(t)
            QTest.keyClick(session.preview_view, key)
        clip = self._drag_selection(1.75)
        self.assertAlmostEqual(clip["in"], .4)
        self.assertAlmostEqual(clip["start"], 1.75)
        self.assertAlmostEqual(clip["duration"], 1.)
        self.assertIs(self.view.session, session)
        self.assertEqual(clip["offsets"], source["offsets"])
        self.assertEqual(session.project["clips"][0]["offsets"], source["offsets"])
        for role, offset in source["offsets"].items():
            self.assertEqual(clip[role], source[role])
            for got, want in zip(next(intervals(clip, role)), (1.75, 2.75, .4 + offset, 1.)):
                self.assertAlmostEqual(got, want)
        self.assertTrue(any(abs(m["start"] - 1.85) < 1.e-6 for m in self.doc.data["markers"]))
        self.doc.undo()
        self.assertEqual(self.doc.duration, 5.)

    def test_marked_drop_muxes_first_last_frames_and_two_source_clocks(self):
        """The synthetic screen stores frame n as a white bar beginning at x=n."""
        import av
        import numpy as np
        import wave
        from engine import build_audio, export_video
        from formats.project import FLAT
        from studio.document import project_for_render

        source = self.doc.data["recordings"][0]
        source.update(offsets=dict(system_audio=.125, microphone=-.2))
        # The same media-file clocks are used for the source and the cut.
        # Distinct impulses mark the head and tail of the *output* interval.
        expected = []
        for role, relative in (("system_audio", .031), ("microphone", .273)):
            target = self.base / (role + "-marks.wav")
            samples = np.zeros(5 * 48000, dtype=np.int16)
            arrival = round((.4 + source["offsets"][role] + relative) * 48000)
            samples[arrival] = 26000
            expected.append(round(relative * 48000))
            with wave.open(str(target), "wb") as sound:
                sound.setnchannels(1)
                sound.setframerate(48000)
                sound.setsampwidth(2)
                sound.writeframes(samples.tobytes())
            source[role] = str(target)
        session = self.open_item()
        for t, key in ((.4, Qt.Key.Key_I), (.7, Qt.Key.Key_O)):
            session.seek(t)
            QTest.keyClick(session.preview_view, key)
        clip = self._drag_selection(1.25)
        self.assertAlmostEqual(clip["start"], 1.25)
        self.assertAlmostEqual(clip["duration"], .3)
        p = project_for_render(self.doc.data)
        p["style"].update(FLAT, cursor="none", camera_visible=False, match_loudness=False)
        p["hardware_encoding"] = False
        start, end = clip["start"], clip["start"] + clip["duration"]
        pcm = self.base / "marked-mix.wav"
        build_audio(p, pcm, start, end)
        with wave.open(str(pcm), "rb") as f:
            self.assertEqual(f.getnframes(), 14400)
            mix = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)[::f.getnchannels()]
            self.assertEqual(np.nonzero(mix)[0].tolist(), expected)
        for label in ("cold", "build", "reuse"):
            if label == "build":
                p["_cache"] = {"root": str(self.base / "range-cache"), "limit_gb": 1}
            movie = self.base / ("range-" + label + ".mp4")
            hits = []
            export_video(p, movie, start=start, end=end, width=640, height=360,
                         fps=30, quality="high", codec="h264", cache_progress=hits.append)
            if label == "reuse":
                self.assertEqual(hits[-1], 1.)
            with av.open(str(movie)) as container:
                frames = list(container.decode(video=0))
                self.assertEqual(len(frames), 9)
                for i, frame in enumerate(frames):
                    self.assertAlmostEqual(frame.time, i / 30, places=5)
                    scan = frame.to_ndarray(format="gray")[60]
                    self.assertEqual(np.flatnonzero(scan > 200).tolist(), list(range(12 + i, 42 + i)))
            with av.open(str(movie)) as container:
                audio = container.streams.audio[0]
                self.assertEqual(audio.rate, 48000)
                self.assertAlmostEqual(audio.duration * float(audio.time_base), .3, delta=.001)
                raw = np.concatenate([f.to_ndarray()[0] for f in container.decode(audio=0)])
                for peak in expected:
                    self.assertEqual(np.argmax(abs(raw[peak - 64:peak + 64])), 64)

    def test_drag_regular_video_keeps_the_short_span(self):
        path = self.base / "tagged.mp4"
        make_video(path, 320, 180, 2, 30)
        self.add(path, "video")
        session = self.open_item()
        session.select((.6, .65))
        clip = self._drag_selection(1.25)
        self.assertAlmostEqual(clip["in"], .6)
        self.assertAlmostEqual(clip["start"], 1.25)
        self.assertAlmostEqual(clip["duration"], .05)
        self.assertEqual(Path(clip["path"]), path)
        self.doc.undo()
        self.assertEqual(self.doc.duration, 5.)

    def test_synthetic_video_uses_new_layer_and_exact_span(self):
        source=self.base/"source.mp4"
        make_video(source, 320, 180, 2, 30)
        self.add(source,"video")
        session=self.open_item()
        session.select((.6,1.25))
        self.assertEqual(self.view.span(self.view.item(0).data(PATH)),(.6,1.25))
        self.shelf.insert_item(self.view.item(0))
        self.assertAlmostEqual(self.doc.duration,5.)
        placed=self.doc.selected()[0]
        self.assertEqual(placed["type"],"video")
        self.assertAlmostEqual(placed["duration"],.65)
        self.assertAlmostEqual(placed["in"],.6)

    def test_press_offset_fine_trim_release_delta_and_double_reset(self):
        from PySide6.QtCore import QPoint, QEvent
        from PySide6.QtGui import QMouseEvent
        session = self.open_item()
        session.select((1., 3.))
        bar = session.preview_view
        view = self.view
        picture = view.picture(QRectF(view.visualItemRect(view.item(0))))
        target = view.viewport()
        left = Qt.MouseButton.LeftButton
        point = QPoint(round(picture.x() + picture.width()/5) - 5, round(picture.center().y()))
        self.assertEqual(view._handle(view.item(0), point)[3], "left")
        from PySide6.QtGui import QHelpEvent
        from PySide6.QtWidgets import QToolTip
        for pos,title in ((point,"入点"),(QPoint(round(picture.x()+picture.width()*.6),point.y()),"出点")):
            app.sendEvent(target,QHelpEvent(QEvent.Type.ToolTip,pos,target.mapToGlobal(pos)))
            self.assertEqual(QToolTip.text(),title+" · 按住 Alt 拖动微调，双击恢复整段")
            QToolTip.hideText()
        QTest.mousePress(target, left, pos=point)
        for dx, modifiers in ((7, Qt.KeyboardModifier.NoModifier), (16, Qt.KeyboardModifier.AltModifier)):
            pos = point + QPoint(dx, 0)
            app.sendEvent(target, QMouseEvent(QEvent.Type.MouseMove, pos.toPointF(),
                          target.mapToGlobal(pos).toPointF(), Qt.MouseButton.NoButton, left, modifiers))
        self.assertEqual(session.bounds, (1., 3.))
        QTest.mouseRelease(target, left, pos=point + QPoint(18, 0))
        step = 5. / picture.width()
        expected = 1. + (7 + 2) * step + 9 * min(.01, step / 4)
        self.assertAlmostEqual(session.bounds[0], expected)
        self.assertEqual(session.bounds[1], 3.)
        self.assertAlmostEqual(session.position, expected)
        self.assertEqual(bar.endpoints, session.bounds)
        point.setX(round(picture.x() + expected / step) - 2)
        QTest.mouseDClick(target, left, pos=point)
        self.assertEqual(session.bounds, (0., 5.))
        self.assertEqual(bar.endpoints, (None, None))
        self.assertFalse(self.doc.undo_stack)

    def test_audio_bin_plus_pauses_the_marked_monitor_without_discarding_it(self):
        source = self.doc.data["clips"][0]["system_audio"]
        self.add(source, "audio")
        self.shelf.layout_mode(False)
        app.processEvents()
        item = self.view.item(0)
        card = self.view.visualItemRect(item)
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=card.center())
        self.assertTrue(until(lambda: self.view.session is not None))
        session = self.view.session
        bar = session.preview_view
        self.assertEqual(session.kind, "audio")
        self.assertIsNone(bar.wave.handle(4, 4))
        self.assertIs(bar.wave.handle(4, bar.wave.height()/2), True)
        session.select((.35, 1.25))
        session.seek(.7)
        session.audition()
        self.assertTrue(session.playing)
        plus = self.view.plus(QRectF(card)).center().toPoint()
        QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=plus)
        self.assertIs(self.view.session, session)
        self.assertFalse(session.playing)
        self.assertAlmostEqual(session.position, .7)
        self.assertEqual(session.bounds, (.35, 1.25))
        placed = self.doc.selected()[0]
        self.assertEqual(placed["type"], "audio")
        self.assertAlmostEqual(placed["in"], .35)
        self.assertAlmostEqual(placed["duration"], .9)

    def test_main_and_overlay_motion_preserve_template_and_marks(self):
        template=self.base/"fixture.dmhtml"
        template.write_text('<meta name="dogsc-duration" content="3"><body>test</body>',encoding="utf8")
        source=self.base/"baked.mp4"
        make_video(source,320,180,3,30)
        effect=dict(path=str(source), html_path=str(template), html_duration=3.,
                    html_size=[320,180], html_name=template.name, x=.5,y=.5,w=1.,h=1.,
                    type="motion",duration=3.)
        with patch("motion.edit_motion",return_value=effect):
            initial=len(self.doc.undo_stack)
            placed=self.w._add_media(template,1.25,"sticker",(.5,1.75))
            self.assertEqual((placed["start"],placed["in"],placed["duration"]),(1.25,.5,1.25))
            self.assertEqual(len(self.doc.undo_stack),initial+1)
            self.assertEqual(placed["source_duration"],3.)
            self.assertEqual(placed["layer"],0)
            self.doc.undo()
            self.assertEqual(self.doc.duration,5.)
            placed=self.w._add_media(template,1.5,"screen",(.25,1.25))
            self.assertEqual((placed["start"],placed["in"],placed["duration"]),(1.5,.25,1.))
            self.assertAlmostEqual(self.doc.duration,6.)
            self.assertNotIn("type",placed)
            self.assertFalse(placed["uses_frame_style"])
            self.assertEqual(placed["html_name"],template.name)
            self.assertEqual(len(self.doc.undo_stack),initial+1)
            self.assertEqual(self.doc.data["assets"].count(str(template)),1)
        self.doc.undo()
        self.assertEqual(self.doc.duration,5.)

    def test_authored_transparent_poster_bounds(self):
        from studio.media_motion import motion_size
        self.assertEqual(motion_size(dict(width=1080,height=1920),960),(540,960))
        self.assertEqual(motion_size(dict(width=1216,height=1216),320),(320,320))
        image=QImage(320,180,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        for y in range(40,54):
            for x in range(130,152):
                image.setPixel(x,y,0xFFFFFFFF)
        detail=poster_detail(image)
        self.assertEqual((detail.width(),detail.height()),(80,46))
        image.fill(0xFFFFFFFF)
        self.assertEqual(poster_detail(image).size(),image.size())

    def test_folder_rename_back_and_recording_filter(self):
        from studio.asset_bin import FOLDER
        shelf,view=self.shelf,self.view
        shelf.choose_type("recording")
        self.assertEqual(view.count(),2)
        self.assertEqual(view.item(1).data(CLASS),"import_recording")
        shelf.layout_mode(False)
        self.assertEqual(view.count(),1)
        shelf.layout_mode(True)
        shelf.choose_type("")
        shelf.create_folder([])
        self.assertEqual(view.count(),2)
        edit=view.editor
        self.assertTrue(edit.isVisible())
        self.assertEqual(edit.height(),24)
        QTest.keyClicks(edit,"Folder")
        QTest.keyClick(edit,Qt.Key.Key_Return)
        self.assertEqual(view.item(0).text(),"Folder")
        folder_id=view.item(0).data(FOLDER)
        self.assertIsNotNone(folder_id)
        self.assertTrue(until(lambda:view.visualItemRect(view.item(1)).top()==56))
        hit=view.visualItemRect(view.item(0)).topLeft()
        hit.setX(hit.x()+50)
        hit.setY(hit.y()+21)
        QTest.mouseClick(view.viewport(),Qt.MouseButton.LeftButton,pos=hit)
        self.assertEqual(shelf.current,folder_id)
        self.assertTrue(shelf.back.isVisible())
        self.assertFalse(view.count())
        shelf.folder_header.rename()
        QTest.keyClicks(shelf.folder_header.edit,"changed")
        QTest.keyClick(shelf.folder_header.edit,Qt.Key.Key_Escape)
        self.assertEqual(shelf.folders[0]["name"],"Folder")
        shelf.back.click()
        self.assertIsNone(shelf.current)
        shelf.create_folder([])
        QTest.keyClick(view.editor,Qt.Key.Key_Escape)
        self.assertEqual(view.count(),3)
        second=view.item(0).data(FOLDER)
        shelf.rename(second,"  folder   ")
        self.assertEqual(view.item(0).text(),"folder 2")
        shelf.rename(second,"FOLDER 2")
        self.assertEqual(view.item(0).text(),"FOLDER 2")
        shelf.rename(second,"  ")
        self.assertEqual(view.item(0).text(),"FOLDER 2")
        shelf.layout_mode(False)
        self.assertTrue(until(lambda:view.visualItemRect(view.item(2)).top()==106))

    def _tiles(self, count):
        tile = QImage(12, 9, QImage.Format.Format_ARGB32)
        paths = []
        for index in range(count):
            tile.fill(0xff123401 + index)
            file = self.base / f"card-{index}.png"
            self.assertTrue(tile.save(str(file)))
            paths.append(str(file.resolve()))
        return paths

    def _import_tiles(self, paths):
        with patch("studio.operations.Progress.run",
                   lambda _, title, work: work(lambda progress: None, lambda: False)):
            self.w._import_files(paths, "import_asset")

    def test_import_from_shared_reveals_first_match_without_favoriting(self):
        first, last = self._tiles(2)
        shelf = self.shelf
        shelf.go(True)
        shelf.choose_type("image")
        shelf.search.setText("not a match")
        old = shelf.store.load()
        self._import_tiles([first, first, last])
        self.assertEqual((shelf.shared, shelf.type_filter, shelf.search.text()), (False, "image", ""))
        self.assertEqual(shelf.targets(), [first])
        self.assertEqual(shelf.store.load(), old)
        self.assertIsNone(self.view.session)
        self.assertEqual(self.doc.data["assets"][-2:], [first, last])
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertEqual(self.doc.data["assets"], self.baseline["assets"])
        self.doc.undo(redo=True)
        shelf.choose_type("audio")
        self._import_tiles([last, first])
        self.assertEqual((shelf.type_filter, shelf.targets()), ("", [last]))
        self.assertEqual(self.doc.data["assets"][-2:], [first, last])
        shelf.choose_type("recording")
        with patch.object(self.w, "invoke") as invoke:
            self.w.import_files("import_asset")
            invoke.assert_called_once_with("import_project")

    def test_drop_on_another_page_imports_only_external_files_and_preserves_programme(self):
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtGui import QDropEvent
        library = self.w.library
        before = deepcopy(self.doc.data["clips"])
        files = self._tiles(2)
        self.w.switch("titles")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in files])
        args = (library.rect().center().toPointF(), Qt.DropAction.CopyAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        class Internal(QDropEvent):
            def source(self):
                return library
        ignored = Internal(*args)
        library.dropEvent(ignored)
        self.assertFalse(ignored.isAccepted())
        drop = QDropEvent(*args)
        with patch("studio.operations.Progress.run",
                   lambda _, title, work: work(lambda progress: None, lambda: False)):
            library.dropEvent(drop)
        self.assertTrue(drop.isAccepted())
        self.assertEqual(library.section, "media")
        self.assertEqual(library.shelf.targets(), files[:1])
        self.assertEqual(self.doc.data["clips"], before)
        self.assertEqual(self.doc.data["assets"][-2:], files)

    def test_grid_range_union_toggle_and_actual_keyboard_target(self):
        paths = self._tiles(6)
        self.shelf.choose_type("image")
        self._import_tiles(paths)
        view = self.view
        self.assertTrue(until(lambda: view.count() == 6 and view.item(5).data(DURATION)))
        flags = Qt.KeyboardModifier
        def click(index, mods=flags.NoModifier):
            item = view.item(index)
            view.scrollToItem(item)
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, mods, view.visualItemRect(item).center())
        click(1)
        click(4, flags.ShiftModifier)
        self.assertCountEqual(self.shelf.targets(), paths[1:5])
        self.assertIsNone(view.session)
        click(5, flags.ControlModifier)
        click(4, flags.ShiftModifier)
        self.assertCountEqual(self.shelf.targets(), paths[4:])
        click(0, flags.ControlModifier)
        click(1, flags.ControlModifier | flags.ShiftModifier)
        self.assertCountEqual(self.shelf.targets(), paths[:2] + paths[4:])
        click(4, flags.ControlModifier)
        click(5, flags.ControlModifier)
        click(1, flags.ControlModifier)
        self.assertEqual(self.shelf.targets(), paths[:1])
        self.assertIsNone(view.session)
        QTest.keyClick(view, Qt.Key.Key_Return)
        self.assertEqual(self.doc.selected()[0]["path"], paths[0])

    def test_folder_menu_and_internal_drop_consume_the_live_selection(self):
        from PySide6.QtGui import QDropEvent
        from PySide6.QtWidgets import QMenu
        from studio.asset_bin import FOLDER
        paths = self._tiles(2)
        shelf, view = self.shelf, self.view
        self._import_tiles(paths)
        shelf.create_folder([])
        QTest.keyClicks(view.editor, "A&B")
        QTest.keyClick(view.editor, Qt.Key.Key_Return)
        self.assertTrue(until(lambda: view.item(0).data(FOLDER) and view.item(3).data(DURATION)))
        folder = view.item(0)
        key = folder.data(FOLDER)
        target = view.visualItemRect(folder).center()
        for index, mods in ((2, Qt.KeyboardModifier.NoModifier), (3, Qt.KeyboardModifier.ControlModifier)):
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, mods, view.visualItemRect(view.item(index)).center())
        self.assertCountEqual(shelf.targets(), paths)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.RightButton, pos=target)
        self.assertCountEqual(shelf.targets(), paths)
        with patch("studio.shelf.menu") as menu:
            shelf.actions(target)
        self.assertIn("将所选素材移到这里", [a[0] for a in menu.call_args.args[1] if a])
        pos = view.visualItemRect(view.item(2)).center()
        QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        with patch("studio.asset_bin.QDrag") as drag:
            view.startDrag(Qt.DropAction.CopyAction)
            mime = drag.return_value.setMimeData.call_args.args[0]
        self.assertEqual([Path(u.toLocalFile()) for u in mime.urls()], [Path(paths[0])])
        class Drop(QDropEvent):
            def source(self):
                return view
        args = (target.toPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier)
        view.dropEvent(Drop(*args))
        QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
        self.assertEqual(shelf.folders[0]["assets"], paths)
        self.assertEqual(shelf.targets(), [])
        shelf.folder(key)
        choices = shelf._organize_actions(paths)[1][1]
        self.assertEqual(choices, [("A&B", None)])
        from studio.theme import _menu_items, MenuLiteral
        self.assertIsInstance(choices[0][0], MenuLiteral)
        destination = QMenu()
        _menu_items(destination, choices)
        self.assertEqual(destination.actions()[0].text(), "A&&B")
        self.assertFalse(destination.actions()[0].isEnabled())
        view.selectAll()
        header = shelf.folder_header
        header.dropEvent(Drop(*args))
        self.assertEqual(shelf.folders[0]["assets"], [])
        def open_more():
            QTest.mouseClick(header.more, Qt.MouseButton.LeftButton)
            self.assertTrue(until(lambda: any(m.isVisible() for m in header.more.findChildren(QMenu))))
            return next(m for m in header.more.findChildren(QMenu) if m.isVisible())
        menu = open_more()
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(menu.actions()[0]).center())
        self.assertTrue(until(header.edit.isVisible))
        QTest.keyClicks(header.edit, "discard")
        QTest.keyClick(header.edit, Qt.Key.Key_Escape)
        self.assertEqual(shelf.folders[0]["name"], "A&B")
        menu = open_more()
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(menu.actions()[-1]).center())
        self.assertTrue(until(lambda: not shelf.folders and shelf.current is None))
        self.assertEqual(self.doc.data["assets"][-2:], paths)

    def test_external_drop_into_folder_retains_real_filename(self):
        from studio.asset_bin import FOLDER
        from studio.dialogs import Progress
        source = self.base / "图层.png"
        image = QImage(30, 21, QImage.Format.Format_ARGB32)
        image.fill(0xff777777)
        self.assertTrue(image.save(str(source)))
        self.shelf.create_folder([])
        QTest.keyClick(self.view.editor, Qt.Key.Key_Return)
        key=self.view.item(0).data(FOLDER)
        self.assertTrue(key)
        def run(_, __, read):
            return read(lambda _value:None,lambda:False)
        with patch.object(Progress,"run",side_effect=run):
            self.view.filesToFolder.emit([str(source)],key)
        self.assertIsNone(self.shelf.drop_destination)
        folder=self.doc.data["asset_folders"][0]
        self.assertEqual(folder["assets"],[str(source.resolve())])
        path=folder["assets"][0]
        item=self.doc.data["asset_info"][path]
        self.assertEqual((item["name"],item["kind"]),(source.name,"image"))
        item["name"]="保存的原始名称.png"
        self.shelf.folder(key)
        self.assertEqual(self.view.item(0).text(),"保存的原始名称")
        self.assertEqual(self.view.item(0).toolTip(),item["name"])
        self.shelf.remove([path])
        self.assertNotIn(path,self.doc.data["asset_info"])
        self.assertEqual(folder["assets"],[])


if __name__=="__main__":
    unittest.main()
