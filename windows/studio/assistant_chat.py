"""State for one editor's assistant. Tasks survive library page changes."""
from __future__ import annotations

import time
from typing import NamedTuple

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from .assistant_setup import Providers
from .assistant_threads import LIMIT, Threads, title
from .document import uid
from .theme import tr


class QueuedMessage(NamedTuple):
    text: str
    attachments: list
    prepare_speech: bool


def elapsed_text(duration):
    seconds = max(1,int(duration+.5))
    if seconds<60:
        return tr("%lld 秒").replace("%lld",str(seconds))
    return tr("%lld 分 %lld 秒").replace("%lld",str(seconds//60),1).replace("%lld",str(seconds%60))


def _classify(error, key):
    """Map a CLI diagnostic to AgentChatModel.Message.Action without acting on it."""
    from .preference_clients import PROVIDERS
    text = str(error).lower()
    provider = PROVIDERS[key]
    if any(word in text for word in ("not logged in","authentication","invalid api key",
                                      "unauthorized","login required","not authenticated",
                                      "please run /login","please log in","401")):
        return "signIn",tr("%@ 还没有登录。").replace("%@",provider)
    if any(word in text for word in ("quota","usage limit","rate limit","credit balance","429")):
        return "switchProvider",tr("%@ 的使用额度已用完。可以换一个 AI 接着这段对话继续。").replace("%@",provider)
    if "model" in text and any(word in text for word in (
            "not found","model_not_found","not available","unknown","not supported","invalid")):
        return "chooseModel",tr("这个模型不能用你的账号调用，换一个模型试试。")
    return None,None


def project_labels(doc):
    seconds = max(0,int(doc.duration))
    clock = (f"{seconds//3600}:{seconds//60%60:02}:{seconds%60:02}" if seconds>=3600
             else f"{seconds//60}:{seconds%60:02}")
    result = [tr("时长 %@").replace("%@",clock)]
    data = doc.data
    kinds = [effect.get("type") for effect in data["effects"]]
    for key,count in (("%lld 条字幕",kinds.count("subtitle")),
                      ("%lld 处运镜",kinds.count("zoom")+kinds.count("tilt")),
                      ("%lld 处标记",len(data.get("markers",()))),
                      ("%lld 个素材",len(data.get("assets",())))):
        if count:
            result.append(tr(key).replace("%lld",str(count)))
    return result


class Chat(QObject):
    changed = Signal(str)
    activity = Signal(float)

    def __init__(self, library):
        super().__init__(library)
        self.library = library
        self.editor = library.window()
        self.doc = library.doc
        self.providers = Providers(library)
        self.files = Threads(self.editor)
        self.thread, self.messages = self.files.latest()
        self.pending = []
        self.queued = []
        self.turn = None
        self.stopping = self.interrupt = self.local = False
        self.started = self.position = self.progress = 0.
        self.steps = None
        self.references = []
        self.prepare_speech = False
        self.applied = {}
        self.expanded = set()
        self.restore_legacy()
        self.providers.changed.connect(self._provider_update)

    def _provider_update(self):
        if self.providers.active:
            self.local = False
        self.changed.emit("providers")

    def switch_provider(self, key):
        from .preference_clients import PROVIDERS
        current = self.providers.active
        if self.running or key==current or key not in self.providers.entries:
            return
        if not self.providers.entries[key].path:
            return
        self.providers.select(key)
        if current and self.messages:
            while self.messages and self.messages[-1].get("isProviderSwitch") is True:
                self.messages.pop()
            caption = tr("已切换到 %@，接着这段对话继续").replace("%@",PROVIDERS[key])
            self.messages.append(dict(id=uid(),role="activity",text=caption,isProviderSwitch=True))
            self.persist()
            self.changed.emit("messages")

    def retry(self, message, provider=None):
        if self.running or message not in self.messages:
            return
        if provider:
            if provider not in self.providers.entries or not self.providers.entries[provider].path:
                return
            self.dismiss(message)
            self.switch_provider(provider)
            request = next((m for m in reversed(self.messages) if m["role"]=="user"),None)
            if request is not None:
                self.pending = list(request.get("attachments") or [])
                self.submit(request["text"])
            return
        index = self.messages.index(message)
        source = next((i for i in range(index-1,-1,-1) if self.messages[i]["role"]=="user"),None)
        if source is None:
            return
        request = self.messages[source]
        if not any(m["role"]=="user" for m in self.messages[index+1:]):
            del self.messages[index:]
            if source==len(self.messages)-1:
                self.messages.pop()
        self.pending = list(request.get("attachments") or [])
        self.submit(request["text"])

    @property
    def running(self):
        return self.turn is not None

    @property
    def connected(self):
        return bool(self.providers.active or self.local or self.running)

    @property
    def title(self):
        return title(self.messages) or tr("新对话")

    def _active(self):
        return not self.editor.is_closed and not self.editor._closing and self.doc is self.editor.doc

    def restore_legacy(self):
        self.library.history = [("你" if m["role"]=="user" else "DogSC",m["text"])
                                for m in self.messages if m["role"] in ("user","assistant","error")]

    def persist(self):
        try:
            self.files.save(self.thread,self.messages)
        except (OSError,ValueError) as error:
            self.editor.notify(str(error))
        self.restore_legacy()

    def copy_instructions(self):
        from .preference_clients import copy_config
        try:
            text = copy_config(self.editor.host.data,True)
        except (OSError,RuntimeError,ValueError) as error:
            self.editor.notify(str(error))
            return False
        QApplication.clipboard().setText(text)
        return True

    def workspace(self):
        from .dialogs import opener
        try:
            opener(self.files.workspace(self.thread))
        except (OSError,ValueError) as error:
            self.editor.notify(str(error))

    def open(self, ident=None):
        if self.running:
            return
        records = self.files.load(ident) if ident else []
        if ident and not records:
            return
        self.thread, self.messages = ident or uid(), records
        self.expanded.clear()
        self.queued.clear()
        self.pending.clear()
        self.library.query = ""
        self.local = not self.providers.active
        self.restore_legacy()
        self.changed.emit("thread")

    def delete(self, ident):
        if self.running:
            return
        try:
            self.files.delete(ident)
            if ident == self.thread:
                self.open()
        except (OSError, ValueError) as error:
            self.editor.notify(str(error))

    def attach(self, values):
        count = len(self.pending)
        for value in values:
            if len(self.pending) >= LIMIT:
                break
            try:
                item = self.files.attach(self.thread,value)
                if item:
                    if isinstance(value,QImage):
                        item["name"] = tr("粘贴的图片 %lld.png").replace("%lld",str(len(self.pending)+1))
                    self.pending.append(item)
            except (OSError,ValueError) as error:
                self.editor.notify(str(error))
        if len(self.pending) != count:
            self.changed.emit("attachments")

    def remove_attachment(self, item):
        if item in self.pending:
            self.pending.remove(item)
            self.changed.emit("attachments")

    def remove_queued(self, index):
        if 0 <= index < len(self.queued):
            self.queued.pop(index)
            self.changed.emit("queue")

    def submit(self, prompt, *, prepare_speech=False):
        if self.stopping or not self._active():
            return
        prompt = prompt.strip()
        if not prompt and not self.pending:
            return
        self.library.query = ""
        prompt = prompt or tr("参考附件")
        attachments, self.pending = self.pending, []
        if self.running:
            self.queued.append(QueuedMessage(prompt,attachments,prepare_speech))
            self.changed.emit("queue")
        else:
            self._start(prompt,attachments,prepare_speech)

    def _start(self, prompt, attachments, prepare_speech=False):
        if not self._active():
            return
        self.turn = uid()
        self.library.busy = True
        self.local = not self.providers.active
        self.position, self.started = self.doc.position, time.monotonic()
        self.last_event, self.last_completed, self.last_tool = self.started, 0., None
        self.steps, self.progress = None, 0.
        self.references = attachments
        self.prepare_speech = prepare_speech
        user = dict(id=uid(),role="user",text=prompt)
        if attachments:
            user["attachments"] = attachments
        self.messages.append(user)
        self.persist()
        self.changed.emit("start")
        self.library.command.emit(prompt)

    def dispatch(self, prompt):
        from .assistant import run_request
        turn = self.turn

        def relay(callback):
            def f(*args):
                if self.turn == turn and self._active():
                    callback(*args)
            return f

        try:
            context = [(m["role"],m["text"]) for m in self.messages[:-1]
                       if m["role"] in ("user","assistant") and m.get("text")]
            return run_request(self.editor, prompt, thread=self.thread, on_progress=relay(self.on_progress),
                on_step=relay(self.on_step), on_applied=relay(self.on_applied),
                on_result=relay(self.on_result), on_reply=relay(self.reply),
                on_error=relay(lambda message:self.reply(message,error=True)),
                attachments=self.references, history=context[-24:], prepare_speech=self.prepare_speech)
        except Exception as exc:
            relay(lambda message:self.reply(message,error=True))(str(exc))

    def on_progress(self, amount):
        self.last_event = time.monotonic()
        self.progress = amount
        self.activity.emit(amount)

    def on_step(self, key, values):
        self.last_event = time.monotonic()
        if self.steps is None:
            self.steps = dict(id=uid(),role="steps",text="",turn=self.turn,steps=[])
            self.messages.append(self.steps)
        entries = self.steps["steps"]
        step = dict(id=uid(), title=values.get("summary") or values["title"],
                    method=values.get("method",key), done=values.get("done",False),
                    detail=values.get("detail") or "", time=values.get("seek"))
        step["phase"] = values.get("phase") or ("succeeded" if step["done"] else "running")
        for field in ("images","frameCount","firstFrame","lastFrame"):
            if field in values:
                step[field] = values[field]
        pending = None
        if entries and entries[-1].get("phase")=="running" and entries[-1]["method"]==step["method"]:
            pending = entries[-1]
            step["id"] = entries[-1]["id"]
            entries[-1] = step
        else:
            entries.append(step)
        if step["done"] or step["phase"]=="failed":
            step["completedAfter"] = max(0.,self.last_event-self.started)
        if step["done"]:
            self.last_completed = self.last_event
            self.last_tool = ((pending["title"], pending["detail"]) if pending
                              else (values.get("title") or step["title"], ""))
        self.changed.emit("step")

    def on_applied(self, before, after):
        if self.doc.undo_stack:
            self.applied[self.turn] = (after,id(self.doc.undo_stack[-1]))

    def on_result(self, delta):
        self.messages.append(dict(id=uid(),role="result",turn=self.turn,
                                  text=tr("本轮修改已应用"),changes=delta))
        self.changed.emit("result")

    def reply(self, text, error=False):
        if not self._active():
            return
        stopped = self.stopping
        interrupt = self.interrupt and bool(self.queued)
        self.library.busy = self.stopping = self.interrupt = False
        self.turn, self.steps, self.references = None,None,[]
        self.prepare_speech = False
        if stopped:
            status = "已打断，继续处理你的新消息" if interrupt else "已停止"
            self.messages.append(dict(id=uid(),role="activity",text=tr(status)))
        elif text:
            entry = dict(id=uid(),role="error" if error else "assistant",text=str(text))
            if error:
                provider = self.providers.active
                if provider:
                    action,description = _classify(text,provider)
                    if action:
                        entry.update(action=action,text=description,detail=str(text))
                        if action=="signIn":
                            self.providers.entries[provider].state = "signed_out"
            else:
                entry["meta"] = " · ".join(x for x in (
                    self.providers.name() if self.providers.active else "",
                    elapsed_text(time.monotonic()-self.started)) if x)
            self.messages.append(entry)
        self.persist()
        self.changed.emit("end")
        if self.queued:
            QTimer.singleShot(0,self,self._send_queue)

    def _send_queue(self):
        if not self.queued or self.running or not self._active():
            return
        queued,self.queued = self.queued,[]
        self._start("\n".join(q.text for q in queued), [a for q in queued for a in q.attachments],
                    len(queued)==1 and queued[0].prepare_speech)

    def stop(self, interrupt=False):
        if self.stopping:
            return
        if not interrupt:
            self.queued.clear()
        if not self.running:
            if interrupt:
                self._send_queue()
            return
        self.stopping = True
        self.interrupt = interrupt
        feedback = getattr(getattr(self.editor,"timeline",None),"_agent_feedback",None)
        if feedback is not None:
            feedback.clear()
        self.changed.emit("stopping")
        if self.editor._ai_job is not None:
            self.editor._ai_job.cancel()
        else:
            self.reply("")

    def dismiss(self, item):
        if item.get("role")=="error" and item in self.messages:
            self.messages.remove(item)
            self.persist()
            self.changed.emit("messages")

    def can_revert(self, item):
        if self.running or item.get("reverted") or not self.doc.undo_stack or self.doc._gesture:
            return False
        return self.applied.get(item.get("turn")) == (self.doc.revision,id(self.doc.undo_stack[-1]))

    def revert(self, item):
        if not self.can_revert(item):
            self.editor.notify(tr("未能撤销本轮修改"))
            return
        self.doc.undo()
        item["reverted"] = True
        self.editor.monitor.seek(self.doc.position)
        self.editor.changed_selection()
        self.persist()
        self.changed.emit("messages")

    def preview(self, seconds):
        self.editor.monitor.pause()
        self.editor.monitor.seek(float(seconds))
        self.editor.monitor.play()

    def shutdown(self):
        self.providers.shutdown()
        self.queued.clear()
        self.turn = None

