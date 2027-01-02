"""EditorClipShelf against project fixtures, never the user's project or devices."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np
from PySide6.QtCore import Qt, QPoint, QEvent
from PySide6.QtGui import QMouseEvent
from PySide6.QtMultimedia import QAudioOutput
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton

from test_studio import Host, app, project, until
from studio import storage
from studio.asset_bin import AssetStore
from studio.audio_inspector import SourceName, defaults
from studio.sound_library import CUES, adjusted, envelope, peaks, score_for
from studio.title_library import TitleTile, _preview_table, native_art


class SourceAnalysis(unittest.TestCase):
    def test_preserve_channel_peaks_and_noise_gate(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "impulse.wav"
            samples = np.zeros((48000, 2), np.int16)
            samples[24000, 1] = -32768
            samples[7200, 0] = 100
            with wave.open(str(source), "wb") as wav:
                wav.setsampwidth(2)
                wav.setframerate(48000)
                wav.setnchannels(2)
                wav.writeframes(samples.tobytes())
            levels = envelope(source, 1., lambda: False)
            self.assertEqual(len(levels), 200)
            self.assertEqual(np.count_nonzero(levels), 1)
            self.assertEqual(levels[100], 1.)
            self.assertEqual(peaks(levels, 27).max(), 1.)
            self.assertIsNone(envelope(source, 1., lambda: True))

    def test_native_trim_minimum_fine_mode_and_presets(self):
        self.assertEqual(adjusted((0., 12.), True, 256., 256., 12.), (11.95, 12.))
        self.assertEqual(adjusted((0., 12.), False, -256., 256., 12.), (0., .05))
        mark = adjusted((0., 48.), True, 20, 256, 48.)
        self.assertAlmostEqual(adjusted(mark, True, 5, 256, 48., True)[0] - mark[0], .05)
        self.assertEqual(defaults("effect", 2.), (.9, 0., 0.))
        self.assertEqual(defaults("music", 12.), (.4, .8, 1.5))
        self.assertEqual(defaults("voiceover", 2.), (.9, .015, .04))

    def test_original_art_digests(self):
        table = _preview_table()
        root = Path(__file__).resolve().parents[1] / "studio" / "title_assets"
        for theme in ("zh-light", "zh-dark", "en-light", "en-dark"):
            for face in ("bold", "spaced", "serif", "chapter"):
                for scale in (1, 2):
                    widths = table[f"{theme}-{face}-{scale}"]
                    for width in (74, 142, 143, 220):
                        digest = widths[str(width)]
                        filename = digest + ".png"
                        self.assertEqual(sha256((root / filename).read_bytes()).hexdigest(), digest)
                        image = native_art(filename)
                        self.assertEqual((image.width(), image.height()), (width * scale, 54 * scale))
                        self.assertTrue(image.hasAlphaChannel())


class ShelfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.recording = project(cls.base)
        cls.source = storage.capture_project(cls.recording, [], False)
        cls.host = Host(app, cls.base / "prefs", cls.base / "clips")
        for name, value in {"recorder/introduced": True, "recorder/show_guide": False,
                            "edit/autosave": False, "ui/theme": "light", "ui/language": "zh",
                            "cache/enabled": False}.items():
            cls.host.settings.setValue(name, value)
        cls.host.start(cls.source)
        cls.editor = cls.host.editor
        cls.editor.monitor.output.setMuted(True)
        cls.editor.resize(1360, 840)
        cls.baseline = deepcopy(cls.editor.doc.data)

    @classmethod
    def tearDownClass(cls):
        cls.editor._force = True
        cls.host.quit_app()
        QTest.qWait(300)
        cls.temp.cleanup()

    def setUp(self):
        self.w = self.editor
        self.w.monitor.pause()
        self.w.timeline._all_layers = False
        self.w.timeline.folded.clear()
        self.w.switch("media")
        self.w.library.spans.clear()
        self.doc = self.w.doc
        self.doc.data = deepcopy(self.baseline)
        self.doc.mark_saved()
        self.doc.undo_stack.clear()
        self.doc.redo_stack.clear()
        self.doc.choose()
        self.w.monitor.seek(0.)
        self.w.changed_selection()
        app.processEvents()

    def open_sound(self):
        self.w.switch("music")
        sounds = self.w.library.sounds
        self.assertTrue(until(lambda: not sounds.pending))
        self.assertEqual(len([t for t in sounds.tiles.values() if t not in sounds.favorites]), 4)
        tiles = [sounds.tiles[str(cue.path(self.w.resources).resolve())] for cue in CUES]
        self.assertTrue(all(len(tile.wave.samples) == 200 for tile in tiles))
        return sounds, tiles

    def test_score_registration_undo_lanes_and_locks(self):
        shelf, tiles = self.open_sound()
        self.assertEqual(shelf.body.itemAt(0).widget().text(), "配乐")
        preview = tiles[0]
        self.assertIsNone(score_for(self.base / "Drift.m4a", self.w.resources))
        self.assertIs(score_for(preview.path, self.w.resources), CUES[0])
        preview.select((3., 7.))
        shelf.insert(preview)
        effect = self.doc.selected()[0]
        self.assertEqual((effect["in"], effect["duration"], effect["audio_kind"]), (3., 4., "music"))
        self.assertEqual((effect["volume"], effect["fade_in"], effect["fade_out"], effect["duck"]),
                         (.4, .8, 4/3, True))
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertNotIn(preview.path, self.doc.data["assets"])
        self.assertIsNone(self.doc.lookup(effect["id"]))
        self.doc.undo(True)
        for tile in tiles[2:]:
            shelf.insert(tile)
        audio = [e for e in self.doc.data["effects"] if e["type"] == "audio"]
        self.assertEqual([e["lane"] for e in audio], [0, 1, 2])
        self.assertEqual([e["volume"] for e in audio], [.4, .9, .9])
        self.assertFalse(audio[-1]["duck"])
        self.assertEqual(len(self.w.library.clips.rows), 3)
        self.doc.data["locks"].append("sound")
        before = deepcopy(self.doc.data)
        with self.assertRaises(ValueError):
            self.w._add_media(Path(tiles[2].path), 0, "music", None)
        self.assertEqual(before, self.doc.data)

    def test_bundled_packet_boundaries_and_source_display(self):
        import av
        shelf, tiles = self.open_sound()
        for tile in tiles:
            with av.open(tile.path, options={"protocol_whitelist": "file,crypto,data"}) as source:
                audio = source.streams.audio[0]
                first = last = None
                for packet in source.demux(audio):
                    if packet.pts is None:
                        continue
                    if first is None:
                        first = packet
                    last = packet
                self.assertEqual(first.pts, -1024)
                self.assertEqual(last.pts + last.duration, audio.duration)
                self.assertEqual(last.duration, 192 if tile.duration > 2 else 136)
                self.assertEqual(tile.duration, float(audio.duration * audio.time_base))
                self.assertAlmostEqual(tile.display_duration, tile.duration - 1024 / 44100)
        self.assertEqual(tiles[0].display_time(tiles[0].duration), "00:47.97")
        self.assertEqual(tiles[0].display_time(48 * 52 / 256), "00:09.74")
        shelf.insert(tiles[-1])
        selected = self.doc.selected()[0]
        self.assertEqual((selected["duration"], selected["source_duration"]), (2., 2.))

    def test_shelf_uses_project_names_sources_and_original_revision_title(self):
        from studio.media_catalog import clip_name
        from studio.storage import PRIMARY
        data = dict(asset_info={"copy.png":{"name":"贴图.终稿.png"},
                                "scene.dmhtml":{"name":"转场.demo.dmhtml"}},
                    recordings=[dict(id="source",name="访谈")])
        revision = ".motion-4558efc1-5cdd-4ba8-afc1-33501cab92b6.dmhtml"
        cases = (
            (dict(type="image",path="copy.png",name="copy"), "贴图.终稿"),
            (dict(type="video",recording_id="source"), "访谈"),
            (dict(type="video",recording_id=PRIMARY), "本项目录制"),
            (dict(type="video",recording_id="source",is_freeze=True), "定格"),
            (dict(type="motion",html_path="scene.dmhtml",path="preview.mov"), "转场.demo"),
            (dict(type="motion",html_path=revision,path="preview.mov"), "动效"),
            (dict(type="audio",video_origin=dict(microphone=True)), "麦克风"),
            (dict(type="audio",video_origin=dict(microphone=False)), "视频原声"),
            (dict(type="audio",kind="voiceover",path=revision[8:-7]+".m4a"), "旁白"),
        )
        for item, name in cases:
            with self.subTest(name=name):
                self.assertEqual(clip_name(data,item), name)
        shelf, tiles = self.open_sound()
        shelf.insert(tiles[2])
        clip = self.doc.selected()[0]
        saved = self.doc.data["asset_info"][clip["path"]]
        with self.doc.edit("test"):
            saved["name"] = "拟音.一.m4a"
        self.w.inspector.refresh()
        self.assertEqual(self.w.library.clips.rows[clip["id"]].title,"拟音.一")
        from studio.audio_inspector import SourceName
        visible = lambda: [s for s in self.w.inspector.content.findChildren(SourceName) if s.isVisible()]
        self.assertTrue(until(lambda: len(visible()) == 1))
        source = visible()[0]
        self.assertEqual(source.accessibleName(),"拟音.一")

    def test_indicator_range_and_return_leave_programme_intact(self):
        shelf, tiles = self.open_sound()
        t = tiles[0]
        current = self.doc.revision, self.doc.position
        player, preview = self.w.monitor.player, self.w.monitor.preview
        shelf.preview(t)
        view = shelf.preview_view
        self.assertTrue(view.isVisible())
        self.assertFalse(shelf.player.isPlaying())
        view.seek(2.)
        QTest.keyClick(view, Qt.Key.Key_I)
        view.seek(8.)
        QTest.keyClick(view, Qt.Key.Key_O)
        self.assertEqual(t.span(t.path), (2., 8.))
        self.assertTrue(view.clear.isVisible())
        view.seek(1.)
        self.assertEqual(t.listening, (2., 8.))
        self.assertEqual(t.span(t.path), (2., 8.))
        QTest.keyClick(view, Qt.Key.Key_Escape)
        self.assertIsNone(shelf.preview_view)
        self.assertEqual((self.doc.revision, self.doc.position), current)
        self.assertIs(self.w.monitor.player, player)
        self.assertIs(self.w.monitor.preview, preview)
        self.assertTrue(self.w.monitor.canvas.isVisible())
        self.w.switch("titles")
        self.w.switch("music")
        tile = self.w.library.sounds.tiles[t.path]
        self.assertEqual(tile.span(t.path), (2., 8.))

    def test_sound_monitor_live_marks_and_pending_scrub(self):
        shelf, tiles = self.open_sound()
        tile = tiles[0]
        shelf.preview(tile)
        view = shelf.preview_view
        with patch.object(shelf, "player") as player:
            player.isPlaying.return_value = True
            shelf.current, tile.playing = tile, True
            shelf._seeking = 0
            view.seek(2.)
            player.setPosition.assert_not_called()
            self.assertEqual(shelf._seeking, 2000)
            shelf._seeking = None
            view.mark(True)
            player.pause.assert_not_called()
            player.setPosition.assert_not_called()
            view.loop.setChecked(True)
            view.seek(4.)
            view.mark(False)
            self.assertEqual(tile.position, 2.)
            player.pause.assert_not_called()
            player.setPosition.assert_called_with(2000)
            view.loop.setChecked(False)
            view.seek(3.)
            view.mark(False)
            player.pause.assert_called_once()
            self.assertEqual(tile.position, 2.)
            self.assertEqual(tile.bounds, (2., 3.))
            view.dismiss()

    def test_wave_grips_preserve_skim_until_drag(self):
        _, tiles = self.open_sound()
        tile = tiles[0]
        wave = tile.wave
        def move(x):
            point = QPoint(x, 14)
            app.sendEvent(wave, QMouseEvent(
                QEvent.Type.MouseMove, point.toPointF(), wave.mapToGlobal(point).toPointF(),
                Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        move(4)
        self.assertIsNone(tile.hint)
        move(60)
        self.assertAlmostEqual(tile.hint, wave.at(60))
        for x in (4, wave.width() - 5):
            move(x)
            self.assertAlmostEqual(tile.hint, wave.at(60))
        move(100)
        self.assertAlmostEqual(tile.hint, wave.at(100))
        app.sendEvent(wave, QEvent(QEvent.Type.Leave))
        self.assertIsNone(tile.hint)

    def test_trim_handles_double_click_and_alt(self):
        shelf, tiles = self.open_sound()
        first = tiles[0]
        wave = first.wave
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(wave, left, pos=QPoint(2, 10))
        for x, modifiers in ((17, Qt.KeyboardModifier.NoModifier), (24, Qt.KeyboardModifier.AltModifier)):
            point = QPoint(x, 10)
            app.sendEvent(wave, QMouseEvent(QEvent.Type.MouseMove, point.toPointF(),
                          wave.mapToGlobal(point).toPointF(), Qt.MouseButton.NoButton, left, modifiers))
        QTest.mouseRelease(wave, left, pos=QPoint(24, 10))
        span = first.span(first.path)
        self.assertAlmostEqual(span[0], 15 * first.duration / wave.span + .07, places=5)
        QTest.mouseDClick(wave, left, pos=QPoint(round(wave.offset(span[0])) - 2, 10))
        self.assertIsNone(first.span(first.path))

    def test_insert_wash_reverses_and_drag_outside_does_not_add(self):
        _, tiles = self.open_sound()
        tile = tiles[2]
        left = Qt.MouseButton.LeftButton
        button = tile.insert
        origin = button.geometry()
        self.assertEqual((origin.y(), origin.width(), origin.height()), (11, 23, 23))
        state = tile.insert_surface.states
        before = self.doc.revision
        motion = app.property("dogsc.reducedMotion")
        try:
            for reduced in (False, True):
                app.setProperty("dogsc.reducedMotion", reduced)
                tile.hovered = True
                tile.sync()
                if reduced:
                    self.assertEqual(state.accent.value("cue"), 1.)
                else:
                    self.assertTrue(until(lambda: state.accent.value("cue") > 0))
                QTest.mousePress(button, left)
                self.assertEqual(state.press.active, ("cue", "plus"))
                self.assertEqual(button.geometry(), origin)
                QTest.mouseMove(button, QPoint(-4, 9))
                QTest.mouseRelease(button, left, pos=QPoint(-4, 9))
                self.assertEqual(before, self.doc.revision)
                self.assertIsNone(state.press.active)
                tile.hovered = False
                tile.sync()
                self.assertTrue(until(lambda: state.accent.value("cue") == 0.))
        finally:
            app.setProperty("dogsc.reducedMotion", motion)

    def test_clip_kind_and_ducking(self):
        shelf, tiles = self.open_sound()
        shelf.insert(tiles[0])
        clip = self.doc.selected()[0]
        panel = self.w.inspector
        self.assertEqual(panel.inputs["volume"].maximum(), 100)
        self.assertEqual(panel.inputs["fade_out"].maximum(), 5000)
        self.assertTrue(panel.inputs["duck"].isChecked())
        panel.inputs["audio_kind"].findChildren(QAbstractButton)[1].click()
        self.assertTrue(until(lambda: "duck" not in panel.inputs))
        self.assertEqual(clip["audio_kind"], "voiceover")
        self.assertFalse(clip["duck"])
        panel.inputs["audio_kind"].findChildren(QAbstractButton)[2].click()
        self.assertTrue(until(lambda: "duck" in panel.inputs))
        self.assertEqual(clip["audio_kind"], "effect")
        panel.inputs["muted"].click()
        self.assertTrue(clip["muted"])
        self.assertEqual(clip["volume"], .4)

    def test_audio_filename_keeps_both_ends_and_full_row_removes_undoably(self):
        shelf, tiles = self.open_sound()
        shelf.insert(tiles[2])
        clip = self.doc.selected()[0]
        panel = self.w.inspector
        buttons = lambda: [b for b in panel.content.findChildren(QAbstractButton) if b.isVisible()]
        self.assertTrue(until(lambda: any(b.text() == "删除音频" for b in buttons())))
        remove = next(b for b in buttons() if b.text() == "删除音频")
        self.assertEqual(remove.width(), panel.inputs["audio_kind"].width())
        key = clip["id"]
        QTest.mouseClick(remove, Qt.MouseButton.LeftButton, pos=QPoint(5, 15))
        self.assertTrue(until(lambda: self.doc.lookup(key) is None))
        self.doc.undo()
        self.assertEqual(self.doc.lookup(key)["path"], clip["path"])
        name = "回放测试音频" * 8 + ".m4a"
        source = SourceName(name)
        source.resize(138, 14)
        source.show()
        try:
            app.processEvents()
            self.assertTrue(source.text().startswith("回放"))
            self.assertIn("…", source.text())
            self.assertTrue(source.text().endswith(".m4a"))
            self.assertEqual(source.accessibleName(), name)
            source.resize(source.sizeHint())
            app.processEvents()
            self.assertEqual(source.text(), name)
        finally:
            source.close()

    def test_titles_creation_seek_and_scene_folders(self):
        from studio.title_shelf import MINE,SceneTile
        from studio.title_design import FOLDERS
        self.w.switch("titles")
        app.processEvents()
        cards = [tile for tile in self.w.library.findChildren(TitleTile) if tile.isVisible()]
        self.assertEqual(len(cards), 4)
        for tile in cards:
            tile.click()
            selected = self.doc.selected()[0]
            self.assertEqual(selected["face"], tile.face)
            self.assertAlmostEqual(self.doc.position, selected["start"] + .29)
            self.assertEqual(selected["w"], .34 if tile.face == "chapter" else .43)
        timeline = self.w.timeline
        self.assertTrue(timeline._all_layers)
        self.assertEqual(sum(r.key=="text" for r in timeline._layout_rows()),4)
        timeline._toggle_folded("layers")
        self.assertFalse(timeline._all_layers)
        self.assertTrue(any(r.group=="layers" and r.collapsed for r in timeline._layout_rows()))
        timeline._toggle_folded("layers")
        self.assertTrue(any(r.more==1 for r in timeline._layout_rows()))
        timeline._toggle_folded("layers")
        shelf=self.w.library.title_shelf
        self.assertEqual(list(shelf.sections),[MINE,*FOLDERS])
        self.assertIsNone(shelf.active)
        view=shelf.view
        for folder,keys in FOLDERS.items():
            head,wrap,slot=shelf.sections[folder]
            head.click()
            self.assertTrue(until(lambda:not shelf.changes and shelf.active==folder))
            self.assertEqual([t.scene for t in wrap.findChildren(SceneTile)],keys)
            self.assertTrue(all(t.spec()=={"title_scene_id":t.scene} for t in wrap.findChildren(SceneTile)))
            self.assertTrue(all(not w.height() for _,w,_ in shelf.sections.values() if w is not wrap))
            self.assertTrue(until(lambda:view.verticalScrollBar().maximum()>0))
            self.assertGreaterEqual(wrap.height(),wrap.findChild(SceneTile).height())
        head.click()
        self.assertTrue(until(lambda:not shelf.changes and not shelf.active))
        self.assertEqual(wrap.height(),0)
        shelf.sections[MINE][0].click()
        self.assertTrue(until(lambda:not shelf.changes and shelf.save_selection.isVisible()))
        self.doc.choose()
        shelf.sync()
        self.assertFalse(shelf.save_selection.isVisible())
        self.assertEqual(len(self.doc.undo_stack),4)

    def test_shelf_reveals_only_related_hidden_tracks_and_preserves_undo(self):
        self.doc.data["hidden"] = ["text", "sticker", "motion", "subtitle", "sound", "voiceover", "music"]
        self.w.timeline.folded.update(("layers","audio"))
        self.w.switch("titles")
        self.w.library.findChild(TitleTile).click()
        self.assertNotIn("text", self.doc.data["hidden"])
        self.assertTrue({"sticker","motion","subtitle"} <= set(self.doc.data["hidden"]))
        self.assertEqual(self.w.timeline.folded, {"audio"})
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertIn("text", self.doc.data["hidden"])
        shelf, tiles = self.open_sound()
        shelf.insert(tiles[2])
        self.assertEqual(self.w.timeline.folded, set())
        self.assertEqual(set(self.doc.data["hidden"]), {"text", "sticker", "motion", "subtitle"})
        self.assertEqual(len(self.doc.undo_stack), 1)
        self.doc.undo()
        self.assertIn("sound", self.doc.data["hidden"])

    def test_unfavorite_preserves_source_and_stops_muted_synthetic_audio(self):
        store = AssetStore(self.host.data / "Library")
        audio = str(self.recording.system_audio)
        path = store.add([audio])[0]
        shelf, _ = self.open_sound()
        tile = shelf.tiles[path]
        self.assertIn(tile, shelf.favorites)
        shelf.output = QAudioOutput(shelf)
        shelf.output.setMuted(True)
        shelf.player.setAudioOutput(shelf.output)
        tile.select((.4, 1.5))
        shelf.audition(tile, 2.)
        self.assertTrue(until(lambda: shelf.player.position() >= 1900))
        self.assertEqual(tile.listening, (0., tile.duration))
        self.assertEqual(tile.span(tile.path), (.4, 1.5))
        shelf.pause(tile)
        self.assertFalse(shelf.player.isPlaying())
        # Simulate a volume on which Explorer cannot recycle the managed copy.
        with patch("studio.library_recycle.recycle",return_value=None):
            shelf.unfavorite(tile)
        self.assertNotIn(path, store.load()["assets"])
        self.assertTrue(Path(path).is_file())
        self.assertTrue(Path(audio).is_file())
        self.assertIsNone(shelf.current)


if __name__ == "__main__":
    unittest.main()

