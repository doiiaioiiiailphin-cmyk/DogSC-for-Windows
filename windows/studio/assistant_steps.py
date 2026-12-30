"""AgentStepGroup.collect and the editor's collapsible operation list."""
from __future__ import annotations

import math
from pathlib import PureWindowsPath
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget
from shiboken6 import isValid
from ui_motion import continuous

from .assistant_chat import elapsed_text
from .assistant_messages import AttachmentButton, HorizontalStrip, MessageCard, MessageDisclosure, plain_tip, surface_color
from .assistant_setup import Mark, text_label
from .assistant_text import AssistantLabel, advance, lines, paint
from .assistant_threads import LIMIT
from .jobs import Job, thumb_pool
from .measured_text import draw_line
from .theme import button, col, ink, line, row, tr

READS = frozenset((
    "project.summary", "media.list", "timeline.get", "timeline.inspect",
    "pointer.events", "subtitles.get", "settings.get", "app.help",
    "template.read", "audio.transcribe", "audio.analyzeEdits", "audio.previewCuts",
    "canvas.snapshot", "canvas.review", "html.preview",
))
LEGACY = {
    "分析了语音与停顿":"audio.analyzeEdits", "读取了项目信息":"project.summary",
    "读取了现有字幕":"subtitles.get", "查看了素材箱":"media.list",
    "查看了画面":"canvas.snapshot", "预览了动效画面":"html.preview",
    "查看了时间线":"timeline.inspect",
}


def read_only(step):
    if not step.get("done",True):
        return None
    method = step.get("method")
    if method is not None:
        return method if isinstance(method,str) and method in READS else None
    return next((v for k,v in LEGACY.items() if step.get("title") in (k,tr(k))),None)


def groups(steps):
    """Only consecutive successful reads of the same kind collapse together."""
    result = []
    previous = None
    for step in steps:
        method = read_only(step)
        if method and method==previous:
            result[-1].append(step)
        else:
            result.append([step])
        previous = method
    return result


def _caption(text,size=13,color=None,weight=400):
    label = text_label("",size,color,weight)
    label.setText(text)
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return label


def _clock(seconds):
    t = max(0,int(seconds))
    m,s = divmod(t,60)
    return f"{m//60}:{m%60:02d}:{s:02d}" if m>=60 else f"{m}:{s:02d}"


def step_time(step):
    # Timeline edits after this turn may have moved a valid time past the current end.
    t = step.get("time")
    if type(t) is int or type(t) is float and math.isfinite(t):
        return t


def live_result(steps):
    """AgentTurnProgress.record uses adjacent successful reads and decoded frames only."""
    count,first,last = 0,math.inf,-math.inf
    for step in reversed(steps):
        if step.get("phase") in ("running","cancelled"):
            if count:
                break
            continue
        n = step.get("frameCount")
        lo,hi = step.get("firstFrame"),step.get("lastFrame")
        if not (step.get("done") and step.get("method")=="canvas.review" and type(n) is int
                and 0<n<2**63 and all(type(t) in (int,float) and -math.inf<t<math.inf for t in (lo,hi))
                and lo<=hi):
            if count:
                break
            text = " · ".join(str(step[k]) for k in ("title","detail") if step.get(k))
            return ("check" if step.get("done") else "warning"),text
        count += n
        first,last = min(first,lo),max(last,hi)
    if count:
        title = tr("已对照 %lld 帧原片").replace("%lld",str(count))
        return "check",title+" · "+_clock(first)+"–"+_clock(last)
    return None,None


class StepThumbnail(AttachmentButton):
    """Load the original PNG only for expanded rows. A click opens the full file."""
    def __init__(self, chat, path):
        name = PureWindowsPath(path).name
        super().__init__(chat,dict(path=path,name=name))
        self.setObjectName("assistant.thumbnail")
        self.setFixedSize(112,63)
        self.image = QImage()
        self.unavailable = False
        self.loading = False
        self.stamp = None

    def resolve(self, *, missing=False):
        return self.chat.files.preview_file(self.item["path"],missing=missing)

    def showEvent(self,event):
        super().showEvent(event)
        if self.loading:
            return
        path = self.resolve()
        try:
            info = path.stat() if path else None
        except OSError:
            info = None
        if info is None or not 0 < info.st_size <= 64*1024*1024:
            self.image,self.stamp,self.unavailable = QImage(),None,True
            self.update()
            return
        stamp = info.st_mtime_ns,info.st_size,info.st_ino
        if self.stamp==stamp:
            return
        self.image,self.unavailable,self.loading = QImage(),False,True
        def read(progress,cancel):
            from .assistant_transcript import _image
            return None if cancel() else _image(path,stamp,224,126,False)
        def ready(image):
            if not isValid(self):
                return
            self.loading = False
            self.unavailable = image is None or image.isNull() or path!=self.resolve()
            if not self.unavailable:
                self.image,self.stamp = image,stamp
            self.update()
        job = Job(read,ready,lambda error:ready(None),executor=thumb_pool)
        self.destroyed.connect(job.cancel)

    def paintEvent(self,event):
        rect = QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = continuous(rect,6)
            p.fillPath(shape,surface_color("controlWell"))
            if not self.image.isNull():
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                target = QRectF(0,0,self.image.width()/2,self.image.height()/2)
                target.moveCenter(rect.center())
                p.setClipPath(shape)
                p.drawImage(target,self.image)
                p.setClipping(False)
            elif self.unavailable:
                p.setPen(QColor(ink.mark))
                draw_line(p,rect,tr("预览不可用"),11,align=Qt.AlignmentFlag.AlignCenter)
            p.strokePath(continuous(rect,6,1),QPen(surface_color("hairline"),1))


class _Frames(HorizontalStrip):
    def __init__(self,chat,images):
        super().__init__()
        self.setObjectName("assistant.frames")
        self.setFixedHeight(63)
        body = QWidget()
        strip = row(body,gap=6)
        for value in images:
            strip.addWidget(StepThumbnail(chat,value))
        body.setFixedSize(len(images)*118-6,63)
        self.setWidget(body)
        body.setAutoFillBackground(False)

def _step(chat, step):
    view = QWidget()
    strip = row(view,(10,8,10,8),8)
    if not step.get("done",True):
        mark = Mark("warning",14,ink.signal)
    elif read_only(step):
        mark = Mark("eye",14,ink.secondary)
    else:
        mark = QFrame()
        mark.setFixedSize(16,16)
        mark.setStyleSheet(f"background:{ink.focus};border-radius:8px;")
        Mark("check",9,"#ffffff",mark).move(4,4)
    icon = QWidget()
    icon.setFixedSize(16,17)
    mark.setParent(icon)
    mark.move((16-mark.width())//2,1+(16-mark.height())//2)
    strip.addWidget(icon,0,Qt.AlignmentFlag.AlignTop)
    body = col(gap=1)
    title = _caption(str(step.get("title") or ""),13,ink.title,500)
    title.setWordWrap(True)
    title.setMinimumWidth(0)
    title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
    body.addWidget(title)
    if step.get("detail"):
        details = _caption(str(step["detail"]),12,ink.mark)
        details.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignTop)
        details.setWordWrap(True)
        details.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        details.setMaximumHeight(details.fontMetrics().lineSpacing()*2+2)
        view.setToolTip(plain_tip(details.text()))
        body.addWidget(details)
    strip.addLayout(body,1)
    elapsed = step.get("completedAfter")
    if isinstance(elapsed,(float,int)) and 0<=elapsed<=1e9 and math.isfinite(elapsed):
        after = _caption("+"+_clock(elapsed),11,ink.mark)
        after.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,False)
        after.setToolTip(tr("本轮开始后 %@ 完成").replace("%@",elapsed_text(elapsed)))
        strip.addWidget(after,0,Qt.AlignmentFlag.AlignTop)
    t = step_time(step)
    if t is not None:
        def move():
            monitor = chat.editor.monitor
            monitor.pause()
            monitor.seek(max(0.,min(t,chat.doc.duration)))
        locate = button("定位",move)
        locate.setObjectName("assistant.locate")
        locate.setToolTip(tr("把播放头移到这里"))
        locate.setStyleSheet("QPushButton{padding:0;border:none;background:transparent;font-size:12px;"
                             f"color:{ink.mark};}}QPushButton:hover{{color:{ink.action};}}")
        strip.addWidget(locate,0,Qt.AlignmentFlag.AlignTop)
    images = step.get("images")
    images = [v for v in images[:LIMIT] if isinstance(v,str)] if isinstance(images,list) else []
    if not images:
        return view
    wrapper = QWidget()
    stack = col(wrapper,gap=8)
    stack.addWidget(view)
    frames = row(margin=(34,0,10,8))
    frames.addWidget(_Frames(chat,images))
    stack.addLayout(frames)
    return wrapper


class _ReadTitle(AssistantLabel):
    """AIStepGroupRow gives a repeated read its own wrapping title."""
    def __init__(self, caption):
        super().__init__("",13,ink.title,wrap=True)
        self.setText(caption)
        self.setAccessibleName(caption)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.parts = []

    def resizeEvent(self,event):
        super().resizeEvent(event)
        width = max(1,event.size().width())
        text = self.text()
        self.parts = lines(text,13,400,width)
        if len(self.parts)==2 and " " in text and "\n" not in text:
            # SwiftUI balances the last two lines of a word-wrapped title.
            options = []
            for pos,letter in enumerate(text):
                if letter != " ":
                    continue
                a,b = text[:pos].rstrip(), text[pos+1:].lstrip()
                if a and b:
                    options.append((max(advance(a),advance(b)),a,b))
            if options:
                required,a,b = min(options)
                if required<=width:
                    self.parts = lines(a,13,400,width)+lines(b,13,400,width)
        natural = math.ceil(sum(r["h"] for _,r in self.parts))
        target = 20+max(14,natural)
        toggle = self.parentWidget()
        if toggle is not None and toggle.minimumHeight()!=target:
            toggle.setFixedHeight(target)
        self.update()

    def paintEvent(self,event):
        with QPainter(self) as painter:
            paint(painter,QRectF(self.rect()),self.parts,13,400,ink.title)


def _disclosure(chat,key,caption,count,build,*,reads=False):
    view = QWidget()
    stack = col(view)
    toggle = button("")
    toggle.setCheckable(True)
    toggle.setObjectName("assistant.reads" if reads else "assistant.steps")
    toggle.setFixedHeight(38 if reads else 36)
    toggle.setAccessibleName(caption)
    toggle.setStyleSheet("padding:0;background:transparent;border:0;")
    top = row(toggle,(10,0,10,0),8)
    if reads:
        top.addWidget(Mark("eye",14,ink.secondary))
    label = _ReadTitle(caption) if reads else _caption(caption,13,ink.title,600)
    top.addWidget(label,int(reads))
    if reads:
        # Spacer(minLength: 4) and the second 8-pt HStack gap.
        top.addSpacing(12)
    amount = tr("%lld 次").replace("%lld",str(count))
    top.addWidget(_caption(amount,12 if reads else 13,ink.mark if reads else ink.secondary))
    if not reads:
        top.addStretch()
    caret = Mark("chevronDown",10 if reads else 11,ink.mark)
    top.addWidget(caret)
    stack.addWidget(toggle)
    body = QWidget()
    rows = col(body)
    reveal = MessageDisclosure(body,"wash")
    stack.addWidget(reveal)
    def expand(opened):
        if opened:
            chat.expanded.add(key)
            if not rows.count():
                build(rows)
        else:
            chat.expanded.discard(key)
        reveal.show_section(opened)
        caret.name = "chevronUp" if opened else "chevronDown"
        caret.update()
    toggle.toggled.connect(expand)
    toggle.setChecked(key in chat.expanded)
    return view


def _group(chat,group,key):
    if len(group)==1:
        return _step(chat,group[0])
    method = read_only(group[0])
    caption = {"audio.transcribe":tr("转写了音频"),"canvas.review":tr("对照了原片画面")}.get(
        method,str(group[0].get("title") or ""))
    def build(rows):
        for step in group:
            rows.addWidget(line())
            rows.addWidget(_step(chat,step))
    return _disclosure(chat,key,caption,len(group),build,reads=True)


def step_list(chat,message,live):
    card = MessageCard()
    stack = col(card)
    steps = message.get("steps") or []
    key = message["id"]
    all_key = ("all",key)
    def build(rows):
        items = groups(steps)
        def append(layout,start,end):
            for index in range(start,end):
                layout.addWidget(line())
                layout.addWidget(_group(chat,items[index],("reads",key,index)))
        first = max(0,len(items)-12) if all_key not in chat.expanded else 0
        if first:
            earlier = col()
            rows.addLayout(earlier)
            rule = line()
            rows.addWidget(rule)
            def add_earlier():
                show.hide()
                rule.hide()
                chat.expanded.add(all_key)
                append(earlier,0,first)
            show = button(tr("展开更早的 %lld 项").replace("%lld",str(first)),add_earlier)
            show.setObjectName("assistant.earlier")
            show.setStyleSheet("border:0;padding:8px 0;background:transparent;font-size:12px;"
                               f"color:{ink.action};")
            rows.addWidget(show)
        append(rows,first,len(items))
    caption = tr("工作过程" if live else "操作记录")
    stack.addWidget(_disclosure(chat,key,caption,len(steps),build))
    return card
