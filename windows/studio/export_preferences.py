"""Native export draft popover with a positioned six-frame coverage strip."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSizeF, Qt, QTimer
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget
from ui_popups import DismissOnTrigger

from .app_dialog import identify
from .export_choices import CODECS, QUALITIES, QUALITY_DETAIL, RESOLUTIONS, choices, commit, make_choices, options, selected, text
from .export_widgets import Coverage, Sheet
from .jobs import Job, image_bgr
from .popover import ARROW, placement, reveal_popover
from .theme import button, col, font, ink, line, row, tool, tr


def _frames(project, cancelled):
    from PySide6.QtGui import QImage
    from engine.geometry import source_time
    from .document import clip_at
    from .media import thumbnail
    result = []
    for i in range(6):
        if cancelled():
            return []
        t = project["duration"] * (i + .5) / 6
        clip = clip_at(project,t)
        image = QImage()
        if clip and clip.get("path"):
            try:
                image = image_bgr(thumbnail(clip["path"],source_time(clip,t),160,120))
            except (OSError,ValueError,IndexError,RuntimeError):
                pass
        result.append(image)
    return result


def _percentage(progress):
    return tr("不到 1%") if 0 < progress < .01 else f"{int(progress*100)}%"


def summary(state, progress, enabled):
    """EditorExportPreferencesButton.swift summary for the fixed-width toolbar."""
    if state == "exporting":
        return tr("正在导出")
    if not enabled or state in ("beauty","disabled","short","failed"):
        return tr("导出偏好")
    if state == "ready":
        return tr("成片就绪")
    if progress >= 1.:
        return tr("合成中" if state in ("mixing","rendering") else "画面就绪")
    if state == "full":
        return tr("缓存达上限")
    if progress > 0:
        return tr("已准备 %@").replace("%@", _percentage(progress))
    if state == "battery":
        return tr("已暂停")
    return tr("准备中" if state == "rendering" else "导出偏好")


def _state(status, progress, frames=None):
    message = {
        "disabled": "已关闭，保留已有缓存", "ready": "成片已就绪", "failed": "本次按常规导出",
        "beauty": "美颜已开启，导出时渲染", "short": "不足 10 秒，按常规导出",
        "full": "已达缓存上限，可调高", "battery": "接通电源后继续", "busy": "等待空闲",
        "mixing": "正在准备成片", "rendering": "正在准备画面",
    }.get(status)
    if status == "rendering" and frames:
        return tr("已准备 %@ · 渲染中 %d 帧").replace("%@", _percentage(progress)).replace("%d", str(frames[0]))
    if status == "partial":
        return tr("已准备 %@，其余画面将在导出时渲染").replace("%@", _percentage(progress))
    if message and status not in ("rendering","battery","busy","full"):
        return tr(message)
    if progress >= 1:
        return tr("画面已就绪，导出时合成音视频" if status=="full" else "已准备 100% 的画面")
    if progress > 0.:
        value = _percentage(progress)
        saved = value if status=="full" else tr("已准备 %@").replace("%@", value)
        return tr(message) + " · " + saved if message else saved
    return tr(message or "等待空闲")


class ExportPreferences(Sheet):
    def __init__(self, host):
        from .inspector import Switch, SwitchLabel
        self.english = ink.language == "en"
        super().__init__(host, "导出偏好", 396 if self.english else 354, popup=True)
        self.setObjectName("editor.export.preferences.panel")
        self.host = host
        self.project = host.render_doc()
        self.settings = host.settings
        self.original = choices(self.project, self.settings)
        self.baseline = choices(self.project, self.settings, new=True)
        self.background = getattr(host, "background_export", None)
        self._live = True
        self._request = 0
        self._coverage_job = self._strip_job = None
        self._last_status = None
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self._query)
        self._timer = QTimer(self)
        self._timer.setInterval(750)
        self._timer.timeout.connect(self._refresh)
        body = col(self, margin=(17, 14+ARROW, 17, 14))
        self.header = QWidget(self)
        self.header.setGeometry(17,14+ARROW,self.width()-29,26)
        heading = row(self.header,gap=5)
        heading.addWidget(text("导出偏好", 16, bold=True))
        heading.addStretch()
        self.reset = button("套用默认", self.use_default, "refresh", size=13)
        self.reset.setFixedSize(105 if self.english else 79,26)
        self.reset.setStyleSheet(f"QPushButton{{font-size:12px;font-weight:500;background:transparent;border:0;"
                                 f"border-radius:7px;padding:0;color:{ink.secondary};}}"
                                 f"QPushButton:disabled{{color:{'#73767d' if ink.dark else '#afb3ba'}}}"
                                 f"QPushButton:hover{{background:{ink.hover}}}")
        self.reset.setToolTip(" · ".join((tr(RESOLUTIONS.get(self.baseline["side"], "720p")),
            f'{self.baseline["fps"] or self.project["fps"]:g} fps', CODECS[self.baseline["codec"]],
            tr(QUALITIES.get(self.baseline["quality"], "标准")))))
        heading.addWidget(self.reset)
        self.close_button = tool("close", "关闭导出偏好", self.reject, 24, 13, ink.secondary)
        self.close_button.setStyleSheet("QToolButton{background:rgba(128,128,128,22);border-radius:12px;padding:0;}"
                                        f"QToolButton:hover{{background:{ink.hover};}}")
        heading.addWidget(self.close_button)
        body.addSpacing(26)
        body.addSpacing(12)
        self.strip = Coverage(self.project["duration"], True)
        body.addWidget(self.strip)
        body.addSpacing(10)
        info = row(gap=12)
        labels = col(gap=3)
        title = text("后台预渲染", 13, medium=True)
        title.setFixedHeight(16)
        labels.addWidget(title)
        self.status = text("", 11, ink.secondary)
        self.status.setFixedHeight(16)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        labels.addWidget(self.status)
        info.addLayout(labels, 1)
        self.shared = text("所有项目共用", 11, ink.mark)
        self.cache_link = button("缓存设置", self._cache_settings)
        self.cache_link.setStyleSheet(f"color:{ink.action};font-size:11px")
        self.cache_link.hide()
        info.addWidget(self.shared)
        info.addWidget(self.cache_link)
        self.enabled = Switch(self.settings.value("cache/background", True, type=bool)
                              and self.settings.value("cache/enabled", True, type=bool))
        self.enabled.setAccessibleName(tr("后台预渲染"))
        for widget in (title,self.shared,self.enabled):
            widget.setToolTip(tr("接通电源后，DogSC 会在编辑间隙和播放流畅时准备画面。拖动或录制时会暂停，导出时自动补齐剩余部分。"))
        self.enabled.toggled.connect(self._toggle)
        info.addWidget(self.enabled)
        body.addLayout(info)
        body.addSpacing(13)
        body.addWidget(line())
        body.addSpacing(15)
        self.boxes = make_choices(self.project, self.original, self.baseline, compact=True)
        self.captions={}
        for i, (key, title) in enumerate(zip(self.boxes, ("分辨率", "帧率", "编码", "画质"))):
            if i:
                body.addSpacing(10)
            controls = row(gap=10)
            caption = text(title, 13 if self.english else 12, medium=True)
            self.captions[key]=caption
            caption.setFixedWidth(74 if self.english else 48)
            controls.addWidget(caption)
            controls.addWidget(self.boxes[key], 1)
            self.boxes[key].currentIndexChanged.connect(self.changed)
            body.addLayout(controls)
        body.addSpacing(15)
        body.addWidget(line())
        body.addSpacing(13)
        footer = row(gap=6)
        self.check = tool("check", "已是新项目默认", size=16, glyph_size=15, color=ink.secondary)
        self.check.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.remember = Switch(False)
        self.remember.setAccessibleName(tr("设为新项目默认"))
        self.remember_title = SwitchLabel("设为新项目默认")
        self.remember_title.setFont(font(13))
        self.remember_title.setBuddy(self.remember)
        self.remember_title.setFixedHeight(30)
        help_text = tr("仅用于以后新录制的项目，其他已有项目保持原设置。")
        self.remember.setToolTip(help_text)
        self.remember_title.setToolTip(help_text)
        self.remember.toggled.connect(self.changed)
        self.info = text("", 12, ink.secondary)
        footer.addWidget(self.check)
        footer.addWidget(self.info)
        remember_row = row(gap=8)
        remember_row.addWidget(self.remember_title)
        remember_row.addWidget(self.remember)
        footer.addLayout(remember_row)
        footer.addStretch()
        self.apply = button("完成", self.save, role="primary")
        self.apply.setFixedSize(68, 30)
        self.apply.setDefault(True)
        footer.addWidget(self.apply)
        body.addLayout(footer)
        for widget, name in ((self, "panel"), (self.reset, "useDefault"), (self.remember, "remember"),
                             (self.apply, "apply"), (self.status, "status"), (self.cache_link, "cacheSettings")):
            identify(widget, "editor.export.preferences." + name)
        identify(self.enabled, "editor.export.prepareWhenIdle")
        self.changed()
        self.setFixedHeight(389+ARROW)

    def _cache_settings(self):
        self.reject()
        self.host.host.app_settings("editor")

    def _toggle(self, checked):
        self.settings.setValue("cache/background", checked)
        if checked:
            self.settings.setValue("cache/enabled", True)
            if hasattr(self.host, "cache_config"):
                self.project["_cache"] = self.host.cache_config()
        if self.background:
            self.background.refresh()
        self.changed()

    def _effective(self, values):
        return values | {"fps": values["fps"] or self.project["fps"]}

    def changed(self, *_):
        current = self._effective(selected(self.boxes))
        for name,tip in (("fps","更小" if current["fps"]==30 else "更流畅"),
                         ("codec","更省空间" if current["codec"]=="hevc" else "兼容好"),
                         ("quality",QUALITY_DETAIL.get(current["quality"],"标准"))):
            self.captions[name].setToolTip(tr(tip))
            self.boxes[name].setToolTip(tr(tip))
        matches = current == self._effective(self.baseline)
        allowed = current["fps"] in (30, 60)
        if matches or not allowed:
            self.remember.setChecked(False)
        self.check.setVisible(matches)
        self.remember.setVisible(not matches and allowed)
        self.remember_title.setVisible(not matches and allowed)
        self.info.setVisible(matches or not allowed)
        self.info.setText(tr("已是新项目默认" if matches else "旧版帧率仅用于本项目"))
        self.reset.setEnabled(not matches)
        self.edited = current != self._effective(self.original)
        self.apply.setText(tr("应用" if self.edited or self.remember.isChecked() else "完成"))
        self._request += 1
        if self._coverage_job:
            self._coverage_job.cancel()
            self._coverage_job = None
        self.strip.set_coverage([])
        self._last_status = None
        self._refresh()
        self._pending.start(130)

    def _refresh(self):
        if not self._live:
            return
        enabled = self.enabled.isChecked()
        state = getattr(self.background, "state", "idle") if enabled else "disabled"
        progress = getattr(self.background, "progress", 0.)
        live = getattr(self.background, "rendering_range", None) if enabled and not self.edited else None
        if live != self.strip.rendering:
            self.strip.rendering = live
            self.strip.update()
        full = state == "full" and not self.edited
        self.cache_link.setVisible(full)
        self.shared.setVisible(not full)
        if enabled and self.project["duration"] < 10:
            state = "short"
        if self._last_status == (state, progress):
            if state == "rendering" and not self.edited:
                self._set_status(_state(state, progress, getattr(self.background,"rendering_frames",None)))
            return
        update = self._last_status is not None
        self._last_status = (state, progress)
        if not self.edited or state in ("short", "disabled", "beauty"):
            self._set_status(_state(state, progress, getattr(self.background,"rendering_frames",None)))
        elif not update:
            self._set_status(tr("正在检查缓存…"))
        if update and not self._coverage_job and not self.edited:
            self._pending.start(100)

    def _set_status(self, message):
        self.status.setText(message)
        self.status.setToolTip(message)

    def _query(self):
        if not self._live or not self.enabled.isChecked():
            return
        from .background import coverage_ranges
        revision = self._request
        project = self.project
        opts = options(project, selected(self.boxes))

        def loaded(data):
            if not self._live or revision != self._request:
                return
            self._coverage_job = None
            ranges, complete = data
            self.strip.set_coverage(ranges)
            fraction = min(1., sum(b-a for a, b in ranges)/self.strip.duration)
            if self._last_status[0] in ("short", "beauty"):
                return
            if self.edited:
                message = ("应用后可直接保存成片" if complete else
                           "应用后可复用 %@" if fraction else "这组参数暂无缓存")
                self._set_status(tr(message).replace("%@", _percentage(fraction)))
            elif complete:
                self._set_status(tr("成片已就绪"))
            elif fraction:
                self._set_status(_state(self._last_status[0], fraction, getattr(self.background,"rendering_frames",None)))

        self._coverage_job = Job(lambda _, stop: coverage_ranges(project, opts, stop), loaded,
                                 lambda exc: loaded(([], False)))

    def use_default(self):
        for key, value in self.baseline.items():
            item = self.boxes[key]
            index = item.findData(value)
            if key == "fps" and index < 0:
                index = item.findData(0 if value else int(self.project["fps"]))
            item.setCurrentIndex(index)

    def save(self):
        values = selected(self.boxes)
        if self.remember.isChecked():
            values["fps"] = int(values["fps"] or self.project["fps"])
        commit(self.host, self.project, values, self.settings, remember=self.remember.isChecked())
        self.accept()

    def showEvent(self, event):
        super().showEvent(event)
        if self.background:
            self.background.arm()
        self._timer.start()
        project = self.project
        self._strip_job = Job(lambda _, stop: _frames(project, stop), self._loaded)

    def _loaded(self, images):
        if self._live:
            self.strip.set_images(images)

    def hideEvent(self, event):
        self._live = False
        self._timer.stop()
        self._pending.stop()
        for job in (self._coverage_job, self._strip_job):
            if job:
                job.cancel()
        if getattr(self.host, "_export_preferences", None) is self:
            self.host._export_preferences = None
        super().hideEvent(event)


def show_preferences(host, anchor):
    if getattr(host,"tour",None):
        host.tour.seen()
    prior = getattr(host, "_export_preferences", None)
    if prior:
        prior.reject()
        return None
    popup = ExportPreferences(host)
    DismissOnTrigger(popup, anchor)
    host._export_preferences = popup
    ref = QRectF(anchor.rect()).translated(anchor.mapToGlobal(QPoint()))
    bounds = (QApplication.screenAt(ref.center().toPoint()) or anchor.screen()).availableGeometry()
    frame, popup.edge, popup.arrow_center = placement(ref,bounds,QSizeF(popup.width(),popup.height()-ARROW),"top")
    if popup.edge == "bottom":
        popup.layout().setContentsMargins(17,14,17,14+ARROW)
        popup.header.move(17,14)
    popup.move(frame.topLeft())
    reveal_popover(popup,popup.edge)
    popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    popup.show()
    return popup

