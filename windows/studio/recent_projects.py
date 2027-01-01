"""The editor's recent recordings sheet. Opening, previewing and importing are separate actions."""
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt, QEvent, QRectF, QTimer, QUrl
from PySide6.QtGui import QColor, QPainter
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
from PySide6.QtWidgets import QWidget, QGridLayout, QScrollArea
from ui_motion import reduced
from . import jobs, media, projects, recordings
from .app_dialog import DocumentSheet
from .project_art import block, fill_image, text, divider, CENTER
from .project_view import relative
from .project_widgets import button, label
from .theme import ink, tr, glyph, line, row, col


class Tile(QWidget):
    preview_rect = QRectF(9,9,192,103)

    def __init__(self, sheet, item):
        super().__init__()
        self.sheet, self.item = sheet, item
        self.current = item.source == sheet.editor.source
        self.preview = self.image = self.frame = None
        self.setFixedSize(210, 175)
        self.hovering_preview = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.open = button(self, "", lambda: sheet.choose(item.source), tip="当前项目" if self.current else "打开项目")
        self.open.setEnabled(not self.current)
        self.open.setGeometry(9, 9, 192, 126)
        self.add = button(self, "导入素材", lambda: sheet.add(self), "plus", size=12,
                          icon_size=11, color=ink.focus, bg="#2c3238" if ink.dark else "#e8eff9", radius=7)
        self.add.ensurePolished()
        width=max(80,self.add.sizeHint().width()+12)
        self.add.setGeometry(201-width,142,width,24)
        self.add.setEnabled(False)
        self.state = label(self, "当前项目" if self.current else "", 12, color=ink.focus)
        self.state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.fit_state()
        self.state.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.add.setVisible(not self.current)
        self.delay = QTimer(self, singleShot=True, interval=220)
        self.delay.timeout.connect(self.play)
        sheet.work(self.load, self.loaded, lambda exc: self.loaded(None))

    def fit_state(self):
        self.state.ensurePolished()
        width=min(170,self.state.sizeHint().width()+2)
        self.state.setGeometry(201-width,142,width,24)

    def load(self, report, cancel):
        preview = recordings.preview([self.item.source], None, cancel)[0]
        raw = preview.items[0]
        try:
            picture = jobs.image_bgr(media.thumbnail(raw["path"], 0, 380, 206))
        except (OSError, ValueError, IndexError):
            picture = None
        return preview, picture

    def loaded(self, value):
        if value:
            self.preview, self.image = value
        if not self.current:
            if self.preview is None:
                self.add.hide()
                self.state.setText(tr("无可用录制"))
                self.state.setStyleSheet(f"color:{ink.secondary};font-size:12px;background:transparent")
                self.fit_state()
            elif self.preview.items[0]["path"] in self.sheet.known:
                self.imported()
            else:
                self.add.setEnabled(True)
        self.update()
        if self.hovering_preview:
            self.delay.start()

    def imported(self):
        self.add.hide()
        self.state.setText(tr("已导入"))
        self.fit_state()
        self.update()

    def event(self, event):
        if event.type() in (QEvent.Type.HoverEnter,QEvent.Type.HoverMove,QEvent.Type.HoverLeave):
            over = event.type()!=QEvent.Type.HoverLeave and self.preview_rect.contains(event.position())
            if over != self.hovering_preview:
                self.hovering_preview = over
                if over and self.preview and not reduced():
                    self.delay.start()
                elif not over:
                    self.delay.stop()
                    if self.sheet.playing is self:
                        self.sheet.stop()
        return super().event(event)

    def play(self):
        if self.isVisible() and self.hovering_preview and self.preview and not reduced() and not self.sheet.busy:
            self.sheet.play(self)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            block(p, QRectF(self.rect()).adjusted(.5,.5,-.5,-.5), "#2b2b2b" if ink.dark else "#f5f5f5",
                  14, ink.focus if self.current else ("#404040" if ink.dark else "#dedede"))
            preview = self.preview_rect
            if self.current:
                p.setOpacity(.5)
            block(p, preview, ink.textField, 8)
            fill_image(p, self.frame if self.frame is not None else self.image, preview, 8)
            if self.preview:
                length = recordings.recording_duration(self.preview.items[0]["source_duration"])
                w = 10+len(length)*6.5
                box = QRectF(195-w,88,w,18)
                block(p, box, QColor(0,0,0,148), 5)
                text(p, box, length, 11, "white", True, CENTER, True)
            else:
                glyph(p, "film", QRectF(92,49,23,23), ink.secondary)
            text(p, QRectF(9,118,192,19), self.item.title, 13, ink.title, True)
            p.setOpacity(1.)
            right=self.state.x() if self.add.isHidden() else self.add.x()
            if self.state.text()==tr("已导入"):
                right-=14
            if self.preview:
                text(p, QRectF(9,142,max(1,right-14),24), relative(self.item.modified), 11.5, ink.secondary, medium=True)
            if self.state.text()==tr("已导入"):
                glyph(p,"check",QRectF(self.state.x()-14,148,11,11),ink.focus)


class RecentProjects(DocumentSheet):
    def __init__(self, editor):
        super().__init__(editor, "最近项目", 696, radius=16)
        self.editor = editor
        self.setFixedHeight(542)
        self.busy = self.dead = False
        self.importing = None
        self.target = self.playing = None
        self.tasks = set()
        self.known = {r["path"] for r in recordings.raw_sources(editor.doc.data)}
        main = col(self, 21, 15)
        self.setStyleSheet(self.styleSheet()+f"QFrame#hair{{background:{divider(True)};border:none;}}")
        head = row(None, 0, 10)
        head.addWidget(label(self, "最近项目", 19, True))
        head.addStretch()
        self.library = button(self, "项目库", lambda: self.choose("library"), "cardGrid", color=ink.focus)
        self.dismiss = button(self, "", self.reject, "close", icon_size=14, bg=ink.control, radius=8, tip="关闭")
        self.dismiss.setFixedSize(29,29)
        head.addWidget(self.library)
        head.addWidget(self.dismiss)
        main.addLayout(head)
        main.addWidget(line())
        self.empty = label(self, "暂无最近项目", 13, color=ink.secondary)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.hide()
        main.addWidget(self.empty, 1)
        self.scroll = QScrollArea()
        self.scroll.setStyleSheet("QScrollArea {border:none;background:transparent;}")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().setFixedWidth(6)
        body = QWidget()
        self.grid = QGridLayout(body)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.grid.setContentsMargins(0,2,0,2)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(14)
        self.scroll.setWidget(body)
        body.setAutoFillBackground(False)
        main.addWidget(self.scroll, 1)
        main.addWidget(line())
        self.footer = label(self, "悬停预览原始录制。导入会将录制和标记复制到本项目素材中，不会改变时间线。", 12, color=ink.secondary)
        self.footer.setWordWrap(True)
        main.addWidget(self.footer)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self.show_frame)
        self.player.setVideoSink(self.sink)
        from .assistant_setup import ActivityRing
        self.progress = ActivityRing(16, parent=self)
        self.progress.move(340,263)
        root, known = editor.host.recordings, editor.host.index.known()
        self.work(lambda report,cancel: projects.scan(root,known,cancel), self.loaded, lambda exc:self.loaded([]))

    def work(self, execute, ready, fail, executor=jobs.thumb_pool):
        def complete(value, handler):
            self.tasks.discard(job)
            if not self.dead:
                handler(value)
        job = jobs.Job(execute, lambda v:complete(v,ready), lambda e:complete(e,fail), executor=executor)
        self.tasks.add(job)

    def loaded(self, items):
        self.progress.hide()
        self.empty.setVisible(not items)
        self.scroll.setVisible(bool(items))
        for i, project in enumerate(self.editor.host.index.order(items)[:18]):
            self.grid.addWidget(Tile(self, project), i//3, i%3)

    def play(self, tile):
        self.stop()
        self.playing = tile
        self.player.setSource(QUrl.fromLocalFile(tile.preview.items[0]["path"]))
        # QMediaPlayer without an audio output never plays audio.
        self.player.play()

    def show_frame(self, frame):
        if self.playing and frame.isValid():
            self.playing.frame = frame.toImage()
            self.playing.update()

    def stop(self):
        if self.playing:
            old, self.playing = self.playing, None
            self.player.stop()
            self.player.setSource(QUrl())
            old.frame = None
            old.update()

    def add(self, tile):
        if self.busy or not tile.preview or tile.current:
            return
        self.stop()
        try:
            parent=recordings.import_directory(self.editor)
        except (OSError,RuntimeError,ValueError) as exc:
            self.failure(exc)
            return
        doc = deepcopy(self.editor.doc.data)
        preview = tile.preview
        self.importing = tile
        tile.add.hide()
        self.set_busy(True)
        self.progress.move(tile.mapTo(self, tile.add.geometry().center()) - self.progress.rect().center())
        self.progress.raise_()
        def prepared(value):
            try:
                path = recordings.apply(self.editor.doc, value)
                self.known.add(preview.items[0]["path"])
                tile.imported()
                self.editor.library.reveal_recording(path)
                self.set_busy(False)
            except Exception as exc:
                self.failure(exc)
        self.work(lambda report,cancel: recordings.prepare(doc, [preview], parent, True, False, report, cancel),
                  prepared, self.failure, jobs.pool)

    def failure(self, exc):
        self.set_busy(False)
        self.footer.setText(str(exc))
        self.footer.setStyleSheet(f"color:{ink.signal};font-size:12px;")

    def set_busy(self, value):
        self.busy = value
        if not value and self.importing is not None:
            tile,self.importing=self.importing,None
            tile.add.setVisible(not tile.state.text() and not tile.current)
        for widget in (self.scroll,self.library,self.dismiss):
            widget.setEnabled(not value)
        self.progress.setVisible(value)

    def choose(self, target):
        if not self.busy:
            self.target = target
            self.accept()

    def done(self, result):
        if self.busy:
            return
        self.stop()
        self.dead = True
        for task in self.tasks:
            task.cancel()
        super().done(result)


def show_recent(editor):
    editor.monitor.pause()
    dialog = RecentProjects(editor)
    dialog.exec()
    target = dialog.target
    dialog.deleteLater()
    if target == "library":
        QTimer.singleShot(0, editor, editor.host.show_library)
    elif target:
        QTimer.singleShot(0, editor, lambda:editor.host.open_file(Path(target)))
