"""Verbatim user turns and project-owned attachments from EditorAIInspector."""
from __future__ import annotations

from html import escape
import math

from PySide6.QtCore import QEvent, QLocale, QSize, Qt, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QLabel, QPushButton, QScrollArea, QSizePolicy, QTextBrowser,
                               QWidget, QApplication)

from .assistant_setup import Mark, text_label
from .assistant_text import advance, AssistantLabel
from .measured_text import measured_line
from .measurements import data
from .theme import button, col, ink, line, menu, row, symbol, tr
from ui_motion import Motion, continuous, reduced


def _passive(widget):
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return widget


def plain_tip(text):
    """QToolTip detects rich text automatically. Treat user and project strings literally."""
    if "<" not in text:
        return text
    return "<qt>"+escape(text).replace("\n","<br>")+"</qt>"


def thread_heading(text):
    first = (text.splitlines() or [""])[0]
    return first+"…" if len(first)<len(text) else first


def surface_color(key):
    return QColor.fromRgbF(*data()["colors"]["dark" if ink.dark else "light"][key])


def surface(painter, rect, radius, fill, border=True):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(continuous(rect,radius),QColor(fill))
    if border:
        painter.strokePath(continuous(rect,radius,1),QPen(surface_color("hairline"),1))


class MessageCard(QWidget):
    """The SwiftUI border is an overlay. It takes no space from row padding."""
    def __init__(self,*,error=False):
        super().__init__()
        self.error = error
        self.setObjectName("assistantError" if error else "aiWell")

    def paintEvent(self, event):
        fill = QColor(ink.signal if self.error else ink.raised)
        if self.error:
            fill.setAlphaF(.07)
        with QPainter(self) as painter:
            surface(painter,QRectF(self.rect()),10,fill,not self.error)


def file_menu(widget, point, act):
    reveal = "Show in File Explorer" if ink.language=="en" else "在资源管理器中显示"
    return menu(widget,[("打开文件",lambda:act("open")),
                        (reveal,lambda:act("reveal")),
                        ("复制文件路径",lambda:act("copy"))],point)


def file_action(widget, resolve, action):
    """Revalidate the path at action time, after any save, move or deletion."""
    from .dialogs import alerts, opener
    path = resolve(missing=action=="copy")
    if not path:
        alerts(widget,"找不到文件",tr("文件可能已移动、已删除或无法访问。"))
        return
    if action=="copy":
        QApplication.clipboard().setText(str(path))
    elif action=="reveal" or not opener(path):
        from .export_ui import _show_in_folder
        _show_in_folder(path)


class MessageDisclosure(QWidget):
    """Reveal a full-size chat section using the recorded SwiftUI transaction."""
    def __init__(self, content, curve):
        super().__init__()
        self.content = content
        self.opened = False
        self.fade = None
        self.setObjectName("assistant.reveal."+curve)
        self.motion = Motion(self,curve,self._resize)
        self.motion.finished.connect(self._settle)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        content.setParent(self)
        content.installEventFilter(self)
        self.hide()
        content.hide()
        self.setFixedHeight(0)

    def _resize(self, phase):
        if not self.opened and self.isHidden():
            return
        if self.fade is not None:
            self.fade.setOpacity(min(1.,max(0.,phase)))
        width = max(1,self.width())
        if self.content.minimumHeight()==self.content.maximumHeight():
            natural = self.content.minimumHeight()
        elif self.content.hasHeightForWidth():
            natural = self.content.heightForWidth(width)
        else:
            natural = self.content.sizeHint().height()
        self.content.resize(width,max(0,natural))
        target = max(0,round(phase*natural))
        if self.minimumHeight()!=target:
            self.setFixedHeight(target)

    def eventFilter(self,widget,event):
        if widget is self.content and event.type() in (QEvent.Type.LayoutRequest,QEvent.Type.Resize):
            self._resize(self.motion.current)
        return False

    def resizeEvent(self,event):
        if event.oldSize().width()!=event.size().width():
            self._resize(self.motion.current)
        super().resizeEvent(event)

    def _settle(self):
        self.motion.current = float(self.opened)
        self._resize(self.motion.current)
        if self.fade is not None:
            self.content.setGraphicsEffect(None)
            self.fade = None
        self.content.setVisible(self.opened)
        self.setVisible(self.opened)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,False)

    def show_section(self,opened):
        self.opened = bool(opened)
        if reduced() or not self.parentWidget().isVisible():
            self.motion.stop()
            self._settle()
            return
        if opened:
            # A rapid second click may reverse the collapse before the
            # thumbnails received hideEvent. Revalidate paths on each open.
            self.content.hide()
            self.content.show()
            self.show()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        parent = self.parentWidget()
        while parent and parent.graphicsEffect() is None:
            parent = parent.parentWidget()
        if self.fade is None and parent is None:
            self.fade = QGraphicsOpacityEffect(self.content)
            self.content.setGraphicsEffect(self.fade)
        self.motion.play(float(opened))


class FoldButton(QPushButton):
    """Shared disclosure label in AIFoldableText and AgentMarkdownView."""
    def __init__(self,name,callback,parent=None):
        super().__init__(parent)
        self.setObjectName(name)
        self.setStyleSheet("padding:0;border:0;background:transparent;")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        caption = row(self,gap=4)
        self.caption = _passive(AssistantLabel("",12,ink.action))
        self.chevron = Mark("chevronDown",10,ink.action)
        caption.addWidget(self.caption,1)
        caption.addWidget(self.chevron)
        self.clicked.connect(lambda:callback())
        self.display(False)

    def display(self,expanded):
        caption = tr("收起" if expanded else "展开全文")
        self.setAccessibleName(caption)
        self.setAccessibleDescription(tr("已展开" if expanded else "已收起"))
        self.caption.setText(caption)
        self.chevron.name = "chevronUp" if expanded else "chevronDown"
        self.chevron.update()
        self.setFixedSize(math.ceil(advance(caption,12))+14,math.ceil(self.caption.line_height(4096)))


class HorizontalStrip(QScrollArea):
    """Keep vertical wheel movement in the transcript while scrolling frames or code."""
    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setStyleSheet("QScrollArea{background:transparent;border:none;}")

    def wheelEvent(self,event):
        if event.modifiers()&Qt.KeyboardModifier.ShiftModifier:
            delta = event.pixelDelta().y() or event.angleDelta().y()
        else:
            delta = event.pixelDelta().x() or event.angleDelta().x()
        if not delta:
            event.ignore()
            return
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value()-delta)
        event.accept()


class CodeBlock(QWidget):
    """AgentCodeBlockView. Display literal, selectable code. Never execute it."""
    def __init__(self,language,code):
        super().__init__()
        self.setObjectName("assistant.codeBlock")
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.code = code
        stack = col(self)
        self.header = QWidget()
        header = row(self.header,(10,6,10,6),6)
        name = text_label("",11,ink.mark,500)
        name.setText(language or "code")
        name.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        header.addWidget(name,1)
        self.copy = button("复制",self._copy,size=11)
        self.copy.setObjectName("assistant.copyCode")
        self.copy.setIconSize(QSize(11,11))
        self.reset = QTimer(self,singleShot=True,interval=1500)
        self.reset.timeout.connect(lambda:self._state(False))
        self._state(False)
        header.addWidget(self.copy)
        stack.addWidget(self.header)
        stack.addWidget(line())
        self.scroller = HorizontalStrip()
        content = QLabel()
        content.setTextFormat(Qt.TextFormat.PlainText)
        content.setStyleSheet(f"QLabel{{background:transparent;padding:10px;border:0;color:{ink.title};"
                              "font-size:12px;}")
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                        Qt.TextInteractionFlag.TextSelectableByKeyboard)
        content.setText(code)
        content.ensurePolished()
        content.setFixedSize(content.sizeHint())
        self.scroller.setFixedHeight(content.height())
        self.scroller.setWidget(content)
        content.setAutoFillBackground(False)
        stack.addWidget(self.scroller)

    def _state(self,copied):
        color = ink.action if copied else ink.secondary
        self.copy.setText(tr("已复制" if copied else "复制"))
        self.copy.setAccessibleName(self.copy.text())
        self.copy.setStyleSheet("QPushButton{padding:0;background:transparent;border:none;"
                                f"font-size:11px;color:{color};}}")
        symbol(self.copy,"check" if copied else "paste",color)

    def _copy(self):
        QApplication.clipboard().setText(self.code)
        self._state(True)
        self.reset.start()

    def paintEvent(self,event):
        rect = QRectF(self.rect())
        with QPainter(self) as p:
            surface(p,rect,8,ink.raised,False)
            p.setClipPath(continuous(rect,8))
            wash = QColor(ink.title)
            wash.setAlphaF(.04)
            p.fillRect(self.header.geometry(),wash)
            p.strokePath(continuous(rect,8,1),QPen(surface_color("hairline"),1))


class UserBubble(QFrame):
    """Measure the actual wrapped text at the current shelf width, not a character cap."""
    def __init__(self, chat, message):
        super().__init__()
        self.expanded = chat.expanded
        self.key = ("text",message["id"])
        self.full = message["text"]
        self.measure = len(self.full)>=80 or "\n" in self.full
        self.last_width = None
        self.setObjectName("assistantBubble")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        stack = col(self,(12,8,12,8),5)
        self.body = QTextBrowser()
        self.body.setReadOnly(True)
        self.body.setOpenLinks(False)
        self.body.setOpenExternalLinks(False)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setFrameShape(QFrame.Shape.NoFrame)
        self.body.setMinimumWidth(0)
        self.body.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.body.setStyleSheet("QTextBrowser{background:transparent;border:none;padding:0;"
                               f"font-size:14px;color:{ink.title};}}")
        self.body.document().setDocumentMargin(0)
        self.body.ensurePolished()
        metrics = self.body.fontMetrics()
        lines = self.full.splitlines() or [""]
        self.text_width = min(2048,math.ceil(max(max(advance(line,14),metrics.horizontalAdvance(line))
                                                 for line in lines))+24)
        stack.addWidget(self.body)
        self.toggle = FoldButton("assistant.expand",self._toggle)
        self.caption,self.chevron = self.toggle.caption,self.toggle.chevron
        self.toggle.hide()
        stack.addWidget(self.toggle,0,Qt.AlignmentFlag.AlignLeft)
        self.multiline_disclosure = len(lines)>4
        self._measure_width()
        self._layout(self.natural_width)

    def _measure_width(self):
        # AIFoldableText wraps its current action, which is often the widest
        # line of a short, multi-paragraph message.
        self.natural_width = self.text_width
        if self.multiline_disclosure:
            self.toggle.display(self.key in self.expanded)
            self.natural_width = max(self.text_width, self.toggle.width()+24)

    def sizeHint(self):
        return QSize(self.natural_width,self.height())

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if event.size().width()!=self.last_width:
            self._layout(event.size().width())

    def paintEvent(self,event):
        fill = QColor(ink.action)
        fill.setAlphaF(.10)
        with QPainter(self) as painter:
            surface(painter,QRectF(self.rect()),12,fill,False)

    def _toggle(self):
        if self.key in self.expanded:
            self.expanded.discard(self.key)
        else:
            self.expanded.add(self.key)
        self._measure_width()
        self._layout(self.width())
        self.updateGeometry()

    def _set(self,text,width):
        self.body.setPlainText(text)
        document = self.body.document()
        cursor = QTextCursor(document)
        cursor.select(QTextCursor.SelectionType.Document)
        formatting = QTextBlockFormat()
        height = measured_line("",14)[0][0]
        formatting.setLineHeight(height+2,QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor.mergeBlockFormat(formatting)
        document.setTextWidth(width)
        return math.ceil(document.size().height())-2

    def _layout(self,width):
        self.last_width = width
        content = max(1,width-24)
        height = self._set(self.full,content)
        doc = self.body.document()
        # QTextDocument.lineCount() counts paragraphs for a rich text layout.
        # Inspect the measured wrapped lines on each block instead.
        folded = False
        if self.measure:
            lines = 0
            block = doc.begin()
            while block.isValid():
                layout = block.layout()
                if lines<4<=lines+layout.lineCount():
                    line = layout.lineAt(3-lines)
                    room = max(0,content-self.body.fontMetrics().horizontalAdvance("…")-1)
                    cut = block.position()+line.xToCursor(room)
                lines += layout.lineCount()
                if lines>4:
                    folded = True
                    break
                block = block.next()
        expanded = self.key in self.expanded
        if folded and not expanded:
            # Qt text offsets are UTF-16. Use its grapheme-aware insertion
            # position to avoid truncating emoji and combining characters.
            cursor = QTextCursor(doc)
            cursor.setPosition(cut)
            cursor.setPosition(0,QTextCursor.MoveMode.KeepAnchor)
            prefix = cursor.selectedText().replace("\u2029","\n").rstrip()
            height = self._set(prefix+"…",content)
        self.body.setFixedHeight(max(1,height))
        self.toggle.setVisible(folded)
        if folded:
            self.toggle.display(expanded)
        self.setFixedHeight(16+height+(self.toggle.height()+5 if folded else 0))


class AttachmentButton(QPushButton):
    """Resolve the generated filename again on click, including after Save As."""
    def __init__(self, chat, item):
        super().__init__()
        self.chat,self.item = chat,item
        self.setAccessibleName(item["name"])
        self.setToolTip(plain_tip(item["name"]))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(lambda:self.act("open"))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def _menu(self, point):
        return file_menu(self,self.mapToGlobal(point),self.act)

    def resolve(self, *, missing=False):
        return self.chat.files.owned(self.item,missing=missing)

    def act(self, action):
        file_action(self,self.resolve,action)


class FileChip(AttachmentButton):
    def __init__(self, chat, item):
        super().__init__(chat,item)
        self.setObjectName("assistant.file")
        self.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        self.setFixedHeight(30)
        strip = row(self,(10,0,10,0),6)
        strip.addWidget(Mark("list",13,ink.secondary))
        self.name = _passive(text_label("",13))
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        strip.addWidget(self.name,1)
        self.fixed = 39
        size = item.get("byteSize")
        if not isinstance(size,int) or not 0<=size<1<<63:
            path = chat.files.owned(item)
            try:
                size = path.stat().st_size if path else None
            except OSError:
                size = None
        if size is not None:
            locale = QLocale()
            amount = locale.formattedDataSize(size,1,QLocale.DataSizeFormat.DataSizeSIFormat)
            label = _passive(text_label(amount,12,ink.mark))
            strip.addWidget(label)
            self.fixed += label.sizeHint().width()+6
        self.name.ensurePolished()
        self.natural_width = self.fixed+math.ceil(advance(item["name"],13))

    def paintEvent(self,event):
        with QPainter(self) as painter:
            surface(painter,QRectF(self.rect()),8,ink.raised)

    def sizeHint(self):
        return QSize(self.natural_width,30)

    def minimumSizeHint(self):
        # A long filename must not raise the minimum width of the scrollable transcript.
        return QSize(min(self.natural_width,self.fixed+self.name.fontMetrics().horizontalAdvance("…")),30)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.name.setText(self.name.fontMetrics().elidedText(
            self.item["name"],Qt.TextElideMode.ElideMiddle,max(1,self.width()-self.fixed)))


class SentPictures(QWidget):
    def __init__(self, chat, items, picture):
        super().__init__()
        self.images = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.w,self.h = (200,120) if len(items)==1 else (88,64)
        for item in items:
            slot = AttachmentButton(chat,item)
            slot.setParent(self)
            slot.setFixedSize(self.w,self.h)
            slot.setStyleSheet("QPushButton{padding:0;border-radius:8px;"
                               f"border:1px solid {ink.fine};background:{ink.control};}}")
            image = picture(chat,item,self.w-2,self.h-2,fill=True)
            if image:
                _passive(image).setParent(slot)
                image.move(1,1)
            self.images.append(slot)
        self.arrange()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        columns = max(1,(self.width()+6)//(self.w+6))
        for index,image in enumerate(self.images):
            row_no,column = divmod(index,columns)
            count = min(columns,len(self.images)-columns*row_no)
            x = self.width()-(count-column)*(self.w+6)+6
            image.move(x,row_no*(self.h+6))
        self.setFixedHeight(math.ceil(len(self.images)/columns)*(self.h+6)-6)
