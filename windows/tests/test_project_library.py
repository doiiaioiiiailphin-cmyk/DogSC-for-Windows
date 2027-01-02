"""v0.4.4 library, initial media transaction and application/editor bridge boundary."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import av
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication
from studio import projects, storage, project_commands, mcp_server


class ProjectLibraryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.folder = self.root / "工程"
        self.image = self.root / "纵向.png"
        png = QImage(80, 100, QImage.Format.Format_RGB32)
        png.fill(QColor("navy"))
        self.assertTrue(png.save(str(self.image)))
        settings = QSettings(str(self.root / "test.ini"), QSettings.Format.IniFormat)
        self.host = SimpleNamespace(settings=settings, data=self.root, recent=lambda:[],
            recordings=self.folder, stage=None, editor=None, bridge=None, app=self.app,
            project_window=None, busy=False, switching=False, quitting=False,
            project_available=lambda: not self.host.busy,
            _get_json=lambda k,d:json.loads(settings.value(k,json.dumps(d))))
        self.host.index = projects.Index(self.host)

    def video(self):
        path = self.root / "视频.mp4"
        with av.open(str(path), "w") as output:
            stream = output.add_stream("libx264", rate=30)
            stream.width, stream.height = 320, 180
            for i in range(30):
                frame = av.VideoFrame(320,180,format="yuv420p")
                for plane in frame.planes:
                    plane.update(bytes([i+85])*plane.buffer_size)
                output.mux(stream.encode(frame))
            output.mux(stream.encode())
        return path

    def test_empty_roundtrip_collision_and_reserved_names(self):
        first = projects.create(self.folder, "演示", "9:16", 30)
        before = first.read_bytes()
        doc, origin, notes = storage.load(first)
        self.assertTrue(doc["awaiting_first_import"])
        self.assertEqual((origin, notes, doc["ratio"], doc["fps"], doc["clips"]), (first, [], "9:16", 30, []))
        self.assertEqual(projects.create(self.folder,"演示").parent.stem,"演示-2")
        self.assertEqual(first.read_bytes(),before)
        for invalid in ("", ".", "..", ".new", "CON", "a\0b"):
            with self.assertRaises(ValueError):
                projects.create(self.folder,invalid)

    def test_mixed_import_keeps_order_and_first_video(self):
        movie = self.video()
        package = projects.create(self.folder,"混合",paths=[self.image,movie,self.image,movie])
        doc, _, _ = storage.load(package)
        self.assertFalse(doc.get("awaiting_first_import"))
        self.assertEqual([Path(c["path"]).name for c in doc["clips"]],
                         [self.image.name,movie.name,self.image.name,movie.name])
        self.assertEqual([c["duration"] for c in doc["clips"]],[3.,1.,3.,1.])
        self.assertEqual([bool(c.get("inserted_id")) for c in doc["clips"]],[True,False,True,True])
        self.assertEqual((doc["width"],doc["height"]),(320,180))
        self.assertTrue(all(Path(c["path"]).is_relative_to(package.parent) for c in doc["clips"]))
        self.assertTrue(json.loads(package.read_bytes())["media"]["screen"]["relativePath"].endswith(movie.name))

    def test_first_still_import_and_stale_second_writer(self):
        file = projects.create(self.folder,"未命名项目")
        original = storage.load(file)[0]
        expected = storage.signature(file)
        def publish():
            projects.import_batch(original,file,expected,[self.image],lambda p:None,lambda:False)
        publish()
        doc,_,_=storage.load(file)
        self.assertEqual((doc["ratio"],doc["duration"],doc["export_settings"]["side"]),("9:16",3.,1920))
        self.assertTrue(original["awaiting_first_import"])
        saved = file.read_bytes()
        with self.assertRaises((OSError,ValueError,RuntimeError)):
            publish()
        self.assertEqual(file.read_bytes(), saved)

    def test_cancel_or_bad_source_never_publishes_partial_media(self):
        file = projects.create(self.folder,"临时")
        original = storage.load(file)[0]
        before = file.read_bytes()
        with self.assertRaises(ValueError):
            projects.create(self.folder, "失败", paths=[self.image, self.root/"missing.mp4"])
        self.assertEqual(list(self.folder.iterdir()), [file.parent])
        cancelled = []
        with self.assertRaises(InterruptedError):
            projects.import_batch(original,file,storage.signature(file),[self.image],
                                  cancelled.append,lambda:bool(cancelled))
        self.assertEqual(file.read_bytes(), before)
        self.assertEqual(list((file.parent/"media").iterdir()), [])

    def test_folder_removal_and_playhead_identity(self):
        index = self.host.index
        paths = [projects.create(self.folder, f"记录 {n}") for n in range(2)]
        f = projects.folder("系列")
        index.save_folder(f)
        self.assertTrue(index.assign(paths,f["id"]))
        index.favorite(paths[0])
        data = json.loads(paths[0].read_bytes())
        index.position(paths[0], data, 1.75)
        restored = projects.Index(self.host)
        self.assertEqual(restored.position(paths[0], data), 1.75)
        self.assertEqual(restored.position(paths[0], {"edit":{"id":"different"}}), 0)
        restored.remove(f)
        self.assertFalse(restored.assign(paths, f["id"]))
        self.assertTrue(restored.details(paths[0])["favorite"])
        self.assertFalse(restored.details(paths[1]).get("folder"))
        self.assertEqual(len(projects.scan(self.folder,restored.known())),2)
        self.assertTrue(all(p.is_file() for p in paths))

    def test_pagination_and_content_bound_import(self):
        paths = [projects.create(self.folder, f"Demo {i}") for i in range(3)]
        result = project_commands.perform(self.host,"project_list",{"search":"demo","limit":1,"offset":1})
        self.assertEqual((result["total"],result["offset"],len(result["projects"])),(3,1,1))
        for args in ({"limit":0},{"limit":True},{"limit":201},{"offset":-1},{"search":10}):
            with self.assertRaises(ValueError):
                project_commands.perform(self.host,"project_list",args)
        self.host.stage = SimpleNamespace(source=paths[0],doc=SimpleNamespace(data={"title":"Demo 0"}),busy=False)
        project_commands.validate(self.host.stage,{"projectPath":str(paths[0].parent)})
        with self.assertRaisesRegex(ValueError,"active project changed"):
            project_commands.perform(self.host,"media_import",{"projectPath":str(paths[1].parent),"paths":[str(self.image)]})
        self.host.busy = self.host.stage.busy = True
        self.assertEqual(project_commands.status(self.host)["state"],"importing")
        self.host.switching = True
        self.assertNotIn("projectPath",project_commands.status(self.host))

    def test_offline_and_private_scope(self):
        with patch("studio.mcp_server.subprocess.Popen") as launch:
            self.assertEqual(mcp_server.request(self.root,"app_status",{})["state"],"stopped")
            with self.assertRaises(RuntimeError):
                mcp_server.request(self.root,"app_launch",{})
            launch.assert_not_called()
        packet = {"id":7,"method":"tools/list"}
        for private in (True, False):
            tools = mcp_server.protocol(packet,self.root,private=private)["result"]["tools"]
            names = {t["name"] for t in tools}
            self.assertEqual(names.intersection(mcp_server.APPLICATION), set() if private else set(mcp_server.APPLICATION))
            params = next(t["inputSchema"]["properties"] for t in tools if t["name"]=="media_import")
            self.assertEqual("projectPath" in params, not private)
            export = next(t["inputSchema"] for t in tools if t["name"]=="video_export")
            self.assertEqual("projectPath" in export["properties"], not private)
            self.assertEqual("projectPath" in export["required"], not private)
            self.assertEqual("recording_start" in names, not private)
            self.assertEqual("recording_control" in names, not private)
