"""UpdateDialogCard and EditorShelfUtilities, sharing one Windows update session."""
from html import escape
import time
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import QApplication, QAbstractButton, QWidget, QProgressBar, QTextBrowser
from ui_motion import Motion, reduced, continuous
from .theme import ink, tr, glyph, row, col, menu, label
from .app_dialog import Surface, DialogButton
from .project_widgets import button


class UpdateCard(Surface):
    def __init__(self,updates):
        super().__init__(QApplication.activeWindow(),"软件更新",360,radius=16)
        self.updates=updates
        layout=col(self,16,14)
        top=row(None,0,11)
        from .chrome import Mark
        mark=Mark()
        mark.setFixedSize(38,38)
        top.addWidget(mark)
        status=col(None,0,3)
        self.heading=label("")
        self.heading.setStyleSheet("font-size:16px;font-weight:600;")
        self.heading.setWordWrap(True)
        status.addWidget(self.heading)
        self.version=label("", "muted")
        self.version.setWordWrap(True)
        self.version.setStyleSheet(f"font-size:13px;color:{ink.secondary}")
        self.version.setFixedHeight(16)
        status.addWidget(self.version)
        top.addLayout(status,1)
        layout.addLayout(top)
        self.notes=button(self,"查看更新说明",updates.show_release,color=ink.title)
        self.notes.setFixedHeight(16)
        layout.addWidget(self.notes,0,Qt.AlignmentFlag.AlignLeft)
        self.details=QTextBrowser(self)
        self.details.setStyleSheet(f"border:none;background:transparent;padding:0;font-size:13px;color:{ink.title};")
        self.details.document().setDocumentMargin(0)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.details)
        self.last_notes=None
        self.meter=QWidget()
        self.meter.setFixedHeight(16)
        progress=row(self.meter,0,10)
        self.bar=QProgressBar()
        self.bar.setFixedHeight(5)
        self.bar.setTextVisible(False)
        self.percent=label("")
        self.percent.setFixedWidth(38)
        self.percent.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.percent.setStyleSheet(f"color:{ink.focus};font-size:12px;font-weight:500;")
        progress.addWidget(self.bar,1)
        progress.addWidget(self.percent)
        layout.addWidget(self.meter)
        choices=row(None,0,8)
        choices.addStretch()
        self.later=DialogButton("稍后",self.secondary,sheet=True)
        self.install=DialogButton("立即更新",self.primary,"primary",sheet=True)
        choices.addWidget(self.later)
        choices.addWidget(self.install)
        layout.addLayout(choices)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        updates.changed.connect(self.refresh)
        self.refresh()

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(continuous(QRectF(self.rect()),self.radius),QColor(self.fill))

    def refresh(self):
        u=self.updates
        running=u.status in ("busy","download","waiting","installing")
        title={"new":"发现新版本","download":"正在下载更新","busy":"正在检查更新…","error":"更新提示",
               "waiting":"等待当前任务完成后自动更新","installing":"正在安装更新",
               "current":"已是最新版本"}.get(u.status,"软件更新")
        self.heading.setText(tr(title))
        # The 38 pt mark and the 19 + 3 + 16 pt title stack have the same
        # height in UpdateDialogCard. Allow another line for a long title.
        self.heading.setFixedHeight(19 if self.heading.fontMetrics().horizontalAdvance(tr(title))<=self.width()-81 else 42)
        self.version.setText(f"DogSC {QApplication.applicationVersion()} → {u.tag.lstrip('vV')}"
                             if u.tag and u.status not in ("error","busy","current") else "")
        self.version.setVisible(bool(self.version.text()))
        notes=u.failure_message() if u.status=="error" else u.notes if u.status=="new" else ""
        if notes and self.last_notes!=notes:
            self.last_notes=notes
            rows=[]
            for line in map(str.strip,notes.splitlines()):
                if line.startswith("### "):
                    rows.append('<span style="font-weight:600">'+escape(line[4:])+"</span>")
                elif line:
                    bullet=f'<span style="color:{ink.mark}">•</span>&nbsp; '
                    rows.append(bullet+escape(line[2:]) if line[:2] in ("* ","- ","• ") else escape(line))
            self.details.setHtml("".join(f'<div>{r}</div>' for r in rows))
            cursor=QTextCursor(self.details.document())
            cursor.select(QTextCursor.SelectionType.Document)
            fmt=QTextBlockFormat()
            fmt.setLineHeight(16,QTextBlockFormat.LineHeightTypes.FixedHeight.value)
            fmt.setBottomMargin(5)
            cursor.mergeBlockFormat(fmt)
            # QTextBrowser resets its document to the not-yet-laid-out viewport
            # width. Measure independently so a short message fits one row.
            self.details.ensurePolished()
            doc=self.details.document().clone()
            doc.setTextWidth(self.width()-32)
            self.details.setFixedHeight(min(108,max(16,round(doc.size().height()))))
            self.details.verticalScrollBar().setValue(0)
        self.details.setVisible(bool(notes))
        self.notes.setVisible(bool(u.tag) and u.status=="new" and not notes)
        self.meter.setVisible(running)
        determinate=u.status=="download"
        # QProgressBar's 0..0 mode does not reliably match :indeterminate
        # on Windows. Keep its native animation and switch the palette here.
        track,fill,radius=((ink.inset,ink.action,2) if determinate else
                           ("#393939","#767676",4) if ink.dark else ("#efefef","#adadad",4))
        style=(f"QProgressBar{{background:{track};border:none;border-radius:{radius}px;}}"
               f"QProgressBar::chunk{{background:{fill};border-radius:{radius}px;}}")
        if self.bar.styleSheet()!=style:
            self.bar.setStyleSheet(style)
        self.bar.setFixedHeight(5 if determinate else 8)
        self.bar.setRange(0,100 if determinate else 0)
        self.bar.setValue(round(u.progress*100))
        self.percent.setVisible(u.status=="download")
        self.percent.setText(f"{u.progress:.0%}")
        self.later.setVisible(u.status in ("busy","download","new"))
        self.later.setText(tr("取消" if running else "稍后"))
        self.install.setVisible(not running)
        self.install.setText(tr(("立即更新" if u.asset else "查看详情") if u.status=="new" else "好"))
        for btn in (self.install,self.later):
            btn.setAccessibleName(btn.text())
        center=self.geometry().center() if self.isVisible() else None
        self.adjustSize()
        if center is not None:
            self.move(center-self.rect().center())

    def secondary(self):
        if self.updates.status in ("busy","download"):
            self.updates.cancel()
        self.close()

    def primary(self):
        if self.updates.status=="new" and self.updates.asset:
            self.updates.download()
        else:
            if self.updates.status=="new":
                self.updates.show_release()
            self.close()

    def keyPressEvent(self,e):
        if e.key()==Qt.Key.Key_Escape:
            if self.later.isVisible():
                self.secondary()
            elif self.updates.status in ("error","current"):
                self.primary()
            e.accept()
        elif e.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and self.install.isVisible():
            self.primary()
        else:
            super().keyPressEvent(e)

    def done(self,result):
        if self.updates.card is self:
            self.updates.card=None
            if self.updates.status=="error":
                self.updates.status="new" if self.updates.asset or self.updates.tag else ""
                self.updates.failure=""
                self.updates.changed.emit()
        super().done(result)


class UpdateButton(QAbstractButton):
    def __init__(self,rail,manager):
        super().__init__(rail)
        self.manager=manager
        self.rail=rail
        self.setFixedSize(36,36)
        self.setAccessibleIdentifier("editor.sidebar.update")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(manager.resume)
        self.timer=QTimer(self,interval=33)
        self.timer.timeout.connect(self.update)
        self.motion=Motion(self,"fade",lambda _:self.update())
        self.motion.finished.connect(self.settle)
        self.active=False
        self.hide()
        manager.changed.connect(self.refresh)
        self.refresh()

    def settle(self):
        if not self.active:
            self.hide()

    def refresh(self):
        state=self.manager.status
        hint=tr({"new":"更新后自动重启","download":"正在下载更新","busy":"正在检查更新…","error":"更新提示",
                 "waiting":"等待当前任务完成后自动更新","installing":"正在安装更新"}.get(state,"软件更新"))
        if state=="new":
            hint+=f" · DogSC {QApplication.applicationVersion()} → {self.manager.tag.lstrip('vV')}"
        elif state=="download":
            hint+=f" {self.manager.progress:.0%}"
        elif state=="error":
            hint+=" · "+self.manager.failure_message()
        self.setAccessibleName(hint)
        self.setToolTip(hint)
        visible=state in ("busy","download","error","waiting","installing") or (
            state=="new" and bool(self.manager.asset or self.manager.settings.contains(self.manager.reminder)))
        if visible!=self.active:
            self.active=visible
            if visible:
                self.show()
            self.motion.play(float(visible))
            self.rail.layout_buttons()
        if (state in ("busy","waiting","installing") or state=="download" and not self.manager.progress) and not reduced():
            self.timer.start()
        else:
            self.timer.stop()
        self.update()

    def contextMenuEvent(self,event):
        state=self.manager.status
        request=self.manager.check if state=="busy" else self.manager.transfer
        if state in ("busy","download") and request is not None:
            def cancel():
                current=self.manager.check if state=="busy" else self.manager.transfer
                if state==self.manager.status and current is request:
                    self.manager.cancel()
            menu(self,[("取消" if state=="busy" else "取消下载",cancel)],event.globalPos())

    def paintEvent(self,e):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            amount=min(1,max(0,self.motion.current))
            p.setOpacity(amount)
            p.translate(18,18)
            p.scale(.8+.2*amount,.8+.2*amount)
            wash=QColor(ink.focus)
            wash.setAlphaF(.08)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(wash)
            p.drawRoundedRect(QRectF(-18,-18,36,36),10,10)
            status=self.manager.status
            if status in ("busy","download","waiting","installing"):
                known=status=="download" and self.manager.progress>0
                progress=self.manager.progress if known else .29
                start=90 if reduced() or known else 90-360*(time.monotonic()%1)
                p.setPen(QPen(QColor(ink.focus),2))
                p.drawArc(QRectF(-8,-8,16,16),round(start*16),-round(5760*progress))
            elif status=="error":
                glyph(p,"warning",QRectF(-9,-9,18,18),ink.signal)
            else:
                glyph(p,"download",QRectF(-10,-10,20,20),ink.focus)
                p.setPen(QPen(QColor(ink.tools),2))
                p.setBrush(QColor(ink.action))
                p.drawEllipse(QRectF(6,-12,7,7))
