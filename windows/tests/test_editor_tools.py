"""Synthetic editor toolbar interactions. Offscreen, no input device access."""

import os
import sys
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from formats import build_mac, load_mac
from formats.common import PRIMARY
from studio.canvas_ratio import (LANDSCAPE, PORTRAIT, CanvasRatio, caption,
                                 oriented, pair, preset, set_ratio)
from studio.document import Document, new_clip, new_project, uid
from studio.editor_tools import EditorActionMenu, review_speed, timeline_add
from studio.marker_menu import MarkerCard, mark, current, remove, timestamp
from studio.timeline_markers import display_name,progress_ticks
from studio.theme import ink, tr
from test_engine_video import make_video

app = QApplication.instance() or QApplication([])
click = Qt.MouseButton.LeftButton


def anchor_for(test, y=100):
    # Keep the owner alive while Qt delivers the frameless popup's close,
    # focus-out and deferred-delete events, as the editor's event loop does.
    anchor = QWidget()
    anchor.setGeometry(300, y, 28, 28)
    anchor.show()
    QTest.qWait(5)

    def dispose():
        anchor.close()
        QTest.qWait(5)
        anchor.deleteLater()
        QTest.qWait(5)

    test.addCleanup(dispose)
    return anchor


def project():
    return Document(new_project("Fixture", [new_clip("test.mp4", 2.), new_clip("test.mp4", 3.)], 1920, 1080, 30))


class Markers(unittest.TestCase):
    def test_ticks_and_localized_defaults(self):
        # EditorMonitorViewMode.swift:182–198. One tick per 3pt and nearest
        # ties away from zero, including marks at the very end of a range.
        points=[dict(start=t) for t in [0,1,2,2.5,5,6,12,100]]
        self.assertEqual(progress_ticks(points,100,102),(0,3,6,12,100))
        self.assertEqual(progress_ticks(points,100,1),(0,))
        self.assertEqual(progress_ticks(points,0,102),())
        item=dict(implicit_name=True,number=8,text="标记 8")
        with patch("studio.theme.tr",return_value="Marker %d"):
            self.assertEqual(display_name(item),"Marker 8")
            item.pop("implicit_name")
            self.assertEqual(display_name(item),"标记 8")

    def test_toggle_at_cut(self):
        doc = project()
        a = mark(doc, 1.998)
        self.assertIs(a, current(doc, 1.993))
        self.assertIsNone(current(doc, 2.))
        mark(doc, 2.)
        self.assertEqual(len(doc.data["markers"]), 2)
        mark(doc, 2.01)
        self.assertEqual(doc.data["markers"], [a])
        doc.undo()
        self.assertEqual(len(doc.data["markers"]), 2)
        doc.undo(redo=True)
        self.assertEqual(len(doc.data["markers"]), 1)
        doc.data["locks"].append("marker")
        with self.assertRaises(ValueError):
            mark(doc, 1.998)
        self.assertEqual(doc.data["markers"], [a])

    def test_remove_imported_occurrences_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            screen = folder / "media/screen-0001.mp4"
            screen.parent.mkdir()
            make_video(screen)
            source = dict(id=PRIMARY, name="Imported", path="media/screen-0001.mp4",
                          markers=[dict(id=uid(), type="marker", start=t, duration=0., text=n)
                                   for t,n in ((.3,"cut"),(1.2,"hidden"))])
            clips = [new_clip(source["path"], .6, source_id=PRIMARY) for _ in range(2)]
            graph = new_project("Fixture", clips, 320, 180, recordings=[source])
            path = folder / "project.json"
            native = build_mac(graph, folder=folder)
            path.write_text(json.dumps(native), encoding="utf8")
            data, warnings = load_mac(path, json.loads(path.read_text(encoding="utf8")))
            self.assertEqual(warnings, [])
            self.assertEqual(len(data["markers"]), 2)
            doc = Document(data)
            for keyboard in (False, True):
                item = doc.data["markers"][1]
                doc.choose(item)
                if keyboard:
                    doc.delete()
                else:
                    remove(doc, item)
                self.assertFalse(doc.data["markers"])
                self.assertEqual(len(doc.data["recordings"][0]["markers"]), 1)
                self.assertEqual(doc.selection, [])
                serialized = deepcopy(doc.data)
                for c in serialized["clips"] + serialized["recordings"]:
                    c["path"] = "media/screen-0001.mp4"
                serialized["assets"] = ["media/screen-0001.mp4"]
                encoded = build_mac(serialized, folder=folder)
                path.write_text(json.dumps(encoded), encoding="utf8")
                data, warnings = load_mac(path, json.loads(path.read_text(encoding="utf8")))
                self.assertEqual(data["markers"], [])
                self.assertEqual([m["name"] for m in encoded["recordingMarkers"]], ["hidden"])
                doc.undo()
                self.assertEqual(len(doc.data["markers"]), 2)
                self.assertEqual(len(doc.data["recordings"][0]["markers"]), 2)

    def test_source_marker_repeated_range_and_reopen(self):
        # EditorTimelineRecordingMarkers.swift:30,35-43,72. Only the marker
        # address follows the source. Its output span can cross a cut.
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            screen = folder / "media/screen-0001.mp4"
            screen.parent.mkdir()
            make_video(screen)
            source = dict(id=PRIMARY, name="Imported", path="media/screen-0001.mp4",
                          markers=[dict(id=uid(), start=.3, duration=.4, number=7),
                                   dict(id=uid(), start=1.2, duration=0., number=12, text="hidden")])
            clips = [new_clip(source["path"], .3, source_id=PRIMARY, speed=2.) for _ in range(2)]
            native = build_mac(new_project("Fixture", clips, 320, 180, recordings=[source]), folder=folder)
            path = folder / "project.json"
            path.write_text(json.dumps(native), encoding="utf8")
            data, warnings = load_mac(path, native)
            self.assertEqual(warnings, [])
            doc = Document(data)
            first, second = doc.data["markers"]
            self.assertEqual(first["duration"], .4)
            self.assertAlmostEqual(second["duration"], .15)
            self.assertEqual(second["range_duration"], .4)
            self.assertEqual(first["number"], 7)
            self.assertNotIn("name", native["recordingMarkers"][0])
            with doc.edit("rename"):
                doc.update_marker(second, text="  Range  ")
            self.assertEqual([m["text"] for m in data["markers"]], ["Range", "Range"])
            with doc.edit("move"):
                doc.update_marker(second, start=.4)
            self.assertIs(second, data["markers"][1])
            self.assertAlmostEqual(data["markers"][0]["start"], .1)
            self.assertAlmostEqual(data["recordings"][0]["markers"][0]["start"], .2)
            doc.set_speed(doc.data["clips"][0], 1.)
            self.assertAlmostEqual(data["markers"][0]["start"], .2)
            self.assertAlmostEqual(data["markers"][1]["start"], .7)
            self.assertEqual(data["markers"][0]["duration"], .4)
            item = mark(doc, .05)
            self.assertEqual(item["number"], 13)
            self.assertEqual(len(data["markers"]), 4)
            serialized = deepcopy(doc.data)
            for c in serialized["clips"] + serialized["recordings"]:
                c["path"] = source["path"]
            serialized["assets"] = [source["path"]]
            encoded = build_mac(serialized, folder=folder)
            self.assertEqual(sorted(m["number"] for m in encoded["recordingMarkers"]), [7,12,13])
            marker = next(m for m in encoded["recordingMarkers"] if m["number"] == 7)
            self.assertEqual(marker["duration"], .4)
            self.assertAlmostEqual(marker["sourceTime"], .2)
            path.write_text(json.dumps(encoded), encoding="utf8")
            restored, warnings = load_mac(path, encoded)
            self.assertEqual(warnings, [])
            self.assertEqual([m["number"] for m in restored["markers"]], [13,7,13,7])
            self.assertEqual([m["text"] for m in restored["markers"] if m["number"] == 7], ["Range"]*2)

    def test_range_trim_and_source_move(self):
        clip = new_clip("clip.mp4", 3., source_id=PRIMARY, source_duration=3.)
        iid = uid()
        inserted = new_clip("insert.mp4", 2., inserted_id=iid)
        doc = Document(new_project("Fixture", [clip, inserted], 320, 180,
                                   recordings=[dict(id=PRIMARY, markers=[])]))
        item = mark(doc, 2., 2.)
        doc.trim(clip, 1., False)
        self.assertFalse(doc.data["markers"])
        doc.trim(clip, 3., False)
        item, = doc.data["markers"]
        self.assertEqual((item["start"], item["duration"]), (2., 2.))
        with doc.edit("move"):
            doc.update_marker(item, start=3.75)
        self.assertEqual(doc.data["recordings"][0]["markers"], [])
        self.assertEqual(doc.data["inserted_markers"][iid][0]["start"], .75)
        self.assertEqual(item["duration"], 1.25)
        with doc.edit("stretch"):
            doc.update_marker(item, start=1.5, duration=.25)
        self.assertEqual(doc.data["inserted_markers"][iid], [])
        self.assertEqual(item["duration"], .25)
        self.assertNotIn("range_duration", item)
        doc.undo()
        self.assertEqual(doc.data["inserted_markers"][iid][0]["duration"], 2.)
        doc.clear_markers()
        self.assertFalse(doc.data.get("inserted_markers"))

    def test_card_geometry_toggle_and_scroll(self):
        doc = project()
        editor = SimpleNamespace(doc=doc, _shortcuts={}, invoke=lambda _:mark(doc,doc.position))
        anchor = anchor_for(self)
        card = MarkerCard(editor)
        pop = card.show_at(anchor,edge="top")
        self.addCleanup(pop.close)
        self.assertEqual((pop.width(),pop.height()),(274,124))
        card.toggle.click()
        self.assertEqual((pop.width(),pop.height()),(274,143))
        self.assertEqual(card.rows[0].stamp,"00:00.00")
        doc.position = 2.25
        card.toggle.click()
        self.assertEqual((pop.width(),pop.height()),(274,187))
        card.rows[1].trash.click()
        self.assertEqual(len(doc.data["markers"]),1)
        item = mark(doc, 1.5, 2.75)
        self.assertEqual(timestamp(item),"00:01.50–00:04.25")
        for i in range(1,11):
            mark(doc, i * .1)
        card.rebuild()
        self.assertEqual(pop.width(),338)
        self.assertEqual(card.scroll.height(),261)
        self.assertGreater(card.scroll.verticalScrollBar().maximum(),0)


class Ratio(unittest.TestCase):
    def test_numbers(self):
        for invalid in ("0","-1","inf","-inf","nan","", "1e400", "90"):
            self.assertIsNone(pair(invalid,1))
        self.assertEqual(pair("0.1","1"),(.1,1.))
        self.assertEqual(pair("10.0","1"),(10.,1.))
        self.assertEqual(caption({"ratio":"自定义","custom_ratio":[2,3]}),"2:3")
        self.assertEqual(caption({"ratio":"自定义","custom_ratio":[1920,1080]}),tr("自定义"))

    @patch("studio.media.probe",return_value={"width":1920,"height":1080})
    def test_orientation_partner_and_undo(self, _probe):
        for (wide,_),(tall,_) in zip(LANDSCAPE, PORTRAIT):
            doc = project()
            self.assertTrue(set_ratio(doc,wide))
            self.assertEqual(preset(doc.data),wide)
            cmd=oriented(doc.data,True)
            if wide=="1:1":
                self.assertIsNone(cmd)
                continue
            self.assertTrue(set_ratio(doc,*cmd))
            self.assertEqual(preset(doc.data),tall)
            self.assertLess(doc.data["width"],doc.data["height"])
            self.assertLessEqual(doc.data["height"],1080)
            doc.undo()
            self.assertEqual(preset(doc.data),wide)
            doc.undo(redo=True)
            set_ratio(doc,*oriented(doc.data,False))
            self.assertEqual(preset(doc.data),wide)
        set_ratio(doc,"自定义",(1.45,1.0))
        self.assertIsNone(oriented(doc.data,True))
        set_ratio(doc,"适应")
        self.assertEqual(doc.data["custom_ratio"],[1.45,1.])
        self.assertEqual((doc.data["width"],doc.data["height"]),(1920,1080))

    @patch("studio.media.probe",return_value={"width":1920,"height":1080})
    def test_custom_fields_and_return(self, _probe):
        doc = project()
        panel = CanvasRatio(SimpleNamespace(doc=doc,ratio=lambda *args:set_ratio(doc,*args)))
        anchor = anchor_for(self,450)
        pop = panel.show_at(anchor)
        self.addCleanup(pop.close)
        self.assertEqual((pop.width(),pop.height()),(260,296))
        panel.orientation[1].click()
        self.assertEqual(panel.rows[1].text(),"9:16")
        panel.rows[-1].click()
        self.assertEqual((pop.width(),pop.height()),(260,335))
        panel.fields[0].setText("nan")
        self.assertFalse(panel.apply.isEnabled())
        panel.fields[0].setText("4.125")
        panel.fields[1].setText("2.32")
        self.assertTrue(panel.apply.isEnabled())
        QTest.keyClick(panel.fields[1], Qt.Key.Key_Return)
        self.assertEqual(doc.data["custom_ratio"],[4.125,2.32])
        self.assertEqual(pop.height(),296)
        self.assertEqual(doc.data["ratio"],"自定义")


class Toolbar(unittest.TestCase):
    def test_actions(self):
        anchor = anchor_for(self)
        actions = []
        monitor = SimpleNamespace(rate=1., rate_btn=anchor, set_rate=actions.append)
        pop = review_speed(monitor)
        self.assertEqual(pop.width(),180)
        self.assertEqual(pop.height(),186)
        self.assertEqual([r.text() for r in pop.content.rows],["0.5×","0.75×","1×","1.25×","1.5×","2×"])
        self.assertEqual([r.selected for r in pop.content.rows],[False,False,True,False,False,False])
        QTest.mouseClick(pop.content.rows[-1],click)
        self.assertEqual(actions,[2.])
        self.assertFalse(pop.isVisible())
        editor = SimpleNamespace(doc=project(),buttons={"add":anchor},invoke=actions.append)
        pop = timeline_add(editor)
        self.assertEqual(pop.height(),74)
        if ink.language=="zh":
            self.assertEqual(pop.width(),197)
        QTest.keyClick(pop.content.rows[0],Qt.Key.Key_Return)
        self.assertEqual(actions,[2.,"subtitle"])
        self.assertFalse(pop.isVisible())

