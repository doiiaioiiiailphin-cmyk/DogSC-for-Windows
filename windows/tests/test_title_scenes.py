"""Run with --render to include isolated Chromium and actual MOV/MP4 output."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE","1")
RENDER="--render" in sys.argv or os.getenv("DOGSC_TEST_MOTION")=="1"
if "--render" in sys.argv:
    sys.argv.remove("--render")

from PySide6.QtCore import QPointF, QSizeF
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from motion import MotionDocument
from studio import title_design as art, title_templates as tmpl, title_scenes as scenes
from studio.document import Document, new_project, new_clip, update_title_span
from studio.title_capture import can_capture, capture
from studio.title_stage import dragged, preview
from tools.title_catalog import generate

RESOURCES=ROOT.parent/"dogsc"/"Resources"


class TitleTemplates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def test_long_template_hover_samples_the_current_clock(self):
        from unittest.mock import patch
        from studio.title_shelf import TitleShelf
        draft=art.template("opening")
        draft["motions"][0]["clip"]["timing"]["duration"]=45.
        shelf=SimpleNamespace(catalog=SimpleNamespace(load=lambda _:draft),resources=RESOURCES,cache=self.root)
        clock=[0.]
        def advance(dt):
            clock[0]+=dt
        frames=[]
        with patch("studio.title_shelf.time",SimpleNamespace(monotonic=lambda:clock[0],sleep=advance)), \
             patch("studio.title_stage.preview",lambda template,res,cache,times,*args:times):
            TitleShelf.play_template(shelf,{},frames,lambda:len(frames)==145)
        self.assertAlmostEqual(frames[120],5.)
        self.assertAlmostEqual(frames[-1],6.)
        self.assertAlmostEqual(frames[1]-frames[0],1/24)

    def test_official_catalog_assets_and_all_designs_roundtrip(self):
        from studio.title_shelf import _bundled
        self.assertEqual(generate(),dict(scenes=art.SCENES,folders=art.FOLDERS))
        root=art.scene_root(RESOURCES)
        for key in (*art.SCENES,None):
            with self.subTest(key=key):
                draft=art.template(key)
                header,blob=tmpl.encode(draft)
                self.assertEqual(tmpl.decode(blob),(header,draft))
                self.assertTrue(header["singleDesign"])
                self.assertFalse(header["scripts"])
                part=draft["motions"][0]
                c=part["clip"]
                page=art.page(RESOURCES,part["design"],tmpl.duration(draft),not part["primary"],{})
                doc=MotionDocument.parse(page)
                self.assertEqual(doc.fields,art.fields(part["design"]))
                self.assertEqual(art.read_design(page,c["titleSceneID"]),part["design"])
                self.assertEqual(doc.duration,header["duration"])
                self.assertIn((root/"Drawing/Playback.js").read_text("utf8"),page)
                if key:
                    self.assertTrue((root/"Previews"/(key+".mp4")).is_file())
                    self.assertFalse(_bundled(key).isNull())
                    self.assertTrue((root/"Sounds"/(key+".m4a")).is_file())
                    self.assertEqual(header["primary"],not art.SCENES[key]["overlay"])
                    self.assertEqual(bool(c["soundtrack"].get("isMuted")),key=="blackout")

    def test_no_embedded_local_paths_html_or_undigested_assets(self):
        t=art.template()
        d=t["motions"][0]["design"]
        d["layers"][0]["text"]='</script><img src="https://example.invalid/">'
        file=self.root/"local-file.png"
        image=QImage(9,7,QImage.Format.Format_RGBA8888)
        image.fill(0xffff1100)
        self.assertTrue(image.save(str(file)))
        d["layers"].append(dict(art.layer("image"),asset=art.picture(t,file)))
        page=art.page(RESOURCES,d,3.,True,t["files"])
        self.assertNotIn(d["layers"][0]["text"],page)
        self.assertNotIn(str(file),page)
        restored=art.template()
        self.assertEqual(art.read_design(page,"studio",restored),d)
        self.assertEqual(restored["files"],t["files"])
        _,blob=tmpl.encode(t)
        with self.assertRaises(ValueError):
            tmpl.decode(blob[:-1]+b" ")
        with self.assertRaises(ValueError):
            tmpl.decode(blob.replace(b'"scripts":false',b'"scripts":true'))
        key=d["layers"][1]["asset"]
        t["files"]["../x.png"]=t["files"].pop(key)
        d["layers"][1]["asset"]="../x.png"
        with self.assertRaises(ValueError):
            tmpl.encode(t)
        for value in ({},{"string":{"_0":42}},{"invalid":{"_0":"abc"}}):
            with self.assertRaises(ValueError):
                art.unpack({"bad":value})

    def test_agent_templates_are_immutable_until_an_explicit_place(self):
        editor=SimpleNamespace(host=SimpleNamespace(data=self.root))
        def command(operation,**params):
            return scenes.title_command(editor,"title_"+operation,params)
        self.assertEqual(command("list")["total"],32)
        self.assertEqual(command("list",mine=True)["titles"],[])
        result=command("create",baseID="opening",name="山景",fields={"片名":"山景"},duration=4.7)
        self.assertFalse(result["placed"])
        row=command("read",id=result["id"],digest=result["digest"])
        self.assertEqual(row["fields"]["片名"],"山景")
        self.assertEqual(row["duration"],4.7)
        self.assertEqual(row["sound"],"opening")
        with self.assertRaises(ValueError):
            command("read",id=result["id"],digest="0"*64)
        with self.assertRaises(ValueError):
            command("create",name="x",baseID="opening",duration=.1)
        library=tmpl.Library(self.root)
        draft=library.load(result)
        draft["name"]="updated"
        newer=library.save(draft,result)
        self.assertNotEqual(newer["digest"],result["digest"])
        with self.assertRaises(ValueError):
            library.save(draft,result)
        self.assertEqual(command("list",mine=True)["total"],1)

    def test_sticker_only_capture_restores_relative_timing_and_content(self):
        item=dict(id=art.identifier(),type="text",face="chapter",text="DogSC",start=1.5,duration=1.,w=.34)
        self.assertTrue(can_capture([item]))
        self.assertFalse(can_capture([{"type":"audio"}]))
        self.assertFalse(can_capture([item,{"type":"audio","video_origin":{"id":"other"}}]))
        doc=new_project("test",[new_clip("none",5.)],320,180,12)
        t=capture(doc,[item],RESOURCES,self.root)
        self.assertEqual(t["stickers"][0]["timing"],dict(startTime=0.,duration=1.))
        self.assertEqual(tmpl.decode(tmpl.encode(t)[1])[1],t)
        parts=scenes.prepare(doc,RESOURCES,self.root,t,2.)
        self.assertEqual(parts[0][0]["text"],"DogSC")
        self.assertEqual(parts[0][0]["type"],"text")
        frames=preview(t,RESOURCES,self.root,[.5,1.1],320,180,lambda:False)
        self.assertNotEqual(frames[0],frames[1])
        t["stickers"][0]["rotationDegrees"]=45
        rotated=preview(t,RESOURCES,self.root,[.5],320,180,lambda:False)
        self.assertNotEqual(frames[0],rotated[0])

    def test_rotated_layer_keeps_opposite_corner_and_limits(self):
        original=dict(art.layer("box"),angle=90.)
        changed=dragged(original,QPointF(-10.,20.),QSizeF(200.,100.),(1,1))
        self.assertAlmostEqual(changed["width"],original["width"]+.1)
        self.assertAlmostEqual(changed["height"],original["height"]+.1)
        self.assertAlmostEqual(changed["x"],.475)
        self.assertAlmostEqual(changed["y"],.6)
        shifted=dragged(original,QPointF(300.,-400.),QSizeF(200.,100.))
        self.assertEqual((shifted["x"],shifted["y"]),(1.,0.))

    def test_bundled_proxy_preserves_alpha_clock_and_editable_fields(self):
        import av
        import math
        from unittest.mock import patch
        project=dict(width=1920,height=1080,fps=60.)
        for key,spec in art.SCENES.items():
            t=art.template(key)
            movie=scenes._bundled_preview(t,RESOURCES)
            if key in ("chapter","rewind","ending"):
                self.assertIsNone(movie)
                continue
            self.assertIsNotNone(movie,key)
            with patch("motion.render.render_motion",side_effect=AssertionError("full bake")), \
                 patch("motion.render.preview_motion",side_effect=AssertionError("poster bake")):
                parts=scenes.prepare(project,RESOURCES,self.root,t,0.,personal=False,draft=True,proxy=movie)
            item,primary,_=parts[0]
            self.assertEqual(primary,not spec["overlay"])
            self.assertTrue(item["_title_pending"])
            self.assertEqual(item["html_size"],[1920,1080])
            self.assertEqual(item["html_fps"],60.)
            page=MotionDocument.parse(Path(item["html_path"]).read_text("utf8"))
            self.assertEqual(item["properties"],page.fields)
            self.assertEqual(item["html_duration"],page.duration)
            if spec["overlay"]:
                with av.open(item["path"]) as src:
                    stream=src.streams.video[0]
                    self.assertEqual(stream.frames,math.ceil(24*spec["duration"]-1.e-7))
                    self.assertTrue(any(c.is_alpha for c in stream.format.components))
                    self.assertTrue(next(src.decode(video=0),None) is not None)
        for key in ("rewind","blackout"):
            t=art.template(key)
            tmpl.change_role(t,False)
            self.assertEqual(scenes._bundled_preview(t,RESOURCES).suffix,".avi")

    def test_inserting_same_title_uses_one_render_across_undo_and_redo(self):
        from unittest.mock import patch
        from studio.title_edits import refresh_edits
        project=dict(width=1920,height=1080,fps=60.)
        t=art.template("typewriter")
        def draft():
            return scenes.prepare(project,RESOURCES,self.root,t,0.,personal=False,draft=True,
                                  proxy=scenes._bundled_preview(t,RESOURCES))[0][0]
        one,two=draft(),draft()
        self.assertEqual(one["html_path"],two["html_path"])
        one.update(id="a")
        two.update(id="b",start=2.)
        project.update(effects=[one,two],clips=[])
        doc=SimpleNamespace(data=project,_gesture=None,position=1.)
        editor=SimpleNamespace(doc=doc,resources=RESOURCES,cache_dir=self.root,monitor=SimpleNamespace(),
                               document_changed=lambda _:None,is_closed=False)
        with patch("studio.title_edits.Job") as job:
            refresh_edits(editor)
            self.assertTrue(scenes.titles_busy(editor))
            self.assertEqual(job.call_count,1)
            saved=deepcopy(one)
            project["effects"].pop()
            refresh_edits(editor)
            self.assertEqual(job.call_count,1)
            result={"path":str(self.root/"full.mov"),"html_path":one["html_path"]}
            Path(result["path"]).touch()
            job.call_args.args[1](result)
            self.assertFalse(scenes.titles_busy(editor))
            self.assertEqual(one["path"],result["path"])
            project["effects"]=[saved]
            refresh_edits(editor)
            self.assertEqual(job.call_count,1)
            self.assertEqual(saved["path"],result["path"])
            self.assertNotIn("_title_pending",saved)

    def test_stale_text_bake_cannot_overwrite_another_change(self):
        from unittest.mock import patch
        from studio.title_edits import refresh_edits
        project=dict(width=480,height=270,fps=12.)
        draft=art.template("opening")
        title=scenes.prepare(project,RESOURCES,self.root,draft,0.,personal=False,draft=True,
                             proxy=scenes._bundled_preview(draft,RESOURCES))[0][0]
        title.update(id="a",_title_pending="edit")
        project.update(effects=[title],clips=[])
        doc=SimpleNamespace(data=project,_gesture=None,position=1.)
        editor=SimpleNamespace(doc=doc,resources=RESOURCES,cache_dir=self.root,
                               document_changed=lambda _:None,is_closed=False)
        from unittest.mock import Mock
        with patch("studio.title_edits.Job",side_effect=[Mock(),Mock()]) as job:
            refresh_edits(editor)
            old=job.call_args.args[1]
            title["properties"]["片名"]="最新"
            refresh_edits(editor)
            old({"path":"wrong.mov"})
            self.assertNotEqual(title["path"],"wrong.mov")
            self.assertTrue(scenes.titles_busy(editor))
            title["start"]=1.25
            title["opacity"]=.37
            result=dict(path=str(self.root/"complete.mov"),html_path=title["html_path"])
            Path(result["path"]).touch()
            job.call_args.args[1](result)
            self.assertEqual(title["path"],result["path"])
            self.assertEqual((title["start"],title["opacity"]),(1.25,.37))
            self.assertFalse(scenes.titles_busy(editor))

    @unittest.skipUnless(RENDER,"pass --render for Chromium")
    def test_interactive_text_matches_final_canvas_after_seek(self):
        from studio.title_playback import TitlePlayback
        from motion.render import preview_motion
        project=dict(width=480,height=270,fps=12.)
        draft=art.template("opening")
        item=scenes.prepare(project,RESOURCES,self.root,draft,0.,personal=False,draft=True,
                            proxy=scenes._bundled_preview(draft,RESOURCES))[0][0]
        item.update(id="title",_title_pending="edit")
        project.update(effects=[item],clips=[])
        player=TitlePlayback(lambda:False)
        self.addCleanup(player.close)
        item["properties"]["片名"]="修改"
        doc=Path(item["html_path"])
        times=[2.,.5,1.25]
        expected=preview_motion(project,RESOURCES,self.root,doc,times,values=item["properties"],title_canvas=True)
        def pixels(image):
            # PNG metadata differs from the IPC image. Compare all RGBA bytes.
            rgba=image.convertToFormat(QImage.Format.Format_RGBA8888)
            self.assertEqual(rgba.size(),QSizeF(480,270).toSize())
            return bytes(rgba.constBits())
        for t,blob in zip(times,expected):
            image=player.frames(project,t,480)["title"]
            self.assertTrue(pixels(image)==pixels(QImage.fromData(blob,"PNG")))
        item["properties"]=dict(item["properties"],片名="再次修改")
        self.assertTrue(pixels(player.frames(project,2.,480)["title"])!=pixels(QImage.fromData(expected[0],"PNG")))
        # A completed movie changes the file name, not the scene runtime.
        from motion import MotionDocument
        source = MotionDocument.parse(doc.read_text("utf8"))
        revised = self.root / "updated.html"
        revised.write_text(source.standalone(RESOURCES, values=item["properties"]), "utf8")
        item["html_path"] = str(revised)
        before = next(iter(player.pages.values()))[0]
        item["properties"]["片名"] = "修改"
        replay = player.frames(project, .5, 480)["title"]
        self.assertEqual(len(player.pages), 1)
        self.assertIs(next(iter(player.pages.values()))[0], before)
        self.assertTrue(pixels(replay) == pixels(QImage.fromData(expected[1], "PNG")))

    def test_replay_matches_size_text_and_stops_on_exact_pose(self):
        from studio.title_playback import TitlePlayback
        player = TitlePlayback(lambda: False)
        item = dict(id="a", html_path="opening.html", start=0., duration=4.,
                    properties={"title": "hello"}, _title_pending="edit")
        project = dict(width=1920, height=1080, fps=30, effects=[item],
                       _scrubbing=True, _paused_selection="a")
        key = player._key(project, item, 1., 960)
        self.assertEqual(key[1:3], (960, 540))
        pose = object()
        player.last[key] = dict(item["properties"]), pose
        def ready(t, edge=960):
            return player.ready(project, t, edge, [item])
        self.assertEqual(ready(1.), ({"a": pose}, True))
        self.assertEqual(ready(1.07), ({"a": pose}, False))
        self.assertEqual(ready(.95), (None, False))
        self.assertEqual(ready(1., 1280), (None, False))
        project["_scrubbing"] = False
        self.assertEqual(ready(1.07), (None, False))
        self.assertEqual(ready(1.), ({"a": pose}, True))
        item["properties"]["title"] = "edited"
        self.assertEqual(ready(1.), (None, False))

    def test_held_title_worker_never_blocks_seek_or_replaces_the_release(self):
        import threading
        from unittest.mock import patch
        import numpy as np
        from studio.jobs import Preview
        from studio.title_playback import TitlePlayback
        entered, release, outside, exact = (threading.Event() for _ in range(4))
        rendered, samples = [], []
        item = dict(id="a", html_path="a", start=0., duration=4.,
                    properties={}, _title_pending="edit")
        project = dict(width=1280, height=720, fps=30, effects=[item],
                       _scrubbing=True, _paused_selection="a")

        def sample(doc, t, edge):
            samples.append(t)
            if t == 1.:
                entered.set()
                release.wait(5)
            return {"a": t}

        class Capture:
            def __init__(self, doc):
                self.project = doc
            def update(self, doc):
                self.project = doc
            def render(self, t, w, h):
                rendered.append((t, self.project.get("_title_frames")))
                if t == 5.:
                    outside.set()
                if t == 2.:
                    exact.set()
                return np.zeros((4, 4, 3), np.uint8)
            def close(self):
                pass

        with patch("engine.Renderer", Capture), patch.object(TitlePlayback, "frames", side_effect=sample):
            preview = Preview()
            try:
                preview.submit(project, 1., 960, 540, 1, 1)
                self.assertTrue(entered.wait(3))
                for step in range(20):
                    preview.submit(project, 1.1+step/30, 960, 540, 1, 1)
                preview.submit(project, 5., 960, 540, 1, 1)
                self.assertTrue(outside.wait(2), "a seek outside the title waited for Chromium")
                preview.submit(project | {"_scrubbing": False}, 2., 960, 540, 1, 2)
                release.set()
                self.assertTrue(exact.wait(2))
                self.assertEqual(rendered, [(5., None), (2., {"a": 2.})])
                self.assertEqual(samples, [1., 2.])
            finally:
                release.set()
                preview.close()

    def test_extended_hold_and_restore_do_not_lose_source_phase(self):
        t=art.template("opening")
        tmpl.resize(t["motions"][0],5.)
        _,values,duration=scenes._source(RESOURCES,t,t["motions"][0])
        self.assertEqual(values["dogscTitleSpan"],duration)
        item={"html_path":"demo.html","html_duration":5.,"duration":4.,"in":1.,"properties":values,
              "title_scene_id":"opening","type":"motion"}
        update_title_span(item)
        self.assertIsNone(scenes._span(item))
        item["duration"]=3.
        update_title_span(item)
        self.assertNotIn("dogscTitleSpan",values)
        self.assertAlmostEqual(scenes._span(item),4.)

    @unittest.skipUnless(RENDER,"pass --render for Chromium")
    def test_hover_and_baked_poses_match_after_the_first_second(self):
        from motion.render import PreviewPages
        draft=art.template("typewriter")
        args=(draft,RESOURCES,self.root,[1.05,2.4,3.48],320,180,lambda:False)
        pages=PreviewPages()
        try:
            hover=preview(*args,pages=pages)
        finally:
            pages.close()
        baked=preview(*args)
        self.assertNotEqual(hover[0],hover[-1])
        self.assertEqual(hover,baked)

    @unittest.skipUnless(RENDER,"pass --render for Chromium")
    def test_unsubmitted_title_survives_actions_and_trim_during_bake(self):
        from unittest.mock import patch
        from PySide6.QtCore import Qt
        from test_shelves import ShelfTests
        from test_studio import until, QTest
        from studio import storage
        from studio.ink_library import add_sticker

        ShelfTests.setUpClass()
        self.addCleanup(ShelfTests.tearDownClass)
        editor = ShelfTests.editor
        editor.tour.close()  # Keep the first-run lesson from taking keyboard focus.
        doc = editor.doc
        doc.data.update(width=320, height=180, fps=10)
        editor.switch("titles")
        title = scenes.insert(editor, art.template("opening"), .35, personal=False, synchronous=True)[0]
        key = title["id"]

        def draft(value):
            doc.choose(key)
            editor.changed_selection()
            editor.activateWindow()
            field = editor.inspector.inputs["片名"]
            field.setFocus()
            self.assertTrue(until(field.hasFocus))
            field.selectAll()
            QTest.keyClicks(field, value)
            self.assertEqual(field.draft, value)
            return field

        def text(data):
            return next(e for e in data["effects"] if e["id"] == key)["properties"]["片名"]

        initial = text(doc.data)
        draft("First")
        arrow = add_sticker(editor, "ink.arrow.sketch")
        self.assertEqual(text(doc.data), "First")
        doc.undo()
        self.assertIsNone(doc.lookup(arrow["id"]))
        self.assertEqual(text(doc.data), "First")
        doc.undo()
        self.assertEqual(text(doc.data), initial)

        draft("Long")
        with doc.edit("trim"):
            title = doc.lookup(key)
            title["duration"] = 4.5
            update_title_span(title)
        self.assertTrue(scenes.wait_titles(editor))
        self.assertEqual(text(doc.data), "Long")
        self.assertEqual((title["html_duration"], title["source_duration"]), (4.5, 4.5))
        with patch("studio.export_ui.ExportDialog") as dialog:
            QTest.keyClick(draft("Export"), Qt.Key.Key_E, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(text(dialog.call_args.args[1]), "Export")
            editor._export_dialog = None
        with patch("studio.operations.QFileDialog.getSaveFileName",
                   return_value=(str(self.root/"test.dogscproject"), "")):
            QTest.keyClick(draft("Saved"), Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        saved = storage.load(editor.origin)[0]
        self.assertEqual(text(saved), "Saved")
        self.assertEqual(next(e for e in saved["effects"] if e["id"] == key)["source_duration"], 4.5)
        self.assertFalse(doc.dirty)
        draft("Close")
        with patch("studio.operations.decision", return_value="cancel") as confirm:
            self.assertFalse(editor.may_close())
            confirm.assert_called_once()
        self.assertEqual(text(doc.data), "Close")

    @unittest.skipUnless(RENDER,"pass --render for Chromium")
    def test_live_titles_and_group_save_export(self):
        from test_shelves import ShelfTests
        from test_studio import until,QTest
        from studio.title_workshop import Workshop
        from studio import storage
        from engine.export import export_video
        import av
        ShelfTests.setUpClass()
        self.addCleanup(ShelfTests.tearDownClass)
        editor=ShelfTests.editor
        doc=editor.doc
        doc.data.update(width=320,height=180,fps=10)
        editor.switch("titles")
        placed=scenes.insert(editor,art.template("opening"),.35,personal=False,synchronous=True)[0]
        self.assertTrue(until(lambda:"title_sound" in editor.inspector.inputs))
        editor.inspector.inputs["title_sound"].click()
        self.assertTrue(placed["soundtrack"]["muted"])
        QTest.qWait(100)
        editor.inspector.inputs["title_style"].click()
        workshop=editor.findChild(Workshop)
        self.assertTrue(until(lambda:not workshop.stage.frame.isNull(),15))
        workshop.add("text")
        workshop.controls.first.setPlainText("Windows")
        workshop.commit()
        self.assertTrue(until(lambda:not scenes.titles_busy(editor),60))
        self.assertIn("Windows",placed["properties"].values())
        depth=len(doc.undo_stack)
        with doc.edit("trim"):
            placed["duration"]=4.5
            update_title_span(placed)
        self.assertTrue(scenes.wait_titles(editor))
        self.assertEqual(placed["html_duration"],4.5)
        self.assertEqual(len(doc.undo_stack),depth+1)
        doc.undo()
        self.assertEqual(doc.lookup(placed["id"])["html_duration"],4.)
        doc.undo(True)
        placed=doc.lookup(placed["id"])
        text=doc.add_effect("text",1.,1.,face="bold",text="Hello",w=.3)
        snd=doc.add_effect("audio",1.,.8,path=str(ShelfTests.recording.system_audio),speed=1.,volume=.8)
        sample=capture(doc.data,[placed,text,snd],editor.resources,editor.cache_dir)
        header,restored=tmpl.decode(tmpl.encode(sample)[1])
        self.assertEqual(header["count"],3)
        group=Workshop(editor,restored)
        self.addCleanup(group.shutdown)
        group.show()
        self.assertTrue(until(lambda:not group.stage.frame.isNull(),15))
        first=group.stage.frame.cacheKey()
        group.seek(.18)
        self.assertTrue(until(lambda:group.stage.frame.cacheKey()!=first,5))
        self.assertEqual(len(group.stage.pages.processes),1)
        group.accept()
        from studio.title_shelf import TitleShelf
        shelf=SimpleNamespace(catalog=SimpleNamespace(load=lambda _:restored),resources=editor.resources,
                              cache=editor.cache_dir)
        frames=[]
        TitleShelf.play_template(shelf,{},frames,lambda:len(frames)>=3)
        self.assertTrue(all(not f.isNull() for f in frames))
        parts=scenes.prepare(doc.data,editor.resources,editor.cache_dir,restored,0.)
        self.assertEqual(len(parts),3)
        scenes.insert(editor,art.template("bars"),0.,personal=False,synchronous=True)
        editor.inspector.clip_canvas=False
        editor.changed_selection()
        self.assertIn("title_sound",editor.inspector.inputs)
        data=storage.save(deepcopy(doc.data),self.root/"save.dogscproject",create=True)
        self.assertEqual(data["clips"][0]["title_scene_id"],"bars")
        self.assertIn("opening",[e.get("title_scene_id") for e in data["effects"]])
        target=self.root/"export.mp4"
        export_video(editor.render_doc(),target,width=320,height=180,fps=10,codec="h264",quality="high")
        with av.open(str(target)) as file:
            self.assertEqual(file.streams.video[0].frames,58)
            self.assertTrue(file.streams.audio)


if __name__=="__main__":
    unittest.main()
