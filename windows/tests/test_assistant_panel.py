"""Offline integration tests. No installed CLI, account, provider or secret is read."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from time import monotonic,sleep
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from test_studio import Host, app, project, until, Qt, QTest
from PySide6.QtCore import QMimeData
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QPushButton

from studio import assistant, assistant_setup, preference_clients as clients, storage
from studio.assistant_popovers import ModelCard, ThreadRow
from studio.assistant_threads import LIMIT, Threads
from studio.assistant_status import ARCHIVE, _film
from studio.assistant_transcript import picture
from studio.assistant_messages import UserBubble, FileChip, SentPictures
from studio.document import uid


def _cli_request(endpoint,name,params):
    """Run the actual stdio client in its own process, as the CLI does."""
    entry=clients.mcp_entry(endpoint)
    payload=dict(method="tools/call",id=1,params=dict(name=name,arguments=params))
    proc=subprocess.run([entry["command"],*entry["args"]],check=True,timeout=8,
                        input=(json.dumps(payload)+"\n").encode(),capture_output=True,
                        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    reply=json.loads(proc.stdout)["result"]
    if reply.get("isError"):
        raise ValueError(reply["content"][0]["text"])
    return json.loads(reply["content"][0]["text"])


class AssistantPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if app.platformName()!="offscreen":
            raise unittest.SkipTest("requires the offscreen editor")
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.base = Path(cls.temp.name)
        cls.no_external = Mock(side_effect=AssertionError("Unexpected provider invocation"))
        for symbol in ("executable","_run","install","sign_in"):
            cls.enterClassContext(patch.object(clients,symbol,cls.no_external))
        cls.enterClassContext(patch.object(assistant_setup,"review_cli",side_effect=lambda *_:assistant_setup.Client()))
        cls.enterClassContext(patch.object(assistant,"cli_reply",cls.no_external))
        cls.enterClassContext(patch.object(assistant,"confirm",return_value=False))
        cls.host = Host(app,cls.base/"prefs",cls.base/"clips")
        for k,v in {"recorder/introduced":True,"recorder/show_guide":False,
                    "onboarding.tour.editor.completed":True,
                    "onboarding.editor.exportPreferences.v1.seen":True,
                    "edit/autosave":False,"cache/enabled":False,"ui/theme":"light",
                    "ui/language":"zh","ui/follow_language":False}.items():
            cls.host.settings.setValue(k,v)
        cls.host.start(storage.capture_project(project(cls.base), [.5], False))
        cls.w = cls.host.editor
        cls.w.monitor.output.setMuted(True)
        cls.w.resize(1420,865)
        cls.w.switch("assistant")
        cls.chat = cls.w.library.chat
        assert until(lambda:not cls.chat.providers.jobs)
        cls.baseline = deepcopy(cls.w.doc.data)

    @classmethod
    def tearDownClass(cls):
        cls.w._force = True
        cls.host.quit_app()
        QTest.qWait(250)
        cls.no_external.assert_not_called()

    def setUp(self):
        self.doc = self.w.doc
        self.w.monitor.pause()
        self.doc.data = deepcopy(self.baseline)
        self.doc.undo_stack.clear()
        self.doc.redo_stack.clear()
        self.doc.choose()
        self.doc.mark_saved()
        self.w.monitor.seek(.2)
        self.w.settings.remove("ai")
        self.w.settings.setValue("ai/provider","local")
        self.w.switch("assistant")
        self.panel = self.w.library.assistant_page
        self.composer = self.panel.composer
        self.assertFalse(self.chat.running)
        self.chat.open()
        self.chat.local = False
        self.providers = self.chat.providers
        self.providers.entries = {k:assistant_setup.Client() for k in clients.PROVIDERS}
        self.providers.changed.emit()
        app.processEvents()

    def tearDown(self):
        if self.w.library.assistant_page:
            panel = self.w.library.assistant_page
            if panel.history:
                panel.history.dismiss()
            if panel.composer.popup:
                panel.composer.popup.close()
        if self.chat.running:
            self.w._ai_job = None
            self.chat.stop()
        self.no_external.assert_not_called()
        app.processEvents()

    def use(self, name="claude"):
        self.providers.entries[name] = assistant_setup.Client("fixture","ready","1.0.0",clients.CLAUDE)
        self.providers.act(name)

    def test_setup_and_model_card(self):
        self.assertEqual(self.panel.page.currentIndex(),0)
        self.assertEqual(len(self.panel.setup.rows),3)
        with patch.object(clients,"copy_config",return_value="fixture"):
            self.panel.setup.copy.click()
            self.assertEqual(app.clipboard().text(),"fixture")
        self.use()
        self.assertEqual(self.panel.page.currentIndex(),1)
        self.assertEqual(self.providers.model().slug,"sonnet")
        self.composer.model.click()
        popup = self.composer.popup
        card = popup.findChild(ModelCard)
        self.assertEqual((card.width(),card.height()),(310,460))
        app.processEvents()
        opus = card.findChild(QPushButton,"assistant.model.opus")
        self.assertGreaterEqual(opus.height(),48)
        opus.click()
        self.assertEqual(self.providers.model().slug,"opus")
        self.assertEqual(self.providers.options("claude")["effort"],"high")
        card.effort.buttons["low"].click()
        self.assertEqual(self.providers.options("claude")["effort"],"low")
        popup.close()
        self.assertIsNone(self.composer.popup)

    def test_selected_extra_models_effort_and_switch_notice(self):
        self.use()
        self.chat.messages = [dict(id=uid(),role="user",text="local sample")]
        catalog = clients.catalog("codex",json.dumps({"models":[
            {"slug":"old","visibility":"list","priority":4,"description":"previous generation"},
            *[{"slug":f"new{i}","visibility":"list"} for i in range(4)]]}))
        self.providers.entries["codex"] = assistant_setup.Client("fixture","ready","1",tuple(catalog))
        card = ModelCard(self.chat)
        self.addCleanup(card.deleteLater)
        card.switcher.buttons["codex"].click()
        self.assertEqual(self.providers.active,"codex")
        self.assertIsNone(card.findChild(QPushButton,"assistant.model.new3"))
        card.findChild(QPushButton,"assistant.moreModels").click()
        self.assertIsNotNone(card.findChild(QPushButton,"assistant.model.new3"))
        card.findChild(QPushButton,"assistant.model.old").click()
        self.assertEqual(self.providers.model().slug,"old")
        self.assertTrue(self.providers.model().summary.startswith("previous"))
        self.chat.switch_provider("claude")
        self.assertTrue(self.chat.messages[-1]["isProviderSwitch"])
        self.assertEqual(len(self.chat.messages),2)
        self.assertEqual(self.chat.files.load(self.chat.thread),self.chat.messages)

    def test_codex_account_default_refresh_and_explicit_choice(self):
        providers = self.providers
        providers.select("codex")
        latest = clients.Model("latest","Latest",("medium","high"),"high")
        older = clients.Model("earlier","Earlier",("low","medium"),"medium")
        def refresh(*models):
            response = assistant_setup.Client("fixture","ready","1",models)
            with patch.object(assistant_setup,"review_cli",return_value=response):
                providers.scan("codex",force=True)
                self.assertTrue(until(lambda:not providers.jobs))
        refresh(older)
        self.assertEqual(self.w.settings.value("ai/model"),older.slug)
        refresh(latest,older)
        self.assertEqual(providers.model(),latest)
        self.assertEqual(self.w.settings.value("ai/model"),latest.slug)
        self.assertEqual(self.w.settings.value("ai/effort"),"high")
        providers.set_model(older,"low")
        refresh(latest,older)
        self.assertEqual(providers.model(),older)
        self.assertEqual(providers.options("codex")["effort"],"low")
        refresh()
        self.assertEqual(self.w.settings.value("ai/model"),older.slug)
        refresh(latest)
        self.assertEqual(providers.model(),latest)
        self.assertEqual(self.w.settings.value("ai/model"),latest.slug)

    def test_timeline_reads_follow_source_times_without_seeking(self):
        from studio.assistant_feedback import Turn
        timeline = self.w.timeline
        previous = self.doc.position
        tape = Turn(self.w)
        tape.reset()
        times = [.35, 1.5, 3.25]
        tape.begin("canvas.review", {"times":times})
        host = timeline._agent_feedback
        self.assertFalse(host.frame.get("rects"))
        for count, stamp in enumerate(times, 1):
            tape.active.progress(count / len(times))
            self.assertEqual(len(host.frame["rects"]), 1)
            self.assertAlmostEqual(host.frame["pointer"][0]+timeline.gutter,timeline.x(stamp))
        clicked=tape.complete(dict(frames=[{"time":x} for x in times]))
        self.assertEqual(host.frame["phase"], "inspect")
        # Keep the last sample under the cursor, but remember every point in the overview.
        self.assertAlmostEqual(host.frame["pointer"][0]+timeline.gutter, timeline.x(times[-1]))
        self.assertEqual(host.frame["overview"], [[x,x] for x in times])
        self.assertIsNone(clicked.seek)
        self.assertIn("3",clicked.last["history"])
        self.assertEqual(len(host.frame["marks"]),3)
        QTest.qWait(250)
        self.assertEqual(self.doc.position,previous)
        self.assertTrue(host.frame["layers"])
        tape.finish()
        self.assertTrue(host._hide_overview)
        tape.reset()
        self.assertFalse(host.frame["layers"])
        tape.begin("canvas.snapshot",{"time":1.8})
        QTest.qWait(200)
        clicked=tape.complete(dict(requestedTime=1.8))
        self.assertEqual(clicked.seek,1.8)
        self.assertAlmostEqual(host.frame["pointer"][0]+timeline.gutter,timeline.x(1.8))
        self.assertEqual(self.doc.position,previous)
        self.assertEqual(host.frame["overview"],[[1.8,1.8]])
        host.clear()
        self.assertFalse(host._timer.isActive())

    def test_local_ripple_history_uses_original_clock_and_join_new_clock(self):
        self.chat.submit("剪掉 1 到 2 秒")
        self.assertFalse(self.chat.running)
        self.assertEqual(self.doc.duration,self.baseline["duration"]-1)
        host=self.w.timeline._agent_feedback
        self.assertEqual(host.frame["phase"],"join")
        self.assertAlmostEqual(host.frame["rects"][0][0]+self.w.timeline.gutter,self.w.timeline.x(1))
        row=next(m for m in self.chat.messages if m["role"]=="steps")["steps"][0]
        self.assertEqual(row["method"],"timeline.cut")
        self.assertEqual(row["detail"],"剪辑前 0:01–0:02")
        self.assertIsNone(row["time"])
        result=next(m for m in self.chat.messages if m["role"]=="result")
        self.chat.revert(result)
        app.processEvents()
        self.assertEqual(self.doc.duration,self.baseline["duration"])
        self.assertNotIn("phase",host.frame)

    def test_local_additions_land_on_the_correct_visible_lane(self):
        self.chat.submit("添加字幕：合成测试")
        timeline=self.w.timeline
        host=timeline._agent_feedback
        QTest.qWait(180)
        frame=host.frame
        self.assertEqual(frame["phase"],"captions")
        self.assertTrue(frame["layers"])
        area=next(r for k,r in timeline.track_rects if k=="subtitle")
        self.assertGreaterEqual(frame["rects"][0][1],area.top()-1)
        self.assertLessEqual(frame["rects"][0][1]+frame["rects"][0][3],area.bottom()+1)
        self.chat.submit("放大 2 倍")
        QTest.qWait(180)
        self.assertEqual(host.frame["phase"],"placement")
        frame=host.frame
        self.assertTrue(frame["layers"])
        row=next(m for m in reversed(self.chat.messages) if m["role"]=="steps")["steps"][-1]
        self.assertEqual(row["method"],"zoom.add")
        self.assertAlmostEqual(row["time"],self.doc.position)
        self.assertEqual(row["title"],"添加了一段缩放")
        host.clear()

    def test_local_edit_and_undo_are_revision_bound(self):
        self.chat.submit("添加字幕：合成测试")
        self.assertFalse(self.chat.running)
        self.assertEqual(self.doc.data["effects"][-1]["text"],"合成测试")
        first = next(m for m in self.chat.messages if m["role"]=="result")
        self.assertTrue(self.chat.can_revert(first))
        self.chat.revert(first)
        self.assertEqual(self.doc.data["effects"],self.baseline["effects"])
        self.assertFalse(self.chat.can_revert(first))
        self.chat.submit("添加字幕：临时标题")
        second = next(m for m in reversed(self.chat.messages) if m["role"]=="result")
        with self.doc.edit("unrelated"):
            self.doc.data["style"]["radius"] = 19
        self.assertFalse(self.chat.can_revert(second))
        self.assertEqual(self.doc.data["effects"][-1]["text"],"临时标题")
        self.assertEqual(self.chat.files.load(self.chat.thread),self.chat.messages)

    def test_queue_interrupt_and_late_reply(self):
        self.use()
        requests = []
        def fake(editor,prompt,**kw):
            requests.append((prompt,kw))
            editor._ai_job = Mock()
            return editor._ai_job
        with patch.object(assistant,"run_request",side_effect=fake):
            self.composer.ask.setPlainText("first")
            QTest.keyClick(self.composer.ask,Qt.Key.Key_Return)
            self.assertTrue(self.chat.running)
            self.assertFalse(self.w.library.query)
            self.assertEqual(len(requests),1)
            job = self.w._ai_job
            first = requests[0][1]
            self.assertEqual(first["thread"], self.chat.thread)
            self.assertIsInstance(first["thread"], str)
            first["on_step"]("test",dict(title="step",done=False))
            first["on_step"]("test",dict(title="done",done=True))
            self.assertEqual(len(self.chat.steps["steps"]),1)
            first["on_progress"](.6)
            self.assertEqual(self.chat.progress,.6)
            for text in ("remove","next","last"):
                self.composer.ask.setPlainText(text)
                self.composer.send.click()
            self.assertEqual(len(self.chat.queued),3)
            self.chat.remove_queued(0)
            self.chat.stop(True)
            job.cancel.assert_called_once()
            self.assertTrue(self.chat.stopping)
            self.w._ai_job = None
            first["on_error"]("cancelled")
            self.assertTrue(until(lambda:len(requests)==2))
            self.assertEqual(requests[1][0],"next\nlast")
            first["on_reply"]("late")
            self.assertTrue(self.chat.running)
            self.w._ai_job = None
            requests[1][1]["on_reply"]("**offline**")
            self.assertEqual(self.chat.messages[-1]["text"],"**offline**")
            self.assertFalse(self.w.library.busy)
            self.assertFalse(self.chat.running)
            self.assertFalse(any(x["text"]=="late" for x in self.chat.messages))

    def test_stop_and_switch_library(self):
        self.use()
        trace = {}
        def fake(editor,prompt,**kw):
            trace.update(kw)
            editor._ai_job = Mock()
        with patch.object(assistant,"run_request",side_effect=fake):
            self.chat.submit("offline")
            self.chat.submit("queued")
            self.w.switch("titles")
            self.assertTrue(self.chat.running)
            toolbar = self.w.assistant_toolbar
            self.assertTrue(until(toolbar.stop.isVisible))
            self.w.resize(840,600)
            QTest.qWait(350)
            self.assertLessEqual(toolbar.width(),56)
            self.assertLessEqual(self.w.width(),840)
            QTest.mouseClick(toolbar.stop,Qt.MouseButton.LeftButton)
            self.assertTrue(self.chat.stopping)
            self.assertFalse(toolbar.stop.isEnabled())
            self.assertFalse(self.chat.queued)
            self.w._ai_job.cancel.assert_called_once()
            self.w._ai_job = None
            trace["on_error"]("cancelled")
            self.w.switch("assistant")
            self.assertFalse(self.chat.running)
            self.w.resize(1420,865)
            self.assertTrue(until(lambda:toolbar.stop.isHidden()))
            self.assertEqual(self.chat.messages[-1]["role"],"activity")
            self.assertEqual(self.w.library.assistant_page.page.currentIndex(),1)

    def test_error_decline_and_delete_history(self):
        self.use()
        with patch.object(assistant,"confirm",return_value=False) as confirm:
            self.chat.submit("never send")
            confirm.assert_called_once()
            self.assertEqual(self.chat.messages[-1]["role"],"error")
        self.chat.dismiss(self.chat.messages[-1])
        self.assertEqual(len(self.chat.messages),1)
        ident = self.chat.thread
        self.panel.add_thread.click()
        self.assertNotEqual(ident,self.chat.thread)
        self.panel.history_button.click()
        history = self.panel.history
        entry = history.findChild(ThreadRow,"assistant.thread."+ident)
        self.assertIsNotNone(entry)
        entry.click()
        self.assertEqual(self.chat.thread,ident)
        self.assertIsNone(self.panel.history)
        self.chat.delete(ident)
        self.assertFalse(self.chat.files.load(ident))
        self.assertEqual(self.chat.messages,[])
        with patch.object(assistant,"run_request",side_effect=ValueError("interrupted")):
            self.chat.submit("offline error")
            self.assertEqual(self.chat.messages[-1]["text"],"interrupted")
            self.assertFalse(self.chat.running)

    def test_pasted_image_local_text_and_hard_limit(self):
        self.use()
        image = QImage(42,33,QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        mime = QMimeData()
        mime.setImageData(image)
        self.composer.ask.insertFromMimeData(mime)
        attachment = self.chat.pending[0]
        self.assertEqual(attachment["kind"],"image")
        self.assertIsNotNone(picture(self.chat,attachment,56))
        path = self.base/"fixture.txt"
        path.write_text("one\ntwo\nthree",encoding="utf8")
        self.chat.attach([path]*12)
        self.assertEqual(len(self.chat.pending),LIMIT)
        self.assertFalse(self.composer.add.isEnabled())
        notes,images = assistant._attachment_note(self.w,self.chat.pending)
        self.assertIn("one\ntwo\nthree",notes)
        self.assertEqual(len(images),1)
        self.assertEqual(self.chat.pending[-1]["lineCount"],3)
        self.assertIsNone(self.chat.files.owned({"path":str(path)}))
        with self.assertRaises(ValueError):
            assistant._attachment_note(self.w,[dict(kind="text",name="fixture.txt",path=str(path))])
        self.chat.remove_attachment(attachment)
        self.assertEqual(len(self.chat.pending),LIMIT-1)
        self.assertTrue(self.composer.add.isEnabled())

    def test_multiline_title_and_literal_project_tags_never_rewrite_saved_messages(self):
        from PySide6.QtGui import QTextDocument
        self.use()
        original = 'Test\n<project> & <img src="fixture.png">\nlast'
        self.chat.messages = [dict(id=uid(),role="user",text=original)]
        self.chat.persist()
        self.chat.changed.emit("messages")
        app.processEvents()
        title = self.panel.title
        self.assertEqual(title.text(),"Test…")
        self.assertEqual(title.accessibleName(),original)
        self.assertNotIn("<img",title.toolTip())
        label = QTextDocument()
        label.setHtml(title.toolTip())
        self.assertEqual(label.toPlainText(),original)
        self.panel._update_title()
        self.assertEqual(title.text(),"Test…")
        row = ThreadRow(SimpleNamespace(chat=self.chat),self.chat.thread,original,0)
        self.assertEqual(row.toolTip(),title.toolTip())
        self.assertEqual(row.accessibleName(),original)
        row.deleteLater()
        self.assertEqual(self.chat.files.load(self.chat.thread)[0]["text"],original)
        self.assertEqual(self.panel.view.widget().findChild(UserBubble).full,original)

    def test_user_bubble_folds_real_wrapped_lines_and_keeps_selection(self):
        self.use()
        text = "one 🎞️ two 三 四 👩‍🔧 五 " * 20
        self.chat.messages = [dict(id=uid(),role="user",text=text)]
        self.chat.changed.emit("messages")
        app.processEvents()
        def bubble():
            return self.panel.view.widget().findChild(UserBubble)
        current = bubble()
        self.assertTrue(current.toggle.isVisible())
        self.assertTrue(current.body.toPlainText().endswith("…"))
        self.assertNotIn("\ufffd",current.body.toPlainText())
        folded = current.height()
        current.toggle.click()
        self.assertEqual(current.body.toPlainText(),text)
        self.assertGreater(current.height(),folded)
        self.chat.changed.emit("messages")
        app.processEvents()
        self.assertEqual(bubble().body.toPlainText(),text)
        bubble().toggle.click()
        self.assertEqual(bubble().height(),folded)
        self.assertLessEqual(bubble().width()+32,self.panel.view.width())

    def test_sent_files_flow_and_actions_are_owned(self):
        self.use()
        image = QImage(42,33,QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        path = self.base/"long caption file in the project.txt"
        path.write_text("fixture",encoding="utf8")
        self.chat.attach([image,image,image,path])
        self.chat.messages = [dict(id=uid(),role="user",text="123",attachments=self.chat.pending)]
        self.chat.changed.emit("messages")
        app.processEvents()
        view = self.panel.view.widget()
        pictures = view.findChild(SentPictures)
        chip = view.findChild(FileChip)
        self.assertEqual(len(pictures.images),3)
        first,second,last = pictures.images
        self.assertEqual(first.width(),88)
        self.assertEqual(first.height(),64)
        self.assertEqual(second.x()-first.x(),94)
        self.assertEqual(last.y()-first.y(),70)
        self.assertEqual(last.geometry().right(),second.geometry().right())
        self.assertLessEqual(chip.width(),pictures.width())
        with patch("studio.dialogs.opener",return_value=True) as opener:
            first.click()
            opener.assert_called_once_with(self.chat.files.owned(first.item))
            chip.act("copy")
            self.assertEqual(app.clipboard().text(),str(self.chat.files.owned(chip.item)))
            chip.item = dict(chip.item,path=str(path))
            with patch("studio.dialogs.alerts") as alerts:
                chip.click()
                alerts.assert_called_once()
            self.assertEqual(opener.call_count,1)

    def test_new_output_badge_keeps_reading_position(self):
        self.use()
        self.chat.messages = [dict(id=uid(),role="user",text=str(i)) for i in range(22)]
        self.chat.changed.emit("messages")
        bar = self.panel.view.verticalScrollBar()
        self.assertTrue(until(lambda:bar.maximum()>200 and bar.value()==bar.maximum()))
        bar.setValue(50)
        self.assertFalse(self.panel.following)
        self.chat.messages.append(dict(id=uid(),role="assistant",text="done"))
        self.chat.changed.emit("messages")
        self.assertTrue(until(self.panel.latest.isVisible))
        self.assertEqual(bar.value(),50)
        self.panel.latest.click()
        self.assertTrue(until(lambda:bar.value()==bar.maximum() and self.panel.latest.isHidden()))
        self.assertTrue(self.panel.following)

    def test_steps_group_only_consecutive_successful_reads_and_cap(self):
        from studio.assistant_steps import groups
        self.use()
        reads = [dict(id=uid(),title="查看了画面",done=True,time=.2,completedAfter=3.3),
                 dict(id=uid(),title="synthetic",method="canvas.snapshot",done=True,time=.3),
                 dict(id=uid(),title="failed",method="canvas.snapshot",done=False)]
        writes = [dict(id=uid(),title="test",method="edit",time=.4,done=True) for _ in range(13)]
        self.assertEqual([len(group) for group in groups(reads+writes)],[2,1]+[1]*13)
        self.chat.messages = [dict(id=uid(),role="steps",text="",steps=reads+writes)]
        self.chat.changed.emit("messages")
        app.processEvents()
        def button(name):
            return self.panel.view.widget().findChild(QPushButton,"assistant."+name)
        def targets():
            return self.panel.view.widget().findChildren(QPushButton,"assistant.locate")
        self.assertFalse(button("steps").isChecked())
        self.assertEqual(len(targets()),0)
        button("steps").click()
        self.assertEqual(len(targets()),12)
        self.assertIn("3",button("earlier").text())
        button("earlier").click()
        self.assertEqual(len(targets()),13)
        button("reads").click()
        self.assertEqual(len(targets()),15)
        self.chat.changed.emit("messages")
        app.processEvents()
        self.assertIsNone(button("earlier"))
        self.assertTrue(button("steps").isChecked())
        self.assertTrue(button("reads").isChecked())
        with patch.object(self.w.monitor,"seek") as seek:
            targets()[0].click()
            seek.assert_called_once_with(.2)

    def test_stopping_rings_follow_draft_and_cancellation(self):
        self.use()
        def fake(editor,prompt,**kw):
            editor._ai_job = Mock()
        with patch.object(assistant,"run_request",side_effect=fake):
            self.chat.submit("offline")
            self.chat.stop()
            self.assertTrue(self.composer.send.ring.isVisible())
            self.assertFalse(self.composer.send.isEnabled())
            self.composer.ask.setPlainText("draft")
            self.assertTrue(self.composer.stop_ring.isVisible())
            self.assertFalse(self.composer.stop.isEnabled())
            self.assertTrue(self.composer.send.ring.isHidden())
            self.w._ai_job = None
            self.chat.reply("")
            self.assertTrue(self.composer.stop_ring.isHidden())
            self.assertTrue(self.composer.send.isEnabled())
            self.composer.ask.clear()

    def test_malformed_transcript_and_legacy(self):
        files = Threads(self.w)
        legacy = files._path("conversation")
        legacy.parent.mkdir(parents=True,exist_ok=True)
        records = [dict(id=uid(),role="user",text="fixture prompt")]
        legacy.write_text(json.dumps(records),encoding="utf8")
        self.assertEqual(files.load("conversation"),records)
        with self.assertRaises(ValueError):
            files.workspace("../directory")
        with self.assertRaises(ValueError):
            files.delete("../invalid")
        corrupt = files._path(uid())
        corrupt.parent.mkdir(parents=True,exist_ok=True)
        corrupt.write_text('[{"role":"user","text":"fixture","id":"1","steps":true}]',encoding="utf8")
        self.assertEqual(files.load(corrupt.stem),[])
        self.assertTrue(corrupt.is_file())

    def test_export_files_stay_with_connected_turn_thread(self):
        from studio.agent_export import Receipt
        self.use()
        self.w.settings.setValue("ai/mcp", True)
        self.w.settings.setValue("ai/mcpClients", ["claude"])
        output = self.base / "one-private-export.mp4"
        output.write_bytes(b"synthetic")
        receipt = Receipt(self.chat.thread, "rev", "a", None, output, 1.)
        receipt.deliver(output)
        self.w._agent_export = receipt
        self.addCleanup(delattr, self.w, "_agent_export")
        calls = []
        def offline(provider, path, detail, cache, cancel, *, endpoint, **kw):
            with self.assertRaises(ValueError):
                _cli_request(endpoint, "recording_status", {})
            if not calls:
                self.assertIn(receipt.id, detail)
                self.assertEqual(_cli_request(endpoint, "video_export_status", {})["path"], str(output))
            else:
                self.assertNotIn(receipt.id, detail)
                with self.assertRaises(ValueError):
                    _cli_request(endpoint, "video_export_status", {})
            calls.append(True)
            return dict(reply="done", edits=[])
        with patch.object(assistant, "cli_reply", side_effect=offline), \
             patch.object(assistant, "confirm", return_value=True), \
             patch.object(clients, "executable", return_value="fixture"):
            for index in range(2):
                if index:
                    self.chat.open()
                self.chat.submit("fixture")
                self.assertTrue(until(lambda:not self.chat.running, 30))
                self.assertEqual(self.chat.messages[-1]["text"], "done")
        self.assertEqual(len(calls), 2)

    def test_connected_turn_claims_shortcut_and_groups_undo(self):
        request = _cli_request
        self.use()
        self.w.settings.setValue("ai/mcp",True)
        self.w.settings.setValue("ai/mcpClients",["claude"])
        calls = []
        def offline(provider,path,detail,cache,cancel,*,endpoint,**kw):
            calls.append(endpoint)
            version = request(endpoint,"timeline_get",{})["revision"]
            request(endpoint,"audio_transcribe",{})
            first = request(endpoint,"marker_add",dict(start=.3,name="one",revision=version))
            self.assertTrue(first["applied"])
            updated = request(endpoint,"subtitles_set",dict(revision=first["revision"],
                cues=[dict(start=.15,end=.6,text="fixture")]))
            self.assertTrue(updated["applied"])
            self.assertEqual(request(endpoint,"project_summary",{})["subtitleCount"],1)
            return dict(reply="done", edits=[])
        with patch.object(assistant,"cli_reply",side_effect=offline), \
             patch.object(assistant,"confirm",return_value=True) as approval, \
             patch.object(clients,"executable",return_value="fixture"), \
             patch("speech.analysis.ShortcutPreparation") as start, \
             patch("speech.analysis.analyze",return_value={"segments":[]}) as read:
            self.chat.submit("fixture",prepare_speech=True)
            self.assertTrue(until(lambda:not self.chat.running,30))
            self.assertEqual(self.chat.messages[-1]["text"],"done")
            self.assertEqual(approval.call_count,3)
            start.assert_called_once()
            self.assertIs(read.call_args.kwargs["preparation"],start.return_value)
            start.return_value.cancel.assert_called_once()
        self.assertEqual(len(calls),1)
        self.assertFalse(calls[0].exists())
        self.assertEqual(len(self.doc.undo_stack),1)
        result, = [m for m in self.chat.messages if m["role"]=="result"]
        self.assertTrue(self.chat.can_revert(result))
        self.chat.revert(result)
        self.assertEqual(self.doc.data,self.baseline)
        self.assertTrue(result["reverted"])

    def test_failed_calls_retain_timing_without_raw_payloads(self):
        self.use()
        self.w.settings.setValue("ai/mcp",True)
        self.w.settings.setValue("ai/mcpClients",["claude"])
        def offline(provider,path,detail,cache,cancel,*,endpoint,**kw):
            for _ in range(2):
                with self.assertRaises(ValueError):
                    _cli_request(endpoint,"timeline_get",{})
            return dict(reply="done",edits=[])
        with patch.object(assistant,"cli_reply",side_effect=offline), \
             patch.object(assistant,"confirm",return_value=True), \
             patch.object(clients,"executable",return_value="fixture"), \
             patch("studio.connector.call",side_effect=ValueError("SensitiveFixture/path")):
            self.chat.submit("fixture")
            self.assertTrue(until(lambda:not self.chat.running,30))
        self.assertEqual(self.chat.messages[-1]["text"],"done")
        rows=[s for m in self.chat.messages if m["role"]=="steps" for s in m["steps"]]
        self.assertEqual([s["title"] for s in rows],["未能读取时间线"]*2)
        self.assertTrue(all(not s["done"] and s["phase"]=="failed" for s in rows))
        self.assertLessEqual(0,rows[0]["completedAfter"])
        self.assertLessEqual(rows[0]["completedAfter"],rows[1]["completedAfter"])
        self.assertNotIn("SensitiveFixture",str(self.chat.messages))
        self.assertFalse(self.doc.undo_stack)

    def test_assistant_skips_other_clients_and_stops_during_write_review(self):
        request = _cli_request
        self.use()
        self.w.settings.setValue("ai/mcp",True)
        self.w.settings.setValue("ai/mcpClients",["codex"])
        endpoints = []
        def offline(provider,path,detail,cache,cancel,*,endpoint,**kw):
            endpoints.append(endpoint)
            if endpoint:
                request(endpoint,"marker_add",dict(start=.1,name="late"))
            return dict(reply="idle",edits=[])
        def review(editor,title,*args):
            if title=="应用剪辑":
                self.chat.stop()
            return True
        with patch.object(assistant,"cli_reply",side_effect=offline), \
             patch.object(assistant,"confirm",side_effect=review), \
             patch.object(clients,"executable",return_value="fixture"), \
             patch("speech.analysis.ShortcutPreparation") as start:
            self.chat.submit("fixture",prepare_speech=True)
            self.assertTrue(until(lambda:not self.chat.running))
            self.assertEqual(endpoints,[None])
            self.w.settings.setValue("ai/mcpClients","claude")
            self.chat.submit("manual entry")
            self.assertTrue(until(lambda:not self.chat.running))
            self.assertFalse(endpoints[1].exists())
            start.assert_not_called()
        self.assertEqual(self.doc.data,self.baseline)
        self.assertFalse(self.doc.undo_stack)
        self.assertEqual(self.chat.messages[-1]["role"],"activity")

    def test_real_worker_interrupt_keeps_only_the_next_queued_turn(self):
        self.use()
        started = Event()
        work = []
        def offline(provider,path,detail,cache,cancel,**kw):
            work.append((provider,path,detail))
            if len(work)==1:
                started.set()
                deadline = monotonic()+4
                while monotonic()<deadline:
                    if cancel():
                        raise InterruptedError("fixture interrupted")
                    sleep(.005)
                raise RuntimeError("failed to cancel worker")
            return dict(reply="resumed",edits=[])
        with patch.object(assistant,"cli_reply",side_effect=offline), \
             patch.object(assistant,"confirm",return_value=True), \
             patch.object(clients,"executable",return_value="fixture"):
            self.chat.submit("fixture one")
            self.assertTrue(until(started.is_set))
            self.chat.submit("fixture two")
            self.chat.stop(True)
            self.assertTrue(until(lambda:len(work)==2 and not self.chat.running))
        self.assertIsNone(self.w._ai_job)
        self.assertFalse(self.chat.queued)
        self.assertEqual(work[0][0:2],("claude","fixture"))
        self.assertIn("fixture two",work[1][2])
        self.assertEqual(self.chat.messages[-1]["text"],"resumed")
        self.assertEqual([m["role"] for m in self.chat.messages],["user","activity","user","assistant"])

    def test_retry_keeps_the_last_prompt_and_its_attachment(self):
        self.use()
        prompt = self.base/"offline.txt"
        prompt.write_text("fixture text",encoding="utf8")
        self.chat.attach([prompt])
        replies = []
        def fake(editor,prompt,**kw):
            replies.append((prompt,kw["attachments"]))
            kw["on_reply"](f"result {len(replies)}")
        with patch.object(assistant,"run_request",side_effect=fake):
            self.chat.submit("synthetic request")
            self.chat.retry(self.chat.messages[-1])
        self.assertEqual(len(replies),2)
        self.assertEqual(replies[0],replies[1])
        self.assertEqual([m["text"] for m in self.chat.messages],["synthetic request","result 2"])

    def test_synthetic_errors_offer_only_manual_next_actions(self):
        self.use()
        for failure,action in [("usage limit","switchProvider"),("not logged in","signIn"),
                               ("model invalid","chooseModel")]:
            with patch.object(assistant,"run_request",side_effect=ValueError(failure)) as request:
                self.chat.submit("synthetic")
                request.assert_called_once()
            self.assertEqual(self.chat.messages[-1]["action"],action)
            self.assertFalse(self.chat.running)
            self.chat.dismiss(self.chat.messages[-1])


class ConversationCopy(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        capture = project(self.base)
        self.doc = SimpleNamespace(data=storage.load(
            storage.capture_project(capture,[.5],False))[0])
        self.host = SimpleNamespace(data=self.base/"state")
        self.source = self.base/"录制测试.dogscproject"/"project.json"
        self.editor = SimpleNamespace(origin=self.source,source=self.source,doc=self.doc,host=self.host)

    def test_package_copy_is_scoped_and_cancellable(self):
        temp = self.base/"attachments"
        temp.mkdir(exist_ok=True)
        text = temp/"local.txt"
        text.write_text("only-the-staged-content",encoding="utf8")
        current = uid()
        files = Threads(self.editor)
        attached = files.attach(current,text)
        files.save(current,[dict(role="user",id=uid(),text="fixture",attachments=[attached])])
        source = files._path(current)
        original = source.read_bytes()
        untrusted = self.base/"unrelated.txt"
        untrusted.write_text("out of scope",encoding="utf8")
        not_owned = dict(id=uid(),kind="text",name=untrusted.name,path=str(untrusted))
        records = files.load(current)
        records[0]["attachments"].append(not_owned)
        other = uid()
        files.save(other,records)
        dest = self.base/"copy.dogscproject"
        stage = files.copy_for_save()
        self.assertIsNotNone(stage)
        def interrupted(target,folder,cancel):
            stage(target,folder,lambda:True)
        with self.assertRaises(InterruptedError):
            storage.save(self.doc.data,dest,create=True,conversations=interrupted)
        self.assertFalse(dest.exists())
        storage.save(self.doc.data,dest,create=True,conversations=stage)
        other_editor = SimpleNamespace(origin=dest/"project.json",source=dest/"project.json",
                                       doc=self.doc,host=self.host)
        duplicate = Threads(other_editor)
        self.assertEqual(len(duplicate.load(other)[0]["attachments"]),1)
        attached = duplicate.load(current)[0]["attachments"][0]
        new_file = duplicate.owned(attached)
        self.assertTrue(new_file.is_relative_to(dest))
        self.assertTrue(Path(attached["path"]).is_relative_to(dest))
        self.assertEqual(new_file.read_text(encoding="utf8"),"only-the-staged-content")
        self.assertFalse(any(dest.rglob("unrelated.txt")))
        duplicate.delete(current)
        self.assertFalse(duplicate.load(current))
        self.assertEqual(source.read_bytes(),original)
        self.assertEqual(untrusted.read_text(encoding="utf8"),"out of scope")

    def test_mac_package_is_read_only_and_relative_attachments_are_rebound(self):
        package = Threads(self.editor)
        ident = uid()
        text = self.base/"caption.srt"
        text.write_text("imported",encoding="utf8")
        item = package.attach(ident,text)
        files = package._path(ident)
        files.parent.mkdir(parents=True,exist_ok=True)
        leaf = Path(item["path"]).name
        item["path"] = f"/private/test.dogscproject/AI/工作区/{ident}/attachments/{leaf}"
        records = [dict(role="user",text="import",id=uid(),attachments=[item])]
        files.write_text(json.dumps(records),encoding="utf8")
        snapshot = files.read_bytes()
        self.editor.origin = None
        imported = Threads(self.editor)
        self.assertEqual(imported.load(ident),records)
        self.assertEqual(imported.owned(item).read_text(encoding="utf8"),"imported")
        imported.delete(ident)
        self.assertFalse(imported.load(ident))
        self.assertEqual(files.read_bytes(),snapshot)


class MeterParity(unittest.TestCase):
    def test_original_meter_pixels_and_paused_state(self):
        with ZipFile(ARCHIVE) as stock:
            for dark in (False,True):
                for high in (False,True):
                    folder = ("dark" if dark else "light")+("-2x" if high else "-1x")
                    clock = json.loads(stock.read(folder+"/clock.json"))
                    period,phase,stamps,frames,paused = _film(dark,high)
                    self.assertGreater(len(frames),12)
                    self.assertAlmostEqual(period,.9817477042468103)
                    self.assertGreaterEqual(phase,0)
                    self.assertLess(phase,period)
                    self.assertEqual(stamps,sorted(set(stamps)))
                    self.assertEqual(stamps[0],0)
                    self.assertLess(stamps[-1],period)
                    self.assertEqual(len(stamps),len(clock["frames"]))
                    for offset,(stamp,index) in enumerate(clock["frames"]):
                        data = stock.read(f"{folder}/{index}.png")
                        self.assertEqual(clock["sourceFrameSHA256"][str(index)],sha256(data).hexdigest())
                        pair = QImage.fromData(data,"PNG")
                        width,height = (38,36) if high else (19,18)
                        self.assertEqual(stamps[offset],stamp)
                        self.assertEqual(frames[offset],pair.copy(0,0,width,height))
                        self.assertEqual(paused,pair.copy(0,height,width,height))

