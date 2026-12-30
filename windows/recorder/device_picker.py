"""The recorder's external-device selection card (CaptureDeviceSelection.swift)."""
from __future__ import annotations

from time import monotonic

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

import ui_motion
from . import framing
from .paint import glyph, ink, rounded_path
from .selection import Target
from .studio import _activity_arc
from .widgets import Action, Surface, device_inventory_changed, global_rect, label, layout, screen_for

K = Qt.Key


def _tracking(widget, amount):
    face = widget.font()
    face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, amount)
    widget.setFont(face)


class _DeviceButton(Action):
    """Stock AppSheetButtonStyle, RecorderCirclePressStyle and device rows."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._circle = self.kind == "plain"
        self.track_only = True
        self._hover_curve = ui_motion.Motion(
            self, "hoverOut" if self._circle else "fade" if self.kind=="device-row" else "micro",
            lambda _: self.update())
        if self._circle:
            self.recorder_feedback()
        elif self.kind != "device-row":
            self.disabled_opacity = .42
            self._pressed_curve = ui_motion.Motion(self,"micro",lambda _: self.update())
            self.pressed.connect(lambda: self._pressed_curve.play(1.))
            self.released.connect(lambda: self._pressed_curve.play(0.))

    def enterEvent(self,event):
        super().enterEvent(event)
        self._hover_curve.play(1.,start=1. if self.c.reduced else None)

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self._hover_curve.play(0.,start=0. if self.c.reduced else None)

    def draw_background(self,p):
        if self._circle:
            return
        hover = self._hover_curve.current if self.isEnabled() else 0.
        press = self._pressed_curve.current if self.isEnabled() else 0.
        shape = rounded_path(QRectF(self.rect()),8)
        primary = self.kind == "primary"
        normal = 1.-.10*hover if primary else .045+.035*hover
        opacity = normal + ((.82 if primary else .11)-normal)*press
        p.fillPath(shape,ink(self.c.accent if primary else self.c.title, max(0., min(1.,opacity))))

    def draw(self,p):
        super().draw(p)
        if self._circle and self.isEnabled() and not self.isDown() and self._hover_curve.current:
            p.fillPath(rounded_path(QRectF(self.rect()),18),ink(self.c.title, .1*self._hover_curve.current))


class _DeviceRow(_DeviceButton):
    def __init__(self, picker, device):
        super().__init__(picker.c, device.name, "phone", lambda: picker.select_id(device.id),
                         leading=True, height=42, isize=18, size=13, padding=11, gap=10, kind="device-row",
                         weight=600 if device.name.isascii() else 500,
                         name=f"menu.device.{len(picker.rows)}")
        if device.name.isascii():
            _tracking(self,.45)
        self._chosen = ui_motion.Motion(self,"snappy",lambda _: self.update())
        self.setMinimumWidth(1)
        self.setToolTip(device.name)
        self.elide = Qt.TextElideMode.ElideMiddle
        self.setCheckable(True)
        self._t = picker.t

    def select(self, selected, *, animated):
        self.setChecked(selected)
        if self._chosen.end != float(selected):
            self._chosen.play(float(selected), start=None if animated and not self.c.reduced else float(selected))
        self.setAccessibleDescription(self._t("已选择", "Selected") if selected else
                                      self._t("未选择", "Not Selected"))
        self.update()

    def draw(self, p):
        amount = max(0.,min(1.,self._chosen.current))
        shape = rounded_path(QRectF(self.rect()),9)
        if self._hover_curve.current:
            p.fillPath(shape,ink(self.c.title,.08*self._hover_curve.current))
        if amount:
            p.fillPath(shape,ink(self.c.wash,amount))
        before, after = QColor(self.c.title), QColor(self.c.focus)
        color = QColor.fromRgbF(*(a+(b-a)*amount for a,b in zip(before.getRgbF(),after.getRgbF())))
        glyph(p, "phone", 20, 21, 18, color)
        if amount:
            p.save()
            p.setOpacity(p.opacity()*amount)
            glyph(p, "line:check", self.width()-18, 21, 14, color)
            p.restore()
        p.setPen(QColor(color))
        p.setFont(self.font())
        width = max(0, self.width()-39-11-14-12)
        text = p.fontMetrics().elidedText(self.text(), self.elide, width)
        p.drawText(QRectF(39, 0, width+1, self.height()), Qt.AlignmentFlag.AlignVCenter, text)
        if self.isDown():
            p.fillPath(shape,ink(self.c.title,.12))


class _EmptyDevice(QWidget):
    def __init__(self, picker):
        super().__init__(picker.body)
        self.c = c = picker.c
        t = picker.t
        english = c.language == "en"
        details = layout(self, margin=(60,0,8,0), spacing=4)
        details.addStretch()
        main = label(t("未发现可录制设备","No Recordable Device Found"),c.title,13,500)
        detail = label(t("连接数据线，并在设备上完成解锁与信任",
                         "Connect a cable, then unlock and trust this Mac on the device"),
                       c.secondary,11.5,400,True)
        _tracking(detail,.2 if english else -.45)
        main.setFixedHeight(16)
        if english:
            # Keep the original baselines with room for antialiasing on the
            # last line at 125% display scale.
            main.setContentsMargins(0,2,0,0)
        detail.setFixedHeight(30 if english else 14)
        details.addWidget(main)
        details.addWidget(detail)
        details.addStretch()

    def paintEvent(self, event):
        y = self.height()/2
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(rounded_path(QRectF(8,y-20,40,40), 11), QColor(self.c.wash))
            glyph(p, "phone", 28, y, 25, self.c.focus)


class _Rescan(_DeviceButton):
    def draw(self, p):
        if self.isEnabled():
            super().draw(p)
            return
        side = 13 if self.text() else 14
        color = self.c.secondary if self.text() else self.c.focus
        # Like the original ActivityRing, retain the neighboring label's position.
        self.draw_background(p)
        p.setFont(self.font())
        width = p.fontMetrics().horizontalAdvance(self.text())
        left = (self.width()-side-(width+self.gap if width else 0))/2
        if width:
            p.setPen(QColor(self.c.title))
            p.drawText(QRectF(left+side+self.gap,0,width+1,self.height()),
                       Qt.AlignmentFlag.AlignVCenter, self.text())
        arc = _activity_arc(color, 2 if self.devicePixelRatioF() > 1 else 1)
        p.translate(left+side/2,self.height()/2)
        if not self.c.reduced:
            p.rotate(((monotonic()-self.started) % .85)*360/.85)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(-side/2,-side/2,side,side), arc)


class DevicePicker(Surface):
    topic = "device"
    dissolve = True
    stroke_card = False

    def __init__(self, shell, anchor):
        t, c = shell.t, shell.theme
        title = t("选择要录制的设备", "Choose a Device to Record")
        super().__init__(shell,358,194,parent=anchor.window(),radius=14,title=title)
        self.setObjectName("cn.laogou.dogsc.device-picker")
        self.anchor = anchor
        self.focus_index = -1
        self.devices, self.rows = [], []
        self.selected_id = None
        self._loading = self._refresh_pending = False
        english = c.language == "en"
        self.title = label(title,c.title,15,600)
        _tracking(self.title,-.05 if english else -.35)
        if english:
            self.title.setContentsMargins(0,0,0,2)
        self.title.setParent(self.body)
        self.dismissed.connect(lambda: shell.menu_closed(self))
        self.dismissed.connect(anchor.update)
        self.error = ""
        rescan = t("重新扫描", "Rescan")
        self.refresh = _Rescan(c,"","line:refresh",self.rescan,parent=self.body,tip=rescan,
                               name="device.refresh",width=28,height=28,radius=14,isize=15)
        self.cancel = _DeviceButton(c,"","line:close",self.close,parent=self.body,
                             name="device.cancel",tip=t("按 Esc 取消","Press Esc to Cancel"),
                             width=28,height=28,radius=14,isize=13)
        self.cancel.setAccessibleName(t("取消","Cancel"))
        self.empty = _EmptyDevice(self)
        self.scroll = QScrollArea(self.body)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        # On overflowing lists the native ScrollView reserves 17 pt. Keep
        # that gutter even while the scroll thumb's ink is at rest.
        self.scroll.setStyleSheet(
            "QScrollArea{border:0;background:transparent;}"
            "QScrollBar:vertical{width:17px;}"
            "QScrollBar::handle:vertical{margin:0 5px;border-radius:3px;background:transparent;}"
            f"QScrollBar::handle:vertical:hover,QScrollBar::handle:vertical:pressed{{background:{c.mark};}}")
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll = ui_motion.Motion(self,"snappy",lambda value: self.scroll.verticalScrollBar().setValue(round(value)))
        self.hint = QWidget(self.body)
        box = layout(self.hint,horizontal=True,spacing=8)
        arrows = label("↑ ↓",c.secondary,12,500)
        _tracking(arrows,-1.6)
        arrows.setFixedWidth(23)
        box.addWidget(arrows)
        hint = label(t("选择设备","Select device"),c.secondary,11.5,400)
        _tracking(hint,.35 if english else -.45)
        if english:
            hint.setContentsMargins(0,0,0,2)
        hint.setMinimumWidth(hint.sizeHint().width()+2)
        box.addWidget(hint)
        box.addStretch()
        self.start = _DeviceButton(c,t("开始录制","Start Recording"),"record.circle",self.confirm,
                            parent=self.body,name="device.start",kind="primary",
                            size=13.5,weight=500,isize=14,gap=8,padding=16,radius=8,height=32)
        self.start.setToolTip("Ctrl+R")
        self.scan = _Rescan(c,rescan,"line:refresh",self.rescan,parent=self.body,
                            name="device.rescan",kind="sheet",size=13.5,weight=500,isize=13,
                            gap=7,padding=12,radius=8,height=32)
        # RecorderPickers v0.4.3, device-selected and device-empty. The
        # right-hand 20 pt margin is the same in both languages.
        self.start.setFixedWidth(155 if english else 108)
        self.scan.setFixedWidth(91 if english else 98)
        for button in (self.start,self.scan):
            _tracking(button,-.15)
        self._rescan_timer = QTimer(self, singleShot=True, interval=300)
        self._rescan_timer.timeout.connect(self._hardware_changed)
        self._arrange()

    def open(self):
        # Match the selector's two-window local key monitor. Installing on
        # these widgets also handles focused controls which consume arrows
        # before an event can bubble to their window.
        owner = self.anchor.window()
        owner.installEventFilter(self)
        for panel in (self, owner):
            for child in panel.body.findChildren(QWidget):
                if child.window() is panel:
                    child.installEventFilter(self)
        self.present(True)
        self.anchor.update()
        self.rescan()

    def _arrange(self):
        bar = self.anchor.window()
        frame = bar.card() if hasattr(bar,"card") else global_rect(bar)
        work = screen_for(frame.center()).availableGeometry()
        card = framing.place("device",work,frame,len(self.devices)).toRect()
        found = bool(self.devices)
        w,h = card.width(),card.height()
        self.card_size(w,h)
        self.place(card.topLeft())
        self.title.setGeometry(22,14,w-(100 if found else 68),36)
        self.refresh.move(w-74,18)
        self.cancel.move(w-42,18)
        self.empty.setGeometry(14,50,w-28,h-114)
        self.scroll.setGeometry(self.empty.geometry())
        self.start.move(w-20-self.start.width(),h-49)
        self.scan.move(w-20-self.scan.width(),h-49)
        self.hint.setGeometry(20,h-49,self.start.x()-24,32)
        for widget in (self.refresh,self.scroll,self.hint,self.start):
            widget.setVisible(found)
        self.empty.setVisible(not found)
        self.scan.setVisible(not found)
        self.start.setEnabled(self.selected_id is not None and not self._loading)

    def eventFilter(self, watched, event):
        if self.shell._device_panel is self:
            kind = event.type()
            if (kind in (QEvent.Type.Move,QEvent.Type.Resize,QEvent.Type.ScreenChangeInternal,
                         QEvent.Type.DevicePixelRatioChange) and watched is self.anchor.window()):
                self._arrange()
            elif kind == QEvent.Type.KeyPress and self.shell.popup is self and self._handle_key(event):
                return True
        return super().eventFilter(watched, event)

    def nativeEvent(self, event_type, message):
        if hasattr(self, "_rescan_timer") and device_inventory_changed(event_type,message):
            self._rescan_timer.start()
        return super().nativeEvent(event_type, message)

    def _hardware_changed(self):
        if self.shell._device_panel is not self:
            return
        if self._loading:
            self._refresh_pending = True
        else:
            self.rescan()

    def rescan(self):
        if self._loading or self.shell._device_panel is not self:
            return
        self._loading = True
        self.start.setEnabled(False)
        for button in (self.scan,self.refresh):
            button.started = monotonic()
            button.setEnabled(False)
        self.shell.jobs.run(self.shell.backend.list_cameras, self._discovered, catalogue=True)

    def _discovered(self, devices, error):
        if self.shell._device_panel is not self:
            return
        self._loading = False
        self.error = str(error) if error else ""
        self.scan.setEnabled(True)
        self.refresh.setEnabled(True)
        self.update_devices(devices or ())
        if self._refresh_pending:
            self._refresh_pending = False
            self.rescan()

    def update_devices(self, devices):
        self._scroll.stop()
        self.devices = list(devices)
        self.rows = []
        if self.devices:
            host = QWidget()
            choices = layout(host, margin=(0,2,0,2), spacing=4)
            for device in self.devices:
                button = _DeviceRow(self,device)
                button.installEventFilter(self)
                self.rows.append(button)
                choices.addWidget(button)
            self.scroll.setWidget(host)
            host.setAutoFillBackground(False)
        else:
            old = self.scroll.takeWidget()
            if old:
                old.deleteLater()
        self._arrange()
        self.select_id(self.selected_id, animated=False)

    def select_id(self, device_id, *, animated=True):
        self.focus_index = next((i for i,d in enumerate(self.devices) if d.id == device_id),-1)
        self.selected_id = device_id if self.focus_index >= 0 else None
        for index,button in enumerate(self.rows):
            button.select(self.focus_index == index, animated=animated)
        if self.focus_index >= 0:
            previous = self.scroll.verticalScrollBar().value()
            self.scroll.ensureWidgetVisible(self.rows[self.focus_index], 0,2)
            target = self.scroll.verticalScrollBar().value()
            self._scroll.stop()
            if animated and not self.c.reduced and target != previous:
                self._scroll.play(target,start=previous)
        self.start.setEnabled(self.focus_index >= 0 and not self._loading)

    def confirm(self):
        if self._loading or self.shell.popup is not self or self.shell.phase != "setup":
            return
        device = next((d for d in self.devices if d.id == self.selected_id),None)
        if device is None:
            return
        self.shell.capture_chosen(Target("device",device.id,device.name))

    def tick(self):
        if self._loading and not self.c.reduced:
            (self.refresh if self.devices else self.scan).update()

    def _handle_key(self, event):
        key, modifiers = event.key(), event.modifiers()
        if key == K.Key_R and modifiers == Qt.KeyboardModifier.ControlModifier:
            if not event.isAutoRepeat():
                self.confirm()
        elif modifiers not in (Qt.KeyboardModifier.NoModifier,Qt.KeyboardModifier.KeypadModifier):
            return False
        elif key == K.Key_Escape:
            self.close()
        elif key in (K.Key_Down,K.Key_Up):
            if self.devices:
                pos = self.focus_index
                if pos < 0 and key == K.Key_Up:
                    pos = len(self.devices)
                pos = max(0,min(len(self.devices)-1,pos+(1 if key == K.Key_Down else -1)))
                self.select_id(self.devices[pos].id)
        elif key in (K.Key_Return,K.Key_Enter) and self.focus_index >= 0:
            if not event.isAutoRepeat():
                self.confirm()
        else:
            return False
        event.accept()
        return True

    def keyPressEvent(self, event):
        if not self._handle_key(event):
            super().keyPressEvent(event)
