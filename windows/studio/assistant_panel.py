"""Original EditorAIInspector setup, thread header, starting points and composer."""
from __future__ import annotations
from math import ceil

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QFrame, QGraphicsDropShadowEffect,
    QFileDialog, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
    QStackedLayout, QWidget)

from .assistant_chat import project_labels
from .assistant_setup import ActivityRing, Mark, Setup, text_label, pill_style
from .assistant_threads import LIMIT, TEXTS, IMAGES
from .assistant_text import AssistantLabel, advance, lines, paint, elide
from .theme import button, clear, col, glyph, ink, line, menu, panel, row, scroll, symbol, tool, tr

OFF = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
ALIGN = Qt.AlignmentFlag


def _shadow(widget, opacity, radius, dy):
    shade = QGraphicsDropShadowEffect(widget)
    shade.setColor(QColor(0,0,0,round(255*opacity)))
    shade.setBlurRadius(radius)
    shade.setOffset(0,dy)
    widget.setGraphicsEffect(shade)


def _well(widget, radius=12):
    widget.setObjectName("aiWell")
    widget.setStyleSheet(f"QFrame#aiWell{{background:{ink.raised};border:1px solid {ink.fine};"
                         f"border-radius:{radius}px;}}")


def _quiet_button(text, callback, primary=False):
    result = button(text,callback)
    result.setStyleSheet(pill_style(primary,7,12))
    result.setFixedHeight(26)
    return result


def _suggestion(mark, title, prompt, prepare_speech, send):
    item = button("",lambda:send(tr(prompt or title),prepare_speech=prepare_speech))
    item.setObjectName("assistant.suggestion")
    item.setAccessibleName(tr(title))
    item.setToolTip(tr(prompt or title))
    item.setMinimumHeight(36)
    item.setStyleSheet("QPushButton{background:transparent;padding:0;border-radius:7px;}"
                       f"QPushButton:hover{{background:{ink.control};}}"
                       f"QPushButton:pressed{{background:{ink.hover};}}")
    layout = row(item,(7,0,7,0),8)
    layout.addWidget(Mark(mark,16))
    item.content = content = AssistantLabel(title,13,weight=500,wrap=True)
    content.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    content.setMinimumWidth(0)
    layout.addWidget(content,1)
    layout.addSpacing(10)
    layout.addWidget(Mark("arrowRight",13,ink.mark))
    return item


class StartingPoints(QWidget):
    """SwiftUI's bottom-aligned welcome block with a minimum spacer above it."""
    def __init__(self, chat):
        super().__init__()
        self.mark = Mark("dog",43,parent=self)
        self.title = AssistantLabel("想怎么改这段视频？",17,weight=600,parent=self,wrap=True)
        self.context = AssistantLabel(" · ".join(project_labels(chat.doc)),12,ink.secondary,500,self,wrap=True)
        self.context.setVisible(bool(self.context.text()))
        self.detail = AssistantLabel("助手会直接编辑当前项目。你可以预览结果，再决定是否撤销。",12.5,
                                     ink.body,parent=self,spacing=3,wrap=True)
        self.divider = line()
        self.divider.setParent(self)
        self.choices = []
        for icon,name,prompt,prepare in (("scissors","智能剪辑","帮我智能剪辑这个项目。",True),
                                         ("subtitle","生成中英双语字幕","",True),
                                         ("sparkle","在开头做一个标题动画","",False),
                                         ("waveform","加一段轻柔的背景音乐","",False)):
            item = _suggestion(icon,name,prompt,prepare,chat.submit)
            item.setParent(self)
            self.choices.append(item)

    def arrange(self):
        def metrics(width):
            heading = self.title.line_height(width)
            context = self.context.line_height(width) if self.context.text() else 0
            note = self.detail.line_height(width)
            choices = [max(36,item.content.line_height(width-55)) for item in self.choices]
            minimum = (18+43+13+heading+(12+context if context else 0)+12+note+
                       15+1+12+sum(choices)+2*(len(choices)-1)+16)
            return minimum,heading,context,note,choices

        width = max(1,self.width()-32)
        available = self.parentWidget().height() if self.parentWidget() else self.height()
        if metrics(width)[0]>available:
            # Native compact, vertically scrollable content reserves the scroller gutter.
            width = max(1,width-17)
        minimum,heading,context,note,choices = metrics(width)
        self.setMinimumHeight(minimum)
        y = max(18,self.height()-minimum+18)
        self.mark.move(16,y)
        y += 56
        self.title.setGeometry(16,y,width,heading)
        y += heading+12
        if context:
            self.context.setGeometry(16,y,width,context)
            y += context+12
        self.detail.setGeometry(16,y,width,note)
        y += note+15
        self.divider.setGeometry(16,y,width,1)
        y += 13
        for item,height in zip(self.choices,choices):
            item.setGeometry(9,y,width+14,height)
            y += height+2

    def resizeEvent(self,event):
        self.arrange()

    def showEvent(self,event):
        self.arrange()


class Prompt(QPlainTextEdit):
    def __init__(self, chat):
        super().__init__()
        self.hint = ""
        self.composing = False
        self.chat = chat
        self.setObjectName("assistant.composer")
        self.setStyleSheet("QPlainTextEdit{background:transparent;border:0;padding:0;font-size:14px;}")
        self.document().setDocumentMargin(0)
        self.setAcceptDrops(True)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(OFF)
        self.setPlainText(chat.library.query)
        self.textChanged.connect(self._changed)
        self._changed()

    def setPlaceholderText(self, hint):
        self.hint = hint
        self.viewport().update()

    def placeholderText(self):
        return self.hint

    def inputMethodEvent(self,event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        self.viewport().update()

    def focusOutEvent(self,event):
        self.composing = False
        super().focusOutEvent(event)

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.hint and not self.composing and self.document().isEmpty():
            area = QRectF(self.viewport().rect())
            with QPainter(self.viewport()) as p:
                paint(p,area,lines(self.hint,14,400,area.width())[:2],14,400,
                      ink.mark if ink.dark else "#3e3e3e",centre=False)

    def _changed(self):
        self.chat.library.query = self.toPlainText()
        self._height()

    def _height(self):
        lines = max(2,min(8,self.document().lineCount()))
        self.setFixedHeight(lines*17)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._height()

    def keyPressEvent(self,event):
        if (event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and
                not event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            if not event.isAutoRepeat():
                self.chat.submit(self.toPlainText())
            event.accept()
            return
        super().keyPressEvent(event)

    def canInsertFromMimeData(self,data):
        return data.hasUrls() or data.hasImage() or super().canInsertFromMimeData(data)

    def insertFromMimeData(self,data):
        if data.hasUrls():
            paths = [u.toLocalFile() for u in data.urls() if u.isLocalFile() and not u.host()]
            if paths:
                self.chat.attach(paths)
                return
        if data.hasImage():
            image = data.imageData()
            self.chat.attach([image.toImage() if isinstance(image,QPixmap) else image])
            return
        super().insertFromMimeData(data)


class SendButton(QPushButton):
    def __init__(self, callback):
        super().__init__()
        self.setFixedSize(30,30)
        self.setObjectName("assistant.send")
        self.clicked.connect(callback)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stops = self.ready = False
        self.ring = ActivityRing(12,tint=ink.inverse,parent=self)
        self.ring.move(9,9)
        self.ring.hide()

    def sync(self, chat, can_send):
        self.stops = chat.running and not can_send
        self.ready = chat.running or can_send
        self.setEnabled(self.ready and not chat.stopping)
        self.setAccessibleName(tr("正在停止…" if chat.stopping else "停止" if self.stops else "发送"))
        self.ring.setVisible(self.stops and chat.stopping)
        self.setToolTip(tr("排队发送（当前任务结束后发出）")
                        if can_send and chat.running and not chat.stopping else self.accessibleName())
        self.update()

    def paintEvent(self,event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if not self.isEnabled():p.setOpacity(.5)
        p.setBrush(QColor(ink.action if self.ready else "#2E2E2E" if ink.dark else "#F1F2F2"))
        p.drawEllipse(QRectF(self.rect()))
        if self.stops:
            if self.ring.isHidden():
                p.setBrush(QColor(ink.inverse))
                p.drawRoundedRect(QRectF(10,10,10,10),2,2)
        else:
            p.translate(15,15)
            p.rotate(-90)
            glyph(p,"arrowRight",QRectF(-8.5,-8.5,17,17),ink.inverse if self.ready else ink.mark)
        p.end()


class Composer(QWidget):
    def __init__(self, chat):
        super().__init__()
        self.chat, self.popup = chat,None
        root = col(self,(10,0,10,10),6)
        self.queue = QFrame()
        _well(self.queue)
        self.queued = col(self.queue,(12,10,12,10),6)
        root.addWidget(self.queue)
        self.box = QFrame()
        self.box.setObjectName("aiComposer")
        _shadow(self.box,.5 if ink.dark else .08,6,1)
        root.addWidget(self.box)
        stack = col(self.box,7,6)
        self.files = QWidget()
        self.files_row = row(self.files,(2,0,2,0),2)
        self.attachments = scroll(self.files)
        self.attachments.viewport().setAutoFillBackground(False)
        self.files.setAutoFillBackground(False)
        self.attachments.setFixedHeight(62)
        self.attachments.setHorizontalScrollBarPolicy(OFF)
        self.attachments.setVerticalScrollBarPolicy(OFF)
        self.attachments.viewport().installEventFilter(self)
        stack.addWidget(self.attachments)
        self.ask = Prompt(chat)
        self.ask.installEventFilter(self)
        self.ask.textChanged.connect(self._buttons)
        middle = row(margin=(6,4,6,0))
        middle.addWidget(self.ask,1)
        stack.addLayout(middle)
        self.controls = row(gap=4)
        stack.addLayout(self.controls)
        self.add = tool("plus","添加图片或文件（也可以直接粘贴或拖进来）",self.pick,28,15,ink.secondary)
        self.controls.addWidget(self.add)
        self.count = text_label("",12,ink.mark)
        self.controls.addWidget(self.count)
        self.controls.addStretch()
        self.model = button("",self.models)
        self.model.setObjectName("assistant.models")
        self.model.setFixedHeight(28)
        self.model.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        self.model_caption = AssistantLabel("",13,ink.secondary)
        self.model_caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.model_caption.setMinimumWidth(0)
        self.model_caption.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.dot = QWidget()
        self.dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.dot.setFixedSize(6,6)
        self.chevron = Mark("chevronDown",11,ink.secondary)
        model_line = row(self.model,(8,0,8,0),5)
        model_line.addWidget(self.dot)
        model_line.addWidget(self.model_caption,1)
        model_line.addWidget(self.chevron)
        self.controls.addWidget(self.model)
        self.stop = tool("stop","停止当前任务",chat.stop,28,12,ink.signal)
        self.stop.setFixedHeight(30)
        self.stop.setAccessibleName(tr("停止"))
        tint = QColor(ink.signal)
        tint.setAlphaF(.12)
        self.stop.setStyleSheet(f"background:{tint.name(QColor.NameFormat.HexArgb)};border-radius:8px;")
        self.stop_ring = ActivityRing(12,parent=self.stop)
        self.stop_ring.move(8,9)
        self.controls.addWidget(self.stop)
        self.send = SendButton(self._submit)
        self.controls.addWidget(self.send)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.sync("open")

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Wheel and obj is self.attachments.viewport():
            bar = self.attachments.horizontalScrollBar()
            if bar.maximum()>0:
                delta = event.pixelDelta().y() or event.angleDelta().y() or event.angleDelta().x()
                bar.setValue(bar.value()-delta)
                return True
        if event.type() in (QEvent.Type.FocusIn,QEvent.Type.FocusOut):
            self._outline(event.type()==QEvent.Type.FocusIn)
        return False

    def _outline(self, active):
        color = QColor(ink.action)
        color.setAlphaF(.55)
        border = color.name(QColor.NameFormat.HexArgb) if active else ink.fine
        self.box.setStyleSheet("QFrame#aiComposer{"+f"background:{ink.raised};border:1px solid {border};"
                               "border-radius:14px;}")

    def _submit(self):
        if self.send.stops:
            self.chat.stop()
        else:
            self.chat.submit(self.ask.toPlainText())

    def _buttons(self):
        can_send = bool(self.ask.toPlainText().strip() or self.chat.pending)
        self.stop.setVisible(self.chat.running and can_send)
        self.stop.setDisabled(self.chat.stopping)
        self.stop_ring.setVisible(self.chat.stopping)
        self.stop.setToolTip(tr("正在停止…" if self.chat.stopping else "停止当前任务"))
        if self.chat.stopping:
            self.stop.setIcon(QIcon())
        elif self.stop.icon().isNull():
            symbol(self.stop,"stop",ink.signal)
        self.send.sync(self.chat,can_send)
        self._model_layout()

    def _model_layout(self):
        providers = self.chat.providers
        self.model.setVisible(bool(providers.active))
        if not providers.active:
            return
        text = providers.name()
        self.model.setToolTip(text)
        self.model.setAccessibleName(text)
        # Padding, add button, minimum spacer, three gaps, send button.
        gap = 2*(10+8) + 28 + 4 + 3*4 + 30
        if self.chat.pending:
            gap += self.count.sizeHint().width()+4
        gap += 32 if not self.stop.isHidden() else 0
        inset = 8*2 + 6 + 5*2 + 11
        available = max(2,self.width()-gap-inset)
        shown = elide(text,available)
        self.model.setFixedWidth(inset+min(available,ceil(advance(shown))))
        self.model_caption.setText(shown)
        state = providers.entries[providers.active].state
        color = ink.signal if state=="signed_out" else "#2A9B60"
        self.dot.setStyleSheet(f"background:{color};border-radius:3px")
        self.chevron.name = "chevronUp" if self.popup else "chevronDown"
        self.chevron.update()
        bg = ink.control if self.popup else "transparent"
        self.model.setStyleSheet(f"QPushButton{{background:{bg};border-radius:7px;padding:0;}}"
                                f"QPushButton:hover{{background:{ink.control};}}")

    def _queue(self):
        clear(self.queued)
        self.queue.setVisible(bool(self.chat.queued))
        if not self.chat.queued:
            return
        for i,queued in enumerate(self.chat.queued):
            text = queued.text
            strip = row(gap=8)
            strip.addWidget(Mark("clock",13,ink.mark))
            entry = text_label(text,13)
            entry.setWordWrap(True)
            entry.setMaximumHeight(36)
            entry.setToolTip(text)
            strip.addWidget(entry,1)
            strip.addWidget(tool("close","取消这条",lambda i=i:self.chat.remove_queued(i),22,13))
            self.queued.addLayout(strip)
        hint = "正在打断…" if self.chat.stopping else "当前任务结束后自动发送" if self.chat.running else "即将发送"
        controls = row(gap=6)
        status = text_label(hint,12,ink.mark)
        status.setWordWrap(True)
        controls.addWidget(status,1)
        if self.chat.running:
            send = _quiet_button("立即打断并发送",lambda:self.chat.stop(True),True)
            send.setDisabled(self.chat.stopping)
            controls.addWidget(send)
        self.queued.addLayout(controls)

    def _files(self):
        clear(self.files_row)
        references = self.chat.pending
        self.attachments.setVisible(bool(references))
        self.count.setText(f"{len(references)} / {LIMIT}")
        self.count.setVisible(bool(references))
        self.add.setEnabled(len(references)<LIMIT)
        total = 4
        for item in references:
            image = item["kind"]=="image"
            width = 56 if image else 100
            holder = QWidget()
            holder.setFixedSize(width+6,62)
            tile = QFrame(holder)
            tile.setGeometry(0,6,width,56)
            tile.setToolTip(item["name"])
            tile.setObjectName("aiAttachment")
            tile.setStyleSheet("QFrame#aiAttachment{border:1px solid "+ink.fine+";"
                               f"background:{ink.control};border-radius:8px;}}")
            if image:
                from .assistant_transcript import picture
                thumb = picture(self.chat,item,56,fill=True) or ActivityRing()
                thumb.setParent(tile)
                thumb.move((width-thumb.width())//2,(56-thumb.height())//2)
            else:
                stack = col(tile,(7,0,7,0),2)
                stack.addStretch()
                name = text_label("",12,weight=600)
                name.setText(name.fontMetrics().elidedText(item["name"],Qt.TextElideMode.ElideMiddle,84))
                stack.addWidget(name)
                if "lineCount" in item:
                    lines = tr("%lld 行").replace("%lld",str(item["lineCount"]))
                    stack.addWidget(text_label(lines,11,ink.secondary))
                stack.addStretch()
            remove = tool("close","移除附件",lambda a=item:self.chat.remove_attachment(a),18,9,ink.raised)
            remove.setParent(holder)
            remove.setStyleSheet(f"QToolButton{{background:{ink.title};padding:0;border:0;border-radius:9px;}}")
            remove.move(width-12,0)
            self.files_row.addWidget(holder)
            total += width+8
        self.files_row.addStretch()
        self.files.setMinimumWidth(total)
        if references:
            QTimer.singleShot(0,self,self._last_attachment)

    def _last_attachment(self):
        bar = self.attachments.horizontalScrollBar()
        bar.setValue(bar.maximum())

    def sync(self, reason):
        if reason in ("thread","start","queue"):
            self.ask.setPlainText(self.chat.library.query)
        if reason in ("open","thread","attachments","start","queue"):
            self._files()
        if reason in ("open","thread","start","queue","end","stopping"):
            self._queue()
        hint = ("描述你想要的修改，Ctrl+V 粘贴截图…" if not self.chat.messages else
                "补充说明，或问问它在做什么…" if self.chat.running else "继续说…")
        hint = tr(hint)
        self.ask.setPlaceholderText(hint)
        self.ask.setAccessibleName(hint)
        self._outline(self.ask.hasFocus())
        self._buttons()

    def pick(self):
        filters = " ".join("*"+s for s in sorted(IMAGES|TEXTS))
        files,_ = QFileDialog.getOpenFileNames(self,tr("选择参考图片或文本文件"),"",f"{tr('附件')} ({filters})")
        self.chat.attach(files)

    def models(self):
        if self.popup:
            self.popup.close()
            return
        if not self.chat.providers.active:
            self.chat.library.action.emit("agent_preferences")
            return
        providers = self.chat.providers
        if not providers.checked:
            providers.scan()
        elif providers.active == "codex" and not providers.models():
            providers.scan("codex",force=True)
        from .assistant_popovers import ModelCard
        from .popover import EditorPopover
        self.popup = EditorPopover(self.model,ModelCard(self.chat),edge="bottom",content_sized=True)
        self.popup.dismissed.connect(self._closed)
        self.popup.popup()
        self._model_layout()

    def _closed(self):
        self.popup = None
        self._model_layout()

    def resizeEvent(self,event):
        self._model_layout()


class LatestButton(QPushButton):
    """The conversation's bottom overlay is independent of the message rows."""
    def __init__(self, viewport, jump):
        from .assistant_status import AssistantMeter
        super().__init__(viewport)
        self.setObjectName("assistant.latest")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"background:{ink.raised};border:1px solid {ink.fine};"
                           "border-radius:15px;padding:0;")
        strip = row(self,(12,0,12,0),5)
        self.meter = AssistantMeter()
        strip.addWidget(self.meter)
        self.caption = text_label("",12,ink.action)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        strip.addWidget(self.caption)
        strip.addWidget(Mark("arrow.down",10,ink.action))
        self.clicked.connect(jump)
        self.hide()
        viewport.installEventFilter(self)

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Resize and not self.isHidden():
            self.place(obj)
        return False

    def place(self, viewport):
        self.move((viewport.width()-self.width())//2,max(0,viewport.height()-self.height()-8))

    def present(self, chat):
        from .assistant_status import status
        self.meter.setVisible(chat.running)
        caption = status(chat) if chat.running else tr("有新进展")
        self.setAccessibleName(caption)
        self.setToolTip(caption)
        metrics = self.caption.fontMetrics()
        width = 118 if chat.running else metrics.horizontalAdvance(caption)+1
        self.caption.setFixedWidth(width)
        self.caption.setText(metrics.elidedText(caption,Qt.TextElideMode.ElideRight,width))
        self.setFixedSize(width+39+(24 if chat.running else 0),32)
        self.place(self.parentWidget())
        self.show()
        self.raise_()


class AssistantPanel(QWidget):
    def __init__(self, chat,*,check_local=True):
        super().__init__()
        self.chat = chat
        self.history = None
        self.page = QStackedLayout(self)
        self.page.setContentsMargins(0,0,0,0)
        self.setup = Setup(chat)
        self.setup_view = scroll(self.setup)
        self.setup_view.viewport().setAutoFillBackground(False)
        self.setup.setAutoFillBackground(False)
        self.setup_view.setVerticalScrollBarPolicy(OFF)
        self.page.addWidget(self.setup_view)
        self.conversation = panel()
        self.page.addWidget(self.conversation)
        layout = col(self.conversation)
        bar = QWidget()
        bar.setFixedHeight(40)
        top = row(bar,(14,0,8,0),2)
        self.title = AssistantLabel("",13,weight=600)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        top.addWidget(self.title,1)
        self.history_button = tool("clock","对话记录",self.history_list,28,15,ink.secondary)
        self.add_thread = tool("plus","新对话",chat.open,28,15,ink.secondary)
        self.more = tool("ellipsis","更多",self.options,28,16,ink.secondary)
        for control in (self.history_button,self.add_thread,self.more):
            top.addWidget(control)
        layout.addWidget(bar)
        self.view = QScrollArea()
        self.view.setWidgetResizable(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.viewport().setAutoFillBackground(False)
        self.view.setHorizontalScrollBarPolicy(OFF)
        self.view.setVerticalScrollBarPolicy(OFF)
        layout.addWidget(self.view,1)
        self.composer = Composer(chat)
        layout.addWidget(self.composer)
        chat.library.thread = self.view
        self.detached = False
        self.setAcceptDrops(True)
        self.following = True
        self._replacing = False
        self._last_y = 0
        self.latest = LatestButton(self.view.viewport(),self.jump)
        from ui_motion import Motion
        self.scroll_motion = Motion(self,"wash",self._move_scroll)
        self.view.verticalScrollBar().valueChanged.connect(self._tracked)
        self.view.verticalScrollBar().rangeChanged.connect(self._follow)
        chat.changed.connect(self.sync)
        self.sync("open")
        if check_local:
            chat.providers.scan()

    def sync(self, reason):
        if self.detached:
            return
        state = self.chat
        self.page.setCurrentIndex(1 if state.connected else 0)
        if reason in ("providers","open"):
            self.setup.arrange()
        self.add_thread.setEnabled(not state.running and bool(state.messages))
        self._update_title()
        self.composer.sync(reason)
        if reason in ("providers","attachments","queue") and self.view.widget():
            return
        if reason in ("open","thread") or isinstance(self.view.widget(),StartingPoints):
            self.following = True
            self.latest.hide()
        self.scroll_motion.stop()
        from .assistant_transcript import Transcript
        if state.messages or state.running:
            view = Transcript(state,self.composer)
        else:
            view = StartingPoints(state)
        scroll_y,follow = self.view.verticalScrollBar().value(),self.following
        self._replacing = True
        old = self.view.takeWidget()
        if old:
            old.hide()
            old.deleteLater()
        self.view.setWidget(view)
        view.setAutoFillBackground(False)
        self.following = follow
        if follow and state.messages:
            QTimer.singleShot(0,self,self.bottom)
        else:
            self.view.verticalScrollBar().setValue(scroll_y)
        self._last_y = self.view.verticalScrollBar().value()
        self._replacing = False
        if not follow and state.messages:
            self.latest.present(state)

    def _tracked(self, value):
        if self._replacing:
            return
        if self.view.verticalScrollBar().maximum()-value <= 40:
            self.following = True
            self.latest.hide()
        elif value < self._last_y-2:
            self.following = False
            self.scroll_motion.stop()
        self._last_y = value

    def _follow(self, low, high):
        if self._replacing or not self.chat.messages:
            return
        if self.following:
            self.view.verticalScrollBar().setValue(high)
        elif high-self.view.verticalScrollBar().value() <= 40:
            self.following = True
            self.latest.hide()

    def jump(self):
        self.following = True
        self.latest.hide()
        bar = self.view.verticalScrollBar()
        self.scroll_motion.play(bar.maximum(),bar.value())

    def _move_scroll(self,y):
        if not self.detached:
            self.view.verticalScrollBar().setValue(round(y))

    def bottom(self):
        if not self.detached and self.following:
            self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def options(self):
        items = [("打开 AI 工作区",self.chat.workspace),("复制接入说明",self.chat.copy_instructions),None]
        if self.chat.messages:
            items.append(("清空当前对话",None if self.chat.running else lambda:self.chat.delete(self.chat.thread)))
        items.append(("AI 助手设置…", lambda:self.chat.library.action.emit("agent_preferences")))
        menu(self.more,items)

    def history_list(self):
        from .assistant_popovers import History
        if self.history:
            self.history.dismiss()
        else:
            self.history = History(self)
            self.history.show()
            self.history.setFocus()

    def _update_title(self):
        from .assistant_messages import plain_tip, thread_heading
        title = self.chat.title
        self.title.setText(self.title.fontMetrics().elidedText(
            thread_heading(title),Qt.TextElideMode.ElideRight,max(72,self.width()-120)))
        self.title.setAccessibleName(title)
        self.title.setToolTip(plain_tip(title))

    def resizeEvent(self,event):
        self._update_title()
        if isinstance(self.view.widget(),StartingPoints):
            self.view.widget().arrange()
        if self.history:
            self.history.arrange()

    def detach(self):
        self.detached = True
        self.scroll_motion.stop()
        self.chat.changed.disconnect(self.sync)
        if self.composer.popup:
            self.composer.popup.close()
        if self.history:
            self.history.dismiss()

    def dragEnterEvent(self,event):
        if self.chat.connected and (event.mimeData().hasImage() or event.mimeData().hasUrls()):
            event.acceptProposedAction()

    def dropEvent(self,event):
        if self.chat.connected:
            self.composer.ask.insertFromMimeData(event.mimeData())
            event.acceptProposedAction()

