import unittest
import tempfile
from pathlib import Path
import av
import numpy as np
from studio.storage import save, load, safe_child, write_json
from studio.media import thumbnail, waveform
from studio.zoom import plan
from studio.document import Document, uid


def make_video(path, width=320, height=180, seconds=3, fps=24):
    with av.open(str(path), "w") as file:
        stream = file.add_stream("libx264", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.options = {"crf": "18", "preset": "ultrafast"}
        for i in range(seconds * fps):
            a = np.zeros((height, width, 3), dtype="uint8")
            a[:] = [60, 120, 50 + i % 150]
            a[40:80, i : i + 30] = 255
            frame = av.VideoFrame.from_ndarray(a, format="bgr24")
            file.mux(stream.encode(frame))
        file.mux(stream.encode())


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.source = self.folder / "中文 源片.mp4"
        make_video(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def test_session_switches_are_not_embedded(self):
        d,_,_=load(self.source)
        doc=Document(d)
        doc.data["locks"]=["screen","audio:1"]
        doc.data["hidden"]=["subtitle"]
        project=self.folder/"Synthetic.dogscproject"
        save(doc.data,project,create=True)
        reopened,_,_=load(project)
        self.assertEqual(reopened["locks"],[])
        self.assertEqual(reopened["hidden"],[])
        self.assertEqual(doc.data["locks"],["screen","audio:1"])
        self.assertEqual(doc.data["hidden"],["subtitle"])
        self.assertFalse(doc.dirty)

    def test_package(self):
        d, origin, warnings = load(self.source)
        self.assertIsNone(origin)
        self.assertEqual(d["duration"], 3.0)
        doc = Document(d)
        doc.split(1)
        doc.add_effect("text", 0, 1, text="试镜")
        target = self.folder / "示范.dogscproject"
        staged = save(d, target, create=True)
        self.assertNotEqual(staged, d)
        self.assertNotIn(str(self.folder).replace("\\", "\\\\"), (target / "project.json").read_text("utf8"))
        self.assertEqual(len(list((target / "media").iterdir())), 1)
        self.source.rename(self.folder / "改名.mp4")
        with self.assertRaises(FileExistsError):
            save(d, target, create=True)
        again, origin, _ = load(target)
        self.assertEqual(staged, again)
        self.assertEqual(origin, target / "project.json")
        self.assertEqual(again["effects"][0]["text"], "试镜")
        again["title"] = "新片"
        save(again, target)
        self.assertEqual(load(target)[0]["title"], "新片")

    def test_capture_configuration_source_kind_roundtrip_and_reinsert(self):
        import json
        from capture import CaptureResult
        from formats import load_mac
        from studio import recordings
        from studio.storage import capture_project
        for mode,label in (("display","整块屏幕"),("region","自选区域"),("window","单个窗口"),
                           ("device","iOS 设备"),("camera","仅摄像头")):
            with self.subTest(mode=mode):
                clip=self.folder/(mode+".dogscproject")/"media"/"screen-0001.mp4"
                clip.parent.mkdir(parents=True)
                # A synthetic movie in each role, without accessing devices.
                clip.write_bytes(self.source.read_bytes())
                path=capture_project(CaptureResult(clip,3.,320,180,30,source_kind=mode),
                                     [],False,loudness=False)
                wire=json.loads(path.read_bytes())
                self.assertEqual(wire["capture"]["source"],label)
                self.assertNotIn("displayName",wire["capture"])
                self.assertNotIn("windowTitle",wire["capture"])
                native,notes=load_mac(path,wire)
                self.assertFalse(notes)
                for graph in (load(path)[0],native):
                    self.assertEqual(graph["clips"][0]["source_kind"],mode)
                    record=recordings.raw_sources(graph)[0]
                    self.assertEqual(record["source_kind"],mode)
                    doc=Document(graph)
                    recordings.insert(doc,record,.75,(.25,1.))
                    self.assertEqual(doc.data["clips"][1]["source_kind"],mode)
                    self.assertEqual(doc.data["clips"][1].get("camera_only",False),mode=="camera")

    def test_versions(self):
        src = {"relativePath": self.source.name}
        raw = dict(
            version=28,
            media={"screen": src},
            timeline={
                "sourceSequence": {
                    "kind": "edited",
                    "segments": [dict(id=uid(), sourceStart=0.5, sourceDuration=2, playbackRate=2.0)],
                },
                "subtitleCues": [dict(id=uid(), text="Hello", timing=dict(startTime=0, duration=0.6))],
                "zoomClips": [dict(id=uid(), startTime=0.25, endTime=0.7, focus={"x": 0.3, "y": 0.5})],
            },
            recordingMarkers=[dict(id=uid(), number=1, sourceTime=1.5)],
        )
        for version in range(22, 30):
            raw["version"] = version
            target = self.folder / "project.json"
            write_json(target, raw)
            before = target.read_bytes()
            if version in (22, 29):
                with self.assertRaises(ValueError):
                    load(target)
                continue
            d, origin, notice = load(target)
            self.assertFalse(notice)
            self.assertEqual(d["duration"], 1.0)
            self.assertEqual(d["markers"][0]["start"], 0.5)
            self.assertEqual(len(d["effects"]), 2)
            self.assertIsNone(origin)
            with self.assertRaises(ValueError):
                save(d, self.folder)
            self.assertEqual(before, target.read_bytes())

    def test_thumb(self):
        self.assertEqual(thumbnail(self.source, 1, 120, 60).shape, (60, 120, 3))
        self.assertEqual(waveform(self.source, 3).max(), 0.0)

    def test_version_guard(self):
        from studio.storage import signature

        path = self.folder / "guard.dogscproject"
        file = path / "project.json"
        project = save(load(self.source)[0], path, create=True)
        original = signature(file)
        other = project | dict(title="另一个窗口的更改")
        save(other, path, expected=original)
        with self.assertRaises(OSError):
            save(project, path, expected=original)
        self.assertEqual(load(file)[0], other)
        latest = signature(file)
        file.rename(path / "old.json")
        with self.assertRaises(OSError):
            save(project, path, expected=latest)
        self.assertFalse(file.exists())

    def test_cancel_and_path(self):
        target = self.folder / "临时.dogscproject"
        with self.assertRaises(InterruptedError):
            save(load(self.source)[0], target, create=True, cancel=lambda: True)
        self.assertFalse(target.exists())
        for p in (
            "../out",
            "/x",
            "Z:\\folder\\test",
            "\\\\server\\test\\",
            "inside/../outside",
            "file:stream",
        ):
            with self.assertRaises(ValueError):
                safe_child(self.folder, p)

    def test_zoom(self):
        z = plan([(1, 0.5, 0.5), (1.1, 0.6, 0.4), (1.3, 0.02, 0.1), (4.5, 0.9, 0.9)], 6)
        self.assertEqual(len(z), 3)
        self.assertAlmostEqual(z[0]["x"], 0.55)
        self.assertEqual(z[1]["x"], 0.12)
        self.assertLessEqual(z[-1]["start"] + z[-1]["duration"], 6)


if __name__ == "__main__":
    unittest.main()
