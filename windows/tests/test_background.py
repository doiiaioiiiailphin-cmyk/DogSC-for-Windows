"""Synthetic, isolated preparation and whole-movie reuse. No user media or settings."""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic,sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import av
import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"tests"))
from engine import cache_usage, clear_cache, export_video, ExportCancelled, EngineError
from engine import cache as caching
from studio import background as bg
from test_engine_video import document, make_video
from test_engine_audio import tone


def levels(path):
    with av.open(str(path)) as media:
        return np.mean([np.mean(np.abs(f.to_ndarray())) for f in media.decode(audio=0)])


class PreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory(prefix="dogsc-idle-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        video = make_video(self.root/"图像.mp4",w=160,h=90,fps=8,count=82)
        sound = tone(self.root/"声道.wav",seconds=10.25)
        p = self.project = document(video,sound)
        p["clips"][0]["duration"] = p["duration"] = 10.25
        p["width"],p["height"],p["fps"] = 160,90,8
        p["hardware_encoding"] = False
        p["_cache"] = dict(root=str(self.root/"segments"),limit_gb=.05,project_id="syn",enabled=True)
        self.settings = QSettings(str(self.root/"isolated.ini"),QSettings.Format.IniFormat)
        self.settings.setValue("export/codec","h264")
        # Explicit source-rate fixture. The 82-frame cache tests exercise
        # legacy 8 fps projects independently of the 60 fps product default.
        self.settings.setValue("export/fps",0)
        self.settings.setValue("export/hardware",False)
        self.addCleanup(self.settings.sync)
        self.options = bg._options(self.settings,p)
        self.recording = False
        self.editor = SimpleNamespace(cache_dir=self.root,settings=self.settings,is_closed=False,
            cache_config=lambda:p["_cache"].copy(),render_doc=lambda:deepcopy(p),
            host=SimpleNamespace(busy=False,shell=SimpleNamespace(is_busy=lambda:self.recording)),
            timeline=SimpleNamespace(drag=None),doc=SimpleNamespace(data=p,revision=0),
            monitor=SimpleNamespace(playing=False))
        # Manually tick this isolated fake editor. Automatic work stays disabled for
        # every unrelated offscreen test and every unopened project.
        self.ac = self.enterContext(patch.object(bg,"_on_ac",return_value=True))
        self.enterContext(patch.object(bg,"_IDLE",0.))
        self.controller = bg.BackgroundExport(self.editor)
        self.controller._timer.stop()
        self.addCleanup(self.stop)
        self.mode = self.enterContext(patch.object(bg,"_interactive",return_value=True))

    def stop(self):
        self.controller.close()
        pending = self.controller._future
        if pending and not pending.cancelled():
            try:
                pending.result(timeout=10)
            except (ExportCancelled,bg._Full):
                pass

    def wait_for(self,result):
        end=monotonic()+15
        ctl=self.controller
        while monotonic()<end:
            ctl.advance()
            if ctl.state==result:
                return
            if ctl.state=="failed":
                self.fail(ctl.error)
            sleep(.012)
        self.fail((ctl.state,ctl.progress,ctl.error))

    def warm(self):
        self.controller.refresh()
        self.wait_for("ready")
        self.assertEqual(self.controller.progress,1.)
        return self.controller._ready_path

    def test_short_export_can_be_reused_without_scheduling_an_idle_render(self):
        p,ctl = self.project,self.controller
        p["duration"] = p["clips"][0]["duration"] = 2.
        opts = bg._options(self.settings,p)
        ctl.refresh()
        ctl.advance()
        self.assertEqual(ctl.state,"short")
        self.assertIsNone(ctl._future)
        self.assertIsNone(ctl.movie_writer(p,opts|dict(start=.5),None))
        self.assertIsNone(ctl.movie_writer(p,opts|dict(codec="aac"),None))
        output = self.root/"short.mp4"
        writer = ctl.movie_writer(p,opts,None)
        self.assertIsNotNone(writer)
        export_video(p,output,on_encoded=writer,**opts)
        with patch.object(bg,"_prepare",side_effect=AssertionError("short idle render")):
            ctl.check_export()
            self.wait_for("ready")
            same = self.root/"again.mp4"
            self.assertTrue(ctl.copy_ready(same,p,opts))
            self.assertEqual(same.read_bytes(),output.read_bytes())
            self.assertFalse(same.samefile(ctl._ready_path))
            p["clips"][0]["duration"] = p["duration"] = 1.
            self.editor.doc.revision+=1
            ctl.advance()
            self.assertEqual(ctl.state,"short")
            self.assertFalse(ctl.copy_ready(self.root/"other.mp4",p,opts))

    def test_native_default_parameters(self):
        self.settings.remove("export/fps")
        self.settings.remove("export/codec")
        options = bg._options(self.settings,self.project)
        self.assertEqual((options["codec"],options["fps"]),("h264",60))

    def test_export_draft_and_read_only_coverage(self):
        p = self.project
        p["export_settings"] = dict(codec="hevc",quality="medium",fps=60,side=1080)
        self.assertEqual(bg._options(self.settings,p)["codec"],"hevc")
        self.assertEqual(bg._options(self.settings,p)["fps"],60)
        p["export_settings"] = dict(codec="bad",fps=[1])
        self.assertEqual(bg._options(self.settings,p),self.options)
        self.assertEqual(bg.coverage_ranges(p,self.options),([],False))
        self.assertFalse(Path(p["_cache"]["root"]).exists())
        with self.assertRaises(ExportCancelled):
            bg.coverage(p,self.options,lambda:True)
        movie = self.warm()
        self.assertEqual(bg.coverage_ranges(p,self.options),([(0.,10.25)],True))
        self.assertEqual(bg.coverage(p,self.options),1.)
        self.assertEqual(bg.coverage(p,dict(self.options,codec="hevc")),0.)
        cache = bg.Cache(p)
        profile = bg._profile(p,self.options)
        missing = cache.path(p,profile,profile.block(profile.step))
        with patch.object(bg.Cache,"valid",lambda _,path,**kw:path not in (movie,missing)):
            self.assertEqual(bg.coverage_ranges(p,self.options),([(0.,2.),(4.,10.25)],False))
            self.assertAlmostEqual(bg.coverage(p,self.options),8.25/10.25)

    def test_scheduling_and_deferral(self):
        ctl=self.controller
        ctl.advance()
        self.assertIsNone(ctl._future)
        self.assertFalse((self.root/"segments").exists())
        ctl.refresh()
        self.mode.return_value=False
        ctl.advance()
        self.assertEqual(ctl.state,"disabled")
        self.mode.return_value=True
        self.settings.setValue("cache/background",False)
        ctl.advance()
        self.assertEqual(ctl.state,"disabled")
        self.settings.setValue("cache/background",True)
        self.ac.return_value=False
        ctl.advance()
        self.assertEqual(ctl.state,"battery")
        self.ac.return_value=True
        self.recording=True
        ctl.advance()
        self.assertEqual(ctl.state,"busy")
        self.recording=False
        self.editor.monitor.playing=True
        ctl.advance()
        self.assertEqual(ctl.state,"busy")
        self.editor.monitor.playing=False
        self.editor.doc._gesture=("move",)
        ctl.advance()
        self.assertEqual(ctl.state,"busy")
        self.editor.doc._gesture=None
        self.project["duration"]=9.999
        ctl.advance()
        self.assertEqual(ctl.state,"short")
        self.project["duration"]=10.
        self.project["clips"][0]["camera"]=self.project["clips"][0]["path"]
        self.project["style"]["camera_whitening"]=.5
        ctl.advance()
        self.assertEqual(ctl.state,"beauty")
        self.assertFalse((self.root/"segments").exists())
        self.settings.setValue("export/codec","aac")
        ctl.advance()
        self.assertEqual(ctl.state,"disabled")
        self.assertIsNone(ctl._future)

    def test_remix_reuses_frames_and_copy_is_independent(self):
        source = self.warm()
        target = self.root/"first.mp4"
        ctl = self.controller
        hits,progress = [],[]
        self.assertTrue(ctl.copy_ready(target,self.project,self.options|dict(cache_progress=hits.append),
                                       progress.append,lambda:False))
        self.assertEqual((hits[-1],progress[-1]),(1.,1.))
        self.assertEqual(source.read_bytes(),target.read_bytes())
        self.assertNotEqual(source.stat().st_ino,target.stat().st_ino)
        with av.open(str(target)) as media:
            self.assertEqual(media.streams.video[0].frames,82)
            self.assertEqual(len(media.streams.audio),1)
        self.project["clips"][0]["volume"]=.25
        another = self.root/"second.mp4"
        self.assertFalse(ctl.copy_ready(another,self.project,self.options))
        self.editor.doc.revision += 1
        with patch.object(caching,"_encode_block",side_effect=AssertionError("Unexpected re-render")):
            self.wait_for("ready")
        self.assertNotEqual(ctl._ready_path,source)
        self.assertTrue(ctl.copy_ready(another,self.project,self.options))
        self.assertAlmostEqual(levels(another)/levels(target),.25,delta=.03)
        self.assertGreater(cache_usage(self.project)["export"],source.stat().st_size*2)
        clear_cache(self.project,"project")
        self.assertTrue(target.exists() and another.exists())
        self.assertFalse(ctl.copy_ready(self.root/"stale.mp4",self.project,self.options))
        ctl._check_after=0.
        ctl.advance()
        self.assertFalse(ctl.ready)

    def test_codec_and_hardware_profiles(self):
        self.settings.setValue("export/hardware",True)
        self.project["hardware_encoding"]=True
        for codec in ("av1","hevc"):
            with self.subTest(codec=codec):
                self.settings.setValue("export/codec",codec)
                prepared=self.warm()
                opts=self.options|dict(codec=codec)
                path=self.root/(codec+".mp4")
                self.assertTrue(self.controller.copy_ready(path,self.project,opts))
                self.assertEqual(path.read_bytes(),prepared.read_bytes())
                with av.open(str(path)) as media:
                    stream=media.streams.video[0]
                    self.assertEqual(stream.codec_context.codec.id,av.Codec(codec,"r").id)
                    self.assertEqual(stream.frames,82)
                    self.assertEqual(len(list(media.decode(video=0))),82)

    def test_editor_dialog_exact_options_and_copy(self):
        from PySide6.QtWidgets import QWidget
        from studio import theme
        from studio.dialogs import ExportDialog
        theme.configure(ROOT.parent/"dogsc"/"Resources","zh","light")
        host=QWidget()
        host.background_export=self.controller
        self.settings.setValue("export/directory",str(self.root))
        self.settings.setValue("export/sound",False)
        self.project["title"]="后台合成测试"
        self.project["fps"]=24
        self.settings.setValue("export/fps",24)
        prepared = self.warm()
        dialog = ExportDialog(host,deepcopy(self.project),self.settings)
        try:
            self.assertEqual(dialog.options(),bg._options(self.settings,self.project))
            with patch("engine.export_video",side_effect=AssertionError("Unexpected foreground encoding")):
                dialog.launch()
                deadline=monotonic()+6.
                while dialog.task is not None and monotonic() < deadline:
                    self.app.processEvents()
                    sleep(.01)
            self.assertIsNone(dialog.task)
            self.assertIsNotNone(dialog.out,dialog.feedback.text())
            self.assertEqual(dialog.reuse,1.)
            self.assertEqual(prepared.read_bytes(),dialog.out.read_bytes())
        finally:
            dialog.reject()
            dialog.deleteLater()
            host.deleteLater()
            self.app.processEvents()

    def test_cancelled_while_mixing_and_revise(self):
        original=bg.export_video
        reached=Event()
        resume=Event()
        def intercept(*a,**kw):
            reached.set()
            resume.wait(4.)
            return original(*a,**kw)
        ctl=self.controller
        with patch.object(bg,"export_video",side_effect=intercept):
            ctl.refresh()
            ctl.advance()
            try:
                self.assertTrue(reached.wait(10))
                ctl.advance()
                self.assertEqual(ctl.state,"mixing")
                self.assertFalse(ctl.ready)
                self.assertEqual(ctl.progress,1.)
                self.project["clips"][0]["volume"]=.8
                self.editor.doc.revision+=1
                self.recording=True
                ctl.advance()
                self.assertEqual(ctl.state,"busy")
                self.assertTrue(ctl._job.stop.is_set())
            finally:
                resume.set()
            with self.assertRaises(ExportCancelled):
                ctl._future.result(timeout=5)
        self.assertFalse(list(self.root.rglob(".dogsc-*")))
        self.assertFalse(list(self.root.rglob("0-10250000-*.mp4")))
        self.recording=False
        with patch.object(caching,"_encode_block",side_effect=AssertionError("Lost completed frames")):
            self.wait_for("ready")
        self.assertTrue(ctl.copy_ready(self.root/"updated.mp4",self.project,self.options))

    def test_cache_root_never_taken_from_document(self):
        other = self.root/"other"
        self.project["_cache"]["root"]=str(other)
        self.controller.refresh()
        self.controller.advance()
        self.assertEqual(self.controller.state,"disabled")
        self.assertFalse(other.exists())
        self.assertFalse(self.controller.copy_ready(self.root/"no.mp4",self.project,self.options))

    def test_profile_identity_cancellation_and_corruption(self):
        movie = self.warm()
        target = self.root/"check.mp4"
        copy = self.controller.copy_ready
        for changes in (dict(fps=24),dict(width=162),dict(quality="medium"),dict(codec="hevc"),
                        dict(start=.25),dict(end=10.),dict(codec="aac")):
            self.assertFalse(copy(target,self.project,self.options|changes),changes)
        changed = self.project|dict(hardware_encoding=True)
        self.assertFalse(copy(target,changed,self.options))
        altered = deepcopy(self.project)
        altered["style"]["padding"]=.1
        self.assertFalse(copy(target,altered,self.options))
        interrupted=Event()
        with self.assertRaises(ExportCancelled):
            copy(target,self.project,self.options,lambda _:interrupted.set(),interrupted.is_set)
        self.assertFalse(target.exists())
        target.write_bytes(b"already here")
        with self.assertRaises(EngineError):
            copy(target,self.project,self.options)
        self.assertEqual(target.read_bytes(),b"already here")
        movie.write_bytes(b"truncated")
        self.assertFalse(copy(self.root/"bad.mp4",self.project,self.options))
        self.assertFalse((self.root/"bad.mp4").exists())

    def test_dependency_changed_during_copy(self):
        self.warm()
        target=self.root/"edited.mp4"
        sound=Path(self.project["clips"][0]["system_audio"])
        def touch(_):
            stat=sound.stat()
            os.utime(sound,ns=(stat.st_atime_ns,stat.st_mtime_ns+10_000_000))
        self.assertFalse(self.controller.copy_ready(target,self.project,self.options,touch))
        self.assertFalse(target.exists())
        self.assertFalse(self.controller.copy_ready(target,self.project,self.options))

    def test_cancelled_preparation_feeds_foreground_export(self):
        old=caching._encode_block
        job=bg._Task()
        def interrupt(temp,renderer,profile,part,progress,cancel):
            if part.first:
                job.stop.set()
            return old(temp,renderer,profile,part,progress,cancel)
        with patch.object(caching,"_encode_block",side_effect=interrupt),self.assertRaises(ExportCancelled):
            bg._prepare(job,self.project,self.options)
        self.assertEqual(len(list(self.root.rglob("*.mp4"))),2)
        self.assertFalse(list(self.root.rglob("*.part.mp4")))
        reuse=[]
        export_video(self.project,self.root/"foreground.mp4",**self.options,cache_progress=reuse.append)
        self.assertAlmostEqual(reuse[-1],16/82)

    def test_foreground_export_closes_inflight_prefix_and_reuses_exact_frames(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        old = caching._encode_block
        job = self.controller._job = bg._Task()
        ready = Event()
        def handoff(temp, renderer, profile, part, progress, cancel):
            def after_frame(n):
                pending = progress(n)
                if n == 5:
                    ready.set()
                    self.assertTrue(job.checkpoint.wait(5))
                    return True
                return pending
            return old(temp, renderer, profile, part, after_frame, cancel)
        with patch.object(caching, "_encode_block", side_effect=handoff), ThreadPoolExecutor(1) as pool:
            task = self.controller._future = pool.submit(bg._prepare, job, self.project, self.options)
            self.assertTrue(ready.wait(5))
            finish = self.controller.take_open_section()
            self.controller.pause()
            self.assertIsNotNone(finish)
            finish(None)
            with self.assertRaises(ExportCancelled):
                task.result()
        self.assertEqual(bg.coverage_ranges(self.project, self.options), ([(0., 5/8)], False))
        reuse = []
        export_video(self.project, self.root/"handoff.mp4", **self.options, cache_progress=reuse.append)
        self.assertAlmostEqual(reuse[-1], 5/82)
        self.assertEqual(bg.coverage(self.project, self.options), 1.)
        with av.open(str(self.root/"handoff.mp4")) as media:
            self.assertEqual(len(list(media.decode(video=0))), 82)

    def test_picture_fingerprint_ignores_neutral_clock_edits_but_not_rotation(self):
        p, clip = self.project, self.project["clips"][0]
        profile = bg._profile(p, self.options)
        cache = bg.Cache(p)
        clip["sync"] = {"camera":{"sourceEndTime":10.25}}
        def keys():
            return (cache.path(p, profile, profile.block(0)), bg._movie(p, profile))
        original = keys()
        clip["sync"]["camera"].update(syncAnchorsRelativeToClock=True, syncAnchors=[dict(sourceTime=2., offset=0.)])
        self.assertEqual(keys(), original)
        self.assertEqual(len(clip["sync"]["camera"]["syncAnchors"]), 1)
        clip["media_rotation"] = 90.
        self.assertTrue(all(a != b for a,b in zip(keys(), original)))

    def test_partial_beauty_defers_only_camera_frames_and_tail(self):
        p = self.project
        first = p["clips"][0]
        second = deepcopy(first)
        first.update(duration=3., camera=first["path"])
        first["style"] = dict(camera_visible=True, camera_beauty=.5)
        second.update(id="next", start=3., duration=7.25, camera=first["path"], **{"in":3.})
        p["clips"].append(second)
        profile = bg._profile(p, self.options)
        self.assertEqual(bg.beauty_sections(p, profile), [(0,27)])
        job = bg._Task()
        with self.assertRaises(bg._Partial):
            bg._prepare(job, p, self.options)
        self.assertAlmostEqual(job.committed, 55/82)
        self.assertEqual(bg.coverage_ranges(p, self.options), ([(27/8, 10.25)], False))

    def test_no_background_when_quota_exhausted(self):
        self.project["_cache"]["limit_gb"]=1e-8
        self.controller.refresh()
        self.wait_for("full")
        self.assertFalse(list((self.root/"segments").rglob("*.mp4")))
        self.assertFalse(self.controller.ready)
        self.controller.disarm()
        self.controller.advance()
        self.assertIsNone(self.controller._future)


if __name__=="__main__":
    unittest.main()

