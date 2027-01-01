"""Project window chrome, in-window sheets and shared library controls."""
from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import QColor, QIcon, QPalette, QPainter, QPen, QKeySequence, QShortcut, QCursor
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QLineEdit, QLabel, QPushButton, QAbstractButton,
                               QGraphicsOpacityEffect, QFileDialog, QStyle, QStyleOptionButton)
from ui_motion import Motion, reduced
from .theme import ink, tr, row, col, line, glyph, icon, font
from .windows_frame import window_flags, native_message, apply_native_frame, CaptionButtons
from .project_art import block, text, CENTER, HAND, divider, selection_wash
from . import jobs, projects, storage


def label(parent, name, size=13, bold=False, color=None):
    w = QLabel(tr(name),parent)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setStyleSheet(f"background:transparent;color:{color or ink.title};font-size:{size}px;font-weight:{600 if bold else 500};")
    return w


class LibraryLabel(QPushButton):
    """Match the original label's HStack without Qt's fixed icon/text spacing."""
    def __init__(self, name, parent, spacing):
        super().__init__(name,parent)
        self.spacing=spacing

    def label_width(self):
        return self.iconSize().width()+self.spacing+self.fontMetrics().horizontalAdvance(self.text())

    def sizeHint(self):
        hint=super().sizeHint()
        hint.setWidth(self.label_width())
        return hint

    def paintEvent(self,event):
        option=QStyleOptionButton()
        self.initStyleOption(option)
        option.text=""
        option.icon=QIcon()
        with QPainter(self) as p:
            self.style().drawControl(QStyle.ControlElement.CE_PushButton,option,p,self)
            size=self.iconSize()
            x=(self.width()-self.label_width())//2
            mode=QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            self.icon().paint(p,x,(self.height()-size.height())//2,size.width(),size.height(),CENTER,mode)
            p.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
            p.drawText(self.rect().adjusted(x+size.width()+self.spacing,0,0,0),
                       Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter,self.text())


def button(parent, name, callback, mark=None, *, size=13, icon_size=16, spacing=None, color=None, primary=False,
           bg="transparent", radius=9, bold=False, tip=None):
    w = QPushButton(tr(name),parent) if spacing is None else LibraryLabel(tr(name),parent,spacing)
    w.setAutoDefault(False)
    w.setCursor(HAND)
    w.setAccessibleName(tr(name or tip or ""))
    if tip:
        w.setToolTip(tr(tip))
    tone = ink.inverse if primary else color or ink.title
    disabled_bg,disabled_text=("#557391","#2f4560") if ink.dark else ("#8aafe2","#c5d7f1")
    if mark:
        w.setIcon(icon(mark, icon_size, tone))
        w.setIconSize(QSize(icon_size,icon_size))
    w.setStyleSheet(f"""
        QPushButton {{ color:{tone};background:{ink.action if primary else bg};border:none;
           font-size:{size}px;font-weight:{600 if primary or bold else 500};padding:0;border-radius:{radius}px; }}
        QPushButton:pressed {{ background:{ink.focus if primary else ink.hover}; }}
        QPushButton:disabled {{ color:{disabled_text if primary else ink.dim};background:{disabled_bg if primary else bg}; }}
        """)
    w.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    w.clicked.connect(lambda:callback())
    return w


def field(parent, hint, *, size=13, left=10, bg=None, bold=False, header=False):
    w = QLineEdit(parent)
    w.setPlaceholderText(tr(hint))
    w.setAccessibleName(tr(hint))
    placeholder="#626262" if ink.dark else "#b6b6b6"
    if header:
        placeholder="#585858" if ink.dark else "#b4b4b4"
    elif bg=="transparent":
        placeholder="#595959" if ink.dark else "#c0c0c0"
    w.setStyleSheet(f"""QLineEdit {{ color:{ink.secondary if header else ink.title};background:{bg or ink.textField};border:none;
        padding:0px {min(left,10)}px 0px {left}px;border-radius:9px;font-size:{size}px;
        selection-color:{ink.title};selection-background-color:{'#3f638b' if ink.dark else '#b3d7ff'};
        placeholder-text-color:{placeholder};
        font-weight:{600 if bold else 500}; }}""")
    return w


def search(parent,hint,clear=False,bg=None):
    edit = field(parent,hint,left=31,bg=bg or ("#212121" if ink.dark else "#efefef"),header=bg is None)
    mark=QLabel(edit)
    mark.setPixmap(icon("search",17,ink.secondary if bg is None else ink.title).pixmap(17,17))
    mark.setGeometry(10 if bg is None else 8,7 if bg is None else 8,17,17)
    mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    if clear:
        reset=button(edit,"",edit.clear,"clear",tip="清除搜索",color=ink.secondary)
        edit.reset_btn=reset
        reset.setGeometry(150,5,21,21)
        reset.hide()
        edit.setTextMargins(0,0,18,0)
        edit.textChanged.connect(lambda q:reset.setVisible(bool(q)))
    return edit


class HistoryButton(QAbstractButton):
    def __init__(self, library, step, tip, mark):
        super().__init__(library)
        self.setFixedSize(27,28)
        self.setAccessibleName(tr(tip))
        self.setToolTip(tr(tip))
        self.setCursor(HAND)
        self.mark, self.step = mark, step
        self.clicked.connect(lambda:library.travel(step))
        self.swipe = Motion(self,"settle",lambda _:self.update())

    def feedback(self, amount):
        if amount:
            self.swipe.stop()
            self.swipe.current = min(1.,max(0.,amount))
            self.update()
        elif self.swipe.current:
            self.swipe.play(0.)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            amount = min(1.,max(0.,self.swipe.current))
            if amount:
                p.setOpacity(amount)
                block(p,QRectF(self.rect()),selection_wash(),7)
                if not reduced():
                    p.translate(2*self.step*amount,0.)
            p.setOpacity(1. if self.isEnabled() else .34)
            glyph(p,self.mark,QRectF(5,5.5,17,17),ink.focus if amount else ink.body)


class Window(QMainWindow):
    def __init__(self,host,title,width,height,minimum,bar_height):
        super().__init__(None,window_flags())
        self.host = host
        self.appearance = (ink.dark, ink.language)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        root = QWidget(self)
        root.setObjectName("sheet")
        self.setCentralWidget(root)
        self.body = col(root)
        self.header = QWidget()
        self.header.setFixedHeight(bar_height)
        self.head = row(self.header,(18,0,0,0),15)
        self.header.caption = CaptionButtons(self,self.header)
        self.body.addWidget(self.header)
        self.body.addWidget(line())
        area = (QApplication.screenAt(QCursor.pos()) or self.screen()).availableGeometry()
        w,h = min(width,area.width()-26),min(height,area.height()-30)
        self.setMinimumSize(min(w,minimum[0]),min(h,minimum[1]))
        self.resize(w,h)
        self.move(area.center()-self.rect().center())
        self.setStyleSheet(f"QWidget#sheet{{background:{ink.sheet};}} QFrame#hair{{background:{divider()};border:none;}}")
        self.sheet = None

    def replace_with(self,other):
        """Keep the placement and activation of the window across a palette/locale change."""
        active=self.isActiveWindow()
        other.setGeometry(self.normalGeometry() if self.isMaximized() or self.isMinimized() else self.geometry())
        other.setWindowState(self.windowState())
        if self.isVisible():
            other.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating,not active)
            other.show()
            other.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating,False)
        self.close()
        if active:
            other.activateWindow()

    def showEvent(self,event):
        super().showEvent(event)
        apply_native_frame(self)

    def nativeEvent(self, kind, message):
        if getattr(self,"sheet",None) and int(self.sheet.isVisible()):
            # Keep the title bar behind the sheet inert.
            import ctypes
            from ctypes import wintypes
            if QApplication.platformName()=="windows" and ctypes.cast(int(message),ctypes.POINTER(wintypes.MSG)).contents.message==0x84:
                return True,1
        result = native_message(self,message)
        return (True,result) if result is not None else super().nativeEvent(kind,message)

    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,"sheet",None):
            self.sheet.setGeometry(self.rect())

    def front(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()


class Sheet(QWidget):
    def __init__(self,window,width,height):
        super().__init__(window)
        self.owner=window
        self.saved_focus=window.focusWidget()
        self.busy=False
        window.sheet=self
        self.setGeometry(window.rect())
        self.box=QWidget(self)
        self.box.setObjectName("projectSheet")
        self.box.setStyleSheet(f"QWidget#projectSheet{{background:{ink.raised};border-radius:14px;}}")
        self.box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.box.resize(width,height)
        self.effect=QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.effect)
        self.motion=Motion(self,"panel",lambda v:self.effect.setOpacity(min(1.,max(0.,v))))
        self.motion.finished.connect(lambda:self.effect.setEnabled(False))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.owner.centralWidget().setEnabled(False)

    def present(self,focus):
        self.show()
        self.raise_()
        focus.setFocus()
        self.motion.play()

    def dismiss(self):
        if self.busy:
            return
        self.owner.sheet=None
        self.owner.centralWidget().setEnabled(True)
        self.hide()
        self.deleteLater()
        (self.saved_focus or self.owner).setFocus()

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.dismiss()
        elif event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and self.ok.isEnabled():
            self.ok.click()
        event.accept()

    def resizeEvent(self,event):
        if hasattr(self,"box"):
            self.box.move((self.width()-self.box.width()+1)//2,(self.height()-self.box.height())//2)

    def paintEvent(self,event):
        with QPainter(self) as p:
            # AppKit sheets mute the inactive window's controls. The dark
            # material keeps the original surface colour behind the sheet.
            if ink.dark:
                p.fillRect(self.rect(),QColor(20,20,20,151))
            else:
                p.fillRect(self.rect(),QColor(252,252,252,122))
                p.fillRect(self.rect(),QColor(0,0,0,50))


class ImportCard(QWidget):
    def __init__(self,stage):
        super().__init__()
        self.stage=stage
        self.target=False
        self.setFixedSize(560,312)
        self.choose=button(self,"导入素材",stage.pick,primary=True,size=14,radius=10)
        self.choose.setGeometry(205,204,150 if ink.language=="en" else 100,38)
        self.choose.move((560-self.choose.width())//2,204)
        from .assistant_setup import ActivityRing
        self.progress=ActivityRing(20,parent=self)
        self.progress.move(270,128)
        self.progress.hide()
        self.error=label(self,"",12,color=ink.signal)
        self.error.setAlignment(CENTER)
        self.error.setWordWrap(True)
        self.error.setGeometry(20,258,520,49)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen=QPen(QColor(ink.focus if self.target else ("#33ffffff" if ink.dark else "#33000000")),1.5)
            pen.setDashPattern([4,10/3])
            p.setPen(pen)
            p.setBrush(QColor(ink.selection if self.target else ink.sheet))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1,1,-1,-1),20,20)
            if self.stage.busy:
                text(p,QRectF(0,162,560,26),tr("正在将素材复制到项目…"),13,ink.title,align=CENTER)
                return
            glyph(p,"importCard",QRectF(260,71,40,40),ink.focus)
            text(p,QRectF(0,125,560,31),tr("将视频或图片拖到这里"),21,ink.title,True,CENTER)
            text(p,QRectF(0,165,560,24),tr("素材会复制到项目，并按顺序加入主轨。"),13,ink.secondary,align=CENTER)


class ImportStage(Window):
    def __init__(self,host,doc,origin,source):
        super().__init__(host,doc.data["title"],1600,960,(720,520),54)
        self.centralWidget().setStyleSheet(f"QWidget#sheet{{background:{ink.page};}}")
        self.doc,self.origin,self.source=doc,origin,source
        self.expected=storage.signature(source)
        self.busy=False
        title=label(self,"",14,True)
        title.setText(doc.data["title"])
        title.setMinimumWidth(0)
        self.head.addWidget(title,1)
        self.library=button(self,"项目库",host.show_library,color=ink.focus)
        self.head.addWidget(self.library)
        self.head.addWidget(self.header.caption)
        self.card=ImportCard(self)
        self.body.addStretch()
        self.body.addWidget(self.card,0,CENTER)
        self.body.addStretch()
        self.body.addWidget(line())
        bottom=row(None,24,9)
        mark=QLabel()
        mark.setPixmap(icon("opening",17,ink.secondary).pixmap(17,17))
        bottom.addWidget(mark)
        bottom.addWidget(label(self,"画面",13,color=ink.secondary))
        bottom.addWidget(line(True))
        track=QWidget()
        track.setFixedHeight(64)
        track.setStyleSheet(f"background:{'#181818' if ink.dark else '#e5e6e6'};border-radius:8px")
        bottom.addWidget(track,1)
        self.body.addLayout(bottom)
        self.setAcceptDrops(True)
        QShortcut(QKeySequence("Ctrl+I"),self,activated=self.pick)
        QShortcut(QKeySequence("Ctrl+O"),self,activated=lambda:None if self.busy else host.open_file())
        QShortcut(QKeySequence("Ctrl+W"),self,activated=self.close)

    def refresh_appearance(self):
        other=ImportStage(self.host,self.doc,self.origin,self.source)
        # Don't reset the conflict check if an external process changed the manifest.
        other.expected=self.expected
        other.card.error.setText(self.card.error.text())
        other.card.error.setToolTip(self.card.error.toolTip())
        self.host.stage=other
        self.replace_with(other)

    def pick(self):
        if not self.busy:
            paths,_=QFileDialog.getOpenFileNames(self,tr("导入素材"),"",
                tr("视频和图片")+" (*.mov *.mp4 *.m4v *.png *.jpeg *.jpg *.heic *.gif *.webp *.tiff)")
            if paths:
                self.accept_files(paths)

    def dragEnterEvent(self,event):
        if not self.busy and event.mimeData().hasUrls() and all(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
            self.card.target=True
            self.card.update()

    def dragLeaveEvent(self,event):
        self.card.target=False
        self.card.update()

    def dropEvent(self,event):
        self.dragLeaveEvent(event)
        if not self.busy:
            event.acceptProposedAction()
            self.accept_files([u.toLocalFile() for u in event.mimeData().urls()])

    def accept_files(self,paths,callback=None):
        if self.busy or self.host.busy or self.host.stage is not self:
            raise RuntimeError("项目正在切换。")
        self.busy=self.host.busy=True
        self.library.setEnabled(False)
        self.card.error.clear()
        self.card.error.setToolTip("")
        self.card.choose.hide()
        self.card.progress.show()
        self.card.update()
        data,source,expected=self.doc.data,self.source,self.expected
        native=self.origin is None
        parent=self.host.recordings

        def run(progress,cancel):
            if native:
                return projects.create(parent,data["title"],data["ratio"],data["fps"],paths,cancel=cancel,progress=progress)
            projects.import_batch(data,source,expected,paths,progress,cancel)
            return source

        def done(file=None,error=None):
            self.busy=self.host.busy=False
            self.library.setEnabled(True)
            self.card.progress.hide()
            self.card.choose.show()
            self.card.update()
            if error:
                message=str(error) or tr("无法导入素材。")
                self.card.error.setText(message)
                self.card.error.setToolTip(message)
            elif not self.host.open_file(file,reload=True):
                error=RuntimeError(tr("无法打开项目"))
            if callback:
                callback(error)
        jobs.Job(run,done,lambda exc:done(error=exc))

    def closeEvent(self,event):
        if self.busy:
            event.ignore()
            return
        super().closeEvent(event)
        if self.host.stage is self:
            self.host.stage=None
            self.host.shell.editor_open=False
            self.host.update_bridge()
            if not self.host.busy and not self.host.quitting:
                self.host.return_to_recorder()
