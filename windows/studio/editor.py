"""Windows workspace following EditorWorkspaceLayout and SkyInk."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QPointF, QSize, QTimer, QRectF, QSignalBlocker, Signal, QEvent
from PySide6.QtGui import QColor, QPainter, QPen, QKeySequence, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QToolButton,
    QSplitter,
    QSizePolicy,
    QButtonGroup,
    QLineEdit,
    QAbstractSpinBox,
    QPlainTextEdit,
    QTextEdit,
    QComboBox,
    QInputDialog,
)
from .theme import (
    ink,
    tr,
    style_sheet,
    panel,
    line,
    row,
    col,
    tool,
    button,
    label,
    menu,
    icon,
    glyph,
)
from .dialogs import hotkeys, flag
from .document import track, project_for_render, clip_at
from .jobs import Samples, fingerprint
from .timeline import Timeline
from .monitor import Monitor
from .inspector import Inspector, RATIOS
from .library import Rail, Library
from .operations import EditorOperations


from .chrome import TitleBar
from .windows_frame import apply_native_frame, native_message, place_normal_window, window_flags
from .workspace import Workspace


class Editor(Workspace,EditorOperations, QMainWindow):
    closed = Signal(object)

    def __init__(self, host, doc, origin, source):
        super().__init__()
        self.host = host
        self.doc = doc
        self.origin = origin
        self.source = Path(source).resolve()
        self.settings = host.settings
        self.resources = host.resources
        self.cache_dir = host.cache_dir
        self.clipboard = None
        self.is_closed = False
        self._closing = False
        self._close_after_export = False
        self._force = False
        self._full = None
        self._focus_view = None
        self._wide_view = None
        self.voiceover = None
        self.layout_ready = False
        self._initial_layout()
        self._ai_job = None
        self._mcp_job = None
        self._preparing = None
        self._cache_check = None
        self._cache_task = None
        self._last_mix = None
        from .storage import signature

        self._saved_signature = signature(origin) if origin else None
        # Imported Mac packages keep their original serialization. Track them
        # separately for Reveal and the explicit Move to Trash command.
        self._opened_package = self.source/"project.json" if self.source.is_dir() else self.source
        self._opened_signature = signature(self._opened_package)
        self._auto_job = None
        self._autosave_error = ""
        self._manual_save = False
        self._last_title = ""
        self._pending_feedback = ""
        self._shortcuts = hotkeys(self.settings)
        self.samples = Samples(self)
        self.auto_timer = QTimer(self)
        self.auto_timer.setSingleShot(True)
        self.auto_timer.timeout.connect(self.autosave)
        self.cache_timer = QTimer(self)
        self.cache_timer.setSingleShot(True)
        self.cache_timer.timeout.connect(self.cache_check)
        self.setWindowTitle(doc.data["title"] + " — DogSC")
        self.setWindowFlags(window_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea,False)
        apply_native_frame(self)
        self.setAcceptDrops(True)
        self.setMinimumSize(840, 600)
        self.setStyleSheet(style_sheet())
        self.root = panel()
        self.setCentralWidget(self.root)
        self.top = col(self.root)
        self.header = TitleBar(self)
        self.top.addWidget(self.header)
        self.top.addWidget(line())
        self.stack = QSplitter(Qt.Orientation.Vertical)
        self.stack.setChildrenCollapsible(False)
        self.stack.setHandleWidth(1)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(1)
        self.stack.addWidget(self.split)
        self.left = panel("tools")
        side = row(self.left)
        self.rail = Rail()
        if manager := getattr(getattr(host, "shell", None), "_updates", None):
            self.rail.attach_updates(manager)
        side.addWidget(self.rail)
        self.divider = line(True)
        side.addWidget(self.divider)
        self.library = Library(doc, self.samples,host)
        self.library.setMinimumWidth(250)
        self.library.setMaximumWidth(480)
        side.addWidget(self.library)
        self.split.addWidget(self.left)
        # Construct the inspectors and all UI icons before initializing two
        # parallel video decoders. The first render uses the final canvas size.
        self.monitor = Monitor(doc, self.cache_dir / "mix", defer_preview=True)
        self.split.addWidget(self.monitor)
        self.inspector = Inspector(doc,self.settings)
        self.split.addWidget(self.inspector)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.split.setStretchFactor(2, 0)
        self.bottom = panel()
        lower = col(self.bottom)
        self.timeline = Timeline(doc, self.samples, settings=self.settings)
        self.timeline.setMinimumWidth(350)
        self._toolbar(lower)
        lower.addWidget(line())
        lower.addWidget(self.timeline, 1)
        self.stack.addWidget(self.bottom)
        self.stack.setStretchFactor(0, 1)
        self.stack.setStretchFactor(1, 0)
        self.top.addWidget(self.stack, 1)
        self.toast = label("")
        self.toast.setParent(self.root)
        self.toast.setStyleSheet(
            "color:white;background:rgba(24,28,36,225);padding:8px 16px;border-radius:8px;"
        )
        self.toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toast.hide()
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast.hide)
        self._connect()
        from .editor_focus import MonitorMode
        self.monitor_mode = MonitorMode(self)
        from .motion_editor import MotionEditor
        self.motion_editor = MotionEditor(self)
        from .background import BackgroundExport
        self.background_export=BackgroundExport(self, self.header.options.check_progress)
        self.doc.changed = self.document_changed
        self.doc.flush_text = self._commit_text
        self.doc.lock_notice = self.notify
        self.apply_settings()
        self.library.restore_page()
        self.rail.choose(self.library.section)
        self.sync()
        self._layout_window()
        self._zoom_key="timeline/zoom/"+fingerprint(str(self.source).casefold())
        self.timeline.set_zoom(self.settings.value(self._zoom_key,1.,type=float))
        from .editor_tour import EditorTour
        self.tour=EditorTour(self)
        self.cache_timer.start(450)
        self.monitor.defer_preview = False
        QTimer.singleShot(0, self.monitor, self.monitor.request)
        from .title_scenes import refresh_spans
        refresh_spans(self)

    def _toolbar(self, lower):
        self.bar = panel()
        self.bar.setFixedHeight(48)
        layout = row(self.bar, (10, 0, 10, 0), 2)
        self.buttons = {}
        self.bar_seps=[]

        def add(k, g, tip, cb=None, w=28, size=16, check=False, bar=None):
            btn = tool(g, tip, cb or (lambda: self.invoke(k)), w, size, ink.secondary if g.startswith("timeline.") else "",check=check)
            (bar if bar is not None else layout).addWidget(btn)
            self.buttons[k] = btn
            btn.setProperty("accessibilityIdentifier","editor.timeline."+k)
            return btn

        def sep():
            a=QWidget()
            a.setFixedSize(15,15)
            ar=row(a)
            ar.addWidget(line(True),0,Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(a)
            self.bar_seps.append(a)

        group = panel("group")
        buttons = row(group, 2, 0)
        self.modes = QButtonGroup(self)
        group.setFixedHeight(31)
        for k, g, t in [
            ("select", "timeline.pointer", "选择  A"),
            ("cut", "timeline.cut", "切割  B"),
            ("hand", "timeline.hand", "平移  H"),
        ]:
            b = add(k, g, t, w=35, size=16, check=True, bar=buttons)
            b.setObjectName("segment")
            b.setFixedHeight(27)
            self.modes.addButton(b)
        self.buttons["select"].setChecked(True)
        from .segmented import SelectionThumb
        self.mode_thumb = SelectionThumb(group,self.modes.buttons())
        layout.addWidget(group)
        layout.addSpacing(8)
        add("undo", "timeline.undo", "撤销  Ctrl+Z")
        add("redo", "timeline.redo", "重做  Ctrl+Y")
        sep()
        add("split", "timeline.split", "分割  S")
        add("freeze", "timeline.freezeFrame", "在播放头定格")
        add("duplicate", "timeline.duplicate", "制作副本  Ctrl+D",w=29)
        add("delete", "timeline.trash", "删除  Delete")
        layout.addSpacing(2)
        from .marker_menu import MarkerControl
        marker = add("marker", "bookmark", "录制标记", lambda: self.marker_control.show(), size=14)
        self.marker_control = MarkerControl(self, marker)
        layout.addSpacing(2)
        add("add", "timeline.plus", "添加到时间线",w=29)
        layout.addSpacing(2)
        add("voice", "microphone", "从播放头录制旁白",w=29,size=17).setProperty("accessibilityIdentifier","editor.timeline.voiceover")
        layout.addSpacing(2)
        sep()
        layout.addSpacing(2)
        from .assistant_status import TimelineAssistant
        self.assistant_toolbar = TimelineAssistant(self)
        self.ai_button = self.assistant_toolbar.action
        layout.addWidget(self.assistant_toolbar)
        layout.addStretch()
        group = panel("group")
        buttons = row(group, 2, 0)
        self.view_modes = QButtonGroup(self)
        group.setFixedHeight(31)
        for k, g, t in [("thumb", "timeline.picture", "画面"), ("wave", "timeline.wave", "波形")]:
            b = add(k, g, t, w=35, check=True, bar=buttons)
            b.setObjectName("segment")
            b.setFixedHeight(27)
            self.view_modes.addButton(b)
        self.buttons["thumb"].setChecked(True)
        self.display_thumb = SelectionThumb(group,self.view_modes.buttons())
        layout.addWidget(group)
        layout.addSpacing(2)
        add("snap", "timeline.magnet", "吸附  N", w=29,check=True)
        layout.addSpacing(2)
        add("hover", "timeline.eye", "扫视", w=29,check=True)
        layout.addSpacing(2)
        sep()
        layout.addSpacing(2)
        add("fit", "timeline.fit", "显示完整时间线  F",w=29)
        layout.addSpacing(2)
        add("zoom_out", "timeline.minus", "缩小时间线", w=28, size=14)
        from .parameters import ParameterSlider
        self.zoom = ParameterSlider(0, 100, 0, 0, None)
        self.zoom.continuous = True
        self.zoom.setAccessibleName(tr("时间线缩放"))
        self.zoom.setFixedSize(96,28)
        self.zoom.parameterChanged.connect(self.timeline.slider_zoom)
        layout.addWidget(self.zoom)
        add("zoom_in", "timeline.plus", "放大时间线", w=28, size=14)
        layout.addSpacing(2)
        add("shortcuts", "keyboard", "键盘快捷键", w=28, size=17)
        self.zoom_level(0)
        self.show_inspector = self.header.reveal
        self.buttons["show_inspector"]=self.show_inspector
        lower.addWidget(self.bar)

    def _connect(self):
        self.rail.switch.connect(self.activate_page)
        self.rail.record.connect(lambda: self.invoke("record"))
        from .recent_projects import show_recent
        self.rail.projects.connect(lambda: show_recent(self))
        self.library.collapse.connect(self.collapse_library)
        self.library.selected.connect(self.open_item)
        self.library.addAsset.connect(lambda p, d, span: self.add_media(p, self.doc.position, d, span))
        self.library.playAsset.connect(self.monitor.pause)
        self.library.filesAdded.connect(self.import_paths)
        self.library.createTitle.connect(lambda v: self.add_effect("text", **v))
        self.library.action.connect(self.invoke)
        self.library.command.connect(self.run_assistant)
        self.inspector.collapse.connect(lambda: self.inspector_visible(False))
        self.inspector.action.connect(self.invoke)
        self.inspector.titleEdited.connect(self.library.sync_cues)
        self.inspector.info.connect(self.notify)
        self.timeline.seek.connect(self.monitor.seek)
        self.timeline.scrubStarted.connect(self.monitor.begin_scrubbing)
        self.timeline.scrubEnded.connect(self.monitor.end_scrubbing)
        self.timeline.displayMode.connect(lambda wave:self.invoke("wave" if wave else "thumb"))
        self.timeline.addMarker.connect(lambda t,duration:self.mark(t,duration=duration))
        self.timeline.editError.connect(self.notify)
        self.timeline.skim.connect(self.monitor.skim)
        self.timeline.selected.connect(self.changed_selection)
        self.timeline.context.connect(self.context_menu)
        self.timeline.dropPath.connect(self.add_media)
        self.timeline.dropSpan.connect(self.add_media)
        self.timeline.dropTitle.connect(self.drop_title)
        self.timeline.dropMovement.connect(lambda mode, at: self.inspector.place_movement(mode, at))
        self.timeline.createMovement.connect(lambda mode, at, end: self.inspector.place_movement(mode, at, end))
        self.timeline.doubleClicked.connect(self.open_item)
        self.timeline.zoomLevel.connect(self.zoom_level)
        self.monitor.position.connect(self.position_changed)
        self.monitor.error.connect(self.notify)
        self.monitor.selected.connect(self.changed_selection)
        self.monitor.canvas.keyHintPicked.connect(lambda:self.timeline.set_keys_expanded(True))
        self.monitor.toggleFull.connect(self.fullscreen)
        self.monitor.toggleWide.connect(self.wide_preview)
        self.monitor.toggleFocused.connect(self.focus_preview)
        self.monitor.doubleClicked.connect(self.open_item)
        self.monitor.canvasOptions.connect(self.ratio_menu)
        self.monitor.canvas.panelRequested.connect(self.open_panel)
        self.monitor.qualityChanged.connect(self.quality_changed)
        self.monitor.add.connect(self.canvas_menu)
        self.monitor.playState.connect(lambda v: self.timeline.update())
        self.monitor.playState.connect(self.monitor_playing)

    def monitor_playing(self,playing):
        if playing:
            self.background_export.pause()
        if playing and self.library.media:
            self.library.media.player.pause()

    def open_panel(self,name):
        self.inspector_visible(True)
        self.inspector.global_style = name!="camera"
        self.inspector.show_page(name)
        self.sync()

    def quality_changed(self,high):
        self.monitor.cache=self.cache_config()
        if self.monitor.snapshot is not None:
            self.monitor.snapshot["_cache"]=self.monitor.cache.copy()
            self.monitor.epoch+=1
        # TimelinePreviewRange has its own frame rate and dimensions.
        # Switching the live monitor quality does not discard prepared frames.

    def _layout_window(self):
        # Also used by Reset Window Layout in Preferences.
        super()._layout_window()
        place_normal_window(self)

    def showEvent(self, event):
        super().showEvent(event)
        apply_native_frame(self)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type()==QEvent.Type.WindowStateChange and self.isVisible():
            QTimer.singleShot(0,self,lambda:apply_native_frame(self) if self.isVisible() else None)

    def nativeEvent(self, kind, message):
        result = native_message(self,message)
        if result is not None:
            return True,result
        return super().nativeEvent(kind, message)

    def apply_settings(self):
        self.timeline.snapping = flag(self.settings, "edit/snap", False)
        self.timeline.hover_enabled = flag(self.settings, "edit/hover", False)
        self.buttons["snap"].setChecked(self.timeline.snapping)
        self.buttons["hover"].setChecked(self.timeline.hover_enabled)
        self._shortcuts = hotkeys(self.settings)
        self.refresh_shortcut_hints()
        previous = self.monitor.cache
        self.monitor.cache = self.cache_config()
        if previous.get("enabled") != self.monitor.cache["enabled"]:
            if not self.monitor.cache["enabled"]:
                from .preview_jobs import cancel
                cancel(self)
            self.cache_check()
        self.monitor.set_quality(flag(self.settings, "edit/high", True))
        self.monitor.refresh()

    def refresh_shortcut_hints(self):
        from .keymap import labels
        keys=labels(self._shortcuts)
        self.monitor.refresh_transport_help()
        self.library.collapse_button.setToolTip(tr("收起（Ctrl+Alt+L）").replace("Ctrl+Alt+L",keys.get("sidebar","Ctrl+Alt+L")))
        self.header.settings_button.setToolTip(tr("设置（Ctrl+,）").replace("Ctrl+,",keys.get("settings","Ctrl+,")))
        if self.monitor.canvas.crop is None:
            self.header.export.setToolTip(tr("导出成片（Ctrl+E）").replace("Ctrl+E",keys.get("export","Ctrl+E")))
        self.update_timeline_buttons()
        self.monitor_mode.sync_key()
        self.marker_control.refresh()
        self.inspector.refresh_shortcut_hints()
        from .source_monitor import SourceMonitor
        for source in self.findChildren(SourceMonitor):
            if not source.closed and source.tile is not None:
                source._play_tip()

    def cache_config(self):
        return dict(
            root=str(self.cache_dir / "segments"),
            project_id=fingerprint(str(self.doc.data.get("id", self.source)))[:32],
            enabled=flag(self.settings, "cache/enabled", True),
            timeline_preview=True,
            limit_gb=(32 if flag(self.settings,"cache/automatic",not self.settings.contains("cache/limit"))
                      else self.settings.value("cache/limit",32,type=int)),
            preview_edge=1920 if self.monitor.high else 960,
            preview_fps=60 if self.monitor.high else 30,
        )

    def render_doc(self):
        d = project_for_render(self.doc.data)
        d["_cache"] = self.cache_config()
        return d

    def position_changed(self, t):
        self.buttons["split"].setEnabled(self.doc.split_target(self.timeline._frame_time(t)) is not None)
        inspector=self.inspector
        if inspector.page=="clip" and "clip_split" in inspector.inputs:
            from .segment_inspector import sync_position
            sync_position(inspector, t)
        if (inspector.page in ("home","cursor","canvas","mockup","motion")
                and self.doc._gesture is None and not self.doc.selection):
            active=clip_at(self.doc.data,t)
            if (active or {}).get("id") != (inspector.item or {}).get("id"):
                inspector.refresh(True)
        if not self.monitor.playing and hasattr(self,"background_export") and hasattr(self,"_zoom_key"):
            self.background_export.pause()
        if self.monitor.playing:
            self.timeline.ensure_visible()
        else:
            self.timeline.update()

    def zoom_level(self, n):
        with QSignalBlocker(self.zoom):
            self.zoom.setValue(n)
        self.buttons["fit"].setEnabled(self.timeline.zoom > 1.01)
        self.buttons["zoom_out"].setEnabled(n > 0)
        self.buttons["zoom_in"].setEnabled(n < 100)
        self.buttons["zoom_in"].setToolTip(tr("放大时间线，精确查看片段" if n<100 else "已达到最大缩放"))
        self.buttons["zoom_out"].setToolTip(tr("缩小时间线，显示更多内容" if n else "已显示完整时间线"))
        self.zoom.setAccessibleDescription(f"{round(self.timeline.zoom*100):,}%")

    def notify(self, text):
        if self.is_closed:
            return
        self.toast.setText(
            self.toast.fontMetrics().elidedText(
                str(text).replace("\n", " "), Qt.TextElideMode.ElideRight, self.width() - 92
            )
        )
        self.toast.adjustSize()
        self.toast.move((self.width() - self.toast.width()) // 2, 55)
        self.toast.show()
        self.toast.raise_()
        self.toast_timer.start(3200)

    def export_status_changed(self):
        from .export_ui import export_status
        s=export_status(self)
        text,glyph="导出","arrowUpRight"
        if s["background"]:
            if s["active"]:
                glyph="export"
                text="取消中" if self._export_dialog._cancelling else f'{min(99,max(0,int(s["progress"]*100)))}%'
            elif s["error"]:
                text,glyph="导出失败","warning"
            elif s["done"]:
                text,glyph="已导出","check"
        b=self.header.export
        b.setText(tr(text))
        b.setAccessibleName(tr(text))
        if b.property("glyph")!=glyph:
            b.setProperty("glyph",glyph)
            b.setIcon(icon(glyph,15,ink.inverse))
        self.header.refresh()
        if self._close_after_export and not s["active"]:
            self._close_after_export=False
            QTimer.singleShot(0,self,self.close)

    def update_timeline_buttons(self):
        from .timeline_menu import sync_tools
        sync_tools(self)

    def sync(self):
        self.timeline.selection_changed()
        self.timeline.save_track_preferences()
        title = self.doc.data["title"]
        suffix = " *" if self.doc.dirty else ""
        self.header.refresh()
        self.setWindowTitle(title + suffix + " — DogSC")
        self.buttons["undo"].setEnabled(bool(self.doc.undo_stack))
        self.buttons["redo"].setEnabled(bool(self.doc.redo_stack))
        self.update_timeline_buttons()
        self.timeline.update()
        self.monitor.canvas.update()
        self.library.sync_cues()
        if hasattr(self,"motion_editor"):
            self.motion_editor.sync()

    def _commit_text(self):
        field = self.focusWidget()
        if not isinstance(field, QLineEdit) or field.isReadOnly():
            return
        from .committing_text import CommittingTextField
        from .title_inspector import NameField
        if isinstance(field, (CommittingTextField, NameField)):
            # Both controls clear their pending state before entering doc.edit.
            field.commit()

    def document_changed(self, name):
        if self.is_closed:
            return
        if name in ("撤销", "重做"):
            from .undo_notice import present
            present(self, name == "重做")
        self.background_export.refresh()
        self.sync()
        self.monitor.refresh()
        self.timeline.cache_ranges = []
        if self._preparing:
            from .preview_jobs import cancel
            cancel(self)
        if self.doc._gesture is not None:
            return
        from .title_scenes import refresh_spans
        refresh_spans(self)
        from .sticker_creation import remember_image
        remember_image(self.doc, self.settings, name)
        if not self._timeline_height:
            self.reflow()
        if name in ("撤销", "重做", "删除", "分割", "插入", "合并切口", "添加", "粘贴", "取消", "剪掉范围"):
            # Restoring a setting has no selection change. Keep the current
            # inspector and scroll position while rebinding to the snapshot.
            if (name in ("撤销","重做","取消") and not self.doc.selection
                    and self.inspector.is_style and self.inspector.back_target is None):
                self.inspector.refresh(True)
            else:
                self.inspector.selection()
            if self.library.media is not None:
                self.library._populate()
        if name=="按键提示" and "key_actions" in self.inspector.inputs:
            item=next((e for e in self.doc.selected() if e.get("type")=="key"),None)
            if item:self.inspector.inputs["key_actions"].refresh(item)
        self.cache_timer.start(420)
        self.auto_timer.start(1400)

    def changed_selection(self):
        self.monitor.canvas.framing=self.monitor.canvas.camera_selection=None
        self.monitor.canvas.controls.screen=None
        if self.doc.selection:
            self.inspector_visible(True)
        self.inspector.selection()
        self.sync()
        self.monitor.selection_changed()

    def drop_title(self, spec, at):
        if spec.get("stickerID"):
            from .ink_library import add_sticker
            return add_sticker(self, spec["stickerID"], at, layer=spec.get("layer"))
        if "title_scene_id" in spec or "title_template" in spec:
            from .title_scenes import drop_title
            return drop_title(self,spec,at)
        return self.add_effect("text", start=at, **spec)

    def open_item(self, e):
        if not e:
            return
        self.monitor.pause()
        self.doc.choose(e)
        self.monitor.seek(e["start"])
        self.timeline.ensure_visible()
        self.inspector_visible(True)
        self.changed_selection()
        if e.get("title_scene_id"):
            from .title_workshop import edit_title
            return edit_title(self,e)
        if e.get("type") == "subtitle":
            self.switch("captions")
            self.library.sync_cues()
        elif e.get("type") == "motion":
            self.invoke("edit_motion")
        if "text" in self.inspector.inputs and not e.get("face"):
            field = self.inspector.inputs["text"]
            field.setFocus()
            field.selectAll()

    def toggle_max(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def wide_preview(self):
        self.monitor_mode.wide()

    def focus_preview(self):
        self.monitor_mode.focus()

    def fullscreen(self):
        if self._full is None:
            self._full = (
                self.isMaximized(),
                self.left.isVisible(),
                self.inspector.isVisible(),
                self.stack.sizes(),
                self.split.sizes(),
            )
            for w in (self.header, self.left, self.inspector, self.bottom):
                w.hide()
            self.showFullScreen()
        else:
            maximized, left, right, sizes, sections = self._full
            self._full = None
            self.showMaximized() if maximized else self.showNormal()
            self.header.show()
            self.left.setVisible(left)
            self.inspector.setVisible(right)
            self.bottom.show()
            self.stack.setSizes(sizes)
            self.split.setSizes(sections)

    def toggle_theme(self):
        self.host.shell.set_appearance("theme", "light" if ink.dark else "dark")

    def rename(self):
        self.header.begin()


    def file_menu(self, where, pos=None):
        from .theme import MenuLiteral
        from .keymap import labels
        from project_locations import exports,open_folder
        keys=labels(self._shortcuts)
        def command(name,key):
            shortcut=keys.get(key)
            return MenuLiteral(tr(name)+("\t"+shortcut if shortcut else ""))
        available=self.host.project_available() and not self.host.switching
        items = [
            (MenuLiteral(tr("新建项目…")+"\tCtrl+N"), (lambda:self.host.show_library(create=True)) if available else None,"plus"),
            ("项目库", self.host.show_library if available else None, "cardGrid"),
            (command("打开项目…","open"), lambda: self.invoke("open"), "folder"),
            (command("导入录屏项目…","import_project"), lambda: self.invoke("import_project"), "folderAdd"),
            (command("导入素材","import_asset"), lambda: self.invoke("import_asset"), "photoAdd"),
            (command("保存项目","save"), lambda: self.invoke("save"), "storage"),
            (command("另存为…","save_as"), lambda: self.invoke("save_as"), "duplicate"),
            (command("导出成片…","export"),lambda:self.invoke("export")),
            None,
            ("打开项目文件夹",lambda:open_folder(self.host.recordings)),
            ("打开导出文件夹",lambda:open_folder(exports(self.settings))),
            None,
            ("主页", lambda: self.invoke("home"), "projects"),
            (command("显示或隐藏录制条","record"), lambda: self.invoke("record"), "record"),
            ("编辑与导出", lambda: self.invoke("preferences"), "sliders"),
            (command("快捷键","shortcuts"), lambda: self.invoke("shortcuts"), "keyboard"),
        ]
        recent = [p for p in self.host.recent() if p != self.source][:7]
        if recent:
            items.append(None)
            for p in recent:
                items.append(
                    (
                        MenuLiteral((p.parent.stem if p.name == "project.json" else p.stem)[:46]),
                        lambda p=p: self.host.open_file(p),
                        "clock",
                    )
                )
        items.extend([None, (command("关闭剪辑台","close"), self.close, "close"),
                      (MenuLiteral(tr("退出 DogSC")+"\tCtrl+Q"), self.host.quit_app)])
        return menu(where, items, pos)

    def context_menu(self, pos, item, t):
        from .timeline_menu import context_menu
        return context_menu(self,pos,item,t)

    def add_menu(self):
        from .editor_tools import timeline_add
        return timeline_add(self)

    def ratio_menu(self):
        from .canvas_ratio import show_ratio
        return show_ratio(self)

    def keyPressEvent(self, ev):
        if self.tour.navigate(ev):
            ev.accept()
            return
        if ev.key() == Qt.Key.Key_Escape:
            if self.monitor.canvas.crop is not None:
                if not self.monitor.crop_session.view.cancel_stroke():
                    self.monitor.end_crop(False)
            elif self.monitor.canvas.framing:
                self.monitor.canvas.framing=None
                if self.monitor.canvas.drag:
                    self.monitor.canvas.drag=None
                    self.doc.commit(cancel=True)
                self.monitor.canvas.update()
            elif self._full:
                self.fullscreen()
            elif self._focus_view is not None:
                if not ev.isAutoRepeat():
                    self.focus_preview()
            elif self._wide_view is not None and not self.header.edit.isVisible():
                if not ev.isAutoRepeat():
                    self.wide_preview()
            elif self.timeline.drag:
                self.timeline.cancel_drag()
            elif self.timeline.mode!="select" and not ev.modifiers():
                self.invoke("select")
            elif self.monitor.canvas.drag:
                if not self.monitor.canvas.controls.cancel():
                    self.monitor.canvas.drag = None
                    self.monitor.canvas.snap.clear()
                    self.doc.commit(cancel=True)
            else:
                self.monitor.pause()
                self.doc.choose()
                self.changed_selection()
                self.setFocus()
            ev.accept()
            return
        if self.monitor.canvas.crop is not None:
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.monitor.end_crop(True)
            elif ev.key() == Qt.Key.Key_Space and not ev.isAutoRepeat():
                self.monitor.crop_session.preview()
            else:
                self.monitor.crop_session.view.nudge(ev.key(), bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            ev.accept()
            return
        focus = self.focusWidget()
        key = QKeySequence(ev.keyCombination()).toString()
        cmd = self._shortcuts.get(key)
        if isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QComboBox)):
            if (isinstance(focus, QLineEdit) and self.inspector.isAncestorOf(focus)
                    and ev.modifiers() & Qt.KeyboardModifier.ControlModifier
                    and cmd in ("save", "save_as", "export", "export_selected")):
                if not ev.isAutoRepeat():
                    self.invoke(cmd)
                ev.accept()
                return
            if ev.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and not isinstance(
                focus, (QPlainTextEdit, QTextEdit)
            ):
                self.setFocus()
                return
            return super().keyPressEvent(ev)
        if not cmd and ev.modifiers() & Qt.KeyboardModifier.KeypadModifier:
            # NumPad +/- and Delete use the main keyboard bindings unless
            # the user has explicitly assigned the keypad combination.
            cmd = self._shortcuts.get(key.replace("Num+",""))
        if cmd == "paste" and focus is self.monitor.canvas and self._focus_view is None and not ev.isAutoRepeat():
            try:
                if self.paste_sticker():
                    ev.accept()
                    return
            except OSError as exc:
                self.notify(str(exc))
                ev.accept()
                return
        if self._focus_view is not None and cmd and cmd not in self.monitor_mode.transport:
            ev.accept()
            return
        if cmd:
            if not ev.isAutoRepeat() or cmd in ("next", "prev", "next_five", "prev_five", "next_cut", "prev_cut", "zoom_in", "zoom_out"):
                self.invoke("select" if cmd=="hand" and self.timeline.mode=="hand" else cmd)
            ev.accept()
            return
        super().keyPressEvent(ev)

    def dragEnterEvent(self, ev):
        from .title_library import TitleTile,TITLE_MIME
        if ev.mimeData().hasUrls() or ev.mimeData().hasFormat(TITLE_MIME) and isinstance(ev.source(),TitleTile):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        from .title_library import TitleTile,TITLE_MIME
        if ev.mimeData().hasFormat(TITLE_MIME) and isinstance(ev.source(),TitleTile):
            canvas=self.monitor.canvas
            if canvas.rect().contains(canvas.mapFrom(self,ev.position().toPoint())):
                self.drop_title(ev.source().spec(),self.doc.position)
                ev.acceptProposedAction()
            return
        for url in ev.mimeData().urls():
            if url.isLocalFile():
                self.add_media(url.toLocalFile(), self.doc.position, "")
        ev.acceptProposedAction()

    def closeEvent(self, ev):
        dialog = getattr(self,"_export_dialog",None)
        if dialog and dialog.task:
            self._close_after_export = True
            ev.ignore()
            dialog.reject()
            return
        if self.voiceover and self.voiceover.active:
            self.voiceover.finish(False)
            ev.ignore()
            return
        if self.is_closed:
            ev.accept()
            return
        self.monitor.pause()
        if self._closing or self._manual_save:
            ev.ignore()
            return
        self._closing = True
        try:
            self.finish_autosave()
            if not self._force and not self.may_close():
                ev.ignore()
                return
            if dialog:
                dialog.reject()
            if self._full:
                self.fullscreen()
            if self._focus_view is not None:
                self.focus_preview()
            self.timeline.save_track_preferences()
            self.settings.setValue("window/geometry", self.saveGeometry())
            self.settings.setValue("timeline/zoom/"+fingerprint(str(self.source).casefold()),self.timeline.zoom)
            self.settings.setValue("window/split", self.split.saveState())
            self.settings.setValue("window/stack", self.stack.saveState())
            self.settings.setValue("edit/high", self.monitor.high)
            self.settings.sync()
            self.auto_timer.stop()
            self.cache_timer.stop()
            self.is_closed = True
            for job in [*getattr(self,"_title_inserts",()), *getattr(self, "_title_edits", {}).values(),
                        getattr(self,"_title_refresh",None)]:
                if job:
                    job.cancel()
            self.tour.close()
            for job in (self._ai_job, self._preparing, self._cache_task, self._mcp_job):
                if job:
                    job.cancel()
            self.doc.changed = lambda *a: None
            self.doc.flush_text = lambda: None
            self.doc.lock_notice = None
            self.background_export.close()
            self.motion_editor.close()
            self.inspector.close_sounds()
            self.library.stop()
            self.samples.close()
            self.monitor.shutdown()
            ev.accept()
            self.closed.emit(self)
        finally:
            self._closing = False
