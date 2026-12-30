"""EditorExportRequest.swift:26–47, 248–252, 392–400; EditorView+Actions.swift:348–362."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"tests")]

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from studio import theme
from studio.dialogs import ACTIONS,hotkeys
from studio.document import Document,finish,new_clip,new_project
from studio.export_scope import selected_scope
from studio.export_ui import show_export
from studio.operations import EditorOperations
from test_export_ui import Host,make_video,until


class SelectionExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.resources=ROOT.parent/"dogsc"/"Resources"
        theme.configure(cls.resources,"zh","light")

    def setUp(self):
        self.clips=[new_clip("fixture.mp4",a) for a in (1.8,3.3,2.1,1.8)]
        self.caption=dict(id="caption",type="subtitle",start=.05,duration=1.67,text="Calibration")
        self.sound=dict(id="sound",type="audio",start=0.,duration=9.)
        self.marker=dict(id="mark",type="marker",start=.5,duration=1.)
        self.doc=Document(new_project("选区",self.clips,1280,720,fps=60,
            effects=[self.caption,self.sound],markers=[self.marker]))
        self.editor=SimpleNamespace(doc=self.doc)

    def get_range(self,*rows):
        self.doc.choose(*rows)
        return EditorOperations.export_range(self.editor)

    def test_all_and_reverse_selection_in_output_order(self):
        self.editor.monitor=SimpleNamespace(pause=lambda:None,skim=lambda _:None)
        self.editor.changed_selection=lambda:None
        self.doc.choose(self.clips[1])
        EditorOperations._execute(self.editor,"all")
        self.assertEqual(self.doc.selected(),self.clips)
        self.assertEqual(EditorOperations.export_range(self.editor),(0.,9.))
        self.assertEqual(self.get_range(*self.doc.items()),(0.,9.))
        a,b,c,d=self.clips
        self.assertEqual(self.get_range(b,a,b),(0.,5.1))
        self.assertEqual(self.get_range(c,b),(b["start"],finish(c)))
        self.assertEqual(selected_scope(self.doc).ids,(b["id"],c["id"]))

    def test_only_primary_ids_define_a_mixed_selection(self):
        a,b,c,d=self.clips
        self.assertEqual(self.get_range(b,self.caption),(1.8,5.1))
        self.assertEqual(self.get_range(self.sound,self.marker,b),(1.8,5.1))
        with self.assertRaisesRegex(ValueError,"选中的片段不连续"):
            self.get_range(a,self.sound,c)

    def test_only_overlays_empty_or_point_marker(self):
        for items in ((),(self.caption,),(self.sound,self.caption)):
            with self.assertRaisesRegex(ValueError,r"请先选择一个或多个主片段，再按 Alt\+X 导出选区。"):
                self.get_range(*items)
        self.marker["duration"]=0.
        with self.assertRaisesRegex(ValueError,"请先选择"):
            self.get_range(self.marker)

    def test_standalone_windows_marker_ranges(self):
        self.assertEqual(self.get_range(self.marker),(.5,1.5))
        other=dict(id="end",start=1.5,duration=.375,type="marker")
        self.doc.data["markers"].append(other)
        self.assertEqual(self.get_range(other,self.marker),(.5,1.875))
        other["start"]=3.
        with self.assertRaisesRegex(ValueError,"不连续"):
            self.get_range(self.marker,other)

    def test_output_time_precision_and_index_adjacency(self):
        # MediaTimeRange accepts any strictly positive span. The encoder
        # determines output frames, independent of source fps.
        spans=(1001/30000,.000005,1/120,1001/60000)
        items=[new_clip("fixture.mp4",s) for s in spans]
        doc=Document(new_project("Clock",items,320,180,fps=24))
        doc.choose(items[2])
        self.assertEqual(selected_scope(doc).region,(sum(spans[:2]),sum(spans[:3])))
        doc.choose(items[0],items[2])
        with self.assertRaisesRegex(ValueError,"不连续"):selected_scope(doc)
        doc.choose(*items)
        doc.data["duration"]-=1e-8
        self.assertEqual(selected_scope(doc).region[1],doc.duration)
        doc.data["duration"]-=1e-4
        with self.assertRaisesRegex(ValueError,"已经变化"):selected_scope(doc)

    def test_invalid_selection_and_changed_mapping(self):
        a,b,c,d=self.clips
        with self.assertRaisesRegex(ValueError,"已经变化"):
            self.get_range(a,"removed-primary-id")
        self.doc.choose(b)
        scope=selected_scope(self.doc)
        self.doc.choose(d)
        scope.validate(self.doc)
        for duration in (3.1,0.,float("inf"),float("nan")):
            b["duration"]=duration
            with self.assertRaisesRegex(ValueError,"已经变化"):
                scope.validate(self.doc)
        b["duration"]=3.3
        self.doc.data["clips"].remove(b)
        with self.assertRaisesRegex(ValueError,"已经变化"):scope.validate(self.doc)

    def test_original_shortcut_and_english_errors(self):
        self.assertEqual(ACTIONS["export_selected"],("导出选中的主片段范围","Alt+X"))
        with tempfile.TemporaryDirectory() as temp:
            settings=QSettings(str(Path(temp)/"prefs.ini"),QSettings.Format.IniFormat)
            self.assertEqual(hotkeys(settings)["Alt+X"],"export_selected")
        theme.configure(self.resources,"en","dark")
        self.addCleanup(theme.configure,self.resources,"zh","light")
        for chosen,expected in [
            ((self.caption,),"Select one or more video clips, then press Alt+X to export the selection."),
            ((self.clips[0],self.clips[-1]),"The selected clips aren’t adjacent. Shift-click to select a continuous range, or export each selection separately."),
            (("missing",),"The selected clips changed, so the export range can't be determined. Select the clips again.")]:
            with self.assertRaises(ValueError) as caught:self.get_range(*chosen)
            self.assertEqual(str(caught.exception),expected)
        self.doc.data["clips"].clear()
        with self.assertRaisesRegex(ValueError,"Wait for the timeline to load"):self.get_range()

    def test_custom_selection_key_in_empty_message(self):
        self.editor._shortcuts = {"Ctrl+F8":"export_selected"}
        for lang in ("zh","en"):
            theme.configure(self.resources,lang,"light")
            self.addCleanup(theme.configure,self.resources,"zh","light")
            for selected in ([],[self.caption]):
                with self.assertRaises(ValueError) as caught:
                    self.get_range(*selected)
                self.assertIn("Ctrl+F8",str(caught.exception))
                self.assertNotIn("Alt+X",str(caught.exception))

    def test_sheet_revalidates_before_writing_after_a_cut_changed(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            source=make_video(base/"fixture.mp4",fps=30,count=45)
            clips=[new_clip(source,.5) for _ in range(3)]
            host=Host(base,new_project("选区",clips,320,180))
            host.show()
            try:
                host.doc.choose(clips[2],clips[1])
                sheet=show_export(host,scope=selected_scope(host.doc))
                self.assertEqual(sheet.region,(.5,1.5))
                self.assertTrue(sheet.range_tag.accessibleDescription().startswith("第 2–3 段"))
                self.assertTrue(until(lambda:not sheet.preview.image.isNull()))
                path=Path(sheet.target.text())
                host.doc.data["clips"][1]["id"]="other-clip"
                sheet.go.click()
                self.assertIn("所选片段已经变化",sheet.error)
                self.assertEqual(sheet.phase,"options")
                self.assertIsNone(sheet.task)
                self.assertFalse(path.exists())
            finally:
                if getattr(host,"_export_dialog",None):
                    host._export_dialog.reject()
                host.close()
                host.deleteLater()
                self.app.processEvents()

if __name__=="__main__":unittest.main()
