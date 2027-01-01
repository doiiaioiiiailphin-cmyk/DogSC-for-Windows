"""EditorMonitorViewMode. One player, two temporary workspace flags."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import QApplication, QLabel

from .theme import STYLE_PAIRS, ink, symbol, tr
from .windows_frame import CaptionButtons, apply_native_frame


def dark(name):
    return "#" + STYLE_PAIRS[name][1]


class ScreeningTitle(QLabel):
    """The non-editable 52 pt screening title still allows moving the window."""
    def __init__(self, editor):
        super().__init__(editor.root)
        self.editor = editor
        self.setFixedHeight(52)
        self.caption = CaptionButtons(editor,self,screening=True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setStyleSheet(f"font-size:12px;font-weight:500;background:{dark('page')};color:{dark('secondary')}")
        self.hide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.caption.setGeometry(self.width()-self.caption.width(),0,self.caption.width(),self.height())
        self.sync_title()

    def sync_title(self):
        text=self.editor.doc.data["title"]
        self.setText(self.fontMetrics().elidedText(
            text,Qt.TextElideMode.ElideMiddle,max(0,self.width()-2*(self.caption.width()+12))))
        self.setAccessibleName(text)

    def mousePressEvent(self, ev):
        if ev.button()==Qt.MouseButton.LeftButton:
            self.editor.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, ev):
        if ev.button()==Qt.MouseButton.LeftButton:
            self.editor.toggle_max()


def colors(monitor, focused):
    """Force only the programme and screening chrome into the dark scheme."""
    c = dark if focused else lambda role: getattr(ink,role)
    if focused:
        monitor.setStyleSheet(f"""
            QWidget#page {{ background:{c('page')}; }}
            QToolButton:hover {{ background:{c('hover')}; }}
            QToolButton:pressed {{ background:{c('down')}; }}
            QSlider::groove:horizontal {{ height:3px;background:{c('divider')};border-radius:1px; }}
            QSlider::sub-page:horizontal {{ background:{c('action')};border-radius:1px; }}
            QSlider::handle:horizontal {{ background:{c('raised')};border:1px solid {c('divider')};
                width:12px;margin:-5.5px 0;border-radius:7px; }}
        """)
    else:
        # Clearing the local Qt rule can retain its previous dark brush when
        # returning from screening. Reapply the current editor's actual page.
        monitor.setStyleSheet(f"QWidget#page {{ background:{c('page')}; }}")
    monitor.canvas.setProperty("screening", focused)
    monitor.slider.setProperty("screening", focused)
    monitor.volume.setProperty("screening", focused)
    monitor.time_label.setStyleSheet(f"font-size:14px;color:{c('title')}")
    monitor.duration_label.setStyleSheet(f"font-size:14px;color:{c('secondary')}")
    monitor.play_button.setStyleSheet(f"background:{c('title')};border-radius:18px;")
    symbol(monitor.play_button, "pause" if monitor.playing else "play", c("sheet"))
    for btn in (monitor.prev_button,monitor.next_button,monitor.mute,monitor.restore_btn):
        symbol(btn,btn.property("glyph"),c("body") if focused else "")
    monitor.canvas.update()
    monitor.slider.update()
    monitor.volume.update()


class MonitorMode(QObject):
    """Screening does not clear the user's wide view, selection or panel sizes."""
    transport = {"focus_preview","play","prev","next","prev_five","next_five","prev_cut",
                 "next_cut","export_selection","save","save_as","open","export","settings"}

    def __init__(self,editor):
        super().__init__(editor)
        self.editor=editor
        self.divider=editor.top.itemAt(1).widget()
        self.title=ScreeningTitle(editor)
        editor.top.insertWidget(0,self.title)
        editor.windowTitleChanged.connect(self.title.sync_title)
        self.tap=QTimer(self)
        self.tap.setSingleShot(True)
        self.tap.timeout.connect(self._play)
        self.pressed=False
        m=editor.monitor
        m.canvas.installEventFilter(self)
        for btn,name in ((m.wide_btn,"wide"),(m.focus_btn,"focus"),(m.restore_btn,"back")):
            btn.setProperty("accessibilityIdentifier","editor.monitor."+name)
        self.sync_key()

    def sync_key(self):
        from .keymap import label_for
        key=label_for(self.editor._shortcuts,"focus_preview")
        title=tr("专注预览（%@）").replace("%@",key) if key else tr("专注预览")
        button=self.editor.monitor.focus_btn
        button.setAccessibleName(title)
        button.setToolTip(title)

    def _play(self):
        e=self.editor
        if e._focus_view is not None and e.isVisible() and not e.is_closed:
            e.monitor.toggle()

    def eventFilter(self, canvas, ev):
        e=self.editor
        if e._focus_view is None:
            return False
        kind = ev.type()
        if kind==QEvent.Type.MouseMove:
            return True
        if kind not in (QEvent.Type.MouseButtonPress,QEvent.Type.MouseButtonDblClick,
                        QEvent.Type.MouseButtonRelease,QEvent.Type.ContextMenu):
            return False
        if kind==QEvent.Type.ContextMenu or ev.button()!=Qt.MouseButton.LeftButton:
            return True
        inside=canvas.rect_for_frame().contains(ev.position())
        if kind==QEvent.Type.MouseButtonDblClick and inside:
            self.tap.stop()
            self.pressed=False
            self.focus()
        elif kind==QEvent.Type.MouseButtonPress:
            self.pressed=inside
        elif kind==QEvent.Type.MouseButtonRelease:
            if self.pressed and inside:
                self.tap.start(QApplication.doubleClickInterval())
            self.pressed=False
        return True

    def _allowed(self):
        e=self.editor
        dialog=getattr(e,"_export_dialog",None)
        if (e.monitor.canvas.crop is not None or (dialog and dialog.isVisible())
            or QApplication.activeModalWidget() is not None):
            return False
        # Both asset previews borrow the same programme surface.
        from .source_monitor import SourceMonitor
        return not any(view.isVisible() for view in e.monitor.findChildren(SourceMonitor))

    def wide(self):
        e=self.editor
        if e._focus_view is not None or e._full or not self._allowed():
            return
        e.header.commit()
        if e._wide_view is None:
            e._wide_view=e.split.sizes()
            e.left.hide()
            e.inspector.hide()
            e.show_inspector.hide()
        else:
            sizes=e._wide_view
            e._wide_view=None
            e.reflow()
            if sum(sizes)+len([n for n in sizes if n])-1 == e.split.width():
                e.split.setSizes(sizes)
        e.monitor.set_expanded(e._wide_view is not None)
        self._changed()

    def _changed(self):
        e=self.editor
        e.monitor.canvas.setFocus()
        if hasattr(e,"tour"):
            e.tour.request()

    def focus(self):
        e=self.editor
        if e._focus_view is not None:
            self.tap.stop()
            self.pressed=False
            split,stack,size=e._focus_view
            e._focus_view=None
            self.title.hide()
            e.header.show()
            self.divider.setStyleSheet("")
            e.bottom.show()
            e.monitor.set_focused(False)
            e.reflow()
            if size==e.size():
                e.split.setSizes(split)
                e.stack.setSizes(stack)
        else:
            if not self._allowed():
                return
            if e._full:
                e.fullscreen()
            e.header.commit()
            e.monitor.skim(-1.)
            e._focus_view=(e.split.sizes(),e.stack.sizes(),e.size())
            for widget in (e.left,e.inspector,e.bottom,e.header):
                widget.hide()
            self.divider.setStyleSheet(f"background:{dark('page')};")
            self.title.sync_title()
            self.title.show()
            e.monitor.set_focused(True)
        apply_native_frame(e)
        self._changed()

