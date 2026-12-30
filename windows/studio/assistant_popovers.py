"""EditorAIInspector.swift's in-panel history and content-sized model popover."""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QPushButton, QSizePolicy, QWidget

from ui_motion import Motion
from .assistant_panel import _quiet_button, _shadow, _well
from .assistant_setup import ActivityRing, Mark, pill_style, text_label
from .preference_clients import EFFORTS, PROVIDERS
from .segmented import Segments
from .theme import button, clear, col, ink, line, row, scroll, tool, tr

ALIGN = Qt.AlignmentFlag
SHORT_NAMES = {"agy":"Antigravity","claude":"Claude","codex":"Codex"}


def _older(model):
    text = model.summary.lower()
    return "older" in text or "previous" in text


def _summary(key, model):
    """AgentChatModel.modelUse and antigravitySummary, including catalog order."""
    powerful = "最强，适合复杂的多步修改和创作"
    quick = "更快，适合改字幕、调参数"
    main = "主力模型，日常修改的首选"
    balanced = "均衡，适合常规修改"
    if key=="claude":
        return tr({"opus":powerful,"sonnet":main,"haiku":quick}.get(model.slug,model.summary))
    if key=="agy":
        text = (model.name+" "+model.slug).lower()
        options = [(("orchestrator",),"多步编排模式，适合复杂串联任务"),
                   (("opus","carbon","ultra"),powerful),(("sonnet","neon","pro"),main),
                   (("hydrogen","flash","haiku","mini"),quick)]
        fallback = balanced
    else:
        text = (model.summary+" "+model.slug).lower()
        options = [(("frontier","most demanding","most capable"),powerful),
                   (("fast","efficient","affordable","mini","nano"),quick),
                   (("codex",),"擅长生成动画和脚本"),(("balanced","straightforward"),balanced)]
        fallback = main
    meaning = next((title for keys,title in options if any(token in text for token in keys)),fallback)
    prefix = tr("旧版")+" · " if key=="codex" and _older(model) else ""
    return prefix+tr(meaning)


def _hint(effort):
    if effort in ("minimal","low"):
        return "最快，适合简单的修改。"
    if effort=="medium":
        return "日常修改用“中”就够了。"
    if effort=="high":
        return "更仔细，适合多步修改，会慢一些。"
    return "最仔细，适合复杂的创作，会明显更慢。"


def _press(item):
    item.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    item.setStyleSheet("QPushButton{padding:0;border:none;background:transparent;border-radius:8px;}"
                       f"QPushButton:hover{{background:{ink.control};}}"
                       f"QPushButton:pressed{{background:{ink.hover};}}")


def _hair(layout, side=8, gap=6):
    bar = row(margin=(side,gap,side,gap))
    bar.addWidget(line())
    layout.addLayout(bar)


def _heading(layout, text):
    bar = row(margin=(10,6,10,4))
    bar.addWidget(text_label(text,12,ink.mark))
    layout.addLayout(bar)


def _pair(text, detail, title_color, note_color, weight):
    block = QWidget()
    block.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    pair = col(block,gap=2)
    for content,side,color,width in ((text,14,title_color,weight),(detail,12,note_color,400)):
        if content:
            label = text_label(content,side,color,width)
            label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            pair.addWidget(label)
    return block


def _scroll(content):
    view = scroll(content)
    view.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    return view


class ModelCard(QWidget):
    def __init__(self, chat):
        super().__init__()
        self.chat, self.providers = chat,chat.providers
        self.setObjectName("assistant.modelCard")
        self.setFixedSize(310,460)
        self.body = col(self,6)
        self.key = None
        self.view = None
        self.providers.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        active = self.providers.active
        scroll_y = self.view.verticalScrollBar().value() if self.view and active==self.key else 0
        if active!=self.key:
            self.key = active
            self.expanded = False
        clear(self.body)
        self.view = self.switcher = self.effort = None
        if active is None:
            return
        available = [k for k,v in self.providers.entries.items() if k==active or v.path]
        if len(available)>1:
            self._switcher(available)
            _hair(self.body)
        selected = self.providers.model()
        _heading(self.body,"模型")
        if self.providers.models():
            self._list(selected)
            if scroll_y:
                QTimer.singleShot(0,self.view,lambda:self.view and self.view.verticalScrollBar().setValue(scroll_y))
        elif active in self.providers.jobs or active=="agy" and self.providers.entries[active].state!="failed":
            self.body.addWidget(ActivityRing(),1,ALIGN.AlignCenter)
        else:
            strip = row(margin=(10,8,10,0),gap=8)
            hint = text_label("没能读取模型列表。",13,ink.secondary)
            hint.setWordWrap(True)
            strip.addWidget(hint,1)
            strip.addWidget(_quiet_button("重试",lambda:self.providers.scan(active,force=True)))
            self.body.addLayout(strip)
            self.body.addStretch()
        if selected and len(selected.efforts)>1:
            _hair(self.body)
            self._efforts(selected)
        _hair(self.body)
        self._account()

    def _switcher(self, available):
        _heading(self.body,"AI")
        inset = row(margin=(6,4,6,0))
        self.switcher = Segments([(k,SHORT_NAMES[k],None) for k in available],
                                 self.key,self.chat.switch_provider,self)
        for key,b in self.switcher.buttons.items():
            b.setAccessibleName(PROVIDERS[key])
            b.setToolTip(PROVIDERS[key])
        self.switcher.setDisabled(self.chat.running)
        inset.addWidget(self.switcher)
        self.body.addLayout(inset)
        if self.chat.messages:
            hint = row(margin=(10,6,10,0))
            info = text_label("切换后接着当前对话继续。",12,ink.mark)
            info.setWordWrap(True)
            hint.addWidget(info)
            self.body.addLayout(hint)

    def _models_row(self, stack, model, selected):
        current = model.slug==getattr(selected,"slug",None)
        option = button("",lambda:self.providers.set_model(model,self.providers.options(self.key)["effort"]))
        _press(option)
        option.setObjectName("assistant.model."+model.slug)
        option.setAccessibleName(model.name)
        option.setCheckable(True)
        option.setChecked(current)
        note = _summary(self.key,model)
        option.setFixedHeight(50 if note else 33)
        option.setToolTip("\n".join((model.name,note)))
        strip = row(option,(10,8,10,8),10)
        strip.addWidget(_pair(model.name,note,ink.title,ink.secondary,500),1)
        if current:
            strip.addWidget(Mark("check",14,ink.action),0,ALIGN.AlignTop)
        else:
            strip.addSpacing(14)
        stack.addWidget(option)

    def _toggle(self):
        self.expanded = not self.expanded
        self.refresh()

    def _list(self, selected):
        items = self.providers.models()
        current = [m for m in items if not _older(m)]
        sequence = current or items
        extra = list(sequence[3:])+([m for m in items if _older(m)] if current else [])
        content = QWidget()
        stack = col(content,(0,0,0,4))
        for model in sequence[:3]:
            self._models_row(stack,model,selected)
        if extra:
            expanded = self.expanded or selected in extra
            more = button("",self._toggle)
            more.setObjectName("assistant.moreModels")
            more.setAccessibleName(tr("更多模型"))
            _press(more)
            more.setFixedHeight(30)
            strip = row(more,(10,0,10,0),6)
            strip.addWidget(text_label("更多模型",13,ink.secondary))
            strip.addWidget(text_label(str(len(extra)),12,ink.mark))
            strip.addStretch()
            strip.addWidget(Mark("chevronUp" if expanded else "chevronDown",10,ink.secondary))
            stack.addWidget(more)
            if expanded:
                for model in extra:
                    self._models_row(stack,model,selected)
        stack.addStretch()
        self.view = _scroll(content)
        self.body.addWidget(self.view,1)

    def _efforts(self, model):
        current = self.providers.options(self.key)["effort"] or model.default
        strip = col(margin=(10,0,10,4),gap=6)
        top = row()
        top.addWidget(text_label("思考强度",13))
        top.addStretch()
        top.addWidget(text_label(EFFORTS.get(current,current),13,ink.secondary))
        strip.addLayout(top)
        choices = [(key,EFFORTS.get(key,key),None) for key in model.efforts]
        self.effort = Segments(choices,current if current in model.efforts else model.efforts[0],
                               lambda value:self.providers.set_model(model,value),self)
        strip.addWidget(self.effort)
        note = text_label(_hint(current),12,ink.mark)
        note.setWordWrap(True)
        strip.addWidget(note)
        self.body.addLayout(strip)

    def _account(self):
        strip = row(margin=(10,6,10,6),gap=8)
        state = self.providers.entries[self.key].state
        dot = QWidget()
        dot.setFixedSize(6,6)
        status,color = {"ready":("已登录","#69CA96" if ink.dark else "#198953"),
                        "signed_out":("未登录",ink.signal),
                        "signing_in":("等待登录…",ink.mark)}.get(state,("检查中…",ink.mark))
        dot.setStyleSheet(f"background:{color};border-radius:3px;")
        strip.addWidget(dot)
        strip.addWidget(text_label(PROVIDERS[self.key]+" · "+tr(status),13,ink.secondary),1)
        if state in ("signed_out","signing_in"):
            control = _quiet_button("登录" if state=="signed_out" else "刷新",
                                    lambda:self.providers.act(self.key),state=="signed_out")
            control.setMinimumWidth(42)
            strip.addWidget(control)
        self.body.addLayout(strip)


def _relative(date):
    seconds = max(0,round(time.time()-date))
    for divisor, label, name in ((31536000,"年","year"),(2592000,"个月","month"),
              (604800,"周","week"),(86400,"天","day"),(3600,"小时","hour"),(60,"分钟","minute")):
        if seconds>=divisor:
            n = seconds//divisor
            if name=="day" and n==1:
                return "yesterday" if ink.language=="en" else "昨天"
            if ink.language=="en":
                return f"{n} {name}"+("s" if n>1 else "")+" ago"
            return f"{n} {label}前"
    return "now" if ink.language=="en" else "现在"


class ThreadRow(QPushButton):
    def __init__(self, history, ident, title, date):
        from .assistant_messages import plain_tip, thread_heading
        super().__init__()
        self.setObjectName("assistant.thread."+ident)
        self.setAccessibleName(title)
        self.setToolTip(plain_tip(title))
        _press(self)
        self.setFixedHeight(48)
        strip = row(self,(10,7,10,7),8)
        strip.addWidget(_pair(thread_heading(title),_relative(date),ink.title,ink.mark,400),1)
        self.remove = tool("trash","删除这段对话",lambda:history.delete(ident),24,14,ink.secondary)
        strip.addWidget(self.remove)
        self.remove.hide()
        self.clicked.connect(lambda:history.open(ident))
        self.setDisabled(history.chat.running)

    def enterEvent(self,event):
        self.remove.setVisible(self.isEnabled())
        super().enterEvent(event)

    def leaveEvent(self,event):
        self.remove.hide()
        super().leaveEvent(event)


class History(QWidget):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel, self.chat = panel,panel.chat
        self.setObjectName("assistant.history")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.card = QFrame(self)
        _well(self.card)
        _shadow(self.card,.12,16,6)
        self.effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.effect)
        self.reveal = Motion(self,"panel",self._animate)
        self.reveal.finished.connect(self._settled)
        self.closing = False
        self.body = col(self.card,6)
        self.refresh()
        self.raise_()
        self.reveal.play()

    def refresh(self):
        clear(self.body)
        top = row(margin=(10,4,4,4))
        top.addWidget(text_label("对话记录",13,weight=600),1)
        self.new = button("新对话",lambda:self.open(None),"plus",size=11)
        self.new.setStyleSheet(pill_style(False))
        self.new.setFixedHeight(26)
        self.new.setDisabled(self.chat.running or not self.chat.messages)
        top.addWidget(self.new)
        self.body.addLayout(top)
        _hair(self.body,0,4)
        others = [entry for entry in self.chat.files.summaries() if entry[0]!=self.chat.thread]
        if others:
            content = QWidget()
            items = col(content)
            for entry in others:
                items.addWidget(ThreadRow(self,*entry))
            items.addStretch()
            view = _scroll(content)
            view.setFixedHeight(min(320,max(40,self.panel.height()-112),items.sizeHint().height()))
            self.body.addWidget(view)
        else:
            inset = row(margin=(10,8,10,8))
            hint = text_label("还没有更早的对话。开始新对话后，当前这段会保存在这里。",13,ink.secondary)
            hint.setWordWrap(True)
            inset.addWidget(hint)
            self.body.addLayout(inset)
        self.arrange()

    def arrange(self):
        self.setGeometry(self.panel.rect())
        w = min(300,self.width()-16)
        self.card.setFixedWidth(w)
        self.card.adjustSize()
        self._animate(self.reveal.current)

    def _animate(self, value):
        self.effect.setOpacity(max(0.,min(1.,value)))
        self.card.move(self.width()-8-self.card.width(),round(40-6*(1-value)))

    def _settled(self):
        if self.closing:
            self.hide()
            self.deleteLater()
        else:
            self.effect.setEnabled(False)

    def dismiss(self):
        if self.closing:
            return
        self.closing = True
        self.panel.history = None
        self.effect.setEnabled(True)
        self.reveal.play(0)

    def delete(self, ident):
        self.chat.delete(ident)
        self.refresh()

    def open(self, ident):
        self.chat.open(ident)
        self.dismiss()

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self,event):
        if not self.card.geometry().contains(event.position().toPoint()):
            self.dismiss()
        event.accept()
