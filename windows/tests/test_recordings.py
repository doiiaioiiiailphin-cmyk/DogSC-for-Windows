"""Source-bin imports with independent media, local bookmarks and undo."""
import json
import tempfile
from pathlib import Path
import unittest

from studio.document import Document, uid, project_for_render
from studio import recordings, storage
from test_storage import make_video


class Imports(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.addCleanup(setattr,recordings,"bookmarks",recordings.bookmarks)
        recordings.configure(self.base/"local")
        a=self.base/"本片.mp4"
        b=self.base/"另一条录制.mp4"
        make_video(a,seconds=2)
        make_video(b,seconds=4)
        self.src=self.base/"来稿.dogscproject"
        self.dst=self.base/"当前.dogscproject"
        other=Document(storage.load(b)[0])
        pointer=self.base/"pointer.jsonl"
        pointer.write_text('{"time":1.55,"kind":"leftClick","location":{"x":0.2,"y":0.4}}',encoding="utf8")
        other.data["clips"][0]["pointer"]=str(pointer)
        other.split(1.)
        other.add_effect("subtitle",1.,1.,text="来源字幕")
        other.add_effect("marker",1.5,.75,text="范围")
        storage.save(other.data,self.src,create=True)
        self.doc=Document(storage.save(storage.load(a)[0],self.dst,create=True))

    def prepare(self,copy=True):
        previews=recordings.preview([self.src],self.dst)
        return recordings.prepare(self.doc.data,previews,self.dst/"media",copy)

    def test_independent_import_undo_and_insert_subrange(self):
        result=self.prepare()
        reveal=recordings.apply(self.doc,result)
        self.assertEqual(len(result[0]),1)
        self.assertEqual(len(self.doc.data["clips"]),1)
        self.assertEqual(self.doc.data["effects"],[])
        self.assertEqual(self.doc.data["markers"],[])
        self.assertTrue(Path(reveal).is_relative_to(self.dst))
        self.assertEqual(self.prepare(),([],reveal))
        self.doc.undo()
        self.assertNotIn(reveal,self.doc.data["assets"])
        self.doc.undo(True)
        self.src.rename(self.base/"已经移动")
        self.assertTrue(Path(reveal).exists())
        data=storage.save(self.doc.data,self.dst)
        self.assertEqual(data,storage.load(self.dst)[0])
        source=recordings.selected(data,reveal)
        self.assertTrue(Path(source["pointer"]).is_file())
        recordings.insert(self.doc,source,1,(1.25,2))
        self.assertEqual(self.doc.duration,2.75)
        self.assertEqual(self.doc.data["clips"][1]["in"],1.25)
        self.assertEqual(self.doc.data["markers"][0]["start"],1.25)
        # EditorTimelineRecordingMarkers.swift:30 clamps at the end of the
        # edited timeline, even when the inserted segment ends earlier.
        self.assertEqual(self.doc.data["markers"][0]["duration"],.75)
        self.assertEqual(self.doc.data["markers"][0]["source_marker_id"],source["markers"][0]["id"])
        self.assertEqual(self.doc.data["effects"],[])
        self.doc.undo()
        self.assertEqual(self.doc.duration,2.)
        self.assertIn(reveal,self.doc.data["assets"])
        recordings.insert(self.doc, source, 1., (1.6, 2.))
        self.assertEqual(self.doc.data["markers"], [])

    def test_reference_no_copy_no_untrusted_external_path(self):
        reveal=recordings.apply(self.doc,self.prepare(False))
        self.assertTrue(Path(reveal).is_relative_to(self.src))
        record=recordings.selected(self.doc.data,reveal)
        recordings.insert(self.doc,record,1.)
        self.doc.freeze(1.5)
        staged=storage.save(self.doc.data,self.dst)
        again=storage.load(self.dst)[0]
        self.assertEqual(staged,again)
        self.assertIn(reveal,again["assets"])
        desc=self.dst/"project.json"
        text=desc.read_text("utf8")
        self.assertNotIn(str(self.base).replace("\\","\\\\"),text)
        self.assertIn("linked/",text)
        self.assertEqual(len([x for x in (self.dst/"media").rglob("*.mp4")]),1)
        storage.save(again,self.dst)
        self.assertEqual(len(list(recordings.bookmarks.glob("*.json"))),2)
        # Unregistered references cannot open files outside the package.
        raw=json.loads(text)
        raw["edit"]["assets"][-1]="linked/"+"a"*32+".mp4"
        storage.write_json(desc,raw)
        with self.assertRaises(FileNotFoundError):
            storage.load(self.dst)
        raw["edit"]["assets"][-1]=str(Path(reveal).resolve())
        storage.write_json(desc,raw)
        with self.assertRaises(ValueError):
            storage.load(self.dst)

    def test_reject_self_modified_source_and_cancel(self):
        with self.assertRaisesRegex(ValueError,"当前项目"):
            recordings.preview([self.dst/"project.json"],self.dst)
        previews=recordings.preview([self.src],self.dst)
        work=self.base/"复制"
        stopped=[]
        with self.assertRaises(InterruptedError):
            recordings.prepare(self.doc.data,previews,work,progress=lambda v:stopped.append(v),cancel=lambda:bool(stopped))
        self.assertEqual(list(work.iterdir()),[])
        (self.src/"project.json").write_text('{"changed":true}',encoding="utf8")
        with self.assertRaisesRegex(OSError,"发生变化"):
            recordings.prepare(self.doc.data,previews,work)
        self.assertEqual(list(work.iterdir()),[])

    def test_hiding_keeps_output_and_track_mute_does_not_touch_clip(self):
        self.doc.add_effect("audio",0,1,path="music.wav")
        self.doc.add_effect("subtitle",0,1,text="保留")
        self.doc.data["hidden"]=["screen","music","subtitle"]
        render=project_for_render(self.doc.data)
        self.assertEqual(render["effects"],self.doc.data["effects"])
        self.assertEqual(render["clips"],self.doc.data["clips"])
        self.doc.data["muted_tracks"]=["music","microphone"]
        muted=project_for_render(self.doc.data)
        self.assertTrue(next(e for e in muted["effects"] if e["type"]=="audio")["muted"])
        self.assertTrue(muted["clips"][0]["style"]["mic_muted"])
        self.assertNotIn("mic_muted",self.doc.data["clips"][0]["style"])

    def test_native_manifest_keeps_original_markers(self):
        raw=dict(version=28,media={"screen":{"relativePath":"另一条录制.mp4"}},
                 recordingMarkers=[dict(id=uid(),number=1,sourceTime=1.5)],
                 timeline={"subtitleCues":[{"text":"不导入"}]})
        storage.write_json(self.base/"project.json",raw)
        preview=recordings.preview([self.base],self.dst)[0]
        self.assertEqual(preview.items[0]["markers"][0]["start"],1.5)
        self.assertEqual(preview.items[0]["source_duration"],4.0)
