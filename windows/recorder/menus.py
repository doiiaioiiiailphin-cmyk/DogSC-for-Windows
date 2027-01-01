"""Input, save, file quality and live-recording popovers."""
from __future__ import annotations

from math import gcd

from PySide6.QtCore import QPoint, QPointF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QLabel, QLineEdit, QScrollArea, QWidget,
)

from studio.popover import EditorPopover
import ui_motion
from .paint import font, quit_label
from .state import CAMERA_KEYS
from .studio import VideoCanvas
from .widgets import (
    Action, AppearanceToggle, Level, POPUP, Segments, Surface, Switch, divider, global_rect, key_press,
    clear_layout, device_inventory_changed, editor_slider, label, layout, set_name, screen_for, text_line,
)

K = Qt.Key


def codec_options():
    return (("hevc", "HEVC"), ("h264", "H.264"), ("prores", "ProRes"))


def resolution_options(t):
    return (("native", t("原始分辨率", "Native")), ("4k", t("最高 4K", "Up to 4K")),
            ("1080p", t("最高 1080p", "Up to 1080p")))


def camera_label(w,h):
    # CameraCaptureResolution.resolutionLabel preserves the order of an
    # unfamiliar live format. A quality choice uses the longer edge first.
    return {(3840,2160):"4K",(4096,2160):"DCI 4K",(2560,1440):"1440p",
            (1920,1080):"1080p",(1280,720):"720p"}.get((max(w,h),min(w,h)),f"{w}×{h}")


def camera_ratio(w,h):
    common = gcd(w,h) or 1
    return f"{w//common}:{h//common}"


def camera_options(t,formats):
    options = [("auto",t("自动","Auto"))]
    for w,h in formats:
        options.append((CAMERA_KEYS.get((w,h),f"{w}x{h}"),camera_label(w,h)))
    return options


class CameraResolutionChoices(QWidget):
    """CameraStudio.swift uses the same live choices in both preview menus."""
    def __init__(self,shell):
        super().__init__()
        self.shell = shell
        self.column = layout(self)
        self.device_id = self.formats = None
        self.rows = {}
        self.tick()

    def tick(self):
        prefs = self.shell.prefs
        source = self.shell.video_preview.source
        key = prefs.get("camera_id")
        formats = getattr(source,"available_resolutions",())
        # Keep a stable list during a pending format switch on the same device.
        if self.device_id==key and (formats==self.formats or
                (not formats and source and not self.shell.video_preview.problem())):
            return False
        self.device_id,self.formats = key,formats
        clear_layout(self.column)
        self.rows = {}
        c,t = self.shell.theme,self.shell.t
        options = camera_options(t,formats)
        selected = prefs.get("camera_resolution") if formats else "auto"
        if len(options)<=4 and all(len(name)<=5 for _,name in options[1:]):
            self.setFixedHeight(30)
            self.column.addWidget(Segments(c,options,selected,self._choose,
                                  name="menu.camera_resolution",height=30,size=12))
        else:
            self.setFixedHeight(min(len(options)*36,180))
            scroll = QScrollArea()
            scroll.setObjectName("menu.camera_resolution")
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}")
            content = QWidget()
            column = layout(content)
            content.setFixedHeight(36*len(options))
            for key,name in options:
                button = Action(c,name,fn=lambda k=key:self._choose(k),height=36,padding=10,
                                radius=10,leading=True,trailing_size=11,name="menu.camera_resolution."+key)
                button.trailing_color = c.title
                button.recorder_hover("fade",.08).recorder_feedback()
                self.rows[key] = button
                column.addWidget(button)
            self._mark(selected)
            scroll.setWidget(content)
            scroll.viewport().setAutoFillBackground(False)
            content.setAutoFillBackground(False)
            self.column.addWidget(scroll)
        return True

    def _mark(self,selected):
        for key,button in self.rows.items():
            active = key==selected
            button.setFont(font(13,500 if active else 400))
            button.trailing = "check" if active else ""
            button.setAccessibleDescription(self.shell.t("已选择","Selected") if active else "")
            button.update()

    def _choose(self,key):
        if self.shell.prefs.get("camera_resolution")!=key and self.shell.video_preview.source:
            self.shell.set_pref("camera_resolution",key)
            self._mark(key)


def countdown_options(t):
    return ((0, t("开关状态 · 关闭", "Off")), (3, t("3 秒", "3 s")), (5, t("5 秒", "5 s")))


def fps_options():
    return ((30, "30 fps"), (60, "60 fps"))


def estimated_minute(width, height, rate, codec):
    pixels = max(width*height, 1)
    if codec == "prores":
        bits = max(pixels*rate*2, 100_000_000)
    else:
        ceiling = 130_000_000 if pixels >= 7_000_000 else 100_000_000 if pixels >= 3_500_000 else 65_000_000
        bits = min(max(pixels*max(1, rate)//6, 12_000_000), ceiling)
    return (bits+192_000)*60//8


class _InfoLine(QLabel):
    """RecorderActionList .info with the original 15 pt line boxes."""
    def __init__(self, c, text, width, *, heading=False):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.ink = QColor(c.secondary)
        english = c.language=="en"
        face = font(12, 500 if heading else 400)
        if english:
            face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        # Percentage readouts have wider numeric runs than the prose rows.
        spacing = .125 if english else 0.
        if "%" in text:
            spacing = 0. if english else -.18
        face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,spacing)
        self.setFont(face)
        self._compose(width)

    def _compose(self, width):
        self.measure = width
        self.lines = QTextLayout(self.text(),self.font(),self)
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.lines.setTextOption(options)
        self.lines.beginLayout()
        y = 0
        while (line := self.lines.createLine()).isValid():
            line.setLineWidth(width)
            # The original text-layout samples put every baseline at +12.
            line.setPosition(QPointF(0,y+12-line.ascent()))
            y += 15
        self.lines.endLayout()
        self.setFixedHeight(y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.measure != self.width() and self.width()>0:
            self._compose(self.width())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setPen(self.ink)
            self.lines.draw(p,QPointF())


class _QuitAction(Action):
    def __init__(self, c, command):
        super().__init__(c, c.t("退出DogSC", "Quit DogSC"), fn=command, name="menu.quit",
                         kind="sheet", size=13, padding=12, height=32)
        image = quit_label(c.language, c.dark, 1)
        self.setFixedWidth(self.sizeHint().width() if image.isNull() else image.width() + 2*self.padding)

    def draw(self, painter):
        image = quit_label(self.c.language, self.c.dark, 2 if self.devicePixelRatioF() > 1 else 1)
        if image.isNull():
            return super().draw(painter)
        self.draw_background(painter)
        x = (self.width() - image.deviceIndependentSize().width())/2
        painter.drawImage(QPointF(x, 0), image)


class _CameraBeauty:
    def _beauty_sliders(self):
        def toggle(value):
            self.shell.set_beauty(value)
            self.rebuild()
        enabled = max(self.prefs.get("beauty"), self.prefs.get("whitening")) > 0
        self.panel.addWidget(Switch(self.c, self.t("美颜","Beauty"), enabled, toggle,
                                    icon="sparkles", name="menu.beauty-toggle"))
        if not enabled:
            return
        for key, title in (("beauty", self.t("磨皮", "Smoothing")),
                           ("whitening", self.t("美白", "Brightening"))):
            row = layout(horizontal=True, margin=(10,0,10,0), spacing=8)
            text = label(title, self.c.title, 12,400)
            text.setFixedWidth(text.fontMetrics().horizontalAdvance(title))
            row.addWidget(text)
            slider = editor_slider(self.c,0,100,self.prefs.get(key),0)
            set_name(slider, "menu."+key, title)
            amount = label(f"{slider.value()}%", self.c.title,12,400)
            amount.setFixedWidth(34)
            amount.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(lambda v, k=key, a=amount: self._beauty_value(k, a, v))
            row.addWidget(slider, 1)
            row.addWidget(amount)
            self.panel.addLayout(row)

    def _beauty_value(self, key, label, value):
        label.setText(f"{value}%")
        self.shell.set_pref(key, value)
        if not (self.prefs.get("beauty") or self.prefs.get("whitening")):
            QTimer.singleShot(0, self, self.rebuild)


class StudioInputMenu(EditorPopover):
    """CameraStudioView.cameraChoice and microphoneControls both use EditorActionMenu."""
    def __init__(self,shell,topic,anchor):
        from studio.editor_tools import EditorActionMenu
        studio = shell.studio
        if topic=="studio-camera":
            edge,title = "bottom","摄像头"
            def choose(device):
                if studio.device!=device:
                    studio.use_device(device)
            items = [(d.name,lambda device=d:choose(device),"",studio.device==d)
                     for d in studio.devices]
        else:
            edge,title = "top","麦克风"
            selected = studio.selected_microphone()
            items = [("关闭",lambda:studio.use_microphone(None),"",not shell.prefs.get("microphone"))]
            items.extend((d.name,lambda device=d:studio.use_microphone(device),"",selected==d)
                         for d in studio.microphones)
        super().__init__(anchor,EditorActionMenu(title,items),edge=edge)
        self.topic = topic
        self.setObjectName("recorder.menu."+topic)
        self.readable_at_rest = topic in ("save", "system_audio", "microphone")
        self.dismissed.connect(lambda:shell.menu_closed(self))

    def open(self):
        self.popup()
        self.content.setFocus(Qt.FocusReason.PopupFocusReason)

    def tick(self):
        pass


class StudioMenu(EditorPopover,_CameraBeauty):
    """CameraStudioView.settingsButton uses the shared editor popover."""
    topic = "studio"

    def __init__(self,shell,anchor):
        content = QWidget()
        content.setFixedWidth(286)
        content.setAccessibleName(shell.t("摄像头设置","Camera Settings"))
        super().__init__(anchor,content,edge="top",fill=shell.theme.raised)
        self.setObjectName("recorder.menu.studio")
        self.shell,self.c,self.t,self.prefs = shell,shell.theme,shell.t,shell.prefs
        self.column = layout(content,margin=14,spacing=10)
        self.dismissed.connect(self._closed)

    def open(self):
        self.anchor.active = True
        self.anchor.icon_color = self.c.title
        self.anchor.update()
        self.rebuild()
        self.popup()

    def _closed(self):
        self.anchor.active = False
        self.anchor.icon_color = None
        self.anchor.update()
        self.shell.menu_closed(self)

    def rebuild(self):
        clear_layout(self.column)
        col, c, t = self.column,self.c,self.t
        col.addWidget(text_line(t("摄像头设置","Camera Settings"),c.title,15,600,19))
        self.panel = layout(spacing=4)
        col.addLayout(self.panel)
        self._beauty_sliders()
        col.addWidget(divider(c))
        row = layout(horizontal=True,spacing=4)
        title = text_line(t("采集分辨率","Capture Resolution"),c.title,12,500,15)
        row.addWidget(title)
        self.resolution = text_line("",c.secondary,11,400,15)
        self.resolution.setWordWrap(True)
        self.resolution.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        # A wrapped QLabel's preferred width can be much smaller than the
        # available row. Measure and render with the same amount of space.
        self.resolution.setFixedWidth(254-title.sizeHint().width())
        row.addWidget(self.resolution)
        col.addLayout(row)
        self.formats = CameraResolutionChoices(self.shell)
        col.addWidget(self.formats)
        col.addWidget(divider(c))
        row = layout(horizontal=True,spacing=10)
        row.addWidget(text_line(t("倒计时","Countdown"),c.title,13,500,16))
        row.addStretch()
        timer = Segments(c,countdown_options(t),self.prefs.get("countdown"),
                         lambda value:self.shell.set_pref("countdown",value),name="menu.countdown",height=32,size=13)
        timer.setFixedWidth(148)
        row.addWidget(timer)
        col.addLayout(row)
        self.tick()
        self.reposition()

    def tick(self):
        runtime = getattr(self.shell.video_preview.source,"runtime_format",None)
        value = ""
        if runtime:
            w,h,rate = runtime
            value = f"{camera_label(w,h)} · {camera_ratio(w,h)} · {rate:.1f} FPS"
        changed = self.formats.tick()
        if value!=self.resolution.text():
            self.resolution.setText(value)
            self.resolution.setFixedHeight(max(15,self.resolution.heightForWidth(self.resolution.width())))
            changed = True
        if changed:
            self.reposition()


class Menu(Surface,_CameraBeauty):
    dissolve = True

    def __init__(self, shell, topic, anchor):
        owner = anchor.window()
        super().__init__(shell, 312, 100, flags=POPUP, parent=owner, radius=16)
        self.stroke_card = False
        self.setObjectName("recorder.menu."+topic)
        self.prefs = shell.prefs
        stock = {"live":"recording-more", "system_audio":"system-audio",
                 "save":"destination", "beauty":"camera-beauty"}.get(topic,topic)
        self.setAccessibleIdentifier("recorder.popover." + stock)
        self.anchor = anchor
        self.topic = topic
        self.page = self.scroller = None
        self.expanded_devices = self.expanded_resolution = False
        self.anim = None
        self._retiring = self._out = None
        self._quality_motion = self._quality_opacity = None
        self.level = None
        self.canvas = None
        self.status = None
        self.panel = None
        self.devices = None
        self.focus_index = -1
        self.rows = []
        self._problem = ""
        self._loading = False
        self._error = ""
        self._preview_id = None
        self._rescan_timer = None
        if topic in ("camera","microphone"):
            self._rescan_timer = QTimer(self,singleShot=True,interval=300)
            self._rescan_timer.timeout.connect(self._scan_inputs)
            self.dismissed.connect(self._rescan_timer.stop)
        self._expanded = False
        self._selection = ""
        self._animate_open = False
        self.dismissed.connect(lambda: shell.menu_closed(self))
        if hasattr(anchor, "set_presented"):
            self.dismissed.connect(lambda:anchor.set_presented(False))
        if owner is shell.bar:
            owner.moved.connect(self._owner_moved)

    def _owner_moved(self):
        if self.isVisible() and self.shell.popup is self:
            self.close()

    def mousePressEvent(self, event):
        # Match the presenter's first-click rule. Only a click on the same
        # trigger is consumed. Other controls must still get their first click.
        if not self.body.geometry().contains(event.position().toPoint()):
            if global_rect(self.anchor).contains(event.globalPosition().toPoint()):
                self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        super().mousePressEvent(event)

    def open(self):
        self.rebuild()
        self.present(True)
        if hasattr(self.anchor, "set_presented"):
            self.anchor.set_presented(True)
        if self.topic=="system_audio" and self.shell.mode=="window":
            self._window_watch = QTimer(self,interval=750)
            self._window_watch.timeout.connect(self.shell.refresh_window_app)
            self._window_watch.start()
            self.shell.refresh_window_app()
        if self._rescan_timer is not None:
            self._scan_inputs()
        self.shell.refresh_devices()

    def nativeEvent(self,event_type,message):
        if getattr(self,"_rescan_timer",None) is not None and device_inventory_changed(event_type,message):
            self._rescan_timer.start()
        return super().nativeEvent(event_type,message)

    def _scan_inputs(self):
        if self.shell.popup is not self or not self.isVisible() or self._rescan_timer is None:
            return
        if self._loading:
            self._rescan_timer.start()
            return
        self._loading=True
        call=(self.shell.backend.list_microphones if self.topic=="microphone"
              else self.shell.backend.list_cameras)
        self.shell.jobs.run(call,self._discovered,catalogue=True)

    def _discovered(self, devices, error):
        if self.shell.popup is not self:
            return
        self._loading = False
        items=list(devices or [])
        problem=str(error) if error else ""
        if self.devices==items and self._error==problem:
            return
        self.devices = items
        self._error = problem
        if self.prefs.get(self.topic) and self._preview_id is None:
            self._preview_id=self.prefs.get(self.topic+"_id") or (items[0].id if items else "")
        self.focus_index = -1
        self.shell.refresh_devices()
        self.rebuild()

    def input_available(self):
        """A stale saved identifier must never open an unrelated input."""
        if self.topic not in ("microphone","camera") or not self.devices:
            return False
        preferred = self.prefs.get(self.topic+"_id")
        if preferred:
            return any(item.id==preferred for item in self.devices)
        return self._preview_id in (None,self.devices[0].id)

    def _action(self, text, icon, fn, *, name=None, detail="", trailing="", kind="plain", height=36):
        button = Action(self.c, text, icon, fn, leading=True, isize=14, height=height, detail=detail,
                        trailing=trailing, trailing_size=11, gap=10, padding=10, weight=400,
                        name="menu."+name if name else None, kind=kind)
        button.icon_color = self.c.secondary
        if icon and icon not in ("radio","radio-on"):
            button.isize, button.icon_width, button.padding = 13,18,8
            button.elide = Qt.TextElideMode.ElideMiddle
        if name in ("file","memo","folder","recover","camera_studio"):
            # RecorderSaveActionRow: contact spring to 98% inside the hit area.
            button.recorder_hover("hoverOut",.05*1.6).recorder_feedback("save")
        elif self.topic=="live" or icon in ("radio","radio-on"):
            button.radius=10
            button.disabled_opacity=.4
            button.recorder_hover("fade",.08).recorder_feedback()
        self.panel.addWidget(button)
        return button

    def _choice(self, text, selected, fn, name=None):
        b = self._action(text, "radio-on" if selected else "radio", fn, name=name)
        b.isize, b.gap = 15, 11
        b.color = self.c.title if selected else self.c.secondary
        b.icon_color = self.c.title
        b.setFont(font(13, 500 if selected else 400))
        return b

    def _switch(self, key, title, icon="", then=None, value=None):
        def choose(state):
            self.shell.set_pref(key, state)
            if then: then()
        switch = Switch(self.c, title, self.prefs.get(key) if value is None else value, choose,
                        icon=icon, name="menu."+key)
        self.panel.addWidget(switch)
        return switch

    def _segments(self, key, options, title=None, *, after=None, width=175):
        def update(value):
            self.shell.set_pref(key, value)
            if after: after()
        seg = Segments(self.c, options, self.prefs.get(key), update, name="menu."+key,
                       height=34 if key=="codec" else 32, size=12 if key=="codec" else 13)
        if title:
            row = layout(horizontal=True, margin=(8, 3, 8, 3))
            row.addWidget(label(title, self.c.title,13,400))
            row.addStretch()
            seg.setFixedWidth(width)
            row.addWidget(seg)
            self.panel.addLayout(row)
        else:
            row = layout(horizontal=True, margin=(6, 4, 6, 4))
            row.addWidget(seg)
            self.panel.addLayout(row)
        return seg

    def _close_button(self):
        close = Action(self.c, icon="close", fn=self.close, width=24, height=24, isize=12,
                       radius=12, padding=0, kind="close", name="menu.close", tip=self.t("关闭", "Close"))
        close.color = self.c.secondary
        close.recorder_feedback()
        return close

    def _title(self, text, back=False):
        row = layout(horizontal=True, spacing=6, margin=(8, 0, 8, 0))
        if back:
            row.addWidget(Action(self.c, "", "chevronLeft", lambda: self.navigate("save"), width=24, height=26,
                                 isize=14, padding=4, name="menu.back", tip=self.t("返回", "Back")))
        title = label(text, self.c.title, 14, 600)
        title.setMinimumHeight(30)
        row.addWidget(title, 1)
        row.addWidget(self._close_button())
        self.panel.addLayout(row)

    def _input_face(self, text, size, weight, english_advance):
        # Keep the original switch and hit frames in both languages.
        face = font(size,weight)
        spacing = .15
        if self.c.language=="en":
            face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            spacing = (english_advance-QFontMetricsF(face).horizontalAdvance(text))/max(1,len(text))
        face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,spacing)
        return face

    def _input(self, key, title):
        page = self.page
        def toggle(value):
            if self.shell.popup is not self or self.page is not page:
                return
            if value and key!="system_audio" and (self._loading or not self.input_available()):
                # RecorderInputPopover derives its value from the selected
                # input. No device in the catalogue means no active switch.
                with QSignalBlocker(switch):
                    switch.setChecked(False)
                switch.film.stop()
                return
            if key!="system_audio":
                if value and not self.prefs.get(key+"_id"):
                    first=self.devices[0]
                    if key=="microphone":
                        self.prefs.choose_microphone(first.id,first.name)
                    else:
                        self.prefs.set("camera_id",first.id)
                self._preview_id=self.prefs.get(key+"_id") if value else None
                if key=="camera":
                    self.shell.setup_camera.selected(next((d for d in self.devices or ()
                                                           if d.id==self._preview_id),None))
            self.shell.set_pref(key, value)
            if key=="system_audio":
                self._system_enabled(value)
            elif key=="microphone":
                self._mic_enabled(value)
            else:
                self.rebuild()
        row = layout(horizontal=True, spacing=12, margin=(0, 0, 8, 0))
        switch = Switch(self.c, title, self.prefs.get(key), toggle, height=32, name="menu."+key)
        self._input_switch = switch
        width = {"microphone":79, "camera":53, "system_audio":89 if self.shell.mode=="device" else 94}[key]
        switch.setFont(self._input_face(title,14,600,width))
        switch.text_offset_y = int(self.c.language=="zh")
        row.addWidget(switch, 1)
        row.addWidget(self._close_button())
        self.panel.addLayout(row)

    def _rule(self):
        inset = 5 if self.topic in ("live", "recording-quality") else 6
        line = layout(margin=(8,inset,8,inset))
        line.addWidget(divider(self.c,"#2A2B2B" if self.c.dark else "#E7E8E9"))
        self.panel.addLayout(line)

    def _section(self, text):
        row = layout(horizontal=True, margin=(9, 3, 8, 3))
        row.addWidget(label(text, self.c.secondary, 12, 500, True))
        self.panel.addLayout(row)

    def navigate(self, topic):
        self._expanded = False
        self.topic = topic
        self._animate_open = True
        self.rebuild()

    def _clear_retiring(self):
        if self._retiring is not None:
            self._out.stop()
            self._out.deleteLater()
            self._retiring.hide()
            self._retiring.deleteLater()
            self._out = self._retiring = None

    def _retire(self,previous):
        # AppPageMotion.monoReplacement removes the old page over 75ms.
        # The new page starts 65ms after the same tick. Retire live widgets
        # without retaining a bitmap or a second interactive page.
        self._retiring = previous
        previous.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        for item in previous.findChildren(QWidget):
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        effect = previous.graphicsEffect()
        if effect is None:
            effect = QGraphicsOpacityEffect(previous)
            effect.setOpacity(1.)
            previous.setGraphicsEffect(effect)
        self._out = ui_motion.Motion(self,"monoOut",effect.setOpacity,effect.opacity())
        self._out.finished.connect(self._clear_retiring)
        self._out.play(0.)

    def rebuild(self):
        self._clear_retiring()
        for name in ("_sound_fade","_wave_motion"):
            motion=getattr(self,name,None)
            if motion is not None:
                motion.stop()
                setattr(self,name,None)
        if self._quality_motion:
            self._quality_motion.stop()
            self._quality_opacity.stop()
            self._quality_motion = self._quality_opacity = None
        if self.anim:
            self.anim.stop()
            self.anim.deleteLater()
            self.anim = None
        previous = self.scroller or self.page
        self.scroller = None
        transition = self._animate_open and not self.c.reduced and not ui_motion.reduced()
        if previous:
            if transition:
                self._retire(previous)
            else:
                previous.hide()
                previous.deleteLater()
        self.page = QWidget(self.body)
        self.panel_width = 312 if self.topic in ("save","file") else 290
        self.page.setFixedWidth(self.panel_width)
        compact = self.topic in ("save", "live", "recording-quality")
        self.panel = layout(self.page, margin=(12,14,12,14), spacing=2 if compact else 4)
        self.level = self.canvas = self.status = None
        self.formats = self.camera_badge = None
        self._problem = ""
        self.rows = []
        pages = {"save": self._save, "file": self._file, "live": self._live,
                 "microphone": self._microphone, "camera": self._camera, "system_audio": self._system,
                 "beauty": self._beauty, "recording-quality": self._quality_notice}
        pages[self.topic]()
        self._layout_page()
        if transition:
            current = self.scroller or self.page
            opacity = QGraphicsOpacityEffect(current)
            current.setGraphicsEffect(opacity)
            def progress(f):
                opacity.setOpacity(f)
                current.move(0, round((1-f)*4))
            self.anim = ui_motion.Motion(self,"monoIn",progress)
            self.anim.finished.connect(lambda:current.setGraphicsEffect(None))
            self.anim.play(start=0.)
        self._animate_open = False
        self.update()

    def _layout_page(self):
        root_layout = self.page.layout()
        root_layout.invalidate()
        root_layout.activate()
        height = root_layout.sizeHint().height()
        owner = self.anchor.window()
        anchor = global_rect(self.anchor)
        target = global_rect(owner.body) if owner is self.shell.bar else anchor
        work = screen_for(anchor.center()).availableGeometry().adjusted(12,12,-12,-12)
        limit = max(80,work.bottom()-target.bottom()-10,target.top()-work.top()-10)
        if height>limit and self.rows:
            # RecorderPopoverViewport owns scrolling; leave room for the
            # Windows scrollbar when the complete tray exceeds this monitor.
            for row in self.rows:
                row.set_choice_title(self.panel_width-24-50-8)
            root_layout.invalidate()
            root_layout.activate()
            height = root_layout.sizeHint().height()
        self.card_size(self.panel_width, min(limit, height))
        if height > limit and not self.scroller:
            self.scroller = QScrollArea(self.body)
            self.scroller.setFrameShape(QFrame.Shape.NoFrame)
            self.scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroller.setStyleSheet("QScrollArea{border:0;background:transparent}")
            self.scroller.viewport().setAutoFillBackground(False)
            self.scroller.setWidget(self.page)
            self.page.setAutoFillBackground(False)
        if self.scroller:
            self.scroller.setGeometry(self.body.rect())
            self.page.setFixedSize(self.panel_width-(8 if height>limit else 0),height)
            self.scroller.show()
        else:
            self.page.setGeometry(0, 0, self.panel_width, height)
        self.page.show()
        if self.topic=="microphone":
            self._place_wave(max(0.,min(1.,self._wave_motion.current)))
        self.dock(target, gap=10,margin=12,center=anchor.left()+anchor.width()/2)

    def _save(self):
        t, c, sh = self.t, self.c, self.shell
        self._title(t("录制设置", "Recording settings"))
        self.panel.addSpacing(6)
        self._action(t("文件与画质", "Files and quality"), "folder", lambda: self.navigate("file"),
                     detail="" if sh.mode == "device" else dict(codec_options())[self.prefs.get("codec")],
                     trailing="next", name="file")
        if sh.mode == "camera":
            self._switch("studio_prompt", t("提词器", "Teleprompter"), "note.text")
        else:
            self._action(t("提词器", "Teleprompter"), "note.text", lambda: self.perform(sh.toggle_memo),
                         name="memo", detail=t("开关状态 · 开启", "On") if sh.memo else t("开关状态 · 关闭", "Off"),
                         trailing="next")
        if sh.mode != "device":
            self._rule()
            self._segments("countdown", countdown_options(t), t("倒计时", "Countdown"), width=148)
        if sh.mode in ("display", "region", "window"):
            self._cadence()
            self._switch("pointer", t("显示鼠标与点击", "Show Mouse and Clicks")).setToolTip(
                t("仍保留指针轨迹，可在剪辑台更改显示方式。",
                  "Pointer data is kept so you can change its appearance in the editor."))
            if sh.mode != "window":
                enabled = sh.can_filter_desktop()
                self._switch("hide_desktop",t("隐藏桌面文件","Hide Desktop Files")).require_support(enabled)
                self._switch("hide_taskbar",t("隐藏任务栏","Hide Taskbar")).require_support(enabled)
        self._switch("open_editor", t("录完直接进入剪辑台", "Open editor after recording"))
        if self.prefs.get("last_pending"):
            self._rule()
            self._action(t("恢复中断录制", "Recover interrupted recording"), "arrow.counterclockwise",
                         lambda: self.perform(sh.recover_last), name="recover")
        self._rule()
        row = layout(horizontal=True, spacing=3, margin=(6, 2, 6, 2))
        row.addWidget(AppearanceToggle(sh, "menu.appearance"))
        home = Action(c, t("主页", "Home"), "home", lambda: self.perform(sh.show_home), size=13,
                      name="menu.home", isize=12, padding=6, gap=5, height=30)
        home.setFixedWidth(home.sizeHint().width())
        row.addWidget(home)
        row.addWidget(Action(c, "", "dots", lambda: self.perform(sh.show_settings), width=30, height=30,
                             isize=15, kind="quiet", tip=t("设置", "Settings"), name="menu.settings"))
        row.addStretch()
        row.addWidget(_QuitAction(c, lambda: self.perform(sh.quit_app)))
        self.panel.addLayout(row)

    def _cadence(self):
        t, prefs = self.t, self.prefs
        row = layout(horizontal=True, spacing=6, margin=(8,4,8,4))
        names = layout(spacing=2)
        names.addWidget(text_line(t("帧率", "Frame rate"), self.c.title, 13, 400,16))
        size = text_line("", self.c.secondary, 11, 400,13)
        names.addWidget(size)
        row.addLayout(names, 1)
        def estimate(rate):
            screen = screen_for(global_rect(self.anchor).center())
            ratio = getattr(screen, "devicePixelRatio", lambda:1.)()
            rect = screen.geometry()
            config = self.shell.backend.CaptureConfig(folder=prefs.folder, codec=prefs.get("codec"),
                                                      resolution=prefs.get("resolution"))
            w, h = config.output_size(round(rect.width()*ratio), round(rect.height()*ratio))
            total = estimated_minute(w, h, rate, config.codec)
            formatted = f"{total/1e9:.2f} GB" if total >= 1e9 else f"{round(total/1e6)} MB"
            text = t("按整屏约 %@/分钟", "Full screen ≈ %@/min").replace("%@", formatted)
            size.setText(text)
            size.setFont(font(11,400))
            if size.fontMetrics().horizontalAdvance(text)>133:
                size.setFont(font(10,400))
        def change(rate):
            self.shell.set_pref("fps",rate)
            estimate(rate)
        estimate(prefs.get("fps"))
        seg = Segments(self.c, fps_options(), prefs.get("fps"), change, name="menu.fps",height=32,size=13)
        seg.setFixedWidth(125)
        seg.setToolTip(t("30 帧适合讲解，60 帧适合快速运动。空间按录屏主轨估算，实际大小随内容变化。",
                         "Use 30 fps for walkthroughs or 60 fps for fast motion. The estimate varies with content."))
        row.addWidget(seg)
        self.panel.addLayout(row)

    def _file(self):
        t, c, p = self.t, self.c, self.prefs
        self._title(t("文件与画质", "Files and quality"), back=True)
        self.panel.addSpacing(4)
        folder = self._action(p.folder.name or str(p.folder), "folder.fill", lambda: self.perform(self.shell.choose_folder),
                              trailing="next", name="folder")
        folder.setToolTip(str(p.folder))
        self.title = QLineEdit()
        self.title.setFont(font(13))
        self.title.setPlaceholderText(t("自动命名", "Name automatically"))
        self.title.setStyleSheet(f"QLineEdit {{padding:0px 12px;border:0;border-radius:8px;"
                                 f"background:{c.inset};color:{c.title};placeholder-text-color:{c.body};}}")
        self.title.setMaxLength(90)
        self.title.setText(p.title)
        self.title.setFixedHeight(34)
        set_name(self.title, "menu.title", t("文件名", "Recording name"))
        self.title.textChanged.connect(lambda text: setattr(p, "title", text))
        self.title.returnPressed.connect(self.setFocus)
        parent = layout(horizontal=True, margin=(6, 4, 6, 4))
        parent.addWidget(self.title)
        self.panel.addLayout(parent)
        if self.shell.mode == "device":
            return
        self._segments("codec", codec_options(), after=self._codec_changed)
        choices = resolution_options(t)
        self._quality = self._action(dict(choices)[p.get("resolution")],"sparkles.tv",self._expand,
                                     name="resolution",trailing="chevron.down")
        self._quality.recorder_feedback()
        self._quality.trailing_size=9
        self._quality_rows = {}
        self._quality_clip = QWidget()
        self._quality_box = QWidget(self._quality_clip)
        group=self.panel
        group.addWidget(self._quality_clip)
        self.panel=layout(self._quality_box,margin=(20,0,0,0),spacing=2)
        for key,text in choices:
            self._quality_rows[key]=self._choice(text,p.get("resolution")==key,
                                                  lambda k=key:self._resolution(k),name="resolution."+key)
        self._quality_height=self.panel.sizeHint().height()
        self._quality_box.setFixedSize(self.panel_width-24,self._quality_height)
        self.panel=group
        # RecorderSavePopover.expand and overlayTracks use the same 240ms
        # timingCurve(0.2, 0, 0, 1). Row opacity has its own delayed reveal.
        value=float(self._expanded)
        self._quality_motion=ui_motion.Motion(self.page,"overlayTracks",self._space_quality,value)
        self._quality_opacity=ui_motion.Motion(self.page,"configIn",self._fade_quality,value)
        self._quality_clip.setVisible(self._expanded)
        self._quality_clip.setFixedHeight(self._quality_height if self._expanded else 0)
        self._quality.trailing_angle=180*value
        self._fade_quality(value)
        self._compact=None
        if self.shell.mode=="window":
            compact = self._switch("compact_window", t("窗口录制节省空间", "Compact window recording"),
                                   "internaldrive")
            compact.setVisible(p.get("codec")=="hevc")
            self._compact=compact
            compact.setToolTip(t("仅用于 HEVC 单窗口录制。保持分辨率和帧率，压缩更强，细节可能略有损失。",
                                 "For single-window HEVC recordings. Stronger compression keeps resolution and frame rate but may soften fine details."))

    def _codec_changed(self):
        if self._compact:
            self._compact.setVisible(self.prefs.get("codec")=="hevc")
            self._layout_page()

    def _space_quality(self,amount):
        h=round((self._quality_height+4)*amount)-4
        self._quality.trailing_angle=180*amount
        self._quality.update()
        self._quality_clip.setVisible(h>0)
        self._quality_clip.setFixedHeight(max(0,h))
        self._quality_box.setFixedWidth(max(0,self.page.width()-24))
        self._layout_page()

    def _fade_quality(self,amount):
        for button in self._quality_rows.values():
            button.view_opacity=amount
            button.update()

    def _expand(self):
        self._expanded = not self._expanded
        target=float(self._expanded)
        start=target if self.c.reduced else None
        self._quality_opacity.name="configIn" if self._expanded else "configOut"
        self._quality_opacity.play(target,start=start)
        self._quality_motion.play(target,start=start)

    def _resolution(self, key):
        self.shell.set_pref("resolution", key)
        self._quality.setText(self._quality_rows[key].text())
        for value,row in self._quality_rows.items():
            selected=key==value
            row.icon_name="radio-on" if selected else "radio"
            row.color=self.c.title if selected else self.c.secondary
            row.setFont(font(13,500 if selected else 400))
        self._expand()

    def _quality_notice(self):
        notice = self.shell.bar.write_warning
        heading = layout(margin=(8, 4, 8, 6))
        heading.addWidget(_InfoLine(self.c, notice.title, self.panel_width-40, heading=True))
        self.panel.addLayout(heading)
        for message in (
            notice.recent, notice.written, notice.total, None,
            self.t("可变帧率的正常降帧不会触发此提示", "Normal variable frame rate reductions do not trigger this notice"),
            self.t("这是画面写入提示，与录音无关", "This notice concerns video writing, not audio recording"),
        ):
            if message is None:
                self._rule()
                continue
            row = layout(margin=(8, 4, 8, 4))
            row.addWidget(_InfoLine(self.c, message, self.panel_width-40))
            self.panel.addLayout(row)

    def _live(self):
        sh, t = self.shell, self.t
        heading = layout(margin=(8,4,8,6))
        heading.addWidget(text_line(t("录制操作","Recording Actions"),self.c.secondary,12,500,15))
        self.panel.addLayout(heading)
        mark = self._action(t("添加录制标记", "Add marker"), "", lambda: self.perform(sh.add_marker),
                            name="marker")
        self.marker = mark
        mark.disabled_opacity = .4
        mark.setEnabled(sh.marker_time() is not None)
        if "marker" not in sh.hotkeys.errors:
            # RecorderActionList forwards only the title and enabled state.
            # Keep the key detail available to assistive technology.
            shortcut = sh.hotkeys.shortcut("marker")
            mark.setAccessibleDescription(shortcut)
        self._rule()
        if getattr(sh.target,"mode","display") in ("display","region"):
            enabled = sh.can_filter_desktop(live=True)
            for key,title in (("hide_desktop",t("录制画面中隐藏桌面文件","Hide desktop files in recording")),
                              ("hide_taskbar",t("录制画面中隐藏任务栏","Hide Taskbar in Recording"))):
                action = self._action(title, "", lambda k=key: self.perform(lambda:sh.update_desktop_filter(k)),
                                      name=key, trailing="check" if self.prefs.get(key) else "")
                action.setEnabled(enabled)
            self._rule()
        self._action(t("重新录制…", "Restart recording…"), "", lambda: self.perform(sh.request_restart),
                     name="restart")
        self._action(t("丢弃这次录制…", "Discard recording…"), "", lambda: self.perform(sh.request_discard),
                     name="discard")

    def _system(self):
        t = self.t
        device = self.shell.mode == "device"
        self._input("system_audio", t("设备声音", "Device audio") if device else t("系统声音", "System audio"))
        enabled = self.prefs.get("system_audio")
        self._scope_buttons = {}
        self._device_hint = None
        self._sound_fade = ui_motion.Motion(self.page,"settle",self._sound_opacity,1. if enabled else .4)
        if device:
            row = layout(margin=(10,6,10,6))
            hint = text_line(t("录制所选设备的声音", "Record audio from the selected device"),
                             self.c.secondary,13,500,16)
            hint.setFont(self._input_face(hint.text(),13,500,238))
            self._device_hint = QGraphicsOpacityEffect(hint)
            self._device_hint.setOpacity(self._sound_fade.current)
            hint.setGraphicsEffect(self._device_hint)
            row.addWidget(hint)
            self.panel.addLayout(row)
            return
        self._subgroup(2)
        app = self.shell.window_application if self.shell.mode=="window" else None
        has_window = app is not None
        selected = self.prefs.get("audio_scope") if has_window else "all"
        for key, title in (("all", t("全部系统声音", "All system audio")),
                           ("window", t("所选窗口 App", "Selected window app"))):
            btn = self._choice(title, key == selected, lambda k=key: self._scope(k), "scope."+key)
            self._scope_buttons[key]=btn
            btn.setFont(self._input_face(title,13,500 if key==selected else 400,
                                          105 if key=="all" else 134))
            available = key=="all" or has_window
            btn.icon_color = self.c.title if key==selected else self.c.mark
            btn.disabled_opacity = (.4 if not available else 1.)*(.4 if not enabled else 1.)
            btn.setEnabled(enabled and available)
            if key=="window" and app:
                btn.set_subtitle(app,self.panel_width-24-36-14)

    def _system_enabled(self,enabled):
        for key,btn in self._scope_buttons.items():
            available=key=="all" or (self.shell.mode=="window" and self.shell.window_application is not None)
            btn.disabled_opacity=(1. if available else .4)*(1. if enabled else .4)
            btn.setEnabled(available and enabled)
        target=1. if enabled else .4
        self._sound_fade.play(target,start=target if self.c.reduced else None)

    def _sound_opacity(self,amount):
        amount=max(0.,min(1.,amount))
        if self._device_hint is not None:
            self._device_hint.setOpacity(amount)
        for btn in self._scope_buttons.values():
            btn.view_opacity=amount/self._sound_fade.end
            btn.update()

    def _scope(self, scope):
        if self.shell.popup is not self or not self.prefs.get("system_audio"):
            return
        if scope=="window" and (self.shell.mode!="window" or self.shell.window_application is None):
            return
        self.shell.set_pref("audio_scope", scope)
        for key,btn in self._scope_buttons.items():
            selected=key==scope
            btn.icon_name="radio-on" if selected else "radio"
            btn.icon_color=self.c.title if selected else self.c.mark
            btn.color=self.c.title if selected else self.c.secondary
            btn.setFont(self._input_face(btn.text(),13,500 if selected else 400,105 if key=="all" else 134))
            btn.update()

    def _subgroup(self, spacing):
        sub = layout(spacing=spacing)
        self.panel.addLayout(sub)
        self.panel = sub

    def _microphone(self):
        self._input("microphone", self.t("麦克风", "Microphone"))
        self._devices()
        self._wave_slot = QWidget()
        self._wave = Level(self.c,self._wave_slot,bars=44)
        self.panel.addWidget(self._wave_slot)
        enabled = self.prefs.get("microphone") and self.input_available()
        self._wave_motion = ui_motion.Motion(self.page,"settle",self._wave_progress,float(enabled))
        self.level = self._wave if enabled else None
        self._wave_slot.setFixedHeight(54 if enabled else 0)
        self._wave_slot.setVisible(bool(enabled))

    def _mic_enabled(self,enabled):
        self._wave.set_sampling(enabled)
        if not enabled:
            self._wave.value(0.,False)
            self._problem=""
            if self.status:
                self.status.hide()
        self.level=self._wave if enabled else None
        default=self.prefs.get("microphone_id")
        for index,button in enumerate(self.rows):
            selected=enabled and (self.devices[index].id==default if default else index==0)
            self._device_selection(button,selected)
        target=float(enabled)
        self._wave_motion.play(target,start=target if self.c.reduced else None)

    def _place_wave(self,amount):
        # RecorderInputPopover: 40pt, top 8, bottom 6, outer spacing 4.
        self._wave.view_opacity=amount
        self._wave.setGeometry(10,8-round(54*(1.-amount)),self.page.width()-44,40)
        self._wave.update()

    def _wave_progress(self,amount):
        amount=max(0.,min(1.,amount))
        height=max(0,round(58*amount)-4)
        self._wave_slot.setFixedHeight(height)
        self._wave_slot.setVisible(height>0)
        self._layout_page()

    def _toggle_list(self):
        self.expanded_devices = not self.expanded_devices
        self.focus_index = -1
        self.rebuild()

    def _toggle_resolution(self):
        self.expanded_resolution = not self.expanded_resolution
        self.rebuild()

    def _camera(self):
        t = self.t
        self._input("camera", t("摄像头", "Camera"))
        self._subgroup(5)
        # RecorderInputPopover uses SwiftUI Divider here, not the lighter
        # custom rule from RecorderSavePopover.
        split = "#3C3C3D" if self.c.dark else "#D5D6D7"
        self.panel.addWidget(divider(self.c,split))
        on = self.prefs.get("camera") and self.input_available()
        cameras = self.devices or ()
        selected = next((v for v in cameras if on and v.id == self.prefs.get("camera_id")), None)
        if on and not selected and cameras and not self.prefs.get("camera_id"):
            selected = cameras[0]
        if selected: self.shell.camera_name = selected.name
        title = selected.name if selected else t("选择摄像头", "Choose camera")
        choose = self._action(title, "check" if on else "line:camera", self._toggle_list,
                              trailing="up" if self.expanded_devices else "down",
                              name="camera-choice", height=32)
        choose.icon_color = self.c.focus if on else self.c.secondary
        choose.isize, choose.icon_width, choose.trailing_size = 16,16,12
        choose.setFont(font(13, 500))
        if self.expanded_devices:
            self._devices()
        if on:
            self.canvas = VideoCanvas(self.shell)
            self.canvas.set_loading(True)
            self.canvas.setFixedSize(250, 141)
            container = layout(horizontal=True, margin=(8,0,8,0))
            container.addWidget(self.canvas)
            self.panel.addLayout(container)
            runtime = getattr(self.shell.video_preview.source,"runtime_format",None)
            choice = camera_ratio(*runtime[:2]) if runtime else t("自动","Auto")
            resolution = self.camera_badge = Action(self.c, choice, fn=self._toggle_resolution, parent=self.canvas,
                                size=11, height=21, padding=6, trailing="down", trailing_size=10,
                                leading=True, gap=4, name="menu.resolution-camera", tip=t("采集分辨率","Capture resolution"))
            resolution.setStyleSheet("background:rgba(0,0,0,0.6);border-radius:4px")
            resolution.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            resolution.color = "#FFFFFF"
            resolution.setFixedWidth(resolution.sizeHint().width())
            resolution.move(244-resolution.width(), 114)
            if self.expanded_resolution:
                self.formats = CameraResolutionChoices(self.shell)
                self.panel.addWidget(self.formats)
            self._switch("mirror", t("镜像", "Mirror"), "flip.horizontal")
            self._beauty_sliders()
        self.panel.addWidget(divider(self.c,split))
        self._action(t("单独录制摄像头…", "Record camera only…"), "video",
                     lambda: self.perform(self.shell.camera_studio), name="camera_studio", trailing="next")


    def _beauty(self):
        self._beauty_sliders()

    def _devices(self):
        c, t = self.c, self.t
        if not self.devices:
            if self._error:
                self._section(self._error)
            else:
                row = layout(margin=(10,8,10,8))
                empty=text_line(t("未发现设备", "No devices found"),c.secondary,13,500,16)
                if c.language=="en":
                    empty.setFont(self._input_face(empty.text(),13,500,111))
                row.addWidget(empty)
                self.panel.addLayout(row)
            if self._error:
                source = "microphone" if self.topic == "microphone" else "webcam"
                self._action(t("打开隐私设置", "Open privacy settings"), "shield",
                             lambda: self.perform(lambda: self.shell.privacy_settings(source)), name="privacy")
            return
        choices = layout(spacing=2)
        default = self.prefs.get(self.topic+"_id")
        enabled = self.prefs.get(self.topic) and self.input_available()
        page=self.page
        for i, item in enumerate(self.devices):
            selected = enabled and (default == item.id or (not default and i == 0))
            b = Action(c, item.name, "radio-on" if selected else "radio",
                       lambda v=i: self.select_device(v) if self.page is page else None,
                       name=f"menu.{self.topic}.{i}", leading=True, height=36, isize=15,
                       gap=11, size=13, weight=500 if selected else 400, padding=10)
            b.setToolTip(item.name)
            b.setMinimumWidth(5)
            b.radius=10
            b.recorder_hover("fade",.08).recorder_feedback()
            self._device_selection(b,selected)
            self.rows.append(b)
            choices.addWidget(b)
        self.panel.addLayout(choices)
        self.status = label("", c.signal, 11, 400, False)
        self.status.setFixedHeight(18)
        self.status.hide()
        self.panel.addWidget(self.status)

    def _device_selection(self,b,selected):
        face=font(13,500 if selected else 400)
        if b.text().isascii():
            if selected:
                face.setWeight(QFont.Weight.DemiBold)
            face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.1 if selected else .5)
        b.setFont(face)
        b.set_choice_title(self.panel_width-24-50)
        b.icon_name="radio-on" if selected else "radio"
        b.icon_color=self.c.title if selected else self.c.mark
        b.color=self.c.title if selected else self.c.secondary
        b.setAccessibleDescription(self.t("已选择","Selected") if selected else "")
        b.update()

    def select_device(self, index):
        if (self.shell.popup is not self or self._loading or not self.devices
                or not 0 <= index < len(self.devices)):
            return
        device = self.devices[index]
        self._preview_id=device.id
        if self.topic=="microphone":
            self.prefs.choose_microphone(device.id,device.name)
        else:
            self.prefs.set(self.topic+"_id", device.id)
            if self.topic=="camera":
                self.shell.setup_camera.selected(device)
        self.shell.set_pref(self.topic, True)
        if self.topic=="microphone":
            if not self._input_switch.isChecked():
                with QSignalBlocker(self._input_switch):
                    self._input_switch.setChecked(True)
                self._input_switch.film.play(True)
            self._mic_enabled(True)
            return
        self.focus_index = -1
        self.expanded_devices = False
        self.rebuild()

    @property
    def preview_bubble(self):
        if self.topic=="camera" and self.shell.popup is self:
            return self.shell.setup_camera.bubble
        return None

    def _highlight(self):
        if 0<=self.focus_index<len(self.rows):
            btn = self.rows[self.focus_index]
            btn.setFocus(Qt.FocusReason.ShortcutFocusReason)
            if self.scroller:
                self.scroller.ensureWidgetVisible(btn,0,3)

    def tick(self):
        sh = self.shell
        if self.topic == "live":
            self.marker.setEnabled(sh.marker_time() is not None)
        if self.canvas is not None:
            error = sh.video_preview.problem()
            image = sh.video_preview.frame()
            if image is not None or error:
                self.canvas.update_video(image, error)
            bubble = self.preview_bubble
            if bubble and bubble.isVisible():
                if error:
                    if bubble.canvas.image is None:
                        bubble.hide()
                    elif not bubble.canvas.status:
                        bubble.set_status("disconnected",bubble.canvas.device)
                elif image is not None:
                    bubble.frame(self.canvas.image)
            if self.camera_badge:
                runtime = getattr(sh.video_preview.source,"runtime_format",None)
                value = camera_ratio(*runtime[:2]) if runtime else self.t("自动","Auto")
                if self.camera_badge.text()!=value:
                    self.camera_badge.setText(value)
                    self.camera_badge.setFixedWidth(self.camera_badge.sizeHint().width())
                    self.camera_badge.move(244-self.camera_badge.width(),114)
            if self.formats and self.formats.tick():
                self._layout_page()
        if self.level is not None:
            self.level.value(sh.audio_preview.mic_level(), True)
            problem = sh.audio_preview.problem()
            if self.status and problem != self._problem:
                self._problem = problem
                self.status.setText(self.status.fontMetrics().elidedText(problem, Qt.TextElideMode.ElideRight, self.page.width()-24))
                self.status.setToolTip(problem)
                self.status.setVisible(bool(problem))
                self._layout_page()

    def keyPressEvent(self, ev):
        key = ev.key()
        if key_press(ev, K.Key_Escape):
            self.close()
            ev.accept()
        elif self.topic in ("microphone", "camera") and self.devices:
            if key in (K.Key_Up, K.Key_Down):
                if self.topic=="camera" and not self.expanded_devices:
                    self._toggle_list()
                focused = self.focusWidget()
                if focused in self.rows:
                    self.focus_index = self.rows.index(focused)
                if self.focus_index == -1:
                    self.focus_index = 0 if key == K.Key_Down else len(self.devices)-1
                else:
                    self.focus_index = (self.focus_index + (1 if key == K.Key_Down else -1)) % len(self.devices)
                self._highlight()
                ev.accept()
            elif key_press(ev, K.Key_Return, K.Key_Enter):
                focused = self.focusWidget()
                if focused in self.rows and focused._engaged:
                    self.select_device(self.rows.index(focused))
                ev.accept()
            else: super().keyPressEvent(ev)
        else:
            super().keyPressEvent(ev)

    def perform(self, fn):
        self.close()
        QTimer.singleShot(0, fn)
