"""The recorder island. Geometry follows RecorderSetupSurface and RecorderIslandLayout."""
from __future__ import annotations

from math import ceil
from time import monotonic

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QLineEdit, QPlainTextEdit, QTextEdit, QWidget
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QTextLayout, QTextOption

from . import framing
from .geometry import clamp
from ui_fonts import ui_width
import ui_motion
from .paint import countdown_dial, font, glyph, ink, rounded_path, take_indicator, take_key
from .quality import QualityMeter
from .widgets import (
    Action, CENTER, DragGrip, LEFT, Level, Surface, TOOL, WA, WINDOW, animate, formatted_time,
    key_press, label, layout, measured_face as _measured_face, screen_for, set_name, within,
)

K = Qt.Key
MODES = ("display", "window", "region", "device", "camera")


def mode_titles(t):
    return (t("屏幕", "Screen"), t("窗口", "Window"), t("区域", "Area"),
            t("设备", "Device"), t("相机", "Camera"))


class ModeWheel(Action):
    def __init__(self, bar):
        self.bar = bar
        self.titles = mode_titles(bar.t)
        self.pos_f = self.target = self.start_pos = float(MODES.index(bar.shell.mode))
        self.travel = 0.
        # RecorderSetupSurface keeps all five labels in one ZStack. Use the
        # original en/zh face spans so a change in Windows fallback fonts
        # cannot move every other button in the recorder and its popovers.
        self.advances = {
            ("屏幕", "窗口", "区域", "设备", "相机"): (26,26,26,26,26),
            ("Screen", "Window", "Area", "Device", "Camera"): (45,51,29,43,49),
        }.get(self.titles)
        if self.advances is None:
            fm = QFontMetrics(font(13,600))
            self.advances = tuple(fm.horizontalAdvance(s) for s in self.titles)
        width = max(52, max(self.advances)+26) + 38
        super().__init__(bar.c, parent=bar.body, name="recorder.source",
                         width=width, height=40, size=13, weight=600,
                         tip=bar.t("上箭头选上一项，其他位置选下一项，也可滚动切换",
                                   "Up arrow for previous source, click or scroll to cycle"))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(bar.t("录制模式", "Recording mode"))
        self.setAccessibleDescription(self.titles[int(self.target)])
        self.anim = ui_motion.Motion(self,"standard",self._step)
        self.hover = ui_motion.Motion(self,"snappy",lambda _: self.update())
        self.clicked.connect(lambda: self.roll(1))

    def _step(self, value):
        self.pos_f = self.start_pos+(self.target-self.start_pos)*value
        self.update()

    def reset(self):
        self.anim.stop()
        self.pos_f = self.target = self.start_pos = MODES.index(self.bar.shell.mode)
        self.setAccessibleDescription(self.titles[int(self.target)])
        self.update()

    def roll(self, step):
        if not step or self.bar.shell.phase != "setup": return
        self.anim.stop()
        self.start_pos = self.pos_f
        self.target += step
        selected = int(self.target) % len(MODES)
        self.setAccessibleDescription(self.titles[selected])
        self.bar.shell.set_mode(MODES[selected])
        if self.c.reduced:
            self._step(1.)
        else:
            self.anim.play(start=0.)

    def enterEvent(self, event):
        super().enterEvent(event)
        if not self.c.reduced:
            self.hover.play(1.)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if not self.c.reduced:
            self.hover.play(0.)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.roll(-1 if ev.position().x() >= self.width()-28 and ev.position().y() < self.height()/2 else 1)
            ev.accept()
        else:
            ev.ignore()

    def wheelEvent(self, ev):
        if ev.phase() == Qt.ScrollPhase.ScrollBegin:
            self.travel = 0.
        self.travel += ev.pixelDelta().y()/26 if ev.pixelDelta().y() else ev.angleDelta().y()/120
        steps = int(self.travel)
        self.travel -= steps
        if steps:
            if ev.phase() != Qt.ScrollPhase.ScrollMomentum and self.bar.allows_activation():
                self.window().activateWindow()
            self.roll(-steps)
        ev.accept()

    def keyPressEvent(self, ev):
        key = ev.key()
        if key in (K.Key_Up, K.Key_Left, K.Key_Right, K.Key_Down):
            self.roll(-1 if key in (K.Key_Up, K.Key_Left) else 1)
            ev.accept()
        elif key in (K.Key_Return, K.Key_Enter, K.Key_Space):
            ev.ignore()
        else:
            super().keyPressEvent(ev)

    def draw(self, p):
        progress = float(self._hover) if self.c.reduced else self.hover.current
        if progress > 0:
            p.fillPath(rounded_path(QRectF(self.rect()),10),ink(self.c.accent,.10*progress))
        for i, title in enumerate(self.titles):
            delta = (i-self.pos_f+2.5) % 5 - 2.5
            if abs(delta) >= 1.: continue
            y = self.height()/2 + delta*30
            tw = self.advances[i]
            x = 10 + max(0, (self.width()-38-tw-26)/2)
            p.save()
            p.setClipRect(QRectF(5, 3, self.width()-34, 34))
            p.setOpacity(1-abs(delta))
            glyph(p, MODES[i], x+9, y, 18, self.c.accent)
            p.setPen(QColor(self.c.title))
            face = self.font()
            if QFontMetrics(face).horizontalAdvance(title) != tw:
                _measured_face(face, title, tw)
            p.setFont(face)
            p.drawText(QRectF(x+26, y-17, tw+2, 34), LEFT, title)
            p.restore()
        p.save()
        p.translate(self.width()-14,self.height()/2)
        if not self.c.reduced:
            p.scale(1.,1.+.1*progress)
        glyph(p, "arrows", 0, 0, 10, self.c.title if self._hover else self.c.secondary)
        p.restore()


class TakeKey(Action):
    def __init__(self, owner, stop=False, callback=None):
        self.stop = stop
        self.preview = False
        self.side = 36 if stop else 38
        super().__init__(owner.c, fn=callback or (owner.shell.stop if stop else owner.shell.begin),
                         name="recorder.stop" if stop else "recorder.start", parent=owner.body,
                         width=36 if stop else 44, height=36 if stop else 44, focus=True,
                         tip=owner.t("结束录制", "Stop recording") if stop else owner.t("开始录制", "Start recording"))
        self.recorder_feedback()

    def draw(self, p):
        cx, cy = self.width()/2, self.height()/2
        p.save()
        if self.stop and self.side != 36:
            p.translate(cx, cy)
            p.scale(self.side/36, self.side/36)
            p.translate(-cx, -cy)
        take_key(p,cx,cy,self.stop,self.preview,self._hover,self.c.dark,disabled=not self.isEnabled())
        p.restore()


class TrayButton(Action):
    """The native popover highlight is smaller than its 44 pt press target."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._fade = ui_motion.Motion(self,"snappy",lambda _:self.update(),1.)
        self._previous = None
        self.track_only = True
        self._presented = ui_motion.Motion(self,"snappy",lambda _:self.update())
        # RecorderPopoverButton has a 36 pt selection behind the glyph.
        # RecorderMenuButtonNSView owns the independent full hover target.
        self.recorder_hover("hoverOut",.065*1.6).recorder_feedback()

    def set_presented(self, visible):
        value = float(visible)
        self._presented.play(value,start=value if self.c.reduced or not self.isVisible() else None)

    def change(self,name,muted):
        if (name,muted)==(self.icon_name,self.muted):
            return
        if not self.c.reduced and self.isVisible():
            self._previous = (self.icon_name,self.isize,self.muted,self.color)
            self._fade.name = "snappy" if self.icon_name==name else "fade"
            self._fade.play(start=0.)
        self.icon_name,self.muted = name,muted

    def draw(self,p):
        if self._previous is None or self._fade.current==1.:
            return super().draw(p)
        self.draw_background(p)
        for amount,(name,size,muted,color) in (
            (1.-self._fade.current,self._previous),
            (self._fade.current,(self.icon_name,self.isize,self.muted,self.color))):
            p.save()
            p.setOpacity(p.opacity()*clamp(amount,0.,1.))
            glyph(p,name,self.width()/2,self.height()/2,size,
                  color or (self.c.mark if muted else self.c.title),muted)
            p.restore()

    def draw_background(self, p):
        if self.icon_name == "mirror" and self.active:
            rect = QRectF(0,0,32,32)
            rect.moveCenter(QPointF(self.width()/2,self.height()/2))
            p.fillPath(rounded_path(rect,8),QColor(self.c.wash))
        selected = clamp(self._presented.current,0.,1.)
        if selected:
            rect = QRectF(0,0,min(36,self.width()),min(36,self.height()))
            rect.moveCenter(QPointF(self.width()/2,self.height()/2))
            p.fillPath(rounded_path(rect,10),ink(self.c.title,.08*selected))


class _KeyboardIndicator(QWidget):
    """Display recorder state only. No key events or stored input are read here."""
    def __init__(self, bar):
        super().__init__(bar.body)
        self.c = bar.c
        self.setFixedSize(22,22)
        self.setAccessibleName(bar.t("记录键盘提示", "Capture Keyboard Activity"))
        self.setObjectName("recorder.recording.keyboard")
        self.setAccessibleIdentifier("recorder.recording.keyboard")
        self.status = ""
        self._light = ui_motion.Motion(self,"hover",lambda _:self.update())

    def sync(self,recorder):
        # RecordingKeyboardSignal.update(at:recorded:) keeps the light on for 560 ms.
        status = getattr(recorder,"keyboard_status","")
        last = getattr(recorder,"keyboard_last_activity",0.)
        if status not in ("secure","monitor","focus"):
            status = "lit" if last>0 and 0<=monotonic()-last<.56 and recorder.state=="recording" else "idle"
        if self.status == status: return
        self.status = status
        lit = float(status=="lit")
        if self._light.end != lit:
            self._light.play(lit,start=lit if self.c.reduced else None)
        t = self.c.t
        if status=="secure":
            explanation = t("安全输入期间暂停记录键盘提示","Keyboard hints pause during secure input.")
        elif status=="monitor":
            explanation = t("按键记录未启动，本次录屏仍会继续。","Keyboard hints did not start. Recording will continue.")
        elif status=="focus":
            explanation = t("未能确认当前输入框可编辑，已跳过本次按键。","Could not confirm an editable field. This key was skipped.")
        else:
            explanation = t("键盘变蓝表示已记录。盾牌表示安全输入已暂停记录。",
                            "Blue indicates a keyboard hint. A shield indicates secure input.")
        self.setToolTip(explanation)
        self.setAccessibleDescription(t("正在输入","Typing") if status=="lit" else
                                      t("等待输入","Waiting for input") if status=="idle" else explanation)
        self.update()

    def paintEvent(self, ev):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            lit = clamp(self._light.current,0.,1.)
            if lit:
                wash = QColor(self.c.wash)
                wash.setAlphaF(wash.alphaF()*lit)
                p.fillPath(rounded_path(QRectF(self.rect()),8),wash)
            icon = "shield" if self.status=="secure" else "warning" if self.status in ("focus","monitor") else "keyboard"
            off = QColor(self.c.signal if self.status=="monitor" else self.c.secondary)
            on = QColor(self.c.focus)
            color = QColor.fromRgbF(*(a+(b-a)*lit for a,b in zip(off.getRgbF(),on.getRgbF())))
            glyph(p,icon,11,11,16,color)


class _Pause(Action):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._paused = ui_motion.Motion(self,"snappy",lambda _:self.update())

    def set_paused(self,paused):
        self.icon_name = "play" if paused else "pause"
        if self._paused.end != float(paused):
            self._paused.play(float(paused),start=float(paused) if self.c.reduced else None)

    def draw(self,p):
        frac = self._paused.current
        if frac in (0.,1.):
            return super().draw(p)
        self.draw_background(p)
        for symbol,progress in (("pause",1.-frac),("play",frac)):
            if progress<=0: continue
            p.save()
            p.translate(self.width()/2,self.height()/2)
            scale = .86+.14*progress
            p.scale(scale,scale)
            p.setOpacity(p.opacity()*min(1.,progress))
            glyph(p,symbol,0,0,self.isize,self.c.title)
            p.restore()


class Clock(Action):
    def __init__(self, bar):
        self.bar = bar
        self.seconds = 0
        self.paused = False
        self.state_since = monotonic()
        super().__init__(bar.c, fn=bar.toggle_compact, parent=bar.body,
                         name="recorder.recording.clock", width=90, height=36,
                         tip=bar.t("收起录制条", "Collapse recorder"))

    def draw(self, p):
        self.draw_background(p)
        expansion = clamp((self.width()-70)/20,0.,1.)
        h = self.height()
        side, gap = 14+4*expansion,5+4*expansion
        text = formatted_time(self.seconds)
        face = font(13+2*expansion,600)
        # RecorderViews.recordingStatus uses monospacedDigit. Otherwise a
        # change from 11 to 12 stretches the counter at runtime.
        face.setFeature(QFont.Tag.fromString("tnum"),1)
        target = self.width()-side-gap if len(text)>5 else 37+7*expansion
        advance = QFontMetrics(face).horizontalAdvance(text)
        face.setStretch(max(72,min(125,round(100*target/max(1,advance)))))
        left = (self.width()-side-gap-target)//2
        take_indicator(p,left+side/2,h/2,"paused" if self.paused else "live",
                       self.c.dark,self.c.reduced,monotonic()-self.state_since,side)
        p.setFont(face)
        p.setPen(QColor(self.c.secondary if self.paused else self.c.title))
        p.drawText(QRectF(left+side+gap,0,target+1,h),CENTER,text)


class CountValue(Action):
    def __init__(self, owner):
        self.number = 3
        self.initial = 3
        self.elapsed = 0.
        super().__init__(owner.c, fn=owner.shell.skip_countdown, parent=owner.body,
                         name="recorder.countdown.skip", width=36, height=36,
                         tip=owner.t("跳过倒计时", "Skip countdown"))

    def set_remaining(self, remain, initial=None):
        if initial is not None:
            self.initial = max(1, initial)
        self.number = ceil(remain)
        self.elapsed = max(0., self.initial-remain)
        self.setAccessibleName(self.c.t("%lld 秒后开始录制", "Recording starts in %lld seconds").replace("%lld", str(self.number)))
        self.update()

    def draw(self, p):
        countdown_dial(p,self.width()/2,self.height()/2,self.number,
                       self.c.dark,self.c.reduced,self.elapsed,self.initial)


class Shortcut(Surface):
    readable_at_rest = True

    def __init__(self, shell, bar):
        self.owner = bar
        super().__init__(shell, 110, 36, radius=13, parent=bar)
        self.setObjectName("recorder.shortcut")
        self.setAccessibleIdentifier("recorder.editorShortcut")
        self.library = Action(self.c, self.t("项目库", "Project Library"), "line:projects", shell.show_library,
                              parent=self.body, name="recorder.library", size=12, height=36, isize=15, gap=6)
        self.library.icon_color = self.c.focus
        self.library.recorder_feedback()
        self.separator = QWidget(self.body)
        self.separator.setStyleSheet(f"background:{self.c.divider}")
        self.action = Action(self.c, "", "", shell.shortcut, parent=self.body,
                             name="recorder.resume", size=12, height=36, isize=15, gap=6)
        self.action.recorder_feedback()
        self.update_title()

    def update_title(self):
        t = self.t
        recent = self.shell.recents()
        if self.shell.editor_open:
            text, mark = t("隐藏录制条", "Hide recorder"), "down"
        elif recent:
            text, mark = t("继续剪辑", "Resume editing"), "edit"
        else:
            text, mark = t("打开项目…", "Open project…"), "folder"
        self.action.icon_name = mark
        self.action.icon_color = self.c.focus
        self.action.setText(text)
        self.action.setAccessibleName(text)
        if recent and not self.shell.editor_open:
            from .welcome import project_title
            self.action.setToolTip(project_title(recent[0]))
        else:
            self.action.setToolTip(text)
        width = self.action.fontMetrics().horizontalAdvance(text)+46
        first = self.library.fontMetrics().horizontalAdvance(self.library.text())+46
        self.card_size(first+1+width, 36)
        self.library.setGeometry(0, 0, first, 36)
        self.separator.setGeometry(first, 10, 1, 16)
        self.action.setGeometry(first+1, 0, width, 36)
        self.action.update()
        self.follow()

    def follow(self):
        self.dock(self.owner.card(), 10, False, 8)

    def closeEvent(self, ev):
        ev.ignore()
        self.owner.close()

    def keyPressEvent(self, ev):
        self.owner.keyPressEvent(ev)


class RecorderBar(Surface):
    readable_at_rest = True

    def __init__(self, shell):
        super().__init__(shell, 358, 56, title=shell.t("DogSC 录制条", "DogSC recorder"))
        self.stroke_card = False
        self.setObjectName("recorder.bar")
        self.setAccessibleIdentifier("cn.laogou.dogsc.main-window")
        self.setAccessibleName(self.windowTitle())
        self.compact = False
        self.status = "setup"
        self.guide = None
        self.focus_target = None
        self._warn_text = ""
        self._meter = self.write_warning = None
        self._health_next = 0.
        self._last_setup = QPoint()
        self.grip = DragGrip(self)
        self.wheel = ModeWheel(self)
        self.ready = TakeKey(self)
        self.inputs = []
        for i, (mark, name) in enumerate((("mic", "microphone"), ("camera", "camera"),
                                         ("speaker", "system-audio"), ("dots", "destination"))):
            btn = TrayButton(self.c, "", mark, lambda index=i: self.shell.input_menu(index),
                         parent=self.body, name="recorder."+name, width=44, height=44,
                         isize=15 if i == 3 else 16, radius=10)
            self.inputs.append(btn)
        self.clock = Clock(self)
        self.keyboard = _KeyboardIndicator(self)
        self._keys = False
        self._mic_warning = ""
        self.level = Level(self.c, self.body)
        self.note = Action(self.c, icon="memo", fn=self.shell.toggle_memo, parent=self.body, width=36,
                           height=36, name="recorder.memo", tip=self.t("提词器", "Teleprompter"))
        self.note.kind = "quiet"
        self.note.setAccessibleName(self.t("打开提词器", "Open Teleprompter"))
        self.pause = _Pause(self.c, icon="pause", fn=self.shell.toggle_pause, parent=self.body,
                            name="recorder.pause", height=36, width=36, isize=14,
                            tip=self.t("暂停录制", "Pause recording"))
        self.more = TrayButton(self.c, icon="dots", fn=self.shell.live_menu, parent=self.body,
                           name="recorder.more", height=36, width=32, isize=15,
                           tip=self.t("更多录制操作", "More controls"))
        self.more.color = self.c.secondary
        self.warn = TrayButton(self.c, icon="exclamationmark.triangle.fill", fn=self._warnings,
                               parent=self.body, name="recorder.warning", height=28, width=24,
                               isize=12, kind="danger")
        self.end = TakeKey(self, True)
        self.countdown = CountValue(self)
        self.cancel = Action(self.c, icon="close", fn=shell.cancel_countdown, parent=self.body,
                             width=30, height=30, name="recorder.countdown.cancel", isize=14, kind="close", radius=15,
                             tip=self.t("取消倒计时", "Cancel countdown"))
        self._all = ([self.wheel, self.ready, self.grip, *self.inputs, self.clock, self.keyboard, self.level, self.note,
                      self.pause, self.more, self.warn, self.end, self.countdown, self.cancel])
        for control in (self.clock,self.pause,self.warn,self.countdown,self.cancel):
            control.recorder_feedback()
        self.shortcut = Shortcut(shell, self)
        self.moved.connect(self._moved)
        self._pending = ""
        self._spinner = QTimer(self,interval=25)
        self._spinner.timeout.connect(self._spin)
        self._entrance = ui_motion.Motion(self,"barArrival",self._arriving,1.)
        self._entrance.finished.connect(lambda:self.body.setGraphicsEffect(None))
        self._shape_start = self._shape_end = None
        self._anim = animate(self, 225, self._morph)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.finished.connect(self._finish_morph)
        self._arrange_setup()

    def _moved(self):
        if self.status == "setup":
            self.shortcut.follow()
            if self.guide:
                self.guide.follow()
        self.shell.bar_moved()

    def restore_position(self):
        pos = self.shell.prefs.get("position")
        if isinstance(pos, QPoint):
            work = screen_for(pos).availableGeometry()
            self.place(within(pos.x(), pos.y(), self.body.width(), self.body.height(), work, 0))
        else:
            self.center()
        self._last_setup = self.card().topLeft()

    def remember_position(self):
        if self.status == "setup" and self.isVisible():
            self._last_setup = self.card().topLeft()
            self.shell.prefs.set("position", self._last_setup)

    def drag_end(self, ev):
        super().drag_end(ev)
        self.remember_position()

    def _arrange_setup(self):
        x = self.wheel.width() + 14
        self.card_size(x+254, 56)
        self.wheel.move(8, 8)
        for i, btn in enumerate(self.inputs):
            btn.move(x+i*44, 6)
        self.ready.move(x+184, 6)
        self.grip.setGeometry(x+228, 8, 22, 40)
        self._only(self.wheel, *self.inputs, self.ready, self.grip)
        self.refresh()

    def _only(self, *controls):
        for w in self._all:
            w.setVisible(w in controls)

    def _arriving(self,amount):
        if effect:=self.body.graphicsEffect():
            effect.setOpacity(amount)
        self.update()

    def _arrive(self):
        self._entrance.stop()
        if not self.c.reduced and not ui_motion.reduced():
            self.body.setGraphicsEffect(QGraphicsOpacityEffect(self.body))
            self._entrance.play(start=.60)
        else:
            self._entrance.play(start=1.)

    def setup(self, position=None):
        # A standalone bar is the application's taskbar window. Inside the
        # editor it remains an owned tool, without a second taskbar entry.
        flags = TOOL if self.shell.editor_open else (
            WINDOW | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowMinimizeButtonHint
        )
        if self.windowType() != (flags & Qt.WindowType.WindowType_Mask):
            self.setWindowFlags(flags | Qt.WindowType.NoDropShadowWindowHint)
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self._reset_monitor()
        self._anim.stop()
        self.status = "setup"
        self.body.setAccessibleIdentifier("recorder.phase.setup")
        self.compact = self._keys = False
        self._shape_start = None
        self._warn_text = self._mic_warning = ""
        self._arrange_setup()
        self.wheel.reset()
        if position is not None:
            self.place(position)
        else:
            self.restore_position()
        self.shortcut.update_title()
        self._arrive()
        self.update()

    def refresh(self):
        t, prefs = self.t, self.shell.prefs
        # Programmatic source changes don't pass through ModeWheel.roll().
        # Leave a wheel-initiated animation intact, including wraparound.
        if MODES[int(self.wheel.target) % len(MODES)] != self.shell.mode:
            self.wheel.reset()
        studio = self.shell.mode == "camera"
        device = self.shell.mode == "device"
        self.ready.preview = studio
        set_name(self.ready, "recorder.start",
                 t("打开相机预览", "Open camera preview") if studio else t("开始录制", "Start recording"))
        source = "area" if self.shell.mode == "region" else self.shell.mode
        self.ready.setAccessibleIdentifier("recorder.capture-source." + source)
        self.ready.update()
        details = [("mic", t("麦克风", "Microphone"), prefs.get("microphone")),
                   ("camera", t("摄像头", "Camera"), prefs.get("camera")),
                   ("speaker", t("设备声音", "Device audio") if device else
                    t("系统声音", "System audio"), prefs.get("system_audio")),
                   ("dots", t("录制设置", "Recording settings"), True)]
        if studio:
            details[1] = ("mirror", t("镜像", "Mirror"), prefs.get("mirror"))
            details[2] = ("beauty", t("美颜", "Beauty"), max(prefs.get("beauty"), prefs.get("whitening")) > 0)
        for b, (name, title, on) in zip(self.inputs, details):
            identifier = {"mic":"microphone","camera":"camera","beauty":"camera-beauty",
                          "speaker":"system-audio","dots":"destination"}.get(name)
            b.setAccessibleIdentifier("recorder.config." + identifier if identifier else "")
            b.change(name,name in ("mic","camera","speaker") and not on)
            b.isize = 17 if name in ("mirror","beauty") else 15 if name == "dots" else 16
            b.active = name=="mirror" and on
            b.color = (self.c.secondary if name == "dots" else self.c.focus if b.active else
                       self.c.accent if on and name=="beauty" else None)
            b.setToolTip(title if name == "dots" else title + " · " + (t("开启", "On") if on else t("关闭", "Off")))
            b.setAccessibleName(title)
            b.setAccessibleDescription(b.toolTip())
            b.update()
        self.wheel.update()

    @staticmethod
    def _clock_offset(width,height):
        # RecorderIslandLayout.clockOffset keeps the clock under the pointer.
        return framing.island(width,height)[2]

    def _destination(self,w,h):
        old = QRect(self._shape_end) if self._shape_start is not None else self.card()
        shift = self._clock_offset(w,h)-self._clock_offset(old.width(),old.height())
        return within(old.x()+(old.width()-w)/2+shift, old.y()+(old.height()-h)/2,
                      w,h,screen_for(old.center()).availableGeometry(),0)

    def _resize_around_center(self, w, h):
        pos = self._destination(w,h)
        self._shape_start = None
        self.card_size(w,h)
        self.place(pos)

    def pending(self, text):
        self._reset_monitor()
        self._anim.stop()
        self.status = "pending"
        self.shortcut.hide()
        self._pending = text
        self._pending_since = monotonic()
        self._finalizing = self.shell.phase in ("stopping","review") or any(
            text == self.t(zh,en) for zh,en in (("正在结束所有录制轨道…","Finalizing Recording Tracks…"),
                                                 ("正在保存项目…","Saving Project…")))
        self.body.setAccessibleIdentifier("recorder.phase.finishing" if self._finalizing else "recorder.phase.preparing")
        self._only()
        # RecorderPhaseProgressView: 20 + 18 + 10 points before the text and
        # 20 after it. Keep the measured advance separate from layout rounding.
        native = {"正在检查设备与权限…":128, "正在结束所有录制轨道…":141, "正在保存项目…":89,
                  "Checking Devices and Permissions…":228,
                  "Finalizing Recording Tracks…":181, "Saving Project…":101}.get(text)
        # RecorderPhaseProgressView uses .appUI(13, .medium). The enclosing
        # view rounds up to integral points, including the ellipsis bearing.
        face = font(13,500)
        if native:
            _measured_face(face,text,native-(.5 if text[0].isascii() else 1.))
        self._status_face = face
        self._resize_around_center((native or ui_width(self._status_face,text))+68,44)
        self._arrive()
        if not self.c.reduced:
            self._spinner.start()
        self.update()

    def _spin(self):
        if self.status!="pending" or not self.isVisible() or self.c.reduced:
            self._spinner.stop()
        else:
            self.update(self.pad+17,self.pad+10,24,24)

    def count(self, remain):
        if self.status != "countdown":
            self._anim.stop()
            self.status = "countdown"
            self.body.setAccessibleIdentifier("recorder.phase.preparing")
            self.shortcut.hide()
            self._only(self.cancel, self.countdown, self.grip)
            self._count_title = self.t("即将开始", "Starting soon")
            self._count_skip = self.t("按 Enter 跳过倒计时", "Enter to skip countdown")
            self._title_face = _measured_face(font(13,600),self._count_title,
                                               87 if self._count_title=="Starting Soon" else None)
            self._skip_face = _measured_face(font(11,400),self._count_skip,
                                              73 if self._count_skip=="Enter to skip" else None)
            span = max(122, QFontMetrics(self._skip_face).horizontalAdvance(self._count_skip)+22)
            self._resize_around_center(span+102, 48)
            self.cancel.move(10, 9)
            self.countdown.move(self.body.width()-62, 6)
            self.grip.setGeometry(self.body.width()-26, 4, 22, 40)
            self.countdown.initial = max(1, ceil(remain))
            self._arrive()
            self.update()
        self.countdown.set_remaining(remain)

    def _measure_live(self):
        return framing.island(self.body.width(),self.body.height(),compact=self.compact,
                              warning=bool(self._warn_text),keyboard=self._keys)[:2]

    def _arrange_live(self):
        width, h = self.body.width(), self.body.height()
        f = framing.island(width,h,keyboard=self._keys)[3]
        side = round(28+f*8)
        self.end.side = side
        self.end.setFixedSize(side, side)
        self.end.move(width-22-round(4+2*f)-side, (h-side)//2)
        self.grip.setGeometry(self.end.x()+side, 1, 22, h-2)
        w = round(70+20*f)
        self.clock.setFixedSize(w, round(30+6*f))
        self.clock.move(round(4+4*f), (h-self.clock.height())//2)
        x = self.clock.x()+w
        controls = [self.end, self.grip, self.clock]
        if self._keys:
            self.keyboard.move(x,(h-22)//2)
            controls.append(self.keyboard)
            x += 22
        self.pause.view_opacity = max(0,min(1,(.34-f)*4 if f<.34 else (f-.58)*5))
        self.note.view_opacity = self.level.view_opacity = max(0,min(1,(f-.34)*4))
        self.more.view_opacity = max(0,min(1,(f-.88)*9))
        if f < .34:
            self.pause.setFixedSize(30, 30)
            self.pause.move(x, (h-30)//2)
            controls.append(self.pause)
        else:
            self.level.setGeometry(x, (h-28)//2, 28, 28)
            controls.append(self.level)
            x += 28
            if self._warn_text:
                self.warn.move(x, (h-self.warn.height())//2)
                x += 24
                controls.append(self.warn)
            self.note.move(x, (h-36)//2)
            controls.append(self.note)
            x += 36
            if f > .58:
                self.pause.setFixedSize(36, 36)
                self.pause.move(x, (h-36)//2)
                controls.append(self.pause)
                x += 36
            if f > .88:
                self.more.move(x, (h-36)//2)
                controls.append(self.more)
        self._only(*controls)
        self.update()

    def _reset_monitor(self):
        if self._meter:
            self._meter.close()
        self._meter = self.write_warning = None

    def _measure_writer(self, recorder, paused):
        # ScreenRecorder.liveMeasurement publishes once a second. Consume
        # pause transitions too, even if the sample cadence hasn't elapsed.
        now = monotonic()
        if now < self._health_next and paused == self.clock.paused:
            return
        if now >= self._health_next:
            self._health_next = now + 1.
        observation = getattr(recorder, "live_measurement", None)
        if observation is None:
            self._reset_monitor()
            return
        if self._meter is None:
            self._meter = QualityMeter(recorder.config.fps, self.c.language)
        self.write_warning = self._meter.sample(*observation, paused=paused)

    def live(self):
        self._reset_monitor()
        self._anim.stop()
        self.status = "live"
        self.body.setAccessibleIdentifier("recorder.phase.recording")
        self.shortcut.hide()
        self.compact = False
        self._keys = bool(getattr(getattr(self.shell.recorder,"config",None),"keyboard",False))
        self._warn_text = self._mic_warning = ""
        self.level.set_warning("")
        self.clock.seconds = 0
        self.clock.paused = False
        self.clock.state_since = monotonic()
        self._health_next = self.clock.state_since + 1.
        self._resize_around_center(*self._measure_live())
        self._arrange_live()
        self.refresh_live()
        self._arrive()

    def refresh_live(self):
        recorder, t = self.shell.recorder, self.t
        if not recorder: return
        if self._keys: self.keyboard.sync(recorder)
        self.clock.seconds = recorder.elapsed
        paused = recorder.state == "paused"
        self._measure_writer(recorder, paused)
        if paused != self.clock.paused:
            self.clock.state_since = monotonic()
            self.clock.paused = paused
        self.clock.update()
        self.pause.set_paused(self.clock.paused)
        self.pause.setEnabled(self.shell.phase in ("recording", "paused"))
        set_name(self.pause, "recorder.pause", t("继续录制", "Resume recording")
                 if self.clock.paused else t("暂停录制", "Pause recording"))
        self.pause.update()
        self.level.value(0 if self.clock.paused else getattr(recorder, "mic_level", 0),
                         self.shell.live_microphone())
        warnings = [str(i) for i in getattr(recorder,"warnings",())]
        mic_warning = next((s for s in warnings if s.startswith("麦克风录制异常。")),"")
        notice = self.write_warning
        warning = "\n".join(s for s in warnings if s!=mic_warning)
        if notice:
            warning = "\n".join(filter(None, (notice.help, warning)))
        if self._warn_text != warning or self._mic_warning != mic_warning:
            self._warn_text, self._mic_warning = warning, mic_warning
            self.level.set_warning(mic_warning)
            self.warn.setToolTip(warning)
            self.warn.setAccessibleName(notice.title if notice else warning)
            self.warn.setAccessibleDescription(warning if notice else "")
            self.compact = False
            self._anim.stop()
            self._resize_around_center(*self._measure_live())
            self._arrange_live()
            popup = self.shell.popup
            if popup and popup.anchor is self.warn:
                if notice:
                    popup.rebuild()
                else:
                    self.shell.close_menu()
        state = t("已暂停","Paused") if paused else t("录制中","Recording")
        hint = (state if warning or mic_warning else
                t("展开录制条","Expand recorder") if self.compact else t("收起录制条","Collapse recorder"))
        self.clock.setAccessibleName(state)
        self.clock.setToolTip(hint)
        self.clock.setAccessibleDescription(hint)

    def _warnings(self):
        if self.write_warning:
            self.shell.open_menu("recording-quality", self.warn)
        elif self._warn_text:
            self.shell.message(self.t("录制提示", "Recording notice"), self._warn_text)

    def toggle_compact(self):
        if self.status != "live" or self._warn_text or self._mic_warning:
            return
        self.shell.close_menu()
        if self.status != "live":
            return
        self.compact = not self.compact
        hint = self.t("展开录制条", "Expand recorder") if self.compact else self.t("收起录制条", "Collapse recorder")
        self.clock.setToolTip(hint)
        self.clock.setAccessibleDescription(hint)
        self._anim.stop()
        w, h = self._measure_live()
        rect = self.card()
        pos = self._destination(w,h)
        self._shape_start = QRect(rect)
        self._shape_end = QRect(pos.x(), pos.y(), w, h)
        if self.c.reduced:
            self._finish_morph()
        else:
            self._anim.start()

    def _morph(self, f):
        if self.status != "live" or not self._shape_start:
            return
        frame = ui_motion.island_rect(self._shape_start,self._shape_end,f)
        self.card_size(frame.width(),frame.height())
        self.place(frame.topLeft())
        self._arrange_live()

    def _finish_morph(self):
        self._morph(1.)
        self._shape_start = None

    def keyPressEvent(self, ev):
        sh = self.shell
        if (not self.isVisible() or sh.studio or (sh.selector and not sh.selector.highlight)
                or any(w and w.isVisible() for w in (sh.popup,sh.dialog,sh.settings_dialog))
                or QApplication.activeModalWidget() or QApplication.activePopupWidget()
                or isinstance(self.focusWidget(), (QLineEdit, QPlainTextEdit, QTextEdit))):
            return super().keyPressEvent(ev)
        if ev.modifiers() == Qt.KeyboardModifier.ControlModifier:
            if key_press(ev,K.Key_O) and self.status == "setup":
                sh.open_choice(None)
                return
            if key_press(ev,K.Key_0) and self.status == "setup":
                sh.show_first_guide()
                return
            if key_press(ev,K.Key_Comma) and self.status in ("setup","live"):
                sh.show_settings()
                return
        if ev.modifiers() not in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            super().keyPressEvent(ev)
            return
        if self.guide and self.guide.isVisible() and self.guide.handle(ev): return
        if key_press(ev, K.Key_Return, K.Key_Enter, K.Key_Space):
            if self.status == "setup": sh.begin()
            elif self.status == "countdown" and ev.key() != K.Key_Space: sh.skip_countdown()
            elif self.status == "live":
                if ev.key() == K.Key_Space: sh.toggle_pause()
                else: sh.stop()
            ev.accept()
        elif key_press(ev, K.Key_Escape):
            if self.status == "countdown": sh.cancel_countdown()
            elif self.status == "setup" and sh.editor_open: sh.hide_bar()
            ev.accept()
        elif self.status == "setup" and ev.key() in (K.Key_Left, K.Key_Right, K.Key_Down, K.Key_Up):
            self.wheel.roll(-1 if ev.key() in (K.Key_Left, K.Key_Up) else 1)
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        ev.ignore()
        if self.status == "setup" and self.shell.editor_open: self.shell.hide_bar()
        elif self.status == "setup": self.shell.show_home()
        elif self.status == "countdown": self.shell.cancel_countdown()
        elif self.status == "live": self.shell.stop()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self.pad, self.pad)
        p.setOpacity(self._entrance.current)
        if self.status == "setup":
            p.fillRect(QRectF(self.wheel.width()+13, 18, 1, 20), ink(self.c.title, .10))
            if self.guide and self.guide.isVisible():
                self.guide.draw_ring(p)
        elif self.status == "pending":
            take_indicator(p,29,22,"finishing" if self._finalizing else "preparing",
                           self.c.dark,self.c.reduced,monotonic()-self._pending_since)
            p.setFont(self._status_face)
            p.setPen(QColor(self.c.title))
            p.drawText(QRectF(48,0,self.body.width()-60,44),LEFT,self._pending)
        elif self.status == "countdown":
            p.setPen(QColor(self.c.title))
            p.setFont(self._title_face)
            p.drawText(QRectF(52, 7, self.body.width()-112, 18), LEFT, self._count_title)
            p.setFont(self._skip_face)
            p.setPen(QColor(self.c.secondary))
            skip_y = 23 if self.c.language=="en" else 24
            p.drawText(QRectF(52, skip_y, self.body.width()-112, 18), LEFT, self._count_skip)
        p.end()


class Guide(Surface):
    """The hint is a separate window so the highlighted bar remains fully usable."""
    readable_at_rest = True

    def __init__(self, shell, bar):
        from .tour import TourCard
        super().__init__(shell, 302, 151, parent=bar, radius=16)
        self.stroke_card = False
        self.bg = self.c.raised
        self.setObjectName("recorder.guide")
        self.owner = bar
        self.delay = QTimer(self, singleShot=True, interval=350)
        self.delay.setTimerType(Qt.TimerType.PreciseTimer)
        self.delay.timeout.connect(self.reveal)
        self.entrance = ui_motion.Motion(self,"tourStart",self._arrive)
        self.change = ui_motion.Motion(self,"tourStep",self.setWindowOpacity)
        self.glide = ui_motion.Motion(self,"tourGlide",self._glide)
        self.ring = self.destination = None
        self.ring_alpha = 0.
        self._appeared = False
        self.page = 0
        self.content = TourCard(self.c,self.t,lambda:self.step(-1),lambda:self.step(1),
                                self.finish,parent=self.body,recorder=True)
        self.title,self.main = self.content.title,self.content.main
        self.next,self.previous = self.content.next,self.content.previous
        self.step(0)

    def reveal(self):
        if (self.delay.isActive() or self.owner.guide is not self or self.shell.phase != "setup"
                or not self.owner.isVisible() or self.shell.popup):
            return
        self.follow()
        if not self._appeared:
            self._appeared = True
            if not self.c.reduced:
                self.entrance.play(1.,start=0.)
            else:
                self._arrive(1.)
        self.present(False)
        self.owner.update()

    def _arrive(self, value):
        self.ring_alpha = value
        self.setWindowOpacity(value)
        self.owner.update()

    def draw_ring(self, painter):
        alpha = self.edge_opacity * self.ring_alpha
        painter.strokePath(self.ring, QPen(ink(self.c.accent,alpha),self.edge_width))

    def _glide(self, value):
        from .tour import glide_path
        self.ring = glide_path(self.origin,self.destination,value)
        self.owner.update()

    def _focus(self, changed):
        from .tour import recorder_outline
        target = framing.focus(self.owner.body.rect(), self.target())
        path,self.edge_width,self.edge_opacity = recorder_outline(self.owner.wheel.width(),self.page,target)
        self.glide.stop()
        self.destination = path
        if changed and self.isVisible() and not self.c.reduced:
            self.entrance.stop()
            self.ring_alpha = 1.
            self.origin = self.ring
            self.glide.play(1.,start=0.)
            self.change.play(1.,start=0.)
        else:
            self.ring = path

    def step(self, count):
        previous = self.page
        self.page = max(0, self.page+count)
        if self.page >= 3:
            self.finish()
            return
        t = self.t
        messages = [
            (t("先选录制范围", "Choose what to record"),
             t("点按或滚动切换模式。选「窗口」或「区域」时，点蓝色录制键再选择范围。拖动右侧手柄可移动录制条。",
               "Click or scroll to switch modes. In Window or Area mode, click the blue record button "
               "to select what to capture. Drag the right handle to move the bar.")),
            (t("选好声音和镜头", "Check audio and camera"),
             t("点麦克风查看音量。旁边可调摄像头和声音。切到「相机」模式，后两项改为镜像和美颜。",
               "Check mic levels on the left. Next are camera and audio, or Mirror and Beauty in Camera mode.")),
            (t("准备好就开始", "Start when ready"),
             t("在「···」里调整倒计时、画质和保存位置。点蓝色圆键开始录制。「相机」模式先点箭头预览，再录制。",
               "Use ··· for countdown, quality and folder. Click Record. In Camera mode, click the arrow to preview first.")),
        ]
        self.content.set_step(self.page, len(messages), *messages[self.page])
        height = max(138,self.content.height())
        self.card_size(self.content.width(),height)
        self.content.move(0,(height-self.content.height())//2)
        self._focus(previous != self.page)
        self.owner.update()
        self.follow()

    def target(self):
        bar = self.owner
        if self.page == 0:
            return bar.wheel.geometry()
        if self.page == 1:
            return bar.inputs[0].geometry().united(bar.inputs[2].geometry())
        return bar.inputs[3].geometry()

    def follow(self):
        area = self.owner.card()
        target = self.target().translated(area.topLeft())
        visible = screen_for(target.center()).availableGeometry().adjusted(12,12,-12,-12)
        if self.owner.shortcut.isVisible():
            area = area.united(self.owner.shortcut.card())
        box = framing.place("tour",visible,target,area,self.body.size())
        self.place(box.topLeft().toPoint())

    def finish(self):
        self.delay.stop()
        self.entrance.stop()
        self.change.stop()
        self.glide.stop()
        self.shell.settings.setValue("onboarding.tour.recorder.completed",True)
        self.owner.guide = None
        self.hide()
        self.owner.update()
        self.deleteLater()

    def handle(self, ev):
        if (ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier |
                              Qt.KeyboardModifier.MetaModifier | Qt.KeyboardModifier.ShiftModifier)):
            return False
        if ev.key() not in (K.Key_Return,K.Key_Enter,K.Key_Left,K.Key_Right,K.Key_Escape):
            return False
        if ev.isAutoRepeat():
            return True
        if ev.key() in (K.Key_Return, K.Key_Enter, K.Key_Right):
            self.step(1)
        elif ev.key() == K.Key_Escape:
            self.finish()
        else:
            self.step(-1)
        return True

    def keyPressEvent(self, ev):
        if not self.handle(ev): super().keyPressEvent(ev)
