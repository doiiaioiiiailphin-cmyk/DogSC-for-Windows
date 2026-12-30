"""Shared behavior for the application's popup windows."""
from weakref import ref

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt
from PySide6.QtWidgets import QApplication, QLabel
from shiboken6 import isValid

from ui_fonts import ui_families


# CS_DROPSHADOW follows the whole HWND, including the transparent corners
# and the empty strip next to the arrow. Set the hint before HWND creation.
POPOVER_FLAGS = (Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.NoDropShadowWindowHint)


class _HelpTags(QObject):
    """Style Qt's own tooltip label, retaining its timing, placement and rich text."""
    events = (QEvent.Type.Polish, QEvent.Type.StyleChange, QEvent.Type.Show)

    def set_theme(self, dark):
        # Light and dark AppKit help tags captured from the original editor.
        bg, fg = ("#383838", "#EBEBEB") if dark else ("#F6F6F6", "#4A4A4A")
        families = '", "'.join(ui_families())
        self.style = (f'QToolTip {{background:{bg};color:{fg};border:0;border-radius:0;'
                      f'padding:1px 5px 1px 6px;font:400 11px "{families}";}}')

    def eventFilter(self, widget, event):
        kind = event.type()
        if (kind not in self.events or not isinstance(widget, QLabel)
                or widget.windowType() != Qt.WindowType.ToolTip):
            return False
        if kind == QEvent.Type.Polish:
            widget.setWindowFlags(widget.windowFlags() | Qt.WindowType.FramelessWindowHint
                                  | Qt.WindowType.NoDropShadowWindowHint)
            widget.setIndent(0)
        # Qt reapplies the hovered widget's style when reusing a tip. A local
        # rule keeps button backgrounds and text colours out of the label.
        if widget.styleSheet() != self.style:
            widget.setStyleSheet(self.style)
        if kind == QEvent.Type.Show:
            # Qt adds a frame margin after polish. Keep just the tag padding
            # and Qt's extra pixel for the last glyph, including multiline tips.
            widget.setMargin(0)
            widget.resize(widget.sizeHint() + QSize(1, 0))
        return False


def configure_tooltips(dark):
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    tags = getattr(app, "_dogsc_help_tags", None)
    if tags is None:
        tags = app._dogsc_help_tags = _HelpTags(app)
        tags.set_theme(dark)
        app.installEventFilter(tags)
    else:
        tags.set_theme(dark)


class DismissOnTrigger(QObject):
    """Consume just the outside press that hits the presenting control."""
    def __init__(self, popup, trigger):
        super().__init__(popup)
        # The trigger can own the popup. Its lifetime must not extend into
        # the popup's deferred deletion on the next event-loop iteration.
        self._trigger = ref(trigger)
        popup.installEventFilter(self)

    def eventFilter(self, popup, event):
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            trigger = self._trigger()
            if (not QRectF(popup.rect()).contains(event.position())
                    and trigger is not None and isValid(trigger) and trigger.isVisible()):
                area = getattr(popup, "anchor_rect", None)
                area = QRectF(trigger.rect() if area is None else area)
                if area.contains(trigger.mapFromGlobal(event.globalPosition())):
                    # Qt clears the flag before each press. Set it here, before
                    # the default handler closes the popup and replays the press.
                    popup.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        return False


def prepare_menu(menu, *, translucent=True):
    # Qt 6.10 may strip this hint from a QMenu's default system flags when
    # setWindowFlag is used alone. Submit the complete set before first show.
    flags = menu.windowFlags() | Qt.WindowType.NoDropShadowWindowHint
    if translucent:
        # Without a frameless HWND, Windows displays the transparent corners
        # as black once the menu fade ends, even if QWidget.grab() has alpha.
        flags |= Qt.WindowType.FramelessWindowHint
    menu.setWindowFlags(flags)
    if translucent:
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    return menu


def prepare_combo(combo):
    # Qt owns a separate popup window around the item view. Setting a flag
    # on the combobox itself would turn the control into a floating window.
    window = combo.view().window()
    if window is not combo and window.windowType() == Qt.WindowType.Popup:
        # The list already has DogSC's rounded border. An opaque QFrame
        # beneath it leaves four square corners even without the OS shadow.
        prepare_menu(window)
        window.setProperty("dogscDropDownSurface", True)
        window.setStyleSheet('QWidget[dogscDropDownSurface="true"]{background:transparent;border:0;}')
    if combo.isEditable() and (completer := combo.completer()) is not None:
        panel = completer.popup()
        if panel is not None and panel.windowType() == Qt.WindowType.Popup:
            prepare_menu(panel, translucent=False)
    return combo
