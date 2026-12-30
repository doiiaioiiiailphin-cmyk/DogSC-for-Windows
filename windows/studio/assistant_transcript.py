"""Read-only transcript rows for the DogSC source editor."""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import PureWindowsPath
import re
import time

from PySide6.QtCore import QByteArray, QEvent, QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation
from PySide6.QtGui import (QColor, QImage, QImageReader, QPainter, QPixmap,
                           QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextFormat)
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QLabel, QPushButton, QSizePolicy,
                               QProgressBar, QTextBrowser, QWidget)

from ui_fonts import ui_families

from .assistant_messages import (CodeBlock, FileChip, FoldButton, MessageCard, MessageDisclosure, SentPictures, UserBubble,
                                 file_action, file_menu, plain_tip, surface)
from .assistant_setup import Mark, text_label
from .assistant_status import AssistantMeter, status
from .assistant_threads import recorded
from .button_surfaces import install
from .measured_text import draw_line, _run, measured_line
from .theme import col, ink, line, menu, row, symbol, tool, tr


def _icon_button(icon,help_text,action,size):
    button = tool(icon,help_text,action,size,13,ink.secondary)
    button.setStyleSheet("QToolButton{border:none;padding:0;background:transparent;}")
    return install(button,"toolbar",radius=6)


class _SmallButton(QPushButton):
    """AISmallButtonStyle in the result and error cards."""
    def __init__(self,label,action,filled=False):
        super().__init__(tr(label))
        self.filled = filled
        self.setIconSize(QSize(11,11))
        self.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(28)
        self.clicked.connect(lambda:action())

    def sizeHint(self):
        return QSize(20+math.ceil(_run(self.text(),13,400)[-1])+(16 if not self.icon().isNull() else 0),28)

    def minimumSizeHint(self):
        return QSize(38+(16 if not self.icon().isNull() else 0),28)

    def paintEvent(self,event):
        fill = QColor(ink.action if self.filled else ink.title)
        fill.setAlphaF((.85 if self.isDown() else 1.) if self.filled else (.06 if self.isDown() else 0.))
        with QPainter(self) as p:
            if not self.isEnabled():
                p.setOpacity(.4)
            surface(p,QRectF(self.rect()),7,fill,False)
            area = QRectF(self.rect()).adjusted(10,0,-10,0)
            if not self.icon().isNull():
                self.icon().paint(p,10,8,11,11)
                area.adjust(16,0,0,0)
            p.setPen(QColor(ink.inverse if self.filled else ink.secondary))
            draw_line(p,area,self.text(),13,align=Qt.AlignmentFlag.AlignHCenter)


@lru_cache(maxsize=64)
def _image(path, stamp, width, height, fill):
    fmt = path.suffix.lower().lstrip(".")
    fmt = {"jpg":"jpeg","tif":"tiff"}.get(fmt,fmt)
    if fmt=="heic":
        from engine.heif import read_heic
        try:
            photo = read_heic(path,max_pixels=48_000_000)
        except (OSError,ValueError):
            return QImage()
        size = photo.size()
    else:
        reader = QImageReader(str(path),fmt.encode())
        reader.setAutoDetectImageFormat(False)
        reader.setAutoTransform(True)
        size = reader.size()
    if not size.isValid() or size.isEmpty() or size.width()*size.height() > 48_000_000:
        return QImage()
    target = QSize(width,height)
    scale = Qt.AspectRatioMode.KeepAspectRatioByExpanding if fill else Qt.AspectRatioMode.KeepAspectRatio
    scaled = size.scaled(target,scale)
    if scaled.width()*scaled.height()>4_000_000:
        return QImage()
    if fmt=="heic":
        source = photo.scaled(scaled,Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
    else:
        reader.setScaledSize(scaled)
        source = reader.read()
    if source.isNull() or not fill:
        return source
    from engine.drawing import shaped
    tile = QImage(target,QImage.Format.Format_ARGB32_Premultiplied)
    tile.fill(Qt.GlobalColor.transparent)
    with QPainter(tile) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipPath(shaped(QRectF(tile.rect()),16))
        painter.drawImage((width-source.width())//2,(height-source.height())//2,source)
    return tile


def picture(chat, item, width, height=None, *, fill=False):
    path = chat.files.owned(item)
    if not path:
        return None
    height = height or width
    try:
        image = _image(path,path.stat().st_mtime_ns,width*2,height*2,fill)
    except OSError:
        return None
    if image.isNull():
        return None
    view = QLabel()
    view.setAlignment(Qt.AlignmentFlag.AlignCenter)
    view.setFixedSize(width,height)
    image.setDevicePixelRatio(2)
    view.setPixmap(QPixmap.fromImage(image))
    view.setToolTip(plain_tip(str(item.get("name") or path.name)))
    return view


def _local_link(value):
    """Decode link paths once. Do not turn hosts or non-file schemes into filenames."""
    if not value or value.startswith(("//","\\","~")) or len(value)>32767:
        return None
    link = QUrl(value)
    drive = len(value)>2 and value[0].isalpha() and value[1]==":" and value[2] in "\\/"
    if not link.isValid() or link.userInfo() or link.port()!=-1:
        return None
    if link.scheme() and not drive and not link.isLocalFile():
        return None
    if link.host() and (not link.isLocalFile() or link.host().lower()!="localhost"):
        return None
    path = link.path(QUrl.ComponentFormattingOption.FullyDecoded)
    if drive:
        path = value[:2]+path
    elif link.isLocalFile():
        if len(path)>3 and path[0]=="/" and path[2:4]==":/":
            path = path[1:]
        if not PureWindowsPath(path).is_absolute():
            return None
    if not path or path.startswith(("//","\\","~")) or "\0" in path:
        return None
    return path


class _Markdown(QTextBrowser):
    """Resolve file gestures at the actual wrapped glyphs. Never load reply resources."""
    def __init__(self,text,chat,*,size=14,spacing=4,heading=False,quote=False):
        super().__init__()
        self.chat = chat
        self.thread_id = chat.thread
        self.files = {}
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        tone = ink.secondary if quote else ink.title
        self.setStyleSheet("QTextBrowser{background:transparent;border:0;padding:0;"
                           f"color:{tone};font-size:{round(size)}px;font-weight:{600 if heading else 400};}}")
        box = measured_line("",size)[0]
        self.line_height = box[0] if box else self.fontMetrics().height()
        self.spacing = spacing
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._height)
        # TextKit preserves source newlines in a paragraph. Block syntax is handled outside.
        self.document().setMarkdown(text.replace("\n","  \n"),QTextDocument.MarkdownFeature.MarkdownNoHTML)
        self._file_links()
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        # Qt assigns its own family to inline code. Resolve literal file paths
        # first, then change only the face, keeping emphasis and link targets.
        face = QTextCharFormat()
        face.setFontFamilies(ui_families())
        cursor.mergeCharFormat(face)
        block = QTextBlockFormat()
        block.setLineHeight(self.line_height+spacing,QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor.mergeBlockFormat(block)
        self.anchorClicked.connect(self._open)
        self._height(self.document().size())

    def loadResource(self, resource_type, name):
        return QByteArray()

    def _file_links(self):
        # Use QTextDocument character offsets (UTF-16), including in mixed CJK/emoji text.
        edits = []
        block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                frag = iterator.fragment()
                fmt = frag.charFormat()
                label = None
                path = None
                if fmt.isImageFormat():
                    path = _local_link(fmt.toImageFormat().name())
                    label = fmt.stringProperty(QTextFormat.Property.ImageAltText)
                elif fmt.anchorHref():
                    path = _local_link(fmt.anchorHref())
                elif fmt.fontFixedPitch() and PureWindowsPath(frag.text()).is_absolute():
                    # Backtick code is literal, including '#' and '%'.
                    path = frag.text()
                if path:
                    target = f"dogsc-file:{len(self.files)}"
                    self.files[target] = path
                    edits.append((frag.position(),frag.length(),target,label))
                iterator += 1
            block = block.next()
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        for offset,length,target,label in reversed(edits):
            cursor.setPosition(offset)
            cursor.setPosition(offset+length,QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setAnchor(True)
            fmt.setAnchorHref(target)
            fmt.setForeground(QColor(ink.action))
            if label is not None:
                cursor.insertText(label or PureWindowsPath(self.files[target]).name,fmt)
            else:
                cursor.mergeCharFormat(fmt)
        cursor.endEditBlock()

    def _act(self, path, action):
        def resolve(*,missing):
            if self.thread_id==self.chat.thread:
                return self.chat.files.message_file(self.thread_id,path,missing=missing)
        file_action(self,resolve,action)

    def _open(self, url):
        path = self.files.get(url.toString())
        if path:
            self._act(path,"open")

    def contextMenuEvent(self,event):
        path = self.files.get(self.anchorAt(event.pos()))
        if path:
            file_menu(self,event.globalPos(),lambda action:self._act(path,action))
            event.accept()
        else:
            super().contextMenuEvent(event)

    def _height(self, size):
        self.setFixedHeight(max(math.ceil(self.line_height),math.ceil(size.height())-self.spacing))

    def wheelEvent(self, event):
        event.ignore()


def blocks(source):
    """DogSC paragraph, list, heading, quote, rule and fenced-code boundaries."""
    lines = source.replace("\r\n","\n").split("\n")
    out = []
    paragraph = []
    def flush():
        if paragraph:
            out.append(("paragraph","","\n".join(paragraph)))
            paragraph.clear()
    i = 0
    while i<len(lines):
        raw = lines[i]
        text = raw.strip()
        i += 1
        if text.startswith("```"):
            flush()
            start = i
            while i<len(lines) and not lines[i].strip().startswith("```"):
                i += 1
            out.append(("code",text[3:].strip(),"\n".join(lines[start:i])))
            i += 1
        elif not text:
            flush()
        elif re.fullmatch(r"(?:- *){3,}|(?:\* *){3,}",text):
            flush()
            out.append(("divider","",""))
        elif match:=re.match(r"^(#{1,4}) +(.*)",text):
            flush()
            out.append(("heading",len(match[1]),match[2]))
        elif text==">" or text.startswith("> "):
            flush()
            quote = [text[2:]]
            while i<len(lines):
                next_line = lines[i].strip()
                if next_line!=">" and not next_line.startswith("> "):
                    break
                quote.append(next_line[2:])
                i += 1
            content = "\n".join(quote).strip()
            if content:
                out.append(("quote","",content))
        elif text.startswith(("- ","* ","• ")):
            flush()
            out.append(("bullet","•",text[2:]))
        elif match:=re.match(r"^(\d{1,3}\.) (.*)",text):
            flush()
            out.append(("ordered",match[1],match[2]))
        else:
            paragraph.append(raw)
    flush()
    return out


def _block(chat, kind, label, text):
    if kind=="paragraph":
        return _Markdown(text,chat)
    if kind=="code":
        return CodeBlock(label,text)
    wrapper = QWidget()
    if kind=="heading":
        layout = col(wrapper,(0,4 if label<=2 else 2,0,0))
        layout.addWidget(_Markdown(text,chat,size={1:16,2:15}.get(label,14),heading=True,spacing=0))
    elif kind=="divider":
        layout = col(wrapper,(0,2,0,2))
        layout.addWidget(line())
    elif kind=="quote":
        layout = row(wrapper,gap=8)
        mark = QFrame()
        color = QColor(ink.action)
        mark.setStyleSheet(f"background:rgba({color.red()},{color.green()},{color.blue()},140);border-radius:1px;")
        mark.setFixedWidth(3)
        layout.addWidget(mark)
        layout.addWidget(_Markdown(text,chat,size=13.5,quote=True,spacing=3),1)
    else:
        bullet = kind=="bullet"
        layout = row(wrapper,(4,0,0,0),7 if bullet else 6)
        layout.addWidget(text_label(label,14 if bullet else 13,ink.secondary,600 if bullet else 500),
                         0,Qt.AlignmentFlag.AlignTop)
        layout.addWidget(_Markdown(text,chat,spacing=3),1)
    return wrapper


class _ReplyContent(QWidget):
    """Clip folded Markdown at 260 points. The transcript owns the only vertical scroll area."""
    def __init__(self, chat, message, items, streaming):
        super().__init__()
        self.expanded = chat.expanded
        self.key = ("markdown",message["id"])
        self.measure = not streaming and len(message["text"])>700
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.clip = QWidget(self)
        self.body = QWidget(self.clip)
        rows = col(self.body,gap=7)
        for block in items:
            rows.addWidget(_block(chat,*block))
        self.toggle = FoldButton("assistant.markdownExpand",self.toggle_visible,self)
        self.body.installEventFilter(self)
        self._arrange()

    def toggle_visible(self):
        self.expanded.symmetric_difference_update((self.key,))
        self._arrange()

    def eventFilter(self, watched, event):
        if watched is self.body and event.type()==QEvent.Type.LayoutRequest:
            self._arrange()
        return False

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self):
        width = max(1,self.width())
        natural = max(1,self.body.layout().sizeHint().height())
        if self.body.size()!=QSize(width,natural):
            self.body.resize(width,natural)
        expanded = self.key in self.expanded
        folded = self.measure and not expanded
        visible = min(260,natural) if folded else natural
        disclosure = self.measure and (expanded or natural>264)
        self.clip.setGeometry(0,0,width,visible)
        self.toggle.setVisible(disclosure)
        if disclosure:
            self.toggle.display(expanded)
            self.toggle.move(0,visible+6)
            visible += 6+self.toggle.height()
        if self.height()!=visible:
            self.setFixedHeight(visible)


def _answer(chat, message, streaming):
    items = blocks(message["text"])
    if len(items)==1 and (streaming or len(message["text"])<=700):
        return _block(chat,*items[0])
    return _ReplyContent(chat,message,items,streaming)


class Transcript(QWidget):
    def __init__(self,chat,composer):
        super().__init__()
        self.chat,self.composer = chat,composer
        self.rows = col(self,(14,6,14,16),16)
        # QScrollArea must use the wrapped height at its actual width. MinimumExpanding
        # promotes the unwrapped size hint to a minimum, leaving a phantom scroll range.
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        last = chat.messages[-1] if chat.running and chat.messages else None
        show_activity = chat.running
        for source in chat.messages:
            message = recorded(source)
            if message is None:
                continue
            role = message["role"]
            if role=="assistant" and message.get("isProviderSwitch"):
                role = "activity"
            if role=="steps":
                live = source is last and source.get("turn")==chat.turn
                view = self._steps(message,live)
                if live:
                    show_activity = False
            else:
                view = getattr(self,"_"+role)(message)
            self.rows.addWidget(view)
        if show_activity:
            self.rows.addWidget(LiveActivity(chat,show_mark=not getattr(chat,"streaming_message_id",None)))
        self.rows.addStretch()

    def _user(self, message):
        wrapper = QWidget()
        layout = col(wrapper,(32,0,0,0),6)
        pictures = [a for a in message.get("attachments") or [] if a.get("kind")=="image"]
        files = [a for a in message.get("attachments") or [] if a.get("kind")=="text"]
        if pictures:
            layout.addWidget(SentPictures(self.chat,pictures,picture))
        for item in files:
            layout.addWidget(FileChip(self.chat,item),0,Qt.AlignmentFlag.AlignRight)
        layout.addWidget(UserBubble(self.chat,message),0,Qt.AlignmentFlag.AlignRight)
        return wrapper

    def _assistant(self, message):
        wrapper = QWidget()
        wrapper.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        strip = row(wrapper,gap=7)
        mark = col(margin=(0,2,0,0))
        mark.addWidget(Mark("dog",18))
        mark.addStretch()
        strip.addLayout(mark)
        stack = col(gap=6)
        streaming = getattr(self.chat,"streaming_message_id",None)==message["id"]
        stack.addWidget(_answer(self.chat,message,streaming))
        if not message["text"] or streaming:
            strip.addLayout(stack,1)
            return wrapper
        bottom = row(gap=2)
        if message.get("meta"):
            meta = text_label(str(message["meta"]),12,ink.mark)
            meta.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)
            meta.setMinimumWidth(0)
            bottom.addWidget(meta)
            bottom.addSpacing(4)
        def copy():
            QApplication.clipboard().setText(message["text"])
            symbol(action,"check",ink.secondary)
            action.setToolTip(tr("已复制"))
            copied.show()
            reset.start()
        action = _icon_button("paste","复制",copy,24)
        action.setObjectName("assistant.copy")
        bottom.addWidget(action)
        retry = _icon_button("refresh","重新回答",lambda:self.chat.retry(message),24)
        retry.setObjectName("assistant.retry")
        retry.setDisabled(self.chat.running)
        bottom.addWidget(retry)
        copied = text_label("已复制",12,ink.mark)
        reset = QTimer(action)
        reset.setInterval(1600)
        reset.setSingleShot(True)
        def restore():
            symbol(action,"paste",ink.secondary)
            action.setToolTip(tr("复制"))
            copied.hide()
        reset.timeout.connect(restore)
        copied.hide()
        bottom.addWidget(copied)
        bottom.addStretch()
        stack.addLayout(bottom)
        strip.addLayout(stack,1)
        return wrapper

    def _steps(self, message, live):
        from .assistant_steps import step_list
        card = step_list(self.chat,message,live)
        if not live:
            return card
        wrapper = QWidget()
        layout = col(wrapper,gap=9)
        layout.addWidget(LiveActivity(self.chat))
        layout.addWidget(card)
        return wrapper

    def _result(self, message):
        card = MessageCard()
        layout = col(card,(12,10,12,10),8)
        head = row(gap=6)
        reverted = message.get("reverted")
        head.addWidget(Mark("undo" if reverted else "check",13,ink.secondary if reverted else ink.focus))
        title = text_label("已撤销这些修改" if reverted else message["text"],13,weight=600)
        title.setWordWrap(True)
        head.addWidget(title,1)
        layout.addLayout(head)
        if reverted:
            return card
        grid = QGridLayout()
        grid.setContentsMargins(0,0,0,0)
        grid.setVerticalSpacing(4)
        grid.setHorizontalSpacing(12)
        for index,change in enumerate(message.get("changes") or []):
            key = text_label(str(change.get("label","")),13,ink.secondary)
            value = text_label(str(change.get("value","")),13)
            value.setWordWrap(True)
            key.setWordWrap(True)
            grid.addWidget(key,index,0)
            grid.addWidget(value,index,1)
        if grid.count():
            grid.setColumnStretch(2,1)
            layout.addLayout(grid)
        strip = row(gap=6)
        from .assistant_steps import step_time
        positions = [value for record in self.chat.messages if message.get("turn")
                     and record["role"]=="steps" and record.get("turn")==message.get("turn")
                     for step in record.get("steps") or [] if step.get("phase") not in ("running","cancelled")
                     and (value:=step_time(step)) is not None]
        if positions:
            preview = _SmallButton("预览",lambda:self.chat.preview(max(0.,min(positions))),True)
            preview.setObjectName("assistant.preview")
            symbol(preview,"play",ink.inverse)
            strip.addWidget(preview)
        if self.chat.can_revert(message):
            strip.addWidget(_SmallButton("撤销本轮",lambda:self.chat.revert(message)))
        strip.addStretch()
        layout.addLayout(strip)
        return card

    def _error(self, message):
        card = MessageCard(error=True)
        layout = col(card,(12,10,12,10),6)
        head = row(gap=6)
        heading = text_label("没有完成这次请求",13,ink.signal,600)
        heading.setWordWrap(True)
        head.addWidget(heading,1)
        dismiss = _icon_button("close","关闭",lambda:self.chat.dismiss(message),22)
        dismiss.setObjectName("assistant.dismiss")
        head.addWidget(dismiss)
        layout.addLayout(head)
        text = text_label("",13)
        text.setText(message["text"])
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)
        actions = row(gap=6)
        layout.addLayout(actions)
        if message.get("action")=="signIn" and self.chat.providers.active:
            providers = self.chat.providers
            from .preference_clients import PROVIDERS
            caption = tr("重新登录 %@").replace("%@",PROVIDERS.get(providers.active,""))
            actions.addWidget(_SmallButton(caption,lambda:providers.act(providers.active),True))
        elif message.get("action") in ("chooseModel","switchProvider"):
            providers = self.chat.providers
            others = [k for k,status in providers.entries.items() if k!=providers.active and status.path]
            if message["action"]=="switchProvider" and others:
                from .preference_clients import PROVIDERS
                def switch():
                    menu(change,[(PROVIDERS[k],lambda key=k:self.chat.retry(message,key)) for k in others])
                change = _SmallButton("换个 AI 继续",switch,True)
                change.setObjectName("assistant.switch")
                change.setDisabled(self.chat.running)
                actions.addWidget(change)
            else:
                actions.addWidget(_SmallButton("换一个模型",self.composer.models,True))
        if message.get("detail") is not None:
            key = ("detail",message["id"])
            body = QTextBrowser()
            body.setObjectName("assistant.detail")
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                         Qt.TextInteractionFlag.TextSelectableByKeyboard)
            body.setOpenLinks(False)
            body.setOpenExternalLinks(False)
            body.setFrameShape(QFrame.Shape.NoFrame)
            body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            # Match the idle SwiftUI detail scroller. Keep the vertical
            # range live for wheel, touchpad and keyboard navigation.
            body.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            body.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            body.document().setDocumentMargin(0)
            rgb = "255,255,255" if ink.dark else "0,0,0"
            body.setStyleSheet("QTextBrowser{border:0;border-radius:6px;padding:8px;"
                               f"background:rgba({rgb},10);font-size:11px;color:{ink.secondary};}}")
            def size_changed(size):
                body.setFixedHeight(16+min(160,max(14,math.ceil(size.height()))))
            body.document().documentLayout().documentSizeChanged.connect(size_changed)
            body.setPlainText(str(message["detail"]))
            size_changed(body.document().size())
            reveal = MessageDisclosure(body,"panel")
            def present():
                expanded = key in self.chat.expanded
                reveal.show_section(expanded)
                detail.setText(tr("收起详情" if expanded else "查看详情"))
            def toggle():
                self.chat.expanded.symmetric_difference_update((key,))
                present()
            detail = _SmallButton("查看详情",toggle)
            detail.setObjectName("assistant.detailButton")
            actions.addWidget(detail)
            layout.addWidget(reveal)
            present()
        actions.addStretch()
        return card

    def _activity(self, message):
        mark = QWidget()
        strip = row(mark,gap=6)
        if (message.get("isProviderSwitch") or message["text"].startswith(tr("已切换到"))
                or message["text"] in (tr("已停止"),tr("已打断，继续处理你的新消息"))):
            dot = QWidget()
            dot.setFixedSize(5,5)
            dot.setStyleSheet(f"background:{ink.mark};border-radius:2px;")
            strip.addSpacing(4)
            strip.addWidget(dot)
            strip.addSpacing(4)
        else:
            strip.addWidget(Mark("checkCircle",13,ink.focus))
        status = text_label(message["text"],13,ink.secondary)
        status.setWordWrap(True)
        strip.addWidget(status,1)
        return mark


class _Receipt(QLabel):
    def __init__(self):
        super().__init__()
        self.full_text = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setStyleSheet(f"color:{ink.secondary};font-size:12px;background:transparent;border:none;")
        self.setFixedHeight(16)

    def display(self, text):
        self.full_text = text
        self.setToolTip(plain_tip(text))
        self.setText(self.fontMetrics().elidedText(text,Qt.TextElideMode.ElideMiddle,self.width()))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.display(self.full_text)


class LiveActivity(QWidget):
    """One timer per visible live row, independent of transcript scrolling."""
    def __init__(self, chat, *, show_mark=True):
        super().__init__()
        self.chat = chat
        strip = row(self,gap=7)
        if show_mark:
            strip.addWidget(Mark("dog",18),0,Qt.AlignmentFlag.AlignTop)
        body = col(gap=6)
        header = row(gap=8)
        header.addWidget(AssistantMeter())
        self.status = text_label("",13,ink.focus,600)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.duration = text_label("",12,ink.mark)
        header.addWidget(self.status,1)
        header.addWidget(self.duration)
        heading = col(gap=4)
        heading.addLayout(header)
        self.idle = text_label("",12,ink.secondary)
        heading.addWidget(self.idle)
        body.addLayout(heading)
        self.slot = QWidget()
        self.slot.setFixedHeight(16)
        info = row(self.slot,gap=5)
        self.icon = Mark("check",11,ink.secondary)
        self.receipt = _Receipt()
        info.addWidget(self.icon)
        info.addWidget(self.receipt,1)
        self.bar = QProgressBar()
        self.bar.setRange(0,1000)
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setStyleSheet(f"QProgressBar{{border:0;border-radius:2px;background:{ink.control};}}"
                              f"QProgressBar::chunk{{border:0;border-radius:2px;background:{ink.focus};}}")
        info.addWidget(self.bar,1)
        self.interpolation = QVariantAnimation(self,duration=180)
        self.interpolation.valueChanged.connect(self.bar.setValue)
        body.addWidget(self.slot)
        strip.addLayout(body,1)
        self.timer = QTimer(self,interval=1000)
        self.timer.timeout.connect(self.update_time)
        self.settle = QTimer(self,singleShot=True,timerType=Qt.TimerType.PreciseTimer)
        self.settle.timeout.connect(self.update_time)
        chat.activity.connect(self.progress)
        self.progress(chat.progress)

    def progress(self, value):
        from ui_motion import reduced
        target = round(1000*value)
        self.interpolation.stop()
        if self.bar.isVisible() and 0<value<1 and not reduced():
            self.interpolation.setStartValue(max(self.bar.value(),0))
            self.interpolation.setEndValue(target)
            self.interpolation.start()
        else:
            self.bar.setValue(target)
        self.measured = 0<value<1
        self.update_time()

    def update_time(self):
        from .assistant_chat import elapsed_text
        from .assistant_steps import live_result
        chat = self.chat
        now = time.monotonic()
        caption = status(chat)
        steps = (chat.steps or {}).get("steps") or []
        last = steps[-1] if steps else {}
        active = last.get("phase")=="running" or (
            last and "phase" not in last and not last.get("done"))
        idle = now-(getattr(chat,"last_event",None) or chat.started)
        waiting = not active and not chat.stopping and idle>=15
        self.idle.setVisible(waiting)
        if waiting:
            caption = tr("等待 AI 响应")
            self.idle.setText(tr("已有 %@ 未收到新进展").replace("%@",elapsed_text(idle)))
        elif last.get("phase") in ("failed","cancelled") and not chat.stopping:
            caption = tr("正在思考")
        detail = last.get("detail") if active else None
        tool = getattr(chat,"last_tool",None)
        left = .35-(now-(getattr(chat,"last_completed",None) or 0.))
        if left>0 and tool and last.get("done") and not chat.stopping:
            caption,detail = tool
            self.settle.start(max(1,math.ceil(left*1000)))
        if detail:
            name,text = "clock",detail
        else:
            name,text = live_result(steps)
        self.slot.setVisible(bool(active or text or self.measured))
        self.bar.setVisible(self.measured)
        self.icon.setVisible(bool(text) and not self.measured)
        self.receipt.setVisible(bool(text) and not self.measured)
        if text:
            self.icon.name = name
            self.icon.tint = {"check":ink.focus,"warning":ink.signal}.get(name,ink.secondary)
            self.icon.update()
            self.receipt.display(str(text))
        self.status.setText(caption)
        self.status.setToolTip(plain_tip(caption))
        duration = elapsed_text(now-chat.started)
        self.duration.setText(tr("本轮 %@").replace("%@",duration))

    def showEvent(self,event):
        self.update_time()
        self.timer.start()

    def hideEvent(self,event):
        self.timer.stop()
        self.settle.stop()
        self.interpolation.stop()

