"""EditorTimelineTrackVisibility.swift, the track manager's checked rows."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QCheckBox, QWidget, QLabel

from .popover import EditorPopover
from .theme import font, glyph, ink, tr

LEFT=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
RIGHT=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight


def _help(title,flag,enabled,name):
    if name=="timeline.eye":
        return tr("显示所有有内容的轨道")
    if name=="timeline.unlocked":
        return tr("解锁本次剪辑中锁定的所有轨道")
    if not enabled:
        return tr("无摄像头素材" if name=="timeline.video" else "添加后自动出现")
    label=tr("隐藏“%@”轨道" if flag else "显示“%@”轨道").replace("%@",title)
    if name in ("timeline.zoom","timeline.video","timeline.cube","timeline.focus"):
        return tr("%@；隐藏不会停用效果").replace("%@",label)
    return label


class TrackRow(QCheckBox):
    def __init__(self,parent):
        super().__init__(parent)
        self.setFixedSize(230,30)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.clicked.connect(self._toggle)
        self.command=None

    def assign(self,item):
        text,self.command,self.symbol,*flags=item
        title,_,self.count=tr(text).partition("\t")
        checked=bool(flags and flags[0])
        self.setText(title)
        self.setAccessibleName(tr("%@轨道").replace("%@",title))
        self.setChecked(checked)
        self.setEnabled(bool(self.command))
        self.setToolTip(_help(title,checked,bool(self.command),self.symbol))
        self.update()

    def hitButton(self,point):
        return self.rect().contains(point)

    def _toggle(self):
        if self.command:
            self.command()
        parent=self.parentWidget()
        parent.refresh()
        if isinstance(self.window(),EditorPopover):
            self.window().reposition()

    def enterEvent(self,event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self,event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self,event):
        from .timeline import label_font
        lit=self.isEnabled() and (self.underMouse() or self.hasFocus() and self.window().focusWidget()==self)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if lit:
                path=QPainterPath()
                path.addRoundedRect(QRectF(self.rect()),6,6)
                p.fillPath(path,QColor(ink.action))
            if not self.isEnabled():
                # SwiftUI's disabled Button applies half opacity in
                # addition to TimelineTrackMenuRow's explicit 0.42.
                p.setOpacity(.42*.5)
            optional=self.symbol in ("timeline.eye","timeline.keyboard","timeline.unlocked")
            icon_color=ink.inverse if lit else ink.secondary if optional else ink.body
            if not self.isEnabled():
                shade=QColor(icon_color)
                icon_color=QColor.fromHsl(0,0,shade.lightness())
            glyph(p,self.symbol,QRectF(9,8,14,14),icon_color)
            p.setFont(label_font(p,13))
            p.setPen(QColor(ink.inverse if lit else ink.title))
            width=132 if self.count else 166
            caption=p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideRight,width)
            p.drawText(QRectF(33,0,width,30),LEFT,caption)
            if self.count:
                counter=label_font(p,11.5,digits=True)
                counter.setWeight(QFont.Weight.Normal)
                p.setFont(counter)
                color=QColor(ink.inverse if lit else ink.mark)
                if lit:
                    color.setAlphaF(.85)
                p.setPen(color)
                p.drawText(QRectF(165,0,34,30),RIGHT,self.count)
            if self.isChecked():
                glyph(p,"timeline.check",QRectF(208.5,8.5,13,13),ink.inverse if lit else ink.secondary)


class TrackManager(QWidget):
    def __init__(self,timeline):
        super().__init__()
        self.timeline=timeline
        self.setAccessibleName(tr("显示轨道"))
        self.setObjectName("editor.timeline.trackManager")
        self.title=QLabel(tr("显示轨道"),self)
        self.title.setStyleSheet(f"color:{ink.mark};background:transparent;border:none;")
        self.title.setToolTip(tr("隐藏只收起编辑区，不会停用效果"))
        face=font(11)
        face.setWeight(QFont.Weight.Normal)
        self.title.setFont(face)
        self.title.setGeometry(13,5,214,26)
        self.rows=[]
        self.refresh()

    def refresh(self):
        items=self.timeline.visibility_items()[1:]
        y=31
        index=0
        for entry in items:
            if entry is None:
                self.sep=y+4
                y+=9
                continue
            if index==len(self.rows):
                self.rows.append(TrackRow(self))
            row=self.rows[index]
            row.assign(entry)
            row.move(5,y)
            row.show()
            index+=1
            y+=30
        for row in self.rows[index:]:
            row.hide()
        self.setFixedSize(240,y+5)
        self.update()

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            color=QColor("#FFFFFF" if ink.dark else "#000000")
            color.setAlphaF(.18)
            p.fillRect(QRectF(13,self.sep,214,.5),color)

    def keyPressEvent(self,event):
        step={Qt.Key.Key_Up:-1,Qt.Key.Key_Down:1}.get(event.key())
        if step:
            enabled=[row for row in self.rows if row.isEnabled() and not row.isHidden()]
            if enabled:
                position=next((i for i,row in enumerate(enabled) if row.hasFocus()),-1 if step==1 else 0)
                enabled[(position+step)%len(enabled)].setFocus(Qt.FocusReason.TabFocusReason)
            event.accept()
        elif event.key() in (Qt.Key.Key_Enter,Qt.Key.Key_Return) and isinstance(self.focusWidget(),TrackRow):
            self.focusWidget().click()
            event.accept()
        else:
            super().keyPressEvent(event)

