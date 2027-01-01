"""Windows non-client frame for the editor's project and screening toolbars."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QRawFont
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QLineEdit, QSizePolicy, QStyle, QWidget,
)

from ui_motion import Motion
from .theme import STYLE_PAIRS, ink, row


def window_flags():
    # Retain WS_OVERLAPPEDWINDOW, including its native sizing border and menu.
    # Qt 6.10's ExpandedClientAreaHint creates an extra title HWND and reports
    # a client width larger than GetClientRect on this style.
    return (Qt.WindowType.Window | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint)


def normal_bounds(rect, available, minimum, *, initial):
    """Give new windows and old edge-to-edge normal windows a reachable border."""
    if not initial and (not 0 <= rect.width()-available.width() <= 12
                        or not 0 <= rect.height()-available.height() <= 12
                        or abs(rect.x() - available.x()) > 12 or abs(rect.y() - available.y()) > 12):
        return rect
    width = max(minimum.width(), available.width()-48)
    height = max(minimum.height(), available.height()-48)
    return QRect(available.x()+max(0,(available.width()-width)//2),
                 available.y()+max(0,(available.height()-height)//2),width,height)


def place_normal_window(editor):
    if not _windows_plugin() or editor.isFullScreen() or editor.isMaximized() or editor.isMinimized():
        return
    rect = editor.geometry()
    screen = QApplication.screenAt(rect.center()) or editor.screen()
    if screen is not None:
        target = normal_bounds(rect, screen.availableGeometry(), editor.minimumSize(),
                               initial=not editor.settings.value("window/geometry"))
        if target != rect:
            editor.setGeometry(target)


@lru_cache(maxsize=1)
def _windows():
    api = ct.WinDLL("user32", use_last_error=True)
    api.GetWindowLongW.argtypes = (wt.HWND, ct.c_int)
    api.GetWindowLongW.restype = wt.LONG
    api.SetWindowLongW.argtypes = (wt.HWND, ct.c_int, wt.LONG)
    api.SetWindowLongW.restype = wt.LONG
    api.SetWindowPos.argtypes = (wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT)
    api.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, ct.c_size_t, ct.c_ssize_t)
    api.DefWindowProcW.restype = ct.c_ssize_t
    api.ScreenToClient.argtypes = (wt.HWND, ct.POINTER(wt.POINT))
    api.TrackMouseEvent.argtypes = (ct.c_void_p,)
    api.IsZoomed.argtypes = (wt.HWND,)
    dwm = ct.WinDLL("dwmapi")
    dwm.DwmSetWindowAttribute.argtypes = (wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD)
    return api, dwm


def _windows_plugin():
    return os.name=="nt" and QApplication.platformName()=="windows"


def apply_native_frame(editor):
    if not _windows_plugin() or editor.isFullScreen() or editor.isMinimized():
        return
    api,dwm = _windows()
    hwnd = int(editor.winId())
    style = api.GetWindowLongW(hwnd,-16) & 0xffffffff
    if style & 0x80000000:  # Some Qt versions combine WS_POPUP and WS_OVERLAPPEDWINDOW.
        api.SetWindowLongW(hwnd,-16,style & ~0x80000000)
    if getattr(editor,"_native_frame",None) != hwnd or style & 0x80000000:
        editor._native_frame = hwnd
        api.SetWindowPos(hwnd,None,0,0,0,0,0x0037)  # SWP_FRAMECHANGED, don't move/activate
    # Windows 11 chooses the native outline, shadow, snapped and maximized
    # shapes. No Qt region mask or translucent top-level window is needed.
    dark = bool(ink.dark or getattr(editor,"_focus_view",None) is not None)
    for attribute,value in ((20,int(dark)),(33,2)):
        setting = wt.DWORD(value)
        dwm.DwmSetWindowAttribute(hwnd,attribute,ct.byref(setting),ct.sizeof(setting))


@lru_cache(maxsize=1)
def _symbol_font():
    if QApplication.platformName()=="offscreen" and os.name=="nt":
        for name in ("SegoeIcons.ttf","segmdl2.ttf"):
            file = Path(os.getenv("WINDIR","C:/Windows"))/"Fonts"/name
            if file.is_file():
                QFontDatabase.addApplicationFont(str(file))
    available = set(QFontDatabase.families())
    for family in ("Segoe Fluent Icons","Segoe MDL2 Assets"):
        if family in available:
            font = QFont(family)
            font.setPixelSize(10)
            font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            return QRawFont.fromFont(font)
    return None


@lru_cache(maxsize=4)
def _symbol(code):
    font = _symbol_font()
    if font and font.isValid() and font.supportsCharacter(ord(code)):
        path = font.pathForGlyph(font.glyphIndexesForString(code)[0])
        return path.translated(-path.boundingRect().center())
    return None


class CaptionButton(QAbstractButton):
    """System icon outlines, aligned by their actual ink bounds."""
    glyphs = {"minimize":"\ue921","maximize":"\ue922","restore":"\ue923","close":"\ue8bb"}
    labels = {"minimize":("最小化","Minimize"),"maximize":("最大化","Maximize"),
              "restore":("还原","Restore"),"close":("关闭窗口","Close")}
    fallback = {"minimize":QStyle.SP_TitleBarMinButton,"maximize":QStyle.SP_TitleBarMaxButton,
                "restore":QStyle.SP_TitleBarNormalButton,"close":QStyle.SP_TitleBarCloseButton}

    def __init__(self, owner, action, fn, screening):
        super().__init__()
        self.owner = owner
        self.action = action
        self.screening = screening
        self.nc_hover = self.nc_press = False
        self.setObjectName("editor.caption."+action)
        self.setFixedWidth(46)
        self.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Expanding)
        self.hover = Motion(self,"hover",lambda _:self.update())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.clicked.connect(lambda:fn())
        self.sync()

    def sync(self):
        kind = "restore" if self.action=="maximize" and self.owner.isMaximized() else self.action
        self.setAccessibleName(self.labels[kind][int(ink.language=="en")])
        self.update()

    def paintEvent(self,event):
        down = self.isDown()
        amount = 1. if down else max(0.,min(1.,self.hover.current))
        dark = bool(self.screening or ink.dark)
        kind = "restore" if self.action=="maximize" and self.owner.isMaximized() else self.action
        color = QColor("#"+STYLE_PAIRS["title" if amount or self.owner.isActiveWindow()
                                      else "secondary"][int(dark)])
        with QPainter(self) as p:
            if amount:
                p.save()
                p.setOpacity(amount)
                if kind=="close":
                    fill = QColor("#C42B1C" if not down else "#A32518")
                    # Only soften the inward corner. Windows clips the outer
                    # edge when restored and keeps it square when maximized.
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(fill)
                    p.drawRoundedRect(QRectF(self.rect()).adjusted(0,-7,7,0),7,7)
                    if amount>=.55:
                        color = QColor("#FFFFFF")
                else:
                    fill = QColor("#FFFFFF" if dark else "#000000")
                    fill.setAlphaF(.095 if down else .064)
                    p.fillRect(self.rect(),fill)
                p.restore()
            path = _symbol(self.glyphs[kind])
            if path is None:
                icon = self.style().standardIcon(self.fallback[kind])
                box = QRect(0,0,16,16)
                box.moveCenter(self.rect().center())
                icon.paint(p,box)
            else:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.translate(QRectF(self.rect()).center())
                p.fillPath(path,color)

    def _highlight(self,active):
        if self.hover.end != float(active):
            self.hover.play(float(active))

    def enterEvent(self,event):
        self._highlight(True)
        super().enterEvent(event)

    def leaveEvent(self,event):
        self._highlight(self.nc_hover)
        super().leaveEvent(event)

    def set_nc_hover(self, value):
        if self.nc_hover != value:
            self.nc_hover = value
            self._highlight(value or self.underMouse())

    def press_caption(self):
        self.nc_press = True
        self.setDown(True)
        self.grabMouse()

    def release_caption(self, activate):
        if not self.nc_press:
            return
        self.nc_press = False
        self.setDown(False)
        self.set_nc_hover(False)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        if activate and self.isVisible() and self.isEnabled():
            self.click()

    def mouseMoveEvent(self,event):
        if self.nc_press:
            self.setDown(self.rect().contains(event.position().toPoint()))
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.nc_press and event.button()==Qt.MouseButton.LeftButton:
            self.release_caption(self.rect().contains(event.position().toPoint()))
            return
        super().mouseReleaseEvent(event)


class CaptionButtons(QWidget):
    width_hint = 138

    def __init__(self, owner, parent=None, *, screening=False):
        super().__init__(parent)
        self.setObjectName("editor.caption")
        self.setFixedWidth(self.width_hint)
        self.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Expanding)
        controls = row(self)
        self.minimize = CaptionButton(owner,"minimize",owner.showMinimized,screening)
        self.maximize = CaptionButton(owner,"maximize",owner.toggle_max,screening)
        self.close_button = CaptionButton(owner,"close",owner.close,screening)
        for button in (self.minimize,self.maximize,self.close_button):
            controls.addWidget(button)
        owner.installEventFilter(self)

    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Type.WindowStateChange,QEvent.Type.ActivationChange):
            for button in (self.minimize,self.maximize,self.close_button):
                button.sync()
        elif event.type()==QEvent.Type.WindowDeactivate:
            self.maximize.release_caption(False)
            self.maximize.set_nc_hover(False)
        return False

    def hideEvent(self,event):
        self.maximize.release_caption(False)
        self.maximize.set_nc_hover(False)
        super().hideEvent(event)


def _title(editor):
    header = getattr(editor,"header",None)
    if header and header.isVisible():
        return header
    title = getattr(getattr(editor,"monitor_mode",None),"title",None)
    if title and title.isVisible():
        return title
    return None


def hit_test(editor, point, maximized):
    """WM_NCHITTEST results for the expanded client surface in logical pixels."""
    if editor.isFullScreen():
        return 1
    x,y = point.x(),point.y()
    title = _title(editor)
    local = title.mapFrom(editor,point) if title else None
    in_title = title is not None and title.rect().contains(local)
    target = title.childAt(local) if in_title else None
    if not maximized:
        edge = 6
        left,right = x<edge,x>=editor.width()-edge
        top,bottom = y<edge,y>=editor.height()-edge
        if left: return 13 if top else 16 if bottom else 10
        if right: return 14 if top else 17 if bottom else 11
        # Keep the resize corners and the draggable top edge, but let each
        # caption button receive input up to its visible top boundary.
        if top and not isinstance(target,CaptionButton): return 12
        if bottom: return 15
    if not in_title:
        return 1
    if target is title.caption.maximize:
        return 9  # HTMAXBUTTON for Windows 11 Snap Layouts
    if isinstance(target,(QAbstractButton,QLineEdit)):
        return 1
    return 2  # HTCAPTION starts a system drag, double-click or system menu.


class _Tracking(ct.Structure):
    _fields_ = [("size",wt.DWORD),("flags",wt.DWORD),("owner",wt.HWND),("time",wt.DWORD)]


def native_message(editor, message):
    if not _windows_plugin() or editor.isFullScreen():
        return None
    msg = wt.MSG.from_address(int(message))
    if msg.message not in (0x83,0x84,0xa0,0xa1,0xa2,0xa3,0x2a2,0x1f):
        return None
    api,_ = _windows()
    if msg.message==0x83 and msg.wParam and msg.lParam:  # WM_NCCALCSIZE
        # Keep the system's DPI-dependent left/right/bottom sizing borders.
        # Replace only the caption. A maximized window extends beyond the work
        # area by the native sizing margin, so restore that inset at the top.
        area = wt.RECT.from_address(msg.lParam)
        left,top = area.left,area.top
        api.DefWindowProcW(msg.hWnd,msg.message,msg.wParam,msg.lParam)
        area.top = top + (area.left-left if api.IsZoomed(msg.hWnd) else 0)
        return 0
    if msg.message==0x84:  # WM_NCHITTEST
        pt = wt.POINT(ct.c_short(msg.lParam&0xffff).value,ct.c_short(msg.lParam>>16).value)
        if api.ScreenToClient(msg.hWnd,ct.byref(pt)):
            scale = editor.devicePixelRatioF()
            return hit_test(editor,QPoint(int(pt.x/scale),int(pt.y/scale)),bool(api.IsZoomed(msg.hWnd)))
        return None
    title = _title(editor)
    if title is None:
        return None
    maximize = title.caption.maximize
    if msg.message==0xa0:  # WM_NCMOUSEMOVE
        if msg.wParam==9 and not maximize.nc_hover:
            track = _Tracking(ct.sizeof(_Tracking),0x12,msg.hWnd,0)
            api.TrackMouseEvent(ct.byref(track))
        maximize.set_nc_hover(msg.wParam==9)
    elif msg.message==0x2a2:
        maximize.set_nc_hover(False)
    elif msg.message==0x1f:
        maximize.release_caption(False)
    elif msg.message in (0xa1,0xa3) and msg.wParam==9:
        maximize.press_caption()
        return 0
    elif msg.message==0xa2 and maximize.nc_press:
        maximize.release_caption(msg.wParam==9)
        return 0
    return None
