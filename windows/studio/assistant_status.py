"""AgentActivityViews.AssistantMeter and TimelineAssistantButton."""
from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache
import json
from pathlib import Path
from time import time
from zipfile import ZipFile

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPainter
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QWidget

from ui_motion import Motion, reduced
from .assistant_setup import text_label
from .theme import button, icon, ink, row, tool, tr


ARCHIVE = Path(__file__).with_name("assistant_meter.zip")
REFERENCE = 978307200.


@lru_cache(maxsize=4)
def _film(dark, high):
    folder = ("dark" if dark else "light")+("-2x" if high else "-1x")
    with ZipFile(ARCHIVE) as archive:
        clock = json.loads(archive.read(folder+"/clock.json"))
        times,images = [],[]
        paused = None
        height = 18*clock["scale"]
        for stamp,index in clock["frames"]:
            pair = QImage.fromData(archive.read(f"{folder}/{index}.png"),"PNG")
            if pair.isNull() or pair.height()!=2*height:
                raise ValueError("Unreadable AssistantMeter frame")
            if paused is None:
                paused = pair.copy(0,(1-clock["active"])*height,pair.width(),height)
            images.append(pair.copy(0,clock["active"]*height,pair.width(),height))
            times.append(stamp)
    return clock["period"],clock["phase"],times,images,paused


def status(chat):
    if chat.stopping:
        return tr("正在停止…")
    if chat.steps and not chat.steps["steps"][-1]["done"]:
        return chat.steps["steps"][-1]["title"]
    return tr("正在思考")


class AssistantMeter(QWidget):
    """Play original active/paused frames, synchronized to the Swift reference epoch."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(19,18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.timer = QTimer(self,singleShot=True,timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.update)
        if not ARCHIVE.is_file():
            self.hide()

    def hideEvent(self,event):
        self.timer.stop()

    def paintEvent(self,event):
        period,phase,stamps,frames,paused = _film(ink.dark,self.devicePixelRatioF()>1)
        image = paused
        if not reduced() and self.window().isActiveWindow():
            stamp = (time()-REFERENCE-phase)%period
            index = max(0,bisect_right(stamps,stamp)-1)
            image = frames[index]
            next_stamp = stamps[index+1] if index+1<len(stamps) else period
            self.timer.start(max(1,round((next_stamp-stamp)*1000)))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(QRectF(self.rect()),image)

    def changeEvent(self,event):
        super().changeEvent(event)
        self.update()


class TimelineAssistant(QFrame):
    def __init__(self, editor):
        super().__init__()
        self.editor,self.chat = editor,None
        self.compact = self.running = False
        self.setObjectName("timelineAssistant")
        self.setFixedHeight(28)
        self.action = button("AI 剪辑",lambda:editor.invoke("assistant"))
        self.action.setParent(self)
        self.action.setProperty("accessibilityIdentifier","editor.timeline.assistant")
        self.action.setStyleSheet("color:"+ink.title+";font-weight:600;")
        self.action.setFixedHeight(28)
        self.active = QWidget(self.action)
        self.active.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        body = row(self.active,(6,0,6,0),6)
        self.meter = AssistantMeter()
        body.addWidget(self.meter)
        self.title = text_label("",13,ink.focus,600)
        self.title.setFixedWidth(118)
        body.addWidget(self.title)
        self.stop = tool("stop","停止",lambda:editor.invoke("cancel_ai"),24,12,ink.focus)
        self.stop.setParent(self)
        self.stop.setFixedHeight(26)
        self.fade = QGraphicsOpacityEffect(self.stop)
        self.stop.setGraphicsEffect(self.fade)
        self.motion = Motion(self,"snappy",self._place)
        self.configure(editor.width())

    def attach(self, chat):
        if self.chat is not chat:
            self.chat = chat
            chat.changed.connect(self.sync)
        self.sync("open")

    def configure(self, width):
        self.compact = width<1120
        self._refresh()

    def _refresh(self):
        self.action.setText(tr("AI 剪辑") if not self.compact and not self.running else "")
        self.action.setToolTip(tr("查看工作过程" if self.running else "告诉助手你想怎么剪辑"))
        self.action.setIcon(QIcon() if self.running else icon("sparkle",17,ink.focus))
        self.action.setIconSize(QSize(17,17))
        self.active.setVisible(self.running)
        self.title.setVisible(not self.compact)
        self._place(self.motion.current)

    def sync(self, reason):
        if self.chat.running:
            caption = status(self.chat)
            self.title.setText(self.title.fontMetrics().elidedText(caption,Qt.TextElideMode.ElideRight,118))
            self.title.setToolTip(caption)
        self.stop.setDisabled(self.chat.stopping)
        if self.running!=self.chat.running:
            self.running = self.chat.running
            self._refresh()
            self.motion.play(float(self.running))

    def _place(self, progress):
        p = min(1.,max(0.,progress))
        idle = 28 if self.compact else max(76,self.action.fontMetrics().horizontalAdvance(tr("AI 剪辑"))+34)
        active = 31 if self.compact else 155
        width = round(idle+(active-idle)*p)
        self.action.setFixedWidth(width)
        self.active.setGeometry(0,0,active,28)
        self.stop.setVisible(p>0.)
        self.stop.move(width+1,1)
        self.fade.setOpacity(p)
        mark = round(12*(.7+.3*p))
        self.stop.setIconSize(QSize(mark,mark))
        self.setFixedWidth(width+round(25*p))
        wash = QColor(ink.focus)
        wash.setAlphaF(.09*p)
        self.setStyleSheet("QFrame#timelineAssistant{border:0;border-radius:9px;background:"+
                           wash.name(QColor.NameFormat.HexArgb)+";}")

