"""ExportSheet and ExportSheetSession for the Windows editor."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QGridLayout, QScrollArea, QSizePolicy,
                               QStackedWidget, QWidget)

from .app_dialog import identify
from project_locations import exports, open_folder, prepare_default_export
from .export_choices import (CODECS, QUALITIES, QUALITY_DETAIL, choices, clock, commit, format_size,
                             make_choices, options, selected, spoken_duration, text, TimeEstimator)
from .export_preferences import show_preferences as show_preferences
from .export_widgets import (Coverage, DeliveredFile, Folder, NameField, OutputCard, PreviewCanvas,
                             ProgressMark, Sheet, Transport)
from .jobs import Job
from .theme import button, col, ink, line, row, symbol, tool, tr


def _open(path):
    from .dialogs import opener
    opener(path)


def _show_in_folder(path):
    if not path.is_file():
        return
    import os
    if os.name == "nt":
        # Use Explorer's item-selection API rather than interpolating a shell command.
        import ctypes
        library = ctypes.windll.shell32
        pidl = ctypes.c_void_p()
        if library.SHParseDisplayName(str(path), None, ctypes.byref(pidl), 0, None) == 0:
            try:
                if library.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0:
                    return
            finally:
                ctypes.windll.ole32.CoTaskMemFree(pidl)
    _open(path.parent)


def _unused(path):
    if not path.exists():
        return path
    n = 2
    while True:
        other = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not other.exists():
            return other
        n += 1


def _validation(name):
    if not name.strip():
        return tr("请输入文件名。")
    if name in (".", ".."):
        return tr("文件名不能是 . 或 ..。")
    if (name[-1] in ". " or Path(name).is_reserved() or
            any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in name)):
        return tr("文件名不能包含 /、: 或换行。")
    return ""


class _Destination:
    """Absolute-path adapter for callers. The sheet displays basename and folder separately."""
    def __init__(self, callback):
        self.value = ""
        self.callback = callback

    def text(self):
        return self.value

    def setText(self, value):
        self.value = str(value)
        self.callback(Path(value))


def _support(host, parent):
    from recorder.support import show_support_sheet
    show_support_sheet(parent, host.resources)


def export_status(host):
    dialog = getattr(host, "_export_dialog", None)
    active = bool(dialog and dialog.task is not None)
    return dict(active=active, background=bool(dialog and dialog.continued),
                progress=dialog.fraction if dialog else 0., done=bool(dialog and dialog.out),
                error=dialog.error if dialog else "", name=Path(dialog.target.text()).name if dialog else "")


def show_export(host, region=None, *, scope=None):
    popup = getattr(host, "_export_preferences", None)
    if popup:
        popup.save()
    dialog = getattr(host, "_export_dialog", None)
    if dialog is None:
        from .title_scenes import wait_titles
        if not wait_titles(host):
            return
        dialog = ExportDialog(host, host.render_doc(), host.settings, region, scope=scope)
        host._export_dialog = dialog
    dialog.continued = False
    dialog.open()
    dialog.raise_()
    dialog.activateWindow()
    dialog._notify()
    return dialog


class ExportDialog(Sheet):
    def __init__(self, parent, project, settings, region=None, *, scope=None):
        from .dialogs import safe_name
        self.english = ink.language == "en"
        self.options_width = 358 if self.english else 300
        area = parent.screen().availableGeometry()
        width = min(460+self.options_width, area.width()-12)
        self._sheet_height = min(562, area.height()-12)
        self._stacked = width < 410 + self.options_width
        self._short = self._sheet_height < 562
        self.preview_width = min(394, width-60) if self._stacked else width-self.options_width-66
        super().__init__(parent, "导出", width)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self._backdrop = None
        self.host = parent
        self.project = deepcopy(project)
        self.settings = settings
        self.scope = scope
        if scope is not None:
            region = scope.region
        self.region = tuple(region) if region else (0., project["duration"])
        self.selection = bool(region)
        self.duration = self.region[1] - self.region[0]
        self.background = getattr(parent, "background_export", None)
        self.base_name = safe_name(project["title"]) + ("-"+tr("选区") if self.selection else "")
        self._suggested_path = None
        self.dest_dir = exports(settings)
        self.target = _Destination(self._destination_changed)
        self.task = self.out = None
        self.reuse = self.fraction = 0.
        self.error = self.diagnostics = ""
        self.continued = False
        self.phase = "options"
        self._disposed = self._cancelling = self._copied = False
        self._audio_available = None
        self._audio_job = self._cache_job = None
        self._cache_revision = 0
        self._coverage_delay = QTimer(self)
        self._coverage_delay.setSingleShot(True)
        self._coverage_delay.timeout.connect(self._check_coverage)
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(450)
        self._watchdog.timeout.connect(self._status)
        self.setObjectName("editor.export")
        self._build()
        self.options_updated()

    def _build(self):
        root = col(self)
        header = row(margin=(22, 16, 16, 0), gap=10)
        self.heading = text("导出选区" if self.selection else "导出", 17, bold=True)
        header.addWidget(self.heading)
        header.addStretch()
        self.dismiss = tool("close", "关闭 (Esc)", self._dismiss, 28, 16)
        self.dismiss.setAccessibleName(tr("关闭导出面板"))
        self.dismiss.setStyleSheet("QToolButton{padding:0;border-radius:14px;background:rgba(128,128,128,20);}"
                                   f"QToolButton:hover{{background:{ink.hover};}}")
        header.addWidget(self.dismiss)
        root.addLayout(header)

        body = QWidget()
        main = (col if self._stacked else row)(body, margin=(22, 16, 22, 6), gap=22)
        align = Qt.AlignmentFlag.AlignHCenter if self._stacked else Qt.AlignmentFlag.AlignTop
        main.addLayout(self._preview_column())
        self.pages = QStackedWidget()
        self.pages.setFixedSize(self.options_width, 420)
        self.settings_scroll = QScrollArea()
        self.settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_scroll.setStyleSheet("QScrollArea,QScrollArea>QWidget>QWidget{background:transparent;border:0;}")
        self.settings_scroll.setWidget(self._settings_page())
        self.settings_scroll.viewport().setAutoFillBackground(False)
        self.settings_scroll.widget().setAutoFillBackground(False)
        self.pages.addWidget(self.settings_scroll)
        self.pages.addWidget(self._status_page())
        self.pages.addWidget(self._result_page())
        main.addWidget(self.pages, 0, align)
        self.scroll_area = None
        if self._stacked or self._short:
            # Only constrained displays need scrolling. The heading and primary
            # actions stay reachable while the original controls retain their size.
            self.scroll_area = QScrollArea()
            self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll_area.setWidgetResizable(True)
            self.scroll_area.setStyleSheet("QScrollArea, QScrollArea>QWidget>QWidget {background:transparent;border:0}")
            self.scroll_area.setWidget(body)
            root.addWidget(self.scroll_area, 1)
        else:
            root.addWidget(body)
        root.addSpacing(10)
        root.addWidget(line())
        footer = row(margin=(22, 13, 16, 16), gap=10)
        self.range_tag = self._range_label()
        self.range_tag.setVisible(self.selection)
        footer.addWidget(self.range_tag)
        footer.addStretch()
        self.cancel = button("取消", self._secondary, role="secondary")
        self.go = button("导出", self._primary, "export", "primary", 16)
        self.go.setDefault(True)
        for ctrl in (self.cancel, self.go):
            ctrl.setFixedHeight(36)
            footer.addWidget(ctrl)
        self._footer("options")
        root.addLayout(footer)
        self.setFixedHeight(self._sheet_height)
        for child in self.findChildren(type(self.go)):
            child.setAutoDefault(False)

    def _range_label(self):
        first, end = self.region
        if self.scope is not None and self.scope.first is not None:
            start = self.scope.first + 1
            indices = range(start, start + len(self.scope.ids))
        else:
            indices = [i+1 for i, clip in enumerate(self.project["clips"])
                       if clip["start"] < end and clip["start"] + clip["duration"] > first]
        if len(indices) > 1:
            which = tr("第 %d–%d 段") % (indices[0], indices[-1])
        else:
            which = tr("第 %d 段") % (indices[0] if indices else 1)
        tag = QFrame()
        tag.setObjectName("exportRange")
        tag.setAccessibleName(tr("选区导出"))
        tag.setAccessibleDescription(f"{which} · {clock(self.duration)}")
        tag.setFixedSize(min(420, self.width()-236), 42 if self.width()<635 else 30)
        tag.setStyleSheet(f"#exportRange {{background:{ink.accent};border-radius:8px}}")
        layout = row(tag, margin=(10, 0, 10, 0), gap=8)
        layout.addWidget(text("选区", 12, ink.action, bold=True))
        layout.addWidget(text(f"{which} · {clock(self.duration)}", 12, ink.action))
        layout.addStretch()
        details = text("只导出选中的主片段", 12, ink.action)
        details.setWordWrap(self.width()<635)
        layout.addWidget(details)
        return tag

    def _preview_column(self):
        layout = col()
        playhead = getattr(getattr(self.host, "doc", None), "position", self.region[0])
        self.preview = PreviewCanvas(self.project, self.region, playhead, self.preview_width)
        self.preview.failed.connect(self._preview_error)
        layout.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        self.transport = Transport(self.preview)
        self.transport.hide()
        layout.addWidget(self.transport)
        layout.addSpacing(12)
        facts = row(margin=(2, 0, 0, 0), gap=14 if self.preview_width>=390 else 8)
        self.facts = {}
        for caption in ("时长", "分辨率", "帧率", "编码", "格式"):
            tile = QWidget()
            body = col(tile)
            heading = text(caption, 12, ink.mark)
            heading.setFixedHeight(15)
            body.addWidget(heading)
            value = text("", 13, bold=True)
            value.setFixedHeight(16)
            if not self.english and self.preview_width>=390:
                # Medium monospaced-digit metrics from the native export facts.
                tile.setMinimumWidth({"时长":30,"分辨率":76,"帧率":25,"编码":41,"格式":30}[caption])
            body.addWidget(value)
            self.facts[caption] = value
            facts.addWidget(tile)
        facts.addStretch()
        layout.addLayout(facts)
        layout.addSpacing(16)
        self.notice = QWidget()
        notice = col(self.notice, gap=6)
        self.error_heading = QWidget()
        heading = row(self.error_heading, gap=6)
        heading.addWidget(tool("warning", "导出遇到问题", size=15, glyph_size=14, color=ink.signal))
        heading.addWidget(text("导出遇到问题", 13, ink.signal, bold=True))
        heading.addStretch()
        self.copy = button("复制诊断", self._copy)
        self.copy.setToolTip(tr("复制版本、导出设置和错误码，不包含文件名或路径"))
        self.copy.setFixedHeight(24)
        heading.addWidget(self.copy)
        notice.addWidget(self.error_heading)
        self.feedback = text("", 12, ink.secondary)
        self.feedback.setWordWrap(True)
        self.feedback.setMaximumHeight(66)
        self.feedback.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        notice.addWidget(self.feedback)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.prepared = QFrame()
        self.prepared.setFixedSize(self.preview_width, 36)
        identify(self.prepared, "editor.export.prepared")
        self.prepared.setObjectName("editor_export_prepared")
        self.prepared.setStyleSheet(f"#editor_export_prepared {{background:{ink.textField};border-radius:10px}}")
        ready = row(self.prepared, gap=12, margin=(12, 0, 12, 0))
        self.coverage = Coverage(self.project["duration"])
        self.coverage_label = text("", 12, ink.secondary)
        ready.addWidget(self.coverage, 1)
        ready.addWidget(self.coverage_label)
        self.prepared.hide()
        layout.addWidget(self.prepared)
        layout.addStretch()
        return layout

    def _settings_page(self):
        page = QWidget()
        layout = col(page)
        def caption(title):
            label = text(title, 12, ink.secondary)
            label.setFixedHeight(15)
            return label
        layout.addWidget(caption("导出"))
        layout.addSpacing(6)
        cards = row(gap=8)
        self.video = OutputCard(False)
        self.audio = OutputCard(True)
        self.video.setChecked(True)
        self.audio.toggled.connect(self.options_updated)
        cards.addWidget(self.video, 1)
        cards.addWidget(self.audio, 1)
        layout.addLayout(cards)
        layout.addSpacing(16)
        self.details = QWidget()
        details = col(self.details)
        values = choices(self.project, self.settings)
        baseline = choices(self.project, self.settings, new=True)
        self.boxes = make_choices(self.project, values, baseline)
        details.addWidget(caption("分辨率"))
        details.addSpacing(6)
        details.addWidget(self.boxes["side"])
        details.addSpacing(16)
        pair = row(gap=10)
        self.tips = {}
        for key, title in (("fps", "帧率"), ("codec", "编码")):
            group = QWidget()
            body = col(group, gap=6)
            header = row(gap=3)
            header.addWidget(caption(title))
            header.addStretch()
            self.tips[key] = text("", 11, ink.secondary)
            self.tips[key].setFixedHeight(14)
            header.addWidget(self.tips[key])
            body.addLayout(header)
            body.addWidget(self.boxes[key])
            if key == "fps":
                group.setFixedWidth(164 if self.english else 122)
            pair.addWidget(group, int(key == "codec"))
        details.addLayout(pair)
        details.addSpacing(16)
        quality = row(gap=6)
        quality.addWidget(caption("画质"))
        quality.addStretch()
        self.estimate = text("", 12, bold=True)
        self.estimate.setFixedHeight(15)
        identify(self.estimate, "editor.export.estimate")
        self.estimate.setToolTip(tr("按当前画质、分辨率、编码和帧率估算，实际大小随内容变化"))
        quality.addWidget(self.estimate)
        details.addLayout(quality)
        details.addSpacing(6)
        details.addWidget(self.boxes["quality"])
        details.addSpacing(6)
        self.note = text("", 11, ink.secondary)
        self.note.setFixedHeight(14)
        details.addWidget(self.note)
        layout.addWidget(self.details)
        self.audio_note = text("将时间线上启用的声音混合为一个 M4A 文件。", 12, ink.secondary)
        self.audio_note.setWordWrap(True)
        if not self.english:
            self.audio_note.setFixedHeight(15)
        self.audio_note.hide()
        layout.addWidget(self.audio_note)
        layout.addSpacing(16)
        file_header = row()
        file_header.addWidget(caption("文件"))
        file_header.addStretch()
        self.audio_size = text("", 12, bold=True)
        self.audio_size.setFixedHeight(15)
        file_header.addWidget(self.audio_size)
        layout.addLayout(file_header)
        layout.addSpacing(6)
        self.name_box = QFrame()
        self.name_box.setObjectName("exportName")
        self.name_box.setFixedHeight(34)
        self.name_box.setStyleSheet(f"#exportName {{background:{ink.textField};border-radius:8px}}")
        name = row(self.name_box, margin=(10, 0, 4, 0), gap=4)
        self.filename = NameField()
        self.filename.editRequested.connect(self._edit_name)
        self.filename.cancelled.connect(self._cancel_name)
        self.filename.returnPressed.connect(self._commit_name)
        self.filename.editingFinished.connect(self._focus_left)
        self.suffix = text(".mp4", 14, ink.mark)
        self.rename = tool("pencil", "改名", self._edit_name, size=28, glyph_size=13)
        self.rename.setAccessibleName(tr("更改文件名"))
        self.rename.setStyleSheet(self.dismiss.styleSheet())
        name.addWidget(self.filename, 1)
        name.addWidget(self.suffix)
        name.addWidget(self.rename)
        layout.addWidget(self.name_box)
        self.name_warning = text("", 11, ink.signal)
        self.name_warning.setFixedHeight(14)
        self.name_warning.hide()
        layout.addWidget(self.name_warning)
        layout.addSpacing(6)
        location = row(gap=6)
        self.folder = Folder()
        self.folder.clicked.connect(self.browse)
        location.addWidget(self.folder, 1)
        reveal = tool("external", "Open in File Explorer" if self.english else "在资源管理器中打开",
                      lambda: open_folder(self.dest_dir), 32, 13, ink.secondary)
        reveal.setStyleSheet(f"QToolButton {{border:1px solid {ink.fine};border-radius:8px}}")
        reveal.setAccessibleName(tr("打开导出文件夹"))
        location.addWidget(reveal)
        layout.addLayout(location)
        layout.addStretch()
        for box in self.boxes.values():
            box.currentIndexChanged.connect(self.options_updated)
        return page

    def _status_page(self):
        page = QWidget()
        layout = col(page)
        layout.addStretch()
        self.progress = ProgressMark()
        layout.addWidget(self.progress)
        layout.addSpacing(12)
        self.status_title = text("正在准备素材", 17, bold=True)
        self.status_detail = text("", 12, ink.secondary)
        self.status_title.setFixedHeight(20)
        self.status_detail.setMinimumHeight(15)
        self.status_detail.setWordWrap(True)
        layout.addWidget(self.status_title)
        layout.addSpacing(4)
        layout.addWidget(self.status_detail)
        layout.addSpacing(12)
        layout.addWidget(line())
        layout.addSpacing(12)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        self.kv = {}
        for index, title in enumerate(("已完成", "编码规格", "状态", "文件")):
            key = text(title, 13, ink.mark)
            value = text("",13,bold=True)
            key.setFixedHeight(16)
            value.setFixedHeight(16)
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            grid.addWidget(key, index, 0)
            grid.addWidget(value, index, 1)
            self.kv[title] = key, value
        layout.addLayout(grid)
        layout.addStretch()
        return page

    def _result_page(self):
        from recorder.support import WINDOWS_SOURCE, open_windows_source

        page = QWidget()
        layout = col(page)
        layout.addStretch()
        self.complete = ProgressMark()
        self.complete.set_value(1., True)
        layout.addWidget(self.complete)
        layout.addSpacing(12)
        title = text("导出完成",17,bold=True)
        title.setFixedHeight(20)
        layout.addWidget(title)
        layout.addSpacing(4)
        self.elapsed = text("", 12, ink.secondary)
        self.elapsed.setFixedHeight(15)
        layout.addWidget(self.elapsed)
        layout.addSpacing(12)
        self.delivered = DeliveredFile()
        layout.addWidget(self.delivered)
        layout.addSpacing(12)
        actions = row(gap=8)
        reveal_label = "Show in File Explorer" if self.english else "在资源管理器中显示"
        for title, icon, fn in (("打开文件", "external", self._open_file),
                                (reveal_label, "folder", lambda: _show_in_folder(self.out))):
            item = button(title, fn, icon, "secondary", 13)
            item.setFixedHeight(32)
            item.setStyleSheet(f"QPushButton{{border:0;background:{ink.textField};border-radius:8px;"
                               "font-size:13px;font-weight:500;padding:0;}"
                               f"QPushButton:hover{{background:{ink.hover};}}")
            if not self.english:
                item.setFixedWidth(97 if icon=="external" else 145)
            actions.addWidget(item, int(self.english))
        if not self.english:
            actions.addStretch()
        layout.addLayout(actions)
        layout.addSpacing(12)
        self.windows_source = button("在 GitHub 上查看 Windows 版", open_windows_source, "code", size=13)
        self.windows_source.setToolTip(WINDOWS_SOURCE)
        identify(self.windows_source, "export.completed.windows-source")
        self.coffee = button("喜欢 DogSC？请原作者喝杯咖啡", lambda: _support(self.host, self), "cup", size=13)
        self.coffee.setToolTip(tr("打开赞赏码"))
        identify(self.coffee, "export.completed.support")
        self.coffee.setVisible(hasattr(self.host, "resources"))
        for link in (self.windows_source, self.coffee):
            link.setFixedHeight(19)
            link.setStyleSheet(f"QPushButton{{text-align:left;font-size:12px;border:0;background:transparent;"
                               f"padding:0;color:{ink.secondary};}}QPushButton:hover{{color:{ink.focus};}}")
            layout.addWidget(link)
        layout.addStretch()
        return page

    def options(self):
        return options(self.project, selected(self.boxes), self.region, self.audio.isChecked())

    def options_updated(self, *_):
        if self.phase != "options":
            return
        current = self.options()
        audio = current["codec"] == "aac"
        self.details.setVisible(not audio)
        self.audio_note.setVisible(audio)
        self.audio_size.setVisible(audio)
        self.preview.audio = audio
        self.preview.update()
        self.ext = ".m4a" if audio else ".mp4"
        if not self.target.text() or (self._suggested_path == self.target.text() and self.filename.isReadOnly()):
            suffix = tr("音频") if audio else f'{current["fps"]:g}fps'
            self._suggested_path = str(_unused(self.dest_dir / (f"{self.base_name}-{suffix}" + self.ext)))
            self.target.setText(self._suggested_path)
        elif Path(self.target.text()).suffix.lower() != self.ext:
            self.target.setText(_unused(Path(self.target.text()).with_suffix(self.ext)))
        self.go.setAccessibleName(tr(("开始导出选区音频" if audio else "开始导出选区视频") if self.selection
                                     else ("开始导出音频" if audio else "开始导出视频")))
        self.facts["时长"].setText(clock(self.duration))
        self.facts["编码"].setText(CODECS.get(current["codec"], "AAC"))
        self.facts["格式"].setText("M4A" if audio else "MP4")
        self.facts["分辨率"].setText(f'{current["width"]} × {current["height"]}')
        self.facts["帧率"].setText(f'{current["fps"]:g}')
        for key in ("分辨率", "帧率"):
            self.facts[key].parentWidget().setVisible(not audio)
        self.tips["fps"].setText(tr("更小" if current["fps"] == 30 else "更流畅"))
        self.tips["codec"].setText(tr("兼容好" if current["codec"] == "h264" else "更省空间"))
        self.note.setText(tr(QUALITY_DETAIL[current["quality"]]))
        self._estimate()
        self._set_notice()
        self._refresh_coverage()

    def _estimate(self):
        from engine import video_bitrate
        o = self.options()
        def estimate(codec):
            rate = 0 if self._audio_available is False else 192_000
            if codec != "aac":
                rate += video_bitrate(o["width"], o["height"], o["fps"], codec, o["quality"])
            return rate * self.duration / 8

        size = estimate(o["codec"])
        title = tr("约 %@").replace("%@", format_size(size)) if size else ""
        if o["codec"] in ("hevc", "av1"):
            saved = round((1 - size / max(1, estimate("h264"))) * 100)
            if saved > 0:
                title = tr("预计省约 %d%%") % saved + "     " + title
        self.estimate.setText(title)
        self.audio_size.setText(title)

    def _destination_changed(self, path):
        self.dest_dir = path.parent
        self.filename.setText(path.stem)
        self.filename.setCursorPosition(0)
        self.filename.setToolTip(path.name)
        self.suffix.setText(path.suffix)
        self.folder.setText(path.parent.name or str(path.parent))
        self.folder.setToolTip(str(path.parent))
        self.folder.setAccessibleDescription(str(path.parent))
        self._set_notice()

    def _edit_name(self):
        if not self.filename.isReadOnly():
            self._commit_name()
            return
        self.filename.setReadOnly(False)
        self.filename.setFocus()
        self.filename.selectAll()
        self.rename.setToolTip(tr("完成改名"))
        self.rename.setAccessibleName(tr("完成改名"))
        symbol(self.rename, "check", ink.action)

    def _cancel_name(self):
        self.filename.setReadOnly(True)
        self.name_warning.hide()
        self.rename.setToolTip(tr("改名"))
        self.rename.setAccessibleName(tr("更改文件名"))
        symbol(self.rename, "pencil")
        self.filename.setText(Path(self.target.text()).stem)
        self.filename.setCursorPosition(0)

    def _focus_left(self):
        if not self.filename.isReadOnly() and not self.filename.hasFocus():
            if not self._commit_name():
                self._cancel_name()

    def _commit_name(self):
        if self.filename.isReadOnly():
            return True
        name = self.filename.text().strip()
        if name.lower().endswith(self.ext):
            name = name[:-len(self.ext)]
        error = _validation(name)
        if error:
            self.name_warning.setText(error)
            self.name_warning.show()
            QTimer.singleShot(0,self,lambda:self.settings_scroll.ensureWidgetVisible(self.name_warning,0,8))
            return False
        if name != Path(self.target.text()).stem:
            self.target.setText(_unused(self.dest_dir / (name+self.ext)))
        self._cancel_name()
        return True

    def browse(self):
        if not self._commit_name():
            return
        path = QFileDialog.getExistingDirectory(self, tr("选择导出文件夹"), str(self.dest_dir))
        if path:
            self.target.setText(_unused(Path(path) / Path(self.target.text()).name))

    def _set_notice(self, error="", diagnostics=""):
        self.error = error
        self.diagnostics = diagnostics
        self.copy.setText(tr("复制诊断"))
        self.copy.setVisible(bool(diagnostics))
        self.error_heading.setVisible(bool(error))
        silent = self.audio.isChecked() and self._audio_available is False
        reason = tr("当前剪辑没有可导出的声音") if silent else ""
        self.feedback.setText(error or reason)
        self.feedback.setToolTip(error or reason)
        self.notice.setVisible(bool(error or reason))
        self.go.setEnabled(not silent)
        self.go.setToolTip(reason or tr("导出"))
        self.prepared.setVisible(not (error or reason) and bool(self.coverage.ranges))
        if error:
            self._notify()

    def _copy(self):
        QApplication.clipboard().setText(self.diagnostics)
        self.copy.setText(tr("已复制"))

    def _listen(self):
        if self._audio_available is not None or self._audio_job:
            return
        project, region = self.project, self.region
        def check(_, cancel):
            from engine.audio import AudioMix
            return AudioMix(project, *region, cancel=cancel).audible
        def result(available):
            if self._disposed:
                return
            self._audio_job = None
            self._audio_available = available
            if self.phase == "options":
                self._estimate()
                self._set_notice(self.error, self.diagnostics)
        self._audio_job = Job(check, result, lambda _: result(None))

    def _refresh_coverage(self):
        self._cache_revision += 1
        self._coverage_delay.stop()
        if self._cache_job:
            self._cache_job.cancel()
        self.coverage.set_coverage([])
        self.prepared.hide()
        if (self.background and self.phase == "options" and not self.selection and not self.audio.isChecked()
                and self.settings.value("cache/background", True, type=bool)):
            self._coverage_delay.start(150)

    def _check_coverage(self):
        from .background import coverage_ranges
        revision = self._cache_revision
        if (self._disposed or self.phase != "options" or not self.isVisible() or self.selection
                or self.audio.isChecked() or not self.settings.value("cache/background",True,type=bool)):
            return
        project, current = self.project, self.options()
        # Match the actual export encoder profile, including software-only
        # projects on machines where an NVENC device is available.
        project["hardware_encoding"] = self.settings.value("export/hardware", True, type=bool)
        def result(data):
            if self._disposed or self.phase != "options" or revision != self._cache_revision:
                return
            ranges, complete = data
            if not complete and self.isVisible() and self.settings.value("cache/background", True, type=bool):
                # Continue observing new committed chunks while this sheet
                # stays open. Do not clear the strip between successive polls.
                self._coverage_delay.start(1200)
            if not ranges:
                return
            self.coverage.set_coverage(ranges)
            percent = sum(b-a for a, b in ranges)/self.duration
            self.coverage_label.setText(tr("成片已就绪") if complete else
                                        tr("画面已准备 %@").replace("%@", f"{percent:.0%}"))
            self.prepared.setVisible(not self.error)
        self._cache_job = Job(lambda _, stop: coverage_ranges(project, current, stop), result)

    def _footer(self, phase):
        running,done = phase == "running", phase == "done"
        secondary = (f"background:{ink.hover};color:{ink.title};" if running else
                     f"background:{ink.action};color:{ink.inverse};")
        self.go.setStyleSheet("QPushButton{font-size:13px;font-weight:600;padding:0;border-radius:9px;"
                              +secondary+"}QPushButton:disabled{background:"+ink.hover+";color:"+ink.secondary+";}")
        self.cancel.setStyleSheet(f"QPushButton{{font-size:13px;font-weight:500;padding:0;border-radius:9px;"
                                  f"background:transparent;color:{ink.secondary};}}"
                                  f"QPushButton:hover{{background:{ink.hover};}}")
        self.go.setFixedWidth(max(82,self.go.fontMetrics().horizontalAdvance(self.go.text())+(32 if running else 54)))
        self.cancel.setFixedWidth(max(52,self.cancel.fontMetrics().horizontalAdvance(self.cancel.text())+(46 if done else 26)))
        if not self.english:
            self.go.setFixedWidth(94 if running else 80 if done else 82)
            self.cancel.setFixedWidth(80 if running else 99 if done else 52)
        if done:
            self.cancel.setStyleSheet(self.cancel.styleSheet()+f"QPushButton{{background:{ink.textField};color:{ink.title};}}")
        self.cancel.setAccessibleName(self.cancel.text())
        if running or done:
            self.go.setAccessibleName(self.go.text())

    def _phase(self, phase):
        self.phase = self.preview.phase = phase
        running, done = phase == "running", phase == "done"
        self.pages.setCurrentIndex(1 if running else 2 if done else 0)
        self.heading.setText(tr("导出选区" if self.selection and phase == "options" else "导出"))
        self.dismiss.setToolTip(tr("关闭，导出在后台继续 (Esc)" if running else "关闭 (Esc)"))
        self.range_tag.setVisible(self.selection and phase == "options")
        self.cancel.setText(tr("停止导出" if running else "重新设置" if done else "取消"))
        self.go.setText(tr("在后台继续" if running else "完成" if done else "导出"))
        self._footer(phase)
        self.go.setToolTip(tr("收起面板，导出在后台继续" if running else "完成" if done else "导出"))
        self.go.setEnabled(True)
        self.cancel.setEnabled(True)
        if running:
            self.go.setIcon(QIcon())
        else:
            symbol(self.go, "check" if done else "export", ink.inverse)
        if done:
            symbol(self.cancel, "refresh")
        else:
            self.cancel.setIcon(QIcon())
        self.transport.setVisible(done)
        self.prepared.hide()
        self.notice.hide()
        if done:
            self.preview.deactivate()
            if self.isVisible():
                self.transport.open_file(self.out)
        elif running:
            self.preview.seek(0.)
        elif self.isVisible():
            self.preview.fraction = self.preview.rest
            self.preview.activate()
            self.preview.seek(self.preview.rest)
        self.preview.update()

    def _secondary(self):
        if self.task:
            self._stop()
        elif self.out:
            self.transport.stop()
            self.out = None
            self.fraction = 0.
            self._phase("options")
            self.target.setText(_unused(Path(self.target.text())))
            self.options_updated()
            self._notify()
        else:
            self.reject()

    def _primary(self):
        if self.task:
            self._dismiss()
        elif self.out:
            self._finish()
        else:
            self.launch()

    def launch(self):
        if self.task or self.out or not self._commit_name():
            return
        if self.scope is not None:
            try:
                self.scope.validate(self.host.doc)
            except ValueError as exc:
                self._set_notice(str(exc))
                return
        path = Path(self.target.text())
        if self.audio.isChecked() and self._audio_available is False:
            self._set_notice()
            return
        prepare_default_export(path.parent)
        if (path.suffix.lower() != self.ext or not path.is_absolute() or not path.parent.is_dir()
                or _validation(path.stem)):
            self._set_notice(tr("请选择有效的保存目录和文件扩展名。"))
            return
        if path.exists():
            self._set_notice(tr("文件已存在，请更换名称。"))
            return
        handoff = None
        if self.background and not self.selection and not self.audio.isChecked():
            handoff = self.background.take_open_section()
        commit(self.host, self.project, selected(self.boxes), self.settings)
        if self.background:
            self.background.pause()
        self._set_notice()
        self._cancelling = self._copied = False
        self.fraction = self.reuse = 0.
        self._started = self._advanced = monotonic()
        self._estimator = TimeEstimator()
        self._active = self.options()
        self.project["hardware_encoding"] = self.settings.value("export/hardware", True, type=bool)
        self._phase("running")
        self._status()
        self._watchdog.start()

        def work(progress, cancel):
            from engine import export_video
            from inspect import signature
            if handoff:
                handoff(cancel)
            values = dict(self._active)
            if self.background and self.background.copy_ready(path, self.project, values, progress, cancel):
                self._copied = True
                self.reuse = 1.
                return path
            parameters = signature(export_video).parameters
            if self.background and "on_encoded" in parameters:
                values["on_encoded"] = self.background.movie_writer(self.project, values, cancel)
            if "cache_progress" in parameters:
                values["cache_progress"] = lambda f: setattr(self, "reuse", f)
            export_video(self.project, path, progress=progress, cancel=cancel, **values)
            return path

        self.task = Job(work, self._ready, self._failed, self._progress)
        self._notify()

    def _progress(self, value):
        if self._disposed or self.phase != "running":
            return
        value = min(1., max(self.fraction, float(value)))
        if value > self.fraction:
            self._advanced = monotonic()
        previous = int(self.fraction*1000)
        self.fraction = value
        if int(value*1000) != previous:
            self._status()
            self._notify()

    def _status(self):
        value = min(.99, self.fraction)
        self.progress.set_value(value)
        self.progress.setAccessibleName(tr("导出进度"))
        self.progress.setAccessibleDescription(f"{int(value*100+.5)}%")
        self.preview.seek(value)
        now = monotonic()
        elapsed = now - self._started
        o = self._active
        audio = o["codec"] == "aac"
        title = "正在导出声音" if audio else "正在导出视频"
        status, eta = "正在估算剩余时间…", None
        if self._cancelling:
            title, status = "正在取消导出", "正在释放导出资源…"
        elif value >= .99:
            title, status = "正在完成文件", "正在写入最终文件…"
        elif now-self._advanced >= 20:
            status = "暂未收到新进度，可继续等待或取消后重试"
        elif value == 0.:
            title = "正在准备素材"
        elif remaining := self._estimator.sample(elapsed, self.fraction):
            eta = spoken_duration(remaining)
        self.status_title.setText(tr(title))
        detail = tr("可以继续编辑，导出在后台进行")
        if self._copied:
            detail = tr("成片已就绪，正在保存")
        elif self.reuse >= 1.:
            detail = tr("全部画面已复用，正在合成音视频")
        elif self.reuse > 0.:
            amount = f"{int(self.reuse*100)}%" if self.reuse >= .01 else tr("不到 1%")
            detail = tr("已复用 %@ 的画面，正在补齐其余片段").replace("%@", amount)
        self.status_detail.setText(detail)
        self.kv["已完成"][1].setText(f"{clock(value*self.duration)} / {clock(self.duration)}")
        self.kv["状态"][0].setText(tr("剩余约" if eta else "状态"))
        self.kv["状态"][1].setText(eta or tr(status))
        for item in self.kv["编码规格"]:
            item.setVisible(not audio)
        if not audio:
            spec = (f'{CODECS[o["codec"]]} · {o["width"]} × {o["height"]} · {o["fps"]:g} fps · '
                    + tr(QUALITIES.get(o["quality"], "标准")))
            self.kv["编码规格"][1].setText(spec)
            self.kv["编码规格"][1].setToolTip(spec)
        name = Path(self.target.text()).name
        field = self.kv["文件"][1]
        field.setText(field.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, self.options_width-82))
        field.setToolTip(name)

    def _ready(self, path):
        self._watchdog.stop()
        self.task = None
        if receipt := getattr(self, "_agent_receipt", None):
            receipt.deliver(path)
            self._agent_receipt = None
        if self.background and not self.selection and self._active["codec"] != "aac":
            self.background.check_export()
        self.out = path
        self.fraction = 1.
        self.elapsed.setText(tr("用时 %@").replace("%@", spoken_duration(monotonic()-self._started)))
        content = "M4A (AAC)" if self.audio.isChecked() else f'MP4 ({CODECS[self._active["codec"]]})'
        try:
            size = " · " + format_size(path.stat().st_size)
        except OSError:
            size = ""
        self.delivered.set_file(path, f"{path.parent.name} · {content}{size}")
        self.settings.setValue("export/directory", str(path.parent))
        self._phase("done")
        if self.settings.value("export/sound", True, type=bool) and QApplication.platformName() == "windows":
            QApplication.beep()
        self._notify()

    def _failed(self, exc):
        self._watchdog.stop()
        self.task = None
        if receipt := getattr(self, "_agent_receipt", None):
            receipt.fail(exc, self._cancelling or type(exc).__name__ == "ExportCancelled")
            self._agent_receipt = None
            if self.continued:
                self._finish()
                return
        self.fraction = 0.
        if self._cancelling or type(exc).__name__ == "ExportCancelled":
            self._finish()
            return
        self._phase("options")
        self.options_updated()
        # Diagnostic copies contain only enumerated settings, exception type and
        # error numbers. The displayed message can include a sensitive path.
        o = self._active
        data = (f'DogSC Windows 0.4.5\n{o["codec"]} · {o["quality"]} · {o["width"]}x{o["height"]} · '
                f'{o["fps"]:g} fps\n{type(exc).__name__}')
        code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        if isinstance(code, int):
            data += f" ({code})"
        self._set_notice(str(exc) or type(exc).__name__, data)

    def _stop(self):
        if self.task and not self._cancelling:
            self._cancelling = True
            self.task.cancel()
            self.cancel.setEnabled(False)
            self._status()
            self._notify()

    def _preview_error(self, message):
        if not self._disposed and not self.error and self.phase == "options":
            self._set_notice(message)

    def _open_file(self):
        if self.transport.player:
            self.transport.player.pause()
        _open(self.out)

    def _notify(self):
        changed = getattr(self.host, "export_status_changed", None)
        if callable(changed):
            changed()

    def _dismiss(self):
        if self.task:
            self.continued = True
            self.hide()
            self._notify()
        else:
            self._finish()

    def _finish(self):
        if self._disposed:
            return
        self.continued = False
        self._disposed = True
        self._coverage_delay.stop()
        self._watchdog.stop()
        for job in (self._cache_job, self._audio_job):
            if job:
                job.cancel()
        self.transport.stop()
        self.preview.deactivate()
        managed = getattr(self.host, "_export_dialog", None) is self
        if managed:
            self.host._export_dialog = None
        super().reject()
        self._notify()
        if managed:
            self.deleteLater()

    def reject(self):
        # A programmatic shutdown or explicit Stop must cancel the writer.
        if self.task:
            self._stop()
        else:
            self._finish()

    def closeEvent(self, event):
        if self.task:
            event.ignore()
            self._dismiss()
        else:
            self._finish()
            event.accept()

    def showEvent(self, event):
        super().showEvent(event)
        # ExportSheet is a document sheet. The export preferences popover
        # remains undimmed. Use the same measured AppKit material as paste.
        if self._backdrop is None:
            from .attribute_sheet import _SheetBackdrop
            owner = self.host.window()
            self._backdrop = _SheetBackdrop(owner)
            self.destroyed.connect(self._backdrop.deleteLater)
            self._backdrop.show()
            self._backdrop.raise_()
            owner.installEventFilter(self)
        self.continued = False
        if self.phase == "done":
            self.transport.open_file(self.out)
        elif self.phase == "options":
            if self.background:
                self.background.arm()
            self.preview.activate()
            self._listen()
            self._refresh_coverage()
        self._notify()

    def eventFilter(self, watched, event):
        backdrop = getattr(self, "_backdrop", None)
        if backdrop is not None and watched is backdrop.parentWidget() and event.type() in (
                QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.WindowStateChange,
                QEvent.Type.DevicePixelRatioChange, QEvent.Type.ScreenChangeInternal):
            backdrop.setGeometry(watched.rect())
            self.center_on_owner()
        return super().eventFilter(watched,event)

    def hideEvent(self, event):
        # Background export reuses this dialog and keeps its worker alive.
        # Hide the host material synchronously before the editor is usable.
        backdrop, self._backdrop = self._backdrop, None
        if backdrop is not None:
            owner = backdrop.parentWidget()
            if owner is not None:
                owner.removeEventFilter(self)
            backdrop.hide()
            backdrop.deleteLater()
        self.preview.deactivate()
        self.transport.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if not self.filename.isReadOnly():
                self._cancel_name()
            else:
                self._dismiss()
        elif self.out and event.key() == Qt.Key.Key_Space:
            self.transport.toggle()
        else:
            super().keyPressEvent(event)

