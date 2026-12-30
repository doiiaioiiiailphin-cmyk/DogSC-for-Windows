"""Production MotionEditor and isolated offline HTML round-trips.

python -B tests/test_motion_editor.py --render
All video and HTML here are synthetic. The widgets remain offscreen.
"""

# ruff: noqa: E402
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import av
from PySide6.QtCore import QEventLoop, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from motion import (
    MotionDocument,
    inspect_motion,
    prepare_project_motion,
    render_motion,
    revise_motion,
)
from motion.placement import Placement, frame_time
from studio.motion_editor import _updated


RENDER = "--render" in sys.argv or os.environ.get("DOGSC_TEST_MOTION") == "1"
if "--render" in sys.argv:
    sys.argv.remove("--render")
VISUAL = "--visual" in sys.argv
LOCALE = "en" if "--english" in sys.argv else "zh"
for option in ("--visual","--english"):
    if option in sys.argv:
        sys.argv.remove(option)
RESOURCES = ROOT.parent / "dogsc" / "Resources"
PROJECT = dict(width=480, height=270, fps=6)
HTML = """
<meta name="dogsc-duration" content="0.5">
<script type="application/json" id="dogsc-params">{"label":"First","Color":"#112233"}</script>
<script type="application/json" id="dogsc-camera-slot">{"x":0.1,"y":0.2,"width":0.2,
"height":0.4,"aspect":1.5,"radius":0.2,"aboveGraphics":true,"contentScale":1.2}</script>
<style>
body{margin:0}section{position:absolute;left:20vw;top:20vh;width:60vw;height:60vh;background:white}
#caption{position:absolute;left:10vw;top:20vh;font:400 100px Arial;color:var(--Color)}
aside{position:absolute;left:2vw;top:3vh;font:400 48px Arial;color:white}
</style>
<body><section data-name="Panel"><div data-name="Title" data-param="label" id="caption"
data-split="chars"></div></section><aside>count</aside><script>
window.dogsc = {seek(t) {
  document.querySelector('aside').textContent = 'n='+Math.round(t*100);
  document.querySelector('section').style.transform='translateX('+ (t*20) +'vw)';
  if (window.open || window.WebSocket || window.RTCPeerConnection) throw Error();
}};
</script></body>
"""


def wait_for(predicate, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        loop = QEventLoop()
        QTimer.singleShot(20, loop.quit)
        loop.exec()
    return False


class Logic(unittest.TestCase):
    def test_sparse_restore(self):
        original = {
            "#one": {"text": "Existing", "scale": 2.0},
            "#two": {"hidden": True},
        }
        out = _updated(
            original,
            {
                "#one": {"text": "", "scale": 1.0, "fontWeight": 400},
                "#two": {"hidden": False},
            },
        )
        self.assertEqual(out, {"#one": {"fontWeight": 400}})
        self.assertEqual(original["#one"]["scale"], 2.0)

    def test_camera_metadata_and_reopen(self):
        doc = MotionDocument.parse(HTML)
        self.assertEqual(doc.camera_slot["source"], "camera")
        self.assertEqual(doc.camera_slot["contentScale"], 1.2)
        page = doc.standalone(RESOURCES)
        self.assertEqual(MotionDocument.parse(page).camera_slot, doc.camera_slot)
        self.assertEqual(page.count('id="dogsc-camera-slot"'), 1)
        invalid = HTML.replace('"x":0.1', '"x":1')
        self.assertIsNone(MotionDocument.parse(invalid).camera_slot)

    def test_transformed_hit_testing_and_trim(self):
        page = dict(key="background", kind="background", x=0, y=0, w=1920, h=1080)
        label = dict(key="caption", kind="text", x=200, y=110, w=190, h=90)
        parent = dict(key="panel", kind="box", x=150, y=80, w=340, h=170)
        frame = QRectF(5, 10, 640, 360)
        item = {
            "start": 1.0,
            "duration": 3,
            "in": 0.25,
            "speed": 1.5,
            "w": 0.6,
            "h": 0.6,
            "x": 0.5,
            "y": 0.5,
            "mirror": True,
            "rotation": 12,
        }
        place = Placement(frame, item, page, 1.25)
        pos = place.map.map(QPointF(240, 155))
        self.assertEqual(place.pick([page, parent, label], pos, {}), "caption")
        self.assertEqual(
            place.pick([page, parent, label], pos, {"caption": {"hidden": True}}),
            "panel",
        )
        change = place.css_delta(
            place.map.map(QPointF(34, 20)) - place.map.map(QPointF(14, 10))
        )
        self.assertAlmostEqual(change.x(), 20.0)
        self.assertAlmostEqual(change.y(), 10.0)
        self.assertEqual(frame_time(PROJECT, item, 1.25), 0.5)

    def test_invalid_project_remains_editable(self):
        with TemporaryDirectory() as td:
            cache = Path(td)
            path = cache / "a.html"
            path.write_text(
                '<script src="file:///forbidden.js"></script>', encoding="utf8"
            )
            project = PROJECT | dict(
                effects=[dict(type="motion", html_path=str(path), path="")]
            )
            before = deepcopy(project)
            with patch("motion.render._invoke") as renderer:
                warning = prepare_project_motion(project, RESOURCES, cache)
            self.assertTrue(warning)
            self.assertEqual(before, project)
            self.assertFalse(renderer.called)


@unittest.skipUnless(RENDER, "Use --render to run with a sandboxed Chromium worker")
class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("Qt offscreen platform required")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.original = self.folder / "页面.dmhtml"
        self.original.write_text(HTML, encoding="utf8")

    def test_worker_tracks_timing_and_revisions(self):
        item = dict(
            type="motion",
            start=1.5,
            duration=0.4,
            path="",
            html_path=str(self.original),
        )
        project = PROJECT | dict(effects=[item, item | {"start": 3.4}])
        self.assertEqual(prepare_project_motion(project, RESOURCES, self.folder), [])
        self.assertEqual(item["cameraSlot"]["radius"], 0.2)
        self.assertEqual(item["path"], project["effects"][1]["path"])
        self.assertEqual(project["effects"][1]["start"], 3.4)
        before = inspect_motion(PROJECT, RESOURCES, item, 0.0)
        keys = {row["key"]: row for row in before}
        # HTMLMotion.swift keeps the computed background's RGB components
        # even for transparent black. Ordinary transparent elements stay nil.
        self.assertEqual(keys["background"]["fill"], "#000000")
        self.assertIsNone(keys["#caption"]["fill"])
        self.assertEqual(keys["#caption"]["text"], "First")
        self.assertEqual(keys["#caption"]["color"], "#112233")
        self.assertEqual(keys["#caption"]["fontWeight"], 400)
        self.assertEqual(keys["path:1"]["text"], "n=0")
        edits = {
            "#caption": dict(
                text="New",
                color="#AA4488",
                fontFamily="Arial",
                fontWeight=700,
                scale=1.25,
            ),
            "path:1": dict(text="Time", hidden=True),
            "name:Panel": dict(fill="#33CC88"),
        }
        revised, measured = revise_motion(
            PROJECT, RESOURCES, self.folder, item, edits=edits, measure_time=1 / 3
        )
        self.assertNotEqual(revised["path"], item["path"])
        self.assertEqual(revised["duration"], 0.4)
        self.assertEqual(revised["start"], 1.5)
        rows = {row["key"]: row for row in measured}
        self.assertEqual(rows["#caption"]["color"], "#AA4488")
        self.assertEqual(rows["#caption"]["text"], "New")
        self.assertEqual(rows["#caption"]["fontWeight"], 700)
        self.assertEqual(rows["path:1"]["text"], "Time")
        self.assertFalse(rows["path:1"]["visible"])
        self.assertGreater(rows["name:Panel"]["x"], keys["name:Panel"]["x"] + 90)
        with av.open(revised["path"]) as movie:
            frame = next(movie.decode(video=0)).to_ndarray(format="rgba")
            self.assertEqual(list(frame[76, 125]), [51, 204, 136, 255])
            self.assertEqual(int(frame[-1, -1, 3]), 0)
        reset, rows = revise_motion(
            PROJECT, RESOURCES, self.folder, revised, edits={}, measure_time=0.0
        )
        self.assertEqual(rows, before)
        self.assertFalse(
            MotionDocument.parse(Path(reset["html_path"]).read_text("utf8")).edits
        )
        self.assertEqual(self.original.read_text("utf8"), HTML)

    def _configure(self, host):
        from studio.theme import configure
        host.settings.setValue("ui/language", LOCALE)
        host.settings.setValue("ui/theme", "light")
        configure(host.resources, LOCALE, "light")
        host.settings.setValue("edit/autosave", False)
        host.settings.setValue("cache/enabled", False)
        host.settings.setValue("onboarding.tour.editor.completed", True)
        host.settings.setValue("onboarding.editor.exportPreferences.v1.seen", True)

    def _shot(self, editor, name):
        if not VISUAL:
            return
        target = ROOT / ".build" / "visual" / "motion" / LOCALE
        target.mkdir(parents=True, exist_ok=True)
        QApplication.processEvents()
        QTest.qWait(85)
        self.assertTrue(editor.motion_editor.toolbar.isVisible())
        self.assertTrue(editor.motion_editor.toolbar.grab().save(str(target/(name+"-toolbar.png"))))
        self.assertTrue(editor.grab().save(str(target/(name+".png"))))
        area = editor.inspector.viewport.verticalScrollBar()
        old = area.value()
        for i, fraction in enumerate((0, .5, 1)):
            area.setValue(round(fraction*area.maximum()))
            QApplication.processEvents()
            self.assertTrue(editor.inspector.grab().save(str(target/(name+"-inspector-"+str(i)+".png"))))
        area.setValue(old)

    def test_untyped_main_track_html(self):
        from app import Host
        from studio import storage
        from studio.editor import Editor
        from studio.document import Document, track

        rendered = render_motion(PROJECT, RESOURCES, self.folder, self.original)
        video = Path(rendered["path"])
        loaded, _, _ = storage.load(video)
        item = loaded["clips"][0]
        item.update({k: v for k, v in rendered.items() if k not in ("type", "x", "y", "w", "h")})
        item.update(crop=[.08, .04, .84, .84])
        item["style"].update(mirror=True, rotation=90, padding=10)
        doc = Document(loaded)
        doc.choose(doc.data["clips"][0])
        host = Host(self.app, self.folder / "prefs", self.folder / "recordings")
        self._configure(host)
        editor = Editor(host, doc, None, video)
        editor.monitor.output.setMuted(True)
        editor.resize(1560, 1020)
        editor.show()
        editor.changed_selection()
        ui = editor.motion_editor
        try:
            self.assertTrue(wait_for(lambda: ui.elements), editor.toast.text())
            self.assertEqual(editor.inspector.page, "clip")
            place = ui.placement()
            self.assertIsNotNone(place)
            point = place.rect(ui.element("#caption")).center().toPoint()
            QTest.mouseClick(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(ui.selected, {"#caption"})
            self.assertTrue(ui.toolbar.isVisible())
            self.assertIn("element.text", editor.inspector.inputs)
            self._shot(editor,"main-track")
            self.assertTrue(ui.change("#caption", "text", "主轨"))
            edited = doc.data["clips"][0]
            self.assertEqual(track(edited), "screen")
            self.assertFalse({"type", "x", "w", "h", "y"}.intersection(edited))
            self.assertEqual(edited["elementEdits"]["#caption"]["text"], "主轨")
            self.assertNotEqual(edited["path"], str(video))
            doc.undo()
            self.assertEqual(doc.data["clips"][0]["path"], str(video))
            doc.undo(True)
            target = self.folder / "main.dogscproject"
            storage.save(doc.data, target, create=True)
            reopened, _, notes = storage.load(target)
            self.assertEqual(notes, [])
            saved = reopened["clips"][0]
            self.assertEqual(track(saved), "screen")
            self.assertEqual(saved["elementEdits"]["#caption"]["text"], "主轨")
            self.assertTrue(Path(saved["html_path"]).is_relative_to(target))
        finally:
            editor._force = True
            editor.close()
            host.shell.shutdown()

    def test_actual_canvas_inspector_undo_save_reopen(self):
        from app import Host
        from studio import storage
        from studio.editor import Editor
        from studio.document import Document
        from test_storage import make_video

        video = self.folder / "take.mp4"
        make_video(video, 480, 270, 4, 6)
        loaded, _, _ = storage.load(video)
        doc = Document(loaded)
        effect = render_motion(PROJECT, RESOURCES, self.folder, self.original)
        effect["html_name"] = self.original.name
        doc.add_effect("motion", **{k: v for k, v in effect.items() if k != "type"})
        host = Host(self.app, self.folder / "prefs", self.folder / "recordings")
        self._configure(host)
        editor = Editor(host, doc, None, video)
        editor.monitor.output.setMuted(True)
        editor.resize(1560, 1020)
        editor.show()
        editor.changed_selection()
        ui = editor.motion_editor
        try:
            self.assertTrue(wait_for(lambda: ui.elements), editor.toast.text())
            place = ui.placement()
            point = place.rect(ui.element("#caption")).center().toPoint()
            QTest.mouseClick(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(ui.selected, {"#caption"})
            self.assertIn("element.text", editor.inspector.inputs)
            self.assertTrue(ui.toolbar.isVisible())
            self._shot(editor,"overlay")
            pointer = point + QPointF(25, 12).toPoint()
            original = doc.selected()[0]["path"]
            count = len(doc.undo_stack)
            QTest.mousePress(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseMove(ui.canvas, pointer)
            self.assertTrue(wait_for(lambda: ui.preview_visible))
            self.assertEqual(doc.selected()[0]["path"], original)
            self.assertEqual(len(doc.undo_stack), count)
            QTest.keyClick(ui.canvas, Qt.Key.Key_Escape)
            QTest.mouseRelease(ui.canvas, Qt.MouseButton.LeftButton, pos=pointer)
            self.assertFalse(ui.preview_visible)
            self.assertTrue(ui.offset.isNull())
            self.assertEqual(doc.selected()[0]["path"], original)
            QTest.mousePress(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseMove(ui.canvas, pointer)
            QTest.mouseRelease(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(len(doc.undo_stack), count)
            QTest.mousePress(ui.canvas, Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseRelease(ui.canvas, Qt.MouseButton.LeftButton, pos=pointer)
            self.assertEqual(len(doc.undo_stack), count + 1)
            self.assertGreater(ui.edits()["#caption"]["dx"], 0)
            doc.undo()
            self.assertEqual(doc.selected()[0]["path"], original)
            tools = ui.toolbar.findChildren(QToolButton)
            self.assertEqual(
                [b.property("glyph") for b in tools], ["pencil", "bold", "eye"]
            )
            original = doc.selected()[0]["path"]
            size = len(doc.undo_stack)
            QTest.mouseClick(tools[0], Qt.MouseButton.LeftButton)
            self.assertTrue(ui.inline.isVisible())
            ui.inline.setText("Cancel")
            QTest.keyClick(ui.inline, Qt.Key.Key_Escape)
            self.assertEqual(doc.selected()[0]["path"], original)
            field = editor.inspector.inputs["element.text"]
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, "cancel")
            QTest.keyClick(field, Qt.Key.Key_Escape)
            self.assertEqual(field.text(), "First")
            self.assertEqual(len(doc.undo_stack), size)
            field.setFocus()
            field.selectAll()
            ime = QInputMethodEvent()
            ime.setCommitString("修改文字")
            QApplication.sendEvent(field, ime)
            self.assertEqual(field.text(), "修改文字")
            self.assertEqual(len(doc.undo_stack), size)
            QTest.keyClick(field, Qt.Key.Key_Return)
            self.assertEqual(len(doc.undo_stack), size + 1)
            self.assertEqual(ui.element("#caption")["text"], "修改文字")
            revised = doc.selected()[0]["path"]
            self.assertNotEqual(revised, original)
            doc.undo()
            self.assertEqual(doc.selected()[0]["path"], original)
            self.assertEqual(ui.element("#caption")["text"], "First")
            doc.undo(True)
            self.assertEqual(doc.selected()[0]["path"], revised)
            self.assertEqual(ui.element("#caption")["text"], "修改文字")
            bold = ui.toolbar.findChild(QToolButton, "motionBold")
            self.assertIsNotNone(bold)
            QTest.mouseClick(bold, Qt.MouseButton.LeftButton)
            self.assertEqual(ui.element("#caption")["fontWeight"], 700)
            self._shot(editor,"overlay-edited")
            chip = editor.inspector.inputs["element.color"]
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            popup = chip.popup
            self.assertTrue(popup.isVisible())
            edit = popup.content.edit
            edit.setFocus()
            edit.selectAll()
            source_before = doc.selected()[0]["path"]
            QTest.keyClicks(edit, "#8822CC")
            self.assertEqual(popup.content.value, "#8822CC")
            self.assertTrue(wait_for(lambda: ui.preview_visible))
            self.assertEqual(doc.selected()[0]["path"], source_before)
            popup.close()
            self.assertEqual(ui.element("#caption")["color"], "#8822CC")
            QTest.keyClick(ui.canvas, Qt.Key.Key_Delete)
            self.assertTrue(ui.edits()["#caption"]["hidden"])
            self.assertEqual(len(doc.data["effects"]), 1)
            self.assertFalse(ui.element("#caption")["visible"])
            from studio.motion_editor import _Layer
            row = editor.inspector.inputs["layers"].findChild(_Layer,"motionLayer.#caption")
            self.assertTrue(row.hidden)
            self.assertIsNotNone(row.restore_button)
            row.restore_button.click()
            self.assertTrue(ui.element("#caption")["visible"])
            doc.undo()
            self.assertFalse(ui.element("#caption")["visible"])
            doc.undo()
            self.assertTrue(ui.element("#caption")["visible"])
            item = doc.selected()[0]
            ui.select({"#caption"})
            item.update(w=0.35, h=0.35, x=0.2, y=0.6, duration=0.25)
            ui.restore_layout()
            self.assertEqual(
                [item[k] for k in ("x", "y", "w", "h", "duration")],
                [0.5, 0.5, 1.0, 1.0, 0.5],
            )
            self.assertTrue(editor.inspector.parent_page.isVisible())
            self.assertEqual(editor.inspector.title.text(), "Title")
            from studio.inspector import ValueBox
            panel = editor.inspector
            self.assertTrue(wait_for(lambda: panel.inputs["element.rotation"].isVisible()))
            bar = panel.inputs["element.rotation"]
            spin = next(f for f in panel.content.findChildren(ValueBox) if getattr(f,"bar",None) is bar)
            panel.viewport.ensureWidgetVisible(spin)
            self.assertTrue(spin.isVisible())
            index = len(doc.undo_stack)
            was = item["path"]
            QTest.mouseClick(spin, Qt.MouseButton.LeftButton)
            entry = spin.readout.draft
            self.assertTrue(entry.isVisible())
            QTest.keyClicks(entry, "-3.5")
            self.assertEqual(bar.value(), -4)
            self.assertTrue(wait_for(lambda: ui.preview_visible))
            self.assertEqual(len(doc.undo_stack),index)
            self.assertEqual(item["path"], was)
            self.assertIsNone(doc._gesture)
            entry.selectAll()
            QTest.keyClicks(entry, "181")
            QTest.keyClick(entry, Qt.Key.Key_Return)
            self.assertTrue(spin.readout.invalid and spin.readout.active)
            QTest.keyClick(entry, Qt.Key.Key_Escape)
            self.assertEqual(bar.value(), 0)
            self.assertFalse(ui.preview_visible)
            self.assertEqual(len(doc.undo_stack),index)
            QTest.mouseClick(spin, Qt.MouseButton.LeftButton)
            QTest.keyClicks(entry, "-3.5")
            QTest.keyClick(entry, Qt.Key.Key_Return)
            self.assertEqual(len(doc.undo_stack),index+1)
            self.assertEqual(ui.edits()["#caption"]["rotation"], -4)
            self.assertEqual(doc.selected()[0]["id"], item["id"])
            QTest.mouseClick(panel.parent_page,Qt.MouseButton.LeftButton)
            self.assertFalse(ui.selected)
            self.assertTrue(panel.parent_page.isHidden())
            self.assertEqual(doc.selected()[0]["id"], item["id"])
            target = self.folder / "save.dogscproject"
            storage.save(doc.data, target, create=True)
            reopened, origin, notes = storage.load(target)
            self.assertEqual(notes, [])
            saved = reopened["effects"][0]
            self.assertTrue(Path(saved["path"]).is_relative_to(target))
            self.assertTrue(Path(saved["html_path"]).is_relative_to(target))
            self.assertEqual(saved["elementEdits"]["#caption"]["text"], "修改文字")
            new_rows = inspect_motion(PROJECT, RESOURCES, saved, 0.0)
            self.assertEqual(
                next(e["text"] for e in new_rows if e["key"] == "#caption"), "修改文字"
            )
        finally:
            editor._force = True
            editor.close()
            host.shell.shutdown()
            QTest.qWait(300)


if __name__ == "__main__":
    unittest.main(verbosity=2)
