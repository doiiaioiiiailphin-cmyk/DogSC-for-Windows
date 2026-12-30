"""Display, window and crop pickers sharing one physical-pixel coordinate space.

The overlays never take screenshots. The selected region is a transparent hole
in a darkened window; a translucent 1/255 fill keeps native mouse hit testing.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
import re

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLineEdit, QWidget

import ui_motion
from . import framing
from .geometry import Box, DisplayMapping, RATIOS, clamp
from .paint import font, ink, rounded_path
from .picker_controls import PickerControls, PickerHint
from .widgets import CENTER, TOOL, WA

K = Qt.Key
CURSOR = Qt.CursorShape
RESIZE = {
    "l": CURSOR.SizeHorCursor, "r": CURSOR.SizeHorCursor,
    "t": CURSOR.SizeVerCursor, "b": CURSOR.SizeVerCursor,
    "lt": CURSOR.SizeFDiagCursor, "rb": CURSOR.SizeFDiagCursor,
    "rt": CURSOR.SizeBDiagCursor, "lb": CURSOR.SizeBDiagCursor,
    "move": CURSOR.SizeAllCursor,
}


@dataclass(frozen=True, slots=True)
class Target:
    mode: str
    target_id: str
    name: str
    region: tuple[int, int, int, int] | None = None
    window_pid: int = 0
    display_name: str = ""
    display_rect: tuple[int,int,int,int] | None = None


def display_caption(name, width, height):
    """Some native providers include the pixel size in the display name."""
    if re.search(rf"(?<!\d){width}\s*[×xX]\s*{height}(?!\d)", name):
        return name
    return f"{name}    {width} × {height}".strip()


def pair_screens(screens, displays):
    """Match physical displays to Qt screens without trusting enumeration order."""
    def display_key(value):
        return str(value).casefold().removeprefix("\\\\.\\")

    todo = list(displays)
    result = []
    if len(screens) != len(todo):
        # Enumeration completed on another thread. The monitor set may have
        # changed between its snapshot and creation of the selection windows.
        return []
    named = any(getattr(d,"display_name","") for d in todo)
    for screen in screens:
        r = screen.geometry()
        dpr = screen.devicePixelRatio()
        logical = Box(r.x(), r.y(), r.width(), r.height())
        if min(r.width(), r.height(), dpr) <= 0:
            return []
        def same_bounds(d):
            x, y, w, h = d.rect
            return (x == r.x() and y == r.y() and
                    abs(w-r.width()*dpr) <= dpr and abs(h-r.height()*dpr) <= dpr)
        def distance(d):
            x, y, w, h = d.rect
            return (abs(x-r.x()) + abs(y-r.y()) +
                    abs(w-round(r.width()*dpr)) + abs(h-round(r.height()*dpr)))
        key = display_key(screen.name())
        exact = [d for d in todo if key and
                 display_key(getattr(d,"display_name","") or d.id) == key]
        if named and not exact:
            if re.fullmatch(r"display\d+",key):
                # A stale display handle may now refer to a different output
                # occupying the old rectangle. Never substitute it.
                return []
            exact = [d for d in todo if same_bounds(d)]
            if len(exact) != 1:
                return []
        if len(exact) > 1 or (named and not same_bounds(exact[0])):
            return []
        best = exact[0] if exact else min(todo,key=distance)
        todo.remove(best)
        result.append((screen, best, DisplayMapping(Box(*best.rect), logical)))
    return result


class Selector:
    def __init__(self, shell, mode, displays, windows, selected, cancel, *, frame_only=False):
        self.shell, self.mode = shell, mode
        self.frame_only = frame_only
        self.chosen_display = None
        self.highlight = False
        self.selected, self.cancelled = selected, cancel
        self.windows = list(windows)
        self.panels = []
        self.box = None
        self.dragging = None
        self.ratio = None
        self.ratio_index = 0
        self.window = None
        self.window_icon = None
        self._icon_identity = None
        self.locked = False
        self.finished = False
        self.active = None
        self._connections = []
        for screen, display, mapping in pair_screens(QGuiApplication.screens(), displays):
            panel = Overlay(self, screen, display, mapping)
            self.panels.append(panel)
            if screen.geometry().contains(QCursor.pos()):
                self.active = panel
        if not self.panels:
            raise RuntimeError(shell.t("没有可用的显示器。", "No display is available."))
        self._poll = None
        self._poll_count = 0
        self._pending = False
        if self.active is None:
            self.active = self.panels[0]
        if mode == "display" and len(self.panels) == 1:
            self.chosen_display = self.active

    def show(self, *, confirmed=False):
        if confirmed:
            if self.mode!="window" or len(self.windows)!=1:
                raise ValueError("Confirmed selection requires one window")
            self.highlight = True
            self.select_index(0)
        for panel in self.panels:
            if confirmed:
                panel.settle_panel()
                panel.setAttribute(WA.WA_TransparentForMouseEvents,True)
                panel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            else:
                panel.reveal_panel()
            panel.show()
            panel.raise_()
            self.shell.exclude(panel)
            if self.mode == "display":
                panel.arrive()
        if not confirmed:
            self.active.activateWindow()
            self.active.setFocus()
        if self.mode == "window":
            if not confirmed:
                pt = self.active.mapFromGlobal(QCursor.pos())
                self.window = self.find_window(*self.active.mapping.local_to_screen(pt.x(), pt.y()))
            if self.shell.selector is self:
                self._poll = QTimer(self.panels[0],interval=75)
                self._poll.timeout.connect(self._refresh_catalogue)
                self._poll.start()
        self.refresh()
        app = QGuiApplication.instance()
        signals = [app.screenRemoved,app.screenAdded]
        for panel in self.panels:
            screen = panel.screen()
            signals.extend((screen.geometryChanged,screen.logicalDotsPerInchChanged))
        self._connections = [signal.connect(self._removed) for signal in signals]

    def _removed(self, *_):
        self.cancel()

    def _refresh_catalogue(self):
        if self.finished or self._pending:
            return
        self._poll_count += 1
        if self.windows and self._poll_count%8:
            read_rect = getattr(self.shell.backend,"window_rect",None)
            if self.locked and self.window is not None and read_rect and str(self.window.id).isdecimal():
                current = self.window
                self._pending = True
                self.shell.jobs.run(lambda:read_rect(int(current.id)),
                                    lambda rect,error:self._rect_update(current,rect,error),catalogue=True)
            return
        self._pending = True
        target = getattr(self.shell, "target", None)
        if (self.highlight and target and getattr(target,"window_pid",0)
                and getattr(self.shell.backend,"confirmed_window",None)):
            def confirmed():
                found = self.shell._resolve_window(target)
                return [found[0]] if found else []
            self.shell.jobs.run(confirmed,self._catalogue,catalogue=True)
        else:
            self.shell.jobs.run(self.shell.backend.list_windows,self._catalogue,catalogue=True)

    def _rect_update(self, current, rect, error):
        self._pending = False
        if (self.finished or error or self.shell.selector is not self or
                not self.locked or self.window is not current or rect==current.rect):
            return
        if rect is None:
            self._catalogue([w for w in self.windows if w.id!=current.id],None)
            return
        if current in self.windows:
            index = self.windows.index(current)
            self.windows[index] = replace(current,rect=rect)
            self.select_index(index)

    def _catalogue(self, devices, error):
        self._pending = False
        if self.finished or self.shell.selector is not self or error:
            return
        self.windows = list(devices)
        if self.locked:
            current = self.window
            fresh = next((item for item in self.windows if item.id == current.id
                          and getattr(item,"pid",0) == getattr(current,"pid",0)),None)
            if fresh is None:
                if self.highlight:
                    self.cancel()
                    return
                self.locked = False
                self.window = None
                self.refresh()
            elif fresh != current:
                self.select_index(self.windows.index(fresh))
        else:
            point = QCursor.pos()
            panel = next((p for p in self.panels if p.geometry().contains(point)),None)
            if panel is not None:
                local = panel.mapFromGlobal(point)
                self.move(panel,*panel.mapping.local_to_screen(local.x(),local.y()))

    def dispose(self, *, animated=False):
        if self.finished:
            return
        self.finished = True
        self.window_icon = self._icon_identity = None
        if self._poll is not None:
            self._poll.stop()
            self._poll = None
        for connection in self._connections:
            QObject.disconnect(connection)
        self._connections.clear()
        for panel in self.panels:
            panel.retire_panel(animated)
        self.panels.clear()

    def cancel(self):
        if not self.finished:
            self.dispose(animated=True)
            self.cancelled()

    def confirm(self, panel=None):
        if self.finished or self.dragging is not None or self.highlight:
            return
        if self.mode == "display":
            if panel is not None and panel is not self.chosen_display:
                self.chosen_display = panel
                self.set_active(panel)
                self.refresh()
                return
            if self.chosen_display is None:
                return
            self.set_active(self.chosen_display)
        if panel is not None and panel != self.active:
            self.set_active(panel)
            if self.mode == "display":
                return
        display = self.active.display
        identity = dict(display_name=getattr(display,"display_name",""), display_rect=display.rect)
        if self.mode == "region":
            if not self.box or min(self.box.w,self.box.h)<64:
                return
            target = Target("region", str(display.id), display.name, self.box.rect, **identity)
        elif self.mode == "window":
            if not self.window or not self.locked:
                return
            target = Target("window",str(self.window.id),self.window.name,
                            window_pid=getattr(self.window,"pid",0))
        else:
            target = Target("display", str(display.id), display.name, **identity)
        if (self.mode in ("region","window") and not self.frame_only and
                self.shell.selector is self and self.shell.prefs.get("countdown")):
            self.highlight = True
            self.active.end_region_transition()
            for panel in self.panels:
                panel.settle_panel()
                panel.setAttribute(WA.WA_TransparentForMouseEvents,True)
                panel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.refresh()
        else:
            self.dispose(animated=self.mode == "display" and bool(self.shell.prefs.get("countdown")))
        self.selected(target)

    def set_active(self, panel):
        if panel is self.active:
            return
        if self.mode == "region":
            self.box = None
            self.dragging = None
        self.active = panel
        if not self.highlight:
            panel.activateWindow()
            panel.setFocus()
        self.refresh()

    def refresh(self):
        if self.mode == "window":
            self._refresh_icon()
        for panel in self.panels:
            panel.update_tools()
            panel.update()

    def _refresh_icon(self):
        target = self.window if self.locked and not self.highlight and not self.finished else None
        pid = getattr(target, "pid", 0)
        identity = (int(target.id), pid) if pid and str(target.id).isdecimal() else None
        if identity == self._icon_identity:
            return
        self._icon_identity = identity
        self.window_icon = None
        lookup = getattr(self.shell.backend, "confirmed_window_icon", None)
        decode = getattr(QImage, "fromHICON", None)
        if not identity or not lookup or not decode:
            return

        def ready(image, error):
            # A tab change or the same HWND being acquired by a new process
            # invalidates the old request even if it finishes out of order.
            if (error or self.finished or identity is not self._icon_identity
                    or not isinstance(image, QImage) or image.isNull()):
                return
            self.window_icon = image
            for panel in self.panels:
                panel.tools.update()

        self.shell.jobs.run(lambda:lookup(*identity,decode), ready, catalogue=True)

    def find_window(self, x, y):
        for item in self.windows:
            left, top, w, h = item.rect
            if left <= x < left+w and top <= y < top+h:
                return item
        return None

    def select_index(self, index):
        if self.mode == "window":
            if not self.windows:
                return
            self.window = self.windows[index % len(self.windows)]
            self.locked = True
            r = Box(*self.window.rect)
            def visible(panel):
                cut = panel.mapping.native.intersect(r)
                return cut.w * cut.h
            self.set_active(max(self.panels, key=visible))
        elif self.mode == "display":
            self.chosen_display = self.panels[index % len(self.panels)]
            self.set_active(self.chosen_display)
        elif index in range(len(RATIOS)):
            if self.ratio_index == index and self.ratio == RATIOS[index] and self.box:
                return
            self.ratio_index = index
            self.ratio = RATIOS[index]
            if self.ratio:
                self.set_region(framing.preset(self.active.mapping.native,self.box,self.ratio))
                return
        self.refresh()

    def set_region(self,box):
        previous = self.active._box()
        self.box = box
        self.active.transition_region(previous)
        self.refresh()

    def cycle(self, delta):
        if self.mode == "window":
            if not self.windows: return
            i = (self.windows.index(self.window) if self.locked and self.window in self.windows
                 else (-1 if delta > 0 else 0))
        else:
            i = self.panels.index(self.active)
        self.select_index(i+delta)

    def press(self, panel, x, y, modifiers):
        if self.highlight:
            return
        if self.mode == "display":
            self.chosen_display = panel
            self.set_active(panel)
            self.refresh()
            return
        self.set_active(panel)
        if self.mode == "window":
            hit = self.find_window(x, y)
            if hit is not None and self.window == hit and self.locked:
                self.confirm()
            else:
                self.window, self.locked = hit, hit is not None
                self.refresh()
            return
        self._before_drag = self.box
        panel.end_region_transition(adopt=True)
        handle = self._handle(panel, x, y) if not modifiers & Qt.KeyboardModifier.AltModifier else ""
        self.dragging = ((x, y), self.box, handle)
        if not handle:
            self.box = None
        self.refresh()

    def _handle(self, panel, x, y):
        if not self.box or panel is not self.active:
            return ""
        return self.box.hit(x, y, round(8 * panel.mapping.sx))

    def move(self, panel, x, y):
        if self.highlight:
            return
        if self.mode == "window" and not self.locked:
            hovered = self.find_window(x, y)
            if hovered != self.window or panel != self.active:
                self.window = hovered
                self.active = panel
                self.refresh()
        elif self.mode == "region":
            if self.dragging is not None:
                origin, base, handle = self.dragging
                bounds = self.active.mapping.native
                self.box = framing.drag(bounds, origin, (x, y), base, handle, self.ratio)
                self.refresh()
            else:
                panel.setCursor(RESIZE.get(self._handle(panel, x, y), CURSOR.CrossCursor))

    def release(self, panel, x, y):
        if self.mode == "region" and self.dragging is not None:
            if self.box or self.dragging[0] != (x,y):
                self.move(panel, x, y)
            if not self.box or min(self.box.w,self.box.h)<64:
                self.box = self._before_drag
            self.dragging = None
            self.refresh()

    def key(self, ev):
        key = ev.key()
        if self.highlight or self.finished:
            return False
        M = Qt.KeyboardModifier
        mods = ev.modifiers() & (M.ShiftModifier | M.ControlModifier | M.AltModifier | M.MetaModifier)
        ctrl = mods == M.ControlModifier
        if key == K.Key_Escape or (ctrl and key == K.Key_W and self.mode == "window"):
            if ev.isAutoRepeat():
                return True
            if self.dragging is not None:
                self.box = self._before_drag
                self.dragging = None
                self.refresh()
            else:
                self.cancel()
        elif key == K.Key_R and self.mode in ("display", "window") and ctrl:
            if not ev.isAutoRepeat():
                self.confirm()
        elif self.mode == "display" or mods & (M.AltModifier | M.ControlModifier | M.MetaModifier):
            return False
        elif self.mode == "region":
            if self.dragging is not None or isinstance(self.active.focusWidget(), QLineEdit):
                return False
            if mods == M.NoModifier and key in (K.Key_Return, K.Key_Enter):
                if not ev.isAutoRepeat():
                    self.confirm()
            elif self.active.focusWidget() not in (self.active, None):
                return False
            elif key == K.Key_Space:
                if not ev.isAutoRepeat():
                    self.confirm()
            elif mods == M.NoModifier and K.Key_1 <= key <= K.Key_5:
                if not ev.isAutoRepeat():
                    self.select_index(key - K.Key_1)
            elif mods == M.NoModifier and key == K.Key_R:
                self.active.end_region_transition()
                self.box = self.dragging = None
                self.refresh()
            elif self.box and key in (K.Key_Up, K.Key_Down, K.Key_Left, K.Key_Right):
                self.active.end_region_transition()
                n = 10 if ev.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
                self.box = self.box.move((int(key == K.Key_Right)-int(key == K.Key_Left))*n,
                                         (int(key == K.Key_Down)-int(key == K.Key_Up))*n,
                                         self.active.mapping.native)
                self.refresh()
            else:
                return False
        elif key in (K.Key_Return, K.Key_Enter, K.Key_Space):
            if not ev.isAutoRepeat():
                self.confirm()
        elif K.Key_1 <= key <= K.Key_9:
            i = key - K.Key_1
            if i < len(self.windows if self.mode == "window" else self.panels):
                self.select_index(i)
        elif key == K.Key_Tab and mods & M.ShiftModifier:
            self.cycle(-1)
        elif key in (K.Key_Tab, K.Key_Right, K.Key_Down):
            self.cycle(1)
        elif key in (K.Key_Backtab, K.Key_Left, K.Key_Up):
            self.cycle(-1)
        else:
            return False
        ev.accept()
        return True


class Overlay(QWidget):
    def __init__(self, choices, screen, display, mapping):
        super().__init__(None, TOOL | Qt.WindowType.NoDropShadowWindowHint)
        self.pick = choices
        self.display = display
        self.mapping = mapping
        self.c, self.t = choices.shell.theme, choices.shell.t
        self.setObjectName("recorder.selection."+choices.mode)
        self.setWindowTitle(self.t("选择录制范围", "Choose a capture area"))
        self.setAttribute(WA.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFont(font())
        self.setStyleSheet(self.c.style())
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(CURSOR.CrossCursor if choices.mode == "region" else CURSOR.PointingHandCursor)
        self.tools = PickerControls(self)
        self.hint = PickerHint(self)
        self.tools.setCursor(CURSOR.ArrowCursor)
        self._position = None
        self._bar_position = None
        self._shape = ui_motion.Motion(self,"areaResize",self._transition)
        self._visibility = ui_motion.Motion(self,"selectionReveal",self._opacity,1.)
        self._arrive = ui_motion.Motion(self,"envelope",self._entrance,1.)
        self._glide = ui_motion.Motion(self,"windowHover",self._window_step,1.)
        self._reveal = ui_motion.Motion(self,"hoverOut",lambda _:self.update(),1.)
        self._selected = ui_motion.Motion(self,"standard",lambda _:self.update())
        self._border_target = None
        self._draw_area = QRectF()
        self._draw_border = QPainterPath()

    def _opacity(self, value):
        # An entirely transparent layered window passes pointer input through
        # to other programs. Keep one alpha level until the overlay retires.
        self.setWindowOpacity(max(1./255,value))
        if QGuiApplication.platformName()=="windows":
            self.update()

    def reveal_panel(self):
        self._visibility.play(1.,start=1. if self.c.reduced else 0.)

    def settle_panel(self):
        self._visibility.stop()
        self.setWindowOpacity(1.)

    def retire_panel(self, animated):
        self._visibility.stop()
        if not animated or self.c.reduced or ui_motion.reduced() or not self.isVisible():
            self.hide()
            self.deleteLater()
            return
        self.setAttribute(WA.WA_TransparentForMouseEvents)
        self.clearFocus()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._visibility = ui_motion.Motion(self,"selectionIn",self.setWindowOpacity,self.windowOpacity())
        self._visibility.end = 0.
        self.pick.shell.retire_window(self,self._visibility)

    def closeEvent(self, ev):
        ev.ignore()
        self.pick.cancel()

    def event(self, ev):
        if (ev.type() == QEvent.Type.KeyPress and ev.key() in (K.Key_Tab, K.Key_Backtab)
                and self.pick.mode == "window" and self.pick.key(ev)):
            return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        if not self.pick.key(ev):
            super().keyPressEvent(ev)

    def _xy(self, ev):
        point = ev.position()
        return self.mapping.local_to_screen(point.x(), point.y())

    def mouseMoveEvent(self, ev):
        self.pick.move(self, *self._xy(ev))

    def mousePressEvent(self, ev):
        if self.pick.highlight:
            return
        if ev.button() == Qt.MouseButton.LeftButton:
            if isinstance(self.focusWidget(), QLineEdit):
                if not self.tools.apply_size():
                    return
            self.setFocus()
            self.pick.press(self, *self._xy(ev), ev.modifiers())
        elif ev.button() == Qt.MouseButton.RightButton:
            self.pick.cancel()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.pick.release(self, *self._xy(ev))

    def _box(self):
        ch = self.pick
        if self._position is not None:
            return self._position
        if ch.mode == "window" and ch.window:
            return QRectF(*self.mapping.screen_to_local(Box(*ch.window.rect)))
        if ch.mode == "region" and ch.active == self and ch.box:
            return QRectF(*self.mapping.screen_to_local(ch.box))
        return QRectF()

    def _available(self):
        screen = self.screen()
        area = screen.availableGeometry().translated(-self.geometry().topLeft()).intersected(self.rect())
        return QRectF(area if area.isValid() else self.rect())

    def _scale(self):
        return min(1.,max(.1,min((self.width()-24)/830,(self.height()-24)/76)))

    def _entrance(self, amount):
        self.update_tools()
        self.update()

    def arrive(self):
        self._selected.play(float(self.pick.chosen_display is self),
                            start=float(self.pick.chosen_display is self))
        if not self.c.reduced:
            self._arrive.play(start=0.)

    def end_region_transition(self, adopt=False):
        self._shape.stop()
        if adopt and self._position is not None:
            r = self._position
            x,y = self.mapping.local_to_screen(r.left(),r.top())
            w = round(r.width()*self.mapping.sx/2)*2
            h = round(r.height()*self.mapping.sy/2)*2
            self.pick.box = Box(x,y,w,h).move(0,0,self.mapping.native)
        self._position = self._bar_position = None

    def transition_region(self,previous):
        self.end_region_transition()
        target = self._box()
        if (previous.isEmpty() or previous==target or self.c.reduced
                or not self.tools.isVisible() or ui_motion.reduced()):
            return
        self._from = previous
        self._to = target
        self._toolbar_from = QRectF(self.tools.geometry())
        self._toolbar_to = framing.place("region",self._available(),target,self._scale())
        self._position = previous
        self._bar_position = self._toolbar_from
        self._shape.play(start=0.)

    def _transition(self,amount):
        def interpolate(source,target):
            return QRectF(*(start+(end-start)*amount for start,end in zip(source.getRect(),target.getRect())))
        if amount < 1.:
            self._position = interpolate(self._from,self._to)
            self._bar_position = interpolate(self._toolbar_from,self._toolbar_to)
        else:
            self._position = self._bar_position = None
        self.update_tools()
        self.update()

    def update_tools(self):
        pick = self.pick
        if pick.mode=="window":
            self._window_target()
        if pick.highlight or (self is not pick.active and pick.mode != "display"):
            self.tools.shadow.show_at(False,False)
            self.hint.shadow.show_at(False,False)
            return
        bounds = QRectF(self.rect())
        work = self._available()
        scale = self._scale()
        box = self._box()
        controls = None
        if pick.mode == "display":
            self.tools.update_state()
            amount = self._arrive.current
            selected = float(pick.chosen_display is self)
            if self._selected.end != selected:
                self._selected.play(selected,start=selected if self.c.reduced else None)
            self.tools.shadow.opacity(amount)
            self.tools.move(round((self.width()-self.tools.width())/2),
                            round(self.height()-self.tools.height()-92+12*(1-amount)))
            self.tools.show()
            return
        if pick.mode == "region":
            creating = pick.dragging and not pick.dragging[2]
            if not creating and not box.isEmpty() and pick.box and min(pick.box.w,pick.box.h)>=64:
                controls = self._bar_position or framing.place("region",work,box,scale)
                offset = (controls.x(),controls.y())
                self.tools.update_state(controls.width()/642,offset)
        elif not box.isEmpty() and pick.window:
            controls = framing.place("window",bounds,box)
            self.tools.update_state()
        if controls is not None:
            self.tools.move(round(controls.x()),round(controls.y()))
            self.tools.shadow.show_at(True)
        else:
            self.tools.shadow.show_at(False,pick.mode=="window")
        self.hint.show_hint(work,box,controls,scale if pick.mode=="region" else 1.)

    def _window_target(self):
        """Retarget the presentation path only. Never tween the recorded HWND."""
        area = self._box().intersected(QRectF(self.rect()))
        locked,highlight=self.pick.locked,self.pick.highlight
        next_=(area,locked,highlight)
        if next_==self._border_target:
            return
        self._border_target=next_
        self._glide.stop()
        border=framing.path("brackets",area.adjusted(2,2,-2,-2),46 if highlight else 26,9,
                            locked and not highlight) if min(area.width(),area.height())>1 else QPainterPath()
        animate=not (self.c.reduced or ui_motion.reduced() or highlight or border.isEmpty())
        if animate and not self._draw_border.isEmpty() and self._draw_border.elementCount()==border.elementCount():
            self._begin_area=QRectF(self._draw_area)
            self._begin_border=QPainterPath(self._draw_border)
            self._end_border=border
            self._glide.name="windowLock" if locked else "windowHover"
            self._glide.play(start=0.)
        else:
            self._draw_area=area
            self._draw_border=border
            self._reveal.play(start=0. if animate else 1.)

    def _window_step(self,amount):
        end=self._border_target[0]
        if amount>=1.:
            self._draw_area=end
            self._draw_border=self._end_border
        else:
            self._draw_area=QRectF(*(x+(y-x)*amount
                for x,y in zip(self._begin_area.getRect(),end.getRect())))
            result=QPainterPath(self._begin_border)
            for i in range(result.elementCount()):
                a,b=self._begin_border.elementAt(i),self._end_border.elementAt(i)
                result.setElementPositionAt(i,a.x+(b.x-a.x)*amount,a.y+(b.y-a.y)*amount)
            self._draw_border=result
        self.update()

    def paintEvent(self,ev):
        ch = self.pick
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if QGuiApplication.platformName()=="windows" and not ch.highlight and not ch.finished:
                p.fillRect(self.rect(),ink("#000000",1/max(1,255*self.windowOpacity())))
            if ch.mode=="display":
                self._display(p)
                return
            frame = QRectF(self.rect())
            window = ch.mode=="window"
            area = self._draw_area if window else self._box().intersected(frame)
            dim = (.48 if ch.highlight else .35 if ch.locked else .27) if window else (
                .42 if ch.highlight else .36)
            mask = QPainterPath()
            mask.setFillRule(Qt.FillRule.OddEvenFill)
            mask.addRect(frame)
            if not area.isEmpty():
                if window:
                    mask.addRoundedRect(area.adjusted(-1,-1,1,1),9,9)
                else:
                    mask.addRect(area)
            p.fillPath(mask,ink("#000000",dim))
            if area.isEmpty():
                return
            if window:
                self._window(p,area)
            else:
                self._region(p,area)

    def _region(self,p,area):
        if self.pick.highlight:
            rect = area.adjusted(1.5,1.5,-1.5,-1.5)
            p.setPen(QPen(ink("#ffffff",.96),3))
            p.drawRect(rect)
            dashed = QPen(ink("#ffffff",.82),1)
            dashed.setDashPattern([7.,7.])
            p.setPen(dashed)
            p.drawRect(rect)
            return
        s = self._scale()
        hair = area.adjusted(s*.5,s*.5,-s*.5,-s*.5)
        p.strokePath(framing.path("thirds",hair),QPen(ink("#ffffff",.34),s))
        outline = QPainterPath()
        outline.addRect(hair)
        _guide_stroke(p,outline,s,.90)
        handles = area.adjusted(s*1.5,s*1.5,-s*1.5,-s*1.5)
        if not handles.isEmpty():
            _guide_stroke(p,framing.path("handles",handles,s),3*s,1.,rounded=True)
        if not self.pick.dragging:
            return
        safe = self._available().adjusted(8,8,-8,-8)
        text = f"{self.pick.box.w} × {self.pick.box.h}"
        p.setFont(font(12.5*s,600))
        width,height = p.fontMetrics().horizontalAdvance(text)+24*s,26*s
        y = area.top()-8*s-height
        if y < safe.top():
            y = area.top()+10*s
        badge = QRectF(clamp(area.center().x()-width/2,safe.left(),safe.right()-width),
                       clamp(y,safe.top(),safe.bottom()-height),width,height)
        p.fillPath(rounded_path(badge,9*s),ink("#000000",.78))
        p.setPen(QColor("#ffffff"))
        p.drawText(badge,CENTER,text)

    def _window(self,p,area):
        highlight = self.pick.highlight
        path = self._draw_border
        p.setOpacity(self._reveal.current)
        width = 3 if self.pick.locked else 2
        def pen(color,w):
            return QPen(color,w,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin)
        p.strokePath(path,pen(ink("#000000" if highlight else "#ffffff",.76),width+2))
        p.strokePath(path,pen(QColor("#ffffff" if highlight else self.c.accent),width))

    def _display(self,p):
        selected = self.pick.chosen_display is self
        f = clamp(self._arrive.current,0.,1.)
        p.fillRect(self.rect(),ink("#000000",(.26-.18*self._selected.current)*f))
        scale = 2 if self.devicePixelRatioF()>1 else 1
        image = _viewfinder(selected,self.c.dark,scale)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # Four original corner tiles with 16pt transparent shadow padding.
        shift = (1-f)*(46 if selected else 58)
        for right in (False,True):
            for lower in (False,True):
                x = self.width()-96+shift if right else -16-shift
                y = self.height()-96+shift if lower else -16-shift
                source = QRectF(112*scale*right,112*scale*lower,112*scale,112*scale)
                p.drawImage(QRectF(x,y,112,112),image,source)


def _guide_stroke(p,path,width,opacity,*,rounded=False):
    """CaptureAreaSelection.draw uses a zero-offset 2pt shadow on both paths.

    The native 1pt line in RecorderCardViews (area-edges and area-free)
    has outer alpha samples 6 and 26. Applying the measured cross-section
    to the existing Swift paths avoids a full-screen blur on every drag.
    """
    cap = Qt.PenCapStyle.RoundCap if rounded else Qt.PenCapStyle.SquareCap
    # Radius-two coverage of a one-point stroke and its wider handles.
    taps = (6,26,42,26,6)
    previous = 0.
    for outset in (2,1,0):
        start = 2+outset
        weight = sum(v * clamp(width-i,0.,1.) for i,v in enumerate(taps[start:])) / 106
        alpha = .46 * opacity * weight
        if alpha > previous:
            p.strokePath(path,QPen(ink("#000000",(alpha-previous)/(1-previous)),
                                   width+2*outset,Qt.PenStyle.SolidLine,cap))
            previous=alpha
    p.strokePath(path,QPen(ink("#ffffff",opacity),width,Qt.PenStyle.SolidLine,cap))


@lru_cache(maxsize=8)
def _viewfinder(selected,dark,scale):
    state = "selected" if selected else "idle"
    theme = "dark" if dark else "light"
    path = Path(__file__).with_name("viewfinder")/f"viewfinder-{state}-{theme}-{scale}.png"
    return QImage(str(path))
