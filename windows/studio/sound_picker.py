"""EditorInteractionSoundControls and InteractionSoundPicker.

The original Swift InteractionAuditionSample supplies the PCM and 160 peaks.
Only the QAudioSink device conversion and window hosting are platform specific.
"""
from __future__ import annotations

from functools import lru_cache
import numpy as np
from PySide6.QtCore import Qt, QTimer, QBuffer, QIODevice, QRectF
from PySide6.QtGui import QPainter, QColor, QFontMetrics
from PySide6.QtMultimedia import QAudioSink, QAudioFormat, QMediaDevices, QMediaPlayer
from PySide6.QtWidgets import QAbstractButton, QWidget, QSizePolicy
from shiboken6 import isValid

from engine.native_core import audition
from .theme import ink, font, tr, glyph, button, tool, row, col, icon
from .popover import EditorPopover

TITLES={
    "motion":("运镜音效",{"original":"原版运镜","bass":"低频推进"}),
    "click":("鼠标点击声",{"quiet":"静音微动","crisp":"清脆微动","trackpad":"触控板"}),
    "typing":("打字声",{"felt":"毛毡键盘","walnut":"胡桃木","laptop":"轻薄键盘","typewriter":"复古打字机"}),
}
HELP={
    "motion":"推近、拉远或明显转动时播放，鼠标跟随时保持安静。",
    "click":"单击时播放，双击时第二声更轻。",
    "typing":"每次输入响一声。停顿、长按连发和快捷键不发声。",
}


def has_clicks(clips):
    from engine.inspection import _pointer
    from engine.sync import intervals
    from pathlib import Path
    for clip in clips:
        if not clip.get("pointer") or clip.get("inserted_id"):continue
        try:
            source=clip["pointer"]
            meta=Path(source).stat()
            clicks=_pointer(source,meta.st_size,meta.st_mtime_ns).click_times
            for a,b,start,rate in intervals(clip,"pointer"):
                index=np.searchsorted(clicks,start)
                if index<len(clicks) and clicks[index]<start+(b-a)*rate:return True
        except (OSError,RuntimeError,ValueError):
            continue
    return False


@lru_cache(maxsize=36)
def bars(name,columns):
    samples=np.array(audition(name)[1])
    audible=samples[samples>=.03]
    gain=1.
    if len(audible):
        histogram=np.bincount((np.minimum(audible,1)*255).astype(int),minlength=256)
        threshold=np.searchsorted(histogram.cumsum(),max(1,int(.9*len(audible))))
        gain=min(12.,max(1.,.90/max(threshold/255,.03)))
    count=min(len(samples),max(1,columns))
    indices=np.arange(count)*len(samples)//count
    return np.clip(np.maximum.reduceat(samples,indices)*gain,0,1)


@lru_cache(maxsize=9)
def sample(name):
    from engine.interaction import _convert
    return _convert(audition(name)[0]),bars(name,52)


class AuditionButton(QAbstractButton):
    def __init__(self,picker,key=None):
        super().__init__()
        self.picker=picker
        self.key=key
        self.setFixedSize(29,34) if key else self.setFixedSize(26,26)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.clicked.connect(self.toggle_audio)
        self.refresh()

    @property
    def active(self):
        return self.picker.active==(self.key or self.picker.current)

    def refresh(self):
        name=tr(self.picker.choices[self.key or self.picker.current])
        self.setAccessibleName(tr("停止试听") if self.active else tr("试听 %@").replace("%@",name))
        self.setEnabled(self.active or self.picker.level>0)
        self.setToolTip(self.accessibleName() if self.isEnabled() else tr("调高音量后可试听"))
        self.update()

    def toggle_audio(self):
        if self.active:self.picker.stop()
        else:self.picker.play(self.key or self.picker.current)

    def paintEvent(self,event):
        active=self.active
        r=QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():p.setOpacity(.45)
            if self.key:
                side=11
                color=ink.action if active else ink.secondary
            else:
                side=12
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ink.action if active else ink.selection))
                p.drawEllipse(r.adjusted(2,2,-2,-2))
                color=ink.inverse if active else ink.action
            x=(r.width()-side)*.5+(0 if active or self.key else .5)
            glyph(p,"stop" if active else "play",QRectF(x,(r.height()-side)*.5,side,side),color)


class SoundChoice(QAbstractButton):
    def __init__(self,picker,key):
        super().__init__()
        self.picker=picker
        self.key=key
        self.setFixedSize(227,34)
        self.setAccessibleName(tr(picker.choices[key]))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda:picker.select(key))

    def keyPressEvent(self,ev):
        if ev.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(ev)

    def paintEvent(self,event):
        active=self.picker.active==self.key
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(ink.body))
            size=13
            while size>11 and QFontMetrics(font(size)).horizontalAdvance(self.accessibleName())>90:
                size-=1
            p.setFont(font(size))
            p.drawText(QRectF(0,0,90,34),Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(self.accessibleName(),Qt.TextElideMode.ElideRight,90))
            if self.picker.current==self.key:
                glyph(p,"check",QRectF(204.5,10.5,13,13),ink.title)
            try:peaks=bars(self.key,97//3)
            except (OSError,RuntimeError):return
            step=97/len(peaks)
            width=min(step*.62,2.5)
            def paint(color):
                p.setBrush(color)
                p.setPen(Qt.PenStyle.NoPen)
                for i,level in enumerate(peaks):
                    high=max(1,float(level)*21)
                    p.drawRoundedRect(QRectF(98+(i+.5)*step-width/2,17-high/2,width,high),width/2,width/2)
            muted=QColor(ink.secondary)
            muted.setAlphaF(.65)
            paint(muted)
            if active and self.picker.audio:
                fraction=min(1.,self.picker.audio.processedUSecs()/max(1,self.picker.duration_us))
                p.setClipRect(QRectF(98,0,97*fraction,34))
                paint(QColor(ink.action))


class SoundRow(QWidget):
    def __init__(self,picker,key):
        super().__init__()
        self.picker=picker
        self.key=key
        self.setFixedSize(256,34)
        self.wait=QTimer(self,singleShot=True,interval=180)
        self.wait.timeout.connect(lambda:picker.play(key,hover=True))
        self.listen=AuditionButton(picker,key)
        self.choice=SoundChoice(picker,key)
        r=row(self)
        r.addWidget(self.listen)
        r.addWidget(self.choice)
        self.setStyleSheet("SoundRow:hover{background:"+ink.hover+";border-radius:9px;}")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def enterEvent(self,event):
        super().enterEvent(event)
        if self.picker.active!=self.key:self.wait.start()

    def leaveEvent(self,event):
        self.wait.stop()
        if self.picker.active==self.key and self.picker.hover:self.picker.stop()
        super().leaveEvent(event)


class Picker:
    def __init__(self,page,group,Switch):
        self.page=page
        self.group=group
        self.title,self.choices=TITLES[group]
        self.stem="editor.audio."+("clicks" if group=="click" else group)
        key=group+"_sound"
        enabled=group+"_sounds"
        self.current=page.values.get(key,next(iter(self.choices)))
        if self.current not in self.choices:self.current=next(iter(self.choices))
        self.audio=self.data=self.active=self.popup=None
        self.hover=False
        self.options=[]
        self.finish=QTimer(page,singleShot=True)
        self.finish.timeout.connect(self.stop)
        self.tick=QTimer(page,interval=16)
        self.tick.timeout.connect(self.redraw)
        self.toggle=Switch(bool(page.values.get(enabled)))
        self.toggle.toggled.connect(self.change_enabled)
        self.toggle.setAccessibleName(tr(self.title))
        self.toggle.setObjectName(self.stem)
        self.toggle.setToolTip(tr(HELP[group]))
        title=button(self.title,self.toggle.click)
        title.setFixedHeight(30)
        title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        title.setStyleSheet(f"font-size:13px;color:{ink.secondary};padding:0;text-align:left;background:transparent;")
        title.setToolTip(tr(HELP[group]))
        self.button=button("",self.show,"chevronDown","",12)
        self.button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.button.setAccessibleName(tr(self.title))
        self.button.setObjectName(self.stem+".voice")
        self.button.setToolTip(tr("悬停试听，点按名称或波形选用。"))
        self.button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.button.setStyleSheet("font-size:12px;font-weight:500;padding:0;")
        self.sync_choice()
        self.preview=AuditionButton(self)
        self.preview.setObjectName(self.stem+".preview")
        line=row(gap=8)
        line.addWidget(title,1)
        for w in (self.button,self.preview,self.toggle):line.addWidget(w)
        page.form.addLayout(line)
        page.inputs[key]=self.button
        page.inputs[enabled]=self.toggle
        if self.toggle.isChecked():
            page.slider(self.title+"音量",group+"_volume",0,100,suffix="%",mult=100,caption="音量",fn=self.set_level)
            page.inputs[group+"_volume"].setObjectName(self.stem+".volume")

    def sync_choice(self):
        label=tr(self.choices[self.current])
        width=12*len(label) if ink.language=="zh" else QFontMetrics(font(12)).horizontalAdvance(label)+3
        self.button.setFixedSize(min(108,width+28),26)
        self.button.setText(label)
        self.button.setAccessibleDescription(label)

    def change_enabled(self,on):
        self.stop()
        self.page._write(self.group+"_sounds",on,True)

    @property
    def level(self):
        return float(self.page.values.get(self.group+"_volume",.5))

    def set_level(self,value):
        self.page._write(self.group+"_volume",value)
        if self.audio:self.audio.setVolume(value*self.monitor_level)
        self.preview.refresh()

    def show(self):
        if self.popup:
            self.popup.close()
            return
        box=QWidget()
        box.setAccessibleName(tr(self.title))
        layout=col(box,4)
        self.options=[SoundRow(self,key) for key in self.choices]
        for option in self.options:layout.addWidget(option)
        box.setFixedSize(264,8+34*len(self.choices))
        self.popup=EditorPopover(self.button,box,edge="bottom",fill=ink.raised)
        self.popup.dismissed.connect(self.closed)
        self.popup.popup()

    def closed(self):
        self.options=[]
        self.popup=None
        self.stop()

    def select(self,key):
        if self.popup:self.popup.close()
        self.stop()
        if self.current==key and self.page.doc.data["style"].get(self.group+"_sound")==key:return
        self.current=key
        self.sync_choice()
        self.preview.refresh()
        self.page._write(self.group+"_sound",key)

    def redraw(self):
        for x in self.options:
            if isValid(x) and x.key==self.active:x.choice.update()

    def refresh(self):
        if isValid(self.preview):self.preview.refresh()
        for option in self.options:
            if isValid(option):
                option.listen.refresh()
                option.choice.update()

    def stop(self):
        if isValid(self.finish):self.finish.stop()
        if isValid(self.tick):self.tick.stop()
        self.active=None
        if self.audio:
            self.audio.reset()
            self.audio.deleteLater()
            self.audio=None
        if self.data:
            self.data.close()
            self.data.deleteLater()
            self.data=None
        self.refresh()

    def dispose(self):
        if self.popup and isValid(self.popup):self.popup.close()
        self.stop()
        self.tick.deleteLater()
        self.finish.deleteLater()

    def play(self,key,hover=False):
        try:
            if self.level<=0:return
            editor=self.page.window()
            monitor=getattr(editor,"monitor",None)
            self.monitor_level=1.
            if monitor:
                if getattr(monitor,"recording",False):return
                player=getattr(getattr(getattr(editor,"library",None),"media",None),"player",None)
                if monitor.output.isMuted() or monitor.output.volume()<=0:
                    if not hover:self.page.info.emit(tr("监视器已静音，调高监视器音量后可试听。"))
                    return
                if hover:
                    if monitor.playing or monitor.canvas.skimming or (player and player.playbackState()==QMediaPlayer.PlaybackState.PlayingState):return
                else:
                    monitor.pause()
                    if player:player.pause()
                self.monitor_level=monitor.output.volume()
            for other in self.page.sound_pickers:other.stop()
            fmt=QAudioFormat()
            fmt.setChannelCount(2)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            fmt.setSampleRate(24000)
            device=QMediaDevices.defaultAudioOutput()
            if device.isNull():return
            if device.isFormatSupported(fmt):
                raw=audition(key)[0].tobytes()
            else:
                fmt.setSampleRate(48000)
                if not device.isFormatSupported(fmt):return
                pcm,_=sample(key)
                raw=np.rint(np.clip(pcm.T*32768,-32768,32767)).astype("<i2").tobytes()
            self.audio=QAudioSink(device,fmt,self.page)
            self.audio.setVolume(self.level*self.monitor_level)
            self.data=QBuffer(self.page)
            self.data.setData(raw)
            self.data.open(QIODevice.OpenModeFlag.ReadOnly)
            self.audio.start(self.data)
            self.hover=hover
            self.active=key
            self.duration_us=fmt.durationForBytes(len(raw))
            self.refresh()
            self.tick.start()
            self.finish.start(round(self.duration_us/1000)+26)
        except Exception as exc:
            self.stop()
            self.page.info.emit(str(exc))
