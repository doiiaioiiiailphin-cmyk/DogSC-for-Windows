"""Offline assistant-history gestures, generated PNGs and inert provider stubs only."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QEvent, QPoint, QUrl, Qt
from PySide6.QtGui import QContextMenuEvent, QImage, QWheelEvent
from PySide6.QtWidgets import QMenu, QPushButton, QScrollArea, QTextBrowser, QToolButton

from test_studio import QTest, app, until
from studio.assistant_chat import Chat
from studio.assistant_messages import CodeBlock, FileChip, MessageDisclosure, UserBubble
from studio.assistant_steps import StepThumbnail, live_result
from studio.assistant_threads import Threads
from studio.assistant_transcript import Transcript, LiveActivity, _Markdown, _ReplyContent, _local_link, blocks
from studio.document import uid
from studio.jobs import fingerprint


class HistoryTests(unittest.TestCase):
    def setUp(self):
        if app.platformName()!="offscreen":
            self.skipTest("Requires the isolated offscreen editor")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        doc = SimpleNamespace(data={"id":uid()},duration=4.)
        editor = SimpleNamespace(doc=doc,source=self.root/"test-project",monitor=Mock(),
                                 host=SimpleNamespace(data=self.root),cache_dir=self.root/"cache")
        self.chat = chat = SimpleNamespace(doc=doc,editor=editor,files=Threads(editor),thread=uid(),
            steps=None,turn=uid(),started=monotonic(),running=False,expanded=set(),messages=[],
            activity=Mock(),stopping=False,progress=0.,changed=Mock(),submit=Mock(),persist=Mock(),
            preview=Mock(),can_revert=lambda item: False,
            providers=SimpleNamespace(active="claude",entries={"claude":SimpleNamespace(path="fixture"),
                "codex":SimpleNamespace(path="fixture"),"gemini":SimpleNamespace(path="")},select=Mock()))
        for name in ("dismiss","retry","switch_provider","on_step"):
            setattr(chat,name,getattr(Chat,name).__get__(chat))
        self.composer = SimpleNamespace(models=Mock())
        self.view = None
        self.opener = self.enterContext(patch("studio.dialogs.opener",return_value=True))
        self.reveal = self.enterContext(patch("studio.export_ui._show_in_folder"))
        self.alert = self.enterContext(patch("studio.dialogs.alerts"))

    def tearDown(self):
        if self.view:
            self.view.close()
            self.view.deleteLater()
        app.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        app.processEvents()

    def draw(self):
        if self.view:
            self.view.close()
            self.view.deleteLater()
        self.view = Transcript(self.chat,self.composer)
        self.view.resize(287,550)
        self.view.show()
        app.processEvents()
        return self.view

    def png(self,folder="reviews",width=160,height=90):
        identifier = fingerprint(self.chat.doc.data["id"])[:20 if folder=="reviews" else 24]
        path = self.chat.editor.cache_dir/folder/identifier/(uid()+".png")
        path.parent.mkdir(exist_ok=True,parents=True)
        image = QImage(width,height,QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        self.assertTrue(image.save(str(path)))
        return path

    def message(self,role,text="",**kwargs):
        message = dict(role=role,text=text,id=uid(),**kwargs)
        self.chat.messages.append(message)
        return message

    def click(self,name):
        control = self.view.findChild(QPushButton,"assistant."+name)
        self.assertIsNotNone(control,name)
        control.click()
        app.processEvents()
        return control

    def test_images_in_expanded_groups_are_loaded_once_visible_then_rechecked(self):
        paths = [self.png(),self.png("imports",90,160),*[self.png() for _ in range(5)]]
        for _ in range(2):
            self.chat.on_step("canvas.review",dict(title="checking",summary="review",done=True,images=list(map(str,paths)),
                                frameCount=5,firstFrame=.75,lastFrame=1.2))
        self.chat.files.save(self.chat.thread,self.chat.messages)
        self.chat.messages = self.chat.files.load(self.chat.thread)
        first = self.chat.messages[0]["steps"][0]
        self.assertEqual((first["frameCount"],first["firstFrame"],first["lastFrame"]),(5,.75,1.2))
        view = self.draw()
        self.assertFalse(view.findChildren(StepThumbnail))
        self.click("steps")
        self.assertFalse(view.findChildren(StepThumbnail))
        self.click("reads")
        self.assertFalse(view.findChildren(QPushButton,"assistant.locate"))
        tiles = view.findChildren(StepThumbnail)
        self.assertEqual(len(tiles),12)
        self.assertTrue(until(lambda:all(not tile.loading for tile in tiles)))
        self.assertFalse(any(tile.unavailable for tile in tiles))
        self.assertFalse(tiles[0].image.isNull())
        self.assertEqual((tiles[0].width(),tiles[0].height()),(112,63))
        self.assertEqual(tiles[1].x()-tiles[0].x(),118)
        self.assertLess(tiles[1].image.width(),tiles[1].image.height())
        frames = view.findChild(QScrollArea,"assistant.frames")
        self.assertGreater(frames.horizontalScrollBar().maximum(),0)
        pos = frames.rect().center().toPointF()
        wheel = QWheelEvent(pos,pos,QPoint(-84,0),QPoint(),Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.ScrollUpdate,False)
        app.sendEvent(frames.viewport(),wheel)
        self.assertEqual(frames.horizontalScrollBar().value(),84)
        tiles[0].click()
        self.opener.assert_called_once_with(paths[0])
        tiles[1].act("reveal")
        self.reveal.assert_called_once_with(paths[1])
        paths[0].rename(paths[0].with_suffix(".moved"))
        tiles[0].click()
        self.alert.assert_called_once()
        tiles[0].act("copy")
        self.assertEqual(app.clipboard().text(),str(paths[0]))
        self.click("reads")
        self.click("reads")
        self.assertTrue(tiles[0].unavailable)
        self.assertFalse(tiles[0].grab().isNull())
        self.assertEqual(self.opener.call_count,1)

    def test_preview_is_project_local_even_for_external_history(self):
        path = self.png()
        local = self.chat.files.preview_file
        self.assertEqual(local(str(path)),path)
        other = self.root/path.name
        other.write_bytes(path.read_bytes())
        specimens = [other,path.name,str(path)+":data",path.with_suffix(".exe"),path.parent/"bad.png",
                     path.parent/".."/path.parent.name/path.name,"//example.invalid/a/image.png",
                     r"\\?\C:\Users\Public\test.png", "bad\0.png",None,{}]
        for sample in specimens:
            with self.subTest(sample=sample):
                value = str(sample) if isinstance(sample,Path) else sample
                self.assertIsNone(local(value))
                self.assertIsNone(local(value,missing=True))
        self.chat.doc.data["id"] = uid()
        self.assertIsNone(local(str(path)))
        self.message("steps",steps=[dict(title="preview",images=[str(path),str(other)])])
        self.draw()
        self.click("steps")
        for tile in self.view.findChildren(StepThumbnail):
            self.assertTrue(tile.unavailable)
            tile.click()
        self.opener.assert_not_called()
        self.assertEqual(self.alert.call_count,2)

    def test_live_image_loading_stops_when_the_history_widget_is_destroyed(self):
        from studio import jobs
        from studio.assistant_transcript import _image
        from shiboken6 import isValid
        started,finish = Event(),Event()
        def slow(*args):
            started.set()
            if not finish.wait(5):
                raise TimeoutError()
            return _image(*args)
        path = self.png()
        self.message("steps",steps=[dict(title="slow",images=[str(path)])])
        self.draw()
        previous = set(jobs.done)
        with patch("studio.assistant_transcript._image",side_effect=slow):
            try:
                self.click("steps")
                job, = jobs.done-previous
                tile = self.view.findChild(StepThumbnail)
                self.assertTrue(started.wait(2))
                self.view.deleteLater()
                self.view = None
                app.sendPostedEvents(None,QEvent.Type.DeferredDelete)
                self.assertFalse(isValid(tile))
                self.assertTrue(job.cancelled.is_set())
            finally:
                finish.set()
            self.assertTrue(until(lambda:job not in jobs.done))
        self.opener.assert_not_called()

    def test_guard_rejects_hardlinked_previews_and_workspace_outputs(self):
        path = self.png()
        output = self.chat.files.workspace(self.chat.thread)/"output.png"
        try:
            output.hardlink_to(path)
        except OSError as exc:
            self.skipTest(f"Hard links unavailable for scratch files: {exc}")
        self.assertIsNone(self.chat.files.preview_file(str(path)))
        self.assertIsNone(self.chat.files.message_file(self.chat.thread,str(output)))
        self.assertIsNone(self.chat.files.message_file(self.chat.thread,"output.png",missing=True))

    def test_long_chip_and_english_error_actions_fit_the_narrow_shelf(self):
        from studio import theme
        with patch.object(theme.ink,"language","en"),patch.dict(theme.translations,{
                "换一个模型":"Choose Another Model", "查看详情":"Show Details", "收起详情":"Hide Details"}):
            self.message("user","file",attachments=[dict(kind="text",name="an item with "+"text"*30+".txt",
                                                          byteSize=24000,path="invalid")])
            self.message("error","fixture",detail="details",action="chooseModel")
            view = self.draw()
            view.resize(250,420)
            app.processEvents()
            chip = view.findChild(FileChip)
            self.assertIn("…",chip.name.text())
            self.assertLessEqual(chip.mapTo(view,QPoint(chip.width(),0)).x(),236)
            for button in view.findChildren(QPushButton):
                if button.text() in ("Choose Another Model","Show Details"):
                    self.assertEqual(button.height(),28)
                    self.assertGreater(button.width(),40)
                    self.assertLessEqual(button.mapTo(view,QPoint(button.width(),0)).x(),224)
            self.click("detailButton")
            self.assertTrue(view.findChild(QTextBrowser,"assistant.detail").isVisible())

    def test_locate_pauses_and_clamps_after_trim_result_previews_first_time_in_turn(self):
        self.message("steps",steps=[{"time":0.0}])
        self.chat.on_step("canvas.snapshot",dict(done=True,title="view",summary="picture",seek=8.0))
        self.chat.on_step("marker.add",dict(done=True,title="mark",summary="marker",seek=.75))
        self.message("result",turn=self.chat.turn)
        self.message("result")
        self.draw()
        self.click("steps")
        self.view.findChildren(QPushButton,"assistant.steps")[1].click()
        self.view.findChildren(QPushButton,"assistant.locate")[1].click()
        self.assertEqual(self.chat.editor.monitor.method_calls,[call.pause(),call.seek(4.)])
        actions = self.view.findChildren(QPushButton,"assistant.preview")
        self.assertEqual(len(actions),1)
        actions[0].click()
        self.chat.preview.assert_called_once_with(.75)

    def test_reply_context_menu_on_wrapped_local_links_and_literal_paths(self):
        work = self.chat.files.workspace(self.chat.thread)
        plain = work/"测试 document.txt"
        plain.write_text("test",encoding="utf8")
        png = self.png()
        literal = work/"literal#%20.txt"
        literal.write_text("test",encoding="utf8")
        self.message("assistant",f"🔍 [first part of a long description with trailing words](测试%20document.txt) "
                     f"![review]({png.as_uri()}) `{literal}`")
        text = self.draw().findChild(_Markdown)
        self.assertEqual(list(text.files.values()),["测试 document.txt",str(png).replace("\\","/"),str(literal)])
        def point_for(needle):
            found = text.document().find(needle)
            self.assertFalse(found.isNull())
            found.setPosition(found.selectionStart())
            return text.cursorRect(found).center()+QPoint(2,0)
        pos = point_for("trailing")
        self.assertGreater(pos.y(),point_for("first").y())
        self.assertEqual(text.anchorAt(pos),"dogsc-file:0")
        QTest.mouseClick(text.viewport(),Qt.MouseButton.LeftButton,pos=pos)
        self.opener.assert_called_once_with(plain)
        review = point_for("review")
        QTest.mouseClick(text.viewport(),Qt.MouseButton.LeftButton,pos=review)
        self.opener.assert_called_with(png)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse,pos,text.viewport().mapToGlobal(pos))
        app.sendEvent(text.viewport(),event)
        popup = text.findChild(QMenu)
        self.assertIsNotNone(popup)
        self.assertEqual(len(popup.actions()),3)
        popup.actions()[1].trigger()
        self.reveal.assert_called_once_with(plain)
        popup.actions()[2].trigger()
        self.assertEqual(app.clipboard().text(),str(plain))
        popup.close()
        text._open(QUrl("dogsc-file:2"))
        self.opener.assert_called_with(literal)
        self.chat.thread = uid()
        text._open(QUrl("dogsc-file:2"))
        self.alert.assert_called_once()
        self.assertEqual(self.opener.call_count,3)

    def test_markdown_does_not_create_workspaces_or_load_untrusted_resources(self):
        self.message("assistant","[link](docs/a.txt) ![picture](https://example.invalid/x.png)")
        self.draw()
        self.assertFalse(any(folder.exists() for folder in self.chat.files.folders()))
        for url in ("https://example.invalid/a.txt","//bad.invalid/x.png","file://bad.invalid/c:/file.png",
                    "file://name@localhost/x.png","file://localhost:445/file.png", "file:relative.md",
                    "javascript:alert(0)", "shared%00file.png", "file:////host/share/shot.png"):
            with self.subTest(url=url):
                self.assertIsNone(_local_link(url))
        self.assertEqual(_local_link("report%2520a.md"),"report%20a.md")
        work = self.chat.files.workspace(self.chat.thread)
        outside = self.root/"outside.txt"
        outside.write_text("test",encoding="utf8")
        for name in ("program.exe","shell.lnk","script.ps1","launch.cmd","page.html","unsafe.svg"):
            (work/name).write_text("test",encoding="utf8")
        unsafe = ["program.exe","shell.lnk","script.ps1","launch.cmd","page.html","unsafe.svg",
                  "file.txt:stream.txt",r"\\example.invalid\a.txt","NUL.txt","..\\other\\a.txt",str(outside)]
        for value in unsafe:
            with self.subTest(value=value):
                self.assertIsNone(self.chat.files.message_file(self.chat.thread,value,missing=True))
        self.opener.assert_not_called()
        self.reveal.assert_not_called()

    def test_plain_multiline_bubble_tracks_current_fold_action_and_keeps_right_edge(self):
        original = self.message("user","1\n2\n3\n4\n5\n6")
        bubble = self.draw().findChild(UserBubble)
        before = bubble.geometry()
        self.click("expand")
        self.assertTrue(until(lambda:bubble.width()<before.width()))
        self.assertEqual(bubble.geometry().right(),before.right())
        self.assertEqual(bubble.body.toPlainText(),original["text"])
        self.assertEqual(bubble.toggle.width()+24,bubble.width())
        opened = bubble.geometry()
        bubble = self.draw().findChild(UserBubble)
        self.assertTrue(until(lambda:bubble.geometry()==opened))
        self.click("expand")
        self.assertTrue(until(lambda:bubble.geometry()==before))
        self.assertEqual(original["text"],"1\n2\n3\n4\n5\n6")

    def test_read_title_wraps_with_count_and_resizes_after_selection(self):
        entries = [dict(title="Compared source frames",method="media.list") for _ in range(2)]
        self.message("steps",steps=entries)
        view = self.draw()
        view.resize(316,650)
        with patch("studio.assistant_steps.tr",side_effect=lambda text:text.replace("%lld 次","%lld operations")):
            self.click("steps")
        reads = view.findChild(QPushButton,"assistant.reads")
        self.assertTrue(until(lambda:reads.height()>=50))
        self.click("reads")
        self.assertTrue(reads.isChecked())
        # This isolated test may run before the app font is registered. Keep
        # room for all 22 characters even with a fixed full-width fallback.
        view.resize(630,650)
        self.assertTrue(until(lambda:reads.height()<40))
        view.resize(250,650)
        self.assertTrue(until(lambda:reads.height()>=50))
        self.assertTrue(reads.isChecked())

    def test_original_step_and_error_disclosures_reverse_and_respect_reduced_motion(self):
        key = "dogsc.reducedMotion"
        self.addCleanup(app.setProperty,key,app.property(key))
        app.setProperty(key,False)
        self.message("steps",steps=[dict(title="Preview",method="canvas.review")])
        self.message("error","error",detail="details\n"*12)
        view = self.draw()
        for name,curve in (("steps","wash"),("detailButton","panel")):
            with self.subTest(name=name):
                section = view.findChild(MessageDisclosure,"assistant.reveal."+curve)
                self.assertTrue(section.isHidden())
                control = self.click(name)
                motion = section.motion
                self.assertEqual(motion.name,curve)
                motion.setCurrentTime(motion.duration()//8)
                app.processEvents()
                self.assertTrue(0<section.height()<section.content.height())
                self.assertTrue(section.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                control.click()
                control.click()
                self.assertTrue(until(lambda:section.fade is None))
                self.assertEqual(section.height(),section.content.height())
                self.assertTrue(section.isVisible())
                self.assertFalse(section.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                app.setProperty(key,True)
                control.click()
                self.assertTrue(section.isHidden())
                control.click()
                self.assertTrue(section.isVisible())
                self.assertEqual(section.height(),section.content.height())
                self.assertIsNone(section.fade)
                app.setProperty(key,False)

    def test_error_detail_scroll_and_retry_with_latest_user_after_provider_switch(self):
        self.message("user","first")
        old = self.message("error","fixture",action="switchProvider",detail="info\n"*100)
        latest = self.message("user","second",attachments=[dict(kind="text",path="fixture",name="test.txt")])
        self.draw()
        text = self.view.findChild(QTextBrowser,"assistant.detail")
        self.assertTrue(text.isHidden())
        self.click("detailButton")
        self.assertLessEqual(text.height(),176)
        self.assertTrue(until(lambda:text.verticalScrollBar().maximum()>0))
        self.assertFalse(text.verticalScrollBar().isVisible())
        pos = text.rect().center().toPointF()
        app.sendEvent(text.viewport(),QWheelEvent(pos,pos,QPoint(),QPoint(0,-120),Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.ScrollUpdate,False))
        self.assertGreater(text.verticalScrollBar().value(),0)
        text.selectAll()
        self.assertIn("info",text.textCursor().selectedText())
        text = self.draw().findChild(QTextBrowser,"assistant.detail")
        self.assertTrue(text.isVisible())
        self.click("detailButton")
        self.assertTrue(until(text.isHidden))
        change = self.click("switch")
        popup = change.findChild(QMenu)
        self.assertEqual(len(popup.actions()),1)
        popup.actions()[0].trigger()
        popup.close()
        self.assertNotIn(old,self.chat.messages)
        self.assertEqual(self.chat.pending,latest["attachments"])
        self.chat.submit.assert_called_once_with("second")
        self.chat.providers.select.assert_called_once_with("codex")

    def test_copy_retry_per_answer_and_hide_empty_reply_actions(self):
        self.message("user","earlier",attachments=[dict(kind="text",name="note",path="test")])
        previous = self.message("assistant","answered here")
        self.message("user","later")
        self.message("assistant","")
        self.message("assistant","live")
        self.chat.streaming_message_id = self.chat.messages[-1]["id"]
        self.draw()
        retries = self.view.findChildren(QToolButton,"assistant.retry")
        copies = self.view.findChildren(QToolButton,"assistant.copy")
        self.assertEqual((len(retries),len(copies)),(1,1))
        copies[0].click()
        self.assertEqual(app.clipboard().text(),"answered here")
        self.assertEqual(copies[0].property("glyph"),"check")
        self.assertTrue(until(lambda:copies[0].property("glyph")=="paste",2.4))
        retries[0].click()
        self.chat.submit.assert_called_once_with("earlier")
        self.assertIn(previous,self.chat.messages)
        self.assertEqual(self.chat.pending[0]["name"],"note")
        self.chat.running = True
        self.chat.steps = {}
        view = self.draw()
        self.assertFalse(view.findChild(QToolButton,"assistant.retry").isEnabled())

    def test_short_markdown_actions_stay_next_to_answer_after_resize(self):
        self.message("assistant","**Test** [note](note.txt)",meta="Fixture · 3 s")
        view = self.draw()
        text = view.findChild(_Markdown)
        copy = view.findChild(QToolButton,"assistant.copy")
        for width in (316,250,420):
            view.resize(width,730)
            app.processEvents()
            self.assertEqual(text.y(),0)
            self.assertEqual(copy.y()-text.geometry().bottom()-1,6)
            self.assertLess(text.parentWidget().height(),68)

    def test_reply_folds_only_finished_long_text_and_remembers_expansion(self):
        source = "alpha beta gamma "*75
        reply = self.message("assistant",source)
        view = self.draw()
        content = view.findChild(_ReplyContent)
        self.assertTrue(until(lambda:content.toggle.isVisible()))
        self.assertEqual(content.clip.height(),260)
        self.click("markdownExpand")
        self.assertGreater(content.height(),260)
        content = self.draw().findChild(_ReplyContent)
        self.assertTrue(until(lambda:content.clip.height()>260))
        self.click("markdownExpand")
        self.assertEqual(content.clip.height(),260)
        self.view.findChild(QToolButton,"assistant.copy").click()
        self.assertEqual(app.clipboard().text(),source)
        self.chat.streaming_message_id = reply["id"]
        view = self.draw()
        self.assertFalse(view.findChildren(QPushButton,"assistant.markdownExpand"))
        self.assertTrue(until(lambda:view.findChild(_Markdown).height()>260))
        self.chat.streaming_message_id = None
        reply["text"] = "w"*700
        self.assertFalse(self.draw().findChildren(QPushButton,"assistant.markdownExpand"))
        reply["text"] += "w"
        content = self.draw().findChild(_ReplyContent)
        self.assertTrue(until(lambda:content.toggle.isVisible()))
        self.view.resize(1200,500)
        self.assertTrue(until(lambda:not content.toggle.isVisible()))

    def test_markdown_fenced_code_is_literal_and_copies_only_the_code(self):
        literal = '<img src="unsafe.png">\n'+"literal content "*28
        text = "# Heading\n\n> quote\n\n- item\n2. second\n---\n```sample\n"+literal+"\n```"
        self.assertEqual([block[0] for block in blocks(text)],["heading","quote","bullet","ordered","divider","code"])
        self.assertEqual(blocks(text.replace("\n","\r\n"))[-1],("code","sample",literal))
        self.message("assistant",text)
        view = self.draw()
        code = view.findChild(CodeBlock)
        self.assertTrue(until(lambda:code.isVisible() and code.scroller.horizontalScrollBar().maximum()>0))
        self.assertEqual(code.scroller.widget().text(),literal)
        self.assertFalse(code.scroller.verticalScrollBar().isVisible())
        code.copy.click()
        self.assertEqual(app.clipboard().text(),literal)
        self.assertEqual(code.copy.property("glyph"),"check")
        self.assertTrue(until(lambda:code.copy.property("glyph")=="paste",2.3))
        view.findChild(QToolButton,"assistant.copy").click()
        self.assertEqual(app.clipboard().text(),text)
        self.opener.assert_not_called()

    def test_rapid_resize_and_close_with_a_mixed_markdown_reply(self):
        self.message("assistant",("# Item\n\n> Notes for the synthetic mixed-content test.\n\n1. OK\n\n```\n\nA\nB\n```\n\n")*12)
        for size in (270,319,430,250,640):
            view = self.draw()
            view.resize(size,1200)
            app.processEvents()
            self.assertEqual(len(view.findChildren(CodeBlock)),12)
            self.assertEqual(view.findChild(_ReplyContent).clip.height(),260)
            self.click("markdownExpand")
            self.assertGreater(view.findChild(_ReplyContent).clip.height(),260)
            self.click("markdownExpand")
            app.sendPostedEvents(None,QEvent.Type.DeferredDelete)

    def test_expanding_steps_scrolls_only_if_actual_content_overflows(self):
        self.message("user","Test")
        images = [str(self.png())]
        entries = [dict(title="A",method="canvas.snapshot",detail="0:00–0:01",images=images,time=.5),
                   dict(title="B",method="canvas.review",detail="0:01–0:02",images=images),
                   dict(title="C",method="canvas.review",detail="0:02–0:03",images=images),
                   dict(title="D",method="zoom.add",time=3.,done=False)]
        self.message("steps",steps=entries,turn=self.chat.turn)
        self.message("result","Test result",changes=[dict(label="Items",value="2")],turn=self.chat.turn)
        frame = QScrollArea()
        self.addCleanup(frame.close)
        frame.setWidgetResizable(True)
        frame.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        frame.resize(316,730)
        self.view = Transcript(self.chat,self.composer)
        frame.setWidget(self.view)
        frame.show()
        app.processEvents()
        self.click("steps")
        self.click("reads")
        self.assertTrue(until(lambda:all(not pic.loading for pic in self.view.findChildren(StepThumbnail))))
        self.assertEqual(frame.verticalScrollBar().maximum(),0)
        frame.resize(250,360)
        self.assertTrue(until(lambda:frame.verticalScrollBar().maximum()>200))
        self.click("steps")
        self.assertTrue(until(lambda:frame.verticalScrollBar().maximum()==0))

    def test_error_choose_model_fallback_and_dismiss(self):
        error = self.message("error","test",action="switchProvider")
        self.chat.providers.entries["codex"].path = ""
        self.draw()
        self.assertIsNone(self.view.findChild(QPushButton,"assistant.switch"))
        self.view.findChild(QPushButton).click()
        self.composer.models.assert_called_once()
        self.view.findChild(QToolButton,"assistant.dismiss").click()
        self.assertNotIn(error,self.chat.messages)
        self.chat.submit.assert_not_called()

    def test_actual_adjacent_frames_only_and_failed_review_interrupts_the_total(self):
        def step(count,first,last):
            return dict(method="canvas.review",title="review",done=True,frameCount=count,
                        firstFrame=first,lastFrame=last)
        first,second,third = step(7,7.1,3600.87),step(3,1.2,15),step(1,6,6)
        success,text = live_result([first,second])
        self.assertEqual(success,"check")
        self.assertIn("10",text)
        self.assertIn("0:01–1:00:00",text)
        for stop in [dict(method="canvas.review",title="error",done=False,phase="failed"),
                     dict(method="marker.add",title="marker",done=True),
                     step(0,0,1),step(8,3,1),step(2,float("nan"),4)]:
            with self.subTest(stop=stop):
                self.assertEqual(live_result([first,stop,third]),live_result([third]))
        self.assertEqual(live_result([first,dict(title="failed",done=False,detail="x")]),
                         ("warning","failed · x"))

    def test_only_completed_attempts_enter_history_and_live_row_follows_the_trailing_turn(self):
        chat = self.chat
        chat.running = True
        request = self.message("user","request")
        chat.on_step("canvas.review",dict(title="reading",phase="running"))
        view = self.draw()
        self.assertEqual(len(view.findChildren(LiveActivity)),1)
        self.assertFalse(view.findChildren(QPushButton,"assistant.steps"))
        chat.files.save(chat.thread,chat.messages)
        self.assertEqual(chat.files.load(chat.thread),[request])
        chat.on_step("canvas.review",dict(title="reading",summary="complete",phase="succeeded",done=True,
                                         frameCount=3,firstFrame=0,lastFrame=2))
        chat.on_step("marker.add",dict(title="bad",phase="failed",done=False))
        chat.on_step("canvas.snapshot",dict(title="cancelled",phase="cancelled",done=False))
        chat.on_step("html.preview",dict(title="running",phase="running",done=False))
        view = self.draw()
        self.assertEqual(len(view.findChildren(LiveActivity)),1)
        cards = view.findChildren(QPushButton,"assistant.steps")
        self.assertEqual(len(cards),1)
        live_name = cards[0].accessibleName()
        self.assertEqual(len(chat.steps["steps"]),4)
        chat.files.save(chat.thread,chat.messages)
        saved = chat.files.load(chat.thread)[1]["steps"]
        self.assertEqual([s["phase"] for s in saved],["succeeded","failed"])
        self.assertEqual(len(chat.steps["steps"]),4)
        self.message("assistant","answer")
        view = self.draw()
        self.assertNotEqual(view.findChild(QPushButton,"assistant.steps").accessibleName(),live_name)
        activity = view.findChild(LiveActivity)
        self.assertIs(activity.parentWidget(),view)

    def test_live_result_waits_for_350ms_handoff_and_distinguishes_idle_clock(self):
        chat = self.chat
        chat.running,chat.stopping,chat.activity,chat.progress = True,False,Mock(),0.
        chat.on_step("canvas.review",dict(title="checking",detail="0:01–0:05",phase="running"))
        chat.on_step("canvas.review",dict(title="checking",summary="checked",done=True,
                    frameCount=4,firstFrame=1,lastFrame=5,phase="succeeded"))
        self.assertEqual(len(chat.steps["steps"]),1)
        with patch("studio.assistant_transcript.time") as timer:
            timer.monotonic.return_value = chat.last_completed+.349
            row = self.draw().findChild(LiveActivity)
            self.assertEqual(row.status.text(),"checking")
            self.assertEqual(row.receipt.toolTip(),"0:01–0:05")
            self.assertEqual(row.icon.name,"clock")
            timer.monotonic.return_value = chat.last_completed+.351
            row.update_time()
            self.assertEqual(row.icon.name,"check")
            self.assertIn("4",row.receipt.toolTip())
            self.assertEqual(row.slot.height(),16)
            row.progress(.2)
            self.assertTrue(row.bar.isVisible())
            self.assertTrue(row.receipt.isHidden())
            row.progress(.7)
            self.assertTrue(until(lambda: row.bar.value()==700))
            row.progress(1)
            self.assertFalse(row.bar.isVisible())
            self.assertTrue(row.receipt.isVisible())
            timer.monotonic.return_value = chat.last_event+14.999
            row.update_time()
            self.assertFalse(row.idle.isVisible())
            timer.monotonic.return_value = chat.last_event+15.
            row.update_time()
            self.assertTrue(row.idle.isVisible())
            self.assertIn("15",row.idle.text())
            chat.stopping = True
            row.update_time()
            self.assertFalse(row.idle.isVisible())
            row.hide()
            self.assertFalse(row.timer.isActive())
