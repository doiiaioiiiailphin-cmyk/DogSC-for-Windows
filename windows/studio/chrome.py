"""Window controls and project actions in EditorView+ToolbarAndStage."""
from PySide6.QtCore import Qt, QTimer, QRectF, QEvent
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import QWidget, QAbstractButton, QLineEdit, QSizePolicy
from .theme import button, glyph, ink, line, row, symbol, tool, tr, font, vector_glyph
from .drawing import daylight, dog_mark, pen
from .windows_frame import CaptionButtons


class Mark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(21,21)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self,event):
        with QPainter(self) as p:
            dog_mark(p,QRectF(self.rect()))


class ToolbarAction(QAbstractButton):
    def __init__(self,kind,title,fn,win):
        super().__init__()
        self.kind=kind
        self.win=win
        self.setText(tr(title))
        self.setToolTip(self.text())
        self.setAccessibleName(self.text())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(fn)
        self.compact=None
        self.update_width(False)
        if kind=="options":
            self.clock=QTimer(self)
            self.clock.timeout.connect(self.check_progress)
            self._signature=None
            self.clock.start(200)

    def check_progress(self):
        b=getattr(self.win,"background_export",None)
        if b is None:
            return
        from .export_preferences import summary, _state
        from .export_choices import preference_description
        enabled=(self.win.settings.value("cache/enabled",True,type=bool) and
                 self.win.settings.value("cache/background",True,type=bool))
        delivering=getattr(getattr(self.win,"_export_dialog",None),"task",None) is not None
        state="exporting" if delivering else b.state
        project=getattr(getattr(self.win,"doc",None),"data",{})
        details=preference_description(project,self.win.settings)
        status=tr("已关闭，保留已有缓存") if not enabled else (
            tr("正在导出") if delivering else _state("failed" if state=="short" else state,
                                                b.progress,getattr(b,"rendering_frames",None)))
        help_text=tr("导出偏好")+" · "+status+"\n"+details
        if self.toolTip()!=help_text:
            self.setToolTip(help_text)
            self.setAccessibleDescription(status+" · "+details)
            self.setAccessibleIdentifier("editor.export.preferences")
        sig=(state,enabled and b.ready,round(b.progress*1000),enabled)
        if sig!=self._signature:
            self._signature=sig
            title=summary(state,b.progress,enabled)
            self.setText(title)
            self.update()

    def update_width(self,compact):
        if self.kind=="preset":
            from .scene_store import active_label
            title, modified = active_label(self.win)
            if title!=self.text() or modified!=self.property("modified"):
                self.compact=None
                self.setText(title)
                self.setProperty("modified",modified)
                self.setAccessibleName(title)
                self.setAccessibleDescription(tr("已修改" if modified else "场景预设"))
                self.setToolTip(tr("保存或复用完整场景配置"))
                self.setProperty("accessibilityIdentifier","editor.scene-presets")
        if compact==self.compact:
            return
        self.compact=compact
        if self.kind=="appearance":
            self.setFixedSize(30,30)
        elif self.kind=="options":
            self.setFixedSize(32 if compact else 106,32)
        else:
            extra = 11 if self.property("modified") else 0
            self.setFixedSize((34 if compact else min(86,self.fontMetrics().horizontalAdvance(self.text()))+57)+extra,28)
        self.update()

    def paintEvent(self,e):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            if not self.isEnabled():
                p.setOpacity(.4)
            elif self.underMouse() or self.isDown():
                p.setBrush(QColor(ink.down if self.isDown() else ink.hover))
                p.drawRoundedRect(QRectF(self.rect()),7,7)
            if self.kind=="appearance":
                daylight(p,QRectF(7,7,16,16),int(ink.dark))
                return
            p.setPen(QColor(ink.body))
            p.setFont(font(12,True))
            align=Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter
            if self.kind=="preset":
                glyph(p,"layers",QRectF(8,5,18,18))
                modified=self.property("modified")
                if not self.compact:
                    r=QRectF(32,0,self.width()-49-(11 if modified else 0),self.height())
                    p.drawText(r,align,p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideMiddle,int(r.width())))
                    glyph(p,"chevronDown",QRectF(self.width()-19,8.5,11,11),ink.secondary)
                if modified:
                    p.setBrush(QColor(ink.focus))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QRectF(self.width()-(13 if self.compact else 30),11.5,5,5))
                return
            x=7 if self.compact else 6
            if not self.compact:
                from .measured_text import draw_line
                draw_line(p,QRectF(x+24,0,70,self.height()),self.text(),12.5,500,minimum_scale=.86)
            state,ready,fraction,enabled=self._signature or ("",False,0,True)
            if not enabled:
                fraction=0
            ring=QRectF(x+.825,7.825,16.35,16.35)
            rim=QColor(ink.title)
            rim.setAlphaF(.14)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pen(rim,1.65))
            p.drawEllipse(ring)
            if enabled and (fraction or ready):
                p.setPen(pen(ink.action,1.65))
                p.drawArc(ring,90*16,-round((1 if ready else fraction/1000)*5760))
            paused=state in ("battery","space","full") and fraction<1000
            key="lightningOff" if not enabled else "check" if ready else "pause" if paused else "lightning" if not fraction else ""
            if key:
                size=12 if key=="check" else 11 if key=="pause" else 12.5
                # An odd-sized 11 px bitmap snaps down and right by half a
                # pixel at 100%. Use the original vector at the ring centre.
                draw = vector_glyph if key=="pause" else glyph
                target = QRectF(0,0,size,size)
                target.moveCenter(ring.center())
                draw(p,key,target,ink.focus if ready else ink.body)


class PersistenceBadge(QAbstractButton):
    """EditorPersistenceIndicator. Successful writes and drafts take no space."""
    _labels = {
        "saved": "项目已自动保存", "editing": "正在编辑项目",
        "saving": "正在保存项目", "failed": "查看自动保存失败原因",
    }

    def __init__(self, window):
        super().__init__()
        self.win = window
        self.state = None
        self.message = ""
        self.setFont(font(11))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(self.show_reason)
        self.refresh()

    def refresh(self):
        w = self.win
        message = getattr(w, "_autosave_error", "")
        state = ("failed" if message else "saving" if getattr(w, "_auto_job", None) is not None else
                 "editing" if getattr(w.doc, "_gesture", None) is not None or getattr(w.doc, "dirty", False)
                 else "saved")
        if (state, message) == (self.state, self.message):
            return
        self.state, self.message = state, message
        failed = state == "failed"
        self.setAccessibleName(tr(self._labels[state]))
        self.setAccessibleIdentifier("editor.persistence." + state)
        self.setText(tr("保存失败") if failed else "")
        self.setToolTip(tr("自动保存失败：%@；点击查看").replace("%@", message) if failed else "")
        self.setEnabled(failed)
        self.setCursor(Qt.CursorShape.PointingHandCursor if failed else Qt.CursorShape.ArrowCursor)
        self.setFixedSize(29 + self.fontMetrics().horizontalAdvance(self.text()) if failed
                          else 12 if state == "saving" else 0, 24)
        self.update()

    def show_reason(self):
        if self.message:
            from .dialogs import alerts
            alerts(self.win, tr("保存失败"), tr("自动保存失败：%@").replace("%@", self.message))

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            if self.state == "saving":
                p.setBrush(QColor(ink.mark))
                p.drawEllipse(QRectF(3.5, 9.5, 5, 5))
            elif self.state == "failed":
                if self.underMouse() or self.isDown():
                    p.setBrush(QColor(ink.down if self.isDown() else ink.hover))
                    p.drawRoundedRect(QRectF(self.rect()), 9, 9)
                glyph(p, "warning", QRectF(6, 6, 12, 12), ink.body)
                p.setPen(QColor(ink.body))
                p.drawText(QRectF(23, 0, self.width()-29, 24),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())


class TitleBar(QWidget):
    def __init__(self,window):
        super().__init__()
        self.win=window
        self.setFixedHeight(52)
        self.setObjectName("sheet")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        r=row(self,(14,0,0,0),5)
        self.logo=Mark()
        r.addWidget(self.logo)
        title=row(gap=0)
        self.name=button("",self.begin)
        self.name.setStyleSheet("font-weight:600;font-size:13px;text-align:left;padding:0 8px;color:"+ink.title+";")
        self.name.setFixedHeight(28)
        self.name.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        title.addWidget(self.name)
        self.edit=QLineEdit()
        self.edit.setStyleSheet("font-size:13px;font-weight:600;padding:0 8px;")
        self.edit.setMaxLength(120)
        self.edit.setFixedHeight(28)
        title.addWidget(self.edit)
        self.edit.hide()
        self.edit.installEventFilter(self)
        self.edit.textChanged.connect(self.size_draft)
        self.edit.editingFinished.connect(self.commit)
        self.disclosure=tool("chevronDown","项目",lambda:window.project_menu(self.disclosure),22,10,ink.secondary)
        self.disclosure.setFixedHeight(28)
        title.addWidget(self.disclosure)
        self.pencil=tool("pencil","重命名项目",self.begin,28,15)
        self.pencil.setAccessibleIdentifier("editor.project.pencil")
        title.addWidget(self.pencil)
        r.addLayout(title)
        self.status=PersistenceBadge(window)
        r.addWidget(self.status)
        self.folder=tool("folder","在文件资源管理器中显示当前项目",lambda:window.invoke("folder"),30,17)
        self.folder.setAccessibleIdentifier("editor.project.reveal")
        r.addWidget(self.folder)
        r.addStretch(1)
        self.reveal=tool("sidebarRight","显示检查器",lambda:window.inspector_visible(True),30,16)
        self.reveal.hide()
        r.addWidget(self.reveal)
        self.preset=ToolbarAction("preset","场景预设",window.preset_menu,window)
        r.addWidget(self.preset)
        self.theme=ToolbarAction("appearance","切换为浅色外观" if ink.dark else "切换为深色外观",window.toggle_theme,window)
        r.addWidget(self.theme)
        self.delete=tool("trash","删除当前项目…",window.delete_project,30,16)
        r.addWidget(self.delete)
        self.settings_button=tool("settings","设置",lambda:window.invoke("settings"),30,16)
        r.addWidget(self.settings_button)
        sep=line(True)
        sep.setFixedHeight(16)
        r.addSpacing(6)
        r.addWidget(sep)
        r.addSpacing(6)
        self.options=ToolbarAction("options","导出偏好",lambda:window.invoke("preferences"),window)
        r.addWidget(self.options)
        self.export=button("导出",lambda:window.invoke("export"),"arrowUpRight","primary",15)
        self.export.setStyleSheet("font-weight:600;font-size:13px;border-radius:11px;padding:0 13px;")
        self.export.setToolTip(tr("导出成片（Ctrl+E）"))
        self.export.setFixedHeight(34)
        self.export.setMinimumWidth(76)
        r.addWidget(self.export)
        r.addSpacing(9)
        self.caption=CaptionButtons(window)
        r.addWidget(self.caption)
        self.refresh()

    def refresh(self):
        compact=self.width()<1120
        self.preset.update_width(compact)
        self.options.update_width(compact)
        limit=145 if compact else 240
        title=self.win.doc.data["title"]
        text=self.name.fontMetrics().elidedText(title,Qt.TextElideMode.ElideMiddle,limit-16)
        self.name.setText(text.replace("&","&&"))
        self.name.setFixedWidth(min(limit,self.name.fontMetrics().horizontalAdvance(text)+19))
        self.name.setToolTip(tr("点击重命名项目"))
        self.name.setAccessibleName(title)
        self.status.refresh()
        enabled=bool((self.win.origin or self.win.source) and self.edit.isHidden())
        self.folder.setEnabled(enabled)
        self.delete.setEnabled(enabled and self.win.can_delete_project())
        if not self.edit.isHidden():
            self.size_draft()

    def size_draft(self):
        limit=145 if self.width()<1120 else 240
        fm=self.edit.fontMetrics()
        self.edit.setFixedWidth(min(limit,max(96,max(fm.horizontalAdvance(t) for t in (self.win.doc.data["title"],self.edit.text()))+28)))

    def begin(self):
        if self.edit.isVisible():
            self.commit()
            return
        self.name.hide()
        self.edit.setText(self.win.doc.data["title"])
        self.size_draft()
        self.edit.show()
        self.edit.setFocus()
        self.edit.selectAll()
        symbol(self.pencil,"check",ink.focus)
        self.pencil.setToolTip(tr("完成"))
        self.pencil.setAccessibleName(tr("完成"))
        self.refresh()

    def commit(self,cancel=False):
        if self.edit.isHidden():
            return
        self.edit.hide()
        self.name.show()
        symbol(self.pencil,"pencil")
        self.pencil.setToolTip(tr("重命名项目"))
        self.pencil.setAccessibleName(tr("重命名项目"))
        value=self.edit.text().strip()
        if not cancel and value and self.win.doc.data["title"]!=value:
            with self.win.doc.edit("重命名"):
                self.win.doc.data["title"]=value
        self.refresh()

    def eventFilter(self,w,e):
        if w==self.edit and e.type()==QEvent.Type.KeyPress and e.key()==Qt.Key.Key_Escape:
            self.commit(True)
            return True
        return super().eventFilter(w,e)

    def resizeEvent(self,event):
        self.refresh()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.win.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.win.toggle_max()

    def contextMenuEvent(self, ev):
        self.win.file_menu(self, ev.globalPos())
