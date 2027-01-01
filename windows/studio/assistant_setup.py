"""EditorAIInspector.swift setup and local CLI status shared with the composer."""
from __future__ import annotations

from dataclasses import dataclass
import os
from subprocess import TimeoutExpired

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from . import preference_clients as clients
from .jobs import Job
from .theme import button, color_artwork, font, glyph, ink, label, original_image, provider_logo, symbol, tr


def review_cli(key, configured, cancel):
    """Use local status only. Checking for newer releases belongs to Settings."""
    if os.environ.get("DOGSC_TEST_OFFLINE")=="1":
        # UI fixtures run in a blank, offline session. Never inspect the host's CLI account.
        return Client()
    program = clients.executable(key, configured)
    if not program or cancel():
        return Client()
    try:
        version = clients._version(clients._run(program, ["--version"], 10).stdout)
    except (OSError, ValueError, TimeoutError, TimeoutExpired):
        version = ""
    if cancel():
        return Client()
    signed_in, models = clients.account(program, key)
    return Client(program, "ready" if signed_in else "signed_out", version, tuple(models))


@dataclass
class Client:
    path: str = ""
    state: str = "missing"
    version: str = ""
    models: tuple = ()
    problem: str = ""
    command: str = ""


class Providers(QObject):
    changed = Signal()

    def __init__(self, library):
        super().__init__(library)
        self.library = library
        self.settings = library.host.settings
        self.entries = {key: Client() for key in clients.PROVIDERS}
        self.jobs = {}
        self.checked = False
        self.closed = False
        self.signature = self._signature()
        library.window().installEventFilter(self)
        self.changed.connect(self._track)

    def _signature(self):
        return (self.active,*(self.options(key)["path"] for key in self.entries),
                self.settings.value("ai/model",""),self.settings.value("ai/effort",""))

    def _track(self):
        self.signature = self._signature()

    def eventFilter(self, watched, event):
        if self.checked and not self.closed and event.type()==QEvent.Type.WindowActivate:
            QTimer.singleShot(0,self,self.resume)
        return False

    def resume(self):
        if self.closed:
            return
        if self.signature != self._signature():
            self.scan(force=True)
        else:
            for key,client in self.entries.items():
                if client.state=="signing_in":
                    self.scan(key,force=True)

    @property
    def active(self):
        value = self.settings.value("ai/provider", "local")
        return value if value in self.entries else None

    def options(self, key):
        prefix = "ai/" if key == self.active else f"ai/{key}/"
        return {k:self.settings.value(prefix+k, default) or "" for k,default in (
            ("model","sonnet" if key == "claude" else ""), ("effort",""), ("path",""))}

    def select(self, key):
        current = self.active
        if current and current != key:
            for field, value in self.options(current).items():
                self.settings.setValue(f"ai/{current}/{field}", value)
        options = self.options(key)
        self.settings.setValue("ai/provider", key)
        for field, value in options.items():
            self.settings.setValue("ai/"+field, value)
        if key == "codex":
            self._sync_codex()
        self.changed.emit()

    def _sync_codex(self):
        # AgentChat.loadCodexModels follows account priority until the user
        # chooses a model. Older Windows builds only persisted manual choices.
        models = self.entries["codex"].models
        if self.active != "codex" or not models:
            return
        opts = self.options("codex")
        chosen = self.settings.value("ai/codex/modelChosen", bool(opts["model"]), type=bool)
        current = next((m for m in models if m.slug == opts["model"]), None)
        if not chosen or not current:
            self.settings.setValue("ai/codex/modelChosen", False)
            self.settings.setValue("ai/model", models[0].slug)
            self.settings.setValue("ai/effort", models[0].default)
        elif opts["effort"] not in current.efforts:
            self.settings.setValue("ai/effort", current.default)

    def set_model(self, model, effort=""):
        effort = effort if effort in model.efforts else model.default
        slug = model.variants.get(effort, model.slug)
        if self.active == "codex":
            self.settings.setValue("ai/codex/modelChosen", True)
        self.settings.setValue("ai/model", slug)
        self.settings.setValue("ai/effort", effort)
        self.changed.emit()

    def models(self):
        key = self.active
        if not key:
            return ()
        return self.entries[key].models or (clients.CLAUDE if key == "claude" else ())

    def model(self):
        if self.active:
            slug = self.options(self.active)["model"]
            for m in self.models():
                if slug == m.slug or slug in m.variants.values():
                    return m
            if self.models():
                return self.models()[0]
            if slug:
                return clients.Model(slug, slug)
        return None

    def name(self):
        model = self.model()
        if not model:
            return clients.PROVIDERS.get(self.active, tr("模型"))
        effort = self.options(self.active)["effort"] or model.default
        detail = tr(clients.EFFORTS.get(effort, effort))
        return model.name + (" · " + detail if detail else "")

    def _job(self, key, work, done, *, command=""):
        if self.closed or key in self.jobs:
            return
        def deliver(result, error=None):
            self.jobs.pop(key, None)
            if self.closed:
                return
            if error:
                self.entries[key].state = "failed"
                self.entries[key].problem = str(error)[:300] or tr("执行失败")
                self.entries[key].command = command
            else:
                done(result)
            self.changed.emit()
        self.jobs[key] = Job(lambda _, cancel:work(cancel), deliver, lambda exc:deliver(None, exc))

    def scan(self, key=None, *, force=False):
        if self.closed or self.checked and not key and not force:
            return
        if key is None:
            self.checked = True
        for k in (key,) if key else self.entries:
            if k in self.jobs:
                continue
            configured = self.options(k)["path"]
            def ready(result, k=k, path=configured):
                if path != self.options(k)["path"]:
                    self.scan(k,force=True)
                    return
                self.entries[k] = result
                if k == "codex":
                    self._sync_codex()
            self._job(k, lambda cancel,k=k,path=configured:review_cli(k,path,cancel), ready)
        self.changed.emit()

    def act(self, key):
        item = self.entries[key]
        if self.closed or key in self.jobs:
            return
        if not self.checked:
            # A shelf restored on launch is deliberately passive. Check the
            # local installation on first interaction before offering setup.
            self.scan()
            return
        if item.state == "ready":
            self.select(key)
        elif os.environ.get("DOGSC_TEST_OFFLINE")=="1":
            return
        elif item.state == "signed_out":
            try:
                clients.sign_in(item.path, key)
                item.state = "signing_in"
            except (OSError, ValueError) as exc:
                item.problem, item.state = str(exc), "failed"
            self.changed.emit()
        elif item.state in ("signing_in", "failed"):
            self.scan(key, force=True)
        elif item.state == "missing":
            if key not in clients.PACKAGES or not clients.executable("npm"):
                QDesktopServices.openUrl(QUrl(clients.DOWNLOADS[key]))
                return
            item.state = "installing"
            self.changed.emit()
            self._job(key, lambda _:clients.install(key), lambda _:self.scan(key,force=True),
                      command=f"npm install -g {clients.PACKAGES[key]}@latest")

    def shutdown(self):
        self.closed = True
        for job in self.jobs.values():
            job.cancel()


class ActivityRing(QWidget):
    """ActivityRing.swift's 850 ms turn, using the original archived arc."""
    def __init__(self, side=16, *, tint=None, parent=None):
        super().__init__(parent)
        self.setFixedSize(side,side)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.tinted = None
        if tint:
            source = original_image("arc.dark" if ink.dark else "arc.light",20,2)
            self.tinted = QImage(source.size(),QImage.Format.Format_ARGB32_Premultiplied)
            self.tinted.fill(QColor(tint))
            self.tinted.setAlphaChannel(source.convertToFormat(QImage.Format.Format_Alpha8))
        self.setAccessibleName(tr("处理中"))
        self.clock = QElapsedTimer()
        self.timer = QTimer(self,interval=16)
        self.timer.timeout.connect(self.update)

    def showEvent(self,event):
        from ui_motion import reduced
        self.clock.start()
        if not reduced():
            self.timer.start()

    def hideEvent(self,event):
        self.timer.stop()

    def paintEvent(self,event):
        with QPainter(self) as painter:
            r = self.width()/2
            painter.translate(r,r)
            if self.timer.isActive():
                painter.rotate(self.clock.elapsed()%850*360/850)
            box = QRectF(-r,-r,2*r,2*r)
            if self.tinted is None:
                color_artwork(painter,"arc.dark" if ink.dark else "arc.light",box,20)
            else:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(box,self.tinted)


class Mark(QWidget):
    """All symbols come from the archived original AppLineIcon and SwiftUI renders."""
    def __init__(self, name, side, color=None, parent=None):
        super().__init__(parent)
        self.name, self.tint = name, color
        self.setFixedSize(side,side)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        p = QPainter(self)
        bounds = QRectF(self.rect())
        if self.name in clients.PROVIDERS:
            provider_logo(p, "gemini" if self.name == "agy" else self.name, bounds)
        elif self.name == "dog":
            from .drawing import dog_mark
            dog_mark(p,bounds)
        else:
            glyph(p,self.name,bounds,self.tint or ink.body)
        p.end()


def text_label(text, size, color=None, weight=400, parent=None):
    w = label(text)
    if parent is not None:
        w.setParent(parent)
    w.setStyleSheet(f"color:{color or ink.title};font-size:{size}px;font-weight:{weight};"
                    "padding:0;border:0;background:transparent;")
    w.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    w.setAccessibleName(w.text())
    return w


def pill_style(filled=False, radius=7, size=11):
    surface = ink.action if filled else "#242424" if ink.dark else "#ECECED"
    foreground = ink.inverse if filled else ink.secondary
    return ("QPushButton {padding:0 5px;border:none;"
            f"color:{foreground};background:{surface};border-radius:{radius}px;"
            f"font-size:{size}px;font-weight:600;}}"
            f"QPushButton:hover {{background:{ink.focus if filled else ink.hover};}}"
            f"QPushButton:disabled {{color:{ink.mark};background:{ink.control};}}")


class _ProviderRow(QWidget):
    def __init__(self, providers, key, parent):
        super().__init__(parent)
        self.key, self.providers = key, providers
        self.mark = Mark(key,28,parent=self)
        self.name = text_label(clients.PROVIDERS[key],13,weight=600,parent=self)
        self.version = text_label("",11,ink.mark,parent=self)
        self.status = text_label("",11,ink.secondary,parent=self)
        self.dot = QWidget(self)
        self.action = button("",lambda:providers.act(key))
        self.action.setParent(self)
        self.action.setObjectName("assistant."+key)
        self.problem = text_label("",11,ink.signal,parent=self)
        self.problem.setWordWrap(True)
        self.copy = button("复制命令",lambda:QApplication.clipboard().setText(self.providers.entries[key].command))
        self.copy.setParent(self)
        self.copy.setStyleSheet("padding:0;border:0;color:"+ink.focus+";font-size:11px;text-align:left;")

    def arrange(self, left, top, width):
        key = self.key
        info = self.providers.entries[key]
        state = info.state
        action,status = {
            "missing":("下载" if key=="agy" else "安装","未安装"),
            "ready":("使用","已就绪"),
            "signed_out":("登录","未登录"),
            "signing_in":("检查登录","在浏览器中完成登录" if key=="codex" else "在终端中完成登录"),
            "installing":("正在安装…","完成后自动刷新"),
            "failed":("刷新","执行失败"),
        }[state]
        self.mark.move(0,1)
        self.action.setText(tr(action))
        self.action.setAccessibleName(tr(action))
        self.action.setStyleSheet(pill_style(state in ("ready","signing_in")))
        self.action.setEnabled(state!="installing" and (not info.path or key not in self.providers.jobs))
        self.status.setText(tr(status))
        self.status.setToolTip(tr(status))
        dot = dict(missing="#4D5258" if ink.dark else "#B9BDC3", ready="#69CA96" if ink.dark else "#198953",
                   failed=ink.signal,installing=ink.action).get(state, ink.mark)
        self.dot.setStyleSheet(f"background:{dot};border-radius:3px;")
        self.dot.setGeometry(38,23,6,6)
        control = {"Install":54,"Download":74,"安装":42,"下载":42}.get(tr(action),
            max(42,QFontMetrics(font(11,True)).horizontalAdvance(tr(action))+20))
        compact = state in ("ready","signed_out")
        version = "v"+info.version if info.version else ""
        self.version.setText(version)
        self.version.setToolTip(version)
        name_width = self.name.fontMetrics().horizontalAdvance(self.name.text())
        status_width = self.status.fontMetrics().horizontalAdvance(self.status.text())+11
        extra = self.version.fontMetrics().horizontalAdvance(version)+5 if version else 0
        text_width = max(name_width + (0 if compact else extra),
                         status_width + (extra if compact else 0))
        stacked = text_width+38+8+control > width
        right = width if stacked else width-control-8
        self.name.setGeometry(38,0,right-38,16)
        self.status.setGeometry(49,19,right-49,14)
        if version:
            anchor = self.status if compact else self.name
            x = anchor.x()+anchor.sizeHint().width()+5
            self.version.setGeometry(x,anchor.y(),max(0,right-x),anchor.height())
            self.version.setText(self.version.fontMetrics().elidedText(
                version,Qt.TextElideMode.ElideMiddle,self.version.width()))
        self.version.setVisible(bool(version))
        self.action.setGeometry(38 if stacked else width-control,41 if stacked else 4,control,26)
        height = 67 if stacked else 33
        self.problem.setVisible(bool(info.problem))
        self.copy.setVisible(bool(info.command))
        if info.problem:
            self.problem.setText(info.problem)
            self.problem.setToolTip(info.problem)
            h = min(45,self.problem.heightForWidth(width-38))
            self.problem.setGeometry(38,height+7,width-38,h)
            height += h+7
            if info.command:
                self.copy.setGeometry(38,height+7,width-38,16)
                height += 23
        self.setGeometry(left,top,width,height)
        return top + height


class Setup(QWidget):
    def __init__(self, state):
        super().__init__()
        self.state = state
        self.spark = Mark("sparkle",22,ink.action,self)
        self.title = text_label("连接剪辑助手",15,weight=600,parent=self)
        self.info = text_label("选择本机助手，剪辑、加字幕或做动效。",11,ink.secondary,parent=self)
        self.info.setText(self.info.text().replace("this Mac","this PC"))
        self.info.setAccessibleName(self.info.text())
        self.info.setWordWrap(True)
        self.rows = [_ProviderRow(state.providers,key,self) for key in clients.PROVIDERS]
        self.lines = [QWidget(self) for _ in range(2)]
        for bar in self.lines:
            bar.setStyleSheet("background:" + ("#2A2B2B" if ink.dark else "#E5E6E6"))
        self.more = text_label("从其他应用编辑 DogSC",11,ink.mark,500,self)
        self.copy = button("复制接入说明", self.copied, "duplicate", size=13)
        self.copy.setParent(self)
        self.copy.setObjectName("assistant.instructions")
        self.copy.setToolTip(tr("把说明发给支持 MCP 的助手，即可连接 DogSC。"))
        self.copy.setStyleSheet("QPushButton{padding:0 5px;font-size:11px;border-radius:7px;"
            f"color:{ink.secondary};background:{'#1C1C1C' if ink.dark else '#F4F4F4'};}}"
            f"QPushButton:hover{{background:{ink.hover};}}")
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.reset)
        self.reset()
        self.arrange()

    def reset(self):
        symbol(self.copy,"duplicate",ink.secondary)
        self.copy.setText(tr("复制接入说明"))
        self.copy.setAccessibleName(self.copy.text())
        self.arrange()

    def copied(self):
        if self.state.copy_instructions():
            symbol(self.copy,"check",ink.secondary)
            self.copy.setText(tr("已复制说明"))
            self.copy.setAccessibleName(self.copy.text())
            self.arrange()
            self.timeout.start(1600)

    def resizeEvent(self, event):
        self.arrange()

    def arrange(self):
        width = max(134,self.width()-28)
        self.spark.move(14,6)
        self.title.setGeometry(14,37,width,19)
        lines = self.info.fontMetrics().boundingRect(
            QRect(0,0,width,1000), Qt.TextFlag.TextWordWrap,self.info.text()).height()
        height = 14*max(1,round(lines/max(1,self.info.fontMetrics().lineSpacing())))
        self.info.setGeometry(14,60,width,height)
        y = 60+height+29
        for i, row in enumerate(self.rows):
            y = row.arrange(14,y,width)
            if i < len(self.lines):
                self.lines[i].setGeometry(52,y+11,width-38,1)
                y += 23
        self.more.setGeometry(14,y+29,width,14)
        length = self.copy.sizeHint().width()+9 if self.timeout.isActive() else (170 if ink.language=="en" else 107)
        self.copy.setGeometry(14,y+51,min(width,length),28)
        self.setMinimumHeight(y+93)

