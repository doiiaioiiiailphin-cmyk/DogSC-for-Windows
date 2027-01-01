"""DogSC editor, export, cache and agent preferences."""

from __future__ import annotations

from pathlib import Path
import shutil

from PySide6.QtCore import QEventLoop, Qt, QSignalBlocker, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QSpinBox,
    QTabWidget,
)
from shiboken6 import isValid
from project_locations import exports

from . import preference_clients as clients
from .jobs import Job
from .theme import button, col, ink, label, panel, row, scroll, style_sheet, tool, tr


def _title(zh, en):
    return en if ink.language == "en" else zh


def _size(count):
    if count == 0:
        return "0 MB"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1000 or unit == "TB":
            digits = {"MB": 1, "GB": 2, "TB": 2}.get(unit, 0)
            return f"{float(round(count, digits)):g} {unit}"
        count /= 1000


def _commit_integration(settings, target, connected, state, changed=None):
    """Only explicit, successful writes may opt this profile into its local bridge."""
    if not isValid(settings) or target not in clients.TARGETS:
        return
    if state != ("remove" if connected else "connect"):
        return
    enabled = settings.value("ai/mcp", False, type=bool)
    saved = settings.value("ai/mcpClients", [])
    if isinstance(saved, str):
        saved = [saved]
    if not isinstance(saved,(list,tuple)):
        saved = []
    active = {k for k in clients.TARGETS if enabled and k in saved}
    if connected:
        active.add(target)
    else:
        active.discard(target)
    if active:
        settings.setValue("ai/mcpClients", sorted(active))
    else:
        settings.remove("ai/mcpClients")
    if enabled != bool(active):
        settings.setValue("ai/mcp", bool(active))
    settings.sync()
    if changed and enabled != bool(active):
        changed()


class Preferences(QDialog):
    integrations_changed = Signal()
    cache_changed = Signal()

    def __init__(self, parent, settings, cache=None, tab=0):
        from .dialogs import actions, labeled_form

        super().__init__(parent)
        self.shell = getattr(parent, "shell", None) or getattr(getattr(parent, "host", None), "shell", None)
        self._embedded = self.shell is not None
        self._initial_tab = tab
        self._loop = None
        self.setWindowTitle(tr("编辑与导出"))
        self.setStyleSheet(style_sheet())
        self.setMinimumWidth(480)
        self.resize(
            520, min(650, max(350, self.screen().availableGeometry().height() - 70))
        )
        self.body = col(self, 16, 12)
        self.settings = settings
        self.data = Path(settings.fileName()).resolve().parent
        self.project = cache is not None
        self.cache = (
            cache if self.project else {"root": str(self.data / "cache/segments")}
        )
        self.cache_source = None
        self.entries = {}
        self.tabs = QTabWidget()
        self.body.addWidget(self.tabs, 1)
        self._closed = False
        self.mcp_changed = None
        self.cleared_current = False
        self._jobs = {}
        self._usage = None
        self.cache_failed = self.cache_clearing = False
        for title, build in (
            ("编辑与导出", self._editor),
            ("导出缓存", self._cache),
            ("AI", self._assistant),
        ):
            prefs = panel()
            build(labeled_form(prefs))
            self.tabs.addTab(scroll(prefs), tr(title).replace("&", "&&"))
        self.tabs.setCurrentIndex(tab)
        self.tabs.currentChanged.connect(self._show_tab)
        self._show_tab(self.tabs.currentIndex())
        actions(self, self.body, "保存")

    def exec(self):
        """Stay in the original Settings surface, including when invoked from the editor."""
        if not self._embedded:
            return super().exec()
        shell = self.shell
        if shell.settings_dialog is None:
            shell.show_settings()
        surface = shell.settings_dialog
        if surface is None:
            return self.DialogCode.Rejected
        self._loop = QEventLoop()
        self.destroyed.connect(self._loop.quit)
        surface.attach_preferences(self)
        if not self._closed:
            self._loop.exec()
        self._loop = None
        return self.DialogCode.Accepted if self._closed else self.DialogCode.Rejected

    def _parent(self):
        return self.shell.settings_dialog if self._embedded and self.shell.settings_dialog else self

    def _show_tab(self, pos):
        if pos == 1:
            self.show_usage()
        elif pos == 2:
            self._refresh_clients()

    def _job(self, key, fn, done, error=None, *, commit=None):
        if key in self._jobs:
            return

        def deliver(value, failed=False):
            self._jobs.pop(key, None)
            # A successful, user-requested configuration write still applies if
            # the preferences surface has closed while its job was in flight.
            commit_error = None
            if not failed and commit:
                try:
                    commit(value)
                except OSError as exc:
                    commit_error = exc
            if self._closed or not isValid(self):
                return
            if not failed:
                done(value)
                if commit_error:
                    (error or self._client_error)(commit_error)
            elif error:
                error(value)
            else:
                from .app_dialog import warning
                warning(self._parent(), self.windowTitle(), str(value))

        self._jobs[key] = Job(
            lambda p, cancel: fn() if not cancel() else None,
            deliver,
            lambda ex: deliver(ex, True),
        )

    def _pick(self, form, title, key, values, default):
        from .dialogs import choose

        widget = choose(values, self.settings.value(key, default, type=type(default)))
        widget.setAccessibleName(tr(title))
        form.addRow(tr(title), widget)
        self.entries[key] = widget
        return widget

    def _check(self, form, title, key, default=True):
        widget = QCheckBox(tr(title))
        widget.setChecked(self.settings.value(key, default, type=bool))
        form.addRow(widget)
        self.entries[key] = widget
        return widget

    def _editor(self, form):
        from .dialogs import QUALITY, RATES, RESOLUTION

        self._pick(
            form, "默认预览画质", "edit/high", {False: "流畅", True: "原画"}, True
        )
        self._check(form, "时间线吸附", "edit/snap", False)
        self._check(form, "悬停扫视", "edit/hover", False)
        self._check(
            form,
            _title("录制后按点击生成运镜", "Generate zooms from clicks"),
            "edit/zoom",
        )
        self._check(
            form,
            _title("自动保存已建立的 Windows 工程", "Autosave Windows projects"),
            "edit/autosave",
        )
        self.reset = button("恢复", self._reset, role="secondary")
        form.addRow(tr("编辑窗口布局"), self.reset)

        path = QLineEdit(str(exports(self.settings)))
        path.setReadOnly(True)
        path.setCursorPosition(0)
        path.setAccessibleName(tr("导出到"))
        self.entries["export/directory"] = path
        line = row(gap=4)
        line.addWidget(path, 1)
        line.addWidget(tool("folder", "导出到", self._export_directory))
        form.addRow(tr("导出到"), line)
        codecs = {"h264": "H.264", "hevc": "HEVC"}
        quality = dict(QUALITY)
        if ink.language == "en":
            quality.update(
                low="Smaller file",
                medium="Standard",
                high="High quality",
                max="Best quality",
            )
        self._pick(
            form, _title("默认编码", "Default codec"), "export/codec", codecs, "h264"
        )
        self._pick(form, "默认分辨率", "export/side", RESOLUTION, 0)
        self._pick(form, "帧率", "export/fps", {k: RATES[k] for k in (30,60)}, 60)
        self._pick(form, "画质", "export/quality", quality, "high")
        self._check(
            form,
            _title("优先使用硬件编码", "Prefer hardware encoding"),
            "export/hardware",
        )
        self._check(form, "声音响度自适应", "edit/loudness")
        sound = QCheckBox(tr("导出完成时播放提示音"))
        sound.setChecked(self.settings.value("export/sound", True, type=bool))
        self.entries["export/sound"] = sound
        self.preview = button("试听", self._preview_sound, "play", "secondary")
        self.preview.setEnabled(sound.isChecked())
        sound.toggled.connect(self.preview.setEnabled)
        form.addRow(sound, self.preview)

    def _preview_sound(self):
        QApplication.beep()
        self.preview.setText(tr("播放中"))
        QTimer.singleShot(800, self.preview, lambda: self.preview.setText(tr("试听")))

    def _export_directory(self):
        field = self.entries["export/directory"]
        selected = QFileDialog.getExistingDirectory(self._parent(), tr("选择成片导出位置"), field.text())
        if selected:
            try:
                folder = Path(selected).resolve()
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                message = tr("无法设置导出位置：%@").replace("%@",str(error))
                if self._embedded and self.shell.settings_dialog:
                    self._parent().set_location_error(message)
                else:
                    from .app_dialog import warning
                    warning(self, self.windowTitle(), message)
                return
            if self._embedded and self.shell.settings_dialog:
                self._parent().set_location_error("")
            field.setText(str(folder))
            field.setCursorPosition(0)

    def _reset(self):
        self.reset.setDisabled(True)

    def _cache(self, form):
        from .dialogs import choose

        self._check(
            form, _title("启用分段缓存", "Enable segmented caching"), "cache/enabled"
        )
        self._check(form, "后台预渲染", "cache/background")
        self.limit = QSpinBox()
        self.limit.setRange(1, 65536)
        self.limit.setSuffix(" GB")
        self.limit.setAccessibleName(tr("缓存上限（GB）"))
        amount = self.settings.value("cache/limit", 32, type=int)
        automatic = self.settings.value(
            "cache/automatic", not self.settings.contains("cache/limit"), type=bool
        ) or not 1 <= amount <= 65536
        self.limit.setValue(32 if automatic else amount)
        self.entries["cache/limit"] = self.limit
        options = {0: tr("自动") + " · 32 GB"}
        options.update({n: f"{n} GB" for n in (1, 2, 4, 8, 16, 32, 64, 128, 256)})
        current = 0 if automatic else self.limit.value()
        self.mode = choose(
            {**options, -1: "自定义…"}, current if current in options else -1
        )
        self.mode.setAccessibleName(tr("缓存上限"))
        self.mode.currentIndexChanged.connect(self._cache_mode)
        line = row(gap=5)
        line.addWidget(self.mode, 1)
        line.addWidget(self.limit)
        form.addRow(tr("缓存上限"), line)
        self._cache_mode()
        self.usage = label("", "small")
        self.usage.setWordWrap(True)
        form.addRow(tr("缓存占用"), self.usage)
        self._clear = {}
        choices = (
            [
                ("others", "清理其他项目"),
                ("preview", _title("清理当前预览", "Clear current preview")),
                ("export", _title("清理当前导出缓存", "Clear current export cache")),
            ]
            if self.project
            else [("all", "清空缓存")]
        )
        for key, title in choices[:1] if self._embedded else choices:
            self._clear[key] = button(
                title, lambda k=key: self.clean(self.clear_scope if self._embedded else k),
                "trash", "secondary"
            )
            self._clear[key].setEnabled(False)
            form.addRow(self._clear[key])

    def _cache_mode(self):
        value = self.mode.currentData()
        self.limit.setVisible(value == -1)
        if value >= 0:
            self.limit.setValue(value or 32)

    def show_usage(self):
        self.clean(None)

    @property
    def clear_scope(self):
        return "others" if self.project else "all"

    def _cache_owner(self):
        """Revalidate the open project on the UI thread, as ExportCacheSettings does."""
        if self.cache_source is None or not self._embedded:
            return False, None
        current, cancelled = self.cache_source()
        project = current is not None
        previous = self.cache.get("_cache", self.cache)
        actual = current.get("_cache", current) if project else {"root": str(self.data / "cache/segments")}
        if (self.project == project and
                all(previous.get(key) == actual.get(key) for key in ("root", "project_id"))):
            return False, cancelled
        control = self._clear.pop(self.clear_scope)
        self.project = project
        self.cache = current if project else actual
        self._clear[self.clear_scope] = control
        self._usage = None
        self.cleared_current = False
        return True, cancelled

    def refresh_cache_owner(self):
        if self._closed or "cache" in self._jobs:
            return False
        if not self._cache_owner()[0]:
            return False
        self.show_usage()
        return True

    def clean(self, scope):
        if "cache" in self._jobs or self._closed:
            return
        changed, cancelled = self._cache_owner()
        if changed or (self._embedded and scope != self.clear_scope):
            scope = None
        self.cache_clearing = bool(scope)
        self.cache_failed = False
        for btn in self._clear.values():
            btn.setEnabled(False)
        if not scope:
            self._usage = None
            self.usage.setText(tr("所有项目共用"))
        self.cache_changed.emit()
        cache = self.cache

        def read():
            from engine import cache_usage, clear_cache

            if scope:
                if cancelled:
                    clear_cache(cache, scope=scope, cancelled=cancelled)
                else:
                    clear_cache(cache, scope=scope)
            usage = dict(cache_usage(cache))
            folder = cache.get("_cache", cache).get("root")
            if folder and "free" not in usage:
                try:
                    usage["free"] = shutil.disk_usage(folder).free
                except OSError:
                    # A vault may not exist until the first segment is cached.
                    pass
            return usage

        def ready(usage):
            self.cache_clearing = False
            if self.refresh_cache_owner():
                return
            if scope in ("all", "project"):
                self.cleared_current = True
            self._usage = usage
            summary = tr("所有项目共用，已用 %@").replace("%@", _size(usage["total"]))
            if self.project:
                summary = (
                    tr("当前项目 %@ · 其他项目 %@")
                    .replace("%@", _size(usage["project"]), 1)
                    .replace("%@", _size(usage["others"]))
                )
            self.usage.setText(summary)
            for key, btn in self._clear.items():
                btn.setEnabled(bool(usage["total" if key == "all" else key]))
            self.cache_changed.emit()

        def failed(_):
            if self.refresh_cache_owner():
                return
            self._usage = None
            self.cache_clearing = False
            self.cache_failed = True
            self.usage.setText(tr("暂时无法管理缓存"))
            self.cache_changed.emit()

        self._job("cache", read, ready, failed)

    def apply_cache_limit(self, value):
        """Publish only a committed, validated preset or custom value."""
        if self._closed or "cache" in self._jobs or not 0 <= value <= 65536:
            return False
        owner = self.cache
        if self.refresh_cache_owner() or not self._confirm_limit(value or 32):
            return False
        if self._closed or self.refresh_cache_owner() or owner is not self.cache:
            return False
        index = self.mode.findData(value)
        self.mode.setCurrentIndex(index if index >= 0 else self.mode.findData(-1))
        self.limit.setValue(value or 32)
        self.settings.setValue("cache/automatic", value == 0)
        self.settings.setValue("cache/limit", value or 32)
        self.settings.sync()
        self.show_usage()
        return True

    def _confirm_limit(self, new=None):
        old = self.settings.value("cache/limit", 32, type=int)
        if self.settings.value("cache/automatic", False, type=bool) or not 1 <= old <= 65536:
            old = 32
        if new is None:
            new = self.limit.value()
        if (
            not self.project
            or new >= old
            or (self._usage is not None and self._usage["project"] <= new * 2**30)
        ):
            return True
        from .app_dialog import Action, AppDialog
        alert = AppDialog(
            self._parent(), "调低缓存上限？",
            "当前项目的部分缓存可能被清理，下次需要重新渲染。项目和素材会保留。",
            [Action("cancel", "取消", "cancel"), Action("reduce", "调低上限", "destructive")],
            layout="cacheReduction",
        )
        alert.exec()
        return alert.action_id == "reduce"

    def _assistant(self, form):
        self.provider = self._pick(
            form,
            "默认 AI",
            "ai/provider",
            {"local": _title("本机工具", "Local tools"), **clients.PROVIDERS},
            "local",
        )
        self._ai_form = form
        if self._embedded:
            form.setContentsMargins(0, 10, 0, 10)
            form.setVerticalSpacing(18)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            form.setFormAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._drafts = {}
        self._models = {"claude": list(clients.CLAUDE)}
        self._active = ""
        from ui_popups import prepare_combo
        self.model = self.entries["ai/model"] = QComboBox()
        self.model.setEditable(True)
        prepare_combo(self.model)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model.setAccessibleName(tr("模型"))
        form.addRow(tr("模型"), self.model)
        self.effort = self.entries["ai/effort"] = prepare_combo(QComboBox())
        self.effort.setAccessibleName(tr("思考强度"))
        form.addRow(tr("思考强度"), self.effort)
        path = self.entries["ai/path"] = QLineEdit()
        self.path_row = row(gap=4)
        self.path_row.addWidget(path, 1)
        self.path_row.addWidget(
            tool("folder", _title("命令路径", "Command path"), self._choose_cli)
        )
        form.addRow(_title("命令路径", "Command path"), self.path_row)
        path.editingFinished.connect(self._refresh_clients)
        self.model.currentTextChanged.connect(self._show_effort)
        self.provider.currentIndexChanged.connect(self._choose_provider)

        self.accounts = {}
        self.links = {}
        self.info = {}
        self.upgrades = {}
        self._account_state = {}
        self._versions = {}
        self._state = {}
        self._integration_errors = {}
        def section(title, glyph):
            if not self._embedded:
                form.addRow(label(title,"title"))
                return
            from .theme import icon
            group = row(gap=7)
            mark = label("")
            mark.setPixmap(icon(glyph,16).pixmap(16,16))
            mark.setFixedSize(16,16)
            group.addWidget(mark)
            group.addWidget(label(title,"title"))
            group.addStretch()
            form.addRow(group)

        section(_title("本机助手", "Assistants on this PC"),"code")
        for key, name in clients.PROVIDERS.items():
            line = row(gap=5)
            self.info[key] = label("", "small")
            self.upgrades[key] = button(
                "", lambda k=key: self._install(k), role="secondary"
            )
            self.accounts[key] = button(
                "检查登录", lambda k=key: self._account(k), role="secondary"
            )
            line.addWidget(self.info[key], 1)
            line.addWidget(self.upgrades[key])
            line.addWidget(self.accounts[key])
            form.addRow(name, line)
        self.check = button("检查更新", self._versions_check, role="secondary")
        form.addRow(tr("版本更新"), self.check)
        section("从其他应用编辑 DogSC","link")
        for key, name in clients.TARGETS.items():
            self.links[key] = button(
                "连接", lambda k=key: self._integration(k), role="secondary"
            )
            form.addRow(name, self.links[key])
        line = row(gap=4)
        self.config = button(
            "复制 MCP 配置", lambda: self._copy(False), role="secondary"
        )
        self.instructions = button(
            "复制接入说明", lambda: self._copy(True), role="secondary"
        )
        line.addWidget(self.config)
        line.addWidget(self.instructions)
        form.addRow(tr("其他 MCP 客户端"), line)
        self._choose_provider()

    def _remember_ai(self):
        if not self._active:
            return
        model = self.model.currentData()
        effort = self.effort.currentData() or ""
        if model and self.model.currentText() == model.name:
            slug = model.variants.get(effort, model.slug)
        else:
            slug = self.model.currentText().strip()
            if slug == tr("默认模型"):
                slug = ""
        self._drafts[self._active] = dict(
            path=self.entries["ai/path"].text().strip(), model=slug, effort=effort
        )

    def _draft(self, key):
        default = self.settings.value("ai/provider", "local")
        prefix = "ai/" if default == key else "ai/" + key + "/"
        return self._drafts.get(key) or {
            k: self.settings.value(prefix + k, value)
            for k, value in (
                ("model", "sonnet" if key == "claude" else ""),
                ("path", ""),
                ("effort", ""),
            )
        }

    def _choose_provider(self):
        self._remember_ai()
        self._active = self.provider.currentData()
        current = self._draft(self._active)
        self.entries["ai/path"].setText(current["path"])
        self._ai_form.setRowVisible(self.path_row, self._active != "local")
        self._ai_form.setRowVisible(self.model, self._active != "local")
        self._display_models(current)
        if self.tabs.currentIndex() == 2:
            self._refresh_clients()

    def _display_models(self, current):
        selected = 0
        slug = current["model"]
        with QSignalBlocker(self.model):
            self.model.clear()
            self.model.addItem(tr("默认模型"), None)
            for model in self._models.get(self._active, []):
                self.model.addItem(model.name, model)
                if slug == model.slug or slug in model.variants.values():
                    selected = self.model.count() - 1
            if not selected and slug:
                self.model.addItem(slug, clients.Model(slug, slug))
                selected = self.model.count() - 1
            self.model.setCurrentIndex(selected)
        self._show_effort(preferred=current["effort"])

    def _show_effort(self, *_args, preferred=None):
        model = self.model.currentData()
        if model and model.name != self.model.currentText():
            model = None
        current = self.effort.currentData() if preferred is None else preferred
        levels = model.efforts if model and model.efforts else ()
        if (
            not levels
            and self._active == "codex"
            and (not model or model not in self._models.get("codex", []))
        ):
            levels = ("", "minimal", "low", "medium", "high", "xhigh")
        if current not in levels:
            current = model.default if model else ""
        self.effort.clear()
        for key in levels:
            self.effort.addItem(
                tr(clients.EFFORTS.get(key, key) if key else "默认"), key
            )
        if levels:
            self.effort.setCurrentIndex(max(0, self.effort.findData(current)))
        self._ai_form.setRowVisible(self.effort, bool(levels))

    def _choose_cli(self):
        field = self.entries["ai/path"]
        path, _ = QFileDialog.getOpenFileName(
            self._parent(), _title("命令路径", "Command path"), field.text(), "*.exe *.cmd *.bat"
        )
        if path:
            field.setText(path)
            self._refresh_clients()

    def _program(self, key):
        value = (
            self.entries["ai/path"].text()
            if key == self._active
            else self._draft(key)["path"]
        )
        return clients.executable(key, value.strip())

    def _refresh_clients(self):
        for key in clients.TARGETS:
            program = self._program(key)
            if key in self.accounts:
                state = self._account_state.get((key, program))
                current, newer = self._versions.get((key, program), ("", ""))
                start = self.accounts[key]
                start.setVisible(bool(program))
                installed = state == "ready"
                status = (
                    ("当前使用" if key == self._active else "已就绪")
                    if installed
                    else ""
                )
                if not program:
                    status = "未安装"
                self.info[key].setText(
                    " · ".join(
                        x for x in (("v" + current) if current else "", tr(status)) if x
                    )
                )
                start.setText(tr("登录" if state == "signed_out" else "检查登录"))
                start.setEnabled("account." + key not in self._jobs)
                start.setToolTip(program)
                upgrade = self.upgrades[key]
                check_agy=(key=="agy" and bool(program) and not newer
                           and program!=getattr(self,"_verified_agy",None))
                upgrade.setVisible(not program or bool(newer) or check_agy)
                upgrade.setToolTip(tr("在应用内运行 agy update，有新版本时自动更新") if check_agy else "")
                upgrade.setEnabled("install." + key not in self._jobs)
                if not program:
                    update = tr(
                        "安装"
                        if key in clients.PACKAGES and clients.executable("npm")
                        else "下载"
                    )
                else:
                    update = (
                        tr("更新 v%@").replace("%@", newer) if newer else tr("检查更新")
                    )
                upgrade.setText(update)
            link = self.links[key]
            if program and key not in self._state:
                try:
                    self._state[key] = clients.integration(key, self.data)
                except (OSError, ValueError):
                    self._state[key] = "connect"
            action = {"connect": "连接", "update": "更新", "remove": "移除"}[
                self._state.get(key, "connect")
            ]
            link.setText(tr(action if program else "未安装"))
            link.setEnabled(bool(program) and "integration." + key not in self._jobs)
        self.integrations_changed.emit()

    def _account(self, key):
        program = self._program(key)
        if not program:
            self._refresh_clients()
            return
        if self._account_state.get((key, program)) == "signed_out":
            try:
                clients.sign_in(program, key)
            except (OSError, ValueError) as ex:
                from .app_dialog import warning
                warning(self._parent(), clients.PROVIDERS[key], str(ex))
            else:
                self._account_state[key, program] = "signing_in"
                self._refresh_clients()
            return

        def ready(result):
            signed_in, models = result
            self._account_state[key, program] = "ready" if signed_in else "signed_out"
            if models and program == self._program(key):
                self._models[key] = models
                if self._active == key:
                    self._remember_ai()
                    self._display_models(self._drafts[key])
            self._refresh_clients()

        self.accounts[key].setDisabled(True)
        self._job(
            "account." + key,
            lambda: clients.account(program, key),
            ready,
            self._client_error,
        )

    def _client_error(self, error):
        self._refresh_clients()
        from .app_dialog import warning
        warning(
            self._parent(), _title("本机助手", "Assistants on this PC"), str(error)
        )

    def _install(self, key):
        program = self._program(key)
        if not program and (
            key not in clients.PACKAGES or not clients.executable("npm")
        ):
            QDesktopServices.openUrl(QUrl(clients.DOWNLOADS[key]))
            return

        def ready(version):
            if key=="agy":
                self._verified_agy=program
            self._versions[key, self._program(key)] = version, ""
            self._refresh_clients()

        self.upgrades[key].setEnabled(False)
        self._job(
            "install." + key,
            lambda: clients.install(key, program),
            ready,
            self._client_error,
        )

    def _versions_check(self):
        paths = [(k, self._program(k)) for k in clients.PROVIDERS]
        self.check.setEnabled(False)
        self.check.setText(tr("检查中…"))

        def check():
            values, errors = {}, []
            for key, path in paths:
                if path:
                    try:
                        values[key, path] = clients.versions(path, key)
                    except Exception as exc:
                        errors.append(exc)
            return values, errors

        def ready(result):
            values, errors = result
            self._versions.update(values)
            self.check.setEnabled(True)
            self.check.setText(tr("检查更新"))
            self._state.clear()
            self._integration_errors.clear()
            self._refresh_clients()
            if errors:
                from .app_dialog import warning
                warning(
                    self._parent(), tr("检查更新"), tr("版本检查失败，请检查网络连接后重试")
                )

        self._job("versions", check, ready)

    def _integration(self, target):
        if target not in self.links or "integration." + target in self._jobs or not self._program(target):
            return
        connect = self._state.get(target) != "remove"
        data = self.data
        settings, changed = self.settings, self.mcp_changed
        self.links[target].setDisabled(True)
        self._integration_errors.pop(target, None)

        def done(state):
            self._state[target] = state
            self._refresh_clients()

        def failed(error):
            if self._embedded:
                self._integration_errors[target] = str(error)
                self._refresh_clients()
            else:
                self._client_error(error)

        self._job(
            "integration." + target,
            lambda: clients.integration(target, data, connect),
            done,
            failed,
            commit=lambda state: _commit_integration(settings, target, connect, state, changed),
        )
        self.integrations_changed.emit()

    def _copy(self, instructions):
        try:
            text = clients.copy_config(self.data, instructions)
        except OSError as error:
            self._client_error(error)
            return
        QApplication.clipboard().setText(text)
        btn = self.instructions if instructions else self.config
        btn.setText(tr("已复制说明" if instructions else "已复制配置"))
        QTimer.singleShot(
            1600,
            btn,
            lambda: btn.setText(
                tr("复制接入说明" if instructions else "复制 MCP 配置")
            ),
        )

    def accept(self):
        ai = not self._embedded or self._initial_tab == 2
        editing = not self._embedded or self._initial_tab != 2
        if editing and not self._confirm_limit():
            return
        if ai:
            self._remember_ai()
            codex = self._drafts.get("codex")
            if codex is not None:
                key = "ai/" if self.settings.value("ai/provider") == "codex" else "ai/codex/"
                if any(codex[k] != self.settings.value(key+k, "") for k in ("model","effort")):
                    self.settings.setValue("ai/codex/modelChosen", bool(codex["model"]))
        for k, w in self.entries.items():
            if (k.startswith("ai/") and not ai) or (not k.startswith("ai/") and not editing):
                continue
            if k.startswith("ai/") and k[3:] in self._drafts[self._active]:
                v = self._drafts[self._active][k[3:]]
            elif isinstance(w, QComboBox):
                v = w.currentData()
            elif isinstance(w, QCheckBox):
                v = w.isChecked()
            elif isinstance(w, QSpinBox):
                v = w.value()
            else:
                v = w.text().strip()
            self.settings.setValue(k, v)
        for provider, draft in self._drafts.items():
            for field, value in draft.items():
                self.settings.setValue("ai/" + provider + "/" + field, value)
        if editing:
            self.settings.setValue("cache/automatic", self.mode.currentData() == 0)
        if editing and not self.reset.isEnabled():
            for k in ("window/geometry", "window/split", "window/stack"):
                self.settings.remove(k)
            self.settings.setValue("window/reset", True)
        self.settings.sync()
        super().accept()

    def done(self, result):
        self._closed = True
        if self._loop is not None:
            self._loop.quit()
        super().done(result)
