"""Small non-native floating surfaces and controls used throughout the recorder."""
from __future__ import annotations

from math import floor

from PySide6.QtCore import (
    QElapsedTimer, QEvent, QPoint, QPointF, QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QFontMetricsF, QGuiApplication, QPainter, QPen, QPixmap, QTextBlockFormat, QTextCursor,
    QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton, QHBoxLayout, QLabel, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from .geometry import clamp
from .label_metrics import HEADINGS, WIDTHS
from .paint import daylight, font, glyph, ink, rounded_path
from ui_fonts import ui_width
from ui_popups import POPOVER_FLAGS
import ui_motion
import ui_segment

CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
TOOL = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
POPUP = POPOVER_FLAGS | Qt.WindowType.WindowStaysOnTopHint
WINDOW = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
NO_PEN = Qt.PenStyle.NoPen
WA = Qt.WidgetAttribute


def screen_for(point=None):
    return QGuiApplication.screenAt(point if point is not None else QCursor.pos()) or QGuiApplication.primaryScreen()


def global_rect(widget):
    return QRect(widget.mapToGlobal(QPoint()), widget.size())


def device_inventory_changed(event_type, message):
    """Inspect only a WM_DEVICECHANGE event code, never its device payload."""
    if bytes(event_type) != b"windows_generic_MSG" or not message:
        return False
    from ctypes.wintypes import MSG
    msg = MSG.from_address(int(message))
    return msg.message==0x0219 and msg.wParam in (7,0x8000,0x8004)


def within(left, top, width, height, work, margin=6):
    x = clamp(round(left), work.left()+margin, work.right()+1-width-margin)
    y = clamp(round(top), work.top()+margin, work.bottom()+1-height-margin)
    return QPoint(x, y)


def layout(parent=None, *, horizontal=False, margin=0, spacing=0):
    box = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    box.setContentsMargins(*(margin if isinstance(margin, tuple) else (margin,)*4))
    box.setSpacing(spacing)
    return box


def label(text, color, size=13, weight=500, wrap=False):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(wrap)
    result.setFont(font(size, weight))
    result.setStyleSheet("background:transparent;color:" + color + ";border:none;")
    return result


def text_line(text, color, size, weight, height):
    """A single AppKit line box independent of the fallback font's line spacing."""
    result = label(text, color, size, weight)
    result.setFixedHeight(height)
    result.setAlignment(LEFT)
    return result


def measured_face(face,text,advance):
    """Apply a measured AppKit advance to the installed Qt face."""
    if advance and text:
        width=QFontMetricsF(face).horizontalAdvance(text)
        face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,(advance-width)/len(text))
    return face


def measured_line(widget, height, *, fixed=True, width=None):
    """Apply a single stock label's width without clipping the local face."""
    text = widget.text()
    width = WIDTHS.get((text,height)) if width is None else width
    if width is None:
        return None
    widget.ensurePolished()
    face = widget.font()
    advance = QFontMetricsF(face).horizontalAdvance(text)
    if advance>width:
        # Retain all glyphs, including mixed Latin/CJK captions. An unrelated
        # fallback that would need excessive compression uses natural sizing.
        step = (width-advance)/len(text)
        if step < -.7:
            return None
        original = QFont(face)
        face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,floor(step*64)/64)
        widget.setFont(face)
        if QFontMetricsF(widget.font()).horizontalAdvance(text)>width+.01:
            widget.setFont(original)
            return None
    if fixed:
        widget.setFixedSize(width,height)
    return width


def group_heading(mark, caption, height=17):
    """One header label including the stock icon's optical leading edge."""
    if not mark or caption.text() not in HEADINGS:
        return None
    inset, width = HEADINGS[caption.text()]
    offset = mark.width()+7-inset
    if measured_line(caption,17,fixed=False,width=width-offset) is None:
        return None
    holder = QWidget()
    holder.setFixedSize(inset+width,height)
    caption.setParent(holder)
    caption.setAlignment(LEFT)
    caption.setContentsMargins(offset,0,0,0)
    caption.setGeometry(inset,(height-17+1)//2,width,17)
    mark.setParent(holder)
    mark.move(0,(height-mark.height())//2)
    return holder


def editor_slider(c, minimum, maximum, value, reset):
    """EditorSlider rail and 7 pt thumb inset shared by the camera and memo."""
    from studio.theme import SeekSlider
    slider = SeekSlider(minimum, maximum, value, default=reset)
    slider.setFixedHeight(28)
    rail = "#383B40" if c.dark else "#DDDEDF"
    slider.setStyleSheet(
        f"QSlider::groove:horizontal {{height:3px;border-radius:1px;background:{rail};}}"
        f"QSlider::sub-page:horizontal {{background:{c.accent};border-radius:1px;}}"
        "QSlider::handle:horizontal {width:12px;height:12px;margin:-6px 0 -5px 0;"
        "background:white;border-radius:7px;border:1px solid rgba(24,28,36,30);}"
        "QSlider::handle:horizontal:hover,QSlider::handle:horizontal:focus {border-color:rgba(24,28,36,72);}")
    return slider


def clear_layout(box):
    while box.count():
        item = box.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# Preserve the stock accessibility identifiers independently of Python's
# stable QObject names, which are also used by commands and saved UI tests.
_ACCESS_IDS = {
    "recorder.drag": "recorder.window-drag-grip",
    "recorder.pause": "recorder.recording.pause-resume",
    "recorder.stop": "recorder.recording.stop",
    "recorder.memo": "recorder.memo.toggle",
    "recorder.more": "recorder.config.recording-more",
    "recorder.warning": "recorder.config.recording-quality",
    "review.again": "recording.completion.again",
    "review.save": "recording.completion.save",
    "review.edit": "recording.completion.edit",
    "settings.guide": "settings.first-launch-guide",
    "settings.support": "settings.about.support",
}


def set_name(w, name, title=None):
    w.setObjectName(name)
    w.setAccessibleIdentifier(_ACCESS_IDS.get(name, name))
    if title is not None:
        w.setAccessibleName(title)
        w.setToolTip(title)
    return w


def formatted_time(seconds):
    n = max(0, int(seconds))
    return (f"{n//3600:d}:" if n >= 3600 else "") + f"{n//60%60:02d}:{n%60:02d}"


def animate(owner, duration, fn):
    animator = QVariantAnimation(owner)
    animator.setStartValue(0.)
    animator.setEndValue(1.)
    animator.setDuration(duration)
    animator.valueChanged.connect(fn)
    return animator


def key_press(event, *keys):
    return event.key() in keys and not event.isAutoRepeat()


def _over_fullscreen(window):
    """Avoid leaving a full-screen app on the monitor hosting the recorder."""
    if QGuiApplication.platformName() != "windows":
        return False
    import ctypes as ct
    from ctypes import wintypes as wt
    import os

    class MonitorInfo(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("monitor", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]

    user = ct.WinDLL("user32")
    user.GetForegroundWindow.restype = wt.HWND
    user.GetShellWindow.restype = wt.HWND
    user.MonitorFromWindow.restype = wt.HANDLE
    hwnd = wt.HWND(user.GetForegroundWindow())
    pid = wt.DWORD()
    if (not hwnd or not user.GetWindowThreadProcessId(hwnd, ct.byref(pid)) or pid.value == os.getpid()
            or user.IsIconic(hwnd) or hwnd.value == user.GetShellWindow()):
        return False
    handle = user.MonitorFromWindow(hwnd, 2)
    if not handle or handle != user.MonitorFromWindow(wt.HWND(int(window.winId())), 2):
        return False
    info, client, origin = MonitorInfo(), wt.RECT(), wt.POINT()
    info.size = ct.sizeof(info)
    if not (user.GetMonitorInfoW(wt.HANDLE(handle), ct.byref(info)) and
            user.GetClientRect(hwnd, ct.byref(client)) and user.ClientToScreen(hwnd, ct.byref(origin))):
        return False
    rect = info.monitor
    return (origin.x <= rect.left and origin.y <= rect.top and
            origin.x + client.right >= rect.right and origin.y + client.bottom >= rect.bottom)


class Surface(QWidget):
    """A measured card and transparent outsets so the shadow doesn't change layout."""
    moved = Signal()
    dismissed = Signal()
    dissolve = False
    readable_at_rest = False

    def __init__(self, shell, width, height, *, radius=14, flags=TOOL, parent=None, pad=17, title="DogSC"):
        super().__init__(parent, flags | Qt.WindowType.NoDropShadowWindowHint)
        self.shell = shell
        self.t = shell.t
        self.c = shell.theme
        self.pad = pad
        self.radius = radius
        self.bg = None
        self.setAttribute(WA.WA_TranslucentBackground)
        self.setWindowTitle(title)
        self.setFont(font())
        self.setStyleSheet(self.c.style())
        self.body = QWidget(self)
        self._moving = None
        self._shadow = None
        self.excluded = False
        self._transition = None
        self.card_size(width, height)

    def card_size(self, width, height):
        self.setFixedSize(width + 2*self.pad, height + 2*self.pad)
        self.body.setGeometry(self.pad, self.pad, width, height)
        self._shadow = None

    def card(self):
        return QRect(self.pos() + QPoint(self.pad, self.pad), self.body.size())

    def place(self, point):
        self.move(point - QPoint(self.pad, self.pad))

    def center(self, screen=None):
        work = (screen or screen_for()).availableGeometry()
        self.place(work.center() - self.body.rect().center())

    def dock(self, target, gap=8, prefer_top=False, margin=6, center=None):
        work = screen_for(target.center()).availableGeometry()
        w, h = self.body.width(), self.body.height()
        above = target.top() - gap - h
        below = target.bottom() + 1 + gap
        y = above if ((prefer_top and above >= work.top() + margin)
                      or below + h > work.bottom() + 1 - margin) else below
        x = (center if center is not None else target.center().x()+.5) - w / 2
        self.place(within(x, y, w, h, work, margin))

    def allows_activation(self):
        if self in (getattr(self.shell, "bar", None), getattr(self.shell, "review", None),
                    getattr(self.shell, "settings_dialog", None)):
            return not _over_fullscreen(self)
        return True

    def present(self, activate=False):
        activate = activate and self.allows_activation()
        self.setAttribute(WA.WA_ShowWithoutActivating, not activate)
        enter = (self.dissolve and not self.c.reduced and not self.isVisible()
                 and not self.shell.intro and not self.isMinimized() and not self.isFullScreen())
        if enter:
            self.setWindowOpacity(0.)
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        if enter:
            self._window_dissolve(True)

    def _window_dissolve(self,enter):
        """WindowDissolve.Progress, evaluated by the upstream Swift function."""
        self._end_dissolve()
        if not enter:
            self.setAttribute(WA.WA_TransparentForMouseEvents,True)
        duration, tolerance = (.18,.32) if enter else (.15,.16)
        interval = 1/max(60,min(240,self.screen().refreshRate() or 60))
        origin = self.windowOpacity()
        timer = self._transition = QTimer(self,interval=round(1000*interval))
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        clock = QElapsedTimer()
        elapsed = 0.
        last = None
        def frame():
            nonlocal elapsed,last
            now = clock.nsecsElapsed()/1e9
            elapsed += min(1/40.,interval if last is None else max(0.,now-last))
            last = now
            if self.c.reduced or now>=duration+tolerance or elapsed>=duration:
                self._end_dissolve()
                if not enter:
                    self.hide()
                    self.setAttribute(WA.WA_TransparentForMouseEvents,False)
                self.setWindowOpacity(1.)
                return
            value = ui_motion.window_opacity(enter,elapsed/duration)
            self.setWindowOpacity(origin+(1-origin)*value if enter else origin*value)
        timer.timeout.connect(frame)
        clock.start()
        timer.start()

    def _end_dissolve(self):
        if self._transition:
            self._transition.stop()
            self._transition.deleteLater()
            self._transition = None

    def showEvent(self, ev):
        super().showEvent(ev)
        self.sync_capture_policy()

    def sync_capture_policy(self):
        # Display affinity applies to every screenshot tool on Windows. Only
        # opt in non-sensitive UI. Camera previews and notes stay protected.
        if self.readable_at_rest and self.shell.phase in ("idle", "home", "setup"):
            if self.excluded and self.shell.exclude(self, enabled=False):
                self.excluded = False
        else:
            self.excluded = self.shell.exclude(self)

    def hideEvent(self, ev):
        if self._transition:
            self._end_dissolve()
            self.setAttribute(WA.WA_TransparentForMouseEvents,False)
            self.setWindowOpacity(1.)
        super().hideEvent(ev)
        self.dismissed.emit()

    def moveEvent(self, ev):
        super().moveEvent(ev)
        self.moved.emit()

    def drag_start(self, evt):
        if evt.button() == Qt.MouseButton.LeftButton:
            self._moving = evt.globalPosition().toPoint() - self.card().topLeft()
            evt.accept()

    def drag_move(self, evt):
        if self._moving is not None and evt.buttons() & Qt.MouseButton.LeftButton:
            pos = evt.globalPosition().toPoint()
            desired = pos - self._moving
            self.place(within(desired.x(), desired.y(), self.body.width(), self.body.height(),
                              screen_for(pos).availableGeometry(), margin=0))
            evt.accept()

    def drag_end(self, evt):
        self._moving = None
        evt.accept()

    def mousePressEvent(self, ev):
        if (self.windowType() == Qt.WindowType.Popup
                and not self.body.geometry().contains(ev.position().toPoint())):
            self.close()
            ev.accept()
        else:
            super().mousePressEvent(ev)

    def reink(self):
        self._shadow = None
        self.setStyleSheet(self.c.style())
        self.update()

    def _draw_shadow(self):
        dpr = self.devicePixelRatioF()
        image = QPixmap(round(self.width()*dpr), round(self.height()*dpr))
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.body.geometry())
        for growth in range(0, self.pad-3):
            a = (1 - growth/(self.pad-3))**1.72
            b = r.adjusted(-growth, -growth + 3, growth, growth + 3)
            p.fillPath(rounded_path(b, self.radius + growth), ink("#000000", (.088 if self.c.dark else .032)*a))
        p.end()
        self._shadow = image

    def paintEvent(self, ev):
        if self.pad > 4 and (self._shadow is None or self._shadow.devicePixelRatioF() != self.devicePixelRatioF()):
            self._draw_shadow()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._shadow is not None:
            p.drawPixmap(0, 0, self._shadow)
        framed = getattr(self, "stroke_card", True)
        r = QRectF(self.body.geometry())
        if framed:
            r.adjust(.5, .5, -.5, -.5)
        shape = rounded_path(r, self.radius)
        p.fillPath(shape, QColor(self.bg or self.c.tools))
        if framed:
            p.strokePath(shape, QPen(ink(self.c.title, .13), 1))
        p.end()


class DragGrip(QWidget):
    def __init__(self, owner: Surface):
        super().__init__(owner.body)
        self.owner = owner
        set_name(self, "recorder.drag", owner.t("拖动录制条", "Move recorder"))
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def enterEvent(self, ev):
        self.update()

    def leaveEvent(self, ev):
        self.update()

    def mousePressEvent(self, e):
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.owner.drag_start(e)

    def mouseMoveEvent(self, e):
        self.owner.drag_move(e)

    def mouseReleaseEvent(self, e):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.owner.drag_end(e)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        holding = self.underMouse()
        color = ink(self.owner.c.accent if holding else self.owner.c.mark,1 if holding else .72)
        for i, length in enumerate((13,9)):
            h = length+(3 if holding else 0)
            p.fillPath(rounded_path(QRectF(self.width()/2-2.85+i*4.1,(self.height()-h)/2,1.6,h),.8),color)
        p.end()


class Action(QAbstractButton):
    """QAbstractButton keeps mouse, focus, keyboard and accessibility paths in sync."""
    def __init__(self, c, text="", icon="", fn=None, *, parent=None,
                 name=None, kind="plain", size=13, weight=500, height=34, width=None,
                 isize=16, radius=9, leading=False, padding=10, gap=7,
                 detail="", trailing="", tip=None, focus=True, trailing_size=15, detail_size=12):
        super().__init__(parent)
        self.c = c
        self.kind = kind
        self.icon_name = icon
        self.isize = isize
        self.radius = radius
        self.leading = leading
        self.padding = padding
        self.gap = gap
        self.detail = detail
        self.trailing = trailing
        self.trailing_size, self.detail_size = trailing_size, detail_size
        self.muted = False
        self.color = None
        self.icon_color = None
        self.active = False
        self._hover = False
        self._engaged = False
        self._press = None
        self.setText(text)
        self.setFont(font(size, weight))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if focus else Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(height)
        if width is not None:
            self.setFixedWidth(width)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if name:
            set_name(self, name)
        self.setAccessibleName(tip or text)
        if tip:
            self.setToolTip(tip)
        if fn is not None:
            self.clicked.connect(lambda checked=False: fn())

    def recorder_feedback(self,style="plain"):
        """Use RecorderPressFeedback only on controls using that Swift modifier."""
        if self._press is not None:
            return self
        self._press_style = style
        self._press = ui_motion.Motion(self,"barDown",lambda _:self.update())
        self.pressed.connect(lambda:self._set_pressed(True))
        self.released.connect(lambda:self._set_pressed(False))
        return self

    def recorder_hover(self, curve, opacity):
        """Native RecorderMenuButtonNSView or SwiftUI RecorderChoiceRow wash."""
        self._wash = ui_motion.Motion(self,curve,lambda _:self.update())
        self._wash_alpha = opacity
        return self

    def _hover_changed(self,inside):
        if hasattr(self,"_wash"):
            target = float(inside and self.isEnabled())
            self._wash.play(target,start=target if self.c.reduced or not self.isVisible() else None)

    def _set_pressed(self,down):
        motion = self._press
        motion.name = ("snappy" if self._press_style=="pill" else "contact" if self._press_style=="save"
                       else "barDown" if down else "barUp")
        value = float(down and self.isEnabled())
        motion.play(value,start=value if self.c.reduced or not self.isVisible() else None)

    def sizeHint(self):
        w = ui_width(self.font(),self.text())
        if self.icon_name:
            w += self.isize + (self.gap if self.text() else 0)
        if self.trailing:
            w += self.trailing_size + self.gap
        if self.detail:
            w += self.fontMetrics().horizontalAdvance(self.detail) + self.gap
        return QSize(w + self.padding*2, self.height())

    def enterEvent(self, e):
        self._hover = True
        self._hover_changed(True)
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self._hover_changed(False)
        self.update()
        super().leaveEvent(e)

    def focusInEvent(self, e):
        self._engaged = e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                       Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e):
        self._engaged = False
        super().focusOutEvent(e)
        self.update()

    def keyPressEvent(self, e):
        if (e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
                and e.modifiers() not in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)):
            # Modified presses belong to the focused window's shortcuts. In
            # particular, the prompter can own Ctrl+Return above a take key.
            e.ignore()
            return
        if key_press(e, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._engaged:
            self.click()
            e.accept()
            return
        super().keyPressEvent(e)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(getattr(self,"view_opacity",1.) *
                     (1. if self.isEnabled() else getattr(self,"disabled_opacity",.43)))
        if hasattr(self,"_wash") and self.isEnabled() and self._wash.current:
            p.fillPath(rounded_path(QRectF(self.rect()), self.radius),
                       ink(self.c.title,self._wash_alpha*clamp(self._wash.current,0.,1.)))
        k = 1.
        if self._press is not None:
            amount = self._press.current if self.isEnabled() else 0.
            if self._press_style=="plain":
                p.setOpacity(p.opacity()*min(1.,1-.38*amount))
            if not self.c.reduced and not ui_motion.reduced():
                k = 1-(.04 if self._press_style=="pill" else .02 if self._press_style=="save" else .08)*amount
        elif self.isDown() and not self.c.reduced and not getattr(self,"track_only",False):
            k = .945 if self.width() < 120 else .982
        if k != 1.:
            p.translate(self.width()/2, self.height()/2)
            p.scale(k, k)
            p.translate(-self.width()/2, -self.height()/2)
        self.draw(p)
        if self._engaged and self.hasFocus():
            self.draw_focus(p)
        p.end()

    def draw_focus(self, p):
        p.strokePath(rounded_path(QRectF(self.rect()).adjusted(1, 1, -1, -1), self.radius),
                     QPen(ink(self.c.inverse if self.kind == "primary" else self.c.focus, .8), 1.5))

    @staticmethod
    def _choice_text(text, width, face):
        """RecorderChoiceRow allows two lines per field with tail truncation."""
        fm = QFontMetrics(face)
        lines = []
        if fm.horizontalAdvance(text)>width:
            layout = QTextLayout(text,face)
            option = QTextOption()
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            first = layout.createLine()
            first.setLineWidth(width)
            split = first.textLength()*2  # QTextLine offsets are UTF-16 units.
            layout.endLayout()
            content = text.encode("utf-16-le")
            lines.append(content[:split].decode("utf-16-le").rstrip())
            text = content[split:].decode("utf-16-le").lstrip()
        if text:
            lines.append(fm.elidedText(text,Qt.TextElideMode.ElideRight,width))
        return lines

    def set_choice_title(self, width):
        self._title_lines = self._choice_text(self.text(),width,self.font())
        self.setFixedHeight(max(36,14+len(self._title_lines)*16))

    def set_subtitle(self, text, width):
        self.setAccessibleDescription(text)
        self._subtitle_face = font(11,400)
        self._subtitle_face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.475 if text.isascii() else .15)
        self._subtitle = self._choice_text(text,width,self._subtitle_face)
        self.setFixedHeight(max(36,7+16+2+len(self._subtitle)*14+7))

    def draw_background(self, p):
        c = self.c
        shape = rounded_path(QRectF(self.rect()), self.radius)
        if self.kind == "primary":
            p.fillPath(shape, QColor(c.accent))
        elif self.kind == "sheet":
            p.fillPath(shape, ink(c.title, .045))
        elif self.kind == "soft":
            p.fillPath(shape, ink(c.title, .058))
        elif self.kind == "close":
            p.fillPath(shape, ink(c.title, .08))
        elif self.kind == "card":
            p.fillPath(shape, QColor(c.raised))
            if getattr(self, "raised_thumb", False):
                p.strokePath(rounded_path(QRectF(self.rect()).adjusted(.325,.325,-.325,-.325),self.radius),
                             QPen(ink(c.title,.055),.65))
        elif self.active or self.isChecked():
            p.fillPath(shape, ink(c.accent, .10))
        if not hasattr(self, "_wash") and (self.isDown() or self._hover):
            p.fillPath(shape, ink("#000000" if self.kind == "primary" else c.title,
                                  .11 if self.isDown() else .06))

    def draw(self, p):
        self.draw_background(p)
        c = self.c
        color = (self.color or (c.inverse if self.kind == "primary" else
                 c.signal if self.kind == "danger" else
                 c.accent if self.active or self.isChecked() else
                 c.mark if self.muted else c.secondary if self.kind == "quiet" else c.title))
        label = self.text()
        p.setFont(self.font())
        fm = p.fontMetrics()
        column = getattr(self, "icon_width", self.isize)
        ico = (column + (self.gap if label else 0)) if self.icon_name else 0
        width = fm.horizontalAdvance(label)
        left = self.padding if self.leading else max(0, (self.width()-ico-width)/2)
        if self.icon_name:
            glyph(p, self.icon_name, left+column*.5, self.height()/2,
                  self.isize, self.icon_color or color, self.muted)
        left += ico
        right = self.width() - (self.padding if self.leading else 0)
        if self.trailing:
            p.save()
            p.translate(right-self.trailing_size/2,self.height()/2)
            p.rotate(getattr(self,"trailing_angle",0.))
            glyph(p, self.trailing,0,0,self.trailing_size,
                  color if self.kind == "primary" else getattr(self,"trailing_color",c.mark))
            p.restore()
            right -= self.trailing_size + self.gap
        if self.detail:
            p.setFont(font(self.detail_size, 500))
            p.setPen(QColor(c.secondary if self.kind != "primary" else c.inverse))
            detail = p.fontMetrics().elidedText(self.detail, Qt.TextElideMode.ElideMiddle,
                                                max(0, int(right - left - width - self.gap)))
            p.drawText(QRectF(left, 0, right-left, self.height()), RIGHT, detail)
            right -= p.fontMetrics().horizontalAdvance(detail) + self.gap
        if label:
            p.setFont(self.font())
            p.setPen(QColor(color))
            title_lines = getattr(self,"_title_lines",())
            if len(title_lines)>1:
                for index,line in enumerate(title_lines):
                    p.drawText(QRectF(left,7+index*16,max(0.,right-left),16),LEFT,line)
                return
            shown = fm.elidedText(label, getattr(self,"elide",Qt.TextElideMode.ElideRight), max(0, int(right-left+1)))
            lines = getattr(self,"_subtitle",None)
            area = QRectF(left, 0, max(0., right-left+1), self.height())
            if lines:
                area.setY(7)
                area.setHeight(16)
            p.drawText(area, LEFT, shown)
            if lines:
                p.setFont(self._subtitle_face)
                p.setPen(QColor(c.mark))
                for index,line in enumerate(lines):
                    p.drawText(QRectF(left,25+index*14,area.width()-4,13),LEFT,line)


class WindowButton(Action):
    """Compact welcome controls or full-height camera title bar buttons."""
    labels = {"close": ("关闭", "Close"), "minimize": ("最小化", "Minimize"),
              "maximize": ("最大化", "Maximize"), "restore": ("还原", "Restore")}

    def __init__(self, window, action, callback, *, toolbar=False):
        name = window.objectName().rsplit(".", 1)[-1]+"."+action
        width, height = (38, 48) if toolbar else (window.px(12), window.px(14))
        super().__init__(window.c, parent=window.body, name=name, tip=window.t(*self.labels[action]),
                         width=width, height=height, focus=False, fn=callback)
        self.action = action
        self.toolbar = toolbar
        if toolbar:
            self.track_only = True
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_maximized(self, maximized):
        self.action = "restore" if maximized else "maximize"
        tip = self.c.t(*self.labels[self.action])
        self.setAccessibleName(tip)
        self.setToolTip(tip)
        self.update()

    def draw(self, p):
        if self.toolbar:
            self._draw_toolbar(p)
            return
        s = self.width()/12
        p.translate(self.width()/2-8*s,self.height()/2-8*s)
        p.scale(s, s)
        hovered = self.underMouse()
        if hovered:
            p.setPen(QPen(ink("#000000", .13), .7))
            p.setBrush(QColor("#FF5F57" if self.action == "close" else "#A6A6A6"))
            p.drawEllipse(QPointF(8, 8), 6, 6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ink("#000000", .6) if hovered else QColor(self.c.body), 1.2))
        if self.action == "close":
            p.drawLine(QPointF(5.5, 5.5), QPointF(10.5, 10.5))
            p.drawLine(QPointF(10.5, 5.5), QPointF(5.5, 10.5))
        else:
            p.drawLine(QPointF(4.5, 8), QPointF(11.5, 8))

    def _draw_toolbar(self, p):
        from engine.windows_chrome import caption_symbol
        color = QColor(self.c.body)
        if self.underMouse() or self.isDown():
            if self.action == "close":
                card = QRectF(self.parentWidget().rect()).translated(-self.x(), -self.y())
                p.setClipPath(rounded_path(card, self.window().radius))
                fill = QColor("#A32518" if self.isDown() else "#C42B1C")
                color = QColor("#FFFFFF")
            else:
                fill = ink("#FFFFFF" if self.c.dark else "#000000", .095 if self.isDown() else .064)
                color = QColor(self.c.title)
            p.fillRect(self.rect(), fill)
        caption_symbol(p, self.action, self.width()/2, self.height()/2, 18, color)


def place_window_buttons(window, top):
    for i, control in enumerate(reversed(window.window_buttons)):
        control.move(window.body.width()-window.px(8+20*i)-control.width(), window.px(top))


class AppearanceToggle(Action):
    def __init__(self, shell, name, parent=None, scale=1.):
        side = round(30*scale)
        super().__init__(shell.theme, icon="sun", fn=lambda: shell.set_appearance(
            "theme", "light" if self.c.dark else "dark"), parent=parent,
            width=side, height=side, padding=0, isize=round(18*scale), name=name)
        self.phase = ui_motion.Motion(self,"envelope",lambda _:self.update(),start=float(self.c.dark))
        self.reink()
        shell.appearance_changed.connect(self.reink)

    def reink(self):
        self.icon_name = "moon" if self.c.dark else "sun"
        self.color = self.c.body
        title = (self.c.t("切换为浅色外观", "Switch to light")
                 if self.c.dark else self.c.t("切换为深色外观", "Switch to dark"))
        self.setAccessibleName(title)
        self.setToolTip(title)
        end = float(self.c.dark)
        if self.c.reduced or not self.isVisible():
            self.phase.stop()
            self.phase.current = self.phase.end = end
        elif self.phase.end != end:
            self.phase.play(end)
        self.update()

    def draw(self,p):
        self.draw_background(p)
        daylight(p,self.width()/2,self.height()/2,self.isize,self.phase.current,self.c.body)


class Switch(Action):
    def __init__(self, c, text, value, changed, *, icon="", height=35, name=None, parent=None):
        self.tray = bool(name and name.startswith("menu."))
        if self.tray and height == 35:
            height = 34
        super().__init__(c, text, icon, height=height, name=name, parent=parent,
                         padding=8 if self.tray else 9, leading=True, isize=15)
        self.right_inset = 0 if self.tray and height==32 else None
        self.text_offset_y = 0
        if self.tray and height==34:
            self.setFont(font(13,400))
        self.track_only = True
        self.disabled_opacity = .45 if self.tray else .48
        self.setCheckable(True)
        self.setChecked(bool(value))
        if not hasattr(c, "_switch_runs"):
            c._switch_runs = {}
        self.film = ui_motion.SwitchFilm(self, c._switch_runs if name else None, name)
        self.toggled.connect(changed)

    def require_support(self, available):
        """A persisted option may still be switched off after losing support."""
        if not available:
            self.setEnabled(self.isChecked())
            self.toggled.connect(self.setEnabled)

    def draw(self, p):
        left = self.padding
        if self.icon_name:
            glyph(p, self.icon_name, left+(9 if self.tray else 7.5), self.height()/2,
                  13 if self.tray else 15, self.c.secondary)
            left += 28 if self.tray else 22
        p.setPen(QColor(self.c.title))
        p.setFont(self.font())
        tw = self.width() - self.padding - 38 - left
        if self.text() and tw > 0:
            p.drawText(QRectF(left, self.text_offset_y, tw, self.height()), LEFT,
                       p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, tw))
        p.setPen(NO_PEN)
        x = self.width() - (self.padding if self.right_inset is None else self.right_inset) - 31
        y = self.height()/2 - 9
        # RecorderInputToggleStyle forwards hover and focus but omits pressed.
        hovered = self.isEnabled() and self._hover
        pressed = self.isEnabled() and self.isDown() and not self.tray
        p.drawImage(QRectF(x-2,y-2,35,22),self.film.frame(self.c.dark,hovered,pressed))


class Segments(QWidget):
    def __init__(self, c, options, selected, changed, *, height=29, size=12, name=None, parent=None):
        super().__init__(parent)
        self.c = c
        self.items = {}
        self.changed = changed
        self.setFixedHeight(height)
        if name:
            self.setObjectName(name)
        self.editor_choice = name in ("studio.prompt.lines", "menu.camera_resolution")
        self.sheet = self.editor_choice or bool(name and name.startswith(("settings.", "menu.")))
        self.text_size = size
        self._selected = None
        self._departure = None
        self._travel = ui_motion.Motion(self,"snappy",lambda _:self.update(),start=1.)
        row = layout(self, horizontal=True, margin=2, spacing=2 if self.editor_choice else 0 if self.sheet else 1)
        for value, text in options:
            action = Action(c, text, fn=lambda v=value: self.select(v),
                            size=size, height=height-4, padding=4, radius=7 if self.sheet else 6,
                            name=f"{name}.{value}" if name else None)
            action.track_only = self.sheet
            if name=="menu.codec":
                action.recorder_feedback()
            row.addWidget(action, 1)
            self.items[value] = action
        self.select(selected, initial=True)

    def select(self, selected, initial=False):
        old = self._presented()
        previous = self._selected
        self._selected = selected
        for key, button in self.items.items():
            active = key == selected
            button.kind = "card" if active and not self.sheet else "plain"
            if self.editor_choice:
                button.setFont(font(self.text_size,600 if active else 500))
            button.color = (self.c.title if self.sheet else self.c.accent) if active else self.c.secondary
            button.setAccessibleDescription(self.c.t("已选择", "Selected") if active else "")
            button.update()
        if self.sheet and (initial or previous!=selected):
            self._travel.stop()
            self._departure = None
            if not initial and not self.c.reduced and self.isVisible() and not old.isEmpty():
                self._departure = old
                self._travel.play(start=0.)
            self.update()
        if not initial:
            self.changed(selected)

    def _presented(self):
        target = self.items.get(self._selected)
        if target is None:
            return QRectF()
        dst = QRectF(target.geometry())
        if self._departure is None or self.c.reduced or not self._travel.state().value:
            return dst
        return QRectF(*(a+(b-a)*self._travel.current
                        for a,b in zip(self._departure.getRect(),dst.getRect())))

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.sheet:
            ui_segment.track(p,self.rect(),self.c.dark)
            ui_segment.thumb(p,self._presented(),self.c.dark)
        else:
            p.fillPath(rounded_path(QRectF(self.rect()),8),ink(self.c.title,.07))
        p.end()


class ScriptEditor(QTextEdit):
    """RecorderMemoTextView with the same plain-text paragraph and line spacing."""
    def __init__(self, parent, c, size):
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self._palette = c
        self._size = 0
        self.document().setDocumentMargin(0)
        self.set_script_size(size)

    def setPlainText(self, text):
        super().setPlainText(text)
        self._paragraphs()
        self.document().clearUndoRedoStacks()
        self.document().setModified(False)

    def _paragraphs(self):
        fmt = QTextBlockFormat()
        # AppKit uses a system line box, +35% between lines and +50%
        # paragraph spacing. Plain pasted paragraphs inherit the same style.
        advance = round(self._size*1.2) + self._size*.35
        fmt.setLineHeight(advance,QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        fmt.setBottomMargin(self._size*.5)
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        # Font size changes must not trigger the prompter's editing/saving
        # handlers, interrupt auto-scroll, or change the insertion point.
        with QSignalBlocker(self):
            cursor.mergeBlockFormat(fmt)

    def set_script_size(self, size):
        if self._size == size:
            return
        self._size = size
        c = self._palette
        self.setFont(font(size,400))
        pad = max(2,round(15-size*.35))
        self.setStyleSheet(
            f"QTextEdit{{border:0;background:transparent;color:{c.title};"
            f"placeholder-text-color:{c.secondary};padding:{pad}px 19px 0}}"
            "QScrollBar:vertical{width:7px;border:0;background:transparent;margin:0;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
            "QScrollBar::handle:vertical{background:transparent;min-height:24px;border-radius:3px;}"
            f"QScrollBar::handle:vertical:hover{{background:{c.divider};}}")
        self._paragraphs()


class Level(QWidget):
    def __init__(self, c, parent=None, bars=4):
        super().__init__(parent)
        self.c = c
        self.bars = bars
        self.level = 0.
        self.enabled = False
        self.warning = False
        self._warning_text = ""
        self.wave = [0.]*44 if self.bars==44 else []
        if self.wave:
            self._sampling = True
            self._clock = QTimer(self,interval=50,timerType=Qt.TimerType.PreciseTimer)
            self._clock.timeout.connect(self._sample)
        self._meter = ui_motion.Motion(self,"level",lambda _:self.update())
        self.setAccessibleName(c.t("输入电平", "Input level"))
        self._describe()

    def _describe(self):
        if self.wave:
            return
        studio = getattr(self, "studio", False)
        description = self._warning_text or (
            self.c.t("麦克风实时音量", "Live Microphone Level") if studio or self.enabled
            else self.c.t("麦克风已关闭", "Microphone Off"))
        if self.toolTip() != description:
            self.setToolTip(description)
            self.setAccessibleName(self._warning_text or self.c.t("输入电平", "Input level"))
        # RecorderViews.signal uses .help for the normal meter. Keep the
        # description reserved for interruptions and CameraStudio's value.
        value = f"{self.level:.0%}" if studio and not self.warning else self._warning_text
        if self.accessibleDescription() != value:
            self.setAccessibleDescription(value)

    def _sample(self):
        # RecorderLevelWave only observes the existing level meter at 20 Hz.
        self.wave = self.wave[1:]+[self.level if self.enabled else 0.]
        self.update()

    def set_sampling(self,enabled):
        self._sampling=bool(enabled)
        if self._sampling and self.isVisible():
            if not self._clock.isActive():
                self._clock.start()
        else:
            self._clock.stop()

    def showEvent(self,event):
        super().showEvent(event)
        if self.wave and self._sampling:
            self._clock.start()

    def hideEvent(self,event):
        super().hideEvent(event)
        if self.wave:
            self._clock.stop()
            self.wave = [0.]*44

    def set_warning(self, text):
        if self._warning_text == text: return
        self._warning_text = text
        self.warning = bool(text)
        self._describe()
        self.update()

    def value(self, level, enabled):
        level = clamp(level,0.,1.) if enabled else 0.
        if self.level != level or self.enabled != enabled:
            self.level, self.enabled = level, enabled
            self._describe()
            if not self.wave and not getattr(self,"studio",False):
                self._meter.play(level,start=level if self.c.reduced or not self.isVisible() else None)
            if not self.wave:
                self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(getattr(self,"view_opacity",1.))
        if self.warning:
            glyph(p,"warning" if getattr(self,"studio",False) else "mic",
                  self.width()/2,self.height()/2,15,self.c.signal,not getattr(self,"studio",False))
        elif self.wave:
            width = max(1.,(self.width()-2.5*43)/44)
            p.setPen(NO_PEN)
            for index,value in enumerate(self.wave):
                h = max(2.5,self.height()*min(1.,1.5*value))
                color = self.c.accent if value>.03 else self.c.mark
                p.setBrush(ink(color,.35+.65*index/43))
                p.drawRoundedRect(QRectF(index*(width+2.5),(self.height()-h)*.5,width,h),
                                  width*.5,width*.5)
        elif getattr(self,"studio",False):
            level = self.level if self.enabled else 0.
            p.setPen(NO_PEN)
            for i in range(4):
                active = level > i/4+.02
                h = 12 if active else 4
                p.setBrush(QColor(self.c.accent) if active else ink(self.c.title,.18))
                p.drawRoundedRect(QRectF(i*7,(self.height()-h)/2,4,h),2,2)
        elif not self.enabled:
            glyph(p, "mic", self.width()/2, self.height()/2, 14, self.c.mark, True)
        else:
            response = (.62, 1., .8, .5, .9, .7, .55, .95)
            left = (self.width() - self.bars * 4.5 + 2) / 2
            level = self._meter.current
            p.setBrush(QColor(self.c.accent if level > .02 else self.c.mark))
            p.setPen(NO_PEN)
            for i in range(self.bars):
                h = 3 + 11 * clamp(level*1.6*response[i%8], 0, 1)
                p.drawRoundedRect(QRectF(left+i*4.5, (self.height()-h)/2, 2.5, h), 1.25, 1.25)
        p.end()


def divider(c, color=None):
    line = QWidget()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background:{color or c.divider};border:none;")
    return line
