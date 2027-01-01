"""DogSC AppDialogCard and application-owned decisions."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontInfo, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QDialog, QFrame, QLabel,
                               QLineEdit, QScrollArea, QSizePolicy, QWidget)
import ui_motion
from .theme import col, font, glyph, icon, ink, row, style_sheet, tr


def alpha(value, opacity):
    color = QColor(value)
    color.setAlphaF(opacity)
    return color


def identify(widget, key):
    widget.setProperty("accessibilityIdentifier", key)
    if hasattr(widget, "setAccessibleIdentifier"):
        widget.setAccessibleIdentifier(key)


def text_label(value, size=12, weight=400, color=None, *, wrap=False):
    item = QLabel(value)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(wrap)
    item.setStyleSheet(f"font-size:{size}px;font-weight:{weight};color:{color or ink.title};"
                       "background:transparent;border:0;padding:0;")
    return item


class Surface(QDialog):
    """A borderless, owner-centred decision card."""
    def __init__(self, parent, title, width, *, radius=20, fill=None):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle(tr(title))
        self.setAccessibleName(tr(title))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(style_sheet() + "QDialog {background:transparent;}")
        self.radius = radius
        self.fill = fill or ink.raised
        screen = parent.screen() if parent else self.screen()
        self.setFixedWidth(min(width, max(1, screen.availableGeometry().width()-32)))

    def showEvent(self, event):
        super().showEvent(event)
        self.center_on_owner()

    def center_on_owner(self):
        owner = self.parentWidget()
        screen = (owner.screen() if owner else self.screen()).availableGeometry()
        frame = owner.window().frameGeometry() if owner and owner.isVisible() else screen
        dx = (frame.width() - self.width()) // 2
        dy = (frame.height() - self.height() + int(isinstance(self, AppDialog))) // 2
        left = max(screen.left()+16, min(frame.x()+dx, screen.right()+1-self.width()-16))
        top = max(screen.top()+16, min(frame.y()+dy, screen.bottom()+1-self.height()-16))
        self.move(left, top)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if isinstance(self,AppDialog):
                bounds = QRectF(self.rect())
                edge = ui_motion.continuous(bounds,self.radius)
                p.fillPath(edge,QColor(self.fill))
                edge.setFillRule(Qt.FillRule.OddEvenFill)
                edge.addPath(ui_motion.continuous(bounds,self.radius,1))
                p.fillPath(edge,alpha(ink.title,.20))
                return
            p.setPen(QPen(alpha(ink.title, .20), .5))
            p.setBrush(QColor(self.fill))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.25,.25,-.25,-.25),self.radius,self.radius)


class _SheetBackdrop(QWidget):
    """AppKit sheet material on the document window, below the modal dialog."""
    def __init__(self, owner):
        super().__init__(owner)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(owner.rect())
        # The native editor-attributes frames map 20/255 to 110/204
        # (light) or 20/114 (dark). AppKit mixes 60% neutral material.
        neutral = 20 if ink.dark else 170
        self.tint = QColor(neutral,neutral,neutral,153)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(event.rect(),self.tint)


class DocumentSheet(Surface):
    """An AppKit document sheet shades and follows just its editor window."""
    def __init__(self, parent, title, width, **options):
        super().__init__(parent, title, width, **options)
        self._backdrop = None
        self.setWindowModality(Qt.WindowModality.WindowModal)

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None and self._backdrop is None:
            owner = parent.window()
            self._backdrop = _SheetBackdrop(owner)
            self.destroyed.connect(self._backdrop.deleteLater)
            self._backdrop.show()
            self._backdrop.raise_()
            owner.installEventFilter(self)

    def eventFilter(self, watched, event):
        if self._backdrop is not None and watched is self._backdrop.parentWidget():
            kind = event.type()
            if kind in (QEvent.Type.Resize,QEvent.Type.Move,QEvent.Type.DevicePixelRatioChange,
                        QEvent.Type.ScreenChangeInternal,QEvent.Type.WindowStateChange):
                self._backdrop.setGeometry(watched.rect())
                self.center_on_owner()
        return super().eventFilter(watched,event)

    def hideEvent(self, event):
        backdrop, self._backdrop = self._backdrop, None
        if backdrop is not None:
            owner = backdrop.parentWidget()
            if owner is not None:
                owner.removeEventFilter(self)
            backdrop.hide()
            backdrop.deleteLater()
        super().hideEvent(event)


@dataclass(frozen=True)
class Action:
    id: str
    title: str
    role: str = "secondary"
    requires_input: bool = False


class DialogButton(QAbstractButton):
    """AppDialogButtonStyle, with AppSheet variants for compact decisions."""
    def __init__(self, title, callback, role="secondary", *, sheet=False, symbol="", symbol_size=14):
        super().__init__()
        self.setText(tr(title))
        self.setAccessibleName(tr(title))
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(callback)
        self.role, self.sheet = role, sheet
        self.symbol, self.symbol_size = symbol, symbol_size
        self.setSizePolicy(QSizePolicy.Policy.Fixed if sheet else QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setFixedHeight(32)
        self._card_wash = self._card_press = None

    def use_card_style(self):
        # AppDialogButtonStyle animates hover and press independently. Sheet
        # buttons and the circular project-decision control have other styles.
        self._card_wash = ui_motion.Motion(self,"micro",lambda _:self.update())
        self._card_press = ui_motion.Motion(self,"micro",lambda _:self.update())
        self.pressed.connect(lambda:self._press_changed(True))
        self.released.connect(lambda:self._press_changed(False))

    def _press_changed(self, pressed):
        self._card_press.play(float(pressed and not ui_motion.reduced()))
        self._card_wash.play(float(pressed or self.underMouse()))

    def enterEvent(self, event):
        if self._card_wash is not None:
            self._card_wash.play(float(self.isEnabled()))
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._card_wash is not None:
            self._card_wash.play(float(self.isDown()))
        super().leaveEvent(event)

    def _font(self):
        face = font(14 if self.sheet else 12)
        face.setWeight(QFont.Weight.Medium)
        if self._card_wash is not None and ink.language=="en":
            face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.50)
        return face

    def sizeHint(self):
        width = QFontMetrics(self._font()).horizontalAdvance(self.text())
        padding = 32 if self.sheet and self.role == "primary" else 24
        return QSize(width + padding + (self.symbol_size+6 if self.symbol else 0), self.height())

    def _style(self):
        hover = self.underMouse() and self.isEnabled()
        pressed = self.isDown()
        clear = QColor("transparent")
        if self.role == "round":
            return ink.title, alpha(ink.title,.18 if hover else .10), clear
        if self.sheet:
            if self.role == "primary":
                return ink.inverse,alpha(ink.action,.82 if pressed else .9 if hover else 1.),clear
            if self.role == "ghost":
                return (ink.title if hover else ink.secondary,
                        alpha(ink.title,.08 if pressed else .045 if hover else 0.),clear)
            return ink.title,alpha(ink.title,.11 if pressed else .08 if hover else .045),clear
        if self.role == "primary":
            return ink.inverse,QColor(ink.action),clear
        if self.role == "destructive":
            return ink.signal,alpha(ink.signal,.10),alpha(ink.signal,.22)
        return ink.title,QColor(ink.raised),alpha(ink.title,.1)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setFont(self._font())
            fg, fill, border = self._style()
            if not self.isEnabled():
                p.setOpacity(.42 if self.sheet else .38)
            size_change = 0.
            if self._card_press is not None:
                if self.isEnabled() and not ui_motion.reduced():
                    size_change = .03*self._card_press.current
            elif self.isDown() and not self.sheet:
                size_change = .03
            if size_change:
                p.translate(self.width()*size_change/2,self.height()*size_change/2)
                p.scale(1-size_change,1-size_change)
            radius = 13 if self.role=="round" else 8 if self.sheet else 9
            area = QRectF(self.rect()).adjusted(.5,.5,-.5,-.5)
            p.setPen(QPen(border,1))
            p.setBrush(fill)
            if self._card_wash is not None:
                shape = ui_motion.continuous(QRectF(self.rect()),radius)
                p.fillPath(shape,fill)
                if border.alpha():
                    p.strokePath(ui_motion.continuous(QRectF(self.rect()),radius,1),QPen(border,1))
            else:
                p.drawRoundedRect(area,radius,radius)
            if self._card_wash is None and self.role != "round" and not self.sheet and (self.underMouse() or self.isDown()):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(alpha(ink.title,.07))
                p.drawRoundedRect(area,radius,radius)
            if self.hasFocus() and self.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
                p.setPen(QPen(alpha(ink.inverse if self.role=="primary" else ink.focus,.65),1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                if self._card_wash is not None:
                    focus = alpha(ink.inverse,.65) if self.role=="primary" else alpha(ink.title,.40)
                    p.strokePath(ui_motion.continuous(QRectF(self.rect()),radius,3),QPen(focus,1.5))
                else:
                    p.drawRoundedRect(area.adjusted(1,1,-1,-1),radius-1,radius-1)
            p.setPen(QColor(fg))
            if self.symbol:
                side = self.symbol_size
                spacer = 6 if self.text() else 0
                x = (self.width()-side-spacer-p.fontMetrics().horizontalAdvance(self.text()))/2
                glyph(p, self.symbol, QRectF(x,(self.height()-side)/2,side,side), fg)
                area.adjust(side+spacer,0,0,0)
                p.setPen(QColor(fg))
            if self.text():
                p.drawText(area,Qt.AlignmentFlag.AlignCenter,
                           p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideRight,
                                                      round(area.width()-12)))
            if self._card_wash is not None and self.isEnabled() and self._card_wash.current>0:
                p.fillPath(shape,alpha(ink.title,.07*self._card_wash.current))


class AppDialog(Surface):
    def __init__(self, parent, title, message, actions, *, layout="standard", item_title=None,
                 input_text=None, placeholder="预设名称", shows_app_icon=False):
        compact = layout != "standard"
        super().__init__(parent, title, 336 if compact else 340)
        identify(self, "app.dialog.card")
        self.actions = list(actions)
        self.action_id = None
        self.buttons = {}
        self.field = None
        self.cancel_id = next((a.id for a in self.actions if a.role == "cancel"), None)
        if len(self.actions)==1 and self.actions[0].role != "destructive":
            self.cancel_id = self.actions[0].id
        self.default_id = next((a.id for a in self.actions if a.role == "primary"), self.cancel_id)
        body = col(self, 20, 0)
        # Match the standard card's baselines while retaining its measured
        # height for both Han and Latin fonts.
        plain = not compact and not shows_app_icon and input_text is None and item_title is None
        latin = plain and ink.language=="en"
        if latin:
            body.setContentsMargins(20,19,20,20)
        width = self.width()-40
        if shows_app_icon:
            logo = QLabel()
            logo.setFixedSize(44,44)
            artwork = QApplication.instance().property("dogsc.originalIcon") or QApplication.windowIcon()
            logo.setPixmap(artwork.pixmap(QSize(44,44),self.devicePixelRatioF()))
            body.addWidget(logo)
            body.addSpacing(12)
        head = row(gap=12)
        heading = text_label(tr(title),15,600,wrap=True)
        heading.setParent(self)
        head.addWidget(heading,1)
        if layout=="projectDecision" and self.cancel_id is not None:
            close = DialogButton("",self.reject,"round",symbol="close",symbol_size=16)
            close.setFixedSize(26,26)
            close.setAccessibleName(tr("取消关闭项目"))
            close.setToolTip(tr("取消关闭项目"))
            identify(close,"app.dialog.action."+self.cancel_id)
            self.buttons[self.cancel_id] = close
            head.addWidget(close)
        body.addLayout(head)
        heading.ensurePolished()
        if plain and QFontInfo(heading.font()).family().startswith("Segoe UI"):
            face = heading.font()
            face.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,0. if latin else .10)
            heading.setFont(face)
        head_width = width - (38 if layout=="projectDecision" and self.cancel_id else 0)
        single = (plain and "\n" not in heading.text()
                  and heading.fontMetrics().horizontalAdvance(heading.text()) <= head_width)
        if single or heading.heightForWidth(head_width) <= heading.fontMetrics().height()+1:
            heading.setFixedHeight(19)

        if layout=="projectDeletion" and item_title is not None:
            body.addSpacing(14)
            item = row(gap=7)
            folder = QLabel()
            folder.setFixedSize(15,15)
            folder.setPixmap(icon("folder",15,ink.secondary).pixmap(QSize(15,15),self.devicePixelRatioF()))
            item.addWidget(folder)
            label = text_label("",13,600)
            label.setFixedHeight(16)
            label.ensurePolished()
            label.setText(label.fontMetrics().elidedText(item_title,Qt.TextElideMode.ElideMiddle,width-22))
            label.setToolTip(item_title)
            label.setAccessibleName(item_title)
            identify(label,"app.dialog.projectName")
            item.addWidget(label,1)
            body.addLayout(item)

        # QTextDocument keeps the full leading even on the last line. Shift
        # the leading into the surrounding spacing, never clip descenders.
        extra = 3 if compact else 4
        text = text_label("",12,color=ink.secondary,wrap=True)
        text.setParent(self)
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text.ensurePolished()
        if ink.language=="en" and QFontInfo(text.font()).family().startswith("Segoe UI"):
            face = text.font()
            face.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,.35)
            text.setFont(face)
        # AppDialogCard uses a 15 pt line box at 12 pt. SwiftUI inserts the
        # additional spacing only between lines, Qt also adds it on the last.
        height = 15+extra
        content = escape(tr(message)).replace("\n","<br>")
        text.setText(f'<div style="line-height:{height}px">{content}</div>')
        natural = max(height,text.heightForWidth(width))
        han = plain and not latin and natural<=180
        if natural>180:
            body.addSpacing(8)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setFixedHeight(180)
            scroll.setWidgetResizable(True)
            scroll.setWidget(text)
            body.addWidget(scroll)
        else:
            body.addSpacing(8-extra+int(han))
            text.setFixedSize(width,natural)
            body.addWidget(text)
        if layout!="projectDeletion" and item_title is not None:
            body.addSpacing(10)
            name = text_label("",12,500,ink.secondary,wrap=not compact)
            name.ensurePolished()
            name.setText(name.fontMetrics().elidedText(
                item_title,Qt.TextElideMode.ElideMiddle,width*(1 if compact else 2)))
            body.addWidget(name)
        if input_text is not None:
            body.addSpacing(16)
            self.field = QLineEdit(input_text)
            self.field.setPlaceholderText(tr(placeholder))
            self.field.setFixedHeight(40)
            identify(self.field,"app.dialog.input")
            self.field.setStyleSheet(
                "QLineEdit{border:0;border-radius:8px;font-size:14px;padding:0 14px;"
                f"background:{alpha(ink.title,.06).name(QColor.NameFormat.HexArgb)};}}"
                "QLineEdit:focus{border:0;"
                f"background:{alpha(ink.title,.09).name(QColor.NameFormat.HexArgb)};}}")
            self.field.textChanged.connect(self._enabled)
            self.field.returnPressed.connect(self.accept)
            body.addWidget(self.field)
        body.addSpacing(18 if compact else 20+int(latin)-int(han))
        sheet = layout in ("projectDeletion","cacheReduction")
        stacked = not compact and len(self.actions)>2
        actions_box = col(gap=8) if stacked else row(gap=8)
        if sheet:
            actions_box.addStretch()
        rank = {"primary":0,"destructive":1,"secondary":2,"cancel":3}
        order = sorted(self.actions,key=lambda a:rank[a.role]) if stacked else self.actions
        for action in order:
            if layout=="projectDecision" and action.role=="cancel":
                continue
            role = ("primary" if action.role=="destructive" else "ghost") if sheet else action.role
            symbol = "trash" if layout=="projectDeletion" and action.role=="destructive" else ""
            button = DialogButton(action.title,lambda _=False,k=action.id:self.choose(k),role,
                                  sheet=sheet,symbol=symbol)
            if not compact:
                button.use_card_style()
            if layout=="projectDeletion" and ink.language=="zh":
                button.setFixedWidth(119 if symbol else 51)
            identify(button,"app.dialog.action."+action.id)
            self.buttons[action.id] = button
            actions_box.addWidget(button,0 if sheet or stacked else 1)
        body.addLayout(actions_box)
        self._enabled()
        if self.field is not None:
            self.field.setFocus()
        elif self.default_id in self.buttons:
            self.buttons[self.default_id].setFocus()
        self.adjustSize()

    @property
    def input_text(self):
        return self.field.text() if self.field is not None else ""

    def _enabled(self, *_):
        for action in self.actions:
            if action.id in self.buttons:
                self.buttons[action.id].setEnabled(not action.requires_input or bool(self.input_text.strip()))

    def choose(self, key):
        if key not in self.buttons or not self.buttons[key].isEnabled():
            return
        self.action_id = key
        if key == self.cancel_id and len(self.actions)>1:
            super().reject()
        else:
            super().accept()

    def accept(self):
        self.choose(self.default_id)

    def reject(self):
        self.action_id = self.cancel_id
        super().reject()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.accept()
        else:
            super().keyPressEvent(event)

    def respond(self):
        self.exec()
        return self.action_id,self.input_text


def decision(parent,title,message,actions,**options):
    dialog=AppDialog(parent,title,message,actions,**options)
    try:
        return dialog.respond()[0]
    finally:
        dialog.deleteLater()


def warning(parent,title,message):
    return decision(parent,title,str(message),[Action("ok","好","primary")])


def project_deletion(parent):
    return AppDialog(parent, "删除这个项目？", "项目和录制素材会一起移到废纸篓，清空前可恢复。",
                     [Action("cancel","取消","cancel"),Action("delete","移到废纸篓","destructive")],
                     layout="projectDeletion",item_title=parent.doc.data["title"])


def confirm_delete_project(parent):
    dialog = project_deletion(parent)
    try:
        return dialog.respond()[0]=="delete"
    finally:
        dialog.deleteLater()

