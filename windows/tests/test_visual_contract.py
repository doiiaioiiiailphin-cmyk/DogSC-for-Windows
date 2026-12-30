"""Reproducible UI checks. Only generated media, temporary profiles, and our Qt windows."""
import os, tempfile, unittest, json, re
from pathlib import Path
from copy import deepcopy
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QWidget,QAbstractButton,QLabel,QLineEdit,QComboBox
from PySide6.QtGui import QImage,QPainter,QIcon
from PySide6.QtCore import Qt,QRectF,QPoint,QSize
from PySide6.QtTest import QTest
from test_studio import app,project,Host,until
from studio.theme import GLYPHS,SYMBOLS,paths,glyph,icon,symbol_kind,ink
from studio.inspector import CAPTION_STYLE,PAGES
from studio import storage
from studio.workspace import metrics,panel_widths,export_sources
from studio.drawing import shelf_symbol
from studio.document import uid


class Graphics(unittest.TestCase):
    def test_original_catalog(self):
        origin=Path(__file__).resolve().parents[2]/"dogsc/Sources/DogSCApp"
        for filename,terminator,prefix in [("DesignSystem/AppLineIcon.swift","let kind:",""),
            ("Editor/Timeline/EditorTimelineGlyph.swift","fileprivate var path:","timeline.")]:
            swift=(origin/filename).read_text("utf-8").split(terminator,1)[0]
            entries={prefix+v for src in re.findall(r"^\s*case ([a-zA-Z, ]+)$",swift,re.M) for v in src.replace(" ","").split(",")}
            self.assertEqual(entries,{key for key in GLYPHS if key.startswith("timeline.")==bool(prefix)})
        for alias in SYMBOLS:
            self.assertIn(symbol_kind(alias),GLYPHS)
        self.assertEqual(GLYPHS["timeline.zoom"],GLYPHS["timeline.focus"])
        self.assertNotEqual(GLYPHS["timeline.split"],GLYPHS["timeline.cut"])
        # Core Graphics emits the ellipse as a move, four cubics and close.
        dot=GLYPHS["keyboard"][2][18:24]
        self.assertEqual([command[0] for command in dot],list("MCCCCZ"))
        self.assertAlmostEqual(dot[0][1],6+.35,places=5)
        self.assertAlmostEqual(dot[0][2],8.5,places=5)
        self.assertEqual([v[0] for v in GLYPHS["regionBlur"][1]],list("MCCCCZ")*5)
        self.assertEqual(len(GLYPHS["timeline.hand"][2]),19)
        move,x,y=GLYPHS["moon"][1][0]
        self.assertEqual(move,"M")
        self.assertAlmostEqual(x,9.36,places=5)
        self.assertAlmostEqual(y,2.15,places=5)

    def test_raster(self):
        for name in GLYPHS:
            self.assertFalse(paths(name)[2].isEmpty(),name)
            self.assertLessEqual(paths(name)[2].boundingRect().right(),24 if name.startswith("timeline.") else 20,name)
            for size in (12,16,22):
                for state in (QIcon.Mode.Normal,QIcon.Mode.Disabled,QIcon.Mode.Selected):
                    px=icon(name,size).pixmap(QSize(size,size),state)
                    self.assertTrue(any(px.toImage().pixelColor(i,j).alpha() for i in range(px.width()) for j in range(px.height())),name)
        for page in ("media","captions","titles","assistant","music"):
            frames=[]
            for phase in (0.,.5,1.):
                out=QImage(66,66,QImage.Format.Format_ARGB32_Premultiplied)
                out.fill(Qt.GlobalColor.transparent)
                with QPainter(out) as p:
                    p.scale(3.,3.)
                    shelf_symbol(p,page,QRectF(0,0,22,22),phase,"#181C24")
                frames.append(out)
            self.assertNotEqual(frames[0],frames[-1],page)

    def test_layout(self):
        self.assertEqual(metrics(1560,1020,2560,1440),0)
        self.assertEqual(metrics(1360,920,1920,1080),.46)
        self.assertEqual(panel_widths(1560,316,322,True),(377,322))
        self.assertEqual(panel_widths(840,316,322,False),(60,322))
        self.assertEqual(panel_widths(840,316,322,True),(377,0))
        for width in range(840,1900,10):
            for prefer in (True,False):
                leading,trailing=panel_widths(width,550,490,prefer)
                self.assertGreaterEqual(width-leading-trailing,402)
                self.assertIn(trailing,(0,*range(320,481)))


class Interface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from studio.motion_editor import MotionEditor
        assert MotionEditor
        cls.temp=tempfile.TemporaryDirectory()
        base=Path(cls.temp.name)
        cls.base=base
        cls.recording=project(base)
        cls.source=storage.capture_project(cls.recording,[],False)
        cls.host=Host(app,base/"prefs",base/"takes")
        for key,val in (("recorder/introduced",True),("recorder/show_guide",False),("edit/autosave",False),("cache/enabled",False),
                        ("ui/theme","light"),("ui/language","zh"),("window/library_width",294),("window/timeline_height",320)):
            cls.host.settings.setValue(key,val)
        cls.host.start(cls.source)
        cls.editor=cls.host.editor
        cls.editor.monitor.output.setMuted(True)
        cls.editor.resize(1560,1020)
        cls.baseline=deepcopy(cls.editor.doc.data)
        QTest.qWait(150)

    @classmethod
    def tearDownClass(cls):
        cls.host.editor._force=True
        cls.host.quit_app()
        QTest.qWait(300)
        cls.temp.cleanup()

    def test_01_layout(self):
        w=self.editor
        for widget,height in ((w.header,52),(w.rail.buttons["media"],55)):
            self.assertEqual(widget.height(),height)
        self.assertEqual(w.rail.width(),60)
        for key,expected in dict(cut="timeline.cut",select="timeline.pointer",hand="timeline.hand",split="timeline.split",
                 freeze="timeline.freezeFrame",duplicate="timeline.duplicate",delete="timeline.trash",hover="timeline.eye",
                 thumb="timeline.picture",wave="timeline.wave",voice="microphone",shortcuts="keyboard").items():
            self.assertEqual(w.buttons[key].property("glyph"),expected,key)
        for width,height in ((840,600),(1032,730),(1033,770),(1170,765),(1320,820),(1560,1020)):
            w.resize(width,height)
            QTest.qWait(60)
            self.assertEqual(w.size(),QSize(width,height))
            self.assertEqual(w.library.isVisible() and w.inspector.isVisible(),width>=1033)
            self.assertLessEqual(w.buttons["shortcuts"].geometry().right(),w.bar.width(),width)
            self.assertTrue(w.monitor.isVisible())
            if width==840:
                w.inspector_visible(True)
                self.assertTrue(w.inspector.isVisible() and not w.library.isVisible())
                w.switch("media")
                self.assertTrue(w.library.isVisible() and not w.inspector.isVisible())
        w.rail.buttons["media"].click()
        self.assertTrue(w.library.isHidden())
        w.rail.buttons["media"].click()
        self.assertTrue(w.library.isVisible())
        w.header.name.click()
        old=w.doc.data["title"]
        w.header.edit.setText("discard")
        QTest.keyClick(w.header.edit,Qt.Key.Key_Escape)
        self.assertEqual(w.doc.data["title"],old)
        w.header.pencil.click()
        w.header.edit.setText("山野来信 · 相册演示")
        QTest.keyClick(w.header.edit,Qt.Key.Key_Return)
        self.assertEqual(w.doc.data["title"],"山野来信 · 相册演示")
        w.invoke("undo")

    def test_02_source_exchange(self):
        w=self.editor
        before=deepcopy(w.doc.data)
        for number in ("","-2"):
            result=export_sources(w.doc.data,self.base)
            self.assertTrue(result.name.endswith("源文件"+number))
            self.assertEqual((result/"屏幕.mp4").read_bytes(),self.recording.screen.read_bytes())
            self.assertEqual((result/"系统声音.wav").read_bytes(),self.recording.system_audio.read_bytes())
            self.assertTrue((result/"鼠标.jsonl").is_file())
        self.assertIsNone(export_sources(w.doc.data,self.base,cancel=lambda:True))
        self.assertEqual(before,w.doc.data)

    @unittest.skipUnless(os.getenv("DOGSC_VISUAL"),"Opt-in editor gallery")
    def test_03_gallery(self):
        dest=Path(os.environ["DOGSC_VISUAL"])
        dest.mkdir(parents=True,exist_ok=True)
        data=deepcopy(self.baseline)
        data["title"]="山野来信 · 相册演示"
        data["effects"]=[]
        captions=[("点一下「收藏到相册」","",.05,1.73),("给新相册起个名字","Name your new album.",1.82,2.5),("保存，就放好了","",4.44,1.82),("在这里重温这场旅行","",6.70,2.18)]
        clip=data["clips"][0]
        data["clips"]=[]
        for start,end in ((0,1.8),(1.8,5.1),(5.1,7.2),(7.2,9.0)):
            data["clips"].append(dict(clip,id=uid(),start=start,duration=end-start,**{"in":0.}))
        for title,second,start,dur in captions:
            data["effects"].append(dict(CAPTION_STYLE,id=uid(),type="subtitle",text=title,second=second,start=start,duration=dur,x=.5,size=43.2,y=.92,box=.81))
        from studio.document import layout
        layout(data)
        d=self.editor.doc
        d.revision+=1
        d.data=data
        d.undo_stack.clear()
        d.redo_stack.clear()
        d.choose(data["effects"][1])
        d.position=2.82
        d.mark_saved()
        screens={}
        def capture(w,file,widget=None):
            QTest.qWait(70)
            widget=widget or w
            outputs={}
            for child in widget.findChildren(QWidget):
                if not isinstance(child,(QAbstractButton,QLabel,QLineEdit,QComboBox)) or not child.isVisibleTo(widget):continue
                text=child.currentText() if isinstance(child,QComboBox) else child.text()
                key=child.property("glyph") or ""
                if key:self.assertIn(symbol_kind(key),GLYPHS)
                pos=child.mapTo(widget,QPoint(0,0))
                if pos.y()>=widget.height() or pos.y()+child.height()<=0:continue
                outputs[str(len(outputs))]=dict(text=text,glyph=key,x=pos.x(),y=pos.y(),w=child.width(),h=child.height())
            screens[file]=dict(controls=outputs,size=[widget.width(),widget.height()])
            self.assertTrue(widget.grab().save(str(dest/(file+".png"))))
        for theme,language in (("light","zh"),("dark","en"),("light","en"),("dark","zh")):
            if "brief" in str(dest) and theme+language!="lightzh":continue
            self.host.settings.setValue("ui/theme",theme)
            self.host.settings.setValue("ui/language",language)
            self.host.appearance()
            w=self.host.editor
            w.monitor.output.setMuted(True)
            w.resize(1560,1020)
            w.doc.choose(w.doc.data["effects"][1])
            w.changed_selection()
            w.switch("captions")
            w.inspector.selection()
            w.monitor.refresh()
            w.monitor.seek(2.82)
            self.assertTrue(until(lambda:not w.monitor.canvas.frame.isNull()))
            QTest.qWait(930)
            self.assertTrue(until(lambda:not w.samples.waiting))
            # The shelf and timeline share a cache. Their thumbnail keys
            # are (path,t,w,h,None) and ("timeline.image",path,tick,overlay).
            bad=[k[1:4] for k,v in w.samples.cache.items()
                 if (k[0]=="timeline.image" or len(k)==5 and k[4] is None)
                 and (v is None or v.isNull())]
            self.assertFalse(bad,bad)
            slug=theme+"-"+language+"-"
            capture(w,slug+"editor")
            for width,height in ((840,600),(1170,765),(1366,768),(1920,1080)):
                w.resize(width,height)
                capture(w,slug+str(width))
            w.resize(1560,1020)
            w.doc.choose()
            w.changed_selection()
            for section in ("media","titles","music","assistant"):
                w.switch(section)
                QTest.qWait(280)
                capture(w,slug+section,w.left)
            for page in ["home",*PAGES]:
                w.inspector.show_page(page)
                capture(w,slug+"inspect-"+page,w.inspector)
                if w.inspector.viewport.verticalScrollBar().maximum():
                    w.inspector.viewport.verticalScrollBar().setValue(w.inspector.viewport.verticalScrollBar().maximum())
                    capture(w,slug+"inspect-"+page+"-lower",w.inspector)
            w.switch("media")
        (dest/"control-bounds.json").write_text(json.dumps(screens,ensure_ascii=False,indent=1),"utf-8")

