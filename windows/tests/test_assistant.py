"""Synthetic, isolated tests for the optional editing bridge."""

from __future__ import annotations
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import av
import numpy as np
from PySide6.QtCore import QSettings, QProcess, QTimer, QEventLoop
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication, QWidget

from app import resources_dir
from studio import assistant, storage
from studio.document import Document
from studio.connector import CATALOG, tools_for, call
from studio.mcp_server import protocol
from studio.bridge_download import endpoint
from test_storage import make_video

app = QApplication.instance() or QApplication([])


class Editor(QWidget):
    def __init__(self, folder, path):
        super().__init__()
        self.doc = Document(storage.load(path)[0])
        self.resources = resources_dir()
        self.settings = QSettings(str(folder / "settings.ini"), QSettings.Format.IniFormat)
        self.is_closed = self._closing = self._manual_save = False
        self._mcp_job = None
        self.cache_dir = folder / "cache"
        self.cache_dir.mkdir()
        self.monitor = Mock()
        self.library = SimpleNamespace(media=None)
        self.changed_selection = Mock()


class Assistant(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.file = self.root / "中文源片.mp4"
        make_video(self.file)
        self.editor = Editor(self.root, self.file)
        self.doc = self.editor.doc
        self.confirm = patch("studio.assistant.confirm", return_value=True)
        self.consent = self.confirm.start()
        self.audio = self.root / "声音.wav"
        with wave.open(str(self.audio), "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            f.writeframes(np.zeros(48000, dtype="<i2").tobytes())
        self.png = self.root / "图层.png"
        image = QImage(128, 64, QImage.Format.Format_ARGB32)
        image.fill(QColor("#123abc"))
        self.assertTrue(image.save(str(self.png), "PNG"))

    def tearDown(self):
        self.confirm.stop()
        self.editor.close()
        self.editor.deleteLater()
        app.processEvents()
        self.tmp.cleanup()

    def use(self, command, **params):
        return call(self.editor, command, params)

    def test_catalog(self):
        self.assertEqual(len(CATALOG), 47)
        from tools.catalog import generate
        from studio.mcp_server import APPLICATION, external_tools

        self.assertEqual(
            {d["name"]: d["inputSchema"] for d in generate()},
            {d["name"]: d["inputSchema"] for d in tools_for()},
        )
        self.assertEqual(len(tools_for(True)), 46)
        self.assertEqual({d["name"]: d["inputSchema"] for d in generate(True)},
                         {k:d["inputSchema"] for k,d in APPLICATION.items()})
        self.assertEqual(len(external_tools(False)), 56)
        self.assertEqual(len(external_tools(True)), 55)
        self.assertIn("HWND", APPLICATION["recording_prepare"]["description"])
        self.assertNotIn(
            "sound",
            next(t for t in tools_for(True) if t["name"] == "html_create")["inputSchema"]["properties"],
        )
        self.assertIn("sound", CATALOG["html_create"]["inputSchema"]["properties"])
        guide = self.use("app_help")["content"]
        self.assertIn("DogSC", guide)
        self.assertIn("配乐和短音效", guide)
        self.assertNotIn("原创配乐", guide)
        self.assertIsNone(protocol(dict(method="notifications/initialized"), self.root))

    def test_export_scope_pins_external_project_and_private_conversation(self):
        from studio.connector import revision
        w = self.editor
        w.source = self.root / "project.json"
        w.host = SimpleNamespace(editor=w, switching=False, quitting=False, busy=False)
        bridge = SimpleNamespace(editor=w, scope="editor", confirming=False, handler=None)
        args = dict(revision=revision(w.doc))
        with patch("studio.agent_export.perform", return_value={"state":"exporting"}) as start:
            with self.assertRaisesRegex(ValueError, "projectPath"):
                assistant.Bridge.call(bridge, "video_export", args)
            with self.assertRaisesRegex(ValueError, "active project changed"):
                assistant.Bridge.call(bridge, "video_export", args | dict(projectPath=str(self.root/"other")))
            start.assert_not_called()
            correct = args | dict(projectPath=str(self.root), thread="cannot-override")
            assistant.Bridge.call(bridge, "video_export", correct)
            self.assertIsNone(start.call_args.kwargs["thread"])
            call(w, "video_export", args, thread="private-1")
            self.assertEqual(start.call_args.kwargs["thread"], "private-1")
            w._ai_job = object()
            with self.assertRaisesRegex(ValueError, "in-app assistant"):
                assistant.Bridge.call(bridge, "video_export_status", {})
            w._ai_job = None
            w._export_dialog = SimpleNamespace(task=object())
            with self.assertRaisesRegex(ValueError, "Video export in progress"):
                call(w, "marker_add", dict(start=.2, name="mark"))
            call(w, "video_export_status", {}, thread="private-1")
            self.assertEqual(start.call_args.kwargs["thread"], "private-1")
        self.consent.assert_not_called()

    def test_bridge_process(self):
        original = deepcopy(self.doc.data)
        bridge = assistant.Bridge(self.editor, self.root)
        proc = QProcess()
        try:
            proc.start(
                sys.executable,
                [
                    "-X",
                    "utf8",
                    str(Path(__file__).resolve().parents[1] / "bootstrap.py"),
                    "--mcp",
                    "--data-dir",
                    str(self.root),
                ],
            )
            self.assertTrue(proc.waitForStarted(10000))
            packets = [
                dict(method="initialize", params={"clientInfo": {"name": "codex"}}),
                dict(method="tools/list"),
                dict(method="tools/call", params=dict(name="project_summary")),
                dict(
                    method="tools/call", params=dict(name="marker_add", arguments=dict(start=1, name="打点"))
                ),
                dict(method="tools/call", params=dict(name="timeline_get")),
            ]
            for i, packet in enumerate(packets):
                proc.write((json.dumps(packet | dict(jsonrpc="2.0", id=i)) + "\n").encode("utf8"))
            proc.closeWriteChannel()
            loop = QEventLoop()
            proc.finished.connect(loop.quit)
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            timer.start(12000)
            loop.exec()
            timer.stop()
            self.assertEqual(proc.state(), QProcess.ProcessState.NotRunning)
            self.assertEqual(proc.exitCode(), 0, bytes(proc.readAllStandardError()))
            rows = [json.loads(row)["result"] for row in bytes(proc.readAllStandardOutput()).splitlines()]
            self.assertEqual(len(rows[1]["tools"]), 46)
            self.assertEqual(json.loads(rows[2]["content"][0]["text"])["duration"], 3.0)
            self.assertTrue(json.loads(rows[3]["content"][0]["text"])["applied"])
            self.assertEqual(json.loads(rows[4]["content"][0]["text"])["markers"][0]["name"], "打点")
            self.doc.undo()
            self.assertEqual(self.doc.data, original)
        finally:
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished()
            bridge.close()
        self.assertFalse((self.root / "bridge.json").exists())

    def test_atomic(self):
        snapshot = self.use("timeline_get")
        self.consent.return_value = False
        self.assertFalse(self.use("marker_add", start=1)["applied"])
        self.assertFalse(self.doc.dirty)
        self.consent.return_value = True
        key = self.use("marker_add", start=0.2, end=0.4, name="片头", revision=snapshot["revision"])[
            "marker"
        ]["id"]
        with self.assertRaises(ValueError):
            self.use("timeline_remove", ids=[key], revision=snapshot["revision"])
        previous = deepcopy(self.doc.data)
        with self.assertRaises(ValueError):
            self.use(
                "timeline_update",
                changes=[{"id": key, "patch": {"text": "新"}}, {"id": "missing", "patch": {}}],
            )
        self.assertEqual(previous, self.doc.data)
        self.use("timeline_remove", ids=[key])
        self.assertFalse(self.doc.data["markers"])
        self.doc.undo()
        self.assertEqual(previous, self.doc.data)
        self.use(
            "timeline_cut", ranges=[dict(start=1, end=1.2), dict(start=1.1, end=1.4), dict(start=2, end=2.2)]
        )
        self.assertAlmostEqual(self.doc.duration, 2.4)
        self.doc.undo()
        self.assertEqual(previous, self.doc.data)
        self.use("timeline_insert_black", start=1, duration=0.6)
        self.assertAlmostEqual(self.doc.duration, 3.6)

    def test_edit(self):
        key = self.doc.data["clips"][0]["id"]
        self.use(
            "timeline_update",
            changes=[
                dict(
                    id=key,
                    patch={
                        "source": dict(start=0.5, end=2.5, speed=2),
                        "sceneStyle": {"radius": 27},
                        "audio": {"muted": True},
                    },
                )
            ],
        )
        self.assertEqual(self.doc.duration, 1.0)
        info = self.use("timeline_inspect", ids=[key])["objects"][0]["value"]
        self.assertEqual(info["source"], dict(start=0.5, end=2.5, speed=2))
        self.assertTrue(info["audio"]["muted"])
        self.doc.undo()
        self.use("settings_set", patch={"canvas": {"padding": 8.0}, "audio": {"systemVolume": 0.7}})
        self.assertEqual(self.use("settings_get")["audio"]["system_volume"], 0.7)
        self.use("zoom_add", start=0.1, end=0.5, x=0.4, y=0.3, scale=1.8)
        self.use("motion3d_add", start=0.1, end=0.4, rotationY=17)
        self.use("highlight_add", start=0.5, end=1.5, x=0, y=0.1, width=0.2, height=0.2, style="blur")
        fx = self.doc.data["effects"]
        self.assertEqual(fx[1]["yaw"], 17.0)
        self.assertEqual((fx[2]["space"], fx[2]["x"], fx[2]["y"]), ("source", 0.1, 0.2))
        with self.assertRaises(ValueError):
            self.use("timeline_update", changes=[dict(id=key, patch={"audio": {"path": "bad"}})])

    def test_captions_and_speech_contract(self):
        self.use("subtitles_set", cues=[dict(start=0.2, end=1.0, text="测试", secondary="Test")])
        cue = self.use("subtitles_get")["cues"][0]
        self.use("subtitles_update_text", cues=[dict(id=cue["id"], secondary="Demo")])
        self.use(
            "subtitles_style", fontScale=0.05, bottomMargin=0.05, showsSecondary=False, backgroundOpacity=0.6
        )
        before = self.use("subtitles_get")["cues"][0]
        self.assertEqual(before["size"], 54)
        self.assertEqual(before["second"], "Demo")
        self.assertFalse(before["second_visible"])
        self.assertEqual(before["end"], cue["end"])
        with patch("speech.analysis.analyze") as fn:
            fn.return_value = {"analysisId": "OK"}
            for name in ("audio_transcribe", "audio_analyze_edits", "audio_preview_cuts"):
                self.assertEqual(self.use(name)["analysisId"], "OK")
            fn.return_value = {
                "cues": [dict(id=cue["id"], start=0.23, duration=0.67, text="测试", second="Demo")]
            }
            self.use("subtitles_align_to_speech")
            self.assertEqual(self.doc.data["effects"][0]["size"], 54)
            self.assertAlmostEqual(self.doc.data["effects"][0]["start"], 0.23)
            fn.return_value = {"cues": [dict(start=0.4, duration=0.3, text="分词", second="Words")]}
            self.use("subtitles_set_from_words", analysisId="OK", cues=[{"from": 1, "to": 2}])
            self.assertEqual(self.doc.data["effects"][0]["second"], "Words")
            fn.return_value = {"ranges": [dict(start=1, end=2)]}
            self.use("timeline_cut", analysisId="OK", wordRanges=[{"from": 1, "to": 2}])
            self.assertEqual(self.doc.duration, 2)

    def test_inspection(self):
        points = self.root / "points.jsonl"
        points.write_text(
            json.dumps(dict(time=1.6, location={"x": 0.6, "y": 0.9}, kind="leftClick")), encoding="utf8"
        )
        self.doc.data["clips"][0].update(pointer=str(points), offsets={"pointer": 0.1})
        self.doc.set_speed(self.doc.data["clips"][0], 2)
        events = self.use("pointer_events")["events"]
        self.assertAlmostEqual(events[0]["time"], 0.75)
        for view in ("source", "canvas"):
            reply = self.use("canvas_snapshot", time=0.34, view=view, maxDimension=512)
            self.assertEqual(QImage(reply["path"]).width(), 512)
        sheet = self.use("canvas_review", times=[0.1, 0.3, 1.4])
        self.assertFalse(QImage(sheet["path"]).isNull())
        self.assertEqual(self.doc.position, 0.0)
        self.assertFalse(self.consent.called)

    def test_media(self):
        ids = self.use("media_import", paths=[str(self.audio), str(self.png)])["assets"]
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(self.use("media_list", kind="audio")["assets"]), 1)
        a = self.use("timeline_add_audio", path=ids[0]["path"], start=0.3, kind="voiceover", fadeIn=0.08)
        b = self.use("timeline_add_audio", path=ids[0]["path"], start=0.3, kind="voiceover")
        self.assertEqual(a["id"], b["id"])
        self.use("timeline_add_video", path=str(self.file), start=0, maskShape="圆形", width=0.3)
        self.use("timeline_add_sticker", path=ids[1]["path"], start=0.1, end=0.6, width=0.5)
        self.assertEqual(len(self.doc.data["effects"]), 3)
        out = self.use("audio_export")
        self.assertFalse(out["reused"])
        self.assertTrue(self.use("audio_export")["reused"])
        with av.open(out["path"]) as f:
            self.assertGreater(sum(1 for _ in f.decode(audio=0)), 0)
        self.assertEqual(self.use("template_read")["templates"], [])
        with self.assertRaises(ValueError):
            self.use("template_read", path=str(self.file))

    def test_programme_audio_receipt(self):
        def audio(thread="one", **params):
            return call(self.editor, "audio_export", params, thread=thread)
        self.use("timeline_add_audio", path=str(self.audio), start=.3, kind="voiceover")
        original = audio()
        self.assertFalse(original["reused"])
        self.assertEqual(audio(), original | dict(reused=True))
        self.use("settings_set", patch={"canvas":{"padding":17}})
        copy = self.root / "temporary" / "copy.m4a"
        self.assertTrue(audio(path=str(copy))["reused"])
        source = Path(original["path"])
        self.assertFalse(source.samefile(copy))
        self.assertEqual(source.read_bytes(), copy.read_bytes())
        self.assertEqual(audio()["path"], str(copy))
        copy.write_bytes(b"edited")
        replacement = audio()
        self.assertFalse(replacement["reused"])
        self.assertEqual(copy.read_bytes(), b"edited")
        self.assertFalse(audio("two")["reused"])
        self.assertTrue(audio("two")["reused"])
        item = next(e for e in self.doc.data["effects"] if e["type"] == "audio")
        item["volume"] = .2
        self.assertFalse(audio("two")["reused"])
        with self.assertRaisesRegex(ValueError, "workspace"):
            audio(path=str(Path(__file__).resolve().parent / "outside.m4a"))
        with self.assertRaisesRegex(ValueError, "M4A"):
            audio(path=str(self.root / "outside.mp4"))

    def test_remote_contract_without_network(self):
        with patch("studio.bridge_download.read_https") as fetch:
            fetch.return_value = self.png.read_bytes()
            out = self.use(
                "image_download", url="https://example.org/a.png", sourceURL="https://example.org/photo"
            )
            self.assertEqual(Path(out["path"]).read_bytes(), self.png.read_bytes())
            fetch.return_value = self.audio.read_bytes()
            out = self.use(
                "sound_download",
                url="https://example.org/s.wav",
                sourceURL="https://example.org/s",
                licenseURL="https://creativecommons.org/publicdomain/zero/1.0/",
            )
            self.assertEqual(Path(out["path"]).read_bytes(), self.audio.read_bytes())
            self.assertEqual(fetch.call_count, 2)
        for url in (
            "file:///C:/x",
            "http://example.org",
            "https://user@example.org",
            "https://example.org:123",
        ):
            with self.assertRaises(ValueError):
                endpoint(url)

    def test_cli_boundary(self):
        args = assistant.local_plan("剪掉 0.5 到 1.5 秒", self.doc)
        self.assertEqual(assistant.simulate(self.doc, args["edits"]).duration, 2)
        original = deepcopy(self.doc.data)
        with self.assertRaises(ValueError):
            assistant.simulate(
                self.doc, [{"op": "split", "start": 1}, {"op": "add", "type": "text", "path": "x"}]
            )
        self.assertEqual(self.doc.data, original)
        self.assertNotIn(str(self.file), str(assistant.snapshot(self.doc)))
        with patch("studio.assistant.subprocess.Popen") as popen:
            p = popen.return_value
            p.communicate.return_value = (b'{"reply":"ok","edits":[]}', b"")
            p.returncode = 0
            reply = assistant.cli_reply("codex", sys.executable, "synthetic", self.root, lambda: False)
            self.assertEqual(reply["reply"], "ok")
            self.assertNotIn("synthetic", str(popen.call_args))
            self.assertEqual(p.communicate.call_args.args[0], b"synthetic")
            assistant.cli_reply("codex", sys.executable, "synthetic", self.root, lambda: False,
                                model="selected-model", effort="persistent")
            argv=popen.call_args.args[0]
            self.assertEqual(argv[argv.index("--model")+1],"selected-model")
            self.assertIn('model_reasoning_effort="persistent"',argv)
            with self.assertRaises(ValueError):
                assistant.cli_reply("codex", sys.executable, "synthetic", self.root, lambda: False,
                                    effort='high" --other')

    def test_turn_only_cli_parameters_and_literal_reply(self):
        folder = self.root / "临时会话"
        text = '{"edits":[{"op":"split","start":1}]}'
        with patch("studio.assistant.subprocess.Popen") as popen:
            p = popen.return_value
            p.communicate.return_value = (text.encode(), b"")
            p.returncode = 0
            for client in ("codex","claude"):
                result=assistant.cli_reply(client,sys.executable,"fixture request",self.root,lambda:False,
                                           endpoint=folder)
                self.assertEqual(result,dict(reply=text,edits=[]))
                argv=popen.call_args.args[0]
                self.assertNotIn("fixture request",str(argv))
                self.assertNotIn("bridge.json",str(argv))
                if client=="claude":
                    config=json.loads(argv[argv.index("--mcp-config")+1])
                    self.assertIn("--strict-mcp-config",argv)
                    self.assertEqual(list(config["mcpServers"]),["dogsc"])
                    args=config["mcpServers"]["dogsc"]["args"]
                else:
                    self.assertIn("--ignore-user-config",argv)
                    self.assertIn("mcp_servers.dogsc.tool_timeout_sec=900",argv)
                    args=json.loads(next(s.split("=",1)[1] for s in argv if s.startswith("mcp_servers.dogsc.args=")))
                self.assertEqual(args[-3:],["--mcp","--data-dir",str(folder.resolve())])

    def test_event_placement(self):
        result = self.use("sound_create", name="click", events=[dict(type="click", at=0.01)], start=0.12)
        self.assertTrue(Path(result["path"]).is_file())
        self.assertEqual(self.doc.lookup(result["id"])["audio_kind"], "effect")
        self.doc.undo()
        self.assertEqual(self.doc.data["effects"], [])

    @unittest.skipUnless(os.environ.get("DOGSC_TEST_WEB") == "1", "Opt-in QtWebEngine subprocess")
    def test_html(self):
        self.doc.data["fps"] = 12
        source = '<body style="background:#397743"></body>'
        params = dict(html=source, name="Test", placement="overlay", start=0.5, duration=0.3)
        out = self.use("html_create", **params)
        self.assertEqual(self.use("html_create", **params)["id"], out["id"])
        self.assertEqual(self.use("template_read", path=out["path"])["duration"], 0.3)
        frames = self.use("html_preview", path=out["path"], times=[0.05, 0.1])["frames"]
        self.assertEqual(len(frames), 2)
        updated = self.use("html_update", id=out["id"], html=source.replace("397743", "477743"))
        self.assertNotEqual(updated["path"], out["path"])
        self.assertEqual(updated["id"], out["id"])
        self.doc.undo()
        self.assertEqual(self.doc.selected()[0]["html_path"], out["path"])
        self.use("html_create", **(params | {"placement": "main"}))
        self.assertAlmostEqual(self.doc.duration, 3.3)
